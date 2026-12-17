"""Deterministic code changes for existing Python projects (Mission 2.9).

This is the Developer's craft for the one family of engineering tasks AETHER can do today without a language model: fixing the
issues that its own static review (aether/reviewcheck.py) reports. Each recipe is a small, exact edit, found by parsing the code
(never by guessing from text), and each one is reported with the line it changed, so a reviewer can check it against the diff:

  bare_except      `except:`                     ->  `except Exception:`
  mutable_default  `def f(a=[])`                 ->  `def f(a=None)` plus `if a is None: a = []` at the top of the body
  yaml_safe_load   `yaml.load(x)` (no Loader)    ->  `yaml.safe_load(x)`

The module is pure: it takes text and returns text, edits and the reasons for anything it did not change. It reads no files, runs
nothing and imports nothing from the project it edits. A change that would leave a file that does not parse is discarded and
reported as skipped.
"""

import ast
import difflib
import re
from dataclasses import dataclass

RECIPES = {
    "bare_except": "Replace a bare `except:` with `except Exception:`",
    "mutable_default": "Replace a mutable default argument with None and create the value inside the function",
    "yaml_safe_load": "Replace `yaml.load(...)` that has no Loader with `yaml.safe_load(...)`",
}
MAX_FILE_CHARS = 400_000

_PATTERNS = (
    ("bare_except", re.compile(r"bare[\s_-]*`?except|except\s*:\s*clause|bare\s+exception\s+handler")),
    ("mutable_default", re.compile(r"mutable[\s_-]*default")),
    ("yaml_safe_load", re.compile(r"yaml\.load|safe_load|unsafe\s+yaml|yaml\s+deserial")),
)
_GENERIC = re.compile(r"\b(?:fix|resolve|address|repair|correct|clean\s*up)\b.{0,40}\b(?:review\s+findings?|findings?\s+(?:of|from|in)\s+the\s+review|"
                      r"issues?\s+(?:found|reported|flagged)|potential\s+issues?|code\s+review\s+(?:findings?|issues?))")


def select_recipes(requirement: str) -> list[str]:
    """The recipes a request asks for, in a fixed order. Empty when the request is not one this module can do: nothing is guessed."""
    text = " ".join((requirement or "").lower().split())
    chosen = [key for key, pattern in _PATTERNS if pattern.search(text)]
    if not chosen and _GENERIC.search(text):
        chosen = list(RECIPES)
    return chosen


@dataclass
class _Op:
    index: int          # position in the list of lines
    order: int          # 0 = replace within a line, 1 = insert before the line at `index`
    col: int = 0
    end_col: int = 0
    text: str = ""
    lines: tuple = ()


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _is_mutable(node) -> bool:
    return isinstance(node, (ast.List, ast.Dict, ast.Set)) or (
        isinstance(node, ast.Call) and _dotted(node.func) in ("list", "dict", "set") and not node.args and not node.keywords)


def _segment(line: str, col: int, end_col: int) -> str:
    return line.encode("utf-8")[col:end_col].decode("utf-8")


def _splice(line: str, col: int, end_col: int, text: str) -> str:
    raw = line.encode("utf-8")
    return (raw[:col] + text.encode("utf-8") + raw[end_col:]).decode("utf-8")


def apply_recipes(path: str, text: str, recipes: list[str]) -> tuple[str, list[dict], list[dict]]:
    """(new text, edits made, things skipped with the reason). The input is returned unchanged when nothing applies or the result would
    not parse. Each edit: {rule, line, before, after} (line numbers are those of the ORIGINAL file)."""
    if len(text) > MAX_FILE_CHARS or not path.endswith(".py"):
        return text, [], []
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError):
        return text, [], [{"path": path, "rule": "", "line": 0, "reason": "the file does not parse, so nothing was changed in it"}]
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(eol)
    ops: list[_Op] = []
    edits: list[dict] = []
    skipped: list[dict] = []

    def skip(rule: str, line: int, reason: str) -> None:
        skipped.append({"path": path, "rule": rule, "line": line, "reason": reason})

    for node in ast.walk(tree):
        if "bare_except" in recipes and isinstance(node, ast.ExceptHandler) and node.type is None:
            source = lines[node.lineno - 1]
            match = re.match(r"^(\s*)except(\s*):", source)
            if not match:
                skip("bare_except", node.lineno, "the handler is not written on one line in the usual way")
                continue
            ops.append(_Op(node.lineno - 1, 0, len(match.group(1)), match.end(), "except Exception:"))
            edits.append(_edit("bare_except", node.lineno, source, len(match.group(1)), match.end(), "except Exception:"))
        elif "yaml_safe_load" in recipes and isinstance(node, ast.Call) and _dotted(node.func) == "yaml.load" \
                and not any(k.arg == "Loader" for k in node.keywords) and len(node.args) < 2:
            func = node.func
            if func.lineno != func.end_lineno:
                skip("yaml_safe_load", node.lineno, "the call spans several lines")
                continue
            source = lines[func.lineno - 1]
            ops.append(_Op(func.lineno - 1, 0, func.col_offset, func.end_col_offset, "yaml.safe_load"))
            edits.append(_edit("yaml_safe_load", func.lineno, source, func.col_offset, func.end_col_offset, "yaml.safe_load"))
        elif "mutable_default" in recipes and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _mutable_defaults(node, lines, ops, edits, skip)

    # Apply bottom-up so earlier line numbers stay valid; within a line, in-line replacements before insertions.
    new_lines = list(lines)
    for op in sorted(ops, key=lambda o: (o.index, -o.order, o.col), reverse=True):
        if op.order == 0:
            new_lines[op.index] = _splice(new_lines[op.index], op.col, op.end_col, op.text)
        else:
            new_lines[op.index:op.index] = list(op.lines)
    new_text = eol.join(new_lines)
    if new_text == text:
        return text, [], skipped
    try:
        ast.parse(new_text, filename=path)
    except (SyntaxError, ValueError):
        return text, [], skipped + [{"path": path, "rule": "", "line": 0, "reason": "the edited file would not parse, so the edits to it were discarded"}]
    edits.sort(key=lambda e: (e["line"], e["rule"]))
    return new_text, edits, skipped


def _mutable_defaults(node, lines: list[str], ops: list[_Op], edits: list[dict], skip) -> None:
    positional = node.args.posonlyargs + node.args.args
    pairs = list(zip(positional[len(positional) - len(node.args.defaults):], node.args.defaults))
    pairs += [(a, d) for a, d in zip(node.args.kwonlyargs, node.args.kw_defaults) if d is not None]
    found = [(arg, default) for arg, default in pairs if _is_mutable(default)]
    if not found:
        return
    first = node.body[0]
    docstring = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str)
    header_end = max(d.end_lineno for _, d in found)
    if first.lineno <= header_end or (first.lineno == node.lineno):
        for arg, default in found:
            skip("mutable_default", default.lineno, f"`{node.name}` has its body on the same line as its signature")
        return
    indent = lines[first.lineno - 1][:first.col_offset]
    if indent.strip():
        for arg, default in found:
            skip("mutable_default", default.lineno, f"`{node.name}` has an unusual layout")
        return
    insert_at = first.end_lineno if docstring else first.lineno - 1   # index of the line to insert before
    body = []
    for arg, default in found:
        if default.lineno != default.end_lineno:
            skip("mutable_default", default.lineno, f"the default of `{arg.arg}` spans several lines")
            continue
        original = _segment(lines[default.lineno - 1], default.col_offset, default.end_col_offset)
        source = lines[default.lineno - 1]
        ops.append(_Op(default.lineno - 1, 0, default.col_offset, default.end_col_offset, "None"))
        edits.append(_edit("mutable_default", default.lineno, source, default.col_offset, default.end_col_offset, "None"))
        body += [f"{indent}if {arg.arg} is None:", f"{indent}    {arg.arg} = {original}"]
    if body:
        ops.append(_Op(insert_at, 1, lines=tuple(body)))


def _edit(rule: str, line: int, source: str, col: int, end_col: int, text: str) -> dict:
    return {"rule": rule, "line": line, "before": source.strip(), "after": _splice(source, col, end_col, text).strip()}


def unified_diff(path: str, before: str, after: str, created: bool = False) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile="/dev/null" if created else f"a/{path}", tofile=f"b/{path}", n=3))
