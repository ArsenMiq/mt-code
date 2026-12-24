"""Describe a whole repository with a chat model: architecture, workflow, and files.

Shows how much would be sent, asks, then builds the full resource map. Results
are cached, so running it again only sends files that changed.

    python examples/07_analyze.py --model openai:gpt-4o-mini
    python examples/07_analyze.py --root /path/to/repo --max-files 40

Set LLM_MODEL and a key (OPENAI_API_KEY, ANTHROPIC_API_KEY, or LLM_API_KEY), or
pass --model. The script exits with status 1 if the model gives no architecture.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from mt_code import CodeAccessError, CodebaseService, CodebaseSettings, build_chat
from mt_code.logging import configure as configure_logging

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"


def confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--root", type=Path, help="repository to read (default: bundled sample)")
    parser.add_argument("--model", help="provider:name (default: LLM_MODEL)")
    parser.add_argument("--max-files", type=int, default=150, help="files the model summarizes")
    parser.add_argument("--yes", action="store_true", help="send source without asking")
    parser.add_argument("--verbose", action="store_true", help="show indexing and model logs")
    args = parser.parse_args()
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    configure_logging("INFO" if args.verbose else "WARNING")

    try:
        model = build_chat(args.model)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    # Off by default in the library, so that seeding never calls a model by surprise.
    settings = CodebaseSettings.from_env().with_overrides(
        {"seed_llm_enabled": True, "max_seed_files": args.max_files}
    )

    with CodebaseService(root, model, settings) as service:
        estimate = service.estimate_seed()
        print(
            f"{estimate.files} files to send (about {estimate.tokens:,} tokens), "
            f"{estimate.cached} cached, {estimate.skipped} over budget"
        )
        if not args.yes and not confirm(f"Send source code from {root} to {model.model_id}?"):
            raise SystemExit("Cancelled; nothing was sent. Pass --yes to skip this question.")
        try:
            resource_map = asyncio.run(service.seed())
        except (CodeAccessError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc
        map_path = service.markdown_path

    architecture = resource_map.architecture
    print(f"\n{resource_map.brief.purpose}\n\n{architecture.overview}")
    if architecture.components:
        print("\ncomponents:")
        for component in architecture.components:
            print(f"  {component.name}: {component.responsibility}")
    if architecture.main_workflow:
        print("\nmain workflow:")
        for step in architecture.main_workflow:
            print(f"  {step.order}. {step.description}")
    notes = [summary for summary in resource_map.files if summary.security_note]
    if notes:
        print("\nsecurity notes:")
        for summary in notes:
            print(f"  {summary.path}: {summary.security_note}")
    print(f"\nfull map: {map_path}")

    if architecture.is_fallback:
        raise SystemExit("The model gave no usable architecture; rerun with --verbose to see why.")


if __name__ == "__main__":
    main()
