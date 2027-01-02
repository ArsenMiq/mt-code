"""Limits and budgets for codebase indexing, reads, and LLM analysis."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any


def _env(*keys: str) -> str:
    for key in keys:
        raw = os.environ.get(key, "")
        if raw.strip():
            return raw.strip()
    return ""


def _int_env(key: str, default: int, *aliases: str) -> int:
    raw = _env(key, *aliases)
    return int(raw) if raw else default


def _bool_env(key: str, default: bool, *aliases: str) -> bool:
    raw = _env(key, *aliases).lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


def _default_storage_dir() -> Path:
    configured = _env("MT_CODE_DIR", "MONAT_CODEBASE_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".mt-code" / "codebase"


@dataclass(frozen=True)
class CodebaseSettings:
    storage_dir: Path = field(default_factory=_default_storage_dir)
    # Eligibility: larger files are listed but never read, indexed, or sent.
    max_file_bytes: int = 256 * 1024
    # Files above this are sent to the LLM as an outline instead of full source.
    max_prompt_source_bytes: int = 64 * 1024
    max_read_lines: int = 400
    max_search_hits: int = 50
    max_seed_files: int = 150
    max_seed_tokens: int = 400_000
    # Directories beyond this many (ranked by the files they contain) get a
    # deterministic description instead of a model call.
    max_seed_dirs: int = 60
    # Files a diagnosis reviews, one model call each.
    max_diagnosis_areas: int = 12
    # The seed summarises with the model whenever one is configured; set false (or
    # MT_CODE_SEED_LLM=false) for a structural, model-free map.
    seed_llm_enabled: bool = True
    # Docs, data and config files summarised by the model at seed, read before code.
    max_seed_data_files: int = 100
    # Non-code files above this are sent as a structural outline instead of full text.
    max_data_prompt_bytes: int = 48 * 1024
    concurrency: int = 4
    max_doc_files: int = 16
    max_docs_chars: int = 48_000
    max_tree_entries: int = 300
    repo_map_tokens: int = 1024
    architecture_top_symbols: int = 40
    stale_top_files: int = 20
    poll_interval_s: float = 2.0
    llm_timeout_s: float = 120.0

    @classmethod
    def from_env(cls) -> CodebaseSettings:
        base = cls()
        timeout_raw = _env("MT_CODE_LLM_TIMEOUT_S", "LLM_TIMEOUT_S", "MONAT_CODEBASE_LLM_TIMEOUT_S")
        llm_timeout_s = float(timeout_raw) if timeout_raw else base.llm_timeout_s
        return replace(
            base,
            max_seed_files=_int_env(
                "MT_CODE_MAX_SEED_FILES", base.max_seed_files, "MONAT_CODEBASE_MAX_SEED_FILES"
            ),
            max_seed_tokens=_int_env(
                "MT_CODE_MAX_SEED_TOKENS", base.max_seed_tokens, "MONAT_CODEBASE_MAX_SEED_TOKENS"
            ),
            concurrency=_int_env(
                "MT_CODE_CONCURRENCY", base.concurrency, "MONAT_CODEBASE_CONCURRENCY"
            ),
            seed_llm_enabled=_bool_env(
                "MT_CODE_SEED_LLM", base.seed_llm_enabled, "MONAT_CODEBASE_SEED_LLM"
            ),
            max_seed_data_files=_int_env(
                "MT_CODE_MAX_SEED_DATA_FILES",
                base.max_seed_data_files,
                "MONAT_CODEBASE_MAX_SEED_DATA_FILES",
            ),
            llm_timeout_s=llm_timeout_s,
        )

    def with_overrides(self, overrides: dict[str, Any]) -> CodebaseSettings:
        """Apply validated workflow/CLI overrides."""
        known = {f.name for f in fields(self)}
        unknown = set(overrides) - known
        if unknown:
            raise ValueError(f"Unknown codebase settings: {', '.join(sorted(unknown))}")
        values = dict(overrides)
        if "storage_dir" in values:
            values["storage_dir"] = Path(values["storage_dir"]).expanduser()
        return replace(self, **values)
