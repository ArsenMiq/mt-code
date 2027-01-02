"""Line-numbered views of non-code files for the model: whole text, or a structural outline.

A model can only cite lines it was shown with their numbers, so both views keep the file's
own line numbers. An oversized file is reduced to its structure (keys, headings) plus its
first and last lines; nothing here calls a model.
"""

from __future__ import annotations

import re

_HEADING = re.compile(r"^\s{0,3}(#{1,6}\s+\S|=+\s*$|-+\s*$)")
_KEY = re.compile(r"""^(\s*)(?:-\s+)?["']?[\w.$@/-][^:#]*["']?\s*:(\s|$)""")
_JSON_KEY = re.compile(r'^(\s*)"[^"]+"\s*:')
_EDGE_LINES = 20
_MAX_LINE_CHARS = 240


def numbered(text: str, lines: list[int] | None = None) -> str:
    """The text with 1-based line numbers, or only ``lines`` (sorted) with gaps marked."""
    rows = text.splitlines()
    wanted = range(1, len(rows) + 1) if lines is None else lines
    out: list[str] = []
    previous = 0
    for number in wanted:
        if number - previous > 1 and previous:
            out.append("     …")
        out.append(f"{number:5d}  {rows[number - 1][:_MAX_LINE_CHARS]}")
        previous = number
    return "\n".join(out)


def data_view(text: str, language: str | None, max_bytes: int) -> tuple[str, str]:
    """``("full", numbered text)``, or ``("outline", numbered structure)`` when too large."""
    if len(text.encode("utf-8")) <= max_bytes:
        return "full", numbered(text)

    rows = text.splitlines()
    structural = _structural_lines(rows, language)
    edges = set(range(1, min(_EDGE_LINES, len(rows)) + 1))
    edges |= set(range(max(1, len(rows) - _EDGE_LINES + 1), len(rows) + 1))
    chosen = sorted(edges | set(structural))
    view = numbered(text, chosen)

    while len(view.encode("utf-8")) > max_bytes and len(chosen) > 2 * _EDGE_LINES:
        # Keep the shallowest structure when even the outline is too large.
        chosen = sorted(edges | set(_shallowest(rows, structural, len(chosen) // 2)))
        view = numbered(text, chosen)
    return "outline", view


def _structural_lines(rows: list[str], language: str | None) -> list[int]:
    if language in {"markdown", "rst"}:
        return [i for i, row in enumerate(rows, start=1) if _HEADING.match(row)]
    if language == "json":
        return [i for i, row in enumerate(rows, start=1) if _JSON_KEY.match(row)]
    if language in {"yaml", "toml"} or language is None:
        return [i for i, row in enumerate(rows, start=1) if _KEY.match(row) or _section(row)]
    return [i for i, row in enumerate(rows, start=1) if _HEADING.match(row) or _KEY.match(row)]


def _section(row: str) -> bool:
    stripped = row.strip()
    return stripped.startswith("[") and stripped.endswith("]")


def _shallowest(rows: list[str], lines: list[int], keep: int) -> list[int]:
    def depth(number: int) -> int:
        row = rows[number - 1]
        return len(row) - len(row.lstrip())

    return sorted(sorted(lines, key=lambda n: (depth(n), n))[:keep])
