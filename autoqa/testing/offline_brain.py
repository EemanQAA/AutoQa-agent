"""Rule-based brain for the Explorer, used when no LLM is configured (--offline).

It is a fixed strategy, not a language model, but it makes its choices from what the tools
return: the links and forms it finds on each page, the coverage numbers, whether a form
crashes even with valid input, and whether a page's heading matches the link that led there.
It works on any server-rendered site, not just the demo shop.
"""
from collections import deque

from ..core.agent import act
from .browser import fuzzable, is_destructive

NUMERIC = ("qty", "quantity", "age", "rating", "page", "amount", "count", "size", "price", "stars")


def edge_values(field):
    name, ftype = field["name"].lower(), field["type"]
    if ftype == "number" or any(k in name for k in NUMERIC):
        return ["abc", "", "-1", "0", "999"]
    if ftype == "email" or "email" in name:
        return ["no-at-sign", "", "a@b@c"]
    if ftype == "date" or "date" in name:
        return ["", "31/12/2026", "abc"]
    if ftype == "password":
        return ["", "x" * 300]
    return ["", "   ", "abc", "(", "x" * 300]


def explorer_policy(plan=None):
    focus = [w.lower() for w in (plan or {}).get("focus", []) if w != "home"]
    if (plan or {}).get("viewport") == "mobile":
        yield act("The report mentions a phone, so I'll test with a phone-sized screen.", "set_viewport", device="mobile")

    # ---- 1. map the app ----
    obs = yield act("Start on the home page to see what the app offers.", "open_page", path="/")
    visited, queue, link_text = {"/"}, deque(), {}

    def enqueue(page):
        for l in page.get("links", []):
            path = l["path"].split("?")[0]
            if path not in visited and path not in queue:
                queue.append(path)
                if not l["nav"] and l["text"]:
                    link_text[path] = l["text"]

    if "page" not in obs:            # the start page did not load (site slow or unreachable)
        yield act(f"The start page could not be opened ({obs.get('error', 'no answer')}); stopping.", "finish")
        return
    enqueue(obs["page"])
    cov = yield act("Check how much server code the home page reached, as a baseline.", "get_coverage")
    start_cov = cov.get("overall")
    while queue:
        path = queue.popleft()
        visited.add(path)
        why = f"it is the '{link_text[path]}' link" if path in link_text else "it is linked from the menu"
        obs = yield act(f"Open {path} next, because {why} and I haven't mapped it yet.", "open_page", path=path)
        if "page" not in obs:
            continue
        page = obs["page"]
        enqueue(page)
        expected = link_text.get(path)
        if not obs["crashed"] and expected and page.get("h1") and expected.lower() not in page["h1"].lower() \
                and page["h1"].lower() not in expected.lower():
            yield act(f"I clicked '{expected}' but the page heading says '{page['h1']}'. That is a wrong result, "
                      "even though nothing crashed.", "report_bug",
                      title=f"Link '{expected}' opens the page for '{page['h1']}'",
                      expected=f"the '{expected}' page", actual=f"the '{page['h1']}' page", expect_text=expected)

    # single-page apps: views behind buttons (one level deep, never destructive buttons)
    for path in sorted(visited):
        obs = yield act(f"Look for buttons on {path} that open views without changing the URL.", "open_page", path=path)
        for b in [b for b in obs.get("page", {}).get("buttons", []) if not is_destructive(b["text"])]:
            yield act(f"Open {path} fresh, then press '{b['text']}' to see what view it reveals.", "open_page", path=path)
            res = yield act(f"Press '{b['text']}'.", "click_button", text=b["text"])
            new = [f["action"] for f in res.get("page", {}).get("forms", [])]
            if new:
                yield act(f"'{b['text']}' revealed input(s): {', '.join(new)}. I'll test them with the other forms.",
                          "list_forms")

    cov = yield act("The map is done. Check coverage again to see what code the forms must reach.", "get_coverage")
    never = ", ".join(c.split(":")[-1] for c in cov.get("never_run", [])[:5])
    listed = yield act(f"{_cov_text(cov, start_cov, never)} List every form I found while mapping.",
                       "list_forms")
    forms = listed.get("forms", [])
    locked = [f for f in forms if f.get("captcha")]
    if locked:
        yield act(f"{', '.join(f['action'] for f in locked)} has a CAPTCHA. I won't try to get past it; "
                  "I'll note it for a human and test everything else.", "list_forms")
    forms = [f for f in forms if not f.get("captcha")]
    if focus:
        forms = [f for f in forms if any(k in (f["action"] + f["page"]).lower() for k in focus)] or forms
    forms.sort(key=lambda f: -sum(1 for x in f["fields"] if fuzzable(x)))

    # ---- 2. attack each form ----
    stateful = []
    for f in forms:
        idx, page = f["index"], f["page"]
        base = yield act(f"First, submit {f['method'].upper()} {f['action']} with all-valid values, to know what "
                         "'working' looks like.", "submit_form", form=idx, page=page, via=f.get("via"), values={})
        if base.get("crashed"):
            stateful.append(f)
        for field in [x for x in f["fields"] if fuzzable(x)]:
            for v in edge_values(field):
                yield act(f"Try {field['name']}={v[:20]!r} on {f['action']}: a careful tester checks how the server "
                          "handles it.", "submit_form", form=idx, page=page, via=f.get("via"), values={field["name"]: v})
        note = (" It crashed even with valid input, so an early failure may hide other bugs; I'll come back to it "
                "after using the app normally." if base.get("crashed") else "")
        yield act(f"Done with {f['action']}. Has coverage moved?{note}", "get_coverage")

    # ---- 3. stateful retry ----
    for f in stateful:
        for field in [x for x in f["fields"] if fuzzable(x)]:
            for v in edge_values(field):
                yield act(f"Start a session that has already used the app normally, so {f['action']} has real state.",
                          "new_session", warm_up=True, skip_action=f["action"])
                yield act(f"With state built up, try {field['name']}={v[:20]!r} on {f['action']}.",
                          "submit_form", form=f["index"], page=f["page"], via=f.get("via"), values={field["name"]: v})
    cov = yield act("All forms tested. Final coverage check.", "get_coverage")
    yield act("Finished." + (f" Final coverage {cov['overall']}%." if cov.get("overall") is not None else ""), "finish",
              summary=f"Mapped {len(visited)} pages, tested {len(forms)} forms"
                      + (f", coverage {start_cov}% -> {cov['overall']}%." if cov.get("overall") is not None else "."))


def _cov_text(cov, start, never):
    if cov.get("overall") is None:
        return "No coverage data in black-box mode, so I'll test every form I found."
    return (f"Coverage is {cov['overall']}% (it was {start}% after the home page). Functions never run include "
            f"{never}. They sit behind forms.")