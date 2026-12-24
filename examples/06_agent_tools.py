"""Give an agent read-only code tools and call them the way a model would.

No model is used: the calls here are written by hand. Each tool takes a dict of
arguments and returns {"result": ...} or {"error": ...}. The one async tool,
code_analyse, needs a model on the service and is awaited with `ainvoke`.

    python examples/06_agent_tools.py
    python examples/06_agent_tools.py SomeName --root /path/to/repo
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mt_code.codebase import CodebaseService
from mt_code.codebase.tools import build_codebase_tools
from mt_code.logging import configure as configure_logging

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"
SAMPLE_SYMBOL = "normalize"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("symbol", nargs="?", help="name, Class.method, or path::Name")
    parser.add_argument("--root", type=Path, help="repository to read (default: bundled sample)")
    parser.add_argument("--verbose", action="store_true", help="show indexing logs")
    args = parser.parse_args()
    if args.root and not args.symbol:
        parser.error("a symbol is required with --root")
    symbol = args.symbol or SAMPLE_SYMBOL
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    configure_logging("INFO" if args.verbose else "WARNING")

    with CodebaseService(root) as service:
        tools = {tool.name: tool for tool in build_codebase_tools(service)}
        print("tools:", ", ".join(tools))

        calls = [
            ("code_read_symbol", {"symbol": symbol}),
            ("code_find_references", {"symbol": symbol}),
            # Paths outside the repository are refused and returned as an error.
            ("code_read_lines", {"path": "../secrets.txt", "start_line": 1, "end_line": 5}),
        ]
        for name, arguments in calls:
            print(f"\n{name} {json.dumps(arguments)}")
            print(json.dumps(tools[name].invoke(arguments), indent=2))


if __name__ == "__main__":
    main()
