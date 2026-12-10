"""Where a codebase comes from. Local directories today; remote sources later."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class RepoSource(Protocol):
    @property
    def root(self) -> Path:
        """Absolute, resolved directory every read is confined to."""
        ...

    @property
    def kind(self) -> str: ...

    def describe(self) -> str: ...

    def git_head(self) -> str | None:
        """Commit the working tree is on, when the source is a git checkout."""
        ...
