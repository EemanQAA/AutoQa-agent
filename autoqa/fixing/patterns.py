"""Memory and pattern hunting (Person 2).

After a bug is fixed, its pattern ("unguarded int() on user input") is saved per project.
The Hunter then looks for the SAME kind of mistake in code the Explorer never reached
(for example an internal API with no links to it). Each suspect becomes a finding that the
Fix agent must first PROVE with a failing test before fixing it, so guesses never become patches.
"""
import ast
import json
from datetime import datetime
from pathlib import Path

from ..core import events

HUNT_SYSTEM = """You are the Pattern Hunter inside AutoQA. You get bug patterns that were just found and fixed
in this project, and the project's source code. Find OTHER functions with the same kind of mistake
that have not been fixed. Only report real, specific risks.

Reply with JSON only: {"suspects": [{"file": "...", "line": 0, "function": "...",
"pattern": "...", "why": "one sentence"}]}  Use an empty list if there are none."""


class Memory:
    def __init__(self, project_root):
        self.path = Path(project_root) / ".autoqa" / "memory.json"
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {"patterns": []}

    def hints(self):
        return [f"{p['pattern']} (seen in {p['where']}): {p['fix']}" for p in self.data["patterns"][-15:]]

    def patterns(self):
        return sorted({p["pattern"] for p in self.data["patterns"]})

    def add(self, function_ref, pattern, fix):
        self.data["patterns"].append({"pattern": pattern, "where": function_ref, "fix": fix,
                                      "date": datetime.now().isoformat(timespec="seconds")})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2))


# ---------- static hunter (no LLM needed) ----------

def _params(fn):
    return {a.arg for a in fn.args.args + fn.args.kwonlyargs}


def _guarded(fn, name):
    """Does the function test `name` for None/emptiness, or use `name or ...`?"""
    for n in ast.walk(fn):
        if isinstance(n, ast.If) and any(isinstance(x, ast.Name) and x.id == name for x in ast.walk(n.test)):
            return True
        if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.Or) and \
                any(isinstance(v, ast.Name) and v.id == name for v in n.values):
            return True
    return False


def _in_try(fn, node):
    for t in ast.walk(fn):
        if isinstance(t, ast.Try) and any(node is x for b in t.body for x in ast.walk(b)):
            return True
    return False


RULES = {
    # rule key (matched against learned pattern names) -> description
    "zero check": "divides by a length or count that can be zero",
    "none check": "calls a string method on a parameter that can be None",
    "int()": "calls int() on a parameter without handling bad input",
    "default": "looks up a parameter in a dict without a default",
    "split()": "indexes the result of split() without checking its length",
}


def static_suspects(cfg, learned, skip):
    """Scan every function for the patterns learned in this project."""
    learned = [p.lower() for p in learned]
    active = [k for k in RULES if any(k in p for p in learned)]
    found = []
    for path in cfg.source_files():
        rel = path.relative_to(cfg.root).as_posix()
        for fn in ast.walk(ast.parse(path.read_text())):
            if not isinstance(fn, ast.FunctionDef) or fn.name in skip:
                continue
            params, hits = _params(fn), set()
            for n in ast.walk(fn):
                if "zero check" in active and isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Div, ast.FloorDiv, ast.Mod)):
                    r = n.right
                    if (isinstance(r, ast.Call) and getattr(r.func, "id", "") == "len") or isinstance(r, ast.Name):
                        if not any(isinstance(x, ast.If) or isinstance(x, ast.IfExp) for x in ast.walk(fn)):
                            hits.add("zero check")
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name):
                    if "none check" in active and n.func.value.id in params and \
                            n.func.attr in ("strip", "upper", "lower", "split", "replace") and not _guarded(fn, n.func.value.id):
                        hits.add("none check")
                if "int()" in active and isinstance(n, ast.Call) and getattr(n.func, "id", "") == "int" and n.args \
                        and isinstance(n.args[0], ast.Name) and n.args[0].id in params and not _in_try(fn, n):
                    hits.add("int()")
                if "split()" in active and isinstance(n, ast.Subscript) and isinstance(n.value, ast.Call) and \
                        getattr(n.value.func, "attr", "") == "split" and isinstance(n.slice, ast.Constant):
                    hits.add("split()")
                if "default" in active and isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and \
                        n.value.id.isupper() and any(isinstance(x, ast.Name) and x.id in params for x in ast.walk(n.slice)):
                    hits.add("default")
            for h in sorted(hits):
                found.append({"file": rel, "line": fn.lineno, "function": fn.name,
                              "pattern": next(p for p in learned if h in p), "why": f"{fn.name}() {RULES[h]}"})
    return found


def llm_suspects(llm, cfg, learned, skip):
    from ..core.llm import parse_json
    code = []
    for f in cfg.source_files():
        rel = f.relative_to(cfg.root).as_posix()
        code.append(f"### {rel}\n" + "\n".join(f"{i:4d} | {l}" for i, l in enumerate(f.read_text().splitlines(), 1)))
    user = ("## Patterns just fixed\n" + "\n".join(f"- {p}" for p in learned)
            + "\n\n## Already fixed functions (skip these)\n" + ", ".join(sorted(skip))
            + "\n\n## Source code\n" + "\n\n".join(code)[:60000])
    try:
        return [s for s in parse_json(llm.complete(HUNT_SYSTEM, user, 2000)).get("suspects", [])
                if s.get("function") not in skip]
    except Exception as e:
        events.say("Hunter", f"Model hunt failed: {e}", "bad")
        return []


def suspects_to_findings(suspects, cfg, start_index):
    """Turn suspects into findings the Fix agent can work on (one per function)."""
    out, seen = [], set()
    for s in suspects:
        if s["function"] in seen:
            continue
        seen.add(s["function"])
        path = cfg.root / s["file"]
        lines = path.read_text().splitlines()
        line = int(s.get("line") or 1)
        lo, hi = max(1, line - 2), min(len(lines), line + 8)
        ctx = "\n".join(f"   {i:4d} | {l}" for i, l in enumerate(lines[lo - 1:hi], lo))
        out.append({
            "id": f"BUG-{start_index + len(out)}", "kind": "suspect", "found_by": "Pattern hunt",
            "description": f"Pattern hunt: {s['why']}", "pattern": s["pattern"], "why": s["why"],
            "steps": [], "status": None, "screenshot": None, "occurrences": 1, "state": None,
            "trace": {"request_id": "-", "exc_type": "Suspected", "exc_msg": s["pattern"], "log_lines": [],
                      "file": s["file"], "line": line, "function": s["function"], "function_start": line,
                      "module": s["file"][:-3].replace("/", "."), "code_context": ctx,
                      "signature": f"suspect@{s['file']}:{s['function']}"},
        })
    return out
