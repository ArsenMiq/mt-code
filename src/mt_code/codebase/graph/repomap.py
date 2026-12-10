"""A ranked outline of the repository sized to a token budget (aider's repo map)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable

from mt_code.codebase.access.scoped import render_scoped
from mt_code.codebase.graph.ranking import Ranking
from mt_code.codebase.index.languages import is_code
from mt_code.codebase.index.store import IndexStore

TextLoader = Callable[[str], str | None]


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _ranked_items(
    store: IndexStore, ranking: Ranking, exclude: set[str]
) -> list[tuple[str, int | None]]:
    items: list[tuple[str, int | None]] = []
    seen_files: set[str] = set()
    by_file_name: dict[tuple[str, str], list[int]] = defaultdict(list)
    for symbol in store.all_symbols():
        by_file_name[(symbol.ref.path, symbol.name)].append(symbol.ref.start_line)
    for path, ident, _rank in ranking.definitions:
        if path in exclude:
            continue
        for line in by_file_name.get((path, ident), []):
            items.append((path, line))
            seen_files.add(path)
    for path in ranking.top_files():
        if path not in seen_files and path not in exclude:
            items.append((path, None))
            seen_files.add(path)
    for record in store.files(eligible_only=True):
        if (
            is_code(record.language)
            and record.path not in seen_files
            and record.path not in exclude
        ):
            items.append((record.path, None))
    return items


def _render(store: IndexStore, items: list[tuple[str, int | None]], load: TextLoader) -> str:
    lines_by_file: dict[str, set[int]] = defaultdict(set)
    order: list[str] = []
    for path, line in items:
        if path not in lines_by_file:
            order.append(path)
            lines_by_file[path] = set()
        if line is not None:
            lines_by_file[path].add(line)
    out: list[str] = []
    for path in sorted(order):
        lines = lines_by_file[path]
        if not lines:
            out.append(f"\n{path}")
            continue
        text = load(path)
        if not text:
            out.append(f"\n{path}")
            continue
        body = render_scoped(
            path,
            text,
            lines,
            symbols=store.symbols_in(path),
            line_numbers=False,
            mark=False,
        )
        out.append(f"\n{path}:\n{body.rstrip()}")
    return "\n".join(line[:100] for line in "\n".join(out).splitlines()).strip() + "\n"


def render_repo_map(
    store: IndexStore,
    ranking: Ranking,
    load: TextLoader,
    *,
    max_tokens: int,
    exclude_paths: set[str] | None = None,
) -> str:
    """Binary-search the number of ranked items that fits ``max_tokens`` (±15 %)."""
    items = _ranked_items(store, ranking, exclude_paths or set())
    if not items or max_tokens <= 0:
        return ""
    low, high = 0, len(items)
    middle = min(max(1, max_tokens // 25), len(items))
    best, best_tokens = "", 0
    while low <= high:
        rendered = _render(store, items[:middle], load) if middle else ""
        tokens = estimate_tokens(rendered)
        error = abs(tokens - max_tokens) / max_tokens
        if (tokens <= max_tokens and tokens > best_tokens) or error < 0.15:
            best, best_tokens = rendered, tokens
            if error < 0.15:
                break
        if tokens < max_tokens:
            low = middle + 1
        else:
            high = middle - 1
        middle = (low + high) // 2
    return best
