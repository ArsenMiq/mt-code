"""``mt-code`` — read-only analysis of a local repository.

With a model:
  mt-code analyze PATH                summaries, architecture, and entry points
  mt-code diagnose PATH               likely problems, each citing code
  mt-code ask PATH QUESTION           cited answer; finds the code itself
  mt-code summarize PATH FILE…        summarize specific files

Offline:
  mt-code map|search|symbols|refs|read|features|events PATH …

Either:
  mt-code refresh PATH                re-index changes, update the resource map
  mt-code watch PATH                  refresh on every change

``mt-code code COMMAND`` is the older spelling of every command and still works.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any

import typer
from pydantic import BaseModel
from rich.console import Console
from rich.markup import escape

from mt_code.codebase import CodeAccessError, CodebaseService, CodebaseSettings
from mt_code.codebase.analysis.invoke import model_id
from mt_code.codebase.models import ChangeSet, DiagnosisReport, ResourceMap
from mt_code.llm import Chat, HumanMessage, build_chat, describe_llm_error, llm_configured
from mt_code.llm.prompts import DEFAULT_PROMPTS, PromptSource
from mt_code.logging import configure as configure_logging
from mt_code.reporting import FORMATS, Format, render, severity_counts

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Analyze, diagnose, and question a repository without modifying it.",
)
code_app = typer.Typer(help="Older spelling of the commands above", no_args_is_help=True)
app.add_typer(code_app, name="code", hidden=True)
console = Console()
errors = Console(stderr=True)

_MODEL_HELP = "provider:name, such as openai:MODEL or anthropic:MODEL; default from env"
_OFFLINE_HELP = "do not use a model, even if one is configured"
_YES_HELP = "do not ask before sending code to the model"
_ROOT_ARG = typer.Argument(..., help="repository directory", exists=True, file_okay=False)
_FORMAT_HELP = "md, json, or mermaid: print the report, or choose what --out writes"
_OUT_HELP = "also write the report here (Markdown unless --format says otherwise)"


def _command(name: str, *, hidden: bool = False) -> Callable[[Callable[..., None]], Any]:
    """Register a command both as ``mt-code NAME`` and ``mt-code code NAME``."""

    def register(fn: Callable[..., None]) -> Callable[..., None]:
        app.command(name, hidden=hidden)(fn)
        code_app.command(name)(fn)
        return fn

    return register


def _print_version(value: bool) -> None:
    if value:
        console.print(f"mt-code {package_version('mt-code')}", highlight=False)
        raise typer.Exit


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="show progress logs"),
    _version: bool = typer.Option(
        False, "--version", callback=_print_version, is_eager=True, help="show the version"
    ),
) -> None:
    # Commands report their own failures, so warnings are detail for --verbose.
    configure_logging("INFO" if verbose else "ERROR")


def _fail(message: object) -> typer.Exit:
    errors.print(f"[red]{escape(str(message))}[/red]")
    return typer.Exit(code=1)


def _model(spec: str | None) -> Chat | None:
    if spec or llm_configured():
        return build_chat(spec)
    return None


@dataclass(frozen=True)
class CliHost:
    """What an application that mounts ``code_app`` supplies to the commands."""

    # Gets the --model value, or None. Returns None when no model is configured.
    build_model: Callable[[str | None], Chat | None] = _model
    settings: Callable[[], CodebaseSettings] = CodebaseSettings.from_env
    prompts: PromptSource = DEFAULT_PROMPTS
    # Completes "This command needs a model. …"
    model_hint: str = "Pass --model openai:MODEL or anthropic:MODEL, or set LLM_MODEL."


_host = CliHost()


def use_host(host: CliHost) -> None:
    """Run the commands with another application's model, settings, and prompts."""
    global _host
    _host = host


def _service(
    root: Path,
    model_spec: str | None = None,
    *,
    use_model: bool = False,
    require_model: bool = False,
    model_map: bool = True,
    **overrides: Any,
) -> CodebaseService:
    """Open ``root``. Only commands that pass ``use_model`` can reach a model.

    ``model_map=False`` keeps any resource map built on the way free of model calls.
    """
    try:
        model = _host.build_model(model_spec) if use_model else None
        if require_model and model is None:
            raise _fail(f"This command needs a model. {_host.model_hint}")
        settings = _host.settings().with_overrides(
            {k: v for k, v in overrides.items() if v is not None}
        )
        settings = settings.with_overrides({"seed_llm_enabled": model is not None and model_map})
        return CodebaseService(root, model, settings, prompts=_host.prompts)
    except typer.Exit:
        raise
    except (RuntimeError, ValueError, OSError) as exc:
        raise _fail(exc) from exc


def _confirm_remote(service: CodebaseService, yes: bool, what: str = "source code") -> None:
    if yes or service.model is None:
        return
    typer.confirm(
        f"Send {what} from {service.source.root} to {model_id(service.model)}?",
        abort=True,
        err=True,
    )


def _confirm_seed(service: CodebaseService, yes: bool, *, force: bool = False) -> None:
    if service.model is None:
        return
    estimate = service.estimate_seed(force=force)
    what = f"docs and {estimate.files} source files (about {estimate.tokens:,} input tokens)"
    if yes:
        errors.print(f"Sending {what} to {model_id(service.model)}.", highlight=False, markup=False)
    _confirm_remote(service, yes, what)
    _check_model(service)


def _check_model(service: CodebaseService) -> None:
    """One tiny call, so a wrong key or address fails here and not once per file."""
    model = service.model
    if model is None:
        return
    timeout = service.settings.llm_timeout_s

    async def ping() -> None:
        call = model.ainvoke([HumanMessage("Reply with the word OK.")])
        await asyncio.wait_for(call, timeout if timeout > 0 else None)

    try:
        asyncio.run(ping())
    except Exception as exc:
        category, detail = describe_llm_error(exc)
        service.close()
        raise _fail(f"The model {model_id(model)} is not usable ({category}): {detail}") from exc


def _run[T](service: CodebaseService, action: Callable[[], T]) -> T:
    try:
        return action()
    except (typer.Exit, typer.Abort, typer.BadParameter):
        raise
    except (CodeAccessError, RuntimeError, OSError) as exc:
        raise _fail(exc) from exc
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
    console.print(f"[bold cyan]{escape(header)}[/bold cyan]", highlight=False, soft_wrap=True)
    console.print(text, markup=False, highlight=False)
    if truncated:
        console.print("[yellow]… truncated; narrow the range[/yellow]")


def _format(value: str | None) -> Format | None:
    if value is None:
        return None
    for known in FORMATS:
        if value.lower() == known:
            return known
    raise typer.BadParameter(f"--format must be one of {', '.join(FORMATS)}, not {value!r}")


def _output(
    service: CodebaseService,
    report: ResourceMap | DiagnosisReport,
    *,
    fmt: Format | None,
    out: Path | None,
    as_json: bool,
) -> bool:
    """Write ``--out`` and print a requested document. True if stdout has one."""
    title = service.source.root.name
    if out:
        out.write_text(render(report, fmt or "md", title), encoding="utf-8")
        errors.print(f"[green]Written to {escape(str(out))}[/green]")
    if _emit(report, as_json):
        return True
    if fmt and not out:
        typer.echo(render(report, fmt, title), nl=False)
        return True
    return False


def _build_map(service: CodebaseService, *, force: bool, yes: bool) -> ResourceMap:
    _confirm_seed(service, yes, force=force)
    with errors.status("Reading the repository…"):
        resource_map = asyncio.run(service.seed(force=force))
    return resource_map


def _print_map(service: CodebaseService, resource_map: ResourceMap) -> None:
    cov, arch = resource_map.coverage, resource_map.architecture
    console.print(
        f"[green]Seeded[/green] {escape(str(service.source.root))} · "
        f"{cov.files_summarized} summarized, {cov.files_cached} cached, "
        f"{cov.files_fallback} deterministic, {cov.files_skipped_budget} skipped, "
        f"{cov.files_failed} failed · {cov.llm_calls} model calls"
    )
    if resource_map.narrative:
        console.print(f"\n{resource_map.narrative.summary}", markup=False)
    else:
        if resource_map.brief.purpose:
            console.print(f"\n{resource_map.brief.purpose}", markup=False)
        if arch.overview:
            console.print(f"\n{arch.overview}", markup=False)
    for heading, items in (
        ("Components", [f"{c.name}: {c.responsibility}" for c in arch.components]),
        ("Entry points", [f"{e.kind} {e.name}" for e in resource_map.entrypoints[:10]]),
        ("Trust boundaries", arch.trust_boundaries),
        ("Open questions", arch.open_questions),
    ):
        if items:
            console.print(f"\n[bold]{heading}[/bold]")
            for item in items:
                console.print(f"  • {item}", markup=False)
    console.print(f"\nFull report: {service.markdown_path}", markup=False, soft_wrap=True)


@_command("analyze")
def analyze(
    root: Path = _ROOT_ARG,
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    offline: bool = typer.Option(False, "--offline", help=_OFFLINE_HELP),
    force: bool = typer.Option(False, "--force", help="ignore cached summaries"),
    out: Path = typer.Option(None, help=_OUT_HELP),
    fmt: str = typer.Option(None, "--format", help=_FORMAT_HELP),
    max_files: int = typer.Option(None, help="max files summarized by the model"),
    yes: bool = typer.Option(False, "--yes", "-y", help=_YES_HELP),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Describe the repository: purpose, architecture, files, and entry points."""
    output = _format(fmt)
    service = _service(
        root, model, use_model=not offline, require_model=not offline, max_seed_files=max_files
    )

    def action() -> None:
        resource_map = _build_map(service, force=force, yes=yes)
        if not _output(service, resource_map, fmt=output, out=out, as_json=as_json):
            _print_map(service, resource_map)
        if service.model is None:
            return
        if resource_map.architecture.is_fallback:
            raise _fail(
                "The model gave no usable architecture summary, so this report is incomplete. "
                "Run again to retry; finished summaries are cached."
            )
        if failed := resource_map.coverage.files_failed:
            errors.print(f"[yellow]Not summarized: {failed} files. Run again to retry.[/yellow]")

    _run(service, action)


@_command("seed", hidden=True)
def seed(
    root: Path = _ROOT_ARG,
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    force: bool = typer.Option(False, help="ignore cached summaries"),
    out: Path = typer.Option(None, help="also copy the Markdown resource map here"),
    max_files: int = typer.Option(None, help="max files summarized by the model"),
    yes: bool = typer.Option(False, "--yes", "-y", help=_YES_HELP),
) -> None:
    """Like analyze, but works offline when no model is configured."""
    service = _service(root, model, use_model=True, max_seed_files=max_files)

    def action() -> None:
        resource_map = _build_map(service, force=force, yes=yes)
        if not _output(service, resource_map, fmt=None, out=out, as_json=False):
            _print_map(service, resource_map)

    _run(service, action)


@_command("diagnose")
def diagnose(
    root: Path = _ROOT_ARG,
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    max_areas: int = typer.Option(None, min=1, help="files to review, riskiest first"),
    out: Path = typer.Option(None, help=_OUT_HELP),
    fmt: str = typer.Option(None, "--format", help=_FORMAT_HELP),
    yes: bool = typer.Option(False, "--yes", "-y", help=_YES_HELP),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Review the riskiest code and report likely problems, each citing lines."""
    output = _format(fmt)
    service = _service(
        root,
        model,
        use_model=True,
        require_model=True,
        model_map=False,
        max_diagnosis_areas=max_areas,
    )

    def action() -> None:
        areas = service.diagnosis_areas()
        if not areas:
            raise CodeAccessError("No source code was found to diagnose")
        tokens = sum(area.tokens for area in areas)
        what = f"code from {len(areas)} areas (about {tokens:,} input tokens)"
        if yes:
            errors.print(f"Sending {what}.", highlight=False)
        _confirm_remote(service, yes, what)
        _check_model(service)
        with errors.status(f"Reviewing {len(areas)} areas…"):
            report = asyncio.run(service.diagnose(areas))
        if not _output(service, report, fmt=output, out=out, as_json=as_json):
            if report.narrative:
                console.print(f"{report.narrative.summary}\n", markup=False)
            for item in report.findings:
                console.print(
                    f"[bold]{item.severity.upper():8}[/bold] {escape(item.title)} "
                    f"[dim]({item.category}, confidence {item.confidence:.2f})[/dim]"
                )
                console.print(
                    f"         {', '.join(r.label() for r in item.refs)}",
                    markup=False,
                    highlight=False,
                )
            reviewed = sum(1 for area in report.areas if not area.error)
            console.print(
                f"\n{severity_counts(report)} · {reviewed}/{len(report.areas)} areas reviewed"
            )
            console.print(f"Full report: {service.diagnosis_path}", markup=False, soft_wrap=True)
        if report.failed:
            raise _fail(f"No area could be reviewed: {report.areas[0].error}")
        if failed := [area for area in report.areas if area.error]:
            errors.print(
                f"[yellow]Not reviewed: {len(failed)} (reasons are in the report).[/yellow]"
            )

    _run(service, action)


@_command("refresh")
def refresh(
    root: Path = _ROOT_ARG,
    resummarize: bool = typer.Option(True, help="re-run the seed for stale summaries"),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    offline: bool = typer.Option(False, "--offline", help=_OFFLINE_HELP),
    yes: bool = typer.Option(False, "--yes", "-y", help=_YES_HELP),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Re-index changed files and mark dependent summaries stale."""
    service = _service(root, model, use_model=resummarize and not offline)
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


@_command("watch")
def watch(
    root: Path = _ROOT_ARG,
    debounce_ms: int = typer.Option(1500, help="wait for changes to settle"),
    resummarize: bool = typer.Option(True, help="re-run the seed on change"),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    offline: bool = typer.Option(False, "--offline", help=_OFFLINE_HELP),
    yes: bool = typer.Option(False, "--yes", "-y", help=_YES_HELP),
) -> None:
    """Refresh whenever files change (Ctrl+C to stop)."""
    service = _service(root, model, use_model=resummarize and not offline)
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


def _parse_lines(value: str) -> list[int]:
    try:
        return [int(n) for n in value.split(",") if n.strip()]
    except ValueError as exc:
        raise typer.BadParameter(f"expected line numbers such as 10,20, got {value!r}") from exc


@_command("read")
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
                console.print(
                    f"[yellow]{len(lookup.matches)} matches for {escape(symbol)}:[/yellow]"
                )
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
            result = service.context_view(file, _parse_lines(context), pad)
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


@_command("search")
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


@_command("symbols")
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


@_command("refs")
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


@_command("map")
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


@_command("ask")
def ask(
    root: Path = _ROOT_ARG,
    question: str = typer.Argument(...),
    ref: list[str] = typer.Option(
        [],
        "--ref",
        "-r",
        help="read only this code: path, path#L10-L40, path:10-40, or path::Symbol (repeatable)",
    ),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Answer a question about the repository, or about the code given with --ref."""
    service = _service(root, model, use_model=True, require_model=True)

    def action() -> None:
        _confirm_remote(service, yes, "the code this question is about")
        with errors.status("Reading the code…"):
            analysis = asyncio.run(
                service.analyse(list(ref), question) if ref else service.ask(question)
            )
        if _emit(analysis, as_json):
            if analysis.is_fallback:
                raise typer.Exit(code=1)
            return
        console.print(analysis.answer, markup=False)
        for claim in analysis.claims:
            labels = ", ".join(r.label() for r in claim.refs)
            console.print(f"  • {escape(claim.statement)} [dim]({escape(labels)})[/dim]")
        if analysis.follow_up_refs:
            console.print(
                "Read next: " + ", ".join(r.label() for r in analysis.follow_up_refs),
                markup=False,
            )
        console.print(
            f"[dim]confidence {analysis.confidence:.2f} · {escape(analysis.provenance.model)}[/dim]"
        )
        if analysis.is_fallback:
            raise typer.Exit(code=1)

    _run(service, action)


@_command("summarize")
def summarize(
    root: Path = _ROOT_ARG,
    files: list[str] = typer.Argument(..., help="repository-relative source files"),
    model: str = typer.Option(None, "--model", help=_MODEL_HELP),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Summarize specific files now (e.g. ones the seed skipped for budget)."""
    service = _service(root, model, use_model=True, require_model=True)
    _confirm_remote(service, yes)

    def action() -> None:
        for summary in asyncio.run(service.summarize(files)):
            console.print(
                f"[bold]{escape(summary.path)}[/bold] `{summary.role}` — {escape(summary.description)}"
            )

    _run(service, action)


@_command("events")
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


@_command("features")
def features(root: Path = _ROOT_ARG) -> None:
    """Compact feature map (languages, entry points, roles, coverage)."""
    service = _service(root)
    _run(service, lambda: console.print_json(json.dumps(service.features(), default=str)))
