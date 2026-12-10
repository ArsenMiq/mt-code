"""Optional model client and the codebase-analysis prompts."""

from __future__ import annotations

import os

from mt_code.llm.chat import LLM
from mt_code.llm.client import OpenAICompatClient
from mt_code.llm.errors import describe_llm_error, is_transport_failure
from mt_code.llm.jsonutil import parse_json_object
from mt_code.llm.messages import AIMessage, Chat, ChatMessage, HumanMessage, SystemMessage
from mt_code.llm.prompts import get as get_prompt
from mt_code.llm.prompts import version as prompt_version

__all__ = [
    "LLM",
    "AIMessage",
    "Chat",
    "ChatMessage",
    "HumanMessage",
    "OpenAICompatClient",
    "SystemMessage",
    "build_chat",
    "describe_llm_error",
    "get_prompt",
    "is_transport_failure",
    "llm_configured",
    "parse_json_object",
    "prompt_version",
]


def _env(*keys: str) -> str:
    for key in keys:
        raw = os.environ.get(key, "")
        if raw.strip():
            return raw.strip()
    return ""


def llm_configured() -> bool:
    return bool(_env("MT_CODE_LLM_MODEL", "MONAT_CODEBASE_LLM_MODEL", "MONAT_LLM_MODEL"))


def build_chat(spec: str | None = None) -> Chat:
    """Build a chat model from ``provider:name`` or the environment."""
    provider = ""
    model = ""
    if spec and ":" in spec:
        provider, model = spec.split(":", 1)
    else:
        provider = _env("MT_CODE_LLM_PROVIDER", "MONAT_LLM_PROVIDER") or "openai"
        model = spec or _env("MT_CODE_LLM_MODEL", "MONAT_CODEBASE_LLM_MODEL", "MONAT_LLM_MODEL")
    if not model:
        raise RuntimeError(
            "No chat model configured. Pass --model provider:name or set MT_CODE_LLM_MODEL."
        )
    if provider not in {"", "openai", "openai-compat"}:
        raise RuntimeError(
            f"Unsupported model provider {provider!r}. Use an OpenAI-compatible endpoint."
        )
    client = OpenAICompatClient(
        model,
        api_key=_env("MT_CODE_LLM_API_KEY", "MONAT_LLM_API_KEY", "OPENAI_API_KEY"),
        base_url=_env("MT_CODE_LLM_BASE_URL", "MONAT_LLM_BASE_URL"),
    )
    return LLM(client)
