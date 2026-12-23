"""Sweep (Person 1): a systematic, non-AI pass that tries a fixed list of edge cases on every field.

It complements the reasoning Explorer agent: cheap, exhaustive, and a baseline to compare against.

Every browser action gets its own request ID, sent as the X-Request-ID header.
The app writes that ID into its logs, so each failure can be traced to the code.
"""
import uuid
from collections import deque
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright

from ..core.events import say
from .browser import DISABLE_VALIDATION_JS, fuzzable, valid_value

# Inputs a careful human tester would try on every text field.
EDGE_VALUES = [
    "", "   ", "abc", "-1", "0", "(", "[", "a" * 300,
    "no-at-sign", "999", "31/12/2026", "' OR '1'='1", "<script>alert(1)</script>",
]
QUICK_EDGE_VALUES = ["", "abc", "(", "no-at-sign"]

EXTRACT_FORMS_JS = """
() => Array.from(document.forms).map((f, i) => ({
  index: i,
  action: new URL(f.getAttribute('action') || location.href, location.href).href,
  method: (f.getAttribute('method') || 'get').toLowerCase(),
  fields: Array.from(f.elements).filter(e => e.name).map(e => ({
    name: e.name, tag: e.tagName.toLowerCase(), type: (e.type || 'text').toLowerCase(),
    value: e.value || '', placeholder: e.placeholder || '', label: (e.closest('label') || {}).innerText || '', options: e.tagName === 'SELECT' ? Array.from(e.options).map(o => o.value) : []
  }))
}))
"""

def new_rid(prefix="qa"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Sweep:
    def __init__(self, base_url, out_dir, max_pages=30, quick=False):
        self.base = base_url.rstrip("/")
        self.out = Path(out_dir)
        (self.out / "screens").mkdir(parents=True, exist_ok=True)
        self.max_pages = max_pages
        self.edges = QUICK_EDGE_VALUES if quick else EDGE_VALUES
        self.failures = []
        self.actions = 0

    # ---------- public ----------

    def run(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
            try:
                forms = self._crawl(browser)
                self._test_forms(browser, forms)
            finally:
                browser.close()
        say("Sweep", f"Done: {self.actions} actions, {len(self.failures)} failing actions recorded")
        return self.failures

    # ---------- crawling ----------

    def _crawl(self, browser):
        say("Sweep", f"Opening {self.base} and mapping the app")
        ctx = browser.new_context()
        page = ctx.new_page()
        seen, queue, forms = set(), deque([self.base + "/"]), {}
        while queue and len(seen) < self.max_pages:
            url = queue.popleft()
            if url in seen:
                continue
            seen.add(url)
            rid = new_rid("crawl")
            ctx.set_extra_http_headers({"X-Request-ID": rid})
            console = self._watch_console(page)
            resp = page.goto(url)
            self.actions += 1
            status = resp.status if resp else 0
            path = urlparse(url).path
            if status >= 500 or console:
                self._record(page, rid, status, console, f"Opened page {path}",
                             steps=[{"method": "GET", "path": path, "data": {}}], state="fresh")
                continue
            for href in page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)"):
                href = href.split("#")[0]
                if urlparse(href).netloc == urlparse(self.base).netloc and href not in seen:
                    queue.append(href)
            for f in page.evaluate(EXTRACT_FORMS_JS):
                key = (urlparse(f["action"]).path, f["method"], tuple(x["name"] for x in f["fields"]))
                if key not in forms:
                    f["page_url"] = url
                    forms[key] = f
        ctx.close()
        say("Sweep", f"Mapped {len(seen)} pages and {len(forms)} distinct forms: "
            + ", ".join(f"{f['method'].upper()} {urlparse(f['action']).path}" for f in forms.values()))
        return list(forms.values())

    # ---------- form testing ----------

    def _test_forms(self, browser, forms):
        terminal = ("pay", "order", "checkout", "buy")
        post_forms = [f for f in forms if f["method"] == "post"
                      and not any(t in urlparse(f["action"]).path.lower() for t in terminal)]
        stateful = []
        for form in forms:
            path = urlparse(form["action"]).path
            # a crash with all-valid values means an early failure may hide later code: retry with state
            if self._run_case(browser, form, None, None, [], "fresh"):
                stateful.append(form)
            for field in filter(fuzzable, form["fields"]):
                say("Sweep", f"testing {form['method'].upper()} {path} field '{field['name']}' "
                    f"with {len(self.edges)} edge-case inputs")
                for value in self.edges:
                    self._run_case(browser, form, field["name"], value, [], "fresh")
        for form in stateful:
            path = urlparse(form["action"]).path
            say("Sweep", f"{path} crashed even with valid input: retrying it after using the app normally")
            warm = [w for w in post_forms if w is not form]
            for field in filter(fuzzable, form["fields"]):
                for value in self.edges:
                    self._run_case(browser, form, field["name"], value, warm, "warmed")

    def _run_case(self, browser, form, field_name, value, warm, state):
        ctx = browser.new_context()
        ctx.set_default_timeout(10000)
        page = ctx.new_page()
        steps = []
        try:
            for w in warm:
                values = {f["name"]: valid_value(f) if fuzzable(f) else f["value"] for f in w["fields"]}
                self._submit(ctx, page, w, values, new_rid("warm"))
                steps.append(self._step(w, values))
            values = {f["name"]: valid_value(f) if fuzzable(f) else f["value"] for f in form["fields"]}
            if field_name:
                values[field_name] = value
            rid = new_rid()
            console = self._watch_console(page)
            status = self._submit(ctx, page, form, values, rid)
            steps.append(self._step(form, values))
            shown = "valid values" if not field_name else \
                f"{field_name}=" + (repr(value) if len(value) < 30 else repr(value[:20] + "..."))
            desc = (f"Submitted {form['method'].upper()} {urlparse(form['action']).path} "
                    f"with {shown}" + (" after normal use of the app" if warm else ""))
            if status >= 500 or console:
                self._record(page, rid, status, console, desc, steps, state, field_name, value)
                return True
            return False
        except Exception as e:  # a broken page should not stop the run
            say("Sweep", f"Action failed in the browser: {e}", "bad")
        finally:
            ctx.close()

    def _submit(self, ctx, page, form, values, rid):
        ctx.set_extra_http_headers({"X-Request-ID": rid + "-page"})
        page.goto(form["page_url"])
        page.evaluate(DISABLE_VALIDATION_JS, form["index"])
        el = page.locator("form").nth(form["index"])
        for f in form["fields"]:
            if not fuzzable(f):
                continue
            loc = el.locator(f'[name="{f["name"]}"]').first
            if f["tag"] == "select":
                loc.select_option(values[f["name"]])
            else:
                loc.fill(values[f["name"]])
        ctx.set_extra_http_headers({"X-Request-ID": rid})
        with page.expect_navigation() as nav:
            submit = el.locator('[type="submit"], button').first
            if submit.count():
                submit.click()
            else:
                el.evaluate("f => f.submit()")
        self.actions += 1
        resp = nav.value
        return resp.status if resp else 0

    # ---------- helpers ----------

    @staticmethod
    def _step(form, values):
        return {"method": form["method"].upper(), "path": urlparse(form["action"]).path, "data": dict(values)}

    @staticmethod
    def _watch_console(page):
        errors = []
        # "Failed to load resource" just repeats an HTTP status we already check (e.g. a missing favicon)
        page.on("console", lambda m: errors.append(m.text)
                if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        return errors

    def _record(self, page, rid, status, console, desc, steps, state, field=None, value=None):
        shot = self.out / "screens" / f"{rid}.png"
        try:
            page.screenshot(path=str(shot))
        except Exception:
            shot = None
        self.failures.append({
            "request_id": rid, "status": status, "console_errors": console, "description": desc,
            "steps": steps, "state": state, "field": field, "value": value,
            "screenshot": str(shot.relative_to(self.out)) if shot else None,
            "found_by": "Sweep", "kind": "crash", "viewport": "desktop",
        })
        say("Sweep", f"FAILURE ({status}) {desc}  [request {rid}]", "bad")
