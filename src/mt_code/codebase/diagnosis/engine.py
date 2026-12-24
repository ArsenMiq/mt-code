"""Review each area with the model and keep only findings that cite the code it was shown."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field, field_validator

from mt_code.codebase.analysis.invoke import (
    AnalysisError,
    CallCounter,
    invoke_structured,
    model_id,
    version_of,
)
from mt_code.codebase.analysis.refs import RefDraft, RefResolver
from mt_code.codebase.analysis.segment import cited_refs
from mt_code.codebase.diagnosis.areas import Area
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import (
    CATEGORIES,
    SEVERITIES,
    DiagnosisReport,
    Finding,
    ResourceMap,
    ReviewedArea,
    Snapshot,
)
from mt_code.codebase.settings import CodebaseSettings
from mt_code.llm import Chat, PromptSource, describe_llm_error
from mt_code.logging import get_logger, redact

log = get_logger("codebase.diagnosis")

PROMPT = "codebase/diagnosis"


class FindingDraft(BaseModel):
    title: str = Field(min_length=1)
    severity: str = "medium"
    category: str = "other"
    description: str = ""
    recommendation: str = ""
    refs: list[RefDraft] = []
    confidence: float = 0.5

    @field_validator("severity", mode="before")
    @classmethod
    def _severity(cls, value: object) -> str:
        text = str(value or "").strip().lower()
        return text if text in SEVERITIES else "medium"

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, value: object) -> str:
        text = str(value or "").strip().lower()
        return text if text in CATEGORIES else "other"

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, value: object) -> float:
        try:
            return min(1.0, max(0.0, float(str(value))))
        except ValueError:
            return 0.5


class DiagnosisDraft(BaseModel):
    # Required, so a reply that ignores the schema is retried, not read as "no problems".
    findings: list[FindingDraft]


def _merge(findings: list[Finding]) -> list[Finding]:
    """Sort worst first and drop repeats: same title and category, overlapping code."""
    findings = sorted(
        findings, key=lambda f: (SEVERITIES.index(f.severity), -f.confidence, f.refs[0].path)
    )
    kept: list[Finding] = []
    for finding in findings:
        repeat = any(
            finding.title.casefold() == other.title.casefold()
            and finding.category == other.category
            and finding.refs[0].overlaps(other.refs[0])
            for other in kept
        )
        if not repeat:
            kept.append(finding)
    return kept


async def run_diagnosis(
    model: Chat,
    areas: list[Area],
    *,
    store: IndexStore,
    resource_map: ResourceMap,
    snapshot: Snapshot,
    settings: CodebaseSettings,
    prompts: PromptSource,
) -> DiagnosisReport:
    counter = CallCounter()
    limit = asyncio.Semaphore(max(1, settings.concurrency))
    project = {
        "purpose": resource_map.brief.purpose,
        "architecture": resource_map.architecture.overview,
        "trust_boundaries": resource_map.architecture.trust_boundaries,
    }

    async def review(area: Area) -> tuple[ReviewedArea, list[Finding], int]:
        reviewed = ReviewedArea(
            path=area.path, reasons=area.reasons, refs=[s.ref for s in area.segments]
        )
        context = {
            "task": "diagnosis",
            "project": project,
            "area": {"path": area.path, "selected_because": area.reasons},
            "segments": [s.ref.label() for s in area.segments],
        }
        try:
            async with limit:
                draft = await invoke_structured(
                    model,
                    PROMPT,
                    context,
                    DiagnosisDraft,
                    blocks=[(s.ref.label(), s.view) for s in area.segments],
                    counter=counter,
                    timeout_s=settings.llm_timeout_s,
                    prompts=prompts,
                )
        except Exception as exc:  # one failed area must not lose the others
            detail = str(exc) if isinstance(exc, AnalysisError) else describe_llm_error(exc)[1]
            reviewed.error = redact(" ".join(detail.removeprefix(f"{PROMPT}: ").split()))[:240]
            log.warning("Review of %s failed: %s", area.path, reviewed.error)
            return reviewed, [], 0
        resolver = RefResolver(store)
        findings: list[Finding] = []
        for item in draft.findings:
            refs, _dropped = cited_refs(resolver, item.refs, area.segments)
            if refs:
                findings.append(
                    Finding.model_validate({**item.model_dump(exclude={"refs"}), "refs": refs})
                )
        return reviewed, findings, len(draft.findings) - len(findings)

    results = await asyncio.gather(*(review(area) for area in areas))
    return DiagnosisReport(
        snapshot=snapshot,
        model=model_id(model),
        prompt_version=version_of(PROMPT, prompts),
        purpose=resource_map.brief.purpose,
        overview=resource_map.architecture.overview,
        findings=_merge([finding for _area, found, _n in results for finding in found]),
        areas=[area for area, _found, _n in results],
        uncited_findings=sum(n for _area, _found, n in results),
        llm_calls=counter.calls,
    )
