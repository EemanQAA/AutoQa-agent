"""AutoQA command line.

  python -m autoqa ui                                     web page: start runs with a button, watch live
  python -m autoqa run demo_app --offline --dashboard     full loop, no API key, live dashboard
  python -m autoqa run demo_app                           full loop with a real model (AUTOQA_PROVIDER + key)
  python -m autoqa run demo_app --report "checkout feels broken on mobile sometimes"
  python -m autoqa run path/to/app --apply --pr           commit verified fixes to a branch and open a PR
  python -m autoqa eval demo_app --offline                score against the answer key and the baselines
  python -m autoqa replay autoqa_runs/<run>               replay a finished run on the dashboard
  python -m autoqa scan https://site --i-have-permission  black-box mode: find bugs on any site (no fixing)
  python -m autoqa login https://site                     log in yourself once; reuse with --auth auth.json
"""
import argparse
import sys
from pathlib import Path

from . import pipeline


def cmd_run(a):
    opts = pipeline.Options(offline=a.offline, provider=a.provider, model=a.model, bug_report=a.report,
                            explorer_steps=a.explorer_steps, fix_steps=a.fix_steps, sweep=a.sweep,
                            no_fix=a.no_fix, no_hunt=a.no_hunt, retest=not a.no_retest, apply=a.apply,
                            pr=a.pr, dashboard=a.dashboard, port=a.port, out=a.out, auth=a.auth)
    pipeline.run(a.target, opts)
    if a.dashboard:
        _hold("The run is finished; the dashboard stays up until you press Ctrl+C.")


def cmd_eval(a):
    from .evaluate import evaluate
    evaluate(a.target, offline=a.offline, provider=a.provider, model=a.model, out=a.out)


def cmd_check_ai(a):
    from ..core.llm import LLM
    llm = LLM(a.provider)
    if a.models:
        print(f"Testing every {a.models} model your first {a.models} key can use (a few seconds each)...")
        works = []
        for r in llm.try_models(a.models):
            if r["ok"]:
                works.append(r["model"])
                print(f"  OK    {r['model']}  answered in {r['seconds']}s")
            else:
                print(f"  FAIL  {r['model']}  {r['error']}")
        if works:
            print(f"\nWorking right now: {', '.join(works)}")
            print(f'To always use one, put it in autoqa_keys.py, e.g.  AUTOQA_FALLBACK_MODEL = "{works[0]}"')
        print("AutoQA also remembers these results and tries working models first for the next hour.")
        return
    print(f"Testing {llm} ...")
    for r in llm.check():
        if r["ok"]:
            print(f"  OK    {r['model']}  answered in {r['seconds']}s  ({r['reply']!r})")
        else:
            print(f"  FAIL  {r['model']}  after {r['seconds']}s: {r['error']}")


def cmd_ui(a):
    from .dashboard import ui
    ui(a.port, a.out)


def cmd_replay(a):
    from .dashboard import replay
    replay(Path(a.run_dir), a.port, a.speed)


PERMISSION = ("Scanning submits forms with unusual inputs and can create data on the site. Only scan sites you own "
              "or have written permission to test, then re-run with --i-have-permission.")


def cmd_scan(a):
    if not a.i_have_permission:
        raise SystemExit(PERMISSION)
    from .blackbox import scan
    scan(a.url, a.out, offline=a.offline, provider=a.provider, model=a.model, report=a.report, auth=a.auth,
         steps=a.explorer_steps, sweep=a.sweep)


def cmd_login(a):
    from .auth import save_login
    save_login(a.url, a.save)


def _hold(msg):
    import time
    print(msg)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog="autoqa", description="AutoQA Agent: test, trace, fix.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="full loop on an app you own (needs autoqa.toml)")
    r.add_argument("target")
    r.add_argument("--offline", action="store_true", help="no API key: rule-based Explorer, scripted Fix agent")
    r.add_argument("--provider", help="gemini | groq | openai | openrouter | ollama | anthropic")
    r.add_argument("--model")
    r.add_argument("--report", help="a vague bug report to investigate first")
    r.add_argument("--explorer-steps", type=int, default=80)
    r.add_argument("--fix-steps", type=int, default=30)
    r.add_argument("--sweep", action="store_true", help="also run the systematic non-AI sweep")
    r.add_argument("--no-fix", action="store_true", help="find and trace only")
    r.add_argument("--no-hunt", action="store_true", help="skip pattern hunting")
    r.add_argument("--no-retest", action="store_true")
    r.add_argument("--apply", action="store_true", help="commit verified fixes to a new git branch in the target")
    r.add_argument("--pr", action="store_true", help="with --apply: push and open a GitHub PR (needs gh)")
    r.add_argument("--auth", help="saved login from `autoqa login`, for apps behind a login")
    r.add_argument("--dashboard", action="store_true", help="live war-room dashboard in your browser")
    r.add_argument("--port", type=int, default=8765)
    r.add_argument("--out", default="autoqa_runs")
    r.set_defaults(func=cmd_run)

    ev = sub.add_parser("eval", help="score AutoQA against the answer key and baselines")
    ev.add_argument("target")
    ev.add_argument("--offline", action="store_true")
    ev.add_argument("--provider")
    ev.add_argument("--model")
    ev.add_argument("--out", default="autoqa_runs")
    ev.set_defaults(func=cmd_eval)

    ck = sub.add_parser("check-ai", help="test your AI keys: one tiny request to each provider")
    ck.add_argument("--provider")
    ck.add_argument("--models", help="test every model of one provider, e.g. --models gemini")
    ck.set_defaults(func=cmd_check_ai)

    u = sub.add_parser("ui", help="open the web page: start runs with a button and watch them live")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--out", default="autoqa_runs")
    u.set_defaults(func=cmd_ui)

    rp = sub.add_parser("replay", help="replay a finished run on the dashboard (a backup for live demos)")
    rp.add_argument("run_dir")
    rp.add_argument("--speed", type=float, default=4.0)
    rp.add_argument("--port", type=int, default=8765)
    rp.set_defaults(func=cmd_replay)

    s = sub.add_parser("scan", help="black-box mode: any URL you have permission to test")
    s.add_argument("url")
    s.add_argument("--i-have-permission", action="store_true")
    s.add_argument("--offline", action="store_true", help="rule-based Explorer instead of a model")
    s.add_argument("--provider")
    s.add_argument("--model")
    s.add_argument("--report", help="a vague bug report to investigate first")
    s.add_argument("--auth", help="saved login from `autoqa login` (e.g. auth.json)")
    s.add_argument("--explorer-steps", type=int, default=80)
    s.add_argument("--sweep", action="store_true", help="also run the systematic sweep (not with --auth)")
    s.add_argument("--out", default="autoqa_runs")
    s.set_defaults(func=cmd_scan)

    lg = sub.add_parser("login", help="log in yourself in a browser window and save the session for --auth")
    lg.add_argument("url")
    lg.add_argument("--save", default="auth.json")
    lg.set_defaults(func=cmd_login)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())