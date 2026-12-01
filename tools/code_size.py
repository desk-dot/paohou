"""Reproducible Python LOC inventory; no dependencies, sample data or generated output."""
import ast
import io
import json
from pathlib import Path
import tokenize


def count_file(path):
    source = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(source)
    docstring_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstring_lines.update(range(body[0].lineno, body[0].end_lineno + 1))
    active = set()
    ignored = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
               tokenize.DEDENT, tokenize.ENDMARKER, tokenize.ENCODING}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in ignored:
            active.update(range(token.start[0], token.end[0] + 1))
    lines = source.splitlines()
    active -= docstring_lines
    active = {n for n in active if 1 <= n <= len(lines) and lines[n - 1].strip()}
    return {"physical_lines": len(lines), "code_lines": len(active)}


def inventory(root):
    rows = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if any(part.startswith(".venv") or part in (".git", "__pycache__", "outputs", "private") for part in relative.parts):
            continue
        category = "tests" if relative.parts[0] == "tests" else "tools" if relative.parts[0] == "tools" else "program"
        rows.append({"file": relative.as_posix(), "category": category, **count_file(path)})
    totals = {category: {"files": sum(r["category"] == category for r in rows),
                         **{key: sum(r[key] for r in rows if r["category"] == category)
                            for key in ("physical_lines", "code_lines")}}
              for category in ("program", "tests", "tools")}
    return {"definition": "code_lines排除空行、注释及模块/类/函数docstring；保留实际SQL、提示词等字符串常量。不是行业唯一有效代码定义。",
            "totals": totals, "files": rows}


if __name__ == "__main__":
    print(json.dumps(inventory(Path(__file__).resolve().parents[1]), ensure_ascii=False, indent=2))
