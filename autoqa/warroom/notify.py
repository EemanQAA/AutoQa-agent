"""Alerts after a run: Slack (incoming webhook) and a generic JSON webhook (use it to trigger an n8n workflow).

  SLACK_WEBHOOK_URL   https://hooks.slack.com/services/...
  AUTOQA_WEBHOOK_URL  e.g. your n8n Webhook node URL (see integrations/n8n_autoqa_workflow.json)
"""
import os

import requests

from ..core.events import say


def message(summary, branch=None):
    s = summary
    text = (f"*AutoQA* finished on *{s['target']}*: {s['bugs_found']} bugs found, {s['fixed']} fixed and verified"
            + (f", {s['bugs_after_fix']} left after re-test" if s.get("bugs_after_fix") is not None else "")
            + f" ({s['seconds']}s).")
    if branch:
        text += f" Fixes are on branch `{branch}`."
    return text


def send(summary, report_path, branch=None):
    payload = {"summary": summary, "report": str(report_path), "branch": branch, "text": message(summary, branch)}
    slack = os.environ.get("SLACK_WEBHOOK_URL")
    hook = os.environ.get("AUTOQA_WEBHOOK_URL")
    for name, url, body in (("Slack", slack, {"text": payload["text"]}), ("Webhook", hook, payload)):
        if not url:
            continue
        try:
            r = requests.post(url, json=body, timeout=10)
            say("AutoQA", f"{name} alert sent (HTTP {r.status_code})")
        except requests.RequestException as e:
            say("AutoQA", f"{name} alert failed: {e}", "bad")
