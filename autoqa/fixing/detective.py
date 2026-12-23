"""Log Detective agent: follows a request ID through the server log to the exact line of code."""
import ast
import re
from pathlib import Path

FRAME_RE = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>\S+)')


def log_lines_for(log_file, rid):
    tag = f"[{rid}]"
    try:
        return [l.rstrip("\n") for l in open(log_file, encoding="utf-8", errors="replace") if tag in l]
    except FileNotFoundError:
        return []


def enclosing_function(source, line):
    """Innermost function containing `line`: (name, start, end) including decorators."""
    best = None
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= node.end_lineno:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            if best is None or start >= best[1]:
                best = (node.name, start, node.end_lineno)
    return best


def numbered(lines, start, mark=None):
    return "\n".join(f"{'>>' if i == mark else '  '} {i:4d} | {l}" for i, l in enumerate(lines, start))


def trace(log_file, rid, cfg):
    """Return a structured trace for a crashed request, or None if the log shows no crash for it."""
    lines = log_lines_for(log_file, rid)
    head = next((l for l in lines if " ERROR " in l and "->" in l and "| " not in l), None)
    if not head:
        return None
    m = re.search(r"\] (\S+) (\S+) -> ([\w.]+): ?(.*)$", head)
    method, path, exc_type, exc_msg = m.groups() if m else ("?", "?", "Error", head)
    tb = [l.split("| ", 1)[1] for l in lines if f"[{rid}] | " in l]

    roots = [(cfg.root / d).resolve() for d in cfg.source_dirs]
    frame = None
    for fm in FRAME_RE.finditer("\n".join(tb)):
        p = Path(fm["file"]).resolve()
        if any(r == p or r in p.parents for r in roots):
            frame = (p, int(fm["line"]), fm["func"])  # keep the deepest frame in the project's own code
    result = {
        "request_id": rid, "method": method, "path": path, "exc_type": exc_type, "exc_msg": exc_msg,
        "log_lines": lines, "traceback": "\n".join(tb), "file": None, "line": None, "function": None,
    }
    if not frame:
        result["signature"] = f"{exc_type}@{path}"
        return result

    p, line, func = frame
    rel = p.relative_to(cfg.root.resolve()).as_posix()
    src = p.read_text()
    src_lines = src.splitlines()
    fn = enclosing_function(src, line)
    lo, hi = max(1, line - 4), min(len(src_lines), line + 4)
    result.update({
        "file": rel, "line": line, "function": fn[0] if fn else func,
        "code_context": numbered(src_lines[lo - 1:hi], lo, mark=line),
        "function_source": "\n".join(src_lines[fn[1] - 1:fn[2]]) if fn else "",
        "function_numbered": numbered(src_lines[fn[1] - 1:fn[2]], fn[1], mark=line) if fn else "",
        "module": rel[:-3].replace("/", "."),
        "function_start": fn[1] if fn else line,
        "signature": f"{exc_type}@{rel}:{fn[0] if fn else func}",
    })
    return result
