"""Every read goes through here: confined to the root, eligible files only, fresh."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.index.walker import load_source
from mt_code.codebase.models import FileRecord
from mt_code.codebase.settings import CodebaseSettings


class CodeAccessError(ValueError):
    """A read was refused (outside root, symlink, ineligible, unknown symbol, …)."""


@dataclass(frozen=True)
class LoadedFile:
    path: str
    text: str
    sha256: str
    record: FileRecord

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()


class PathGuard:
    def __init__(
        self,
        root: Path,
        store: IndexStore,
        settings: CodebaseSettings,
        reindex: Callable[[str], FileRecord | None],
    ) -> None:
        self._root = root
        self._store = store
        self._settings = settings
        self._reindex = reindex

    def normalize(self, path: str) -> str:
        raw = (path or "").strip().replace("\\", "/")
        if not raw:
            raise CodeAccessError("Empty path")
        candidate = Path(raw)
        if candidate.is_absolute():
            try:
                raw = candidate.relative_to(self._root).as_posix()
            except ValueError as exc:
                raise CodeAccessError(f"Path is outside the codebase root: {path}") from exc
        normalized = os.path.normpath(raw).replace(os.sep, "/")
        if normalized in {".", ""} or normalized.startswith("../") or normalized == "..":
            raise CodeAccessError(f"Path escapes the codebase root: {path}")
        current = self._root
        for part in PurePosixPath(normalized).parts:
            current = current / part
            if current.is_symlink():
                raise CodeAccessError(f"Symlinks are not followed: {path}")
        return normalized

    def load(self, path: str) -> LoadedFile:
        rel = self.normalize(path)
        record = self._store.get_file(rel)
        if record is None:
            record = self._reindex(rel)
        if record is None:
            raise CodeAccessError(f"File is not in the codebase index: {rel}")
        if not record.eligible:
            raise CodeAccessError(
                f"File is not eligible for reading (binary, oversized, ignored type): {rel}"
            )
        source = load_source(self._root / rel, record.language, self._settings.max_file_bytes)
        if source is None:
            self._reindex(rel)
            raise CodeAccessError(f"File is no longer readable: {rel}")
        if source.sha256 != record.sha256:
            refreshed = self._reindex(rel)
            if refreshed is None or not refreshed.eligible:
                raise CodeAccessError(f"File changed and is no longer eligible: {rel}")
            record = refreshed
        return LoadedFile(path=rel, text=source.text, sha256=source.sha256, record=record)
