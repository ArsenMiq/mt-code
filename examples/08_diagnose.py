"""Review the riskiest code in a repository and list likely problems with citations.

Files with entry points, sensitive calls, or hard-coded credentials are reviewed
first. The selection is made locally: --dry-run prints it and uses no model.

    python examples/08_diagnose.py --dry-run
    python examples/08_diagnose.py --root /path/to/repo --max-areas 5

Set LLM_MODEL and a key (OPENAI_API_KEY, ANTHROPIC_API_KEY, or LLM_API_KEY), or
pass --model. The script exits with status 1 if no area could be reviewed.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from mt_code import CodeAccessError, CodebaseService, build_chat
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
    parser.add_argument("--max-areas", type=int, default=12, help="files to review")
    parser.add_argument("--dry-run", action="store_true", help="only show what would be reviewed")
    parser.add_argument("--yes", action="store_true", help="send source without asking")
    parser.add_argument("--verbose", action="store_true", help="show indexing and model logs")
    args = parser.parse_args()
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    configure_logging("INFO" if args.verbose else "WARNING")

    try:
        model = None if args.dry_run else build_chat(args.model)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    with CodebaseService(root, model) as service:
        areas = service.diagnosis_areas(args.max_areas)
        tokens = sum(area.tokens for area in areas)
        print(f"{len(areas)} areas to review (about {tokens:,} tokens):")
        for area in areas:
            print(f"  {area.path}: {'; '.join(area.reasons)}")
        if model is None:
            return
        if not args.yes and not confirm(f"Send this code from {root} to {model.model_id}?"):
            raise SystemExit("Cancelled; nothing was sent. Pass --yes to skip this question.")
        try:
            report = asyncio.run(service.diagnose(areas))
        except (CodeAccessError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc
        report_path = service.diagnosis_path

    print(f"\n{len(report.findings)} findings:")
    for finding in report.findings:
        print(f"\n[{finding.severity}] {finding.title} (confidence {finding.confidence:.2f})")
        print(f"  {', '.join(ref.label() for ref in finding.refs)}")
        print(f"  {finding.description}")
        if finding.recommendation:
            print(f"  fix: {finding.recommendation}")
    for reviewed in report.areas:
        if reviewed.error:
            print(f"\nnot reviewed: {reviewed.path}: {reviewed.error}")
    print(f"\nfull report: {report_path}")

    if report.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
