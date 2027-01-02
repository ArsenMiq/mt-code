"""Read the project's own README, docs, and manifests first → ``ProjectBrief``."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, field_validator

from mt_code.codebase.analysis import fallback
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    AnalysisError,
    CallCounter,
    invoke_structured,
    model_id,
    version_of,
)
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import ProjectBrief, Provenance
from mt_code.codebase.settings import CodebaseSettings
from mt_code.llm import Chat, PromptSource
from mt_code.logging import get_logger

log = get_logger("codebase.docs")

PROMPT = "codebase/docs_digest"
TextLoader = Callable[[str], str | None]

_MANIFESTS = (
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "package.json",
    "go.mod",
    "Cargo.toml",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
)
_PRIORITY_DOCS = ("ARCHITECTURE", "DESIGN", "OVERVIEW", "AGENTS", "CONTRIBUTING")
_DOC_DIRS = {"docs", "doc", "documentation"}
_DOC_LANGUAGES = {"markdown", "rst", "text"}


@dataclass(frozen=True)
class DocInput:
    path: str
    text: str
    kind: str  # "readme" | "doc" | "manifest"
    sha256: str


class BriefDraft(BaseModel):
    purpose: str = ""
    claimed_components: list[str] = []
    run_commands: list[str] = []
    frameworks: list[str] = []
    external_services: list[str] = []

    @field_validator(
        "claimed_components", "run_commands", "frameworks", "external_services", mode="before"
    )
    @classmethod
    def _list(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value] if isinstance(value, list) else []

    @field_validator("purpose", mode="before")
    @classmethod
    def _str(cls, value: object) -> str:
        return "" if value is None else str(value)


def collect_docs(store: IndexStore, load: TextLoader, settings: CodebaseSettings) -> list[DocInput]:
    records = {r.path: r for r in store.files(eligible_only=True)}

    def depth(path: str) -> int:
        return len(PurePosixPath(path).parts) - 1

    readmes = sorted(
        (p for p in records if depth(p) == 0 and PurePosixPath(p).stem.upper() == "README"),
        key=lambda p: (not p.lower().endswith(".md"), p),
    )
    docs_dir = sorted(
        p
        for p in records
        if depth(p) >= 1
        and records[p].language in _DOC_LANGUAGES
        and p not in readmes
        and (
            PurePosixPath(p).parts[0].lower() in _DOC_DIRS
            or PurePosixPath(p).stem.upper() in {"README", *_PRIORITY_DOCS}
        )
    )
    top_docs = sorted(
        (
            p
            for p in records
            if depth(p) == 0
            and records[p].language in {"markdown", "rst"}
            and p not in readmes
            and PurePosixPath(p).stem.upper() in _PRIORITY_DOCS
        ),
        key=lambda p: _PRIORITY_DOCS.index(PurePosixPath(p).stem.upper()),
    )
    docs_dir.sort(
        key=lambda p: (depth(p), PurePosixPath(p).stem.upper() not in {"README", "INDEX"}, p)
    )
    # Markdown anywhere else in the tree still documents the system; it comes last.
    other_docs = sorted(
        (
            p
            for p in records
            if records[p].language in {"markdown", "rst"}
            and p not in readmes
            and p not in top_docs
            and p not in docs_dir
        ),
        key=lambda p: (depth(p), p),
    )
    manifests = [p for p in records if depth(p) <= 1 and PurePosixPath(p).name in _MANIFESTS]
    manifests.sort(key=lambda p: (depth(p), _MANIFESTS.index(PurePosixPath(p).name)))

    ordered: list[tuple[str, str]] = [(p, "readme") for p in readmes[:1]]
    for path in [*top_docs, *docs_dir, *other_docs]:
        if len(ordered) >= settings.max_doc_files:
            break
        ordered.append((path, "doc"))
    ordered.extend((p, "manifest") for p in manifests[:6])

    budget = settings.max_docs_chars
    inputs: list[DocInput] = []
    for index, (path, kind) in enumerate(ordered):
        text = load(path)
        if not text:
            continue
        remaining_docs = max(1, len(ordered) - index)
        share = budget // 2 if kind == "readme" else budget // remaining_docs
        if len(text) > share:
            text = text[:share] + "\n[... truncated ...]"
        budget -= len(text)
        inputs.append(DocInput(path, text, kind, records[path].sha256))
        if budget <= 0:
            break
    return inputs


def docs_hash(docs: list[DocInput]) -> str:
    digest = hashlib.sha256()
    for doc in docs:
        digest.update(f"{doc.path}\0{doc.sha256}\n".encode())
    return digest.hexdigest()


def fallback_brief(docs: list[DocInput], modules: list[str], model: str) -> ProjectBrief:
    readme = next((d.text for d in docs if d.kind == "readme"), "")
    manifest_text = "\n".join(d.text for d in docs if d.kind == "manifest")
    return ProjectBrief(
        **fallback.brief_fields(readme, modules, manifest_text),  # type: ignore[arg-type]
        sources=[d.path for d in docs],
        provenance=Provenance(
            model=model, prompt_version=FALLBACK_VERSION, source_hash=docs_hash(docs)
        ),
    )


async def digest_docs(
    model: Chat,
    docs: list[DocInput],
    *,
    file_list: list[str],
    modules: list[str],
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None = None,
    file_summaries: list[dict[str, Any]] | None = None,
) -> tuple[ProjectBrief, bool]:
    """Return the brief and whether it came from the model (vs. the fallback).

    ``file_summaries`` are the docs, data and config files already summarised; with them a
    repository that has no README still gets a brief from what its files state.
    """
    mid = model_id(model)
    if not docs and not file_summaries:
        return fallback_brief(docs, modules, mid), False
    context: dict[str, Any] = {"task": "docs_digest", "repository_files": file_list}
    if file_summaries:
        context["file_summaries"] = file_summaries
    try:
        draft = await invoke_structured(
            model,
            PROMPT,
            context,
            BriefDraft,
            blocks=[(f"{d.path} ({d.kind})", d.text) for d in docs],
            counter=counter,
            timeout_s=timeout_s,
            prompts=prompts,
        )
    except AnalysisError as exc:
        log.warning("Docs digest fell back to deterministic brief: %s", exc)
        return fallback_brief(docs, modules, mid), False
    return (
        ProjectBrief(
            **draft.model_dump(),
            sources=[d.path for d in docs],
            provenance=Provenance(
                model=mid,
                prompt_version=version_of(PROMPT, prompts),
                source_hash=docs_hash(docs),
            ),
        ),
        True,
    )
