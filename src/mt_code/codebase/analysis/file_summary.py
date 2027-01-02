"""One source file → ``FileSummary`` (repo-map's contract, framed by the project brief)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, field_validator

from mt_code.codebase.access.scoped import render_scoped
from mt_code.codebase.analysis import fallback
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    CallCounter,
    invoke_structured,
    model_id,
    version_of,
)
from mt_code.codebase.models import (
    FileRecord,
    FileSummary,
    ImportEdge,
    ProjectBrief,
    Provenance,
    Symbol,
    normalize_role,
)
from mt_code.codebase.settings import CodebaseSettings
from mt_code.llm import Chat, PromptSource

PROMPT = "codebase/file_summary"


class FileSummaryDraft(BaseModel):
    description: str
    role: str = "other"
    key_symbols: list[str] = []
    dependencies: dict[str, str] = {}
    developer_note: str | None = None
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

    @field_validator("key_symbols", mode="before")
    @classmethod
    def _symbols(cls, value: object) -> list[str]:
        if value is None:
            return []
        return [str(v) for v in value][:8] if isinstance(value, list) else [str(value)]

    @field_validator("dependencies", mode="before")
    @classmethod
    def _deps(cls, value: object) -> dict[str, str]:
        if not isinstance(value, dict):
            return {}
        return {str(k): str(v) for k, v in value.items()}

    @field_validator("developer_note", "security_note", mode="before")
    @classmethod
    def _optional(cls, value: object) -> str | None:
        text = str(value).strip() if value is not None else ""
        return None if text.lower() in {"", "none", "null", "n/a"} else text


@dataclass
class FileInput:
    record: FileRecord
    text: str
    symbols: list[Symbol]
    imports: list[ImportEdge]
    entry_kinds: set[str] = field(default_factory=set)


def prompt_source(item: FileInput, settings: CodebaseSettings) -> tuple[str, str]:
    """``("full", source)`` or ``("outline", signatures)`` for oversized files."""
    if len(item.text.encode("utf-8")) <= settings.max_prompt_source_bytes:
        return "full", item.text
    starts = [s.ref.start_line for s in item.symbols]
    if not starts:
        return "outline", item.text[: settings.max_prompt_source_bytes]
    outline = render_scoped(
        item.record.path,
        item.text,
        starts,
        symbols=item.symbols,
        line_numbers=True,
        mark=False,
    )
    return "outline", outline


def estimate_prompt_tokens(item: FileInput, settings: CodebaseSettings) -> int:
    _mode, text = prompt_source(item, settings)
    return len(text) // 4 + 600


def fallback_summary(item: FileInput, model: str) -> FileSummary:
    fields = fallback.file_fields(item.record, item.symbols, item.text, item.entry_kinds)
    return FileSummary(
        path=item.record.path,
        provenance=Provenance(
            model=model, prompt_version=FALLBACK_VERSION, source_hash=item.record.sha256
        ),
        **fields,  # type: ignore[arg-type]
    )


async def summarize_file(
    model: Chat,
    item: FileInput,
    *,
    brief: ProjectBrief,
    imported: list[dict[str, Any]],
    file_list: list[str],
    settings: CodebaseSettings,
    prompts: PromptSource,
    counter: CallCounter | None = None,
    related_data: list[dict[str, Any]] | None = None,
) -> FileSummary:
    """``related_data``: summaries of the docs, data and config files tied to this file."""
    mode, source = prompt_source(item, settings)
    context = {
        "task": "file_summary",
        "project": {"purpose": brief.purpose, "frameworks": brief.frameworks},
        "file": {
            "path": item.record.path,
            "language": item.record.language,
            "lines": item.record.lines,
            "symbols": [s.qualified_name for s in item.symbols][:80],
            "imports": sorted({e.module for e in item.imports})[:60],
            "detected_entrypoints": sorted(item.entry_kinds),
        },
        "imported_file_summaries": imported,
        "related_data_files": related_data or [],
        "repository_files": file_list,
        "source_mode": mode,
    }
    draft = await invoke_structured(
        model,
        PROMPT,
        context,
        FileSummaryDraft,
        blocks=[(item.record.path, source)],
        counter=counter,
        timeout_s=settings.llm_timeout_s,
        prompts=prompts,
    )
    return FileSummary(
        path=item.record.path,
        provenance=Provenance(
            model=model_id(model),
            prompt_version=version_of(PROMPT, prompts),
            source_hash=item.record.sha256,
        ),
        **draft.model_dump(),
    )
