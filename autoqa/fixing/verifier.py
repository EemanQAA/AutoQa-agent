"""Verifier (Person 2): the independent skeptic. It never trusts the Fix agent's own word.

A fix is accepted only if every check passes, in a fresh sandbox copy of the code:
1. The new regression test FAILS on the old code (so it really catches this bug).
2. After the patch, the whole test suite passes (nothing else broke).
3. The exact steps that broke the app are replayed against the patched app:
   the same crash no longer appears in the logs, and for a wrong-result bug the
   expected text now appears on the page.
"""
import re
import shutil
import uuid

import requests

from ..core.target import AppServer, copy_tree, run_tests
from . import detective
from .patching import replace_function


def test_file_name(function):
    slug = re.sub(r"[^a-z0-9]+", "_", (function or "bug").lower()).strip("_")
    return f"tests/test_autoqa_{slug}.py"


AUTH_STATE = None   # a saved login (autoqa login); its cookies are sent with replayed requests


def _session():
    s = requests.Session()
    if AUTH_STATE:
        import json
        from pathlib import Path
        for c in json.loads(Path(AUTH_STATE).read_text()).get("cookies", []):
            s.cookies.set(c["name"], c["value"], path=c.get("path", "/"))
    return s


def replay(server, steps, final_rid):
    """Replay recorded HTTP steps (page loads and API calls) without a browser. Returns (status, final text)."""
    s = _session()
    status, text = 0, ""
    for i, step in enumerate(steps):
        rid = final_rid if i == len(steps) - 1 else f"{final_rid}-setup{i}"
        url = server.url + step["path"]
        headers = {"X-Request-ID": rid}
        if step["method"] == "GET":
            r = s.get(url, params=step["data"], headers=headers, timeout=15)
        elif step.get("json"):
            r = s.request(step["method"], url, json=step["data"], headers=headers, timeout=15)
        else:
            r = s.request(step["method"], url, data=step["data"], headers=headers, timeout=15)
        status, text = r.status_code, r.text
    return status, text


def still_broken(cfg, finding, log_name="precheck.log"):
    """Replay a finding against the given code. Returns (broken: bool, detail: str)."""
    if not finding.get("steps"):
        return True, "no recorded steps"
    rid = f"check-{uuid.uuid4().hex[:8]}"
    log = cfg.root / "logs" / log_name
    with AppServer(cfg, log) as server:
        status, text = replay(server, finding["steps"], rid)
    again = detective.trace(log, rid, cfg)
    sig = finding["trace"].get("signature")
    if finding.get("kind") == "functional":
        want = finding.get("expect_text")
        if again:
            return True, f"crashes: {again['exc_type']}: {again['exc_msg']}"
        if want and want not in text:
            return True, f"HTTP {status}, page still does not show '{want}'"
        return False, f"HTTP {status}" + (f", page now shows '{want}'" if want else "")
    if again and again["signature"] == sig:
        return True, f"HTTP {status}, same crash: {again['exc_type']}: {again['exc_msg']}"
    if again:
        return False, (f"HTTP {status}: the original crash is gone; a different crash appeared further along "
                       f"({again['signature']}), which is tracked as its own bug")
    return False, f"HTTP {status}, no crash in the log for {rid}"


def verify(cfg, finding, proposal):
    """proposal: {file, function, patched_function, regression_test}"""
    sandbox = copy_tree(cfg.root)
    try:
        return _verify(cfg.with_root(sandbox), finding, proposal)
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def _verify(scfg, finding, proposal):
    checks = []

    def check(name, passed, detail):
        checks.append({"name": name, "passed": passed, "detail": detail})
        return passed

    def result():
        ok = bool(checks) and all(c["passed"] for c in checks)
        feedback = "\n".join(f"- {c['name']}: FAIL\n{c['detail']}" for c in checks if not c["passed"])
        return {"accepted": ok, "checks": checks, "feedback": feedback}

    sandbox = scfg.root
    test_rel = test_file_name(proposal["function"])
    (sandbox / test_rel).parent.mkdir(parents=True, exist_ok=True)
    (sandbox / test_rel).write_text(proposal["regression_test"].rstrip() + "\n")

    # 1. the test must catch the bug on the unpatched code
    passed, out = run_tests(scfg, [test_rel])
    if not check("Regression test fails on the old code", not passed,
                 "The test PASSED on the buggy code, so it does not catch this bug. Test the exact input "
                 "that breaks it.\n" + _last(out, 8) if passed else "The test fails before the fix.\n" + _last(out, 4)):
        return result()

    # 2. apply the patch, then the full suite must pass
    try:
        replace_function(sandbox / proposal["file"], proposal["function"], proposal["patched_function"])
    except (SyntaxError, ValueError) as e:
        check("Patch applies cleanly", False, f"{type(e).__name__}: {e}")
        return result()
    check("Patch applies cleanly", True, f"Replaced {proposal['function']}() in {proposal['file']}")
    passed, out = run_tests(scfg)
    if not check("Full test suite passes after the patch", passed, _last(out, 40 if not passed else 3)):
        return result()

    # 3. replay what the Explorer did against the patched app
    if finding.get("steps"):
        broken, detail = still_broken(scfg, finding, "verify.log")
        check("Replaying the original steps no longer fails", not broken, detail)
    else:
        check("Replay", True, "Found by pattern hunting, so there are no browser steps to replay; "
                              "the failing-then-passing test is the evidence.")
    return result()


def _last(text, n):
    return "\n".join(text.strip().splitlines()[-n:])
