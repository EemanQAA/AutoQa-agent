"""Scripted brain for the Fix agent when no LLM is configured (--offline).

The steps are real: it reads the code, runs each reproduction and judges the result from
the actual output, runs the real test suite, and submits to the real Verifier, reacting to
its verdict. Only the knowledge (hypothesis wording, test and patch code) is prepared in
offline_data.py, and only for the bundled demo shop.
"""
from ..core.agent import act
from .offline_data import DATA


def fix_policy(finding):
    t = finding["trace"]
    fn = t.get("function")
    data = DATA.get(fn)
    if not data:
        yield act("I have no offline knowledge of this code and no language model to reason with.", "give_up",
                  reason="offline mode only covers the demo shop; run with an LLM provider")
        return

    # 1. read the code
    if t.get("file"):
        first = int(t.get("function_start") or max(1, (t.get("line") or 1) - 6))
        yield act(f"The log points at {t['file']} line {t['line']} in {fn}(). I'll read that function first.",
                  "read_file", path=t["file"], start=first, end=first + 14)
    else:
        yield act(f"This bug came from pattern hunting, so I'll read {fn}() to check the suspicion.",
                  "grep", pattern=rf"def {fn}\(")

    # 2. hypotheses, each tested by running code
    for h in data["hypotheses"]:
        yield act("Before changing anything, I'll write down what I think is happening.",
                  "record_hypothesis", text=h["text"], status="testing")
        obs = yield act("Test it by calling the function directly with the suspicious input.", "run_python",
                        code=h["repro"])
        err = obs.get("stderr", "").strip().splitlines()
        if obs.get("exit_code") != 0 and err:
            yield act(f"The reproduction failed with '{err[-1][:120]}', which matches the bug.", "record_hypothesis",
                      text=h["text"], status="confirmed", evidence=err[-1][:200])
            break
        yield act("That input worked fine, so this hypothesis is wrong.", "record_hypothesis", text=h["text"],
                  status="rejected", evidence=f"ran without error, printed {obs.get('stdout', '').strip()[:80]!r}")
    else:
        yield act("None of my hypotheses reproduced the bug.", "give_up", reason="could not reproduce")
        return

    # 3. test, patch, own test run, then the Verifier
    for ti, test in enumerate(data["tests"]):
        why = "Write a regression test for the input that breaks it." if ti == 0 else \
            "The Verifier says my test passes on the buggy code, so it proves nothing. I'll test the exact failing inputs."
        yield act(why, "write_test", code=test)
        for pi, patch in enumerate(data["patches"]):
            yield act("Now rewrite only the broken function, keeping its docstring contract." if pi == 0 else
                      "My first patch only handled the one character I saw. The real fix is to stop treating the "
                      "input as a regex at all.", "write_patch", code=patch)
            obs = yield act("Run the whole test suite before asking the Verifier.", "run_tests")
            if obs.get("passed"):
                break
            line = next((l for l in obs.get("output", "").splitlines() if "Error" in l or "FAILED" in l), "a test failed")
            yield act(f"My own test run failed ({line.strip()[:100]}), so the patch is incomplete.",
                      "record_hypothesis", status="confirmed", evidence=line.strip()[:160],
                      text="Removing one special character is not enough: any regex syntax ([, *, +) breaks it")
        verdict = yield act("All tests pass in my sandbox. Submit to the independent Verifier.", "submit_fix",
                            root_cause=data["root_cause"], fix_summary=data["fix_summary"],
                            bug_pattern=data["bug_pattern"])
        if verdict.get("accepted"):
            return
    yield act("Out of ideas.", "give_up", reason="the Verifier rejected every attempt")
