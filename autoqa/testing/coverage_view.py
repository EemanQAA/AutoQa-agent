"""Turns raw coverage data into what the Explorer needs: overall %, per file, and the least-reached functions."""
import ast

import coverage


def summarize(cov_file, cfg, top=8):
    if not cov_file or not cov_file.exists():
        return None
    cov = coverage.Coverage(data_file=str(cov_file))
    cov.load()
    total_stmts = total_hit = 0
    files, functions = {}, []
    for path in cfg.source_files():
        rel = path.relative_to(cfg.root).as_posix()
        try:
            _, statements, _, missing, _ = cov.analysis2(str(path.resolve()))
        except Exception:
            continue
        executed = set(statements) - set(missing)
        if statements:
            files[rel] = round(100 * len(executed) / len(statements))
        total_stmts += len(statements)
        total_hit += len(executed)
        stmts = set(statements)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = {l for l in range(node.body[0].lineno, node.end_lineno + 1) if l in stmts}
                if body:
                    hit = len(body & executed)
                    functions.append({"function": node.name, "file": rel,
                                      "pct": round(100 * hit / len(body)), "line": node.lineno})
    functions.sort(key=lambda f: (f["pct"], f["file"], f["line"]))
    return {
        "overall": round(100 * total_hit / total_stmts) if total_stmts else 0,
        "files": files,
        "never_run": [f"{f['file']}:{f['function']}" for f in functions if f["pct"] == 0],
        "least_covered": functions[:top],
    }
