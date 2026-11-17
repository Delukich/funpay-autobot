"""Finds the translatable strings in the code base (development tool).

Used by ``scripts/i18n_check.py`` and by the tests to make sure that every
user-facing Ukrainian string has an English translation.

* Templates: the first argument of ``_("...")`` calls.
* Scripts: string and template literals with Cyrillic letters.
* Python: string constants and f-strings with Cyrillic letters (docstrings are
  skipped). ``{expr}`` parts become ``{0}``, ``{1}``... exactly as the
  translator expects them.
"""

import ast
import re
from pathlib import Path

from app.core.i18n import has_cyrillic

ROOT = Path(__file__).resolve().parents[2]

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _unescape(raw: str) -> str:
    out, i = [], 0
    while i < len(raw):
        c = raw[i]
        if c != "\\" or i + 1 >= len(raw):
            out.append(c)
            i += 1
            continue
        nxt = raw[i + 1]
        if nxt == "u" and raw[i + 2:i + 3] == "{":
            end = raw.index("}", i)
            out.append(chr(int(raw[i + 3:end], 16)))
            i = end + 1
        elif nxt == "u":
            out.append(chr(int(raw[i + 2:i + 6], 16)))
            i += 6
        elif nxt == "x":
            out.append(chr(int(raw[i + 2:i + 4], 16)))
            i += 4
        elif nxt == "\n":
            i += 2
        else:
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
    return "".join(out)


# ---------------------------------------------------------------- JavaScript

def extract_js(source: str) -> set[str]:
    found: set[str] = set()
    _scan_code(source, 0, found, False)
    return {text for text in found if has_cyrillic(text)}


def _scan_code(src: str, i: int, out: set[str], in_expr: bool) -> int:
    depth, prev, n = 0, "", len(src)
    while i < n:
        c = src[i]
        two = src[i:i + 2]
        if two == "//":
            while i < n and src[i] != "\n":
                i += 1
        elif two == "/*":
            i = src.index("*/", i + 2) + 2
        elif c in "'\"":
            end = i + 1
            while src[end] != c:
                end += 2 if src[end] == "\\" else 1
            out.add(_unescape(src[i + 1:end]))
            i, prev = end + 1, '"'
        elif c == "`":
            message, i = _read_template(src, i, out)
            out.add(message)
            prev = '"'
        elif c == "/" and (prev == "" or prev in "(,=:[!&|?{};"):
            i += 1  # a regular expression literal
            in_class = False
            while i < n and (src[i] != "/" or in_class):
                if src[i] == "\\":
                    i += 1
                elif src[i] == "[":
                    in_class = True
                elif src[i] == "]":
                    in_class = False
                i += 1
            i += 1
            prev = ")"
        elif c == "{":
            depth += 1
            i, prev = i + 1, "{"
        elif c == "}":
            if in_expr and depth == 0:
                return i
            depth -= 1
            i, prev = i + 1, "}"
        else:
            if not c.isspace():
                prev = c
            i += 1
    return i


def _read_template(src: str, i: int, out: set[str]) -> tuple[str, int]:
    parts, count, i = [], 0, i + 1
    while src[i] != "`":
        if src[i] == "\\":
            parts.append(src[i:i + 2])
            i += 2
        elif src[i:i + 2] == "${":
            i = _scan_code(src, i + 2, out, True) + 1
            parts.append("{%d}" % count)
            count += 1
        else:
            parts.append(src[i])
            i += 1
    return _unescape("".join(parts)), i + 1


_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


def extract_template_scripts(source: str) -> set[str]:
    found: set[str] = set()
    for block in _SCRIPT.findall(source):
        found |= extract_js(block)
    return found


# ------------------------------------------------------------------ Templates

_CALL = re.compile(r"""\b_\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""", re.S)


def extract_template_calls(source: str) -> set[str]:
    found = set()
    for literal in _CALL.findall(source):
        found.add(_unescape(literal[1:-1]))
    return {text for text in found if has_cyrillic(text)}


# --------------------------------------------------------------------- Python

class _PythonStrings(ast.NodeVisitor):
    def __init__(self):
        self.found: set[str] = set()

    def _skip_docstring(self, node):
        body = getattr(node, "body", None)
        if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
            body[0].value.value = ""  # not a message

    def visit_Module(self, node):
        self._skip_docstring(node)
        self.generic_visit(node)

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = lambda self, node: (
        self._skip_docstring(node), self.generic_visit(node))[1]

    def visit_Constant(self, node):
        if isinstance(node.value, str) and has_cyrillic(node.value):
            self.found.add(node.value)

    def visit_JoinedStr(self, node):
        parts, count = [], 0
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                parts.append("{%d}" % count)
                count += 1
                self.visit(value.value)
        text = "".join(parts)
        if has_cyrillic(text):
            self.found.add(text)


def extract_python(source: str) -> set[str]:
    visitor = _PythonStrings()
    visitor.visit(ast.parse(source))
    return visitor.found


# ----------------------------------------------------------------- Whole tree

def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def collect(root: Path = ROOT) -> dict[str, dict[str, set[str]]]:
    """{area: {relative path: message ids}} for templates, scripts and Python code."""
    result: dict[str, dict[str, set[str]]] = {"templates": {}, "scripts": {}, "python": {}}
    for path in sorted((root / "app/templates").glob("*.html")):
        source = read(path)
        rel = path.relative_to(root).as_posix()
        result["templates"][rel] = extract_template_calls(source)
        result["scripts"][rel] = extract_template_scripts(source)
    for path in sorted((root / "app/static").glob("*.js")):
        result["scripts"][path.relative_to(root).as_posix()] = extract_js(read(path))
    for path in sorted((root / "app").rglob("*.py")):
        if "i18n" in path.parts or path.name == "i18n.py":
            continue
        found = extract_python(read(path))
        if found:
            result["python"][path.relative_to(root).as_posix()] = found
    return result
