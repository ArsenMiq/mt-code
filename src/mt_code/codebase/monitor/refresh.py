"""Re-index what changed and mark exactly the summaries that depend on it stale.

- a modified file → its own summary;
- every changed path → each ancestor directory summary;
- the architecture → when a changed file was among the top-ranked files at the
  last seed, is an entry-point file, or the set of entry points changed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mt_code.codebase.graph.entrypoints import detect_entrypoints
from mt_code.codebase.index.indexer import IndexDiff
from mt_code.codebase.models import ChangeSet
from mt_code.codebase.roadmap.builder import ancestors

if TYPE_CHECKING:
    from mt_code.codebase.service import CodebaseService


def mark_stale(
    service: CodebaseService, added: list[str], modified: list[str], deleted: list[str]
) -> list[str]:
    store = service.store
    if store.get_summary("architecture", "") is None and not store.summaries("file"):
        return []
    stale: list[str] = []
    stale += [f"file:{p}" for p in store.mark_stale("file", modified)]
    for path in deleted:
        if store.get_summary("file", path) is not None:
            store.delete_summary("file", path)
            stale.append(f"file:{path}")
    changed = [*added, *modified, *deleted]
    directories = sorted({d for path in changed for d in ancestors(path)})
    stale += [f"directory:{d}" for d in store.mark_stale("directory", directories)]

    top_files = set(store.get_meta("top_files", []))
    previous_entries = set(store.get_meta("entry_signature", []))
    entry_paths = {entry.split(":", 1)[1] for entry in previous_entries}
    touches_core = bool(set(changed) & (top_files | entry_paths))
    if not touches_core and (added or deleted or modified):
        current = {f"{e.kind}:{e.ref.path}" for e in detect_entrypoints(store, service.load_text)}
        touches_core = current != previous_entries
    if touches_core and store.mark_stale("architecture", [""]):
        stale.append("architecture")
    return stale


def change_set(service: CodebaseService, diff: IndexDiff) -> ChangeSet:
    stale = mark_stale(service, diff.added, diff.modified, diff.deleted)
    changes = ChangeSet(
        from_snapshot=diff.previous.id if diff.previous else None,
        to_snapshot=diff.snapshot.id,
        added=diff.added,
        modified=diff.modified,
        deleted=diff.deleted,
        affected_symbols=diff.affected_symbols,
        stale_summaries=stale,
    )
    if diff.previous is not None and not changes.is_empty:
        service.store.add_event("refresh", changes.model_dump(mode="json"))
    return changes
