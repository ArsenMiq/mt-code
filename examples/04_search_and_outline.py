"""Explore a repository by a term: search, related definitions, outline, and map.

No model is used. The term is matched literally and ignoring case.

    python examples/04_search_and_outline.py
    python examples/04_search_and_outline.py retry --root /path/to/repo
    python examples/04_search_and_outline.py retry --root /path/to/repo --file src/client.py
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from mt_code.codebase import CodeAccessError, CodebaseService
from mt_code.logging import configure as configure_logging

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"
SAMPLE_TERM = "policy"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("term", nargs="?", help="word to explore")
    parser.add_argument("--root", type=Path, help="repository to read (default: bundled sample)")
    parser.add_argument("--file", help="file to outline (default: the most relevant one)")
    parser.add_argument("--verbose", action="store_true", help="show indexing logs")
    args = parser.parse_args()
    if args.root and not args.term:
        parser.error("a term is required with --root")
    term = args.term or SAMPLE_TERM
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    configure_logging("INFO" if args.verbose else "WARNING")

    with CodebaseService(root) as service:
        try:
            print("text matches:")
            hits = service.search_text(re.escape(term), ignore_case=True, max_hits=10)
            if not hits:
                # The ranked views below would still list code unrelated to the term.
                raise SystemExit(f"  no matches for {term!r}")
            for hit in hits:
                print(f"  {hit.ref.label()}: {hit.text.strip()}")

            print("\nrelevant definitions:")
            relevant = service.relevant_code(term, k=5)
            for ref in relevant:
                print(f"  {ref.symbol or ref.path}  {ref.label()}")

            path = args.file or next((ref.path for ref in relevant), None)
            if path:
                print(f"\noutline of {path}:")
                print(service.outline(path).text.rstrip())

            print("\nrepository map:")
            print(service.repo_map(focus_terms=[term], max_tokens=512).rstrip())
        except CodeAccessError as exc:
            raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
