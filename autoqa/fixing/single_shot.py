"""Single-shot fixer: ONE model call, no tools, no Verifier loop. Kept as the evaluation BASELINE
(the "plain LLM given the logs in one prompt" that the agent is compared against)."""
import ast
import re
import textwrap
from pathlib import Path

SYSTEM = """You are the Fixer agent inside AutoQA, an autonomous QA system.
A browser test crashed the web app. You get the exact steps, the server log lines for that
request, the stack trace, and the source of the function where it crashed.

Your job:
1. State a hypothesis: what input reaches which line, and why it crashes.
2. Write a minimal fix by rewriting ONLY that one function. Keep its name, parameters and docstring.
   Follow the docstring's contract (for example "return None if invalid"). Valid inputs must keep
   working exactly as before. Do not add imports unless they are standard library and inside the function.
3. Write a pytest regression test file that calls the function directly with the input that crashed it.
   It MUST fail on the current code and pass on your fixed code. Import with the given import line.
   No network, no app server, no randomness.

Reply in exactly this format, with nothing outside the tags:
<hypothesis>one or two sentences</hypothesis>
<root_cause>one sentence naming the line and the reason</root_cause>
<fix_summary>one sentence</fix_summary>
<bug_pattern>a short, general name for this kind of mistake, e.g. "missing None check on optional form field"</bug_pattern>
<patched_function>
```python
def ...
```
</patched_function>
<regression_test>
```python
...
```
</regression_test>"""


def build_prompt(finding, attempts, memory_hints):
    t = finding["trace"]
    steps = "\n".join(f"  {i}. {s['method']} {s['path']} data={s['data']}" for i, s in enumerate(finding["steps"], 1))
    parts = [
        f"## How the Explorer triggered it\n{finding['description']}\nHTTP steps:\n{steps}",
        f"## Server log for request {t['request_id']}\n" + "\n".join(t["log_lines"][:40]),
        f"## Crash location\n{t['file']} line {t['line']}, in {t['function']}()\n{t['code_context']}",
        f"## Full function (line numbers shown, >> marks the crashing line)\n{t['function_numbered']}",
        f"## Import line for the test\nfrom {t['module']} import {t['function']}",
    ]
    if memory_hints:
        parts.append("## Bug patterns fixed before in this project\n" + "\n".join(f"- {h}" for h in memory_hints))
    for i, a in enumerate(attempts, 1):
        parts.append(f"## Your attempt {i} was REJECTED by the Verifier\nPatch:\n{a['patched_function']}\n"
                     f"Test:\n{a['regression_test']}\nVerifier feedback:\n{a['feedback']}\n"
                     "Fix the problem the Verifier found.")
    return "\n\n".join(parts)


def _tag(text, name):
    m = re.search(rf"<{name}>\s*(.*?)\s*</{name}>", text, re.S)
    if not m:
        return ""
    body = m.group(1)
    code = re.search(r"```(?:python)?\s*\n(.*?)```", body, re.S)
    return (code.group(1) if code else body).strip("\n")


def parse_reply(text):
    out = {k: _tag(text, k) for k in
           ("hypothesis", "root_cause", "fix_summary", "bug_pattern", "patched_function", "regression_test")}
    if not out["patched_function"] or not out["regression_test"]:
        raise ValueError("Reply was missing the patched function or the test")
    return out


def single_shot(finding, llm=None):
    """One attempt. Offline it uses the first prepared answer (which includes the deliberate mistakes)."""
    if llm is None:
        from .offline_data import DATA
        d = DATA.get(finding["trace"].get("function"))
        if not d:
            return None
        return {"hypothesis": d["hypotheses"][0]["text"], "patched_function": d["patches"][0],
                "regression_test": d["tests"][0], "root_cause": d["root_cause"], "fix_summary": d["fix_summary"]}
    return parse_reply(llm.complete(SYSTEM, build_prompt(finding, [], [])))


from .patching import replace_function  # noqa: F401  (re-exported)
