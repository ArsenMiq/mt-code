"""Report files as they change, keeping the index up to date.

No model is used. Press Ctrl+C to stop, or pass --seconds. Install the
`codebase` extra for filesystem events; without it the script polls.

    python examples/05_watch_changes.py --root /path/to/repo
    python examples/05_watch_changes.py --root /path/to/repo --seconds 30
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from mt_code.codebase import CodebaseService
from mt_code.logging import configure as configure_logging

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/codebase/sample_app"


async def watch(root: Path, seconds: float | None) -> None:
    stop = asyncio.Event()
    with CodebaseService(root) as service:
        # Index what is already there, so that only later changes are reported.
        await service.refresh(resummarize=False)
        print(f"watching {root}", flush=True)
        if seconds is not None:
            asyncio.get_running_loop().call_later(seconds, stop.set)
        async for changes in service.watch(stop_event=stop, resummarize=False):
            for label, paths in (
                ("added", changes.added),
                ("modified", changes.modified),
                ("deleted", changes.deleted),
            ):
                for path in paths:
                    print(f"{label:9} {path}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--root", type=Path, help="repository to watch (default: bundled sample)")
    parser.add_argument("--seconds", type=float, help="stop after this long")
    parser.add_argument("--verbose", action="store_true", help="show indexing logs")
    args = parser.parse_args()
    root = (args.root or SAMPLE).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root} (pass --root)")
    configure_logging("INFO" if args.verbose else "WARNING")

    try:
        asyncio.run(watch(root, args.seconds))
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
