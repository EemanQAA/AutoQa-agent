"""Explorer agent (Person 1): explores the app in a real browser and decides what to test next.

It sees each page (text, links, forms), sees code coverage (which functions have never run),
and chooses its next action. Crashes are recorded automatically; wrong-but-not-crashing
results are reported with report_bug after the agent reads the page.
"""
from ..core import events
from ..core.agent import Agent, Tool
from .browser import BrowserSession, fuzzable
from .coverage_view import summarize

SYSTEM = """You are the Explorer agent in AutoQA, an autonomous QA team. You test a web app in a real
browser like a sharp human tester, to find bugs before users do.

How to work:
- Map the app first: open the home page and follow links, so you know every page and form.
- Use get_coverage to see which functions have never run. Aim your tests at that code.
- Attack every form field with edge cases: empty, spaces, text in number fields, negative/zero/huge
  numbers, missing '@' in emails, special characters like ( [ ', very long text, wrong date formats.
  Change one field at a time; fields you leave out are filled with valid values for you.
- Single-page apps: views often open with buttons, not links. Use click_button to open them (pass the
  same buttons as `via` to submit_form later). Inputs outside a <form> are listed as forms too.
- Forms with a CAPTCHA are off-limits: never try to get past one.
- If a form crashes even with valid values, an earlier problem may hide others: call new_session
  with warm_up=true (it adds items to the cart, logs in, etc.) and test that form again.
- Crashes (HTTP 500, JavaScript errors) are recorded automatically. Also READ the pages: if the app
  shows a wrong result without crashing (wrong product, wrong total), call report_bug.
- Don't repeat tests you already ran. Finish when coverage stops growing and you have tried the
  edge cases on every field, or when your step budget is nearly used."""


def page_view(page):
    """Compact page description for the model."""
    if not page:
        return {}
    return {
        "url": page.get("url"), "h1": page.get("h1"), "text": page.get("text", "")[:300],
        "links": [f"{l['text']} -> {l['path']}" for l in page.get("links", [])][:25],
        "forms": [{"index": f["index"], "method": f["method"].upper(), "action": f["action"],
                   "captcha": f.get("captcha", False),
                   "fields": [f"{x['name']} ({x['type']}{', ' + x['placeholder'] if x['placeholder'] else ''})"
                              for x in f["fields"] if fuzzable(x)]} for f in page.get("forms", [])],
        "buttons": [b["text"] for b in page.get("buttons", [])][:20],
        "captcha_on_page": page.get("captcha", False),
    }


def build_tools(session: BrowserSession, server, cfg, use_coverage):
    use_coverage = use_coverage and cfg is not None
    state = {"warm": False}

    def mode():
        return "warmed" if state["warm"] else "fresh"

    def nav_result(res):
        if "error" in res:
            return res
        out = {"summary": res["summary"], "status": res["status"], "crashed": res["crashed"],
               "request_id": res["request_id"], "page": res["page"]}
        if "filled" in res:
            out["filled"] = res["filled"]
        return out

    def open_page(path):
        return nav_result(session.open(path, state=mode()))

    def click_link(text):
        return nav_result(session.click_link(text))

    def submit_form(form, values=None, page=None, via=None):
        if page:
            session.reach(page, via or [], state=mode())
        return nav_result(session.submit(int(form), values or {}, state=mode()))

    def click_button(text):
        return nav_result(session.click_button(text, state=mode()))

    def new_session(warm_up=False, skip_action=None):
        session.new_session()
        state["warm"] = bool(warm_up)
        done = session.warm_up(skip_action) if warm_up else []
        return {"summary": "New browser session" + (f", used the app normally: {', '.join(done)}" if done else " (empty)"),
                "warmed_up_with": done}

    def set_viewport(device):
        session.set_viewport(device)
        return {"summary": f"Viewport set to {session.viewport}"}

    def list_forms():
        forms = list(session.forms.values())
        return {"summary": f"{len(forms)} distinct forms seen so far", "forms": forms}

    def get_coverage():
        cov = summarize(server.dump_coverage(), cfg) if use_coverage else None
        if not cov:
            return {"summary": "Coverage is not available (black-box mode: no access to the server code)"}
        events.update(coverage=cov["overall"], coverage_files=cov["files"])
        return {"summary": f"Coverage {cov['overall']}% ({len(cov['never_run'])} functions never run)",
                "overall": cov["overall"], "files": cov["files"], "never_run": cov["never_run"][:15],
                "least_covered": [f"{f['file']}:{f['function']} {f['pct']}%" for f in cov["least_covered"]]}

    def report_bug(title, expected, actual, expect_text=None):
        return session.report_functional(title, expected, actual, expect_text)

    return [
        Tool("open_page", "Open a page by path, e.g. '/' or '/cart'.", {"path": "path on the site"}, open_page),
        Tool("click_link", "Click a link on the current page by its visible text.", {"text": "link text"}, click_link),
        Tool("click_button", "Click a button that is not part of a form (opens views, tabs, menus).",
             {"text": "button text"}, click_button),
        Tool("submit_form", "Fill and submit a form (or a group of inputs with its button). Unlisted fields get valid values.",
             {"form": "form index on the page", "values": "object of field name -> value to test",
              "page": "optional: open this path first", "via": "optional: buttons to click after opening it"},
             submit_form),
        Tool("new_session", "Start a fresh browser session (empty cart, logged out).",
             {"warm_up": "true to first use the app normally (add to cart, log in...)",
              "skip_action": "optional form action to leave out of the warm-up"}, new_session),
        Tool("set_viewport", "Switch the browser size.", {"device": "'mobile' or 'desktop'"}, set_viewport),
        Tool("list_forms", "Every distinct form seen so far, with the page it is on and its index there.", {}, list_forms),
        Tool("get_coverage", "Which parts of the server code have run so far.", {}, get_coverage),
        Tool("report_bug", "Report a WRONG RESULT you noticed on the page (not needed for crashes).",
             {"title": "short title", "expected": "what should be shown", "actual": "what was shown",
              "expect_text": "optional text that should appear on the page once fixed"}, report_bug),
    ]


class _ObsAdapter:
    """Gives the model compact pages while scripted brains still get the full observation."""

    def __init__(self, brain, compact):
        self.brain, self.compact = brain, compact

    def start(self, *a):
        self.brain.start(*a)

    def decide(self, obs):
        if self.compact and isinstance(obs, dict) and "page" in obs:
            obs = dict(obs, page=page_view(obs["page"]))
        return self.brain.decide(obs)


def run_explorer(server, cfg, out, brain, compact_pages, use_coverage=True, goal=None, plan=None,
                 max_steps=80, viewport="desktop", auth_state=None):
    session = BrowserSession(server.url, out, auth_state=auth_state)
    if viewport != "desktop":
        session.set_viewport(viewport)
    tools = build_tools(session, server, cfg, use_coverage)
    agent = Agent("Explorer", SYSTEM, tools, _ObsAdapter(brain, compact_pages), max_steps=max_steps,
                  finish_doc="summary: what you covered and found")
    task = f"Test the web app at {server.url}. You have {max_steps} steps."
    if goal:
        task += f"\n\nA user reported this problem, focus on it first:\n\"{goal}\""
    if plan:
        task += "\n\nTest plan from the Planner:\n" + "\n".join(f"- {s}" for s in plan.get("steps", []))
    try:
        result = agent.run(task)
    finally:
        session.close()
    return {"failures": session.failures, "actions": session.actions, "trace": agent.trace,
            "summary": result.get("summary", ""), "forms": list(session.forms.values())}
