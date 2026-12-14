"""Ask a chat model about specific lines of code and get cited claims back.

Only the referenced code is sent as source, not the whole repository. A
reference can be path::Symbol, path#L10-L20, path:10-20, or a path.

    python examples/03_ask.py
    python examples/03_ask.py "What does this return?" --root /path/to/repo --ref src/a.py::Name

Set MT_CODE_LLM_MODEL and OPENAI_API_KEY (or MT_CODE_LLM_API_KEY), or pass
--model openai:name. The script exits with status 1 if the model gives no answer.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from mt_code.codebase import CodeAccessError, CodebaseService
from mt_code.llm import build_chat

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"
SAMPLE_REF = "src/sample_app/agent.py::SupportAgent.answer"
DEFAULT_QUESTION = "What does this code do, and which helpers does it call?"


def confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("question", nargs="?", default=DEFAULT_QUESTION)
    parser.add_argument("--ref", action="append", help="code to ask about (repeatable)")
    parser.add_argument("--root", type=Path, help="repository to read (default: bundled sample)")
    parser.add_argument("--model", help="provider:name (default: MT_CODE_LLM_MODEL)")
    parser.add_argument("--yes", action="store_true", help="send source without asking")
    parser.add_argument("--verbose", action="store_true", help="show indexing and model logs")
    args = parser.parse_args()
    if args.root and not args.ref:
        parser.error("--ref is required with --root")
    refs = args.ref or [SAMPLE_REF]
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    logging.getLogger("mt_code").setLevel("INFO" if args.verbose else "WARNING")

    try:
        model = build_chat(args.model)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    if not args.yes and not confirm(f"Send source code from {root} to {model.model_id}?"):
        raise SystemExit("Cancelled; nothing was sent. Pass --yes to skip this question.")

    with CodebaseService(root, model) as service:
        try:
            analysis = asyncio.run(service.analyse(refs, args.question))
        except (CodeAccessError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc

    print(analysis.answer)
    print(f"confidence {analysis.confidence:.2f} · {analysis.provenance.model}")
    for claim in analysis.claims:
        cites = ", ".join(ref.label() for ref in claim.refs)
        print(f"- {claim.statement}")
        print(f"  {cites}")
    if analysis.follow_up_refs:
        print("follow up:")
        for ref in analysis.follow_up_refs:
            print(f"  {f'{ref.path}::{ref.symbol}' if ref.symbol else ref.label()}")

    if analysis.is_fallback:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
