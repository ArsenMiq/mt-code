"""Answer a question about specific code segments, with claims tied to their lines."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, field_validator

from mt_code.codebase.access.reader import CodeReader
from mt_code.codebase.analysis.invoke import (
    FALLBACK_VERSION,
    AnalysisError,
    CallCounter,
    invoke_structured,
    model_id,
    version_of,
)
from mt_code.codebase.analysis.refs import RefDraft, RefResolver
from mt_code.codebase.analysis.synthesis import payload_hash
from mt_code.codebase.index.store import IndexStore
from mt_code.codebase.models import Claim, CodeRef, Provenance, SegmentAnalysis
from mt_code.codebase.settings import CodebaseSettings
from mt_code.llm import Chat
from mt_code.logging import get_logger, redact

log = get_logger("codebase.segment")

PROMPT = "codebase/segment_analysis"


class ClaimDraft(BaseModel):
    statement: str
    refs: list[RefDraft] = []


class SegmentDraft(BaseModel):
    answer: str
    claims: list[ClaimDraft] = []
    follow_up_refs: list[RefDraft] = []
    confidence: float = 0.5

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, value: object) -> float:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0.5
        return min(1.0, max(0.0, number))


@dataclass(frozen=True)
class Segment:
    ref: CodeRef
    view: str


def load_segments(
    reader: CodeReader, refs: list[CodeRef], settings: CodebaseSettings
) -> list[Segment]:
    segments: list[Segment] = []
    for ref in refs:
        loaded = reader.load(ref.path)
        total = max(1, len(loaded.lines))
        start = min(max(1, ref.start_line), total)
        end = min(max(start, ref.end_line), total, start + settings.max_read_lines - 1)
        view = reader.context_view(loaded.path, range(start, end + 1), pad=0)
        segments.append(
            Segment(
                ref=CodeRef(
                    path=loaded.path,
                    start_line=start,
                    end_line=end,
                    sha256=loaded.sha256,
                    symbol=ref.symbol,
                ),
                view=view.text,
            )
        )
    return segments


def _segments_hash(question: str, segments: list[Segment]) -> str:
    return payload_hash([question, *[s.ref.model_dump() for s in segments]])


def fallback_analysis(
    question: str,
    segments: list[Segment],
    store: IndexStore,
    follow_ups: list[CodeRef],
    model: str,
    reason: str,
) -> SegmentAnalysis:
    claims: list[Claim] = []
    for segment in segments:
        for symbol in store.symbols_in(segment.ref.path):
            if segment.ref.start_line <= symbol.ref.start_line <= segment.ref.end_line:
                claims.append(
                    Claim(
                        statement=f"Defines {symbol.kind} {symbol.qualified_name}.",
                        refs=[
                            symbol.ref.model_copy(
                                update={"end_line": min(symbol.ref.end_line, segment.ref.end_line)}
                            )
                        ],
                    )
                )
    labels = ", ".join(s.ref.label() for s in segments)
    return SegmentAnalysis(
        question=question,
        answer=(
            f"The model gave no usable answer ({reason}). This is only a structural description "
            f"of {labels}: {len(claims)} definitions found."
        ),
        claims=claims,
        follow_up_refs=follow_ups[:10],
        confidence=0.1,
        provenance=Provenance(
            model=model,
            prompt_version=FALLBACK_VERSION,
            source_hash=_segments_hash(question, segments),
        ),
    )


async def analyse_segments(
    model: Chat,
    question: str,
    segments: list[Segment],
    *,
    store: IndexStore,
    brief_purpose: str,
    architecture_overview: str,
    file_summaries: dict[str, str],
    follow_up_hints: list[CodeRef],
    counter: CallCounter | None = None,
) -> tuple[SegmentAnalysis, int]:
    """Return the analysis and how many model-proposed refs were dropped."""
    mid = model_id(model)
    context = {
        "task": "segment_analysis",
        "question": question,
        "project": {"purpose": brief_purpose, "architecture": architecture_overview},
        "file_summaries": [
            {"path": path, "summary": summary} for path, summary in sorted(file_summaries.items())
        ],
        "segments": [
            {"path": s.ref.path, "start_line": s.ref.start_line, "end_line": s.ref.end_line}
            for s in segments
        ],
        "related_code": [r.label() for r in follow_up_hints[:15]],
    }
    try:
        draft = await invoke_structured(
            model,
            PROMPT,
            context,
            SegmentDraft,
            blocks=[(s.ref.label(), s.view) for s in segments],
            counter=counter,
        )
    except AnalysisError as exc:
        log.warning("Segment analysis fell back: %s", exc)
        reason = redact(" ".join(str(exc).removeprefix(f"{PROMPT}: ").split()))[:240]
        return fallback_analysis(question, segments, store, follow_up_hints, mid, reason), 0
    resolver = RefResolver(store)
    dropped = 0
    claims: list[Claim] = []
    for claim in draft.claims:
        refs = []
        for ref in resolver.resolve_all(claim.refs):
            if any(ref.overlaps(segment.ref) for segment in segments):
                refs.append(ref)
            else:
                dropped += 1
        if refs:
            claims.append(Claim(statement=claim.statement, refs=refs))
    follow_ups = resolver.resolve_all(draft.follow_up_refs)
    dropped += resolver.invalid
    return (
        SegmentAnalysis(
            question=question,
            answer=draft.answer,
            claims=claims,
            follow_up_refs=follow_ups,
            confidence=draft.confidence,
            provenance=Provenance(
                model=mid,
                prompt_version=version_of(PROMPT),
                source_hash=_segments_hash(question, segments),
            ),
        ),
        dropped,
    )
