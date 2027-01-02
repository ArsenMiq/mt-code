"""Seed pipeline: docs first → index facts → ranked, budgeted summaries → architecture.

Re-running on an unchanged tree makes no model calls: every summary is reused
when its source hash, model ID, and prompt version still match.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from mt_code.codebase.analysis import fallback
from mt_code.codebase.analysis.aspects import map_aspects
from mt_code.codebase.analysis.data_summary import PROMPT as DATA_PROMPT
from mt_code.codebase.analysis.data_summary import (
    estimate_data_tokens,
    fallback_data_summary,
    summarize_data_file,
)
from mt_code.codebase.analysis.docs_digest import PROMPT as DOCS_PROMPT
from mt_code.codebase.analysis.docs_digest import (
    collect_docs,
    digest_docs,
    docs_hash,
    fallback_brief,
)
from mt_code.codebase.analysis.file_summary import PROMPT as FILE_PROMPT
from mt_code.codebase.analysis.file_summary import (
    FileInput,
    estimate_prompt_tokens,
    fallback_summary,
    summarize_file,
)
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    CallCounter,
    model_id,
    version_of,
)
from mt_code.codebase.analysis.narrative import map_narrative
from mt_code.codebase.analysis.refs import RefResolver, cited
from mt_code.codebase.analysis.synthesis import (
    ARCHITECTURE_PROMPT,
    DIRECTORY_PROMPT,
    directory_children,
    directory_source_hash,
    fallback_architecture,
    fallback_directory,
    payload_hash,
    summarize_directory,
    synthesize_architecture,
)
from mt_code.codebase.graph.entrypoints import detect_entrypoints
from mt_code.codebase.graph.ranking import Ranking, rank_codebase, security_sink_weights
from mt_code.codebase.graph.repomap import render_repo_map
from mt_code.codebase.index.languages import is_code
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import (
    ArchitectureSummary,
    CodeRef,
    Coverage,
    DirectorySummary,
    EntryPoint,
    FileRecord,
    FileSummary,
    ProjectBrief,
    Provenance,
    ResourceMap,
    SeedEstimate,
)
from mt_code.logging import get_logger
from mt_code.reporting import render_markdown

if TYPE_CHECKING:
    from mt_code.codebase.service import CodebaseService
    from mt_code.llm import Chat

log = get_logger("codebase.seed")

_ENTRY_PRIORITY = {
    "console_script": 0,
    "main_block": 1,
    "main_module": 1,
    "program_main": 1,
    "http_route": 2,
    "cli_command": 3,
    "graph_builder": 4,
    "agent_tool": 5,
    "event_handler": 5,
}


def ancestors(path: str) -> list[str]:
    parts = PurePosixPath(path).parts[:-1]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def _cache_valid(
    row: dict[str, Any] | None, source_hash: str, model: str | None, version: str
) -> bool:
    """``model=None`` (an offline run) accepts what any model wrote for the same input,
    so running without a model never replaces its summaries with structural ones."""
    return bool(
        row
        and not row["stale"]
        and row["source_hash"] == source_hash
        and (model is None or row["model"] == model)
        and row["prompt_version"] == version
    )


def _priority(entry: EntryPoint) -> float:
    # A script bound to an object (e.g. a Typer ``app``) spans a whole file; its
    # commands are the real starting points.
    if entry.kind == "console_script" and entry.ref.symbol is None:
        return 3.5
    return _ENTRY_PRIORITY.get(entry.kind, 9)


def order_entrypoints(entrypoints: list[EntryPoint], ranking: Ranking) -> list[EntryPoint]:
    return sorted(
        entrypoints,
        key=lambda e: (
            _priority(e),
            -ranking.files.get(e.ref.path, 0.0),
            e.ref.path,
            e.ref.start_line,
        ),
    )


def trace_call_paths(
    service: CodebaseService,
    entrypoints: list[EntryPoint],
    ranking: Ranking,
    *,
    max_paths: int = 6,
    max_steps: int = 9,
) -> list[list[tuple[str, CodeRef]]]:
    """For each important entry point: the entry, then the non-trivial repository
    definitions it calls, in call-site order — the closest static approximation of
    the order the workflow executes in."""
    candidates: list[tuple[float, list[tuple[str, CodeRef]]]] = []
    seen_starts: set[tuple[str, int]] = set()
    for entry in order_entrypoints(entrypoints, ranking):
        key = (entry.ref.path, entry.ref.start_line)
        if key in seen_starts:
            continue
        seen_starts.add(key)
        edges = service.search.callees_of_span(
            entry.ref.path, entry.ref.start_line, entry.ref.end_line
        )
        steps: list[tuple[str, CodeRef, bool]] = []
        seen_targets: set[tuple[str, int]] = set()
        for edge in sorted(edges, key=lambda e: e.ref.start_line):
            target = edge.target
            if target is None or (target.path, target.start_line) == key:
                continue
            if (
                target.end_line - target.start_line < 2
                or (target.path, target.start_line) in seen_targets
            ):
                continue
            seen_targets.add((target.path, target.start_line))
            kinds = {
                s.kind
                for s in service.store.symbols_in(target.path)
                if s.ref.start_line == target.start_line
            }
            steps.append((edge.callee, target, kinds == {"class"}))
        if not steps and entry.kind == "main_block":
            continue
        if len(steps) > max_steps:
            # Class constructors (often data models) crowd out the calls doing the work.
            calls = [step for step in steps if not step[2]]
            steps = calls if len(calls) >= 3 else steps
        chain = [(entry.name, entry.ref), *((name, ref) for name, ref, _ in steps[:max_steps])]
        candidates.append((_priority(entry), chain))
        if len(candidates) >= max_paths * 3:
            break
    # Within a priority tier, the entry that does the most is the main workflow.
    candidates.sort(key=lambda item: (item[0], -len(item[1])))
    return [chain for _priority_value, chain in candidates[:max_paths]]


def _file_list(records: list[FileRecord], ranking: Ranking, limit: int) -> list[str]:
    ranked = ranking.top_files()
    chosen = list(dict.fromkeys([*ranked, *(r.path for r in records)]))[:limit]
    return sorted(chosen)


def _entry_reachable(service: CodebaseService, entrypoints: list[EntryPoint]) -> set[str]:
    frontier = [e.ref.path for e in entrypoints]
    reached: set[str] = set()
    while frontier:
        path = frontier.pop()
        if path in reached:
            continue
        reached.add(path)
        frontier.extend(e.target_path for e in service.store.imports_of(path) if e.target_path)
    return reached


def _topological(paths: list[str], deps: dict[str, set[str]]) -> list[str]:
    """Dependencies first; cycles are broken in the given (rank) order."""
    order: list[str] = []
    state: dict[str, int] = {}

    def visit(path: str) -> None:
        if state.get(path) is not None:
            return
        state[path] = 1
        for dep in sorted(deps.get(path, ())):
            if state.get(dep) is None:
                visit(dep)
        state[path] = 2
        order.append(path)

    for path in paths:
        visit(path)
    return order


@dataclass
class FileSelection:
    """Which source files a seed reuses, sends to the model, or leaves out."""

    inputs: dict[str, FileInput] = field(default_factory=dict)
    cached: dict[str, FileSummary] = field(default_factory=dict)
    chosen: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    tokens: int = 0


@dataclass
class DataSelection:
    """Which docs, data and config files a seed reuses, sends to the model, or describes."""

    records: dict[str, FileRecord] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    cached: dict[str, FileSummary] = field(default_factory=dict)
    chosen: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    tokens: int = 0


_DATA_ORDER = {"documentation": 0, "configuration": 1, "prompt": 1, "data": 2}


def _data_priority(record: FileRecord, text: str) -> tuple[int, int, str]:
    role = fallback.guess_role(record.path, record.language, text, set())
    readme = PurePosixPath(record.path).stem.upper() == "README"
    depth = record.path.count("/")
    return (0 if readme else 1 + _DATA_ORDER.get(role, 3), depth, record.path)


def _select_data_files(service: CodebaseService, *, force: bool) -> DataSelection:
    """Every eligible non-code file: docs first, then config, then data, within the budget."""
    store, settings = service.store, service.settings
    use_model = service.model is not None and settings.seed_llm_enabled
    cache_model = model_id(service.model) if use_model else None
    version = version_of(DATA_PROMPT, service.prompts)
    selection = DataSelection()

    for record in store.files(eligible_only=True):
        if is_code(record.language):
            continue
        text = service.load_text(record.path)
        if text is None or not text.strip():
            continue
        selection.records[record.path] = record
        selection.texts[record.path] = text

    ordered = sorted(
        selection.records.values(), key=lambda r: _data_priority(r, selection.texts[r.path])
    )
    for record in ordered:
        row = store.get_summary("file", record.path)
        if not force and _cache_valid(row, record.sha256, cache_model, version):
            assert row is not None
            selection.cached[record.path] = FileSummary.model_validate(row["payload"])
            continue
        cost = estimate_data_tokens(selection.texts[record.path], record.language, settings)
        if (
            use_model
            and len(selection.chosen) < settings.max_seed_data_files
            and selection.tokens + cost <= settings.max_seed_tokens
        ):
            selection.chosen.append(record.path)
            selection.tokens += cost
        else:
            selection.skipped.append(record.path)
    return selection


def _related_data(
    path: str, item: FileInput, data: dict[str, FileSummary], limit: int = 5
) -> list[dict[str, Any]]:
    """Data summaries tied to one code file: it is named by them, or names their entities."""
    names = {symbol.name.lower() for symbol in item.symbols}
    text = item.text.lower()
    stem = PurePosixPath(path).stem.lower()
    scored: list[tuple[int, str]] = []

    for data_path, summary in data.items():
        if summary.provenance.prompt_version == FALLBACK_VERSION:
            continue
        score = 3 if path in summary.relates_to else 0
        score += 2 if PurePosixPath(data_path).name.lower() in text else 0
        score += sum(
            1 for e in summary.entities if e.name.lower() in names or stem in e.name.lower()
        )
        if score:
            scored.append((score, data_path))

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [_data_brief(data[data_path]) for _score, data_path in scored[:limit]]


def _language(store: IndexStore, path: str) -> str | None:
    record = store.get_file(path)
    return record.language if record else None


def _data_brief(summary: FileSummary, *, facts: int = 5) -> dict[str, Any]:
    return {
        "path": summary.path,
        "role": summary.role,
        "description": summary.description,
        "entities": [
            cited(f"{e.name} ({e.type})" if e.type else e.name, e.refs) for e in summary.entities
        ][:20],
        "facts": [cited(fact.statement, fact.refs) for fact in summary.facts][:facts],
    }


def _rank(service: CodebaseService, entrypoints: list[EntryPoint]) -> Ranking:
    return rank_codebase(
        service.store,
        boost_paths={entry.ref.path for entry in entrypoints},
        security_weights=security_sink_weights(service.store),
    )


def _select_files(
    service: CodebaseService,
    entrypoints: list[EntryPoint],
    ranking: Ranking,
    *,
    force: bool,
    spent: int = 0,
) -> FileSelection:
    """Files reachable from entry points first, then by rank, within the seed budget."""
    store, settings = service.store, service.settings
    use_model = service.model is not None and settings.seed_llm_enabled
    cache_model = model_id(service.model) if use_model else None
    version = version_of(FILE_PROMPT, service.prompts)
    entry_kinds: dict[str, set[str]] = defaultdict(set)
    for entry in entrypoints:
        entry_kinds[entry.ref.path].add(entry.kind)
    reachable = _entry_reachable(service, entrypoints)
    records = [r for r in store.files(eligible_only=True) if is_code(r.language)]
    records.sort(key=lambda r: (r.path not in reachable, -ranking.files.get(r.path, 0.0), r.path))
    selection = FileSelection(tokens=spent)
    for record in records:
        text = service.load_text(record.path)
        if text is None:
            continue
        item = FileInput(
            record=record,
            text=text,
            symbols=store.symbols_in(record.path),
            imports=store.imports_of(record.path),
            entry_kinds=entry_kinds.get(record.path, set()),
        )
        selection.inputs[record.path] = item
        row = store.get_summary("file", record.path)
        if not force and _cache_valid(row, record.sha256, cache_model, version):
            assert row is not None
            selection.cached[record.path] = FileSummary.model_validate(row["payload"])
            continue
        cost = estimate_prompt_tokens(item, settings)
        if (
            use_model
            and len(selection.chosen) < settings.max_seed_files
            and selection.tokens + cost <= settings.max_seed_tokens
        ):
            selection.chosen.append(record.path)
            selection.tokens += cost
        else:
            selection.skipped.append(record.path)
    return selection


def estimate_seed(service: CodebaseService, *, force: bool = False) -> SeedEstimate:
    entrypoints = detect_entrypoints(service.store, service.load_text)
    data = _select_data_files(service, force=force)
    selection = _select_files(
        service, entrypoints, _rank(service, entrypoints), force=force, spent=data.tokens
    )
    return SeedEstimate(
        files=len(data.chosen) + len(selection.chosen),
        tokens=selection.tokens,
        cached=len(data.cached) + len(selection.cached),
        skipped=len(data.skipped) + len(selection.skipped),
    )


async def _summarize_data_files(
    service: CodebaseService,
    model: Chat | None,
    file_list: list[str],
    coverage: Coverage,
    counter: CallCounter,
    *,
    force: bool,
) -> tuple[dict[str, FileSummary], int]:
    """Summaries of every docs, data and config file, and the tokens their prompts took.

    A file the model could not summarise, or that the budget left out, gets the structural
    description, so each file still has a summary.
    """
    store, settings = service.store, service.settings
    selection = _select_data_files(service, force=force)
    mid = model_id(model)
    version = version_of(DATA_PROMPT, service.prompts)
    resolver = RefResolver(store)
    sem = asyncio.Semaphore(max(1, settings.concurrency))
    summaries = dict(selection.cached)
    coverage.files_cached += len(selection.cached)
    coverage.files_skipped_budget += len(selection.skipped)

    async def summarize(path: str) -> None:
        assert model is not None, "data files are selected only when a model is set"
        record, text = selection.records[path], selection.texts[path]
        try:
            async with sem:
                summary = await summarize_data_file(
                    model,
                    record,
                    text,
                    file_list=file_list,
                    resolver=resolver,
                    settings=settings,
                    prompts=service.prompts,
                    counter=counter,
                )
        except Exception as exc:  # one failed file must not stop the seed
            log.warning("Data summary for %s fell back: %s", path, exc)
            summaries[path] = fallback_data_summary(record, text, mid)
            coverage.files_failed += 1
            return
        summaries[path] = summary
        store.put_summary(
            "file",
            path,
            summary.model_dump(mode="json"),
            source_hash=record.sha256,
            model=mid,
            prompt_version=version,
        )
        coverage.files_summarized += 1

    await asyncio.gather(*(summarize(path) for path in selection.chosen))

    for path in selection.skipped:
        summaries[path] = fallback_data_summary(selection.records[path], selection.texts[path], mid)
        coverage.files_fallback += 1
    coverage.invalid_refs += resolver.invalid
    return summaries, selection.tokens


async def build_resource_map(service: CodebaseService, *, force: bool = False) -> ResourceMap:
    store = service.store
    settings = service.settings
    prompts = service.prompts
    # ``None`` means every summary below is deterministic.
    model = service.model if settings.seed_llm_enabled else None
    load = service.load_text
    counter = CallCounter()
    coverage = Coverage()
    mid = model_id(model)
    cache_model = mid if model is not None else None
    snapshot = store.latest_snapshot()
    assert snapshot is not None, "seed requires an index"

    records = store.files()
    eligible = [r for r in records if r.eligible]
    coverage.files_total = len(records)
    coverage.files_eligible = len(eligible)

    entrypoints = detect_entrypoints(store, load)
    ranking = _rank(service, entrypoints)
    file_list = _file_list(eligible, ranking, settings.max_tree_entries)
    sem = asyncio.Semaphore(max(1, settings.concurrency))

    # 1. Docs, data and config files, each read in full -----------------------
    data, data_tokens = await _summarize_data_files(
        service, model, file_list, coverage, counter, force=force
    )
    data_briefs = [
        _data_brief(summary, facts=3)
        for path, summary in sorted(data.items())
        if summary.provenance.prompt_version != FALLBACK_VERSION
    ][:40]

    # 2. README / docs / manifests, with what those files state -----------------
    docs = collect_docs(store, load, settings)
    dh = payload_hash([docs_hash(docs), data_briefs])
    modules = sorted({edge.module for edge in store.all_imports()})
    brief_version = version_of(DOCS_PROMPT, prompts) if docs or data_briefs else FALLBACK_VERSION
    row = store.get_summary("brief", "")
    if not force and _cache_valid(row, dh, cache_model, brief_version):
        assert row is not None
        brief = ProjectBrief.model_validate(row["payload"])
    elif model is not None:
        brief, from_model = await digest_docs(
            model,
            docs,
            file_list=file_list,
            modules=modules,
            counter=counter,
            timeout_s=settings.llm_timeout_s,
            prompts=prompts,
            file_summaries=data_briefs,
        )
        if from_model or not (docs or data_briefs):
            store.put_summary(
                "brief",
                "",
                brief.model_dump(mode="json"),
                source_hash=dh,
                model=mid,
                prompt_version=brief_version,
            )
    else:
        brief = fallback_brief(docs, modules, mid)

    # 3. Code file summaries, ranked and budgeted ------------------------------
    file_version = version_of(FILE_PROMPT, prompts)
    selection = _select_files(service, entrypoints, ranking, force=force, spent=data_tokens)
    inputs, to_summarize, skipped = selection.inputs, selection.chosen, selection.skipped
    files = {**data, **selection.cached}
    coverage.files_cached += len(selection.cached)
    coverage.files_skipped_budget += len(skipped)

    selected = set(to_summarize)
    deps = {
        path: {e.target_path for e in inputs[path].imports if e.target_path in selected} - {path}
        for path in to_summarize
    }
    order = _topological(to_summarize, deps)
    position = {path: index for index, path in enumerate(order)}
    done = {path: asyncio.Event() for path in order}

    async def summarize(path: str) -> None:
        assert model is not None, "files are selected only when a model is set"
        item = inputs[path]
        try:
            for dep in deps[path]:
                if position[dep] < position[path]:
                    await done[dep].wait()
            imported = [
                {"path": t, "role": files[t].role, "description": files[t].description}
                for t in sorted({e.target_path for e in item.imports if e.target_path})
                if t in files
            ]
            async with sem:
                summary = await summarize_file(
                    model,
                    item,
                    brief=brief,
                    imported=imported,
                    file_list=file_list,
                    settings=settings,
                    prompts=prompts,
                    counter=counter,
                    related_data=_related_data(path, item, data),
                )
            files[path] = summary
            store.put_summary(
                "file",
                path,
                summary.model_dump(mode="json"),
                source_hash=item.record.sha256,
                model=mid,
                prompt_version=file_version,
            )
            coverage.files_summarized += 1
        except Exception as exc:  # one failed file must not stop the seed
            log.warning("Summary for %s fell back: %s", path, exc)
            files[path] = fallback_summary(item, mid)
            coverage.files_failed += 1
        finally:
            done[path].set()

    await asyncio.gather(*(summarize(path) for path in order))

    for path, item in inputs.items():
        if path in files:
            continue
        files[path] = fallback_summary(item, mid)
        coverage.files_fallback += 1

    for record in eligible:
        if is_code(record.language) or record.path in files:
            continue
        text = load(record.path) or ""
        files[record.path] = FileSummary(
            path=record.path,
            description=fallback.non_code_description(record, text),
            role=fallback.guess_role(record.path, record.language, text, set()),
            provenance=Provenance(
                model=mid, prompt_version=FALLBACK_VERSION, source_hash=record.sha256
            ),
        )

    # 3. Directory summaries, bottom-up ---------------------------------------
    dir_version = version_of(DIRECTORY_PROMPT, prompts)
    all_dirs = sorted({d for path in files for d in ancestors(path)})
    llm_paths = {
        p for p in files if p in selected or files[p].provenance.prompt_version != FALLBACK_VERSION
    }
    weight: dict[str, float] = defaultdict(float)
    for path in llm_paths:
        for directory in ancestors(path):
            weight[directory] += ranking.files.get(path, 0.0) + 1e-9
    llm_dirs = (
        set(sorted(weight, key=lambda d: (-weight[d], d))[: settings.max_seed_dirs])
        if model is not None
        else set()
    )
    directories: dict[str, DirectorySummary] = {}
    by_depth: dict[int, list[str]] = defaultdict(list)
    for directory in all_dirs:
        by_depth[directory.count("/")].append(directory)

    async def summarize_dir(directory: str) -> None:
        children = directory_children(directory, files, {}, directories)
        source_hash = directory_source_hash(children)
        row = store.get_summary("directory", directory)
        use_model = directory in llm_dirs
        version = dir_version if use_model or model is None else FALLBACK_VERSION
        if not force and _cache_valid(row, source_hash, cache_model, version):
            assert row is not None
            directories[directory] = DirectorySummary.model_validate(row["payload"])
            return
        if model is None or not use_model:
            directories[directory] = fallback_directory(directory, children, mid)
            return
        try:
            async with sem:
                summary = await summarize_directory(
                    model,
                    directory,
                    children,
                    brief=brief,
                    prompts=prompts,
                    timeout_s=settings.llm_timeout_s,
                    counter=counter,
                )
        except Exception as exc:
            log.warning("Directory summary for %s fell back: %s", directory, exc)
            directories[directory] = fallback_directory(directory, children, mid)
            return
        directories[directory] = summary
        store.put_summary(
            "directory",
            directory,
            summary.model_dump(mode="json"),
            source_hash=source_hash,
            model=mid,
            prompt_version=version,
        )

    for level in sorted(by_depth, reverse=True):
        await asyncio.gather(*(summarize_dir(d) for d in by_depth[level]))

    # 4. Architecture ---------------------------------------------------------
    call_paths = trace_call_paths(service, entrypoints, ranking)
    top_dirs = [directories[d] for d in all_dirs if "/" not in d]
    root_files = [files[p] for p in sorted(files) if "/" not in p]
    by_name: dict[tuple[str, str], CodeRef] = {}
    for symbol in store.all_symbols():
        by_name.setdefault((symbol.ref.path, symbol.name), symbol.ref)
    top_definitions = [
        {
            "path": path,
            "name": by_name[(path, ident)].symbol,
            "start_line": by_name[(path, ident)].start_line,
            "end_line": by_name[(path, ident)].end_line,
        }
        for path, ident, _rank in ranking.definitions
        if (path, ident) in by_name
    ][: settings.architecture_top_symbols]
    context = {
        "task": "architecture",
        "project": brief.model_dump(mode="json", exclude={"provenance"}),
        "top_directories": [{"path": d.path, "summary": d.description} for d in top_dirs],
        "root_files": [
            {"path": f.path, "role": f.role, "summary": f.description} for f in root_files
        ],
        "entrypoints": [
            {
                "kind": e.kind,
                "name": e.name,
                "detail": e.detail,
                "path": e.ref.path,
                "start_line": e.ref.start_line,
                "end_line": e.ref.end_line,
            }
            for e in order_entrypoints(entrypoints, ranking)[:30]
        ],
        "top_definitions": top_definitions,
        # Every summarised file, docs and data first: the map must tie them together.
        "data_files": [
            _data_brief(summary)
            for _path, summary in sorted(files.items())
            if not is_code(_language(store, summary.path))
            and summary.provenance.prompt_version != FALLBACK_VERSION
        ][:40],
        "files": [
            {
                "path": f.path,
                "role": f.role,
                "summary": f.description,
                **({"security_note": f.security_note} if f.security_note else {}),
            }
            for f in sorted(files.values(), key=lambda f: (-ranking.files.get(f.path, 0.0), f.path))
            if is_code(_language(store, f.path))
        ][:80],
        "call_paths": [
            [
                {
                    "symbol": name,
                    "path": ref.path,
                    "start_line": ref.start_line,
                    "end_line": ref.end_line,
                }
                for name, ref in chain
            ]
            for chain in call_paths
        ],
        "repo_map": render_repo_map(store, ranking, load, max_tokens=settings.repo_map_tokens),
    }
    arch_hash = payload_hash(context)
    arch_version = version_of(ARCHITECTURE_PROMPT, prompts)
    row = store.get_summary("architecture", "")
    architecture: ArchitectureSummary | None = None
    reuse = (
        not force
        and row is not None
        and not row["stale"]
        and (cache_model is None or row["model"] == cache_model)
        and row["prompt_version"] == arch_version
    )
    if reuse:
        assert row is not None
        architecture = ArchitectureSummary.model_validate(row["payload"])
    elif model is not None:
        resolver = RefResolver(store)
        try:
            architecture = await synthesize_architecture(
                model,
                context,
                store=store,
                directories=set(all_dirs),
                source_hash=arch_hash,
                resolver=resolver,
                prompts=prompts,
                timeout_s=settings.llm_timeout_s,
                counter=counter,
            )
            store.put_summary(
                "architecture",
                "",
                architecture.model_dump(mode="json"),
                source_hash=arch_hash,
                model=mid,
                prompt_version=arch_version,
            )
        except Exception as exc:
            log.warning("Architecture synthesis fell back: %s", exc)
        coverage.invalid_refs += resolver.invalid
    if architecture is None:
        architecture = fallback_architecture(
            brief=brief,
            top_directories=top_dirs,
            root_files=root_files,
            entrypoints=order_entrypoints(entrypoints, ranking),
            call_paths=call_paths,
            roles=Counter(f.role for f in files.values()),
            file_count=len(records),
            source_hash=arch_hash,
            model=mid,
        )

    # 5. Persist --------------------------------------------------------------
    store.prune_summaries("file", {r.path for r in eligible})
    store.prune_summaries("directory", set(all_dirs))
    resource_map = ResourceMap(
        snapshot=snapshot,
        brief=brief,
        architecture=architecture,
        files=[files[p] for p in sorted(files)],
        directories=[directories[d] for d in all_dirs],
        entrypoints=entrypoints,
        skipped=sorted(skipped),
        coverage=coverage,
        imports={
            path: targets
            for path, item in sorted(inputs.items())
            if (targets := sorted({e.target_path for e in item.imports if e.target_path}))
        },
    )
    # A structural architecture means the model gave nothing to build on.
    if not architecture.is_fallback and model is not None:
        resource_map.aspects = await map_aspects(
            model,
            resource_map,
            store=store,
            prompts=prompts,
            timeout_s=settings.llm_timeout_s,
            counter=counter,
            force=force,
        )
    if not architecture.is_fallback:
        resource_map.narrative = await map_narrative(
            model,
            resource_map,
            store=store,
            prompts=prompts,
            timeout_s=settings.llm_timeout_s,
            counter=counter,
            force=force,
        )
    resource_map.coverage.llm_calls = counter.calls
    store.set_meta("top_files", ranking.top_files(settings.stale_top_files))
    store.set_meta("entry_signature", sorted({f"{e.kind}:{e.ref.path}" for e in entrypoints}))
    service.save_resource_map(resource_map, render_markdown(resource_map, service.source.root.name))
    store.add_event(
        "seed",
        {
            "snapshot": snapshot.id,
            "model": mid,
            "force": force,
            "coverage": coverage.model_dump(),
        },
    )
    log.info(
        "Seeded %s: %d summarized, %d cached, %d fallback, %d skipped, %d LLM calls",
        service.source.root,
        coverage.files_summarized,
        coverage.files_cached,
        coverage.files_fallback,
        coverage.files_skipped_budget,
        coverage.llm_calls,
    )
    return resource_map
