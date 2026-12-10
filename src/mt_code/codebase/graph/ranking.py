"""Rank files and definitions by how the rest of the code depends on them.

Edges run from the file that references an identifier to the file that defines
it, weighted as in aider's repo map: long descriptive identifiers count more,
private and widely redefined names count less, repeated references are dampened
with a square root. Import-resolved references count double. Personalization
(focus paths, entry points, focus terms) steers the ranking toward what the
current step cares about.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from mt_code.codebase.graph.pagerank import pagerank
from mt_code.codebase.index.languages import is_code
from mt_code.codebase.index.store import IndexStore

_WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_SUFFIXES = (
    "izations",
    "ization",
    "ations",
    "ation",
    "izing",
    "ize",
    "ing",
    "ers",
    "er",
    "ed",
    "es",
    "s",
)
_SECURITY_TERMS = {
    "prompt",
    "model",
    "tool",
    "auth",
    "session",
    "tenant",
    "role",
    "permission",
    "sql",
    "shell",
    "subprocess",
    "filesystem",
    "http",
    "request",
    "deserialize",
    "pickle",
    "secret",
    "retrieval",
    "memory",
    "workflow",
    "state",
}


def _stem(word: str) -> str:
    word = word.lower()
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def words(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text) if len(w) >= 3}


def term_stems(terms: Iterable[str]) -> set[str]:
    stems: set[str] = set()
    for term in terms:
        stems |= words(term)
    return stems


def matches_terms(text: str, stems: set[str]) -> bool:
    if not stems:
        return False
    return any(
        w == s or (len(s) >= 4 and (w.startswith(s) or s.startswith(w)) and len(w) >= 4)
        for w in words(text)
        for s in stems
    )


@dataclass
class Ranking:
    files: dict[str, float] = field(default_factory=dict)
    # (path, identifier, rank), best first
    definitions: list[tuple[str, str, float]] = field(default_factory=list)

    def top_files(self, n: int | None = None) -> list[str]:
        ordered = sorted(self.files, key=lambda p: (-self.files[p], p))
        return ordered if n is None else ordered[:n]


def rank_codebase(
    store: IndexStore,
    *,
    focus_terms: Iterable[str] = (),
    focus_paths: Iterable[str] = (),
    boost_paths: Iterable[str] = (),
    security_weights: dict[str, float] | None = None,
) -> Ranking:
    files = [f for f in store.files(eligible_only=True) if is_code(f.language)]
    nodes = [f.path for f in files]
    if not nodes:
        return Ranking()
    node_set = set(nodes)
    focus = set(focus_paths) & node_set
    stems = term_stems(focus_terms)

    defines: dict[str, set[str]] = defaultdict(set)
    for symbol in store.all_symbols():
        if symbol.ref.path in node_set:
            defines[symbol.name].add(symbol.ref.path)
    references: dict[str, list[str]] = defaultdict(list)
    for ref in store.all_refs():
        if ref.path in node_set:
            references[ref.name].append(ref.path)
    if not references:
        references = defaultdict(list, {name: sorted(paths) for name, paths in defines.items()})

    imported: dict[str, set[str]] = defaultdict(set)
    for edge in store.all_imports():
        if edge.target_path:
            imported[edge.path].add(edge.target_path)

    edges: dict[tuple[str, str], float] = defaultdict(float)
    edge_idents: dict[tuple[str, str], dict[str, float]] = defaultdict(lambda: defaultdict(float))

    def add(src: str, dst: str, ident: str, weight: float) -> None:
        edges[(src, dst)] += weight
        edge_idents[(src, dst)][ident] += weight

    for ident, definers in defines.items():
        if ident not in references:
            for definer in definers:
                add(definer, definer, ident, 0.1)

    for ident in set(defines) & set(references):
        definers = defines[ident]
        mul = 1.0
        is_snake = "_" in ident and any(c.isalpha() for c in ident)
        is_camel = any(c.isupper() for c in ident) and any(c.islower() for c in ident)
        if stems and matches_terms(ident, stems):
            mul *= 10
        if (is_snake or is_camel) and len(ident) >= 8:
            mul *= 10
        if ident.startswith("_"):
            mul *= 0.1
        if len(definers) > 5:
            mul *= 0.1
        for referencer, count in Counter(references[ident]).items():
            for definer in definers:
                weight = mul * math.sqrt(count)
                if definer in imported[referencer]:
                    weight *= 2
                if referencer in focus:
                    weight *= 10
                add(referencer, definer, ident, weight)

    bonus = 100 / len(nodes)
    personalization: dict[str, float] = {}
    boosted = set(boost_paths) & node_set
    security_weights = security_weights or {}
    for path in nodes:
        score = 0.0
        if path in focus or path in boosted:
            score += bonus
        score += bonus * max(0.0, security_weights.get(path, 0.0))
        if stems and matches_terms(path.replace("/", " "), stems):
            score += bonus
        if score:
            personalization[path] = score

    file_rank = pagerank(nodes, edges, personalization or None)

    out_total: dict[str, float] = defaultdict(float)
    for (src, _dst), weight in edges.items():
        out_total[src] += weight
    definition_rank: dict[tuple[str, str], float] = defaultdict(float)
    for (src, dst), idents in edge_idents.items():
        if not out_total[src]:
            continue
        for ident, weight in idents.items():
            definition_rank[(dst, ident)] += file_rank.get(src, 0.0) * weight / out_total[src]

    definitions = sorted(
        ((path, ident, rank) for (path, ident), rank in definition_rank.items()),
        key=lambda item: (-item[2], item[0], item[1]),
    )
    return Ranking(files=file_rank, definitions=definitions)


def security_sink_weights(store: IndexStore) -> dict[str, float]:
    """Deterministic boost for files that define or call security-sensitive sinks."""
    scores: Counter[str] = Counter()
    for record in store.files(eligible_only=True):
        path_words = words(record.path.replace("/", " "))
        scores[record.path] += 2 * len(path_words & _SECURITY_TERMS)
    for symbol in store.all_symbols():
        scores[symbol.ref.path] += len(words(symbol.qualified_name) & _SECURITY_TERMS)
    for reference in store.all_refs():
        scores[reference.path] += len(words(reference.name) & _SECURITY_TERMS)
    for edge in store.all_imports():
        scores[edge.path] += len(words(edge.module) & _SECURITY_TERMS)
    return {path: min(5.0, score / 3.0) for path, score in scores.items() if score}
