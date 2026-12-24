"""Turn a ``ResourceMap`` or ``DiagnosisReport`` into Markdown, JSON, or a diagram.

Rendering never calls a model. A report that carries a ``narrative`` (written when
it was built, and checked then) is laid out by it; otherwise the layout is fixed.
"""

from __future__ import annotations

from typing import Literal

from mt_code.codebase.models import DiagnosisReport, ResourceMap
from mt_code.reporting.diagrams import render_diagram
from mt_code.reporting.markdown import render_diagnosis, render_markdown, severity_counts

Format = Literal["md", "json", "mermaid"]
FORMATS: tuple[Format, ...] = ("md", "json", "mermaid")

__all__ = [
    "FORMATS",
    "Format",
    "render",
    "render_diagnosis",
    "render_diagram",
    "render_markdown",
    "severity_counts",
]


def render(report: ResourceMap | DiagnosisReport, fmt: Format, title: str) -> str:
    """``report`` as text ending in a newline."""
    if fmt == "json":
        return report.model_dump_json(indent=2) + "\n"
    if fmt == "mermaid":
        return render_diagram(report)
    if fmt != "md":
        raise ValueError(f"Unknown format {fmt!r}. Use one of: {', '.join(FORMATS)}")
    if isinstance(report, ResourceMap):
        return render_markdown(report, title).rstrip("\n") + "\n"
    return render_diagnosis(report, title)
