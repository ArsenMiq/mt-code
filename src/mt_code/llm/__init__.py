"""Optional model client and the codebase-analysis prompts."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from mt_code.llm.chat import LLM, load_litellm
from mt_code.llm.errors import StopAnalysis, describe_llm_error
from mt_code.llm.jsonutil import parse_json_object
from mt_code.llm.messages import (
    AIMessage,
    Chat,
    ChatMessage,
    ChatReply,
    HumanMessage,
    SystemMessage,
)
from mt_code.llm.prompts import (
    CODEBASE_PROMPTS,
    DEFAULT_PROMPTS,
    PromptSource,
    PromptTemplate,
)
from mt_code.llm.prompts import get as get_prompt
from mt_code.llm.prompts import version as prompt_version

__all__ = [
    "CODEBASE_PROMPTS",
    "DEFAULT_PROMPTS",
    "LLM",
    "AIMessage",
    "Chat",
    "ChatMessage",
    "ChatReply",
    "HumanMessage",
    "PromptSource",
    "PromptTemplate",
    "StopAnalysis",
    "SystemMessage",
    "build_chat",
    "describe_llm_error",
    "get_prompt",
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


def _llm_env(name: str, *fallbacks: str) -> str:
    """``MT_CODE_LLM_<name>``, then its short alias ``LLM_<name>``, then ``fallbacks``."""
    return _env(f"MT_CODE_LLM_{name}", f"LLM_{name}", *fallbacks)


def _api_key(provider_key: str, base_url: str, own_url: str) -> str:
    """A key named for mt-code goes to whatever server is configured. The provider's own
    key (``OPENAI_API_KEY``, ...) goes only to the provider, or to the address set with
    its matching ``..._BASE_URL``."""
    explicit = _llm_env("API_KEY")
    if explicit:
        return explicit
    own_server = (
        not base_url
        or urlsplit(base_url).hostname == urlsplit(own_url).hostname
        or base_url == _env(provider_key.replace("API_KEY", "BASE_URL"))
    )
    return (_env(provider_key) if own_server else "") or _env("MONAT_LLM_API_KEY")


def _configured_model() -> str:
    return _llm_env("MODEL", "MONAT_CODEBASE_LLM_MODEL", "MONAT_LLM_MODEL")


def llm_configured() -> bool:
    return bool(_configured_model())


_OPENAI = {"openai", "openai-compat"}


def _is_provider(name: str) -> bool:
    if name in _OPENAI or name == "anthropic":
        return True
    return name in {getattr(p, "value", p) for p in load_litellm().provider_list}


def _split_spec(spec: str | None) -> tuple[str, str]:
    """``(provider, model)``. A plain name may contain a colon itself, as in ``llama3:8b``."""
    name = spec or _configured_model()
    prefix, _, rest = name.partition(":")
    if rest and _is_provider(prefix):
        return prefix, rest
    if spec and rest:
        raise RuntimeError(
            f"Unsupported model provider {prefix!r}. Use provider:model, such as "
            "anthropic:MODEL, or openai:MODEL for OpenAI and compatible servers."
        )
    return _llm_env("PROVIDER", "MONAT_LLM_PROVIDER") or "openai", name


def build_chat(spec: str | None = None) -> LLM:
    """Build a chat model from ``provider:name`` or the environment.

    The provider is any LiteLLM provider; ``openai`` also serves compatible servers.
    """
    provider, model = _split_spec(spec)
    if not model:
        raise RuntimeError("No chat model configured. Pass --model provider:name or set LLM_MODEL.")
    if not _is_provider(provider):
        raise RuntimeError(f"Unsupported model provider {provider!r}.")
    timeout = _llm_env("TIMEOUT_S", "MONAT_CODEBASE_LLM_TIMEOUT_S")
    timeout_s = float(timeout) if timeout else 120.0
    key: str | None
    if provider == "anthropic":
        base_url = _llm_env("BASE_URL", "ANTHROPIC_BASE_URL")
        # The provider's own key first: MONAT_LLM_API_KEY may belong to another provider.
        key = _api_key("ANTHROPIC_API_KEY", base_url, "https://api.anthropic.com")
        if not key:
            raise RuntimeError(
                "No Anthropic API key. Set ANTHROPIC_API_KEY, or LLM_API_KEY when "
                "LLM_BASE_URL names another server."
            )
        base_url = (base_url or "https://api.anthropic.com").rstrip("/").removesuffix("/v1")
    elif provider in _OPENAI:
        provider = "openai"
        base_url = _llm_env("BASE_URL", "MONAT_LLM_BASE_URL")
        # Never None: LiteLLM would otherwise send OPENAI_API_KEY to any server.
        key = _api_key("OPENAI_API_KEY", base_url, "https://api.openai.com") or "not-needed"
        base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        base_url = base_url.removesuffix("/chat/completions")
    else:
        # LiteLLM finds the provider's own key, unless another server is configured.
        base_url = _llm_env("BASE_URL")
        key = _llm_env("API_KEY") or ("not-needed" if base_url else None)
    return LLM(
        model,
        provider=provider,
        api_key=key,
        base_url=base_url,
        timeout_s=timeout_s,
    )
