"""Turn model-proposed references into verified ``CodeRef``s or drop them."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, field_validator, model_validator

from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import CodeRef

_INLINE_SPAN = re.compile(r"^(?P<path>.+?)(?:#L?|:)(?P<start>\d+)(?:\s*-\s*L?(?P<end>\d+))?$")


def drop_contained(refs: list[CodeRef]) -> list[CodeRef]:
    """Remove repeats and ranges that lie inside another, keeping the given order."""
    kept: list[CodeRef] = []
    for ref in refs:
        if any(_contains(other, ref) for other in kept):
            continue
        kept = [other for other in kept if not _contains(ref, other)]
        kept.append(ref)
    return kept


def _contains(outer: CodeRef, inner: CodeRef) -> bool:
    return (
        outer.path == inner.path
        and outer.start_line <= inner.start_line
        and inner.end_line <= outer.end_line
    )


class RefDraft(BaseModel):
    path: str
    start_line: int | None = None
    end_line: int | None = None
    symbol: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_strings(cls, value: Any) -> Any:
        if isinstance(value, str):
            return {"path": value}
        return value

    @field_validator("start_line", "end_line", mode="before")
    @classmethod
    def _int_or_none(cls, value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


class RefResolver:
    def __init__(self, store: IndexStore) -> None:
        self._store = store
        self.invalid = 0

    def resolve(self, draft: RefDraft, *, whole_file: bool = True) -> CodeRef | None:
        """``whole_file=False`` rejects a ref that names no line range or known symbol."""
        path = draft.path.strip().strip("`").removeprefix("./").lstrip("/")
        start, end = draft.start_line, draft.end_line
        inline = _INLINE_SPAN.match(path)
        if inline and self._store.get_file(path) is None:
            path = inline.group("path")
            start = start or int(inline.group("start"))
            end = end or int(inline.group("end") or inline.group("start"))
        record = self._store.get_file(path)
        if record is None or not record.eligible:
            self.invalid += 1
            return None
        total = max(1, record.lines)
        symbol = draft.symbol or None
        if start is None and symbol:
            for candidate in self._store.symbols_in(path):
                if symbol in (candidate.qualified_name, candidate.name):
                    start, end = candidate.ref.start_line, candidate.ref.end_line
                    symbol = candidate.qualified_name
                    break
        if start is None:
            if not whole_file:
                self.invalid += 1
                return None
            start, end = 1, total
        end = end if end is not None else start
        if start < 1 or start > total or end < start:
            self.invalid += 1
            return None
        return CodeRef(
            path=path,
            start_line=start,
            end_line=min(end, total),
            sha256=record.sha256,
            symbol=symbol,
        )

    def resolve_all(self, drafts: list[RefDraft], *, whole_file: bool = True) -> list[CodeRef]:
        resolved = [self.resolve(d, whole_file=whole_file) for d in drafts]
        return [ref for ref in resolved if ref is not None]


def cited(text: str, refs: list[CodeRef], *, limit: int = 2) -> str:
    """``text [path#L1-L3, ...]``: a statement with the refs a model may cite back."""
    labels = ", ".join(ref.label() for ref in refs[:limit])
    return f"{text} [{labels}]" if labels else text
