"""``CodebaseService`` — the only public entry point of the codebase package."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter
from collections.abc import AsyncIterator, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from mt_code.codebase.access.guard import CodeAccessError, PathGuard
from mt_code.codebase.access.reader import CodeReader
from mt_code.codebase.access.search import CodeSearch
from mt_code.codebase.analysis.data_summary import PROMPT as DATA_PROMPT
from mt_code.codebase.analysis.data_summary import fallback_data_summary, summarize_data_file
from mt_code.codebase.analysis.docs_digest import collect_docs, fallback_brief
from mt_code.codebase.analysis.file_summary import FileInput, fallback_summary, summarize_file
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    AnalysisError,
    CallCounter,
    model_id,
    version_of,
)
from mt_code.codebase.analysis.narrative import diagnosis_narrative
from mt_code.codebase.analysis.refs import RefDraft, RefResolver, drop_contained
from mt_code.codebase.analysis.segment import analyse_segments, load_segments
from mt_code.codebase.diagnosis.areas import Area, select_areas
from mt_code.codebase.diagnosis.engine import run_diagnosis
from mt_code.codebase.graph.entrypoints import detect_entrypoints
from mt_code.codebase.graph.ranking import matches_terms, rank_codebase, term_stems
from mt_code.codebase.graph.repomap import render_repo_map
from mt_code.codebase.index.indexer import Indexer
from mt_code.codebase.index.languages import is_code
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import (
    CallEdge,
    ChangeSet,
    CodeRef,
    DiagnosisReport,
    FileRecord,
    FileSummary,
    ProjectBrief,
    ReadResult,
    ResourceMap,
    SearchHit,
    SeedEstimate,
    SegmentAnalysis,
    Symbol,
    SymbolLookup,
)
from mt_code.codebase.monitor.refresh import change_set, mark_stale
from mt_code.codebase.monitor.watcher import watch_changes
from mt_code.codebase.roadmap.builder import build_resource_map, estimate_seed
from mt_code.codebase.settings import CodebaseSettings
from mt_code.codebase.sources.base import RepoSource
from mt_code.codebase.sources.local import LocalDirSource
from mt_code.llm import DEFAULT_PROMPTS, Chat, PromptSource
from mt_code.logging import get_logger
from mt_code.reporting import render_diagnosis, render_diagram, render_markdown

log = get_logger("codebase.service")

# A path-like token with a file extension, as a question names a file it wants read.
_FILE_NAME = re.compile(r"[\w./-]+\.(?:ya?ml|json|toml|ini|cfg|md|txt|py|js|ts)\b", re.IGNORECASE)
_MAX_NAMED_FILES = 3
# Lines around a matching line of a docs/data file, so the reader sees its context.
_CONTENT_PAD = 12
# A low-confidence answer is asked again once with the code it said to read next.
_FOLLOW_UP_CONFIDENCE = 0.6
_MAX_FOLLOW_UP_REFS = 3

RefSpec = CodeRef | str


def storage_key(root: Path) -> str:
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in root.name) or "root"
    return f"{safe}-{digest}"


class CodebaseService:
    """Index, summarize, read, analyse, and monitor one codebase.

    The chat model is injected; ``analyse`` can override it per call. ``prompts``
    replaces the built-in system prompts. Nothing is written inside the source
    root — state lives in ``storage_dir``.
    """

    def __init__(
        self,
        source: RepoSource | str | Path,
        model: Chat | None = None,
        settings: CodebaseSettings | None = None,
        *,
        prompts: PromptSource = DEFAULT_PROMPTS,
    ) -> None:
        self.source: RepoSource = (
            source if isinstance(source, RepoSource) else LocalDirSource(source)
        )
        self.model = model
        self.prompts = prompts
        self.settings = settings or CodebaseSettings.from_env()
        self.storage_dir = self.settings.storage_dir / storage_key(self.source.root)
        if self.storage_dir.resolve().is_relative_to(self.source.root):
            raise ValueError("Codebase storage must live outside the analysed root")
        self.store = IndexStore(self.storage_dir / "index.sqlite")
        self.indexer = Indexer(self.source, self.store, self.settings)
        self.guard = PathGuard(self.source.root, self.store, self.settings, self._reindex_file)
        self.reader = CodeReader(self.guard, self.store, self.settings)
        self.search = CodeSearch(self.guard, self.store, self.reader, self.settings)
        self._indexed = False
        self._lock: asyncio.Lock | None = None

    # -- lifecycle ----------------------------------------------------------- #
    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> CodebaseService:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _async_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def ensure_index(self) -> None:
        if not self._indexed:
            self._refresh_index()

    def _refresh_index(self) -> ChangeSet:
        changes = change_set(self, self.indexer.build())
        self._indexed = True
        return changes

    def _reindex_file(self, rel_path: str) -> FileRecord | None:
        before = self.store.get_file(rel_path)
        record = self.indexer.reindex_file(rel_path)
        if before is None and record is not None:
            mark_stale(self, [rel_path], [], [])
        elif before is not None and record is None:
            mark_stale(self, [], [], [rel_path])
        elif before is not None and record is not None and before.sha256 != record.sha256:
            mark_stale(self, [], [rel_path], [])
        return record

    def load_text(self, path: str) -> str | None:
        try:
            return self.guard.load(path).text
        except CodeAccessError:
            return None

    # -- seed / refresh / watch ---------------------------------------------- #
    async def seed(self, *, force: bool = False) -> ResourceMap:
        async with self._async_lock():
            await asyncio.to_thread(self._refresh_index)
            return await build_resource_map(self, force=force)

    def estimate_seed(self, *, force: bool = False) -> SeedEstimate:
        """What ``seed`` would send to the model right now. Sends nothing."""
        self.ensure_index()
        return estimate_seed(self, force=force)

    async def refresh(self, *, resummarize: bool = True) -> ChangeSet:
        async with self._async_lock():
            changes = await asyncio.to_thread(self._refresh_index)
            seeded = self.store.get_meta("resource_map") is not None
            if resummarize and seeded and not changes.is_empty:
                await build_resource_map(self)
            return changes

    def watch(
        self,
        *,
        debounce_ms: int = 1500,
        stop_event: asyncio.Event | None = None,
        resummarize: bool = True,
    ) -> AsyncIterator[ChangeSet]:
        return watch_changes(
            self, debounce_ms=debounce_ms, stop_event=stop_event, resummarize=resummarize
        )

    def resource_map(self) -> ResourceMap | None:
        data = self.store.get_meta("resource_map")
        return ResourceMap.model_validate(data) if data else None

    def save_resource_map(self, resource_map: ResourceMap, markdown: str) -> None:
        self.store.set_meta("resource_map", resource_map.model_dump(mode="json"))
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        (self.storage_dir / "resource_map.json").write_text(
            json.dumps(resource_map.model_dump(mode="json"), indent=2), encoding="utf-8"
        )
        self.markdown_path.write_text(markdown, encoding="utf-8")
        self.markdown_path.with_suffix(".mmd").write_text(
            render_diagram(resource_map), encoding="utf-8"
        )

    @property
    def markdown_path(self) -> Path:
        return self.storage_dir / "resource_map.md"

    def events(self, since: datetime | None = None, limit: int = 500) -> list[dict[str, Any]]:
        return self.store.events(since, limit)

    # -- on-demand summaries ------------------------------------------------- #
    def _brief(self) -> ProjectBrief:
        row = self.store.get_summary("brief", "")
        if row is not None:
            return ProjectBrief.model_validate(row["payload"])
        docs = collect_docs(self.store, self.load_text, self.settings)
        modules = sorted({e.module for e in self.store.all_imports()})
        return fallback_brief(docs, modules, model_id(self.model))

    async def summarize(self, paths: Iterable[str]) -> list[FileSummary]:
        """Summarize specific files now (e.g. ones the seed skipped for budget)."""
        if self.model is None:
            raise CodeAccessError("summarize requires a chat model")
        self.ensure_index()
        brief = self._brief()
        entry_kinds: dict[str, set[str]] = {}
        for entry in detect_entrypoints(self.store, self.load_text):
            entry_kinds.setdefault(entry.ref.path, set()).add(entry.kind)
        file_list = [r.path for r in self.store.files(eligible_only=True)][
            : self.settings.max_tree_entries
        ]
        mid = model_id(self.model)
        version = version_of("codebase/file_summary", self.prompts)
        results: list[FileSummary] = []
        for raw in paths:
            loaded = self.guard.load(raw)
            if not is_code(loaded.record.language):
                results.append(await self._summarize_data(loaded.record, loaded.text, file_list))
                continue
            item = FileInput(
                record=loaded.record,
                text=loaded.text,
                symbols=self.store.symbols_in(loaded.path),
                imports=self.store.imports_of(loaded.path),
                entry_kinds=entry_kinds.get(loaded.path, set()),
            )
            imported = []
            for edge in item.imports:
                if edge.target_path:
                    row = self.store.get_summary("file", edge.target_path)
                    if row:
                        imported.append(
                            {"path": edge.target_path, "description": row["payload"]["description"]}
                        )
            try:
                summary = await summarize_file(
                    self.model,
                    item,
                    brief=brief,
                    imported=imported,
                    file_list=file_list,
                    settings=self.settings,
                    prompts=self.prompts,
                )
            except AnalysisError as exc:
                # Not cached, so the next run asks the model again.
                log.warning("Summary for %s fell back: %s", loaded.path, exc)
                results.append(fallback_summary(item, mid))
                continue
            self.store.put_summary(
                "file",
                loaded.path,
                summary.model_dump(mode="json"),
                source_hash=loaded.sha256,
                model=mid,
                prompt_version=version,
            )
            results.append(summary)
        self._merge_into_resource_map(results)
        return results

    async def _summarize_data(
        self, record: FileRecord, text: str, file_list: list[str]
    ) -> FileSummary:
        assert self.model is not None, "checked by summarize"
        mid = model_id(self.model)
        try:
            summary = await summarize_data_file(
                self.model,
                record,
                text,
                file_list=file_list,
                resolver=RefResolver(self.store),
                settings=self.settings,
                prompts=self.prompts,
            )
        except AnalysisError as exc:
            log.warning("Summary for %s fell back: %s", record.path, exc)
            return fallback_data_summary(record, text, mid)
        self.store.put_summary(
            "file",
            record.path,
            summary.model_dump(mode="json"),
            source_hash=record.sha256,
            model=mid,
            prompt_version=version_of(DATA_PROMPT, self.prompts),
        )
        return summary

    def _merge_into_resource_map(self, summaries: list[FileSummary]) -> None:
        resource_map = self.resource_map()
        if resource_map is None or not summaries:
            return
        by_path = {f.path: f for f in resource_map.files}
        for summary in summaries:
            # A structural fallback never replaces what the map already says.
            if summary.provenance.prompt_version != FALLBACK_VERSION or summary.path not in by_path:
                by_path[summary.path] = summary
        resource_map.files = [by_path[p] for p in sorted(by_path)]
        resource_map.skipped = [p for p in resource_map.skipped if p not in by_path]
        self.save_resource_map(resource_map, render_markdown(resource_map, self.source.root.name))

    # -- analysis ------------------------------------------------------------ #
    def resolve_ref(self, spec: RefSpec) -> CodeRef:
        """Accept a ``CodeRef``, ``path``, ``path#L10-L20``, ``path:10-20``, or ``path::Symbol``."""
        self.ensure_index()
        if isinstance(spec, CodeRef):
            return spec
        if "::" in spec:
            lookup = self.reader.read_symbol(spec)
            if lookup.result is None:
                options = ", ".join(s.ref.label() for s in lookup.matches[:5]) or "none"
                raise CodeAccessError(
                    f"Symbol {spec!r} is ambiguous or unknown (matches: {options})"
                )
            return lookup.result.ref
        resolver = RefResolver(self.store)
        normalized = spec.strip()
        path_part = (
            normalized.split("#", 1)[0].rsplit(":", 1)[0]
            if any(c in normalized for c in "#:")
            else normalized
        )
        self.guard.normalize(path_part)
        ref = resolver.resolve(RefDraft(path=normalized))
        if ref is None:
            raise CodeAccessError(f"Cannot resolve code reference {spec!r}")
        return ref

    async def analyse(
        self,
        refs: list[RefSpec],
        question: str,
        model: Chat | None = None,
        *,
        follow_ups: int = 1,
    ) -> SegmentAnalysis:
        """Answer ``question`` from the given segments (code, docs, data or config).

        When the answer's confidence is low and it names code worth reading next, it is
        asked again up to ``follow_ups`` times with that code added; the more confident
        answer is returned. Raises ``CodeAccessError`` for no refs or no model.
        """
        if not refs:
            raise CodeAccessError("analyse needs at least one code reference")
        resolved = [self.resolve_ref(spec) for spec in refs]
        result = await self._analyse_once(resolved, question, model)
        if (
            follow_ups <= 0
            or result.confidence >= _FOLLOW_UP_CONFIDENCE
            or not result.follow_up_refs
        ):
            return result

        extra = [
            ref for ref in result.follow_up_refs if not any(ref.overlaps(seen) for seen in resolved)
        ][:_MAX_FOLLOW_UP_REFS]
        if not extra:
            return result
        again = await self.analyse([*resolved, *extra], question, model, follow_ups=follow_ups - 1)
        return again if again.confidence > result.confidence else result

    async def _analyse_once(
        self, resolved: list[CodeRef], question: str, model: Chat | None
    ) -> SegmentAnalysis:
        segments = load_segments(self.reader, resolved, self.settings)
        hints: list[CodeRef] = []
        for segment in segments:
            for edge in self.search.callees_of_span(
                segment.ref.path, segment.ref.start_line, segment.ref.end_line
            ):
                if edge.target and not any(edge.target.overlaps(s.ref) for s in segments):
                    if edge.target not in hints:
                        hints.append(edge.target)
        summaries: dict[str, str] = {}
        for path in {s.ref.path for s in segments} | {h.path for h in hints}:
            row = self.store.get_summary("file", path)
            if row:
                summaries[path] = _summary_text(row["payload"])
        resource_map = self.resource_map()
        brief = resource_map.brief if resource_map else self._brief()
        counter = CallCounter()
        chosen = model or self.model
        if chosen is None:
            raise CodeAccessError("analyse requires a chat model")
        result, dropped = await analyse_segments(
            chosen,
            question,
            segments,
            store=self.store,
            brief_purpose=brief.purpose,
            architecture_overview=resource_map.architecture.overview if resource_map else "",
            file_summaries=summaries,
            follow_up_hints=hints,
            prompts=self.prompts,
            timeout_s=self.settings.llm_timeout_s,
            counter=counter,
        )
        self.store.add_event(
            "analysis",
            {
                "question": question,
                "refs": [s.ref.label() for s in segments],
                "claims": len(result.claims),
                "dropped_refs": dropped,
                "confidence": result.confidence,
                "model": result.provenance.model,
                "llm_calls": counter.calls,
            },
        )
        return result

    async def ask(self, question: str, *, k: int = 8, model: Chat | None = None) -> SegmentAnalysis:
        """Answer a question about the repository, choosing the code to read.

        Reads the ``k`` most relevant definitions and the README. Use ``analyse`` when
        you already know which code the question is about.
        """
        refs = drop_contained(self.relevant_code(question, k=k))
        readme = next(
            (
                doc.path
                for doc in collect_docs(self.store, self.load_text, self.settings)
                if doc.kind == "readme"
            ),
            None,
        )
        if readme and all(ref.path != readme for ref in refs):
            refs.append(self.resolve_ref(readme))
        if not refs:
            raise CodeAccessError("No readable code or README was found to answer from")
        return await self.analyse(list(refs), question, model)

    # -- diagnosis ----------------------------------------------------------- #
    def diagnosis_areas(self, limit: int | None = None) -> list[Area]:
        """The code ``diagnose`` would review, riskiest first. Makes no model calls."""
        self._refresh_index()
        return select_areas(self, self.settings.max_diagnosis_areas if limit is None else limit)

    async def diagnose(self, areas: list[Area] | None = None) -> DiagnosisReport:
        """Review risky code and report problems, each citing the lines it is about.

        Uses the stored resource map for context and builds one first if there is none.
        The report is saved next to it as ``diagnosis.md``, ``.json``, and ``.mmd``.
        """
        if self.model is None:
            raise CodeAccessError("diagnose requires a chat model")
        if areas is None:
            areas = await asyncio.to_thread(self.diagnosis_areas)
        if not areas:
            raise CodeAccessError("No source code was found to diagnose")
        resource_map = self.resource_map() or await self.seed()
        snapshot = self.store.latest_snapshot() or resource_map.snapshot
        report = await run_diagnosis(
            self.model,
            areas,
            store=self.store,
            resource_map=resource_map,
            snapshot=snapshot,
            settings=self.settings,
            prompts=self.prompts,
        )
        counter = CallCounter()
        report.narrative = await diagnosis_narrative(
            self.model,
            report,
            store=self.store,
            prompts=self.prompts,
            timeout_s=self.settings.llm_timeout_s,
            counter=counter,
        )
        report.llm_calls += counter.calls
        self.diagnosis_path.with_suffix(".json").write_text(
            report.model_dump_json(indent=2), encoding="utf-8"
        )
        self.diagnosis_path.write_text(
            render_diagnosis(report, self.source.root.name), encoding="utf-8"
        )
        self.diagnosis_path.with_suffix(".mmd").write_text(render_diagram(report), encoding="utf-8")
        self.store.add_event(
            "diagnosis",
            {
                "model": report.model,
                "findings": len(report.findings),
                "areas": len(report.areas),
                "failed_areas": sum(1 for area in report.areas if area.error),
                "llm_calls": report.llm_calls,
            },
        )
        return report

    @property
    def diagnosis_path(self) -> Path:
        return self.storage_dir / "diagnosis.md"

    # -- access passthroughs ------------------------------------------------- #
    def read_file(self, path: str) -> ReadResult:
        self.ensure_index()
        return self.reader.read_file(path)

    def read_lines(self, path: str, start: int, end: int) -> ReadResult:
        self.ensure_index()
        return self.reader.read_lines(path, start, end)

    def read_until(self, path: str, end_line: int) -> ReadResult:
        self.ensure_index()
        return self.reader.read_until(path, end_line)

    def read_from(self, path: str, start_line: int) -> ReadResult:
        self.ensure_index()
        return self.reader.read_from(path, start_line)

    def read_symbol(self, spec: str, path: str | None = None) -> SymbolLookup:
        self.ensure_index()
        lookup = self.reader.read_symbol(spec, path)
        if not lookup.matches:
            # The symbol may have been added since the last index pass.
            self._refresh_index()
            lookup = self.reader.read_symbol(spec, path)
        return lookup

    def outline(self, path: str) -> ReadResult:
        self.ensure_index()
        return self.reader.outline(path)

    def context_view(self, path: str, lines: Iterable[int], pad: int = 3) -> ReadResult:
        self.ensure_index()
        return self.reader.context_view(path, lines, pad)

    def search_text(
        self,
        pattern: str,
        *,
        glob: str | None = None,
        max_hits: int | None = None,
        ignore_case: bool = False,
    ) -> list[SearchHit]:
        self.ensure_index()
        return self.search.search_text(
            pattern, glob=glob, max_hits=max_hits, ignore_case=ignore_case
        )

    def find_symbol(self, spec: str, path: str | None = None) -> list[Symbol]:
        self.ensure_index()
        found = self.search.find_symbol(spec, path)
        if not found:
            self._refresh_index()
            found = self.search.find_symbol(spec, path)
        return found

    def find_references(self, spec: str, path: str | None = None) -> list[CallEdge]:
        self.ensure_index()
        return self.search.find_references(spec, path)

    def callers(self, spec: str, path: str | None = None) -> list[CallEdge]:
        self.ensure_index()
        return self.search.callers(spec, path)

    def callees(self, spec: str, path: str | None = None) -> list[CallEdge]:
        self.ensure_index()
        return self.search.callees(spec, path)

    def repo_map(
        self,
        focus_terms: Iterable[str] = (),
        focus_paths: Iterable[str] = (),
        max_tokens: int | None = None,
    ) -> str:
        self.ensure_index()
        focus = [self.guard.normalize(p) for p in focus_paths]
        entry_paths = {e.ref.path for e in detect_entrypoints(self.store, self.load_text)}
        ranking = rank_codebase(
            self.store, focus_terms=list(focus_terms), focus_paths=focus, boost_paths=entry_paths
        )
        return render_repo_map(
            self.store,
            ranking,
            self.load_text,
            max_tokens=max_tokens or self.settings.repo_map_tokens,
            exclude_paths=set(focus),
        )

    def relevant_code(self, query: str, k: int = 10) -> list[CodeRef]:
        """Definitions most relevant to a free-text query (hypothesis, finding, question)."""
        self.ensure_index()
        named = self._named_files(query)
        ranking = rank_codebase(self.store, focus_terms=[query])
        stems = term_stems([query])
        spans: dict[tuple[str, str], CodeRef] = {}
        for symbol in self.store.all_symbols():
            spans.setdefault((symbol.ref.path, symbol.name), symbol.ref)
        scored = []
        for path, ident, rank in ranking.definitions:
            ref = spans.get((path, ident))
            if ref is None:
                continue
            bonus = 10.0 if matches_terms(ident, stems) or matches_terms(path, stems) else 1.0
            scored.append((rank * bonus, ref))
        scored.sort(key=lambda item: (-item[0], item[1].path, item[1].start_line))
        # Docs, data and config define no symbols; they get reserved slots after the best
        # definitions, matched on their text and on the entities their summaries name.
        content = self._content_hits(stems, limit=max(1, k // 2))
        results: list[CodeRef] = named[:k]
        code_slots = max(0, k - len(results) - len(content))
        for _score, ref in scored:
            if len(results) >= len(named[:k]) + code_slots:
                break
            if ref not in results:
                results.append(ref)
        for ref in content:
            if len(results) < k and not any(ref.overlaps(seen) for seen in results):
                results.append(ref)
        for _score, ref in scored:
            if len(results) >= k:
                break
            if ref not in results:
                results.append(ref)
        return results

    def _content_hits(self, stems: set[str], *, limit: int) -> list[CodeRef]:
        """Line windows of non-code files whose text or summary entities match the query.

        A hit needs two of the query's terms (or all of them when it has fewer), so one
        common word does not pull in every file. Best score first, then path, then line.
        """
        need = min(2, len(stems))
        if not need:
            return []
        hits: list[tuple[int, str, int, CodeRef]] = []

        for record in self.store.files(eligible_only=True):
            if is_code(record.language):
                continue
            text = self.load_text(record.path)
            if not text:
                continue
            best = _best_line(text, stems, need)
            row = self.store.get_summary("file", record.path)
            for ref, score in _summary_hits(row["payload"] if row else None, stems, need):
                # A summary's entity or fact is curated, so it wins a tie with a raw line.
                if best is None or score >= best[1]:
                    best = ((ref.start_line + ref.end_line) // 2, score)
            if best is None:
                continue
            line, score = best
            total = max(1, record.lines)
            ref = CodeRef(
                path=record.path,
                start_line=max(1, line - _CONTENT_PAD),
                end_line=min(total, line + _CONTENT_PAD),
                sha256=record.sha256,
            )
            hits.append((-score, record.path, ref.start_line, ref))

        hits.sort(key=lambda hit: hit[:3])
        return [hit[3] for hit in hits[:limit]]

    def _named_files(self, query: str) -> list[CodeRef]:
        """One whole-file ref per file the query names, which symbol ranking cannot surface.

        A data file such as a YAML config defines no symbols, so ranking alone never
        returns it even when the question is about exactly that file. A bare name that
        several files share resolves to the shortest path, so it cannot crowd out the
        other files the query names.
        """
        tokens = list(dict.fromkeys(match.lower() for match in _FILE_NAME.findall(query)))
        records = self.store.files(eligible_only=True)
        refs: list[CodeRef] = []
        for token in tokens[:_MAX_NAMED_FILES]:
            matches = [
                record
                for record in records
                if record.path.lower() == token or record.path.lower().endswith(f"/{token}")
            ]
            if not matches:
                continue
            best = min(matches, key=lambda record: len(record.path))
            refs.append(
                CodeRef(
                    path=best.path,
                    start_line=1,
                    end_line=max(1, best.lines),
                    sha256=best.sha256,
                )
            )
        return refs

    # -- features for workflow state / hypothesis priors --------------------- #
    def features(self) -> dict[str, Any]:
        self.ensure_index()
        resource_map = self.resource_map()
        records = self.store.files()
        eligible = [r for r in records if r.eligible]
        entrypoints = (
            resource_map.entrypoints
            if resource_map
            else detect_entrypoints(self.store, self.load_text)
        )
        kinds = Counter(e.kind for e in entrypoints)
        roles = Counter(f.role for f in resource_map.files) if resource_map else Counter()
        frameworks = resource_map.brief.frameworks if resource_map else []
        snapshot = self.store.latest_snapshot()
        return {
            "configured": True,
            "root": str(self.source.root),
            "snapshot_id": snapshot.id if snapshot else None,
            "files": len(records),
            "eligible_files": len(eligible),
            "symbols": self.store.counts()["symbols"],
            "languages": dict(Counter(r.language for r in eligible if r.language).most_common(10)),
            "entrypoints": dict(kinds),
            "roles": dict(roles),
            "frameworks": frameworks,
            "has_http_routes": kinds["http_route"] > 0,
            "has_agent_tools": kinds["agent_tool"] > 0 or roles["agent_or_tool"] > 0,
            "has_graph_builders": kinds["graph_builder"] > 0,
            "has_retrieval": roles["retrieval"] > 0,
            "open_questions": len(resource_map.architecture.open_questions) if resource_map else 0,
            "coverage": resource_map.coverage.model_dump() if resource_map else None,
            "resource_map": str(self.markdown_path) if resource_map else None,
        }


def _matched(text: str, stems: set[str]) -> int:
    return sum(1 for stem in stems if matches_terms(text, {stem}))


def _best_line(text: str, stems: set[str], need: int) -> tuple[int, int] | None:
    """The line matching the most query terms, as ``(line, score)``; ``None`` below ``need``."""
    best: tuple[int, int] | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        score = _matched(line, stems)
        if score >= need and (best is None or score > best[1]):
            best = (number, score)
    return best


def _summary_hits(
    payload: dict[str, Any] | None, stems: set[str], need: int
) -> list[tuple[CodeRef, int]]:
    """Refs of a file summary's entities and facts that match the query terms."""
    if not payload:
        return []
    hits: list[tuple[CodeRef, int]] = []
    for item in [*payload.get("entities", []), *payload.get("facts", [])]:
        label = item.get("name") or item.get("statement") or ""
        score = _matched(label, stems)
        if score < need:
            continue
        hits.extend((CodeRef.model_validate(ref), score) for ref in item.get("refs", [])[:1])
    return hits


def _summary_text(payload: dict[str, Any]) -> str:
    """A stored file summary as one line, with the facts a docs or data file states."""
    facts = [fact["statement"] for fact in payload.get("facts", [])][:5]
    description = str(payload.get("description", ""))
    return f"{description} Facts: {'; '.join(facts)}" if facts else description
