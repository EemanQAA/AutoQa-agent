"""BrowserSession: the Explorer's hands and eyes.

Wraps Playwright so every action
  - carries a fresh request ID (X-Request-ID header) that the app writes into its log,
  - is recorded as HTTP steps (page loads AND background API calls), so any failure can be replayed later,
  - updates the live screenshot shown on the dashboard,
  - is checked for failure (HTTP 5xx on the page or on any API call, or JavaScript errors).

Works on classic sites (forms that load a new page) and single-page apps (inputs without a <form>,
buttons instead of links, fetch/XHR calls). Can reuse a saved login (see `autoqa login`), and
detects CAPTCHAs, which it never tries to solve.
"""
import json
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from playwright.sync_api import sync_playwright

from ..core import events

SUMMARY_JS = """
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) &&
                   getComputedStyle(e).visibility !== 'hidden';
  const inNav = e => !!e.closest('nav, header');
  const CAPTCHA = '.g-recaptcha, .h-captcha, .cf-turnstile, iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], [data-sitekey]';
  const hasCaptcha = el => !!(el.querySelector && el.querySelector(CAPTCHA));
  const fieldOf = e => {
    const key = e.name || e.id || e.placeholder || e.getAttribute('aria-label') || '';
    const sel = e.name ? `[name="${e.name}"]` : e.id ? `#${CSS.escape(e.id)}` :
                e.placeholder ? `[placeholder="${e.placeholder}"]` : '';
    return {name: key, sel, type: (e.type || 'text').toLowerCase(), tag: e.tagName.toLowerCase(),
      placeholder: e.placeholder || '', value: e.type === 'hidden' ? e.value : '',
      label: (e.closest('label') || {}).innerText ? e.closest('label').innerText.trim().slice(0, 40) : '',
      options: e.tagName === 'SELECT' ? Array.from(e.options).map(o => o.value) : []};
  };
  const links = [], seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    if (!vis(a)) continue;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin) continue;
    const key = u.pathname + u.search;
    if (seen.has(key)) continue; seen.add(key);
    links.push({text: a.innerText.trim().slice(0, 60), path: key, nav: inNav(a)});
  }
  // real <form> elements (index = position in document.forms)
  const forms = [];
  Array.from(document.forms).forEach((f, i) => {
    if (!vis(f)) return;
    forms.push({index: i, kind: 'form',
      action: new URL(f.getAttribute('action') || location.href, location.href).pathname,
      method: (f.getAttribute('method') || 'get').toLowerCase(),
      button: ((f.querySelector('[type=submit], button') || {}).innerText || '').trim(),
      captcha: hasCaptcha(f), fields: Array.from(f.elements).filter(e => (e.name || e.id) && vis(e) || e.type === 'hidden').map(fieldOf)});
  });
  // inputs outside any form (single-page apps): group each with the nearest button around it
  const groups = new Map();
  for (const e of document.querySelectorAll('input, textarea, select')) {
    if (e.form || !vis(e) || ['hidden','submit','button','reset','checkbox','radio','file'].includes(e.type)) continue;
    let c = e.parentElement;
    while (c && c !== document.body && !Array.from(c.querySelectorAll('button')).some(b => vis(b) && !b.form && !inNav(b))) c = c.parentElement;
    if (!c) continue;
    if (!groups.has(c)) groups.set(c, []);
    groups.get(c).push(e);
  }
  const groupButtons = new Set();
  let k = 0;
  for (const [c, inputs] of groups) {
    const btn = Array.from(c.querySelectorAll('button')).find(b => vis(b) && !b.form && !inNav(b));
    groupButtons.add(btn);
    const label = btn.innerText.trim();
    const twins = Array.from(document.querySelectorAll('button')).filter(b => vis(b) && b.innerText.trim() === label);
    forms.push({index: 1000 + k++, kind: 'js', action: location.pathname + ' [' + label.slice(0, 30) + ']',
      method: 'js', button: label.slice(0, 40), button_nth: twins.indexOf(btn), captcha: hasCaptcha(c),
      fields: inputs.map(fieldOf)});
  }
  // other clickable buttons (views, tabs, menus) that are not part of a form
  const buttons = Array.from(document.querySelectorAll('button, [role=button]'))
    .filter(b => vis(b) && !b.form && !groupButtons.has(b) && b.innerText.trim())
    .map(b => ({text: b.innerText.trim().slice(0, 40), nav: inNav(b)}));
  const h1 = document.querySelector('h1');
  const main = document.body.cloneNode(true);
  main.querySelectorAll('nav, script, style, form').forEach(n => n.remove());
  return {title: document.title, h1: h1 ? h1.innerText.trim() : '', captcha: !!document.querySelector(CAPTCHA),
          text: document.body.innerText.replace(/\\s+/g, ' ').trim().slice(0, 600), links, forms, buttons};
}
"""

DISABLE_VALIDATION_JS = """
(i) => { const f = document.forms[i]; f.noValidate = true;
  for (const e of f.elements) {
    if (['email','number','url','tel','date','datetime-local','time'].includes(e.type)) e.type = 'text';
    ['required','min','max','maxlength','pattern'].forEach(a => e.removeAttribute(a)); } }
"""
LOOSEN_FIELD_JS = """
e => { if (['email','number','url','tel','date','datetime-local','time'].includes(e.type)) e.type = 'text';
       ['required','min','max','maxlength','pattern'].forEach(a => e.removeAttribute(a)); }
"""

VIEWPORTS = {"desktop": {"width": 1280, "height": 800}, "mobile": {"width": 390, "height": 844}}
DESTRUCTIVE = ("delete", "remove", "log out", "logout", "sign out", "signout", "unsubscribe", "cancel",
               "close account", "deactivate", "pay", "buy", "place order", "checkout", "purchase", "transfer")


def new_rid(prefix="qa"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def fuzzable(field):
    return field["type"] not in ("hidden", "submit", "button", "checkbox", "radio", "file", "reset")


def is_destructive(text):
    t = (text or "").lower()
    return any(w in t for w in DESTRUCTIVE)


def valid_value(field):
    """A normal, valid value for a field, guessed from its name, label, placeholder and type."""
    name = (field["name"] + " " + field.get("label", "") + " " + field.get("placeholder", "")).lower()
    ftype = field["type"]
    if field["tag"] == "select" and field.get("options"):
        return field["options"][0]
    rules = [
        (("email",), "tester@example.com"), (("pass",), "Secret123!"),
        (("full_name", "full name"), "Zoya Khalid"), (("display", "nickname"), "Zoya Khalid"),
        (("phone", "mobile", "tel"), "+923001234567"), (("age",), "22"),
        (("rating", "stars"), "5"), (("qty", "quantity", "amount", "count"), "1"),
        (("page",), "1"), (("address",), "House 12, Lahore"), (("city", "town"), "Lahore"),
        (("date",), "2026-12-31"), (("coupon", "promo"), "SAVE10"), (("currency",), "USD"),
        (("review", "comment", "text", "message"), "Great product, works well"),
        (("q", "query", "search"), "mouse"),
    ]
    for keys, value in rules:
        if any(k == field["name"].lower() or (len(k) > 2 and k in name) for k in keys):
            return value
    if ftype == "email":
        return "tester@example.com"
    if ftype == "number":
        return "1"
    if "optional" in field.get("placeholder", "").lower():
        return ""
    return "test"


def _third_party_noise(text):
    """Console errors that are not the site's own bug: a resource that failed to load, or a font, analytics or
    ad request from another domain blocked by the browser (CORS). JavaScript exceptions are still caught."""
    t = text.lower()
    return t.startswith("failed to load resource") or "cors policy" in t or "net::err_" in t


class BrowserSession:
    def __init__(self, base_url, out_dir, label="Explorer", auth_state=None):
        self.base = base_url.rstrip("/")
        self.origin = "{0.scheme}://{0.netloc}".format(urlparse(self.base))
        self.out = Path(out_dir)
        (self.out / "screens").mkdir(parents=True, exist_ok=True)
        self.label = label
        self.auth_state = str(auth_state) if auth_state else None
        self.failures = []
        self.actions = 0
        self.forms = {}           # every form seen so far, keyed by (action, method, fields)
        self.viewport = "desktop"
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(args=["--disable-dev-shm-usage"])
        self.ctx = None
        self.new_session()

    # ---------- session ----------

    def new_session(self):
        if self.ctx:
            self.ctx.close()
        self.ctx = self.browser.new_context(viewport=VIEWPORTS[self.viewport], storage_state=self.auth_state)
        self.ctx.set_default_timeout(10000)
        self.page = self.ctx.new_page()
        self.steps, self.console, self.responses, self.via = [], [], [], []
        self.pending = []
        self.page.on("console", lambda m: self.console.append(m.text)
                     if m.type == "error" and not _third_party_noise(m.text) else None)
        self.page.on("pageerror", lambda e: self.console.append(str(e)))
        self.page.on("request", self._on_request)
        self.page.on("requestfinished", self._on_done)
        self.page.on("requestfailed", self._on_done)
        self.page.on("response", self._on_response)
        self.last_summary = None
        self.last_rid = None

    def set_viewport(self, device):
        self.viewport = device if device in VIEWPORTS else "desktop"
        self.page.set_viewport_size(VIEWPORTS[self.viewport])

    def close(self):
        try:
            self.ctx.close()
            self.browser.close()
        finally:
            self._pw.stop()

    def _on_request(self, req):
        self.pending.append((req.method, urlparse(req.url).path))
        if req.frame != self.page.main_frame or req.redirected_from or not req.url.startswith(self.origin):
            return
        if not (req.is_navigation_request() or req.resource_type in ("xhr", "fetch")):
            return
        u = urlparse(req.url)
        path = u.path
        if req.method == "GET":
            self.steps.append({"method": "GET", "path": path, "data": dict(parse_qsl(u.query, keep_blank_values=True))})
            return
        body, is_json = req.post_data or "", "json" in (req.headers.get("content-type") or "")
        try:
            data = json.loads(body) if is_json and body else dict(parse_qsl(body, keep_blank_values=True))
        except ValueError:
            data, is_json = {"_raw": body}, False
        self.steps.append({"method": req.method, "path": path, "data": data, "json": is_json})

    def _on_response(self, resp):
        self.responses.append(resp)
        self._forget(resp.request)   # a response is enough: the server has answered

    def _on_done(self, req):
        self._forget(req)

    def _forget(self, req):
        key = (req.method, urlparse(req.url).path)   # query strings can be encoded differently
        if key in self.pending:
            self.pending.remove(key)

    def _settle(self, timeout=4.0):
        """Wait until the page has loaded and background requests have finished."""
        try:
            self.page.wait_for_load_state("load", timeout=timeout * 1000)
        except Exception:
            pass
        self.page.wait_for_timeout(50)        # (Playwright only processes events while we call it)
        end, quiet = time.time() + timeout, 0
        while time.time() < end:
            quiet = quiet + 1 if not self.pending else 0
            if quiet >= 3:
                break
            self.page.wait_for_timeout(30)

    # ---------- actions ----------

    def _act(self, description, do, field=None, value=None, state="fresh"):
        rid = new_rid()
        self.last_rid = rid
        self.ctx.set_extra_http_headers({"X-Request-ID": rid})
        self.console.clear()
        self.responses.clear()
        do()
        self._settle()
        self.actions += 1
        events.update(actions=events.STATE.get("actions", 0) + 1, current_action=description)
        try:
            self.page.screenshot(path=str(self.out / "live.png"))
        except Exception:
            pass
        mine = [r for r in self.responses if r.url.startswith(self.origin)
                and r.request.resource_type in ("document", "xhr", "fetch")]
        failed = [r for r in mine if r.status >= 500]
        status = max((r.status for r in mine), default=200)
        summary = self.summary()
        crashed = bool(failed) or bool(self.console)
        api = [urlparse(r.url).path for r in failed if r.request.resource_type in ("xhr", "fetch")]
        result = {"status": status, "request_id": rid, "crashed": crashed, "page": summary}
        if crashed:
            if api:
                where = f" (API call {', '.join(api)} failed)"
            elif not failed:          # the server was fine; the page's own JavaScript threw an error
                where = f" (JavaScript error: {self.console[0][:80]})"
            else:
                where = ""
            self._record_failure(rid, status, description + where, field, value, state)
            label = "CRASH" if failed else "PAGE ERROR"
            result["summary"] = f"{description} -> HTTP {status} {label}{where} (request {rid})"
        else:
            result["summary"] = f"{description} -> HTTP {status}"
        return result

    def open(self, path, state="fresh"):
        # "/jobs" means the site's root + /jobs (not the start URL + /jobs); "jobs" is relative to the start URL
        if path.startswith("http"):
            url = path
        elif path.startswith("/"):
            url = self.origin + path
        else:
            url = self.base + "/" + path
        self.via = []
        # Real websites can be slow: wait up to 30s, and only for the page itself (not every ad and font)
        return self._act(f"Opened {urlparse(url).path or '/'}",
                         lambda: self.page.goto(url, wait_until="domcontentloaded", timeout=30000), state=state)

    def click_link(self, text):
        loc = self.page.get_by_role("link", name=text, exact=False).first
        if not loc.count():
            return {"error": f"No link with text '{text}' on this page", "summary": f"no link '{text}'"}
        self.via = []
        return self._act(f"Clicked link '{text}'", loc.click)

    def click_button(self, text, state="fresh"):
        """Click a button that is not part of a form (views, tabs, menus in single-page apps)."""
        if is_destructive(text):
            return {"error": f"Skipped '{text}': AutoQA does not press buttons that delete, pay or log out",
                    "summary": f"skipped destructive button '{text}'"}
        loc = self.page.get_by_role("button", name=text, exact=True).first
        if not loc.count():
            loc = self.page.get_by_role("button", name=text).first
        if not loc.count():
            return {"error": f"No button '{text}' on this page", "summary": f"no button '{text}'"}
        before = urlparse(self.page.url).path
        self.via.append(text)          # forms revealed by this click remember how to get back to them
        res = self._act(f"Clicked button '{text}'", loc.click, state=state)
        if urlparse(self.page.url).path != before:
            self.via = []
        return res

    def submit(self, form_index, values=None, state="fresh"):
        """Fill a form on the current page (missing fields get valid values) and submit it."""
        summary = self.summary()
        form = next((f for f in summary["forms"] if f["index"] == int(form_index)), None)
        if form is None:
            return {"error": f"No form with index {form_index} here. Forms: "
                             f"{[(f['index'], f['action']) for f in summary['forms']]}"}
        if form.get("captcha"):
            return {"error": "This form is protected by a CAPTCHA. AutoQA never tries to solve CAPTCHAs; "
                             "test it by hand or on a test environment with the CAPTCHA turned off.",
                    "summary": f"skipped CAPTCHA-protected form {form['action']}"}
        values = dict(values or {})
        filled = {}
        if form["kind"] == "form":
            self.page.evaluate(DISABLE_VALIDATION_JS, form["index"])
            scope = self.page.locator("form").nth(form["index"])
        else:
            scope = self.page
        for f in form["fields"]:
            if not fuzzable(f) or not f.get("sel"):
                continue
            v = str(values.get(f["name"], valid_value(f)))
            filled[f["name"]] = v
            loc = scope.locator(f["sel"]).first
            if f["tag"] == "select":
                loc.select_option(v)
            else:
                loc.evaluate(LOOSEN_FIELD_JS)
                loc.fill(v)
        changed = {k: v for k, v in filled.items() if k in values}
        shown = ", ".join(f"{k}={_short(v)}" for k, v in changed.items()) or "valid values"
        description = f"Submitted {form['method'].upper()} {form['action']} with {shown}"
        if state == "warmed":
            description += " (after using the app normally)"
        field = next(iter(changed)) if changed else None

        def do():
            if form["kind"] == "form":
                btn = scope.locator('[type="submit"], button').first
                btn.click() if btn.count() else scope.evaluate("f => f.requestSubmit ? f.requestSubmit() : f.submit()")
            else:
                self.page.get_by_role("button", name=form["button"], exact=True).nth(max(0, form.get("button_nth", 0))).click()
        res = self._act(description, do, field=field, value=changed.get(field), state=state)
        res["filled"] = filled
        return res

    def reach(self, page, via=(), state="fresh"):
        """Open a page and click through the buttons that reveal a view."""
        self.open(page, state=state)
        for text in via or ():
            self.click_button(text, state=state)

    # ---------- reading ----------

    def summary(self):
        try:
            s = self.page.evaluate(SUMMARY_JS)
        except Exception:
            return {"title": "", "h1": "", "text": "", "links": [], "forms": [], "buttons": [], "captcha": False}
        path = urlparse(self.page.url).path
        for f in s["forms"]:
            key = (f["action"], f["method"], tuple(x["name"] for x in f["fields"]))
            if key not in self.forms:
                self.forms[key] = dict(f, page=path, via=list(self.via))
        s["url"] = path
        self.last_summary = s
        return s

    def warm_up(self, skip_action=None):
        """Use the app like a normal customer: submit every known form that changes state, with valid values.
        Forms that end a flow (pay / place order) or have a CAPTCHA are left out."""
        forms = [f for f in self.forms.values() if f["method"] in ("post", "js") and f["action"] != skip_action
                 and not f.get("captcha") and not is_destructive(f["action"] + " " + f["button"])]
        done = []
        for f in forms:
            self.reach(f["page"], f.get("via"))
            if any(x["index"] == f["index"] for x in self.last_summary["forms"]):
                self.submit(f["index"])
                done.append(f"{f['method'].upper()} {f['action']}")
        return done

    # ---------- failures ----------

    def _screenshot(self, rid):
        shot = self.out / "screens" / f"{rid}.png"
        try:
            self.page.screenshot(path=str(shot))
            return str(shot.relative_to(self.out))
        except Exception:
            return None

    def _record_failure(self, rid, status, description, field, value, state):
        self.failures.append({
            "request_id": rid, "status": status, "console_errors": list(self.console),
            "description": description, "steps": [dict(s) for s in self.steps], "state": state,
            "field": field, "value": value, "screenshot": self._screenshot(rid), "found_by": self.label,
            "viewport": self.viewport, "kind": "crash",
        })
        events.say(self.label, f"FAILURE: {description} -> HTTP {status} [request {rid}]", "bad")

    def report_functional(self, title, expected, actual, expect_text=None):
        """A wrong result that is not a crash (the agent noticed it by reading the page)."""
        rid = self.last_rid or new_rid("fn")
        if self.last_rid and any(f.get("request_id") == self.last_rid for f in self.failures):
            # The last action already crashed and was recorded automatically: no second bug card for it
            return {"summary": "Already recorded: the last action crashed and AutoQA logged it automatically. "
                               "Use report_bug only for wrong results that do not crash."}
        self.failures.append({
            "request_id": rid, "status": 200, "console_errors": [], "description": title,
            "expected": expected, "actual": actual, "expect_text": expect_text,
            "steps": [dict(s) for s in self.steps], "state": "fresh", "field": None, "value": None,
            "screenshot": self._screenshot(f"fn-{rid}"), "found_by": self.label, "viewport": self.viewport,
            "kind": "functional",
        })
        events.say(self.label, f"WRONG RESULT: {title} (expected {expected}; got {actual})", "bad")
        return {"summary": f"Recorded functional bug: {title}"}


def _short(v):
    r = repr(v)
    return r if len(r) <= 24 else repr(v[:16] + "...")