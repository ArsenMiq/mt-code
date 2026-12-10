"""Deterministic descriptions used offline, for non-code files, and after LLM failures.

Everything here is derived from docstrings, names, paths, and manifests; nothing
is inferred beyond what the text states.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import PurePosixPath
from typing import cast

from mt_code.codebase.graph.entrypoints import is_test_path
from mt_code.codebase.index.tags import parse_python
from mt_code.codebase.models import EntryPoint, FileRecord, FileRole, Symbol

FRAMEWORK_MARKERS = {
    "fastapi": "fastapi",
    "starlette": "starlette",
    "flask": "flask",
    "django": "django",
    "langchain": "langchain",
    "langchain_core": "langchain",
    "langgraph": "langgraph",
    "llama_index": "llama-index",
    "openai": "openai",
    "anthropic": "anthropic",
    "mcp": "mcp",
    "fastmcp": "mcp",
    "chainlit": "chainlit",
    "streamlit": "streamlit",
    "gradio": "gradio",
    "pydantic": "pydantic",
    "sqlalchemy": "sqlalchemy",
    "celery": "celery",
    "typer": "typer",
    "click": "click",
    "qdrant_client": "qdrant",
    "chromadb": "chromadb",
    "redis": "redis",
    "psycopg": "postgres",
    "psycopg2": "postgres",
    "asyncpg": "postgres",
    "pymongo": "mongodb",
    "boto3": "aws",
    "httpx": "httpx",
    "requests": "requests",
    "express": "express",
    "react": "react",
    "next": "next",
}
SERVICE_NAMES = {"openai", "anthropic", "qdrant", "chromadb", "redis", "postgres", "mongodb", "aws"}
_COMMAND_PREFIXES = (
    "pip ",
    "pipx ",
    "uv ",
    "poetry ",
    "npm ",
    "pnpm ",
    "yarn ",
    "npx ",
    "python ",
    "python3 ",
    "make ",
    "docker ",
    "docker-compose ",
    "go ",
    "cargo ",
)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_ROLE_TAG = re.compile(r"\s*\[[a-z_]+\]$")


def first_sentence(text: str, limit: int = 240) -> str:
    text = " ".join(text.split())
    match = re.search(r"(?<=[.!?])\s", text)
    sentence = text[: match.start()] if match else text
    return sentence[:limit].rstrip()


def readme_purpose(text: str) -> str:
    paragraph: list[str] = []
    in_fence = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not line:
            if paragraph:
                break
            continue
        if line.startswith(("#", "![", "[![", "<", "|", "---", "===", ">")):
            if paragraph:
                break
            continue
        paragraph.append(_LINK.sub(r"\1", line))
    text = " ".join(paragraph)
    if len(text) <= 400:
        return text
    cut = text[:400]
    sentence_end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: sentence_end + 1] if sentence_end > 80 else cut.rsplit(" ", 1)[0] + " …"


def run_commands(text: str, limit: int = 10) -> list[str]:
    commands: list[str] = []
    in_fence = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            continue
        line = line.removeprefix("$ ").strip()
        if line.startswith(_COMMAND_PREFIXES) and line not in commands:
            commands.append(line[:200])
        if len(commands) >= limit:
            break
    return commands


def frameworks_from(modules: list[str], manifest_text: str) -> list[str]:
    found: set[str] = set()
    for module in modules:
        top = module.split(".")[0]
        if top in FRAMEWORK_MARKERS:
            found.add(FRAMEWORK_MARKERS[top])
    lowered = manifest_text.lower()
    for marker, name in FRAMEWORK_MARKERS.items():
        if re.search(rf"[\"'\s]{re.escape(marker.replace('_', '-'))}[\"'\s>=<~\[]", lowered):
            found.add(name)
    return sorted(found)


def brief_fields(readme: str, modules: list[str], manifest_text: str) -> dict[str, object]:
    frameworks = frameworks_from(modules, manifest_text)
    return {
        "purpose": readme_purpose(readme),
        "claimed_components": [],
        "run_commands": run_commands(readme),
        "frameworks": frameworks,
        "external_services": sorted(set(frameworks) & SERVICE_NAMES),
    }


# --------------------------------------------------------------------------- #
# files
# --------------------------------------------------------------------------- #

_ROLE_BY_PATH = (
    (("settings", "config", "configuration", "conf"), "configuration"),
    (("models", "entities", "schemas", "schema", "domain", "dto", "types"), "data_model"),
    (("routes", "router", "routers", "api", "endpoints", "views", "controllers"), "api_route"),
    (("prompts", "prompt", "templates"), "prompt"),
    (("tools", "tool", "agents", "agent", "mcp"), "agent_or_tool"),
    (
        ("retriever", "retrieval", "rag", "vector", "vectorstore", "embeddings", "knowledge"),
        "retrieval",
    ),
    (
        (
            "store",
            "stores",
            "db",
            "database",
            "repository",
            "repositories",
            "persistence",
            "memory",
        ),
        "persistence",
    ),
    (("cli", "main", "__main__", "app", "server", "wsgi", "asgi"), "entrypoint"),
    (("scripts", "tooling", "bin", "ci"), "tooling"),
    (("utils", "util", "helpers", "common", "shared", "lib"), "utility"),
)


def guess_role(path: str, language: str | None, text: str, entry_kinds: set[str]) -> FileRole:
    return cast(FileRole, _guess_role(path, language, text, entry_kinds))


def _guess_role(path: str, language: str | None, text: str, entry_kinds: set[str]) -> str:
    pure = PurePosixPath(path)
    if is_test_path(path):
        return "test"
    if language in {"markdown", "rst", "text"}:
        return "documentation"
    if language in {"yaml", "toml", "json", "dockerfile", "make", "terraform"}:
        return "configuration"
    if "http_route" in entry_kinds:
        return "api_route"
    if "agent_tool" in entry_kinds:
        return "agent_or_tool"
    if entry_kinds & {"console_script", "main_block", "main_module", "cli_command", "program_main"}:
        return "entrypoint"
    names = [part.lower() for part in (*pure.parts[:-1], pure.stem)]
    for markers, role in _ROLE_BY_PATH:
        if pure.stem.lower() in markers:
            return role
    for markers, role in _ROLE_BY_PATH:
        if any(name in markers for name in names):
            return role
    lowered = text.lower()
    if "similarity_search" in lowered or "retriever" in lowered:
        return "retrieval"
    return "service" if "class " in text else "utility"


def module_docstring(language: str | None, text: str) -> str:
    if language == "python":
        tree = parse_python(text)
        doc = ast.get_docstring(tree) if tree else None
        return first_sentence(doc) if doc else ""
    comment: list[str] = []
    for raw in text.splitlines()[:30]:
        line = raw.strip()
        if line.startswith(("//", "#", "/*", "*", "--")) and not line.startswith("#!"):
            cleaned = line.lstrip("/#*- ").strip()
            if cleaned:
                comment.append(cleaned)
        elif line:
            break
    return first_sentence(" ".join(comment)) if comment else ""


def file_fields(
    record: FileRecord, symbols: list[Symbol], text: str, entry_kinds: set[str]
) -> dict[str, object]:
    top = [s for s in symbols if s.parent is None]
    doc = module_docstring(record.language, text)
    language = (record.language or "file").capitalize()
    if doc:
        description = doc
    elif top:
        names = ", ".join(s.name for s in top[:4])
        description = f"{language} module defining {names}."
    elif not text.strip():
        description = "Empty file."
    else:
        description = f"{language} module with no top-level definitions."
    return {
        "description": description,
        "role": guess_role(record.path, record.language, text, entry_kinds),
        "key_symbols": [s.name for s in top[:5]],
        "dependencies": {},
        "developer_note": None,
        "security_note": None,
    }


def non_code_description(record: FileRecord, text: str) -> str:
    name = PurePosixPath(record.path).name
    if record.language in {"markdown", "rst"}:
        for line in text.splitlines():
            stripped = line.strip().lstrip("#").strip()
            if stripped and not stripped.startswith(("![", "[![", "<")):
                return f"Documentation: {_LINK.sub(r'\1', stripped)[:160]}"
        return "Documentation."
    manifests = {
        "pyproject.toml": "Python project manifest (dependencies, scripts, tool config).",
        "package.json": "Node.js package manifest (dependencies, scripts).",
        "requirements.txt": "Python dependency list.",
        "go.mod": "Go module definition.",
        "Cargo.toml": "Rust crate manifest.",
    }
    if name in manifests:
        return manifests[name]
    if record.language == "dockerfile":
        return "Container image build definition."
    if record.language in {"yaml", "toml", "json"}:
        if "compose" in name:
            return "Container orchestration (compose) configuration."
        if PurePosixPath(record.path).parts[:2] == (".github", "workflows"):
            return "CI workflow definition."
        return f"{record.language.upper()} configuration or data file."
    return f"{(record.language or 'text').capitalize()} file."


# --------------------------------------------------------------------------- #
# directories / architecture / segments
# --------------------------------------------------------------------------- #


def directory_description(path: str, children: list[tuple[str, str]]) -> str:
    if not children:
        return "Empty directory."
    subdirs = [PurePosixPath(c.rstrip("/")).name + "/" for c, _ in children if c.endswith("/")]
    files = [(c, d) for c, d in children if not c.endswith("/")]
    parts = []
    if subdirs:
        parts.append(
            "Subdirectories: " + ", ".join(subdirs[:8]) + ("…" if len(subdirs) > 8 else "")
        )
    if files:
        described = [
            f"{PurePosixPath(c).name} ({first_sentence(_ROLE_TAG.sub('', d), 70).rstrip('.')})"
            for c, d in files[:4]
        ]
        more = f", +{len(files) - 4} more" if len(files) > 4 else ""
        parts.append("Files: " + ", ".join(described) + more)
    return ". ".join(parts) + "."


def trust_boundaries(entrypoints: list[EntryPoint]) -> list[str]:
    kinds = Counter(entry.kind for entry in entrypoints)
    boundaries = []
    if kinds["http_route"]:
        routes = [e.detail or e.name for e in entrypoints if e.kind == "http_route"][:5]
        boundaries.append(f"HTTP routes accept external requests: {', '.join(routes)}.")
    if kinds["event_handler"]:
        boundaries.append("Event/chat handlers receive messages from connected clients.")
    if kinds["agent_tool"]:
        tools = [e.detail or e.name for e in entrypoints if e.kind == "agent_tool"][:5]
        boundaries.append(f"LLM-invocable tools act on model output: {', '.join(tools)}.")
    if kinds["cli_command"] or kinds["console_script"]:
        boundaries.append("Command-line arguments and files supplied by the operator.")
    return boundaries


def open_questions(entrypoints: list[EntryPoint], roles: Counter[str]) -> list[str]:
    kinds = {entry.kind for entry in entrypoints}
    questions = []
    if "http_route" in kinds:
        questions.append("Where is authentication and authorization enforced for the HTTP routes?")
    if "agent_tool" in kinds or roles["agent_or_tool"]:
        questions.append(
            "Which tools can the model invoke, and is each call authorized outside the model?"
        )
    if roles["retrieval"]:
        questions.append("Is retrieved content treated as untrusted before it enters a prompt?")
    if roles["prompt"]:
        questions.append("Are system instructions separated from user-supplied content?")
    if roles["persistence"]:
        questions.append("What data is persisted, and is it scoped per user or tenant?")
    if not questions:
        questions.append("What are the system's trust boundaries and deployment environment?")
    return questions
