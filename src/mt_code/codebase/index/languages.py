"""Filename → language. Only listed languages are ever read from disk."""

from __future__ import annotations

from pathlib import PurePosixPath

# Languages with symbol extraction (Python via ``ast``, the rest via tree-sitter).
CODE_LANGUAGES = frozenset(
    {
        "python",
        "javascript",
        "typescript",
        "tsx",
        "go",
        "rust",
        "java",
        "c",
        "cpp",
        "csharp",
        "ruby",
        "php",
        "kotlin",
        "swift",
        "scala",
        "lua",
        "elixir",
        "dart",
        "solidity",
        "r",
        "bash",
    }
)

_BY_SUFFIX = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".lua": "lua",
    ".ex": "elixir",
    ".exs": "elixir",
    ".dart": "dart",
    ".sol": "solidity",
    ".r": "r",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".md": "markdown",
    ".mdx": "markdown",
    ".rst": "rst",
    ".txt": "text",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".json": "json",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "css",
    ".graphql": "graphql",
    ".proto": "protobuf",
    ".tf": "terraform",
    ".j2": "template",
    ".jinja": "template",
}

_BY_NAME = {
    "dockerfile": "dockerfile",
    "makefile": "make",
    "procfile": "text",
    "gemfile": "ruby",
    "rakefile": "ruby",
    "license": "text",
    "readme": "text",
}


def detect_language(path: str) -> str | None:
    name = PurePosixPath(path).name.lower()
    if name in _BY_NAME:
        return _BY_NAME[name]
    if name.startswith("dockerfile"):
        return "dockerfile"
    suffix = PurePosixPath(name).suffix
    return _BY_SUFFIX.get(suffix)


def is_code(language: str | None) -> bool:
    return language in CODE_LANGUAGES
