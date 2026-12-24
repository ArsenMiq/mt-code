"""Choose which code a diagnosis reviews. Deterministic; no model calls.

An area is one file: its entry points, the functions that reach sensitive calls, and any
hard-coded credentials, plus the repository code those functions call. Files a model already flagged rank higher, and
central files fill any slots left over.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from mt_code.codebase.analysis import fallback
from mt_code.codebase.analysis.refs import drop_contained
from mt_code.codebase.analysis.segment import Segment, load_segments
from mt_code.codebase.graph.entrypoints import detect_entrypoints
from mt_code.codebase.graph.ranking import rank_codebase, security_sink_weights
from mt_code.codebase.index.languages import is_code
from mt_code.codebase.models import CodeRef, FileRecord, Reference, Symbol
from mt_code.masking import mask_secrets

if TYPE_CHECKING:
    from mt_code.codebase.service import CodebaseService

_ENTRY_WEIGHT = {"http_route": 3.0, "agent_tool": 3.0, "event_handler": 2.0}
_SINK_WEIGHT = 3.0
_NOTE_WEIGHT = 4.0
_MAX_SPANS = 6
_MAX_CALLEES = 4
_MODULE_PAD = 10
_SECRET_PAD = 2

# Call name -> owners it is sensitive on. An empty set means any owner.
_SINKS: dict[str, frozenset[str]] = {
    "eval": frozenset(),
    "exec": frozenset(),
    "execSync": frozenset(),
    "Popen": frozenset(),
    "popen": frozenset(),
    "check_output": frozenset(),
    "check_call": frozenset(),
    "system": frozenset({"os"}),
    "run": frozenset({"subprocess"}),
    "call": frozenset({"subprocess"}),
    "create_subprocess_shell": frozenset(),
    "create_subprocess_exec": frozenset(),
    "execute": frozenset(),
    "executemany": frozenset(),
    "executescript": frozenset(),
    "load": frozenset({"pickle", "yaml", "marshal", "dill", "torch", "joblib"}),
    "loads": frozenset({"pickle", "marshal", "dill"}),
    "unserialize": frozenset(),
    "extractall": frozenset(),
    "render_template_string": frozenset(),
    "mark_safe": frozenset(),
}


@dataclass
class Area:
    path: str
    reasons: list[str]
    segments: list[Segment]

    @property
    def tokens(self) -> int:
        """Rough input size of the one model call that reviews this area."""
        return sum(len(segment.view) for segment in self.segments) // 4 + 800


@dataclass
class _Candidate:
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    spans: list[tuple[float, CodeRef]] = field(default_factory=list)

    def add(self, weight: float, reason: str, span: CodeRef | None = None) -> None:
        self.score += weight
        if reason not in self.reasons:
            self.reasons.append(reason)
        if span is not None:
            self.spans.append((weight, span))


def _is_sink(ref: Reference) -> bool:
    owners = _SINKS.get(ref.name)
    if owners is None:
        return False
    return not owners or (ref.qualifier or "").rsplit(".", 1)[-1] in owners


def _enclosing(symbols: list[Symbol], path: str, line: int, total: int, sha256: str) -> CodeRef:
    """The innermost function around ``line``, or a few lines of module-level code."""
    around = [
        s.ref
        for s in symbols
        if s.kind in {"function", "method"} and s.ref.start_line <= line <= s.ref.end_line
    ]
    if around:
        return min(around, key=lambda r: r.end_line - r.start_line)
    return CodeRef(
        path=path,
        start_line=max(1, line - _MODULE_PAD),
        end_line=max(1, min(total, line + _MODULE_PAD)),
        sha256=sha256,
    )


def _secret_lines(record: FileRecord, text: str) -> CodeRef | None:
    """The first line holding something that looks like a credential, with some context."""
    pairs = zip(text.split("\n"), mask_secrets(text).split("\n"), strict=True)
    line = next((n for n, (raw, masked) in enumerate(pairs, start=1) if raw != masked), None)
    if line is None:
        return None
    return CodeRef(
        path=record.path,
        start_line=max(1, line - _SECRET_PAD),
        end_line=max(1, min(record.lines, line + _SECRET_PAD)),
        sha256=record.sha256,
    )


def _callees(service: CodebaseService, spans: list[CodeRef]) -> list[CodeRef]:
    found: list[CodeRef] = []
    for span in spans:
        for edge in service.search.callees_of_span(span.path, span.start_line, span.end_line):
            target = edge.target
            if target is None or target in found or target.end_line - target.start_line < 2:
                continue
            if not any(target.overlaps(s) for s in spans):
                found.append(target)
            if len(found) >= _MAX_CALLEES:
                return found
    return found


def select_areas(service: CodebaseService, limit: int) -> list[Area]:
    """Up to ``limit`` areas, riskiest first. The index must be current."""
    store = service.store
    entrypoints = detect_entrypoints(store, service.load_text)
    kinds: dict[str, set[str]] = defaultdict(set)
    for entry in entrypoints:
        kinds[entry.ref.path].add(entry.kind)
    records: dict[str, FileRecord] = {}
    candidates: dict[str, _Candidate] = defaultdict(_Candidate)
    for record in store.files(eligible_only=True):
        if not is_code(record.language):
            continue
        text = service.load_text(record.path) or ""
        role = fallback.guess_role(record.path, record.language, text, kinds[record.path])
        if text.strip() and role != "test":
            records[record.path] = record
            if span := _secret_lines(record, text):
                candidates[record.path].add(_SINK_WEIGHT, "hard-coded credential", span)

    for entry in entrypoints:
        if entry.ref.path in records:
            weight = _ENTRY_WEIGHT.get(entry.kind, 1.0)
            candidates[entry.ref.path].add(weight, f"{entry.kind} {entry.name}", entry.ref)
    for ref in store.all_refs():
        if ref.path in records and _is_sink(ref):
            record = records[ref.path]
            span = _enclosing(
                store.symbols_in(ref.path), ref.path, ref.line, record.lines, record.sha256
            )
            name = f"{ref.qualifier}.{ref.name}" if ref.qualifier else ref.name
            candidates[ref.path].add(_SINK_WEIGHT, f"calls {name}", span)
    resource_map = service.resource_map()
    for summary in resource_map.files if resource_map else []:
        if summary.security_note and summary.path in records:
            candidates[summary.path].add(_NOTE_WEIGHT, f"noted: {summary.security_note}")

    ranking = rank_codebase(
        store, boost_paths=set(kinds), security_weights=security_sink_weights(store)
    )
    order = sorted(candidates, key=lambda p: (-candidates[p].score, -ranking.files.get(p, 0.0), p))
    for path in ranking.top_files():
        if path in records and path not in candidates:
            candidates[path].add(0.0, "central file")
            order.append(path)

    areas: list[Area] = []
    for path in order[: max(0, limit)]:
        chosen = candidates[path]
        record = records[path]
        ranked = [span for _w, span in sorted(chosen.spans, key=lambda s: -s[0])]
        whole = CodeRef(
            path=path, start_line=1, end_line=max(1, record.lines), sha256=record.sha256
        )
        spans = drop_contained(ranked)[:_MAX_SPANS] or [whole]
        refs = [*spans, *_callees(service, spans)]
        areas.append(
            Area(path, chosen.reasons[:8], load_segments(service.reader, refs, service.settings))
        )
    return areas
