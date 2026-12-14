"""Optional OpenAI-compatible chat client. Tests may replace ``complete``."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

from mt_code.llm.errors import LLMHTTPError
from mt_code.llm.messages import Message


class OpenAICompatClient:
    """OpenAI, vLLM, and Ollama via ``/v1/chat/completions``."""

    def __init__(
        self,
        model: str,
        api_key: str = "",
        base_url: str = "",
        temperature: float = 0.0,
        default_base: str = "https://api.openai.com/v1",
    ) -> None:
        self.model_id = model
        self.api_key = api_key or "not-needed"
        self.base_url = _base_url(base_url) if base_url else default_base
        self.temperature = temperature

    async def complete(
        self,
        messages: list[Message],
        *,
        temperature: float | None = None,
        **_kwargs: object,
    ) -> str:
        payload = {
            "model": self.model_id,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": self.temperature if temperature is None else temperature,
        }
        url = self.base_url.rstrip("/") + "/chat/completions"
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        def _post() -> str:
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    data = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:240]
                raise LLMHTTPError(exc.code, detail) from exc
            content = data["choices"][0]["message"].get("content")
            if not content:
                raise RuntimeError(f"{self.model_id} returned no message content")
            return str(content)

        return await asyncio.to_thread(_post)


def _base_url(value: str) -> str:
    base_url = value.rstrip("/")
    suffix = "/chat/completions"
    if base_url.endswith(suffix):
        base_url = base_url[: -len(suffix)]
    if base_url.endswith("/v1"):
        return base_url
    return base_url
