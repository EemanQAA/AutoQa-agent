"""Function-level patching shared by the Fix agent, the Verifier and --apply."""
import ast
import textwrap
from pathlib import Path


def replace_function(path, func_name, new_src):
    """Replace a top-level or nested function by name. Returns (old_text, new_text)."""
    path = Path(path)
    old = path.read_text()
    tree = ast.parse(old)
    node = next((n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func_name), None)
    if node is None:
        raise ValueError(f"Function {func_name} not found in {path}")
    start = min([d.lineno for d in node.decorator_list] + [node.lineno])
    lines = old.splitlines(keepends=True)
    indent = " " * node.col_offset
    body = textwrap.indent(textwrap.dedent(new_src).strip("\n"), indent) + "\n"
    new = "".join(lines[:start - 1]) + body + "".join(lines[node.end_lineno:])
    tree2 = ast.parse(new)  # raises SyntaxError for a broken patch
    if not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func_name
               for n in ast.walk(tree2)):
        raise ValueError(f"Patched code no longer defines {func_name}")
    path.write_text(new)
    return old, new
