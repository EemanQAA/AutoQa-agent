"""Black-box mode: any site you have permission to test, with the Explorer agent.

No server logs or code, so bugs are found and reported (with screenshots and steps), not fixed.
Works with single-page apps, can reuse a saved login (`autoqa login`), and skips CAPTCHA-protected forms.
"""
from datetime import datetime
from pathlib import Path

from ..core import events
from ..core.agent import LLMBrain, ScriptedBrain
from ..core.events import say
from ..testing.explorer_agent import run_explorer
from ..testing.offline_brain import explorer_policy
from ..testing.planner import make_plan
from .report import write_reports


class _RemoteSite:
    """Stands in for AppServer: a site we don't run, so there is no coverage."""

    def __init__(self, url):
        self.url = url.rstrip("/")

    def dump_coverage(self):
        return None


def scan(url, out_dir="autoqa_runs", offline=True, provider=None, model=None, report=None, auth=None,
         steps=80, sweep=False):
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(out_dir).resolve() / f"scan-{ts}"
    out.mkdir(parents=True, exist_ok=True)
    events.reset_state()
    events.set_log_file(out / "events.jsonl")
    llm = None
    if not offline:
        from ..core.llm import LLM
        llm = LLM(provider, model)
    mode = f"black-box · {llm}" if llm else "black-box · offline (rule-based Explorer)"
    events.update(target=url, mode=mode, run=ts, out=str(out), phase="exploring")
    say("AutoQA", f"Black-box scan of {url}: no access to logs or code, so bugs are reported, not fixed")
    if auth:
        say("AutoQA", f"Using the saved login in {Path(auth).name}")

    plan = make_plan(report, llm) if report else None
    brain = LLMBrain(llm) if llm else ScriptedBrain(explorer_policy, plan)
    res = run_explorer(_RemoteSite(url), None, out, brain, compact_pages=bool(llm), use_coverage=False,
                       goal=report, plan=plan, max_steps=steps if llm else 5000,
                       viewport=(plan or {}).get("viewport", "desktop"), auth_state=auth)
    failures = res["failures"]
    actions = res["actions"]
    if sweep and not auth:
        from ..testing.sweep import Sweep
        sw = Sweep(url, out)
        failures += sw.run()
        actions += sw.actions

    # Without server logs, group failures by the request that failed and the field that was changed
    groups = {}
    for f in failures:
        last = f["steps"][-1] if f["steps"] else {"method": "?", "path": "?"}
        key = (f["kind"], last["method"], last["path"], f.get("field")) if f["kind"] == "crash" else (f["description"],)
        if key in groups:
            groups[key]["occurrences"] += 1
        else:
            groups[key] = dict(f, occurrences=1)
    findings = []
    for i, f in enumerate(groups.values(), 1):
        exc = "Wrong result" if f["kind"] == "functional" else \
            (f"HTTP {f['status']}" if f["status"] >= 400 else "Browser error")
        fd = dict(f, id=f"BUG-{i}", status="reported", trace={
            "file": None, "function": None, "request_id": f["request_id"], "log_lines": [],
            "exc_type": exc, "exc_msg": "; ".join(f["console_errors"])[:300] or f.get("actual", "")})
        findings.append(fd)
        events.bug(fd["id"], status="reported", title=f"{exc}: {f['description'][:60]}", found_by=f.get("found_by"))
    summary = {"target": url, "run": ts, "mode": mode, "actions": actions, "coverage": None,
               "failing_actions": len(failures), "bugs_found": len(findings), "found_by_explorer": len(findings),
               "found_by_hunt": 0, "found_by_retest": 0, "fixed": 0, "already_fixed": 0, "not_fixed": 0,
               "rejected_submissions": 0, "rejected_hypotheses": 0, "bugs_after_fix": None,
               "seconds": events.elapsed(), "plan": plan, "bug_report": report}
    _, html = write_reports(out, summary, findings, [], res["trace"], events.EVENTS)
    events.update(phase="done", summary=summary, report=str(html))
    say("AutoQA", f"Found {len(findings)} distinct problems in {actions} browser actions. Report: {html}")
    return findings
