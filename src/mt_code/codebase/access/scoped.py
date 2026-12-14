"""Show chosen lines together with the class/function headers that enclose them.

Uses grep-ast's ``TreeContext`` (as aider does) when the extra is installed and
the language is supported; otherwise falls back to the index's symbol spans.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from mt_code.codebase.models import Symbol

ELLIPSIS = "⋮"


def render_scoped(
    path: str,
    text: str,
    lines: Iterable[int],
    *,
    symbols: list[Symbol],
    line_numbers: bool = True,
    mark: bool = True,
    pad: int = 0,
) -> str:
    """``lines`` are 1-based. Returns the folded view."""
    wanted = sorted({line for line in lines if line >= 1})
    if not wanted or not text:
        return ""
    if not text.endswith("\n"):
        text += "\n"
    if not mark:
        # An outline asks for where a definition starts, which may be a decorator.
        source = text.splitlines()
        starts = set(wanted)
        for symbol in symbols:
            if symbol.ref.start_line in starts:
                wanted = sorted({*wanted, *_header_lines(source, symbol)})
    rendered = _tree_context(path, text, wanted, line_numbers=line_numbers, mark=mark, pad=pad)
    if rendered is not None:
        return rendered
    return _fallback(text, wanted, symbols, line_numbers=line_numbers, mark=mark, pad=pad)


def _header_lines(source: list[str], symbol: Symbol) -> range:
    """Lines from a definition's start, decorators included, to the line naming it."""
    start = symbol.ref.start_line
    span = range(start, min(symbol.ref.end_line, len(source)) + 1)
    name = rf"(?<!\w){re.escape(symbol.name)}(?!\w)"
    keyword = re.compile(rf"\s*(?:async\s+)?(?:def|class)\s+{name}")
    # Other languages: the first line with the name that is not only an annotation.
    named = re.compile(rf"(?:(?!\s*@).*{name}|\s*@.*{name}.*\{{\s*$)")
    for pattern in (keyword, named):
        for number in span:
            if pattern.match(source[number - 1]):
                return range(start, number + 1)
    return range(start, start + 1)


def _tree_context(
    path: str, text: str, wanted: list[int], *, line_numbers: bool, mark: bool, pad: int
) -> str | None:
    try:
        from grep_ast import TreeContext
    except ImportError:
        return None
    try:
        context = TreeContext(
            path,
            text,
            color=False,
            line_number=line_numbers,
            child_context=False,
            last_line=False,
            margin=0,
            mark_lois=mark,
            loi_pad=pad,
            show_top_of_file_parent_scope=False,
        )
    except ValueError:  # unsupported language
        return None
    except Exception:
        return None
    total = text.count("\n")
    context.lines_of_interest = set()
    context.add_lines_of_interest([line - 1 for line in wanted if line <= total])
    context.add_context()
    return str(context.format())


def _fallback(
    text: str,
    wanted: list[int],
    symbols: list[Symbol],
    *,
    line_numbers: bool,
    mark: bool,
    pad: int,
) -> str:
    source = text.splitlines()
    total = len(source)
    show: set[int] = set()
    for line in wanted:
        if line > total:
            continue
        show.update(range(max(1, line - pad), min(total, line + pad) + 1))
        for symbol in symbols:
            if symbol.ref.start_line <= line <= symbol.ref.end_line:
                show.update(_header_lines(source, symbol))
    marked = set(wanted)
    out: list[str] = []
    previous = 0
    width = len(str(total))
    for line in sorted(show):
        if line != previous + 1:
            out.append(f"{ELLIPSIS}...")
        marker = "█" if mark and line in marked else "│"
        prefix = f"{line:>{width}}{marker}" if line_numbers else (marker if mark else "")
        out.append(f"{prefix}{source[line - 1]}")
        previous = line
    if previous < total:
        out.append(f"{ELLIPSIS}...")
    return "\n".join(out) + "\n"
