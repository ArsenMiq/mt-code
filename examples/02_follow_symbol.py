"""Find a definition, print its source, and list where it is used.

No model is used. The symbol can be a name, Class.method, or path::Name with a
repository-relative path, for when a name exists in more than one file.

    python examples/02_follow_symbol.py
    python examples/02_follow_symbol.py normalize
    python examples/02_follow_symbol.py SomeName --root /path/to/repo
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from mt_code.codebase import CodeAccessError, CodebaseService

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"
SAMPLE_SYMBOL = "SupportAgent.answer"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("symbol", nargs="?", help="name, Class.method, or path::Name")
    parser.add_argument("--root", type=Path, help="repository to search (default: bundled sample)")
    parser.add_argument("--verbose", action="store_true", help="show indexing logs")
    args = parser.parse_args()
    if args.root and not args.symbol:
        parser.error("a symbol is required with --root")
    symbol = args.symbol or SAMPLE_SYMBOL
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    logging.getLogger("mt_code").setLevel("INFO" if args.verbose else "WARNING")

    with CodebaseService(root) as service:
        try:
            definitions = service.find_symbol(symbol)
            if not definitions:
                raise SystemExit(f"No definition named {symbol!r}")

            print(f"{len(definitions)} definition(s) for {symbol!r}:")
            for definition in definitions:
                print(
                    f"  {definition.kind:10} {definition.qualified_name}  {definition.ref.label()}"
                )

            lookup = service.read_symbol(symbol)
            if lookup.result is None:
                print("The name matches more than one definition; pass path::Name to read one.")
                return

            print()
            print(lookup.result.ref.label())
            print(lookup.result.text.rstrip())

            print()
            print("references:")
            edges = service.find_references(symbol)
            if not edges:
                print("  (none)")
            for edge in edges:
                caller = edge.caller or "(module level)"
                print(f"  {caller}  {edge.ref.label()}  [{edge.confidence}]")
        except CodeAccessError as exc:
            raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
