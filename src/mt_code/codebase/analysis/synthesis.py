"""Directory summaries (bottom-up) and the architecture summary."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

from pydantic import BaseModel, field_validator, model_validator

from mt_code.codebase.analysis import fallback
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    CallCounter,
    invoke_structured,
    model_id,
    version_of,
)
from mt_code.codebase.analysis.refs import RefDraft, RefResolver
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import (
    ArchitectureSummary,
    CodeRef,
    Component,
    DataAsset,
    DirectorySummary,
    EntryPoint,
    FileSummary,
    ProjectBrief,
    Provenance,
    TrustBoundary,
    WorkflowStep,
)
from mt_code.llm import Chat, PromptSource

DIRECTORY_PROMPT = "codebase/directory_summary"
ARCHITECTURE_PROMPT = "codebase/architecture"


def payload_hash(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _str_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value] if isinstance(value, list) else []


class DirectoryDraft(BaseModel):
    description: str

    @field_validator("description")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("description must not be empty")
        return value.strip()


class ComponentDraft(BaseModel):
    name: str
    responsibility: str = ""
    paths: list[str] = []

    @field_validator("paths", mode="before")
    @classmethod
    def _paths(cls, value: object) -> list[str]:
        return _str_list(value)


class StepDraft(BaseModel):
    order: int | None = None
    description: str
    refs: list[RefDraft] = []


class BoundaryDraft(BaseModel):
    description: str
    refs: list[RefDraft] = []

    @model_validator(mode="before")
    @classmethod
    def _accept_strings(cls, value: Any) -> Any:
        return {"description": value} if isinstance(value, str) else value


class AssetDraft(BaseModel):
    name: str
    description: str = ""
    refs: list[RefDraft] = []


class ArchitectureDraft(BaseModel):
    overview: str = ""
    components: list[ComponentDraft] = []
    entrypoints: list[RefDraft] = []
    main_workflow: list[StepDraft] = []
    external_integrations: list[str] = []
    trust_boundaries: list[BoundaryDraft] = []
    data_assets: list[AssetDraft] = []
    open_questions: list[str] = []

    @field_validator("external_integrations", "open_questions", mode="before")
    @classmethod
    def _lists(cls, value: object) -> list[str]:
        return _str_list(value)

    @field_validator("trust_boundaries", "data_assets", mode="before")
    @classmethod
    def _items(cls, value: object) -> list[object]:
        if value is None:
            return []
        return value if isinstance(value, list) else [value]


# --------------------------------------------------------------------------- #
# directories
# --------------------------------------------------------------------------- #


def directory_children(
    path: str,
    files: dict[str, FileSummary],
    file_descriptions: dict[str, str],
    directories: dict[str, DirectorySummary],
) -> list[tuple[str, str]]:
    prefix = f"{path}/" if path else ""

    def direct(child: str) -> bool:
        return child.startswith(prefix) and "/" not in child[len(prefix) :]

    children: list[tuple[str, str]] = []
    for child in sorted(directories):
        if child != path and direct(child):
            children.append((f"{child}/", directories[child].description))
    for child in sorted(set(files) | set(file_descriptions)):
        if direct(child):
            summary = files.get(child)
            description = summary.description if summary else file_descriptions[child]
            role = f" [{summary.role}]" if summary else ""
            children.append((child, f"{description}{role}"))
    return children


def directory_source_hash(children: list[tuple[str, str]]) -> str:
    return payload_hash(children)


def fallback_directory(path: str, children: list[tuple[str, str]], model: str) -> DirectorySummary:
    return DirectorySummary(
        path=path,
        description=fallback.directory_description(path, children),
        children=[child for child, _ in children],
        provenance=Provenance(
            model=model,
            prompt_version=FALLBACK_VERSION,
            source_hash=directory_source_hash(children),
        ),
    )


async def summarize_directory(
    model: Chat,
    path: str,
    children: list[tuple[str, str]],
    *,
    brief: ProjectBrief,
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None = None,
) -> DirectorySummary:
    draft = await invoke_structured(
        model,
        DIRECTORY_PROMPT,
        {
            "task": "directory_summary",
            "project": {"purpose": brief.purpose},
            "directory": path,
            "children": [{"path": child, "summary": desc} for child, desc in children[:80]],
        },
        DirectoryDraft,
        counter=counter,
        timeout_s=timeout_s,
        prompts=prompts,
    )
    return DirectorySummary(
        path=path,
        description=draft.description,
        children=[child for child, _ in children],
        provenance=Provenance(
            model=model_id(model),
            prompt_version=version_of(DIRECTORY_PROMPT, prompts),
            source_hash=directory_source_hash(children),
        ),
    )


# --------------------------------------------------------------------------- #
# architecture
# --------------------------------------------------------------------------- #


def _valid_paths(store: IndexStore, paths: list[str], directories: set[str]) -> list[str]:
    valid = []
    for raw in paths:
        path = raw.strip().strip("`").removeprefix("./").rstrip("/")
        if path in directories or store.get_file(path) is not None:
            valid.append(path)
    return valid


def architecture_from_draft(
    draft: ArchitectureDraft,
    *,
    store: IndexStore,
    directories: set[str],
    provenance: Provenance,
    resolver: RefResolver,
) -> ArchitectureSummary:
    steps = []
    for index, step in enumerate(draft.main_workflow, start=1):
        steps.append(
            WorkflowStep(
                order=step.order or index,
                description=step.description,
                refs=resolver.resolve_all(step.refs),
            )
        )
    components = [
        Component(
            name=c.name,
            responsibility=c.responsibility,
            paths=_valid_paths(store, c.paths, directories),
        )
        for c in draft.components
    ]
    return ArchitectureSummary(
        overview=draft.overview,
        components=components,
        entrypoints=resolver.resolve_all(draft.entrypoints),
        main_workflow=sorted(steps, key=lambda s: s.order),
        external_integrations=draft.external_integrations,
        trust_boundaries=[b.description for b in draft.trust_boundaries if b.description.strip()],
        boundaries=[
            TrustBoundary(description=b.description, refs=resolver.resolve_all(b.refs))
            for b in draft.trust_boundaries
            if b.description.strip()
        ],
        data_assets=[
            DataAsset(name=a.name, description=a.description, refs=refs)
            for a in draft.data_assets
            if a.name.strip() and (refs := resolver.resolve_all(a.refs))
        ],
        open_questions=draft.open_questions,
        provenance=provenance,
    )


def fallback_architecture(
    *,
    brief: ProjectBrief,
    top_directories: list[DirectorySummary],
    root_files: list[FileSummary],
    entrypoints: list[EntryPoint],
    call_paths: list[list[tuple[str, CodeRef]]],
    roles: Counter[str],
    file_count: int,
    source_hash: str,
    model: str,
) -> ArchitectureSummary:
    overview = (brief.purpose or f"Repository with {file_count} files").rstrip().rstrip(",;:")
    if overview[-1:] not in {".", "!", "?", "…"}:
        overview += "."
    if brief.frameworks:
        overview += f" Uses {', '.join(brief.frameworks)}."
    if entrypoints:
        kinds = Counter(e.kind for e in entrypoints)
        overview += " Entry points: " + ", ".join(f"{n} {k}" for k, n in kinds.most_common()) + "."
    components = [
        Component(name=d.path, responsibility=d.description[:240], paths=[d.path])
        for d in top_directories
    ]
    components += [
        Component(name=f.path, responsibility=f.description[:240], paths=[f.path])
        for f in root_files
        if f.role in {"entrypoint", "service", "api_route", "agent_or_tool"}
    ]
    steps: list[WorkflowStep] = []
    if call_paths:
        entry_name, entry_ref = call_paths[0][0]
        steps.append(WorkflowStep(order=1, description=f"Start at {entry_name}", refs=[entry_ref]))
        for order, (name, ref) in enumerate(call_paths[0][1:10], start=2):
            steps.append(WorkflowStep(order=order, description=f"Calls {name}", refs=[ref]))
    return ArchitectureSummary(
        overview=overview,
        components=components,
        entrypoints=[e.ref for e in entrypoints[:20]],
        main_workflow=steps,
        external_integrations=brief.external_services,
        trust_boundaries=fallback.trust_boundaries(entrypoints),
        open_questions=fallback.open_questions(entrypoints, roles),
        provenance=Provenance(
            model=model, prompt_version=FALLBACK_VERSION, source_hash=source_hash
        ),
    )


async def synthesize_architecture(
    model: Chat,
    context: dict[str, Any],
    *,
    store: IndexStore,
    directories: set[str],
    source_hash: str,
    resolver: RefResolver,
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None = None,
) -> ArchitectureSummary:
    draft = await invoke_structured(
        model,
        ARCHITECTURE_PROMPT,
        context,
        ArchitectureDraft,
        counter=counter,
        timeout_s=timeout_s,
        prompts=prompts,
    )
    return architecture_from_draft(
        draft,
        store=store,
        directories=directories,
        resolver=resolver,
        provenance=Provenance(
            model=model_id(model),
            prompt_version=version_of(ARCHITECTURE_PROMPT, prompts),
            source_hash=source_hash,
        ),
    )
