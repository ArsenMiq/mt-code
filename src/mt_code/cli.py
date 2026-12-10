"""``mt-code code …`` — read-only codebase intelligence.

mt-code code seed PATH                build or refresh the resource map
mt-code code refresh PATH             re-index changes, mark stale summaries
mt-code code watch PATH               refresh on every change
mt-code code read PATH FILE …         read lines / symbol / outline / scoped context
mt-code code search PATH PATTERN      regex search
mt-code code symbols PATH NAME        find definitions
mt-code code refs PATH SYMBOL         references, callers, or callees
mt-code code map PATH                 ranked repo map, optionally focused
mt-code code ask PATH -r REF Q        analyse code segments with the model
mt-code code summarize PATH FILE…     summarize files the seed skipped
mt-code code events PATH              change / seed / analysis log
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import typer
from pydantic import BaseModel
from rich.console import Console

from mt_code.codebase import CodeAccessError, CodebaseService, CodebaseSettings
from mt_code.codebase.analysis.invoke import model_id
from mt_code.codebase.models import ChangeSet
from mt_code.llm import Chat, build_chat, llm_configured
from mt_code.logging import configure as configure_logging

app = typer.Typer(add_completion=False, help="Read-only code analysis")
code_app = typer.Typer(help="Codebase intelligence: seed, read, analyse, and monitor source code")
app.add_typer(code_app, name="code")
console = Console()

_MODEL_HELP = "chat model as provider:model (e.g. openai:gpt-4o-mini); default from env"
_ROOT_ARG = typer.Argument(..., help="codebase root directory", exists=True, file_okay=False)


def _model(spec: str | None) -> Chat | None:
    if spec or llm_configured():
        return build_chat(spec)
    return None


def _service(root: Path, model_spec: str | None = None, **overrides: Any) -> CodebaseService:
    configure_logging()
    settings = CodebaseSettings.from_env().with_overrides(
        {k: v for k, v in overrides.items() if v is not None}
    )
    return CodebaseService(root, _model(model_spec), settings)


def _confirm_remote(service: CodebaseService, yes: bool) -> None:
    if yes or service.model is None:
        return
    typer.confirm(
        f"Send source code from {service.source.root} to {model_id(service.model)}?",
        abort=True,
    )


def _run[T](service: CodebaseService, action: Callable[[], T]) -> T:
    try:
        return action()
    except CodeAccessError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    finally:
        service.close()


def _emit(value: Any, as_json: bool) -> bool:
    if not as_json:
        return False
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    elif isinstance(value, list):
        value = [v.model_dump(mode="json") if isinstance(v, BaseModel) else v for v in value]
    console.print_json(json.dumps(value, default=str))
    return True


def _print_code(header: str, text: str, truncated: bool = False) -> None:
    console.print(f"[bold cyan]{header}[/bold cyan]")
    console.print(text, markup=False, highlight=False)
    if truncated:
        console.print("[yellow]… truncated; narrow the range[/yellow]")


@code_app.command("seed")
def seed(
    root: Path = _ROOT_ARG,
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    force: bool = typer.Option(False, help="ignore cached summaries"),
    out: Path = typer.Option(None, help="also copy the Markdown resource map here"),
    max_files: int = typer.Option(None, help="max files summarized by the model"),
    yes: bool = typer.Option(False, "--yes", "-y", help="do not ask before sending code"),
) -> None:
    """Index the codebase and build its resource map (README/docs first)."""
    service = _service(root, model, max_seed_files=max_files)
    _confirm_remote(service, yes)

    def action() -> None:
        resource_map = asyncio.run(service.seed(force=force))
        cov = resource_map.coverage
        console.print(
            f"[green]Seeded[/green] {root} · snapshot {resource_map.snapshot.id} · "
            f"{cov.files_summarized} summarized, {cov.files_cached} cached, "
            f"{cov.files_fallback} deterministic, {cov.files_skipped_budget} skipped, "
            f"{cov.files_failed} failed · {cov.llm_calls} model calls"
        )
        console.print(f"Resource map: {service.markdown_path}")
        if out:
            shutil.copyfile(service.markdown_path, out)
            console.print(f"[green]Copied to {out}[/green]")

    _run(service, action)


@code_app.command("refresh")
def refresh(
    root: Path = _ROOT_ARG,
    resummarize: bool = typer.Option(True, help="re-run the seed for stale summaries"),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Re-index changed files and mark dependent summaries stale."""
    service = _service(root, model)
    if resummarize:
        _confirm_remote(service, yes)

    def action() -> None:
        changes = asyncio.run(service.refresh(resummarize=resummarize))
        if _emit(changes, as_json):
            return
        if changes.is_empty:
            console.print("No changes.")
            return
        console.print(_describe_changes(changes), markup=False)

    _run(service, action)


def _describe_changes(changes: ChangeSet) -> str:
    parts = [
        f"{sign}{len(paths)} {', '.join(paths)}".rstrip()
        for sign, paths in (("+", changes.added), ("~", changes.modified), ("-", changes.deleted))
        if paths
    ]
    stale = ", ".join(changes.stale_summaries) or "none"
    return f"{changes.from_snapshot} → {changes.to_snapshot}: {'; '.join(parts)}; stale: {stale}"


@code_app.command("watch")
def watch(
    root: Path = _ROOT_ARG,
    debounce_ms: int = typer.Option(1500, help="wait for changes to settle"),
    resummarize: bool = typer.Option(True, help="re-run the seed on change"),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Refresh whenever files change (Ctrl+C to stop)."""
    service = _service(root, model)
    if resummarize:
        _confirm_remote(service, yes)

    async def loop() -> None:
        await service.refresh(resummarize=resummarize)
        console.print(f"Watching {root} …")
        async for changes in service.watch(debounce_ms=debounce_ms, resummarize=resummarize):
            console.print(_describe_changes(changes), markup=False)

    try:
        _run(service, lambda: asyncio.run(loop()))
    except KeyboardInterrupt:
        console.print("Stopped.")


def _parse_range(value: str) -> tuple[int, int]:
    start, _, end = value.partition(":")
    try:
        return int(start), int(end or start)
    except ValueError as exc:
        raise typer.BadParameter(f"expected START:END, got {value!r}") from exc


@code_app.command("read")
def read(
    root: Path = _ROOT_ARG,
    file: str = typer.Argument(None, help="repository-relative file path"),
    lines: str = typer.Option(None, "--lines", help="START:END (1-based, inclusive)"),
    until: int = typer.Option(None, "--until", help="read from line 1 to this line"),
    from_line: int = typer.Option(None, "--from", help="read from this line to the end"),
    symbol: str = typer.Option(None, "--symbol", help="Name, Class.method, or path::Name"),
    context: str = typer.Option(None, "--context", help="comma-separated lines to show in scope"),
    pad: int = typer.Option(3, help="lines of padding for --context"),
    outline: bool = typer.Option(False, "--outline", help="signatures only"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Read code: a whole file, a range, a symbol, an outline, or scoped context."""
    service = _service(root)

    def action() -> None:
        if symbol:
            lookup = service.read_symbol(symbol, file)
            if _emit(lookup, as_json):
                return
            if lookup.result is None:
                console.print(f"[yellow]{len(lookup.matches)} matches for {symbol}:[/yellow]")
                for match in lookup.matches:
                    console.print(f"  {match.qualified_name}  {match.ref.label()}", markup=False)
                return
            _print_code(lookup.result.ref.label(), lookup.result.text, lookup.result.truncated)
            return
        if not file:
            raise typer.BadParameter("FILE is required unless --symbol is given")
        if outline:
            result = service.outline(file)
        elif context:
            result = service.context_view(
                file, [int(n) for n in context.split(",") if n.strip()], pad
            )
        elif lines:
            result = service.read_lines(file, *_parse_range(lines))
        elif until is not None:
            result = service.read_until(file, until)
        elif from_line is not None:
            result = service.read_from(file, from_line)
        else:
            result = service.read_file(file)
        if not _emit(result, as_json):
            _print_code(result.ref.label(), result.text, result.truncated)

    _run(service, action)


@code_app.command("search")
def search(
    root: Path = _ROOT_ARG,
    pattern: str = typer.Argument(..., help="regular expression"),
    glob: str = typer.Option(None, help="path glob, e.g. 'src/**/*.py'"),
    ignore_case: bool = typer.Option(False, "--ignore-case", "-i"),
    max_hits: int = typer.Option(None),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Regex search across eligible files."""
    service = _service(root)

    def action() -> None:
        hits = service.search_text(pattern, glob=glob, max_hits=max_hits, ignore_case=ignore_case)
        if not _emit(hits, as_json):
            for hit in hits:
                console.print(f"{hit.ref.label()}: {hit.text.strip()}", markup=False)

    _run(service, action)


@code_app.command("symbols")
def symbols(
    root: Path = _ROOT_ARG,
    name: str = typer.Argument(..., help="Name, Class.method, or path::Name"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Find definitions by name."""
    service = _service(root)

    def action() -> None:
        found = service.find_symbol(name)
        if not _emit(found, as_json):
            for symbol in found:
                console.print(
                    f"{symbol.kind:8} {symbol.qualified_name}  {symbol.ref.label()}", markup=False
                )

    _run(service, action)


@code_app.command("refs")
def refs(
    root: Path = _ROOT_ARG,
    symbol: str = typer.Argument(..., help="Name, Class.method, or path::Name"),
    callees: bool = typer.Option(False, "--callees", help="what the symbol calls instead"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Where a symbol is used (callers), or what it calls (--callees)."""
    service = _service(root)

    def action() -> None:
        edges = service.callees(symbol) if callees else service.find_references(symbol)
        if _emit(edges, as_json):
            return
        for edge in edges:
            where = edge.target.label() if callees and edge.target else edge.ref.label()
            name = edge.callee if callees else (edge.caller or "<module>")
            console.print(f"{edge.confidence:10} {name}  {where}", markup=False)

    _run(service, action)


@code_app.command("map")
def repo_map(
    root: Path = _ROOT_ARG,
    focus: list[str] = typer.Option([], "--focus", help="focus term (repeatable)"),
    focus_path: list[str] = typer.Option([], "--focus-path", help="focus file (repeatable)"),
    tokens: int = typer.Option(1024, help="token budget"),
) -> None:
    """Ranked outline of the repository within a token budget."""
    service = _service(root)
    _run(
        service,
        lambda: console.print(
            service.repo_map(focus, focus_path, tokens), markup=False, highlight=False
        ),
    )


@code_app.command("ask")
def ask(
    root: Path = _ROOT_ARG,
    question: str = typer.Argument(...),
    ref: list[str] = typer.Option(
        ..., "--ref", "-r", help="path, path#L10-L40, path:10-40, or path::Symbol (repeatable)"
    ),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Answer a question about specific code; every claim cites lines."""
    service = _service(root, model)
    _confirm_remote(service, yes)

    def action() -> None:
        analysis = asyncio.run(service.analyse(list(ref), question))
        if _emit(analysis, as_json):
            return
        console.print(analysis.answer, markup=False)
        for claim in analysis.claims:
            labels = ", ".join(r.label() for r in claim.refs)
            console.print(f"  • {claim.statement} [dim]({labels})[/dim]")
        if analysis.follow_up_refs:
            console.print(
                "Read next: " + ", ".join(r.label() for r in analysis.follow_up_refs),
                markup=False,
            )
        console.print(
            f"[dim]confidence {analysis.confidence:.2f} · {analysis.provenance.model}[/dim]"
        )

    _run(service, action)


@code_app.command("summarize")
def summarize(
    root: Path = _ROOT_ARG,
    files: list[str] = typer.Argument(..., help="repository-relative source files"),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Summarize specific files now (e.g. ones the seed skipped for budget)."""
    service = _service(root, model)
    _confirm_remote(service, yes)

    def action() -> None:
        for summary in asyncio.run(service.summarize(files)):
            console.print(f"[bold]{summary.path}[/bold] `{summary.role}` — {summary.description}")

    _run(service, action)


@code_app.command("events")
def events(
    root: Path = _ROOT_ARG,
    limit: int = typer.Option(50),
) -> None:
    """Show the seed / refresh / analysis log."""
    service = _service(root)

    def action() -> None:
        for event in service.events(limit=limit):
            payload = json.dumps(event["payload"], default=str)
            console.print(f"{event['created_at']} {event['type']:9} {payload[:200]}", markup=False)

    _run(service, action)


@code_app.command("features")
def features(root: Path = _ROOT_ARG) -> None:
    """Compact feature map (languages, entry points, roles, coverage)."""
    service = _service(root)
    _run(service, lambda: console.print_json(json.dumps(service.features(), default=str)))
