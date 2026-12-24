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


class ChatReply(Protocol):
    """What a model returns: any object with the reply text in ``content``."""

    @property
    def content(self) -> str: ...


class Chat(Protocol):
    """Any chat model with an async ``ainvoke``.

    ``messages`` holds ``ChatMessage`` objects (``role`` and ``content``). It is typed
    ``Any`` so a host application's model fits without importing this message class.
    A ``model_id`` attribute, when present, names the model in provenance and cache keys.
    """

    async def ainvoke(self, messages: Sequence[Any], **kwargs: Any) -> ChatReply: ...
