"""Index a repository and print its resource map.

No model is used unless you pass --summarize, which sends source code to the
chat model to write the summaries.

    python examples/01_seed_map.py
    python examples/01_seed_map.py --root /path/to/repo
    python examples/01_seed_map.py --root /path/to/repo --summarize --model openai:gpt-4o-mini
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from mt_code.codebase import CodebaseService, CodebaseSettings
from mt_code.llm import build_chat
from mt_code.logging import configure as configure_logging

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"


def confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--root", type=Path, help="repository to index (default: bundled sample)")
    parser.add_argument("--summarize", action="store_true", help="write summaries with a model")
    parser.add_argument("--model", help="provider:name (default: LLM_MODEL)")
    parser.add_argument("--yes", action="store_true", help="send source without asking")
    parser.add_argument("--verbose", action="store_true", help="show indexing and model logs")
    args = parser.parse_args()
    if args.model and not args.summarize:
        parser.error("--model only applies with --summarize")
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    configure_logging("INFO" if args.verbose else "WARNING")

    model = None
    settings = CodebaseSettings.from_env()
    if args.summarize:
        try:
            model = build_chat(args.model)
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc
        if not args.yes and not confirm(f"Send source code from {root} to {model.model_id}?"):
            raise SystemExit("Cancelled; nothing was sent. Pass --yes to skip this question.")
        settings = settings.with_overrides({"seed_llm_enabled": True})

    with CodebaseService(root, model, settings) as service:
        resource_map = asyncio.run(service.seed())
        map_path = service.markdown_path

    brief = resource_map.brief
    coverage = resource_map.coverage
    print(f"{root.name}: {brief.purpose or '(no purpose found in docs)'}")
    if brief.run_commands:
        print("run:", "; ".join(brief.run_commands))
    print(f"snapshot {resource_map.snapshot.id} · {coverage.files_total} files")
    print(
        f"summaries: {coverage.files_summarized} from the model, {coverage.files_cached} cached, "
        f"{coverage.files_fallback} deterministic, {coverage.files_failed} failed"
    )
    print("entry points:")
    for entry in resource_map.entrypoints:
        print(f"  {entry.kind:16} {entry.name}  {entry.ref.label()}")
    print(f"map: {map_path}")

    if coverage.files_failed:
        raise SystemExit("Some model summaries failed; rerun with --verbose to see why.")


if __name__ == "__main__":
    main()
