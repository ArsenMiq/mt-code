"""Chat message types. No provider SDK types leak past this module."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Message:
    role: str
    content: str


ChatMessage = Message


def SystemMessage(content: str) -> ChatMessage:
    return Message(role="system", content=content)


def HumanMessage(content: str) -> ChatMessage:
    return Message(role="user", content=content)


def AIMessage(content: str) -> ChatMessage:
    return Message(role="assistant", content=content)


class Chat(Protocol):
    """Anything callers can use like a chat model."""

    def invoke(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatMessage: ...

    async def ainvoke(self, messages: Sequence[ChatMessage], **kwargs: Any) -> ChatMessage: ...
