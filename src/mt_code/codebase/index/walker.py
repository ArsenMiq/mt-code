"""Repository walk and per-file eligibility.

A file is *listed* when the ignore rules allow it, and *eligible* (read, hashed,
indexed, possibly sent to a model) only when it is a regular non-symlinked file
in a known text language, within the size cap, free of NUL bytes, and valid UTF-8.
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

import pathspec

from mt_code.codebase.index.languages import detect_language
from mt_code.logging import get_logger

log = get_logger("codebase.walker")

DEFAULT_IGNORE_PATTERNS = (
    ".git/",
    ".hg/",
    ".svn/",
    "CVS/",
    "__pycache__/",
    "*.pyc",
    "*.pyo",
    "*.pyd",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".tox/",
    ".nox/",
    ".venv/",
    "venv/",
    "env/",
    "node_modules/",
    "bower_components/",
    "build/",
    "dist/",
    "*.egg-info/",
    ".idea/",
    ".vscode/",
    ".DS_Store",
    # Credential-bearing configuration is never read.
    ".env",
    ".env.*",
    ".envrc",
    "*.pem",
    "*.key",
    "*.p12",
    "*.tfvars",
    "*.tfstate",
    "*.ini",
    "*.conf",
    "*.cfg",
    # Databases, logs, generated noise.
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    "*.log",
    "*.min.js",
    "*.map",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "uv.lock",
    "Cargo.lock",
    # Other tools' artifacts.
    ".aider*",
    ".repo-map-cache.db",
    ".repo_map_structure.json",
    "*_repo_map.md",
)


@dataclass(frozen=True, slots=True)
class Candidate:
    rel_path: str
    abs_path: Path
    size: int
    language: str | None


@dataclass(frozen=True, slots=True)
class SourceText:
    text: str
    sha256: str
    lines: int


def build_ignore_spec(root: Path) -> pathspec.GitIgnoreSpec:
    """Default exclusions, then the root ``.gitignore`` (last match wins)."""
    patterns = list(DEFAULT_IGNORE_PATTERNS)
    gitignore = root / ".gitignore"
    if gitignore.is_file():
        try:
            patterns.extend(gitignore.read_text(encoding="utf-8").splitlines())
        except OSError as exc:
            log.warning("Could not read %s: %s", gitignore, exc)
    lines = [p for p in patterns if p.strip() and not p.strip().startswith("#")]
    return pathspec.GitIgnoreSpec.from_lines(lines)


def walk(root: Path, spec: pathspec.GitIgnoreSpec | None = None) -> list[Candidate]:
    """List files under ``root`` that the ignore rules allow, sorted by path.

    Symlinks are never followed; ignored directories are pruned, not descended.
    """
    spec = spec or build_ignore_spec(root)
    found: list[Candidate] = []

    def scan(directory: Path) -> None:
        try:
            with os.scandir(directory) as it:
                entries = sorted(
                    (entry for entry in it if not entry.is_symlink()), key=lambda e: e.name
                )
        except OSError as exc:
            log.warning("Cannot read directory %s: %s", directory, exc)
            return
        for entry in entries:
            rel = Path(entry.path).relative_to(root).as_posix()
            if entry.is_dir(follow_symlinks=False):
                if not spec.match_file(f"{rel}/"):
                    scan(Path(entry.path))
            elif entry.is_file(follow_symlinks=False) and not spec.match_file(rel):
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                found.append(Candidate(rel, Path(entry.path), size, detect_language(rel)))

    scan(root)
    found.sort(key=lambda c: c.rel_path)
    return found


def load_source(abs_path: Path, language: str | None, max_bytes: int) -> SourceText | None:
    """Return the file's text and hash when it is eligible, otherwise ``None``."""
    if language is None:
        return None
    try:
        info = os.lstat(abs_path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        with open(abs_path, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        log.warning("Cannot read %s: %s", abs_path, exc)
        return None
    if len(raw) > max_bytes or b"\0" in raw:
        return None
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    return SourceText(
        text=text,
        sha256=hashlib.sha256(raw).hexdigest(),
        lines=text.count("\n") + (0 if text.endswith("\n") or not text else 1),
    )
