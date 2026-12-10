"""Yield a ``ChangeSet`` whenever the codebase changes.

Uses ``watchfiles`` (optional extra) for filesystem events with debounce, and
falls back to polling ``refresh`` every ``poll_interval_s`` without it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

from mt_code.codebase.index.walker import build_ignore_spec
from mt_code.codebase.models import ChangeSet

if TYPE_CHECKING:
    from mt_code.codebase.service import CodebaseService


async def watch_changes(
    service: CodebaseService,
    *,
    debounce_ms: int = 1500,
    stop_event: asyncio.Event | None = None,
    resummarize: bool = True,
) -> AsyncIterator[ChangeSet]:
    root = service.source.root
    try:
        from watchfiles import awatch
    except ImportError:
        has_watchfiles = False
    else:
        has_watchfiles = True

    if not has_watchfiles:
        while stop_event is None or not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait() if stop_event else asyncio.sleep(3600),
                    timeout=service.settings.poll_interval_s,
                )
            except TimeoutError:
                pass
            if stop_event is not None and stop_event.is_set():
                return
            changes = await service.refresh(resummarize=resummarize)
            if not changes.is_empty:
                yield changes
        return

    spec = build_ignore_spec(root)
    storage = service.storage_dir.resolve()

    def relevant(_change: object, path: str) -> bool:
        candidate = Path(path)
        if candidate.is_relative_to(storage):
            return False
        try:
            rel = candidate.relative_to(root).as_posix()
        except ValueError:
            return False
        return not spec.match_file(rel)

    async for _batch in awatch(
        root, watch_filter=relevant, debounce=debounce_ms, stop_event=stop_event
    ):
        changes = await service.refresh(resummarize=resummarize)
        if not changes.is_empty:
            yield changes
