"""Codebase operations bound to one ``CodebaseService``.

They are handed to the caller that needs them, never placed in a global
registry, so two assessments cannot share a codebase by accident. Every
result is JSON-serializable and carries code references. The chat model
already injected into the service answers ``code_analyse``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from mt_code.codebase.access.guard import CodeAccessError
from mt_code.codebase.service import CodebaseService
from mt_code.masking import mask_secrets


def _dump(value: Any) -> Any:
    """JSON-ready, with credentials masked: tool results go to the caller's model."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, str):
        return mask_secrets(value)
    if isinstance(value, list):
        return [_dump(item) for item in value]
    if isinstance(value, dict):
        return {key: _dump(item) for key, item in value.items()}
    return value


def _safe(fn: Callable[..., Any]) -> Callable[..., dict[str, Any]]:
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return {"result": _dump(fn(*args, **kwargs))}
        except CodeAccessError as exc:
            return {"error": str(exc)}

    return wrapper


@dataclass
class _BoundTool:
    """One service method, called with the same argument dict a model would send."""

    name: str
    _fn: Callable[..., Any]
    _async: bool = False

    def invoke(self, arguments: dict[str, Any]) -> Any:
        if self._async:
            raise RuntimeError(f"{self.name} is async; await ainvoke")
        return self._fn(**arguments)

    async def ainvoke(self, arguments: dict[str, Any]) -> Any:
        if self._async:
            return await self._fn(**arguments)
        return self._fn(**arguments)


def build_codebase_tools(service: CodebaseService) -> list[_BoundTool]:
    def code_read_lines(path: str, start_line: int, end_line: int) -> dict[str, Any]:
        """Read lines start_line..end_line (1-based, inclusive) of a repository file."""
        return _safe(service.read_lines)(path, start_line, end_line)

    def code_read_symbol(symbol: str, path: str | None = None) -> dict[str, Any]:
        """Read one definition by name, Class.method, or path::Name. Ambiguous names list matches."""
        return _safe(service.read_symbol)(symbol, path)

    def code_context_view(path: str, lines: list[int], pad: int = 3) -> dict[str, Any]:
        """Show the given lines with their enclosing class/function headers, the rest folded."""
        return _safe(service.context_view)(path, lines, pad)

    def code_outline(path: str) -> dict[str, Any]:
        """Signatures of every definition in a file, without bodies."""
        return _safe(service.outline)(path)

    def code_search(
        pattern: str, glob: str | None = None, ignore_case: bool = False
    ) -> dict[str, Any]:
        """Regex search across eligible repository files; optional path glob like 'src/**/*.py'."""
        return _safe(service.search_text)(pattern, glob=glob, ignore_case=ignore_case)

    def code_find_references(symbol: str, path: str | None = None) -> dict[str, Any]:
        """Where a symbol is used, with the enclosing caller and resolution confidence."""
        return _safe(service.find_references)(symbol, path)

    def code_repo_map(
        focus_terms: list[str] | None = None,
        focus_paths: list[str] | None = None,
        max_tokens: int = 1024,
    ) -> dict[str, Any]:
        """Ranked outline of the repository steered toward focus terms/paths, within a token budget."""
        return _safe(service.repo_map)(focus_terms or [], focus_paths or [], max_tokens)

    def code_relevant(query: str, k: int = 10) -> dict[str, Any]:
        """Definitions most relevant to a free-text query, as code references."""
        return _safe(service.relevant_code)(query, k)

    async def code_analyse(refs: list[str], question: str) -> dict[str, Any]:
        """Answer a question about code segments ('path#L10-L40' or 'path::Symbol'); claims cite lines."""
        try:
            return {"result": _dump(await service.analyse(list(refs), question))}
        except CodeAccessError as exc:
            return {"error": str(exc)}

    sync_tools: list[Callable[..., dict[str, Any]]] = [
        code_read_lines,
        code_read_symbol,
        code_context_view,
        code_outline,
        code_search,
        code_find_references,
        code_repo_map,
        code_relevant,
    ]
    tools = [_BoundTool(fn.__name__, fn) for fn in sync_tools]
    tools.append(_BoundTool("code_analyse", code_analyse, _async=True))
    return tools
