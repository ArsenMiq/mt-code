"""Mermaid flowcharts built from the report's own facts; no model draws them."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

from mt_code.codebase.models import DiagnosisReport, ResourceMap

_MAX_NODES = 40
_MAX_LABEL = 80
_MAX_FINDINGS = 60
# ``#`` first: it starts the entity codes that replace the others.
_ESCAPES = (("#", "#35;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"), ("`", "'"))
_SEVERITY_STYLES = {
    "critical": "fill:#7f1d1d,color:#fff",
    "high": "fill:#dc2626,color:#fff",
    "medium": "fill:#f59e0b,color:#000",
    "low": "fill:#fde68a,color:#000",
    "info": "fill:#e5e7eb,color:#000",
}


def _label(text: str) -> str:
    """Names come from the analysed repository, so nothing in them may be read as syntax."""
    short = " ".join(text.split())
    if len(short) > _MAX_LABEL:
        short = short[: _MAX_LABEL - 1] + "…"
    for raw, safe in _ESCAPES:
        short = short.replace(raw, safe)
    return f'"{short}"'


def _owner(path: str, owners: list[tuple[str, str]]) -> str | None:
    return next(
        (name for prefix, name in owners if path == prefix or path.startswith(f"{prefix}/")), None
    )


def _directory(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return path if parent == "." else f"{parent}/"


def _lines(lines: Iterable[str]) -> str:
    return "\n".join(lines) + "\n"


def _dependencies(resource_map: ResourceMap) -> list[str]:
    """The import graph: files boxed by component, or whole groups when there are too many."""
    # Longest path first, so the most specific component claims a file.
    owners = sorted(
        ((p.rstrip("/"), c.name) for c in resource_map.architecture.components for p in c.paths),
        key=lambda item: -len(item[0]),
    )
    edges = [(a, b) for a, targets in resource_map.imports.items() for b in targets]
    files = sorted({path for edge in edges for path in edge})
    out = ["  subgraph dependencies [Imports]"]
    if len(files) <= _MAX_NODES:
        ids = {path: f"n{index}" for index, path in enumerate(files)}
        boxes: dict[str, list[str]] = {}
        for path in files:
            boxes.setdefault(_owner(path, owners) or _directory(path), []).append(path)
        for index, (name, members) in enumerate(sorted(boxes.items())):
            out.append(f"    subgraph g{index} [{_label(name)}]")
            out += [f"      {ids[p]}[{_label(PurePosixPath(p).name)}]" for p in members]
            out.append("    end")
        out += [f"    {ids[a]} --> {ids[b]}" for a, b in sorted(edges)]
    else:
        grouped = {
            (_owner(a, owners) or _directory(a), _owner(b, owners) or _directory(b))
            for a, b in edges
        }
        grouped = {(a, b) for a, b in grouped if a != b}
        names = sorted({name for edge in grouped for name in edge})[:_MAX_NODES]
        ids = {name: f"n{index}" for index, name in enumerate(names)}
        out += [f"    {ids[name]}[{_label(name)}]" for name in names]
        out += [f"    {ids[a]} --> {ids[b]}" for a, b in sorted(grouped) if a in ids and b in ids]
    out.append("  end")
    return out


def _map_diagram(resource_map: ResourceMap) -> str:
    out = ["flowchart LR", *(_dependencies(resource_map) if resource_map.imports else [])]
    steps = resource_map.architecture.main_workflow
    if steps:
        out.append("  subgraph workflow [Main workflow]")
        for index, step in enumerate(steps):
            out.append(f"    s{index}[{_label(f'{step.order}. {step.description}')}]")
        out += [f"    s{index} --> s{index + 1}" for index in range(len(steps) - 1)]
        out.append("  end")
    return _lines(out)


def _diagnosis_diagram(report: DiagnosisReport) -> str:
    out = ["flowchart LR"]
    files: dict[str, str] = {}
    for index, area in enumerate(report.areas):
        files[area.path] = f"a{index}"
        state = " (not reviewed)" if area.error else ""
        out.append(f"  a{index}[{_label(area.path + state)}]")
    for number, finding in enumerate(report.findings[:_MAX_FINDINGS], start=1):
        path = finding.refs[0].path
        if path not in files:
            files[path] = f"p{number}"
            out.append(f"  p{number}[{_label(path)}]")
        label = _label(f"F{number} {finding.severity}: {finding.title}")
        out.append(f"  {files[path]} --> f{number}([{label}]):::{finding.severity}")
    out += [f"  classDef {name} {style}" for name, style in _SEVERITY_STYLES.items()]
    return _lines(out)


def render_diagram(report: ResourceMap | DiagnosisReport) -> str:
    if isinstance(report, ResourceMap):
        return _map_diagram(report)
    return _diagnosis_diagram(report)
