"""One docs, data or config file → ``FileSummary`` with the entities and facts it states.

These files are read before any code: they often say more about how a system behaves (what
it holds, how it is configured, what its docs promise) than the code does. Every entity and
fact must cite lines of the file; uncited ones are dropped.
"""

from __future__ import annotations

from pydantic import BaseModel, field_validator

from mt_code.codebase.analysis import fallback
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    CallCounter,
    invoke_structured,
    model_id,
    version_of,
    with_builtin,
)
from mt_code.codebase.analysis.outline import data_view
from mt_code.codebase.analysis.refs import RefDraft, RefResolver
from mt_code.codebase.models import (
    CodeRef,
    Entity,
    Fact,
    FileRecord,
    FileSummary,
    Provenance,
    normalize_role,
)
from mt_code.codebase.settings import CodebaseSettings
from mt_code.llm import Chat, PromptSource

PROMPT = "codebase/data_summary"
_MAX_ENTITIES = 30
_MAX_FACTS = 10
_NOTE_NULLS = {"", "none", "null", "n/a"}


class EntityDraft(BaseModel):
    name: str
    type: str = ""
    refs: list[RefDraft] = []


class FactDraft(BaseModel):
    statement: str
    refs: list[RefDraft] = []


class DataSummaryDraft(BaseModel):
    description: str
    role: str = "other"
    entities: list[EntityDraft] = []
    facts: list[FactDraft] = []
    relates_to: list[str] = []
    security_note: str | None = None

    @field_validator("description")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("description must not be empty")
        return value.strip()

    @field_validator("role", mode="before")
    @classmethod
    def _role(cls, value: object) -> str:
        return normalize_role(value)

    @field_validator("relates_to", mode="before")
    @classmethod
    def _paths(cls, value: object) -> list[str]:
        if value is None:
            return []
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]

    @field_validator("security_note", mode="before")
    @classmethod
    def _optional(cls, value: object) -> str | None:
        text = str(value).strip() if value is not None else ""
        return None if text.lower() in _NOTE_NULLS else text


def estimate_data_tokens(text: str, language: str | None, settings: CodebaseSettings) -> int:
    _mode, view = data_view(text, language, settings.max_data_prompt_bytes)
    return len(view) // 4 + 500


def fallback_data_summary(record: FileRecord, text: str, model: str) -> FileSummary:
    return FileSummary(
        path=record.path,
        description=fallback.non_code_description(record, text),
        role=fallback.guess_role(record.path, record.language, text, set()),
        provenance=Provenance(
            model=model, prompt_version=FALLBACK_VERSION, source_hash=record.sha256
        ),
    )


async def summarize_data_file(
    model: Chat,
    record: FileRecord,
    text: str,
    *,
    file_list: list[str],
    resolver: RefResolver,
    settings: CodebaseSettings,
    prompts: PromptSource,
    counter: CallCounter | None = None,
) -> FileSummary:
    """Summarise one non-code file. Raises ``AnalysisError`` when the model gives nothing."""
    prompts = with_builtin(prompts, PROMPT)
    mode, view = data_view(text, record.language, settings.max_data_prompt_bytes)
    context = {
        "task": "data_summary",
        "file": {"path": record.path, "format": record.language, "lines": record.lines},
        "repository_files": file_list,
        "source_mode": mode,
    }
    draft = await invoke_structured(
        model,
        PROMPT,
        context,
        DataSummaryDraft,
        blocks=[(record.path, view)],
        counter=counter,
        timeout_s=settings.llm_timeout_s,
        prompts=prompts,
    )
    known = set(file_list)
    return FileSummary(
        path=record.path,
        description=draft.description,
        role=draft.role,  # type: ignore[arg-type]  # normalised by the draft validator
        security_note=draft.security_note,
        entities=_entities(draft.entities, record.path, resolver),
        facts=_facts(draft.facts, record.path, resolver),
        relates_to=[path for path in draft.relates_to if path in known and path != record.path],
        provenance=Provenance(
            model=model_id(model),
            prompt_version=version_of(PROMPT, prompts),
            source_hash=record.sha256,
        ),
    )


def _own_refs(drafts: list[RefDraft], path: str, resolver: RefResolver) -> list[CodeRef]:
    """Refs into this file only; a bare path with no lines is not evidence."""
    own = [draft for draft in drafts if draft.path.strip().removeprefix("./") == path]
    return resolver.resolve_all(own, whole_file=False)


def _entities(drafts: list[EntityDraft], path: str, resolver: RefResolver) -> list[Entity]:
    entities: list[Entity] = []
    seen: set[str] = set()

    for draft in drafts:
        name = draft.name.strip()
        refs = _own_refs(draft.refs, path, resolver)
        if not name or not refs or name.lower() in seen:
            continue
        seen.add(name.lower())
        entities.append(Entity(name=name, type=draft.type.strip(), refs=refs))

    return entities[:_MAX_ENTITIES]


def _facts(drafts: list[FactDraft], path: str, resolver: RefResolver) -> list[Fact]:
    facts = [
        Fact(statement=draft.statement.strip(), refs=refs)
        for draft in drafts
        if draft.statement.strip() and (refs := _own_refs(draft.refs, path, resolver))
    ]
    return facts[:_MAX_FACTS]
