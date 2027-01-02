"""Serializable models shared by every layer of the codebase package."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

SymbolKind = Literal["class", "function", "method", "constant", "other"]
FileRole = Literal[
    "entrypoint",
    "configuration",
    "service",
    "data_model",
    "persistence",
    "api_route",
    "agent_or_tool",
    "prompt",
    "retrieval",
    "utility",
    "test",
    "tooling",
    "documentation",
    "data",
    "other",
]
FILE_ROLES: tuple[str, ...] = FileRole.__args__  # type: ignore[attr-defined]
EntryPointKind = Literal[
    "main_block",
    "main_module",
    "console_script",
    "cli_command",
    "http_route",
    "agent_tool",
    "graph_builder",
    "event_handler",
    "program_main",
]
Confidence = Literal["resolved", "name_match"]
Severity = Literal["critical", "high", "medium", "low", "info"]
SEVERITIES: tuple[str, ...] = Severity.__args__  # type: ignore[attr-defined]
Category = Literal[
    "security", "correctness", "reliability", "performance", "maintainability", "other"
]
CATEGORIES: tuple[str, ...] = Category.__args__  # type: ignore[attr-defined]
# ``Provenance.prompt_version`` of output built without a model reply.
FALLBACK_VERSION = "fallback-v1"


def _now() -> datetime:
    return datetime.now(UTC)


class CodeRef(BaseModel):
    """A line range in one file at one content hash. Lines are 1-based, inclusive."""

    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    sha256: str = ""
    symbol: str | None = None

    def label(self) -> str:
        span = (
            f"L{self.start_line}"
            if self.start_line == self.end_line
            else (f"L{self.start_line}-L{self.end_line}")
        )
        return f"{self.path}#{span}"

    def overlaps(self, other: CodeRef) -> bool:
        return (
            self.path == other.path
            and self.start_line <= other.end_line
            and other.start_line <= self.end_line
        )


class Symbol(BaseModel):
    name: str
    qualified_name: str
    kind: SymbolKind
    ref: CodeRef
    parent: str | None = None


class Reference(BaseModel):
    """One occurrence of an identifier being used (called, subclassed, decorated).

    ``qualifier`` is the dotted owner for attribute uses (``asyncio`` in
    ``asyncio.run``); ``None`` for bare names or when the parser cannot tell.
    """

    path: str
    name: str
    line: int
    qualifier: str | None = None


class ImportEdge(BaseModel):
    path: str
    module: str
    names: list[str] = Field(default_factory=list)
    target_path: str | None = None


class FileRecord(BaseModel):
    path: str
    language: str | None = None
    sha256: str = ""
    size: int = 0
    lines: int = 0
    eligible: bool = False
    parser: str = "none"


class EntryPoint(BaseModel):
    kind: EntryPointKind
    name: str
    ref: CodeRef
    detail: str = ""


class Snapshot(BaseModel):
    id: str
    root: str
    created_at: datetime = Field(default_factory=_now)
    file_count: int = 0
    git_head: str | None = None


class Provenance(BaseModel):
    model: str
    prompt_version: str
    source_hash: str
    created_at: datetime = Field(default_factory=_now)


class ProjectBrief(BaseModel):
    purpose: str = ""
    claimed_components: list[str] = Field(default_factory=list)
    run_commands: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    external_services: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    provenance: Provenance | None = None


class Fact(BaseModel):
    """A statement a file makes about the system, tied to the lines that make it."""

    statement: str
    refs: list[CodeRef] = Field(default_factory=list)


class Entity(BaseModel):
    """A named thing a docs, data or config file defines (an account, a file, a setting)."""

    name: str
    type: str = ""
    refs: list[CodeRef] = Field(default_factory=list)


class FileSummary(BaseModel):
    path: str
    description: str
    role: FileRole = "other"
    key_symbols: list[str] = Field(default_factory=list)
    dependencies: dict[str, str] = Field(default_factory=dict)
    developer_note: str | None = None
    security_note: str | None = None
    # Docs, data and config files: what they define and state, and what they configure.
    entities: list[Entity] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    relates_to: list[str] = Field(default_factory=list)
    provenance: Provenance

    @field_validator("role", mode="before")
    @classmethod
    def _snap_role(cls, value: object) -> str:
        return normalize_role(value)


class DirectorySummary(BaseModel):
    path: str
    description: str
    children: list[str] = Field(default_factory=list)
    provenance: Provenance


class Component(BaseModel):
    name: str
    responsibility: str
    paths: list[str] = Field(default_factory=list)


class WorkflowStep(BaseModel):
    order: int
    description: str
    refs: list[CodeRef] = Field(default_factory=list)


class TrustBoundary(BaseModel):
    description: str
    refs: list[CodeRef] = Field(default_factory=list)


class DataAsset(BaseModel):
    """Something the running system holds (accounts, files, records, secrets) and where."""

    name: str
    description: str = ""
    refs: list[CodeRef] = Field(default_factory=list)


class ArchitectureSummary(BaseModel):
    overview: str = ""
    components: list[Component] = Field(default_factory=list)
    entrypoints: list[CodeRef] = Field(default_factory=list)
    main_workflow: list[WorkflowStep] = Field(default_factory=list)
    external_integrations: list[str] = Field(default_factory=list)
    # Descriptions only, kept for existing readers; ``boundaries`` carries the refs.
    trust_boundaries: list[str] = Field(default_factory=list)
    boundaries: list[TrustBoundary] = Field(default_factory=list)
    data_assets: list[DataAsset] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    provenance: Provenance

    @property
    def is_fallback(self) -> bool:
        """True when this was derived from the index, without a usable model reply."""
        return self.provenance.prompt_version == FALLBACK_VERSION


class Coverage(BaseModel):
    files_total: int = 0
    files_eligible: int = 0
    files_summarized: int = 0
    files_cached: int = 0
    files_fallback: int = 0
    files_skipped_budget: int = 0
    files_failed: int = 0
    invalid_refs: int = 0
    llm_calls: int = 0


class NarrativeSection(BaseModel):
    title: str
    text: str = ""
    # Names of the facts to print under this section; see ``analysis.narrative``.
    items: list[str] = Field(default_factory=list)


class Narrative(BaseModel):
    """A model's framing of a report. It orders facts; it never replaces them."""

    summary: str
    sections: list[NarrativeSection] = Field(default_factory=list)
    provenance: Provenance


class Aspect(BaseModel):
    """A section the model chose to describe this repository, each item tied to lines."""

    name: str
    definition: str
    items: list[Fact] = Field(default_factory=list)


class ResourceMap(BaseModel):
    snapshot: Snapshot
    brief: ProjectBrief
    architecture: ArchitectureSummary
    files: list[FileSummary] = Field(default_factory=list)
    directories: list[DirectorySummary] = Field(default_factory=list)
    entrypoints: list[EntryPoint] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    coverage: Coverage = Field(default_factory=Coverage)
    # Which repository files each file imports.
    imports: dict[str, list[str]] = Field(default_factory=dict)
    narrative: Narrative | None = None
    # Repository-specific sections chosen by the model; see ``analysis.aspects``.
    aspects: list[Aspect] = Field(default_factory=list)


class Claim(BaseModel):
    statement: str
    refs: list[CodeRef] = Field(default_factory=list)


class SegmentAnalysis(BaseModel):
    question: str
    answer: str
    claims: list[Claim] = Field(default_factory=list)
    follow_up_refs: list[CodeRef] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    provenance: Provenance

    @property
    def is_fallback(self) -> bool:
        """True when the model gave no usable reply and this only describes structure."""
        return self.provenance.prompt_version == FALLBACK_VERSION


class Finding(BaseModel):
    """One likely problem. ``refs`` is never empty and always points at reviewed code."""

    title: str
    severity: Severity
    category: Category
    description: str = ""
    recommendation: str = ""
    refs: list[CodeRef] = Field(min_length=1)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ReviewedArea(BaseModel):
    path: str
    reasons: list[str] = Field(default_factory=list)
    refs: list[CodeRef] = Field(default_factory=list)
    error: str | None = None


class DiagnosisReport(BaseModel):
    snapshot: Snapshot
    model: str
    prompt_version: str
    created_at: datetime = Field(default_factory=_now)
    purpose: str = ""
    overview: str = ""
    findings: list[Finding] = Field(default_factory=list)
    areas: list[ReviewedArea] = Field(default_factory=list)
    uncited_findings: int = 0
    llm_calls: int = 0
    narrative: Narrative | None = None

    @property
    def failed(self) -> bool:
        """True when no area was reviewed, so an empty ``findings`` means nothing."""
        return all(area.error for area in self.areas)


class SeedEstimate(BaseModel):
    """What a seed would send. ``tokens`` covers file summaries, the bulk of the input."""

    files: int = 0
    tokens: int = 0
    cached: int = 0
    skipped: int = 0


class ChangeSet(BaseModel):
    from_snapshot: str | None
    to_snapshot: str
    added: list[str] = Field(default_factory=list)
    modified: list[str] = Field(default_factory=list)
    deleted: list[str] = Field(default_factory=list)
    affected_symbols: list[str] = Field(default_factory=list)
    stale_summaries: list[str] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.modified or self.deleted)


class ReadResult(BaseModel):
    """Text returned by an access function, always tied to the lines it came from."""

    text: str
    ref: CodeRef
    truncated: bool = False


class SymbolLookup(BaseModel):
    matches: list[Symbol] = Field(default_factory=list)
    result: ReadResult | None = None


class SearchHit(BaseModel):
    ref: CodeRef
    text: str


class CallEdge(BaseModel):
    """``ref`` is the use site; ``target`` is the callee's definition when known."""

    caller: str | None
    callee: str
    ref: CodeRef
    target: CodeRef | None = None
    confidence: Confidence


def normalize_role(value: object) -> str:
    candidate = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    if candidate in FILE_ROLES:
        return candidate
    aliases = {
        "config": "configuration",
        "model": "data_model",
        "data": "data",
        "seed_data": "data",
        "fixture": "data",
        "dataset": "data",
        "schema": "data_model",
        "route": "api_route",
        "api": "api_route",
        "tool": "agent_or_tool",
        "agent": "agent_or_tool",
        "rag": "retrieval",
        "util": "utility",
        "tests": "test",
        "docs": "documentation",
        "storage": "persistence",
        "database": "persistence",
        "cli": "entrypoint",
    }
    return aliases.get(candidate, "other")
