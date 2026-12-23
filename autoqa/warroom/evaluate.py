"""Evaluation (Person 3): score AutoQA against the answer key, next to simpler baselines.

  Detection   AutoQA (Explorer + pattern hunt)  vs  Sweep (fixed edge-case list, no AI)
              vs  Random crawler (same number of browser actions as the Explorer, random inputs)
  Fixing      AutoQA (Fix agent + Verifier)  vs  Single-shot fixer (one answer, no tools, no Verifier)

"Fixed correctly" is decided by eval/test_ground_truth.py, which no agent ever sees.
"""
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ..core import events
from ..core.events import say
from ..core.target import AppServer, TargetConfig, copy_tree
from ..fixing import detective
from ..fixing.patching import replace_function
from ..fixing.single_shot import single_shot
from ..testing.browser import BrowserSession, fuzzable
from ..testing.sweep import Sweep
from . import pipeline
from .report import write_reports


def ground_truth(code_dir, target_root):
    """Run the hidden ground-truth tests against a code folder. Returns {function: passed}."""
    shutil.copytree(target_root / "eval", code_dir / "eval", dirs_exist_ok=True)
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", "eval/test_ground_truth.py"],
                       cwd=code_dir, capture_output=True, text=True)
    res = {}
    for m in re.finditer(r"^(PASSED|FAILED) eval/test_ground_truth.py::test_(\w+)", p.stdout, re.M):
        res[m.group(2)] = m.group(1) == "PASSED"
    shutil.rmtree(code_dir / "eval", ignore_errors=True)
    return res


def functions_found(failures, log, cfg):
    found = set()
    for f in failures:
        t = detective.trace(log, f["request_id"], cfg)
        if t and t.get("function"):
            found.add(t["function"])
    return found


def random_crawl(cfg, out, budget, seed=7):
    """Baseline: clicks random links and submits random forms with random values."""
    log = out / "logs" / "random.log"
    rnd = random.Random(seed)
    pool = ["", "a", "123", "-5", "0", "hello world", "!!", "x" * 50, "test@test.com", "2026-01-01"]
    with AppServer(cfg, log) as server:
        s = BrowserSession(server.url, out, label="Random")
        s.open("/")
        while s.actions < budget:
            page = s.last_summary or {}
            links, forms = page.get("links", []), page.get("forms", [])
            r = rnd.random()
            if r < 0.05:
                s.new_session()
                s.open("/")
            elif r < 0.5 and links:
                s.open(rnd.choice(links)["path"])
            elif forms:
                f = rnd.choice(forms)
                vals = {x["name"]: rnd.choice(pool) for x in f["fields"] if fuzzable(x) and rnd.random() < 0.6}
                if "error" in s.submit(f["index"], vals):
                    s.open("/")
            else:
                s.open("/")
        s.close()
    return functions_found(s.failures, log, cfg), s.actions


def evaluate(target, offline=True, provider=None, model=None, out="autoqa_runs"):
    cfg = TargetConfig.load(target)
    key = json.loads((cfg.root / "eval" / "answer_key.json").read_text())["bugs"]
    all_fns = {b["function"] for b in key}
    reachable = {b["function"] for b in key if b["reachable"]}

    say("AutoQA", "Evaluation 1/4: full AutoQA run")
    res = pipeline.run(target, pipeline.Options(offline=offline, provider=provider, model=model, out=out, notify=False))
    run_out, work = res["out"], res["workcopy"]
    found = {f["trace"]["function"] for f in res["findings"]
             if f["trace"].get("function") and f.get("status") != "not_a_bug"}
    gt = ground_truth(work, cfg.root)
    fixed_ok = {fn for fn, ok in gt.items() if ok}
    shipped = {f["fix"]["function"] for f in res["findings"] if f.get("fix")}
    bad = shipped - fixed_ok
    autoqa = {"system": "AutoQA agent", "found": f"{len(found & all_fns)}/20 ({len(found & reachable)}/17 reachable "
              f"+ {len(found & (all_fns - reachable))}/3 hidden)", "fixed": f"{len(fixed_ok)}/20", "bad": len(bad),
              "actions": res["summary"]["actions"],
              "note": f"{res['summary']['rejected_submissions']} bad fix(es) blocked by the Verifier, "
                      f"{len(found - all_fns)} false positives"}

    say("AutoQA", "Evaluation 2/4: single-shot fixer on the same traced bugs (no tools, no Verifier)")
    llm = None
    if not offline:
        from ..core.llm import LLM
        llm = LLM(provider, model)
    ss_dir = copy_tree(cfg.root, run_out / "eval_single_shot")
    ss_applied = set()
    for f in res["findings"]:
        fn = f["trace"].get("function")
        if not fn or f.get("status") == "not_a_bug":
            continue
        try:
            prop = single_shot(f, llm)
            if prop:
                replace_function(ss_dir / f["trace"]["file"], fn, prop["patched_function"])
                ss_applied.add(fn)
        except Exception as e:
            say("AutoQA", f"single-shot patch for {fn} did not apply: {e}", "bad")
    ss_gt = ground_truth(ss_dir, cfg.root)
    ss_ok = {fn for fn, ok in ss_gt.items() if ok}
    single = {"system": "Single-shot fixer (baseline)", "found": "same bugs as AutoQA",
              "fixed": f"{len(ss_ok)}/20", "bad": len(ss_applied - ss_ok), "actions": "-",
              "note": "one answer per bug, nothing checks it"}

    say("AutoQA", "Evaluation 3/4: systematic sweep (fixed edge-case list, no AI)")
    sw_cfg = cfg.with_root(copy_tree(cfg.root, run_out / "eval_sweep"))
    log = run_out / "logs" / "sweep.log"
    with AppServer(sw_cfg, log) as server:
        sw = Sweep(server.url, run_out)
        events.quiet = True
        sw_fail = sw.run()
        events.quiet = False
    sw_found = functions_found(sw_fail, log, sw_cfg)
    sweep = {"system": "Sweep (baseline, no AI)", "found": f"{len(sw_found & all_fns)}/20",
             "fixed": "-", "bad": "-", "actions": sw.actions, "note": "cannot reach unlinked code"}

    say("AutoQA", f"Evaluation 4/4: random crawler with the same budget ({res['summary']['actions']} actions)")
    rc_cfg = cfg.with_root(copy_tree(cfg.root, run_out / "eval_random"))
    events.quiet = True
    rc_found, rc_actions = random_crawl(rc_cfg, run_out, res["summary"]["actions"])
    events.quiet = False
    rand = {"system": "Random crawler (baseline)", "found": f"{len(rc_found & all_fns)}/20",
            "fixed": "-", "bad": "-", "actions": rc_actions, "note": "random links, forms and values"}

    evaluation = {"rows": [autoqa, single, sweep, rand],
                  "missed_by_autoqa": sorted(all_fns - found), "bad_patches": sorted(bad),
                  "footnote": ("Offline mode: the Explorer is rule-based and the Fix agent / single-shot fixer use "
                               "prepared answers, so this table shows the pipeline and safety net working, not a "
                               "model's reasoning. Run `autoqa eval demo_app` with an API key for the real comparison.")
                  if offline else f"Model: {llm}."}
    (run_out / "evaluation.json").write_text(json.dumps(evaluation, indent=1))
    md = ["| System | Bugs found | Fixed correctly | Bad patches shipped | Browser actions | Notes |",
          "|---|---|---|---|---|---|"] + [f"| {r['system']} | {r['found']} | {r['fixed']} | {r['bad']} | {r['actions']} | {r['note']} |"
                                         for r in evaluation["rows"]]
    (run_out / "evaluation.md").write_text("\n".join(md) + f"\n\n{evaluation['footnote']}\n")
    trace = json.loads((run_out / "explorer_trace.json").read_text())
    write_reports(run_out, res["summary"], res["findings"], res["after"] or [], trace, events.EVENTS, evaluation)
    print("\n" + "\n".join(md) + "\n")
    say("AutoQA", f"Evaluation saved: {run_out / 'evaluation.md'} and in report.html")
    return evaluation
