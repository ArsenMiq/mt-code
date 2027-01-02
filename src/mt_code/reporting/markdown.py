"""Markdown for both reports.

With a narrative, the model's text and section order frame the facts; every
citation, finding, and count is still printed by this code. Without one, the
layout is fixed.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from mt_code.codebase.models import (
    SEVERITIES,
    CodeRef,
    DiagnosisReport,
    FileSummary,
    Finding,
    Narrative,
    ResourceMap,
)


def _link(ref: CodeRef) -> str:
    label = ref.symbol or ref.label()
    return f"[`{label}`]({ref.path}#L{ref.start_line}-L{ref.end_line})"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _tree(resource_map: ResourceMap) -> list[str]:
    files = {f.path: f for f in resource_map.files}
    directories = {d.path: d for d in resource_map.directories}
    all_paths = sorted(set(files) | set(resource_map.skipped))
    children: dict[str, set[str]] = defaultdict(set)
    for path in all_paths:
        parts = PurePosixPath(path).parts
        for depth in range(len(parts)):
            parent = "/".join(parts[:depth])
            node = "/".join(parts[: depth + 1])
            children[parent].add(node)

    lines: list[str] = []

    def describe(summary: FileSummary | None, path: str) -> list[str]:
        if summary is None:
            return ["  - _not summarized (budget); use `mt-code summarize` or `read`_"]
        out = [f"  - {_one_line(summary.description)}"]
        if summary.developer_note:
            out.append(f"  - Note: {_one_line(summary.developer_note)}")
        if summary.security_note:
            out.append(f"  - Security: {_one_line(summary.security_note)}")
        if summary.entities:
            names = ", ".join(f"`{_one_line(e.name)}`" for e in summary.entities[:12])
            out.append(f"  - Defines: {names}")
        out.extend(
            f"  - {_one_line(fact.statement)} {' '.join(_link(r) for r in fact.refs[:2])}"
            for fact in summary.facts[:5]
        )
        return out

    def walk(node: str, depth: int) -> None:
        for child in sorted(
            children.get(node, ()), key=lambda c: (c not in directories and c in files, c)
        ):
            indent = "  " * depth
            name = PurePosixPath(child).name
            if child in children:
                directory = directories.get(child)
                text = f" — {_one_line(directory.description)}" if directory else ""
                lines.append(f"{indent}- **{name}/**{text}")
                walk(child, depth + 1)
            else:
                summary = files.get(child)
                role = f" `{summary.role}`" if summary else ""
                lines.append(f"{indent}- `{name}`{role}")
                lines.extend(f"{indent}{line}" for line in describe(summary, child))

    walk("", 0)
    return lines


def _prose(text: str) -> str:
    """Model text, unable to add headings, HTML, links, or images that load on view.

    The model reads untrusted repository content, which could ask it for any of those.
    """
    text = text.replace("<", "&lt;").replace("![", "[").replace("](", "] (")
    return re.sub(r"(?m)^[ \t]*#+[ \t]*", "", text).strip()


def _heading(text: str) -> str:
    return _one_line(_prose(text))


def _brief(resource_map: ResourceMap) -> list[str]:
    brief = resource_map.brief
    out: list[str] = [
        "## Project brief",
        "",
        brief.purpose or "_No description found in the README or docs._",
        "",
    ]
    if brief.frameworks:
        out.append(f"- Frameworks: {', '.join(brief.frameworks)}")
    if brief.external_services:
        out.append(f"- External services: {', '.join(brief.external_services)}")
    if brief.claimed_components:
        out.append(f"- Components named in docs: {', '.join(brief.claimed_components)}")
    if brief.run_commands:
        out.append("- Run commands: " + ", ".join(f"`{c}`" for c in brief.run_commands))
    if brief.sources:
        out.append(f"- Sources: {', '.join(brief.sources)}")
    return [*out, ""]


def map_blocks(resource_map: ResourceMap) -> dict[str, list[str]]:
    """The architecture's fact blocks that have content, keyed by the names a narrative uses."""
    arch = resource_map.architecture
    blocks: dict[str, list[str]] = {}
    if arch.components:
        out = ["### Components", "", "| Component | Responsibility | Paths |", "|---|---|---|"]
        for component in arch.components:
            paths = ", ".join(f"`{p}`" for p in component.paths)
            out.append(f"| {component.name} | {_one_line(component.responsibility)} | {paths} |")
        blocks["components"] = [*out, ""]
    if arch.main_workflow:
        out = ["### Main workflow", ""]
        for step in arch.main_workflow:
            refs = " ".join(_link(ref) for ref in step.refs)
            out.append(f"{step.order}. {_one_line(step.description)} {refs}".rstrip())
        blocks["workflow"] = [*out, ""]
    if resource_map.entrypoints:
        out = ["### Entry points", ""]
        for entry in resource_map.entrypoints[:40]:
            detail = f" — {entry.detail}" if entry.detail else ""
            out.append(f"- `{entry.kind}` {_link(entry.ref)}{detail}")
        if len(resource_map.entrypoints) > 40:
            out.append(f"- … {len(resource_map.entrypoints) - 40} more")
        blocks["entrypoints"] = [*out, ""]
    # Boundaries with refs replace the plain list when the model cited code for them.
    boundaries = [
        f"{_one_line(b.description)} {' '.join(_link(r) for r in b.refs)}".rstrip()
        for b in arch.boundaries
    ] or arch.trust_boundaries
    assets = [
        f"**{_one_line(a.name)}** — {_one_line(a.description)} "
        f"{' '.join(_link(r) for r in a.refs)}".rstrip()
        for a in arch.data_assets
    ]
    for key, heading, items in (
        ("integrations", "External integrations", arch.external_integrations),
        ("trust_boundaries", "Trust boundaries", boundaries),
        ("data_assets", "Data assets", assets),
        ("open_questions", "Open questions", arch.open_questions),
    ):
        if items:
            blocks[key] = [f"### {heading}", "", *(f"- {_one_line(i)}" for i in items), ""]
    return blocks


def _aspects(resource_map: ResourceMap) -> list[str]:
    if not resource_map.aspects:
        return []
    out = ["## Aspects", ""]
    for aspect in resource_map.aspects:
        out += [f"### {_heading(aspect.name)}", "", f"_{_one_line(aspect.definition)}_", ""]
        out += [
            f"- {_one_line(item.statement)} {' '.join(_link(r) for r in item.refs)}".rstrip()
            for item in aspect.items
        ]
        out.append("")
    return out


def _map_sections(resource_map: ResourceMap) -> list[str]:
    arch = resource_map.architecture
    blocks = map_blocks(resource_map)
    narrative = resource_map.narrative
    if narrative is None:
        fixed = [
            *_brief(resource_map),
            "## Architecture",
            "",
            arch.overview or "_No overview._",
            "",
        ]
        return [*fixed, *(line for block in blocks.values() for line in block)]
    out = ["## Summary", "", _prose(narrative.summary), "", *_brief(resource_map)]
    for section in narrative.sections:
        out += [f"## {_heading(section.title)}", ""]
        if section.text:
            out += [_prose(section.text), ""]
        for item in section.items:
            out += blocks.pop(item, [])
    # Anything the narrative predates is still printed.
    return [*out, *(line for block in blocks.values() for line in block)]


def render_markdown(resource_map: ResourceMap, title: str) -> str:
    cov = resource_map.coverage
    out: list[str] = [
        f"# Resource map — {title}",
        "",
        f"Snapshot `{resource_map.snapshot.id}`"
        + (
            f" (git `{resource_map.snapshot.git_head[:12]}`)"
            if resource_map.snapshot.git_head
            else ""
        )
        + f" · {resource_map.snapshot.file_count} files"
        + f" · model `{resource_map.architecture.provenance.model}`",
        "",
        *_map_sections(resource_map),
        *_aspects(resource_map),
    ]
    out += [
        "## Coverage",
        "",
        f"{cov.files_eligible}/{cov.files_total} files eligible · "
        f"{cov.files_summarized} summarized now · {cov.files_cached} from cache · "
        f"{cov.files_fallback} deterministic · {cov.files_skipped_budget} skipped (budget) · "
        f"{cov.files_failed} failed · {cov.invalid_refs} invalid refs dropped · "
        f"{cov.llm_calls} model calls",
        "",
        "## Files",
        "",
        *_tree(resource_map),
        "",
    ]
    return "\n".join(out)


def severity_counts(report: DiagnosisReport) -> str:
    counts: Counter[str] = Counter(f.severity for f in report.findings)
    return ", ".join(f"{counts[s]} {s}" for s in SEVERITIES if counts[s]) or "no findings"


def _finding(number: int, item: Finding) -> list[str]:
    out = [
        f"### {number}. {' '.join(item.title.split())}",
        "",
        f"**{item.severity}** · {item.category} · confidence {item.confidence:.2f}",
        "",
        item.description.replace("![", "["),
        "",
        *(f"- `{ref.label()}`" for ref in item.refs),
        "",
    ]
    if item.recommendation:
        out += [f"**Fix:** {item.recommendation.replace('![', '[')}", ""]
    return out


def _finding_sections(report: DiagnosisReport, narrative: Narrative) -> list[str]:
    numbered = {f"F{number}": (number, item) for number, item in enumerate(report.findings, 1)}
    out = ["## Summary", "", _prose(narrative.summary), ""]
    for section in narrative.sections:
        out += [f"## {_heading(section.title)}", ""]
        if section.text:
            out += [_prose(section.text), ""]
        for key in section.items:
            if key in numbered:
                out += _finding(*numbered.pop(key))
    # A finding is never left out, whatever the narrative says.
    for number, item in numbered.values():
        out += _finding(number, item)
    return out


def render_diagnosis(report: DiagnosisReport, title: str) -> str:
    failed = [area for area in report.areas if area.error]
    out = [
        f"# Diagnosis — {title}",
        "",
        f"Snapshot `{report.snapshot.id}` · model `{report.model}` · "
        f"{len(report.areas) - len(failed)} of {len(report.areas)} areas reviewed · "
        f"{severity_counts(report)}",
        "",
        "Findings come from a model reading selected code. Each one cites real lines, but "
        "check it before acting. Code outside the areas listed below was not reviewed.",
        "",
    ]
    if report.narrative is not None:
        out += _finding_sections(report, report.narrative)
    else:
        if report.purpose:
            out += ["## Project", "", report.purpose, ""]
        if report.overview and report.overview != report.purpose:
            out += [report.overview, ""]
        out += ["## Findings", ""]
        if not report.findings:
            out += [
                "_Nothing was reviewed._" if report.failed else "_None in the reviewed code._",
                "",
            ]
        for number, item in enumerate(report.findings, start=1):
            out += _finding(number, item)
    out += ["## Areas", ""]
    for area in report.areas:
        reasons = " ".join("; ".join(area.reasons).split())
        state = f" — **not reviewed**: {area.error}" if area.error else ""
        out.append(f"- `{area.path}` ({reasons}){state}")
    if report.uncited_findings:
        out += ["", f"{report.uncited_findings} findings were dropped for not citing shown code."]
    return "\n".join(out) + "\n"
