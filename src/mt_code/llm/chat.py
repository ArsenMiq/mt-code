"""A chat model reached through LiteLLM."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Sequence
from types import ModuleType
from typing import Any

from mt_code.llm.messages import AIMessage, ChatMessage

# Covers thinking as well as the reply on models that think by default.
_ANTHROPIC_MAX_TOKENS = 16_000
# LiteLLM has its own default limit, so "no limit" has to be a long one.
_NO_LIMIT_S = 86_400.0


def load_litellm() -> ModuleType:
    """Import LiteLLM on first use (it is slow to load), with its side effects off.

    By default it reads a ``.env`` file, and downloads price and header tables from
    GitHub. Set these variables yourself to keep any of that.
    """
    os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS", "True")
    import litellm

    litellm.suppress_debug_info = True
    litellm.telemetry = False
    if not os.environ.get("LITELLM_LOG"):
        # Its warnings are internal, such as one for each new event loop.
        logging.getLogger("LiteLLM").setLevel(logging.ERROR)
    return litellm


class LLM:
    def __init__(
        self,
        model: str,
        *,
        provider: str = "openai",
        api_key: str | None = None,
        base_url: str = "",
        timeout_s: float = 120.0,
        max_retries: int = 2,
    ) -> None:
        self.model_id = model
        self.provider = provider
        self.api_key = api_key
        self.base_url = base_url
        # Zero or less means no limit, as in ``CodebaseSettings.llm_timeout_s``.
        self.timeout_s = timeout_s if timeout_s > 0 else _NO_LIMIT_S
        self.max_retries = max_retries

    def invoke(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatMessage:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.ainvoke(messages, **kwargs))
        raise RuntimeError("LLM.invoke cannot run inside an event loop; use await LLM.ainvoke")

    def _request(self, messages: Sequence[ChatMessage], temperature: object) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": f"{self.provider}/{self.model_id}",
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "api_key": self.api_key,
            "api_base": self.base_url or None,
            "timeout": self.timeout_s,
            # Rate limits, server errors, and dropped connections are retried.
            "num_retries": self.max_retries,
            # Leave out whatever the chosen model does not accept.
            "drop_params": True,
        }
        if self.provider == "anthropic":
            # Current Claude models reject a non-default temperature, so none is sent.
            request["max_tokens"] = _ANTHROPIC_MAX_TOKENS
        else:
            request["temperature"] = temperature if isinstance(temperature, (int, float)) else 0.0
        return request

    async def ainvoke(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatMessage:
        litellm = load_litellm()
        request = self._request(messages, kwargs.get("temperature"))
        response = await litellm.acompletion(**request)
        choice = response.choices[0]
        if choice.finish_reason == "content_filter":
            raise RuntimeError(f"{self.model_id} declined the request")
        if choice.finish_reason == "length":
            raise RuntimeError(f"{self.model_id} ran out of output tokens")
        text = choice.message.content
        if not text:
            raise RuntimeError(f"{self.model_id} returned no message content")
        return AIMessage(str(text))
