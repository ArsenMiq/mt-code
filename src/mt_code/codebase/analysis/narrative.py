"""A model's summary and section order for a report, checked before it is used.

The model chooses the titles, the prose, and which facts go where. Every fact name
must be used exactly once, so nothing can be dropped or made up; the facts
themselves are printed by ``mt_code.reporting``. Without a usable reply this
returns ``None`` and the fixed layout is used.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from pydantic import BaseModel, field_validator, model_validator

from mt_code.codebase.analysis.invoke import (
    AnalysisError,
    CallCounter,
    invoke_structured,
    model_id,
)
from mt_code.codebase.analysis.synthesis import payload_hash
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import (
    DiagnosisReport,
    Narrative,
    NarrativeSection,
    Provenance,
    ResourceMap,
)
from mt_code.llm import DEFAULT_PROMPTS, Chat, PromptSource, StopAnalysis, prompt_version
from mt_code.logging import get_logger

log = get_logger("codebase.narrative")

PROMPT = "codebase/report"
_CACHE_KIND = "narrative"


class _Draft(BaseModel):
    summary: str
    sections: list[NarrativeSection] = []

    @field_validator("summary")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("summary must not be empty")
        return value.strip()


def _schema(required: list[str]) -> type[_Draft]:
    class Draft(_Draft):
        @model_validator(mode="after")
        def _uses_every_item_once(self) -> Draft:
            used = Counter(item for section in self.sections for item in section.items)
            if used != Counter(required):
                missing = sorted(set(required) - set(used))
                extra = sorted(set(used) - set(required))
                repeated = sorted(k for k, n in used.items() if n > 1)
                raise ValueError(
                    f"sections must use every item exactly once; missing {missing}, "
                    f"unknown {extra}, repeated {repeated}"
                )
            return self

    return Draft


def _prompts_with_report(prompts: PromptSource) -> PromptSource:
    """A custom source written before this prompt existed gets the built-in one."""
    try:
        prompts.get(PROMPT)
    except KeyError:
        return DEFAULT_PROMPTS
    return prompts


async def _write(
    model: Chat | None,
    name: str,
    facts: dict[str, Any],
    required: list[str],
    *,
    store: IndexStore,
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None,
    force: bool,
) -> Narrative | None:
    prompts = _prompts_with_report(prompts)
    version = prompt_version(prompts.get(PROMPT))
    context = {"task": "report", "report": name, "items": required, "facts": facts}
    source_hash = payload_hash(context)
    row = store.get_summary(_CACHE_KIND, name)
    if (
        not force
        and row is not None
        and row["source_hash"] == source_hash
        and row["prompt_version"] == version
        # Offline (no model) accepts what any model wrote for the same facts.
        and (model is None or row["model"] == model_id(model))
    ):
        return Narrative.model_validate(row["payload"])
    if model is None:
        return None
    try:
        draft = await invoke_structured(
            model,
            PROMPT,
            context,
            _schema(required),
            counter=counter,
            timeout_s=timeout_s,
            prompts=prompts,
        )
    # The narrative is optional: a stop here must not lose the finished report.
    except (AnalysisError, StopAnalysis) as exc:
        log.warning("Report narrative fell back to the fixed layout: %s", exc)
        return None
    narrative = Narrative(
        summary=draft.summary,
        sections=draft.sections,
        provenance=Provenance(
            model=model_id(model), prompt_version=version, source_hash=source_hash
        ),
    )
    store.put_summary(
        _CACHE_KIND,
        name,
        narrative.model_dump(mode="json"),
        source_hash=source_hash,
        model=model_id(model),
        prompt_version=version,
    )
    return narrative


async def map_narrative(
    model: Chat | None,
    resource_map: ResourceMap,
    *,
    store: IndexStore,
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None = None,
    force: bool = False,
) -> Narrative | None:
    arch = resource_map.architecture
    blocks: dict[str, Any] = {
        "components": [
            {"name": c.name, "responsibility": c.responsibility} for c in arch.components
        ],
        "workflow": [step.description for step in arch.main_workflow],
        "entrypoints": [f"{e.kind} {e.name}" for e in resource_map.entrypoints[:40]],
        "integrations": arch.external_integrations,
        "trust_boundaries": arch.trust_boundaries,
        "open_questions": arch.open_questions,
    }
    present = {name: value for name, value in blocks.items() if value}
    facts = {
        "purpose": resource_map.brief.purpose,
        "overview": arch.overview,
        "frameworks": resource_map.brief.frameworks,
        **present,
    }
    return await _write(
        model,
        "resource_map",
        facts,
        list(present),
        store=store,
        prompts=prompts,
        timeout_s=timeout_s,
        counter=counter,
        force=force,
    )


async def diagnosis_narrative(
    model: Chat,
    report: DiagnosisReport,
    *,
    store: IndexStore,
    prompts: PromptSource,
    timeout_s: float,
    counter: CallCounter | None = None,
) -> Narrative | None:
    if report.failed:
        return None
    findings = [
        {
            "item": f"F{number}",
            "title": f.title,
            "severity": f.severity,
            "category": f.category,
            "confidence": f.confidence,
            "description": f.description[:600],
            "recommendation": f.recommendation[:300],
            "path": f.refs[0].path,
        }
        for number, f in enumerate(report.findings, start=1)
    ]
    facts = {
        "purpose": report.purpose,
        "overview": report.overview,
        "findings": findings,
        "areas_reviewed": sum(1 for a in report.areas if not a.error),
        "areas_not_reviewed": sum(1 for a in report.areas if a.error),
    }
    return await _write(
        model,
        "diagnosis",
        facts,
        [f"F{number}" for number in range(1, len(findings) + 1)],
        store=store,
        prompts=prompts,
        timeout_s=timeout_s,
        counter=counter,
        force=False,
    )
