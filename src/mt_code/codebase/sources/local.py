"""A directory on the local filesystem."""

from __future__ import annotations

from pathlib import Path


class LocalDirSource:
    kind = "local"

    def __init__(self, path: str | Path) -> None:
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"Codebase path is not a directory: {root}")
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    def describe(self) -> str:
        return str(self._root)

    def git_head(self) -> str | None:
        """Read HEAD without spawning git; ``None`` outside a checkout."""
        git_dir = self._root / ".git"
        if git_dir.is_file():
            # Worktrees and submodules point at the real git dir.
            content = git_dir.read_text(encoding="utf-8", errors="replace").strip()
            if not content.startswith("gitdir:"):
                return None
            git_dir = (self._root / content.removeprefix("gitdir:").strip()).resolve()
        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return None
        head = head_file.read_text(encoding="utf-8", errors="replace").strip()
        if not head.startswith("ref:"):
            return head or None
        ref = head.removeprefix("ref:").strip()
        ref_file = git_dir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8", errors="replace").strip() or None
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
        return None
