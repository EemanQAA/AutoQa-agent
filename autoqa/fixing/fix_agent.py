"""Fix agent (Person 2): investigates a bug with tools, like an engineer, then fixes it.

It works in its own sandbox copy of the code. It reads files, searches the code, states
hypotheses and tests them by running code, writes a regression test and a patch, runs
the test suite, and finally submits the fix to the independent Verifier. If the Verifier
rejects the fix, the agent reads why and tries again.
"""
import difflib
import re
import shutil
import subprocess
import sys
import uuid

from ..core import events
from ..core.agent import Agent, Tool
from ..core.target import AppServer, copy_tree, run_tests
from . import detective
from .patching import replace_function
from .verifier import replay, test_file_name, verify

SYSTEM = """You are the Fix agent in AutoQA, an autonomous QA team. The Explorer found a bug in a web app
and the Log Detective traced it. Your job: find the real root cause and fix it safely.

Work like a careful engineer:
1. Read the code where it broke (read_file), and search for related code (grep) if needed.
2. State a hypothesis with record_hypothesis(status="testing"). Then TEST it: call the function with
   the suspicious input using run_python, or use replay_failing_steps. Mark the hypothesis "confirmed"
   or "rejected" with the evidence. Never patch an unconfirmed hypothesis.
3. write_test: a pytest file that calls the function with the input that breaks it. It must FAIL on
   the current code. Import the function with the import line you are given.
4. write_patch: the complete new version of ONLY the broken function (same name and parameters).
   Follow its docstring - it is the contract. Valid inputs must keep working exactly as before.
5. run_tests: the whole suite must pass. If not, read the failure and fix your patch.
6. submit_fix: an independent Verifier checks your work. If it rejects the fix, read its feedback
   and try again. If you cannot prove a bug exists, call give_up with your reason."""


class FixWorkspace:
    """The agent's private sandbox, plus every tool it can use."""

    def __init__(self, cfg, finding, max_submissions=3):
        self.base_cfg = cfg
        self.root = copy_tree(cfg.root)
        self.cfg = cfg.with_root(self.root)
        self.finding = finding
        t = finding["trace"]
        self.file = t.get("file")
        self.function = t.get("function")
        self.test_code = None
        self.patched = False
        self.hypotheses = []
        self.submissions = []
        self.max_submissions = max_submissions
        self.accepted = None
        self.agent = None

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _safe(self, path):
        p = (self.root / path).resolve()
        if self.root.resolve() not in p.parents and p != self.root.resolve():
            raise ValueError("Path is outside the project")
        return p

    # ---------- tools ----------

    def read_file(self, path, start=1, end=None):
        lines = self._safe(path).read_text().splitlines()
        start = max(1, int(start))
        end = min(len(lines), int(end) if end else start + 120)
        body = "\n".join(f"{i:4d} | {l}" for i, l in enumerate(lines[start - 1:end], start))
        return {"summary": f"Read {path} lines {start}-{end}", "content": body}

    def grep(self, pattern):
        rx = re.compile(pattern)
        hits = []
        for f in self.cfg.source_files() + sorted((self.root / "tests").rglob("*.py")):
            for i, line in enumerate(f.read_text().splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{f.relative_to(self.root).as_posix()}:{i}: {line.strip()}")
        return {"summary": f"{len(hits)} matches for /{pattern}/", "matches": hits[:40]}

    def run_python(self, code):
        script = self.root / f"_autoqa_probe_{uuid.uuid4().hex[:6]}.py"
        script.write_text(code)
        try:
            p = subprocess.run([sys.executable, script.name], cwd=self.root, capture_output=True,
                               text=True, timeout=15)
            out = {"exit_code": p.returncode, "stdout": p.stdout[-1500:], "stderr": p.stderr[-1500:]}
        except subprocess.TimeoutExpired:
            out = {"exit_code": -1, "stdout": "", "stderr": "Timed out after 15s"}
        finally:
            script.unlink(missing_ok=True)
        last = (out["stderr"].strip().splitlines() or out["stdout"].strip().splitlines() or [""])[-1]
        out["summary"] = f"exit {out['exit_code']}: {last[:160]}"
        return out

    def replay_failing_steps(self):
        if not self.finding.get("steps"):
            return {"summary": "No browser steps for this bug (it came from pattern hunting)"}
        rid = f"probe-{uuid.uuid4().hex[:8]}"
        log = self.root / "logs" / "probe.log"
        with AppServer(self.cfg, log) as server:
            status, text = replay(server, self.finding["steps"], rid)
        t = detective.trace(log, rid, self.cfg)
        if t:
            return {"summary": f"HTTP {status}: {t['exc_type']}: {t['exc_msg']} at {t['file']}:{t['line']}",
                    "status": status, "traceback": t["traceback"][-1500:]}
        return {"summary": f"HTTP {status}, no crash", "status": status, "page_text": _text(text)[:800]}

    def record_hypothesis(self, text, status="testing", evidence=""):
        status = (status or "testing").lower()
        existing = next((h for h in self.hypotheses if h["text"] == text), None)
        if existing:
            existing["status"], existing["evidence"] = status, evidence or existing["evidence"]
        else:
            self.hypotheses.append({"text": text, "status": status, "evidence": evidence})
        n = next(i for i, h in enumerate(self.hypotheses, 1) if h["text"] == text)
        label = {"testing": "testing", "confirmed": "CONFIRMED", "rejected": "REJECTED"}.get(status, status)
        events.say("FixAgent", f"#{n} [{label}] {text}" + (f"  — evidence: {evidence}" if evidence else ""),
                   "bad" if status == "rejected" else "info", kind="hypothesis", bug=self.finding["id"])
        return {"summary": f"Hypothesis {n} is {status}"}

    def write_test(self, code):
        rel = test_file_name(self.function)
        path = self._safe(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code.rstrip() + "\n")
        self.test_code = code
        return {"summary": f"Wrote {rel}"}

    def write_patch(self, code, function=None, file=None):
        self.function = function or self.function
        self.file = file or self.file
        if not self.function or not self.file:
            return {"error": "Give function= and file= (no crash location is known for this bug)"}
        old, new = replace_function(self._safe(self.file), self.function, code)
        self.patched = True
        diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                            f"a/{self.file}", f"b/{self.file}"))
        return {"summary": f"Patched {self.function}() in {self.file}", "diff": diff}

    def run_tests(self):
        passed, out = run_tests(self.cfg)
        tail = out.strip().splitlines()[-1] if out.strip() else ""
        return {"summary": ("PASSED: " if passed else "FAILED: ") + tail, "passed": passed,
                "output": out[-2500:] if not passed else tail}

    def submit_fix(self, root_cause, fix_summary, bug_pattern=""):
        if not self.patched or not self.test_code:
            return {"error": "Write both a test (write_test) and a patch (write_patch) before submitting"}
        if len(self.submissions) >= self.max_submissions:
            return {"error": "No submissions left"}
        src = self._function_source()
        proposal = {"file": self.file, "function": self.function, "patched_function": src,
                    "regression_test": self.test_code}
        events.bug(self.finding["id"], status="verifying")
        verdict = verify(self.base_cfg, self.finding, proposal)
        for c in verdict["checks"]:
            events.say("Verifier", f"{'PASS' if c['passed'] else 'FAIL'}  {c['name']}",
                       "info" if c["passed"] else "bad", kind="verdict", bug=self.finding["id"])
        self.submissions.append(dict(proposal, root_cause=root_cause, fix_summary=fix_summary,
                                     bug_pattern=bug_pattern, accepted=verdict["accepted"],
                                     checks=verdict["checks"]))
        if verdict["accepted"]:
            self.accepted = self.submissions[-1]
            self.agent.stop = True
            return {"summary": "ACCEPTED by the Verifier", "accepted": True}
        if len(self.submissions) >= self.max_submissions:
            self.agent.stop = True
        events.bug(self.finding["id"], status="fixing")
        return {"summary": "REJECTED by the Verifier", "accepted": False, "feedback": verdict["feedback"][-2500:]}

    def give_up(self, reason):
        self.agent.stop = True
        self.gave_up = reason
        return {"summary": f"Gave up: {reason}"}

    def _function_source(self):
        import ast
        text = self._safe(self.file).read_text()
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == self.function:
                start = min([d.lineno for d in n.decorator_list] + [n.lineno])
                return "\n".join(text.splitlines()[start - 1:n.end_lineno])
        raise ValueError(f"{self.function} not found")

    def tools(self):
        return [
            Tool("read_file", "Read part of a source file (with line numbers).",
                 {"path": "file path, e.g. shop/logic.py", "start": "first line", "end": "last line"}, self.read_file),
            Tool("grep", "Search the code with a regular expression.", {"pattern": "regex"}, self.grep),
            Tool("run_python", "Run a Python snippet in the project folder, to test a hypothesis.",
                 {"code": "python code; print what you want to see"}, self.run_python),
            Tool("replay_failing_steps", "Replay the Explorer's exact HTTP steps against your sandbox app.",
                 {}, self.replay_failing_steps),
            Tool("record_hypothesis", "State a hypothesis, or mark it confirmed/rejected with evidence.",
                 {"text": "the hypothesis", "status": "testing | confirmed | rejected",
                  "evidence": "what proved or disproved it"}, self.record_hypothesis),
            Tool("write_test", "Write the regression test file (pytest).", {"code": "full test file"}, self.write_test),
            Tool("write_patch", "Replace one whole function with your fixed version.",
                 {"code": "the complete new function", "function": "optional: function name",
                  "file": "optional: file path"}, self.write_patch),
            Tool("run_tests", "Run the full test suite in your sandbox.", {}, self.run_tests),
            Tool("submit_fix", "Send the current patch and test to the independent Verifier.",
                 {"root_cause": "one sentence", "fix_summary": "one sentence",
                  "bug_pattern": "short general name for this kind of mistake"}, self.submit_fix),
            Tool("give_up", "Stop: the bug cannot be confirmed or fixed.", {"reason": "why"}, self.give_up),
        ]


def task_text(finding, memory_hints=()):
    t = finding["trace"]
    steps = "\n".join(f"  {i}. {s['method']} {s['path']} data={s['data']}" for i, s in enumerate(finding.get("steps", []), 1))
    parts = [f"Bug {finding['id']}: {finding['description']}"]
    if finding.get("kind") == "functional":
        parts.append(f"Wrong result (no crash). Expected: {finding.get('expected')}. Actual: {finding.get('actual')}.")
    if finding.get("kind") == "suspect":
        parts.append(f"This is a SUSPECTED bug from pattern hunting ({finding.get('pattern')}): {finding.get('why')}. "
                     "Prove it with run_python before fixing. If it is not a real bug, give_up.")
    if steps:
        parts.append(f"HTTP steps that triggered it:\n{steps}")
    if t.get("log_lines"):
        parts.append(f"Server log for request {t['request_id']}:\n" + "\n".join(t["log_lines"][-25:]))
    if t.get("file"):
        parts.append(f"Crash location: {t['file']} line {t['line']} in {t['function']}()\n{t.get('code_context', '')}")
        parts.append(f"Import line for your test: from {t['module']} import {t['function']}")
    if memory_hints:
        parts.append("Bug patterns fixed before in this project:\n" + "\n".join(f"- {h}" for h in memory_hints))
    return "\n\n".join(parts)


def run_fix_agent(cfg, finding, brain, memory_hints=(), max_steps=30):
    ws = FixWorkspace(cfg, finding)
    agent = Agent("FixAgent", SYSTEM, ws.tools(), brain, max_steps=max_steps,
                  finish_doc="summary: outcome")
    ws.agent = agent
    try:
        agent.run(task_text(finding, memory_hints))
        # A model sometimes says "the fix is verified" and stops without ever submitting. Its own claim counts
        # for nothing: if it left a patch and a test, AutoQA hands them to the Verifier, which decides.
        if not ws.accepted and ws.patched and ws.test_code and not ws.submissions:
            events.say("AutoQA", f"{finding['id']}: the Fix agent stopped without submitting; "
                       "sending its patch and test to the Verifier", "bad")
            ws.submit_fix("(not stated: the agent stopped before submitting)",
                          "Patch left by the Fix agent", "")
    finally:
        ws.cleanup()
    return {"accepted": ws.accepted, "submissions": ws.submissions, "hypotheses": ws.hypotheses,
            "trace": agent.trace, "gave_up": getattr(ws, "gave_up", None)}


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()