"""Shared event feed and live state.

Every agent calls say() to narrate, and update() / bug() to change the live state.
The terminal prints the feed, the dashboard streams it, and the report and replay
mode read the saved events.jsonl file.
"""
import json
import threading
import time

COLORS = {
    "Explorer": "\033[36m", "Planner": "\033[36m", "Sweep": "\033[36m", "Detective": "\033[35m",
    "FixAgent": "\033[33m", "Verifier": "\033[32m", "Hunter": "\033[34m", "AutoQA": "\033[1m",
}
RESET = "\033[0m"

EVENTS = []
STATE = {
    "phase": "starting", "target": "", "mode": "", "coverage": None, "coverage_files": {},
    "actions": 0, "current_action": "", "bugs": {}, "counters": {}, "waiting": None,
}
_lock = threading.Lock()
_start = time.time()
_log_file = None
quiet = False


def set_log_file(path):
    global _log_file
    _log_file = open(path, "a", encoding="utf-8")


def _emit(ev):
    with _lock:
        ev["i"] = len(EVENTS)
        EVENTS.append(ev)
        if _log_file:
            _log_file.write(json.dumps(ev, default=str) + "\n")
            _log_file.flush()


def elapsed():
    return round(time.time() - _start, 1)


def say(agent, message, level="info", kind="say", **extra):
    """kind: say | thought | action | observation | hypothesis | verdict"""
    _emit({"t": elapsed(), "agent": agent, "message": message, "level": level, "kind": kind, **extra})
    if quiet:
        return
    color = "\033[31m" if level == "bad" else COLORS.get(agent, "")
    prefix = {"thought": "Thought: ", "action": "-> ", "observation": "   <- ", "hypothesis": "Hypothesis: "}.get(kind, "")
    text = message if len(message) < 400 else message[:400] + " ..."
    print(f"{color}[{elapsed():6.1f}s] {agent:<9}{RESET} {prefix}{text}", flush=True)


def update(**fields):
    with _lock:
        STATE.update(fields)
    if set(fields) != {"waiting"}:          # the "AI is thinking" timer changes too often to log
        _emit({"t": elapsed(), "kind": "state", "fields": fields})


def bug(bug_id, **fields):
    """Create or update a bug card on the dashboard (status: found, traced, fixing, verified, not_fixed...)."""
    with _lock:
        card = STATE["bugs"].setdefault(bug_id, {"id": bug_id})
        card.update(fields)
        snapshot = dict(card)
    _emit({"t": elapsed(), "kind": "bug", "bug": snapshot})


def reset_state():
    """Fresh live state for a new run (the event list keeps growing so open dashboards stay in sync)."""
    with _lock:
        STATE.update(phase="starting", coverage=None, coverage_files={}, actions=0, current_action="",
                     bugs={}, counters={}, summary=None, report=None, waiting=None)


def snapshot():
    with _lock:
        return json.loads(json.dumps(STATE, default=str))
