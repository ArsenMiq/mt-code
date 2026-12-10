"""Build and incrementally refresh the index. Unchanged files are never re-parsed."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from mt_code.codebase.index import tags
from mt_code.codebase.index.python_imports import ModuleIndex, extract_imports
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.index.walker import Candidate, build_ignore_spec, load_source, walk
from mt_code.codebase.models import FileRecord, ImportEdge, Snapshot
from mt_code.codebase.settings import CodebaseSettings
from mt_code.codebase.sources.base import RepoSource
from mt_code.logging import get_logger

log = get_logger("codebase.indexer")


@dataclass
class IndexDiff:
    snapshot: Snapshot
    previous: Snapshot | None
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    affected_symbols: list[str] = field(default_factory=list)
    parsed: int = 0

    @property
    def changed(self) -> list[str]:
        return [*self.added, *self.modified, *self.deleted]


def snapshot_id(records: list[FileRecord]) -> str:
    digest = hashlib.sha256()
    for record in sorted(records, key=lambda r: r.path):
        if record.eligible:
            digest.update(f"{record.path}\0{record.sha256}\n".encode())
    return digest.hexdigest()[:16]


class Indexer:
    def __init__(self, source: RepoSource, store: IndexStore, settings: CodebaseSettings) -> None:
        self._source = source
        self._store = store
        self._settings = settings

    def build(self) -> IndexDiff:
        root = self._source.root
        candidates = walk(root, build_ignore_spec(root))
        existing = {record.path: record for record in self._store.files()}
        previous = self._store.latest_snapshot()

        added: list[str] = []
        modified: list[str] = []
        affected: set[str] = set()
        parsed = 0
        records: list[FileRecord] = []
        for candidate in candidates:
            before = existing.get(candidate.rel_path)
            old_keys = (
                self._symbol_keys(candidate.rel_path) if before and before.eligible else set()
            )
            record, did_parse = self._index_candidate(candidate, before)
            records.append(record)
            if before is None:
                added.append(candidate.rel_path)
            elif (before.sha256, before.eligible) != (record.sha256, record.eligible):
                modified.append(candidate.rel_path)
                affected.update(old_keys)
            if did_parse:
                parsed += 1
                affected.update(self._symbol_keys(candidate.rel_path))

        seen = {candidate.rel_path for candidate in candidates}
        deleted = sorted(set(existing) - seen)
        for path in deleted:
            affected.update(self._symbol_keys(path))
            self._store.delete_file(path)

        if added or modified or deleted or previous is None:
            self._resolve_imports()

        snapshot = Snapshot(
            id=snapshot_id(records),
            root=str(root),
            file_count=len(records),
            git_head=self._source.git_head(),
        )
        if previous is None or previous.id != snapshot.id:
            self._store.add_snapshot(snapshot)
        else:
            snapshot = previous
        log.info(
            "Indexed %s: %d files (%d parsed, +%d ~%d -%d)",
            root,
            len(records),
            parsed,
            len(added),
            len(modified),
            len(deleted),
        )
        return IndexDiff(
            snapshot=snapshot,
            previous=previous,
            added=added,
            modified=modified,
            deleted=deleted,
            affected_symbols=sorted(affected),
            parsed=parsed,
        )

    def reindex_file(self, rel_path: str) -> FileRecord | None:
        """Re-read one file whose content no longer matches the index."""
        abs_path = self._source.root / rel_path
        before = self._store.get_file(rel_path)
        if not abs_path.is_file() or abs_path.is_symlink():
            if before is not None:
                self._store.delete_file(rel_path)
            return None
        candidate = Candidate(
            rel_path=rel_path,
            abs_path=abs_path,
            size=abs_path.stat().st_size,
            language=before.language if before else None,
        )
        record, _ = self._index_candidate(candidate, before)
        self._resolve_imports()
        return record

    # ---------------------------------------------------------------------- #
    def _index_candidate(
        self, candidate: Candidate, before: FileRecord | None
    ) -> tuple[FileRecord, bool]:
        source = load_source(candidate.abs_path, candidate.language, self._settings.max_file_bytes)
        if source is None:
            record = FileRecord(
                path=candidate.rel_path,
                language=candidate.language,
                size=candidate.size,
                eligible=False,
            )
            if before != record:
                self._store.write_file(record, [], [], [])
            return record, False

        if before is not None and before.eligible and before.sha256 == source.sha256:
            return before, False

        parsed = tags.extract(candidate.rel_path, candidate.language, source.text, source.sha256)
        imports: list[ImportEdge] = []
        if candidate.language == "python":
            tree = tags.parse_python(source.text)
            if tree is not None:
                imports = extract_imports(candidate.rel_path, tree)
        record = FileRecord(
            path=candidate.rel_path,
            language=candidate.language,
            sha256=source.sha256,
            size=candidate.size,
            lines=source.lines,
            eligible=True,
            parser=parsed.parser,
        )
        self._store.write_file(record, parsed.symbols, parsed.refs, imports)
        return record, True

    def _symbol_keys(self, path: str) -> set[str]:
        return {f"{path}::{s.qualified_name}" for s in self._store.symbols_in(path)}

    def _resolve_imports(self) -> None:
        python_paths = [
            r.path for r in self._store.files(eligible_only=True) if r.language == "python"
        ]
        modules = ModuleIndex(python_paths)
        self._store.set_import_targets(
            [(row_id, modules.resolve(edge)) for row_id, edge in self._store.import_rows()]
        )
