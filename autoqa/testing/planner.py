"""Planner (Person 1): turns a vague bug report into a concrete test plan for the Explorer.

  "checkout feels broken on mobile sometimes"
    -> focus: checkout, cart; viewport: mobile;
       steps: test checkout with an empty cart, with items, with odd coupon/city/date values...
"""
import re

from ..core import events

SYSTEM = """You are the Planner in AutoQA. A user sent a vague bug report about a web app.
Turn it into a short, concrete test plan for a browser-testing agent.
Reply with JSON only:
{"hypotheses": ["possible causes, 2-4 items"],
 "focus": ["1-4 lowercase keywords for the pages/forms to test, e.g. checkout, cart, login"],
 "viewport": "mobile" or "desktop",
 "steps": ["4-8 specific test steps"]}"""

MOBILE_WORDS = ("mobile", "phone", "iphone", "android", "tablet", "small screen")
AREAS = {
    "checkout": ["checkout", "cart"], "pay": ["checkout"], "order": ["checkout", "orders"],
    "cart": ["cart", "checkout"], "basket": ["cart", "checkout"], "login": ["login"], "sign": ["login"],
    "search": ["search"], "profile": ["profile"], "account": ["profile", "login"], "review": ["review"],
    "price": ["price"], "currency": ["price"], "coupon": ["checkout"], "product": ["product"],
}


def make_plan(report, llm=None):
    if llm:
        from ..core.llm import parse_json
        try:
            plan = parse_json(llm.complete(SYSTEM, f"Bug report: {report}", 1200))
            _announce(plan)
            return plan
        except Exception as e:
            events.say("Planner", f"Model plan failed ({e}); using the keyword planner", "bad")
    return offline_plan(report)


def offline_plan(report):
    text = report.lower()
    focus = []
    for word, areas in AREAS.items():
        if re.search(rf"\b{word}", text):
            focus += [a for a in areas if a not in focus]
    viewport = "mobile" if any(w in text for w in MOBILE_WORDS) else "desktop"
    sometimes = any(w in text for w in ("sometimes", "random", "occasionally", "intermittent"))
    steps = [f"Open the {a} page and submit its forms with valid values first" for a in focus[:3]]
    steps += ["Try every field with empty, blank, wrong-type and very long values",
              "Repeat the flow with an empty cart and with items already in the cart"]
    if sometimes:
        steps.append("'Sometimes' suggests it depends on state or input: vary the session state and inputs")
    if viewport == "mobile":
        steps.append("Run everything at a phone-sized viewport")
    plan = {"hypotheses": ["a form field is not validated on the server",
                           "the flow depends on session state (e.g. an empty cart)"]
                          + (["a layout or script problem specific to small screens"] if viewport == "mobile" else []),
            "focus": focus or ["home"], "viewport": viewport, "steps": steps}
    _announce(plan)
    return plan


def _announce(plan):
    events.say("Planner", f"Focus: {', '.join(plan.get('focus', []))} · viewport: {plan.get('viewport')}")
    for h in plan.get("hypotheses", []):
        events.say("Planner", f"Possible cause: {h}", kind="hypothesis")
    for s in plan.get("steps", []):
        events.say("Planner", f"Plan step: {s}")
