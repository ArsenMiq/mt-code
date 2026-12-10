"""Text search and reference navigation (callers / callees) over the index.

Python references are *resolved* when the using file is the defining file or
imports it; otherwise a reference counts as a *name match* only when no other
definition of the same name is imported there.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from mt_code.codebase.access.guard import CodeAccessError, PathGuard
from mt_code.codebase.access.reader import CodeReader
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import CallEdge, CodeRef, Confidence, Reference, SearchHit, Symbol
from mt_code.codebase.settings import CodebaseSettings


def _glob_match(path: str, pattern: str) -> bool:
    pure = PurePosixPath(path)
    if "/" not in pattern:
        return pure.match(pattern)
    return pure.full_match(pattern)


class CodeSearch:
    def __init__(
        self,
        guard: PathGuard,
        store: IndexStore,
        reader: CodeReader,
        settings: CodebaseSettings,
    ) -> None:
        self._guard = guard
        self._store = store
        self._reader = reader
        self._settings = settings

    def search_text(
        self,
        pattern: str,
        *,
        glob: str | None = None,
        max_hits: int | None = None,
        ignore_case: bool = False,
    ) -> list[SearchHit]:
        try:
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            raise CodeAccessError(f"Invalid regular expression {pattern!r}: {exc}") from exc
        limit = max_hits or self._settings.max_search_hits
        hits: list[SearchHit] = []
        for record in self._store.files(eligible_only=True):
            if glob and not _glob_match(record.path, glob):
                continue
            try:
                loaded = self._guard.load(record.path)
            except CodeAccessError:
                continue
            for number, line in enumerate(loaded.lines, start=1):
                if regex.search(line):
                    hits.append(
                        SearchHit(
                            text=line[:300],
                            ref=CodeRef(
                                path=loaded.path,
                                start_line=number,
                                end_line=number,
                                sha256=loaded.sha256,
                            ),
                        )
                    )
                    if len(hits) >= limit:
                        return hits
        return hits

    def find_symbol(self, spec: str, path: str | None = None) -> list[Symbol]:
        return self._reader.find_symbols(spec, path)

    # -- navigation ---------------------------------------------------------- #
    def _imported_targets(self, path: str) -> set[str]:
        return {e.target_path for e in self._store.imports_of(path) if e.target_path}

    def _external_names(self, path: str) -> set[str]:
        """Names in ``path`` bound by imports that do not resolve into the repo."""
        names: set[str] = set()
        for edge in self._store.imports_of(path):
            if edge.target_path:
                continue
            if edge.names:
                names.update(edge.names)
            else:
                names.add(edge.module.split(".")[0])
        return names

    @staticmethod
    def _is_external(ref: Reference, external: set[str]) -> bool:
        return ref.qualifier is not None and ref.qualifier.split(".")[0] in external

    def _confidence(self, user: str, definer: str, name: str) -> Confidence | None:
        if user == definer:
            return "resolved"
        imported = self._imported_targets(user)
        if definer in imported:
            return "resolved"
        other_definers = {s.ref.path for s in self._store.symbols_named(name) if s.name == name}
        if (other_definers - {definer}) & imported:
            return None
        return "name_match"

    def callers(self, spec: str, path: str | None = None) -> list[CallEdge]:
        targets = self._reader.find_symbols(spec, path)
        if not targets:
            raise CodeAccessError(f"Unknown symbol: {spec}")
        edges: list[CallEdge] = []
        seen: set[tuple[str, int, str]] = set()
        for target in targets:
            for ref in self._store.refs_named(target.name):
                if ref.path == target.ref.path and ref.line == target.ref.start_line:
                    continue
                if self._is_external(ref, self._external_names(ref.path)):
                    continue
                confidence = self._confidence(ref.path, target.ref.path, target.name)
                if confidence is None:
                    continue
                key = (ref.path, ref.line, target.qualified_name)
                if key in seen:
                    continue
                seen.add(key)
                record = self._store.get_file(ref.path)
                enclosing = self._reader.enclosing(ref.path, ref.line)
                edges.append(
                    CallEdge(
                        caller=enclosing.qualified_name if enclosing else None,
                        callee=target.qualified_name,
                        confidence=confidence,
                        target=target.ref,
                        ref=CodeRef(
                            path=ref.path,
                            start_line=ref.line,
                            end_line=ref.line,
                            sha256=record.sha256 if record else "",
                        ),
                    )
                )
        return edges

    def find_references(self, spec: str, path: str | None = None) -> list[CallEdge]:
        if self._reader.find_symbols(spec, path):
            return self.callers(spec, path)
        _, name = spec.rsplit("::", 1) if "::" in spec else (None, spec)
        edges = []
        for ref in self._store.refs_named(name.split(".")[-1]):
            record = self._store.get_file(ref.path)
            enclosing = self._reader.enclosing(ref.path, ref.line)
            edges.append(
                CallEdge(
                    caller=enclosing.qualified_name if enclosing else None,
                    callee=name,
                    confidence="name_match",
                    ref=CodeRef(
                        path=ref.path,
                        start_line=ref.line,
                        end_line=ref.line,
                        sha256=record.sha256 if record else "",
                    ),
                )
            )
        return edges

    def callees(self, spec: str, path: str | None = None) -> list[CallEdge]:
        targets = self._reader.find_symbols(spec, path)
        if not targets:
            raise CodeAccessError(f"Unknown symbol: {spec}")
        edges: list[CallEdge] = []
        for caller in targets:
            edges.extend(
                self.callees_of_span(
                    caller.ref.path,
                    caller.ref.start_line,
                    caller.ref.end_line,
                    caller=caller.qualified_name,
                    exclude=caller.ref,
                )
            )
        return edges

    def callees_of_span(
        self,
        path: str,
        start: int,
        end: int,
        *,
        caller: str | None = None,
        exclude: CodeRef | None = None,
    ) -> list[CallEdge]:
        """Definitions referenced from lines ``start..end`` of ``path``."""
        record = self._store.get_file(path)
        imported = self._imported_targets(path)
        external = self._external_names(path)
        seen: set[str] = set()
        edges: list[CallEdge] = []
        for ref in self._store.refs_in(path):
            if not start <= ref.line <= end or ref.name in seen:
                continue
            if self._is_external(ref, external):
                continue
            definitions = [s for s in self._store.symbols_named(ref.name) if s.name == ref.name]
            if not definitions:
                continue
            local = [s for s in definitions if s.ref.path == path]
            via_import = [s for s in definitions if s.ref.path in imported]
            chosen: Symbol
            confidence: Confidence
            if local:
                chosen, confidence = local[0], "resolved"
            elif via_import:
                chosen, confidence = via_import[0], "resolved"
            elif len(definitions) == 1:
                chosen, confidence = definitions[0], "name_match"
            else:
                continue
            if exclude is not None and chosen.ref == exclude:
                continue
            seen.add(ref.name)
            edges.append(
                CallEdge(
                    caller=caller,
                    callee=chosen.qualified_name,
                    confidence=confidence,
                    target=chosen.ref,
                    ref=CodeRef(
                        path=path,
                        start_line=ref.line,
                        end_line=ref.line,
                        sha256=record.sha256 if record else "",
                    ),
                )
            )
        return edges
