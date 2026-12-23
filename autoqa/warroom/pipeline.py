"""The AutoQA run, start to finish (Person 3 owns the orchestration).

  1. Explore   - Explorer agent tests the app in a browser (optionally guided by a bug report)
  2. Trace     - Log Detective follows each failure's request ID to a line of code, groups duplicates
  3. Fix       - Fix agent investigates and patches each bug; the Verifier must accept every fix
  4. Hunt      - Hunter looks for the same patterns in unreached code; suspects must be proven first
  5. Re-test   - the patched app is explored again from scratch
  6. Report    - report.html / report.md / findings.json, alerts, and optional git branch + PR
"""
import json
import shutil
import time
from datetime import datetime
from pathlib import Path

from ..core import events
from ..core.agent import LLMBrain, ScriptedBrain
from ..core.events import say
from ..core.target import AppServer, TargetConfig, copy_tree
from ..fixing import detective
from ..fixing.fix_agent import run_fix_agent
from ..fixing.offline_brain import fix_policy
from ..fixing.patching import replace_function
from ..fixing.patterns import Memory, llm_suspects, static_suspects, suspects_to_findings
from ..fixing.verifier import still_broken, test_file_name
from ..testing.explorer_agent import run_explorer
from ..testing.offline_brain import explorer_policy
from ..testing.planner import make_plan
from . import notify
from .report import write_reports


class Options:
    """Defaults for a run; the CLI and the evaluation fill these in."""
    offline = False
    provider = None
    model = None
    bug_report = None
    explorer_steps = 80
    fix_steps = 30
    sweep = False
    no_fix = False
    no_hunt = False
    retest = True
    apply = False
    pr = False
    dashboard = False
    port = 8765
    out = "autoqa_runs"
    notify = True
    auth = None

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


def explore(cfg, out, opts, llm, label):
    log = out / "logs" / f"{label}.log"
    cov = out / f".coverage-{label}"
    with AppServer(cfg, log, coverage_file=cov) as server:
        say("AutoQA", f"App running at {server.url} (logs: {log.name})")
        plan = make_plan(opts.bug_report, llm) if opts.bug_report and label == "explore" else None
        if llm and label == "explore":
            brain, compact, steps = LLMBrain(llm), True, opts.explorer_steps
        else:
            brain, compact, steps = ScriptedBrain(explorer_policy, plan), False, 5000
        result = run_explorer(server, cfg, out, brain, compact, goal=opts.bug_report if label == "explore" else None,
                              plan=plan, max_steps=steps, viewport=(plan or {}).get("viewport", "desktop"),
                              auth_state=opts.auth)
        failures = result["failures"]
        if opts.sweep and label == "explore":
            from ..testing.sweep import Sweep
            say("Sweep", "Running the systematic sweep as well")
            sweep = Sweep(server.url, out)
            failures += sweep.run()
            result["actions"] += sweep.actions
    result["failures"] = failures
    result["log"] = log
    result["plan"] = plan
    return result


def trace_and_group(cfg, failures, log, start=1, found_by=None):
    """Log Detective: trace each failure, then group failures by the function that broke."""
    groups, order = {}, []
    for f in failures:
        if f.get("kind") == "functional":
            key = f"functional:{f['description']}"
            t = detective.trace(log, f["request_id"], cfg) or {}
            t = {"request_id": f["request_id"], "exc_type": "Wrong result", "exc_msg": f.get("actual", ""),
                 "log_lines": t.get("log_lines") or detective.log_lines_for(log, f["request_id"]),
                 "file": None, "function": None, "signature": key}
        else:
            t = detective.trace(log, f["request_id"], cfg)
            if t is None:
                t = {"request_id": f["request_id"], "exc_type": "Browser error", "file": None, "function": None,
                     "exc_msg": "; ".join(f.get("console_errors", []))[:300], "log_lines": [],
                     "signature": f"browser:{f['description']}"}
            key = f"{t['file']}:{t['function']}" if t.get("file") else t["signature"]
        if key not in groups:
            groups[key] = dict(f, trace=t, occurrences=0, variants=[])
            order.append(key)
        g = groups[key]
        g["occurrences"] += 1
        if t["signature"] != g["trace"]["signature"] and all(v["trace"]["signature"] != t["signature"] for v in g["variants"]):
            g["variants"].append(dict(f, trace=t))
        elif len(f["steps"]) < len(g["steps"]) and t["signature"] == g["trace"]["signature"]:
            g.update(f, trace=t)  # keep the simplest reproduction
    findings = []
    # crashes we can locate first, wrong-result reports last
    order.sort(key=lambda k: (k.startswith("functional:"), k.startswith("browser:")))
    for i, key in enumerate(order, start):
        fd = groups[key]
        fd["id"] = f"BUG-{i}"
        if found_by:
            fd["found_by"] = found_by
        t = fd["trace"]
        if t.get("file"):
            more = f" (+{len(fd['variants'])} other crash type)" if fd["variants"] else ""
            say("Detective", f"{fd['id']}: request {t['request_id']} -> log: {t['exc_type']}: {t['exc_msg'][:80]} -> "
                f"{t['file']} line {t['line']} in {t['function']}(){more} · {fd['occurrences']} failing actions")
            events.bug(fd["id"], status="traced", title=f"{t['exc_type']} in {t['function']}()",
                       function=t["function"], found_by=fd.get("found_by"), where=f"{t['file']}:{t['line']}")
        else:
            say("Detective", f"{fd['id']}: {fd['description']} ({t['exc_type']}, no stack trace)")
            events.bug(fd["id"], status="found", title=fd["description"][:70], found_by=fd.get("found_by"))
        findings.append(fd)
    return findings


def fix_all(wcfg, findings, opts, llm, memory):
    for i, fd in enumerate(findings):
        t = fd["trace"]
        if fd.get("steps") and any("fix" in f for f in findings):
            broken, detail = still_broken(wcfg, fd)
            if not broken:
                fd["status"] = "already_fixed"
                fd["status_detail"] = detail
                say("AutoQA", f"{fd['id']} no longer reproduces after the earlier fixes ({detail})")
                events.bug(fd["id"], status="already_fixed")
                continue
        if not t.get("file") and not llm:
            fd["status"] = "reported"
            events.bug(fd["id"], status="reported")
            continue
        events.bug(fd["id"], status="fixing")
        say("AutoQA", f"Fix agent takes {fd['id']}: {fd['description'][:90]}")
        brain = LLMBrain(llm) if llm else ScriptedBrain(fix_policy, fd)
        res = run_fix_agent(wcfg, fd, brain, memory.hints(), max_steps=opts.fix_steps)
        fd["hypotheses"] = res["hypotheses"]
        fd["submissions"] = res["submissions"]
        fd["agent_trace"] = res["trace"]
        acc = res["accepted"]
        if not acc:
            fd["status"] = "not_a_bug" if fd.get("kind") == "suspect" and not res["submissions"] else "not_fixed"
            fd["status_detail"] = res.get("gave_up") or "no accepted fix"
            say("AutoQA", f"{fd['id']}: {fd['status'].replace('_', ' ')} ({fd['status_detail']})", "bad")
            events.bug(fd["id"], status=fd["status"])
            continue
        old, new = replace_function(wcfg.root / acc["file"], acc["function"], acc["patched_function"])
        test_rel = test_file_name(acc["function"])
        (wcfg.root / test_rel).parent.mkdir(parents=True, exist_ok=True)
        (wcfg.root / test_rel).write_text(acc["regression_test"].rstrip() + "\n")
        import difflib
        fd["fix"] = dict(acc, test_file=test_rel, attempt=len(res["submissions"]),
                         diff="".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                                           f"a/{acc['file']}", f"b/{acc['file']}")))
        fd["status"] = "fixed"
        memory.add(f"{acc['file']}:{acc['function']}", acc.get("bug_pattern") or t.get("exc_type"), acc["fix_summary"])
        events.bug(fd["id"], status="fixed", attempts=len(res["submissions"]))
        say("Verifier", f"{fd['id']} FIXED and verified: {acc['fix_summary']}")
        for v in fd.get("variants", []):
            vb, vd = still_broken(wcfg, v, "variant.log")
            v["still_broken"] = vb
            say("Verifier", f"{fd['id']} other trigger ({v['trace']['exc_type']}): "
                f"{'STILL BROKEN' if vb else 'also fixed'} - {vd}", "bad" if vb else "info")


def hunt(wcfg, findings, opts, llm, memory):
    fixed = {f["fix"]["function"] for f in findings if f.get("fix")}
    learned = memory.patterns()
    if not learned:
        return []
    say("Hunter", f"Looking for {len(learned)} learned bug patterns in code the Explorer never reached")
    events.update(phase="hunting")
    suspects = llm_suspects(llm, wcfg, learned, fixed) if llm else static_suspects(wcfg, learned, fixed)
    for s in suspects:
        say("Hunter", f"Suspect: {s['file']}:{s['line']} {s['function']}() - {s['why']}")
    new = suspects_to_findings(suspects, wcfg, len(findings) + 1)
    for fd in new:
        events.bug(fd["id"], status="suspected", title=f"Suspected: {fd['trace']['function']}()",
                   function=fd["trace"]["function"], found_by="Pattern hunt")
    return new


def run(target, opts):
    cfg = TargetConfig.load(target)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(opts.out).resolve() / ts
    out.mkdir(parents=True, exist_ok=True)
    events.reset_state()
    events.set_log_file(out / "events.jsonl")
    from ..fixing import verifier
    verifier.AUTH_STATE = opts.auth
    started = time.time()

    llm = None
    if not opts.offline:
        from ..core.llm import LLM
        llm = LLM(opts.provider, opts.model)
    mode = "offline (rule-based Explorer, scripted Fix agent)" if not llm else str(llm)
    events.update(target=cfg.name, mode=mode, phase="starting", run=ts, out=str(out))
    if opts.dashboard:
        from .dashboard import start_dashboard
        url = start_dashboard(out, opts.port)
        say("AutoQA", f"Live dashboard: {url}")

    work = copy_tree(cfg.root, out / "workcopy")
    wcfg = cfg.with_root(work)
    say("AutoQA", f"Target: {cfg.name}. Working on a copy; your code is only changed with --apply")
    say("AutoQA", f"Brains: {mode}")

    events.update(phase="exploring")
    ex = explore(wcfg, out, opts, llm, "explore")
    events.update(phase="tracing")
    findings = trace_and_group(wcfg, ex["failures"], ex["log"])

    memory = Memory(cfg.root)
    hunted = []
    if not opts.no_fix:
        events.update(phase="fixing")
        fix_all(wcfg, findings, opts, llm, memory)
        if not opts.no_hunt:
            hunted = hunt(wcfg, findings, opts, llm, memory)
            fix_all(wcfg, hunted, opts, llm, memory)
        memory.save()
    all_findings = findings + hunted

    # Re-test the patched app from scratch. Anything new gets fixed too, then we re-test again (max 3 rounds).
    after = None
    for rnd in range(1, 4):
        if not (opts.retest and any(f.get("fix") for f in all_findings)):
            break
        events.update(phase="re-testing")
        say("AutoQA", f"Re-test {rnd}: exploring the patched app from scratch")
        rt = explore(wcfg, out, opts, None, f"retest{rnd}")
        left = trace_and_group(wcfg, rt["failures"], rt["log"], start=len(all_findings) + 1, found_by="Re-test")
        if not left:
            after = []
            break
        if opts.no_fix or rnd == 3:
            after = left
            for f in left:
                events.bug(f["id"], status="not_fixed")
            break
        say("AutoQA", f"Re-test {rnd} found {len(left)} bug(s) the first pass did not reach; fixing them too")
        events.update(phase="fixing")
        fix_all(wcfg, left, opts, llm, memory)
        memory.save()
        all_findings += left

    real = [f for f in all_findings if f.get("status") != "not_a_bug"]
    summary = {
        "target": cfg.name, "run": ts, "mode": mode, "actions": ex["actions"],
        "failing_actions": len(ex["failures"]), "coverage": events.STATE.get("coverage"),
        "bugs_found": sum(1 for f in real if f.get("status") != "already_fixed"),
        "found_by_explorer": sum(1 for f in findings if f.get("status") not in ("not_a_bug", "already_fixed")),
        "found_by_hunt": sum(1 for f in hunted if f.get("status") != "not_a_bug"),
        "found_by_retest": sum(1 for f in all_findings if f.get("found_by") == "Re-test"),
        "fixed": sum(1 for f in real if f.get("status") == "fixed"),
        "already_fixed": sum(1 for f in real if f.get("status") == "already_fixed"),
        "not_fixed": sum(1 for f in real if f.get("status") in ("not_fixed", "reported")),
        "rejected_submissions": sum(1 for f in all_findings for s in f.get("submissions", []) if not s["accepted"]),
        "rejected_hypotheses": sum(1 for f in all_findings for h in f.get("hypotheses", []) if h["status"] == "rejected"),
        "bugs_after_fix": len(after) if after is not None else None,
        "seconds": round(time.time() - started, 1),
        "plan": ex.get("plan"), "bug_report": opts.bug_report,
    }
    md, html = write_reports(out, summary, all_findings, after or [], ex["trace"], events.EVENTS)
    (out / "explorer_trace.json").write_text(json.dumps(ex["trace"], indent=1, default=str))

    branch = None
    if opts.apply and summary["fixed"]:
        from .git_ops import apply_to_repo
        branch = apply_to_repo(cfg.root, all_findings, ts, opts.pr, md)
    if opts.notify:
        notify.send(summary, html, branch)
    events.update(phase="done", summary=summary, report=str(html))

    say("AutoQA", f"Found {summary['bugs_found']} bugs ({summary['found_by_explorer']} by exploring, "
        f"{summary['found_by_hunt']} by pattern hunting, {summary['found_by_retest']} by re-testing); fixed {summary['fixed']}"
        + (f" ({summary['already_fixed']} more reports were resolved by those fixes)" if summary["already_fixed"] else "")
        + (f"; {summary['bugs_after_fix']} left after re-test" if after is not None else "")
        + f". {summary['seconds']}s")
    say("AutoQA", f"Report: {html}")
    shutil.rmtree(work / "logs", ignore_errors=True)
    return {"out": out, "summary": summary, "findings": all_findings, "after": after, "workcopy": work}
