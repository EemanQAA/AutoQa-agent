"""Live war-room dashboard (Person 3).

  --dashboard          serves http://127.0.0.1:8765 during a run
  autoqa replay DIR    replays a finished run's events.jsonl at N x speed (backup for live demos)

The page polls /state and /events; the browser panel shows the Explorer's live screenshot.
"""
import json
import os
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, request, send_file
from werkzeug.serving import make_server

from ..core import events

PAGE = Path(__file__).with_name("dashboard.html")


RUN = {"thread": None}


def _out(default):
    return Path(events.STATE.get("out") or default).resolve()


def _app(out_dir, live=True, control=False):
    app = Flask(__name__)

    @app.route("/")
    def index():
        return PAGE.read_text()

    @app.route("/state")
    def state():
        snap = events.snapshot()
        snap["now"] = events.elapsed()
        return jsonify(snap)

    @app.route("/events")
    def evts():
        since = int(request.args.get("since", 0))
        return jsonify([e for e in events.EVENTS[since:since + 400] if e.get("kind") != "state"] +
                       [{"next": min(len(events.EVENTS), since + 400)}])

    @app.route("/live.png")
    def live_png():
        p = _out(out_dir) / "live.png"
        if not live:
            return "", 204
        return send_file(p, mimetype="image/png", max_age=0) if p.exists() else ("", 204)

    @app.route("/screens/<name>")
    def screens(name):
        p = _out(out_dir) / "screens" / Path(name).name
        return send_file(p, mimetype="image/png") if p.exists() else ("", 404)

    @app.route("/report")
    def report():
        p = events.STATE.get("report")
        return send_file(Path(p).resolve()) if p and Path(p).exists() else ("No report yet", 404)

    @app.route("/control")
    def control_info():
        running = bool(RUN["thread"] and RUN["thread"].is_alive())
        targets = sorted(str(p.parent) for p in Path.cwd().glob("*/autoqa.toml")) if control else []
        import os
        from ..core.llm import PROVIDERS
        keys = [p for p, (_, var, _) in PROVIDERS.items() if var and os.environ.get(var)]
        return jsonify({"control": control, "running": running, "targets": targets, "keys": keys,
                        "provider": os.environ.get("AUTOQA_PROVIDER", "gemini"),
                        "fallback": os.environ.get("AUTOQA_FALLBACK_PROVIDER")})

    @app.route("/check-ai", methods=["POST"])
    def check_ai():
        provider = (request.get_json(force=True) or {}).get("provider") or None
        try:
            from ..core.llm import LLM
            return jsonify({"results": LLM(provider).check()})
        except SystemExit as e:
            return jsonify({"results": [], "error": str(e)})
        except Exception as e:
            return jsonify({"results": [], "error": f"{type(e).__name__}: {e}"})

    @app.route("/start", methods=["POST"])
    def start():
        if not control:
            return jsonify({"error": "This dashboard was opened for a single run"}), 400
        if RUN["thread"] and RUN["thread"].is_alive():
            return jsonify({"error": "A run is already in progress"}), 409
        body = request.get_json(force=True)
        report_text = (body.get("report") or "").strip() or None
        auth = (body.get("auth") or "").strip() or None
        if auth and not Path(auth).exists():
            return jsonify({"error": f"Saved login file not found: {auth}"}), 400
        if body.get("mode") == "url":
            url = (body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return jsonify({"error": "Enter a full URL starting with http:// or https://"}), 400
            if not body.get("permission"):
                return jsonify({"error": "Only scan sites you own or have written permission to test. "
                                         "Tick the permission box to confirm."}), 400
        if not body.get("offline"):
            # Keys come only from autoqa_keys.py or .env on this computer; the page never asks for one
            import os
            from ..core.llm import PROVIDERS
            provider = (body.get("provider") or os.environ.get("AUTOQA_PROVIDER") or "gemini").lower()
            key_var = PROVIDERS.get(provider, (None, None, None))[1]
            if key_var and not os.environ.get(key_var):
                return jsonify({"error": f"No {provider} key found. Paste it into autoqa_keys.py, restart "
                                         "`python -m autoqa ui`, or tick Offline."}), 400
        from .blackbox import scan
        from .pipeline import Options, run
        opts = Options(offline=bool(body.get("offline")), provider=body.get("provider") or None,
                       bug_report=report_text, out=out_dir, auth=auth)
        if not opts.offline and os.environ.get("AUTOQA_FULL_AI_RUN", "0") != "1":
            # Free AI tiers allow only a few requests a minute: an AI run from the page is a short demo run
            # (a few bugs found, traced and fixed in about 5-10 minutes). Offline runs stay complete.
            opts.explorer_steps, opts.fix_steps, opts.no_hunt, opts.retest = 15, 15, True, False
            events.say("AutoQA", "Quick AI run: 15 explorer steps, no pattern hunt or re-test "
                       "(free AI limits). Offline mode runs the full pipeline.")

        def go():
            try:
                if body.get("mode") == "url":
                    scan(body["url"].strip(), out_dir, offline=opts.offline, provider=opts.provider,
                         report=report_text, auth=auth)
                else:
                    run(body.get("target") or "demo_app", opts)
            except BaseException as e:  # show the problem on the page instead of a dead thread
                events.say("AutoQA", f"Run failed: {e}", "bad")
                events.update(phase="failed")
        RUN["thread"] = threading.Thread(target=go, daemon=True)
        RUN["thread"].start()
        return jsonify({"ok": True})

    return app


def ui(port=8765, out_dir="autoqa_runs"):
    """A web page to start runs and watch them live:  python -m autoqa ui"""
    import webbrowser
    events.update(phase="idle")
    url = start_dashboard(out_dir, port, control=True)
    print(f"AutoQA is running at {url}  (Ctrl+C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


def start_dashboard(out_dir, port=8765, live=True, control=False):
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1", port, _app(out_dir, live, control), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{port}"


def replay(run_dir, port=8765, speed=4.0):
    """Re-emit a saved run's events in real time (divided by speed) so the dashboard plays it back."""
    lines = (run_dir / "events.jsonl").read_text().splitlines()
    saved = [json.loads(l) for l in lines if l.strip()]
    events.quiet = True
    url = start_dashboard(run_dir, port, live=False)
    print(f"Replaying {len(saved)} events from {run_dir} at {speed}x on {url}  (Ctrl+C to stop)")
    start, t0 = time.time(), saved[0]["t"] if saved else 0
    try:
        for ev in saved:
            wait = (ev["t"] - t0) / speed - (time.time() - start)
            if wait > 0:
                time.sleep(min(wait, 3))
            if ev["kind"] == "state":
                events.update(**ev["fields"])
            elif ev["kind"] == "bug":
                b = dict(ev["bug"])
                events.bug(b.pop("id"), **b)
            else:
                ev = {k: v for k, v in ev.items() if k not in ("i",)}
                events._emit(ev)
        print("Replay finished; the dashboard stays up until Ctrl+C.")
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass