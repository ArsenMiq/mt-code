"""Where execution starts: scripts, main blocks, routes, CLI commands, agent tools, graphs."""

from __future__ import annotations

import ast
import json
import re
import tomllib
from collections.abc import Callable
from pathlib import PurePosixPath

from mt_code.codebase.index.python_imports import ModuleIndex
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.index.tags import parse_python
from mt_code.codebase.models import CodeRef, EntryPoint, EntryPointKind, FileRecord, Symbol

TextLoader = Callable[[str], str | None]

_HTTP_METHODS = {
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "head",
    "options",
    "route",
    "websocket",
    "api_route",
}
_HTTP_OWNERS_EXCLUDED = {"self", "cls", "os", "dict", "requests", "httpx", "session", "client"}
_TOOL_FACTORIES = {"StructuredTool.from_function", "Tool.from_function", "FunctionTool", "FastMCP"}

_REGEX_MAINS: dict[str, re.Pattern[str]] = {
    "go": re.compile(r"^\s*func\s+main\s*\("),
    "rust": re.compile(r"^\s*(pub\s+)?(async\s+)?fn\s+main\s*\("),
    "java": re.compile(r"static\s+void\s+main\s*\("),
    "kotlin": re.compile(r"^\s*fun\s+main\s*\("),
    "csharp": re.compile(r"static\s+(async\s+)?\w*\s*Main\s*\("),
    "c": re.compile(r"^\s*int\s+main\s*\("),
    "cpp": re.compile(r"^\s*int\s+main\s*\("),
}
_JS_ROUTE = re.compile(
    r"\b(app|router|server)\.(get|post|put|delete|patch|all|use)\(\s*['\"`]([^'\"`]+)"
)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return f"{owner}.{node.attr}" if owner else node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _first_str_arg(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return arg.value
        for keyword in node.keywords:
            if keyword.arg in {"path", "name", "rule"} and isinstance(keyword.value, ast.Constant):
                return str(keyword.value.value)
    return ""


def _classify_decorator(decorator: ast.AST) -> tuple[EntryPointKind, str] | None:
    dotted = _dotted(decorator)
    if not dotted:
        return None
    parts = dotted.split(".")
    last, owner = parts[-1], parts[0]
    if len(parts) >= 2 and last in _HTTP_METHODS and owner not in _HTTP_OWNERS_EXCLUDED:
        route = _first_str_arg(decorator)
        return "http_route", f"{last.upper()} {route}".strip()
    if (last in {"command", "group"} and len(parts) >= 2) or dotted.startswith("click."):
        return "cli_command", dotted
    if last in {"tool", "function_tool"}:
        return "agent_tool", dotted
    if (owner in {"cl", "chainlit", "sio", "socketio"} and last.startswith("on")) or last in {
        "on_message",
        "on_chat_start",
        "event",
    }:
        return "event_handler", dotted
    return None


def _symbol_at(symbols: list[Symbol], line: int) -> Symbol | None:
    best: Symbol | None = None
    for symbol in symbols:
        if symbol.ref.start_line <= line <= symbol.ref.end_line and (
            best is None or symbol.ref.start_line >= best.ref.start_line
        ):
            best = symbol
    return best


class _PythonEntryVisitor(ast.NodeVisitor):
    def __init__(self, record: FileRecord, symbols: list[Symbol]) -> None:
        self.record = record
        self.symbols = symbols
        self.found: list[EntryPoint] = []

    def _ref(self, start: int, end: int, symbol: str | None = None) -> CodeRef:
        return CodeRef(
            path=self.record.path,
            start_line=start,
            end_line=max(start, end),
            sha256=self.record.sha256,
            symbol=symbol,
        )

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        symbol = _symbol_at(self.symbols, node.lineno)
        for decorator in node.decorator_list:
            classified = _classify_decorator(decorator)
            if classified is None:
                continue
            kind, detail = classified
            start = min(d.lineno for d in node.decorator_list)
            self.found.append(
                EntryPoint(
                    kind=kind,
                    name=symbol.qualified_name if symbol else node.name,
                    detail=detail,
                    ref=self._ref(
                        start,
                        node.end_lineno or node.lineno,
                        symbol.qualified_name if symbol else node.name,
                    ),
                )
            )
        self.generic_visit(node)

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_Call(self, node: ast.Call) -> None:
        dotted = _dotted(node.func)
        kind: EntryPointKind | None = None
        if dotted.split(".")[-1] == "StateGraph":
            kind = "graph_builder"
        elif dotted in _TOOL_FACTORIES or dotted.endswith(".from_function"):
            kind = "agent_tool"
        if kind is not None:
            symbol = _symbol_at(self.symbols, node.lineno)
            name = symbol.qualified_name if symbol else f"{self.record.path}:{node.lineno}"
            label = _first_str_arg(node)
            for keyword in node.keywords:
                if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                    label = str(keyword.value.value)
            ref = (
                symbol.ref.model_copy()
                if symbol
                else self._ref(node.lineno, node.end_lineno or node.lineno)
            )
            self.found.append(EntryPoint(kind=kind, name=name, detail=label or dotted, ref=ref))
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        test = node.test
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and any(isinstance(c, ast.Constant) and c.value == "__main__" for c in test.comparators)
        ):
            self.found.append(
                EntryPoint(
                    kind="main_block",
                    name=f"{self.record.path}:__main__",
                    ref=self._ref(node.lineno, node.end_lineno or node.lineno),
                )
            )
        self.generic_visit(node)


def _script_entry(
    name: str, target: str, modules: ModuleIndex, store: IndexStore, detail: str
) -> EntryPoint | None:
    module, _, func = target.partition(":")
    path = modules.lookup(module.strip())
    if path is None:
        return None
    record = store.get_file(path)
    if record is None:
        return None
    func = func.strip().split(".")[-1] if func else ""
    for symbol in store.symbols_in(path):
        if func and symbol.name == func and symbol.parent is None:
            return EntryPoint(kind="console_script", name=name, detail=detail, ref=symbol.ref)
    return EntryPoint(
        kind="console_script",
        name=name,
        detail=detail,
        ref=CodeRef(path=path, start_line=1, end_line=max(1, record.lines), sha256=record.sha256),
    )


def _manifest_entries(
    store: IndexStore, load: TextLoader, modules: ModuleIndex
) -> list[EntryPoint]:
    found: list[EntryPoint] = []
    for record in store.files(eligible_only=True):
        pure = PurePosixPath(record.path)
        if len(pure.parts) > 2 or is_test_path(record.path):
            continue
        name = pure.name
        if name == "pyproject.toml":
            text = load(record.path)
            if not text:
                continue
            try:
                data = tomllib.loads(text)
            except tomllib.TOMLDecodeError:
                continue
            scripts = dict(data.get("project", {}).get("scripts", {}) or {})
            scripts.update(data.get("tool", {}).get("poetry", {}).get("scripts", {}) or {})
            for script, target in scripts.items():
                if isinstance(target, str):
                    entry = _script_entry(
                        script, target, modules, store, f"{record.path} [scripts] {target}"
                    )
                    if entry:
                        found.append(entry)
        elif name == "package.json":
            text = load(record.path)
            if not text:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            base = PurePosixPath(record.path).parent
            targets: dict[str, str] = {}
            if isinstance(data.get("main"), str):
                targets["main"] = data["main"]
            binaries = data.get("bin")
            if isinstance(binaries, str):
                targets[str(data.get("name", "bin"))] = binaries
            elif isinstance(binaries, dict):
                targets.update({k: v for k, v in binaries.items() if isinstance(v, str)})
            for label, target in targets.items():
                rel = (base / target).as_posix().removeprefix("./")
                target_record = store.get_file(rel)
                if target_record and target_record.eligible:
                    found.append(
                        EntryPoint(
                            kind="console_script",
                            name=label,
                            detail=f"{record.path} {label}",
                            ref=CodeRef(
                                path=rel,
                                start_line=1,
                                end_line=max(1, target_record.lines),
                                sha256=target_record.sha256,
                            ),
                        )
                    )
    return found


def is_test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    name = pure.name
    return (
        any(part in {"tests", "test", "__tests__", "spec"} for part in pure.parts[:-1])
        or name.startswith("test_")
        or pure.stem.endswith(("_test", ".test", ".spec"))
        or name == "conftest.py"
    )


def detect_entrypoints(store: IndexStore, load: TextLoader) -> list[EntryPoint]:
    records = store.files(eligible_only=True)
    modules = ModuleIndex([r.path for r in records if r.language == "python"])
    found = _manifest_entries(store, load, modules)

    for record in records:
        if is_test_path(record.path):
            continue
        if record.language == "python":
            if PurePosixPath(record.path).name == "__main__.py":
                found.append(
                    EntryPoint(
                        kind="main_module",
                        name=record.path,
                        ref=CodeRef(
                            path=record.path,
                            start_line=1,
                            end_line=max(1, record.lines),
                            sha256=record.sha256,
                        ),
                    )
                )
            text = load(record.path)
            tree = parse_python(text) if text else None
            if tree is None:
                continue
            visitor = _PythonEntryVisitor(record, store.symbols_in(record.path))
            visitor.visit(tree)
            found.extend(visitor.found)
        elif record.language in _REGEX_MAINS or record.language in {
            "javascript",
            "typescript",
            "tsx",
        }:
            text = load(record.path)
            if not text:
                continue
            symbols = store.symbols_in(record.path)
            main_pattern = _REGEX_MAINS.get(record.language or "")
            for number, line in enumerate(text.splitlines(), start=1):
                kind: EntryPointKind | None = None
                detail = ""
                if main_pattern and main_pattern.search(line):
                    kind, detail = "program_main", "main"
                elif (route := _JS_ROUTE.search(line)) is not None:
                    kind, detail = "http_route", f"{route.group(2).upper()} {route.group(3)}"
                if kind is None:
                    continue
                symbol = _symbol_at(symbols, number)
                ref = (
                    symbol.ref
                    if symbol
                    else CodeRef(
                        path=record.path, start_line=number, end_line=number, sha256=record.sha256
                    )
                )
                found.append(
                    EntryPoint(
                        kind=kind,
                        name=symbol.qualified_name if symbol else f"{record.path}:{number}",
                        detail=detail,
                        ref=ref,
                    )
                )

    unique: dict[tuple[str, str, int, str], EntryPoint] = {}
    for entry in found:
        unique.setdefault((entry.kind, entry.ref.path, entry.ref.start_line, entry.name), entry)
    return sorted(unique.values(), key=lambda e: (e.kind, e.ref.path, e.ref.start_line))
