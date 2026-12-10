"""Weighted, personalized PageRank by power iteration (no networkx/scipy)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping


def pagerank[N: Hashable](
    nodes: Iterable[N],
    edges: Mapping[tuple[N, N], float],
    personalization: Mapping[N, float] | None = None,
    *,
    damping: float = 0.85,
    max_iter: int = 100,
    tol: float = 1.0e-8,
) -> dict[N, float]:
    """Return a rank per node summing to 1.

    Rank teleports (and dangling nodes redistribute) according to
    ``personalization``, uniform when absent — the same convention aider uses via
    ``networkx.pagerank(personalization=p, dangling=p)``.
    """
    node_list = list(dict.fromkeys(nodes))
    for src, dst in edges:
        for node in (src, dst):
            if node not in node_list:
                node_list.append(node)
    n = len(node_list)
    if n == 0:
        return {}

    weights = {node: max(0.0, float((personalization or {}).get(node, 0.0))) for node in node_list}
    total = sum(weights.values())
    teleport = (
        {node: w / total for node, w in weights.items()}
        if total > 0
        else dict.fromkeys(node_list, 1.0 / n)
    )

    out_weight: dict[N, float] = defaultdict(float)
    incoming: dict[N, list[tuple[N, float]]] = defaultdict(list)
    for (src, dst), weight in edges.items():
        if weight <= 0:
            continue
        out_weight[src] += weight
        incoming[dst].append((src, weight))

    rank = dict(teleport)
    for _ in range(max_iter):
        dangling = sum(rank[node] for node in node_list if out_weight[node] == 0)
        new_rank: dict[N, float] = {}
        for node in node_list:
            flow = sum(rank[src] * weight / out_weight[src] for src, weight in incoming[node])
            new_rank[node] = (
                damping * (flow + dangling * teleport[node]) + (1 - damping) * teleport[node]
            )
        delta = sum(abs(new_rank[node] - rank[node]) for node in node_list)
        rank = new_rank
        if delta < n * tol:
            break
    return rank
