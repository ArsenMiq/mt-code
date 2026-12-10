"""Markdown rendering of a ``ResourceMap``."""

from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath

from mt_code.codebase.models import CodeRef, FileSummary, ResourceMap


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
            return ["  - _not summarized (budget); use `monat code summarize` or `read`_"]
        out = [f"  - {_one_line(summary.description)}"]
        if summary.developer_note:
            out.append(f"  - Note: {_one_line(summary.developer_note)}")
        if summary.security_note:
            out.append(f"  - Security: {_one_line(summary.security_note)}")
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


def render_markdown(resource_map: ResourceMap, title: str) -> str:
    brief = resource_map.brief
    arch = resource_map.architecture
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
        + f" · model `{arch.provenance.model}`",
        "",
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
    out += ["", "## Architecture", "", arch.overview or "_No overview._", ""]
    if arch.components:
        out += ["### Components", "", "| Component | Responsibility | Paths |", "|---|---|---|"]
        for component in arch.components:
            paths = ", ".join(f"`{p}`" for p in component.paths)
            out.append(f"| {component.name} | {_one_line(component.responsibility)} | {paths} |")
        out.append("")
    if arch.main_workflow:
        out += ["### Main workflow", ""]
        for step in arch.main_workflow:
            refs = " ".join(_link(ref) for ref in step.refs)
            out.append(f"{step.order}. {_one_line(step.description)} {refs}".rstrip())
        out.append("")
    if resource_map.entrypoints:
        out += ["### Entry points", ""]
        for entry in resource_map.entrypoints[:40]:
            detail = f" — {entry.detail}" if entry.detail else ""
            out.append(f"- `{entry.kind}` {_link(entry.ref)}{detail}")
        if len(resource_map.entrypoints) > 40:
            out.append(f"- … {len(resource_map.entrypoints) - 40} more")
        out.append("")
    for heading, items in (
        ("External integrations", arch.external_integrations),
        ("Trust boundaries", arch.trust_boundaries),
        ("Open questions", arch.open_questions),
    ):
        if items:
            out += [f"### {heading}", "", *(f"- {_one_line(item)}" for item in items), ""]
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
