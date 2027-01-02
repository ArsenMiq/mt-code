"""Repository-specific sections the model chooses, each item tied to lines it read.

A fixed schema fits no repository well: one is best described by its tool permissions and
seed data, another by its retrieval pipeline and prompt templates. The model picks the
sections and defines them; code keeps only items whose refs resolve, so every statement
can be checked. Without a usable reply the map simply has no aspects.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, field_validator

from mt_code.codebase.analysis.invoke import (
    AnalysisError,
    CallCounter,
    invoke_structured,
    model_id,
    with_builtin,
)
from mt_code.codebase.analysis.refs import RefDraft, RefResolver, cited
from mt_code.codebase.analysis.synthesis import payload_hash
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import Aspect, Fact, ResourceMap
from mt_code.llm import Chat, PromptSource, StopAnalysis, prompt_version
from mt_code.logging import get_logger

log = get_logger("codebase.aspects")

PROMPT = "codebase/aspects"
_CACHE_KIND = "aspects"
MAX_ASPECTS = 12
MAX_ITEMS = 15


class ItemDraft(BaseModel):
    text: str
    refs: list[RefDraft] = []


class AspectDraft(BaseModel):
    name: str
    definition: str
    items: list[ItemDraft] = []

    @field_validator("name", "definition")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name and definition must not be empty")
        return value.strip()


class AspectsDraft(BaseModel):
    aspects: list[AspectDraft] = []


def aspects_from_draft(draft: AspectsDraft, resolver: RefResolver) -> list[Aspect]:
    """Unique sections whose items each cite at least one resolvable ref, within the caps."""
    aspects: list[Aspect] = []
    seen: set[str] = set()

    for section in draft.aspects:
        key = section.name.lower()
        if key in seen:
            continue
        items = [
            Fact(statement=item.text.strip(), refs=refs)
            for item in section.items
            if item.text.strip() and (refs := resolver.resolve_all(item.refs))
        ][:MAX_ITEMS]
        if not items:
            continue
        seen.add(key)
        aspects.append(Aspect(name=section.name, definition=section.definition, items=items))

    return aspects[:MAX_ASPECTS]


def _context(resource_map: ResourceMap) -> dict[str, Any]:
    arch = resource_map.architecture
    return {
        "task": "aspects",
        "project": resource_map.brief.model_dump(mode="json", exclude={"provenance", "sources"}),
        "architecture": {
            "overview": arch.overview,
            "components": [
                {"name": c.name, "responsibility": c.responsibility, "paths": c.paths}
                for c in arch.components
            ],
            "workflow": [
                {"description": s.description, "refs": [r.label() for r in s.refs]}
                for s in arch.main_workflow
            ],
            "trust_boundaries": [
                {"description": b.description, "refs": [r.label() for r in b.refs]}
                for b in arch.boundaries
            ],
            "data_assets": [
                {"name": a.name, "description": a.description, "refs": [r.label() for r in a.refs]}
                for a in arch.data_assets
            ],
            "external_integrations": arch.external_integrations,
        },
        "files": [_file_entry(f) for f in resource_map.files][:120],
    }


def _file_entry(summary: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "path": summary.path,
        "role": summary.role,
        "summary": summary.description,
    }
    if summary.security_note:
        entry["security_note"] = summary.security_note
    if summary.entities:
        entry["entities"] = [cited(e.name, e.refs) for e in summary.entities][:15]
    if summary.facts:
        entry["facts"] = [cited(f.statement, f.refs) for f in summary.facts][:8]
    return entry


async def map_aspects(
    model: Chat,
    resource_map: ResourceMap,
    *,
    store: IndexStore,
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None = None,
    force: bool = False,
) -> list[Aspect]:
    """The model's repository-specific sections, cached by their input; ``[]`` on failure."""
    prompts = with_builtin(prompts, PROMPT)
    version = prompt_version(prompts.get(PROMPT))
    context = _context(resource_map)
    source_hash = payload_hash(context)
    row = store.get_summary(_CACHE_KIND, "")
    if (
        not force
        and row is not None
        and not row["stale"]
        and row["source_hash"] == source_hash
        and row["prompt_version"] == version
        and row["model"] == model_id(model)
    ):
        return [Aspect.model_validate(item) for item in row["payload"]["aspects"]]

    resolver = RefResolver(store)
    try:
        draft = await invoke_structured(
            model,
            PROMPT,
            context,
            AspectsDraft,
            counter=counter,
            timeout_s=timeout_s,
            prompts=prompts,
        )
    # Aspects are optional: a stop here must not lose the finished map.
    except (AnalysisError, StopAnalysis) as exc:
        log.warning("Repository aspects skipped: %s", exc)
        return []

    aspects = aspects_from_draft(draft, resolver)
    if not aspects:
        log.warning("Repository aspects skipped: no section cited a resolvable ref")
        return []

    store.put_summary(
        _CACHE_KIND,
        "",
        {"aspects": [a.model_dump(mode="json") for a in aspects]},
        source_hash=source_hash,
        model=model_id(model),
        prompt_version=version,
    )
    return aspects
