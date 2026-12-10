"""A chat model backed by :class:`OpenAICompatClient`."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from mt_code.llm.client import OpenAICompatClient
from mt_code.llm.messages import ChatMessage, Message


class LLM:
    def __init__(self, client: OpenAICompatClient) -> None:
        self._client = client

    @property
    def model_id(self) -> str:
        return self._client.model_id

    def invoke(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatMessage:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.ainvoke(messages, **kwargs))
        raise RuntimeError("LLM.invoke cannot run inside an event loop; use await LLM.ainvoke")

    async def ainvoke(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatMessage:
        temperature = kwargs.get("temperature")
        response = await self._client.complete(
            list(messages),
            temperature=temperature if isinstance(temperature, (int, float)) else None,
        )
        text = response if isinstance(response, str) else str(response)
        return Message(role="assistant", content=text)
