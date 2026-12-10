"""Seed pipeline: docs first → index facts → ranked, budgeted summaries → architecture.

Re-running on an unchanged tree makes no model calls: every summary is reused
when its source hash, model ID, and prompt version still match.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from mt_code.codebase.analysis import fallback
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
from mt_code.codebase.analysis.refs import RefResolver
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
)
from mt_code.codebase.roadmap.render import render_markdown
from mt_code.logging import get_logger

if TYPE_CHECKING:
    from mt_code.codebase.service import CodebaseService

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


def _cache_valid(row: dict[str, Any] | None, source_hash: str, model: str, version: str) -> bool:
    return bool(
        row
        and not row["stale"]
        and row["source_hash"] == source_hash
        and row["model"] == model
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


async def build_resource_map(service: CodebaseService, *, force: bool = False) -> ResourceMap:
    model = service.model
    store = service.store
    settings = service.settings if model is not None else replace(service.settings, seed_llm_enabled=False)
    load = service.load_text
    counter = CallCounter()
    coverage = Coverage()
    mid = model_id(model)
    snapshot = store.latest_snapshot()
    assert snapshot is not None, "seed requires an index"

    records = store.files()
    eligible = [r for r in records if r.eligible]
    coverage.files_total = len(records)
    coverage.files_eligible = len(eligible)

    entrypoints = detect_entrypoints(store, load)
    entry_kinds: dict[str, set[str]] = defaultdict(set)
    for entry in entrypoints:
        entry_kinds[entry.ref.path].add(entry.kind)
    ranking = rank_codebase(
        store,
        boost_paths=set(entry_kinds),
        security_weights=security_sink_weights(store),
    )
    file_list = _file_list(eligible, ranking, settings.max_tree_entries)
    sem = asyncio.Semaphore(max(1, settings.concurrency))

    # 1. README / docs / manifests first --------------------------------------
    docs = collect_docs(store, load, settings)
    dh = docs_hash(docs)
    modules = sorted({edge.module for edge in store.all_imports()})
    brief_version = (
        version_of(DOCS_PROMPT) if docs and settings.seed_llm_enabled else FALLBACK_VERSION
    )
    row = store.get_summary("brief", "")
    if not force and _cache_valid(row, dh, mid, brief_version):
        assert row is not None
        brief = ProjectBrief.model_validate(row["payload"])
    elif settings.seed_llm_enabled:
        brief, from_model = await digest_docs(
            model,
            docs,
            file_list=file_list,
            modules=modules,
            counter=counter,
            timeout_s=settings.llm_timeout_s,
        )
        if from_model or not docs:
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

    # 2. File summaries, ranked and budgeted ----------------------------------
    file_version = version_of(FILE_PROMPT)
    files: dict[str, FileSummary] = {}
    inputs: dict[str, FileInput] = {}
    skipped: list[str] = []
    reachable = _entry_reachable(service, entrypoints)
    code_records = [r for r in eligible if is_code(r.language)]
    code_records.sort(
        key=lambda r: (r.path not in reachable, -ranking.files.get(r.path, 0.0), r.path)
    )
    to_summarize: list[str] = []
    token_budget = settings.max_seed_tokens
    for record in code_records:
        text = load(record.path)
        if text is None:
            continue
        item = FileInput(
            record=record,
            text=text,
            symbols=store.symbols_in(record.path),
            imports=store.imports_of(record.path),
            entry_kinds=entry_kinds.get(record.path, set()),
        )
        inputs[record.path] = item
        row = store.get_summary("file", record.path)
        if not force and _cache_valid(row, record.sha256, mid, file_version):
            assert row is not None
            files[record.path] = FileSummary.model_validate(row["payload"])
            coverage.files_cached += 1
            continue
        cost = estimate_prompt_tokens(item, settings)
        if (
            settings.seed_llm_enabled
            and len(to_summarize) < settings.max_seed_files
            and cost <= token_budget
        ):
            to_summarize.append(record.path)
            token_budget -= cost
        else:
            skipped.append(record.path)
    coverage.files_skipped_budget = len(skipped)

    selected = set(to_summarize)
    deps = {
        path: {e.target_path for e in inputs[path].imports if e.target_path in selected} - {path}
        for path in to_summarize
    }
    order = _topological(to_summarize, deps)
    position = {path: index for index, path in enumerate(order)}
    done = {path: asyncio.Event() for path in order}

    async def summarize(path: str) -> None:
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
                    counter=counter,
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
        if is_code(record.language):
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
    dir_version = version_of(DIRECTORY_PROMPT)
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
        if settings.seed_llm_enabled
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
        version = dir_version if use_model else FALLBACK_VERSION
        if not force and _cache_valid(row, source_hash, mid, version):
            assert row is not None
            directories[directory] = DirectorySummary.model_validate(row["payload"])
            return
        if not use_model:
            directories[directory] = fallback_directory(directory, children, mid)
            return
        try:
            async with sem:
                summary = await summarize_directory(
                    model, directory, children, brief=brief, counter=counter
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
    arch_version = version_of(ARCHITECTURE_PROMPT)
    row = store.get_summary("architecture", "")
    architecture: ArchitectureSummary | None = None
    reuse = (
        not force
        and row is not None
        and not row["stale"]
        and row["model"] == mid
        and row["prompt_version"] == arch_version
    )
    if reuse and settings.seed_llm_enabled:
        assert row is not None
        architecture = ArchitectureSummary.model_validate(row["payload"])
    elif settings.seed_llm_enabled:
        resolver = RefResolver(store)
        try:
            architecture = await synthesize_architecture(
                model,
                context,
                store=store,
                directories=set(all_dirs),
                source_hash=arch_hash,
                resolver=resolver,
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
    store.prune_summaries("file", {r.path for r in code_records})
    store.prune_summaries("directory", set(all_dirs))
    coverage.llm_calls = counter.calls
    resource_map = ResourceMap(
        snapshot=snapshot,
        brief=brief,
        architecture=architecture,
        files=[files[p] for p in sorted(files)],
        directories=[directories[d] for d in all_dirs],
        entrypoints=entrypoints,
        skipped=sorted(skipped),
        coverage=coverage,
    )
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
