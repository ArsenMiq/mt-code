"""Definitions (with full spans) and references for one source file.

Python always uses the standard-library ``ast`` so results do not depend on the
optional extra. Other languages use tree-sitter with the vendored aider tag
queries when ``monat[codebase]`` is installed, and are file-level only otherwise.
"""

from __future__ import annotations

import ast
import warnings
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from mt_code.codebase.models import CodeRef, Reference, Symbol, SymbolKind
from mt_code.logging import get_logger

log = get_logger("codebase.tags")

_QUERIES = Path(__file__).parent / "queries"
_QUERY_ALIASES = {"tsx": "typescript"}


@dataclass
class ParsedFile:
    symbols: list[Symbol] = field(default_factory=list)
    refs: list[Reference] = field(default_factory=list)
    parser: str = "none"


def tree_sitter_available() -> bool:
    try:
        import grep_ast.tsl  # noqa: F401
        import tree_sitter  # noqa: F401
    except ImportError:
        return False
    return True


def extract(path: str, language: str | None, text: str, sha256: str) -> ParsedFile:
    if language == "python":
        return _extract_python(path, text, sha256)
    if language and tree_sitter_available():
        try:
            return _extract_tree_sitter(path, language, text, sha256)
        except Exception as exc:  # grammar/query mismatch must not break indexing
            log.debug("tree-sitter skipped %s: %s", path, exc)
    return ParsedFile()


# --------------------------------------------------------------------------- #
# Python
# --------------------------------------------------------------------------- #


class _PythonVisitor(ast.NodeVisitor):
    def __init__(self, path: str, sha256: str) -> None:
        self.path = path
        self.sha256 = sha256
        self.symbols: list[Symbol] = []
        self.refs: list[Reference] = []
        self._scope: list[tuple[str, str]] = []  # (qualified_name, kind)

    def _add(self, node: ast.AST, name: str, kind: SymbolKind) -> str:
        parent = self._scope[-1][0] if self._scope else None
        qualified = f"{parent}.{name}" if parent else name
        decorators = getattr(node, "decorator_list", [])
        start = min([node.lineno, *(d.lineno for d in decorators)])  # type: ignore[attr-defined]
        end = getattr(node, "end_lineno", None) or node.lineno  # type: ignore[attr-defined]
        self.symbols.append(
            Symbol(
                name=name,
                qualified_name=qualified,
                kind=kind,
                parent=parent,
                ref=CodeRef(
                    path=self.path,
                    start_line=start,
                    end_line=end,
                    sha256=self.sha256,
                    symbol=qualified,
                ),
            )
        )
        return qualified

    def _ref(self, name: str, line: int, qualifier: str | None = None) -> None:
        self.refs.append(Reference(path=self.path, name=name, line=line, qualifier=qualifier))

    def _ref_expr(self, node: ast.AST) -> None:
        if isinstance(node, ast.Name):
            self._ref(node.id, node.lineno)
        elif isinstance(node, ast.Attribute):
            self._ref(node.attr, node.lineno, _dotted_owner(node.value))
        elif isinstance(node, ast.Call):
            self._ref_expr(node.func)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for base in node.bases:
            self._ref_expr(base)
        for decorator in node.decorator_list:
            self._ref_expr(decorator)
        qualified = self._add(node, node.name, "class")
        self._scope.append((qualified, "class"))
        self.generic_visit(node)
        self._scope.pop()

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for decorator in node.decorator_list:
            self._ref_expr(decorator)
        in_class = bool(self._scope) and self._scope[-1][1] == "class"
        qualified = self._add(node, node.name, "method" if in_class else "function")
        self._scope.append((qualified, "function"))
        self.generic_visit(node)
        self._scope.pop()

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_Assign(self, node: ast.Assign) -> None:
        if not self._scope:
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.isupper():
                    self._add(node, target.id, "constant")
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if not self._scope and isinstance(node.target, ast.Name) and node.target.id.isupper():
            self._add(node, node.target.id, "constant")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        self._ref_expr(node.func)
        self.generic_visit(node)


def _dotted_owner(node: ast.AST) -> str:
    """``a.b`` for ``a.b.c(...)``; ``""`` when the owner is an expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted_owner(node.value)
        return f"{owner}.{node.attr}" if owner else ""
    return ""


def parse_python(text: str) -> ast.Module | None:
    """Parse target source; its compile-time warnings belong to the target, not to us."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def _extract_python(path: str, text: str, sha256: str) -> ParsedFile:
    tree = parse_python(text)
    if tree is None:
        return ParsedFile(parser="python-ast-error")
    visitor = _PythonVisitor(path, sha256)
    visitor.visit(tree)
    return ParsedFile(symbols=visitor.symbols, refs=visitor.refs, parser="python-ast")


# --------------------------------------------------------------------------- #
# tree-sitter
# --------------------------------------------------------------------------- #

_KIND_BY_TAG: dict[str, SymbolKind] = {
    "class": "class",
    "interface": "class",
    "struct": "class",
    "enum": "class",
    "type": "class",
    "trait": "class",
    "module": "other",
    "function": "function",
    "method": "method",
    "constant": "constant",
    "macro": "other",
}


@cache
def _query_source(language: str) -> str | None:
    query_file = _QUERIES / f"{_QUERY_ALIASES.get(language, language)}-tags.scm"
    return query_file.read_text(encoding="utf-8") if query_file.is_file() else None


@cache
def _compiled(language: str) -> tuple[Any, Any] | None:
    source = _query_source(language)
    if source is None:
        return None
    from grep_ast.tsl import get_language, get_parser
    from tree_sitter import Query

    return get_parser(language), Query(get_language(language), source)


def _matches(query: Any, node: Any) -> list[tuple[int, dict[str, list[Any]]]]:
    if hasattr(query, "matches"):  # tree-sitter < 0.24
        return list(query.matches(node))
    from tree_sitter import QueryCursor

    return list(QueryCursor(query).matches(node))


def _extract_tree_sitter(path: str, language: str, text: str, sha256: str) -> ParsedFile:
    compiled = _compiled(language)
    if compiled is None:
        return ParsedFile()
    parser, query = compiled
    tree = parser.parse(text.encode("utf-8"))

    raw_defs: list[tuple[int, int, str, SymbolKind]] = []
    refs: list[Reference] = []
    for _pattern, captures in _matches(query, tree.root_node):
        for tag, nodes in captures.items():
            if tag.startswith("name.definition."):
                suffix = tag.rsplit(".", 1)[-1]
                kind = _KIND_BY_TAG.get(suffix, "other")
                outer = captures.get(f"definition.{suffix}")
                for name_node in nodes:
                    span = outer[0] if outer else (name_node.parent or name_node)
                    name = name_node.text.decode("utf-8", errors="replace")
                    raw_defs.append((span.start_point[0] + 1, span.end_point[0] + 1, name, kind))
            elif tag.startswith("name.reference."):
                for node in nodes:
                    refs.append(
                        Reference(
                            path=path,
                            name=node.text.decode("utf-8", errors="replace"),
                            line=node.start_point[0] + 1,
                        )
                    )

    symbols = _nest(path, sha256, sorted(set(raw_defs), key=lambda d: (d[0], -d[1], d[2])))
    return ParsedFile(symbols=symbols, refs=refs, parser="tree-sitter")


def _nest(path: str, sha256: str, defs: list[tuple[int, int, str, SymbolKind]]) -> list[Symbol]:
    """Attach each definition to the innermost definition whose span contains it."""
    symbols: list[Symbol] = []
    stack: list[Symbol] = []
    for start, end, name, kind in defs:
        while stack and not (stack[-1].ref.start_line <= start and end <= stack[-1].ref.end_line):
            stack.pop()
        parent = stack[-1] if stack else None
        if parent is not None and parent.kind == "class" and kind == "function":
            kind = "method"
        qualified = f"{parent.qualified_name}.{name}" if parent else name
        symbol = Symbol(
            name=name,
            qualified_name=qualified,
            kind=kind,
            parent=parent.qualified_name if parent else None,
            ref=CodeRef(path=path, start_line=start, end_line=end, sha256=sha256, symbol=qualified),
        )
        symbols.append(symbol)
        stack.append(symbol)
    return symbols
