"""Describe chat-model failures for logs and messages, without a traceback."""

from __future__ import annotations

from mt_code.logging import redact


class StopAnalysis(Exception):
    """Base for a host's own "stop now" errors, such as a spent budget.

    Raise a subclass from your model object and it reaches your code, instead of
    being treated as a missing reply and replaced with static output.
    """


def describe_llm_error(exc: BaseException) -> tuple[str, str]:
    """Return ``(category, detail)``. Works with LiteLLM's errors and a host's own."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    detail = redact(" ".join(str(exc).split()))[:500]
    # LiteLLM and OpenAI name their classes; checking names avoids importing either.
    if isinstance(exc, TimeoutError) or names & {"Timeout", "APITimeoutError"}:
        return "timeout", detail or "no reply in time"
    if isinstance(exc, ConnectionError) or "APIConnectionError" in names:
        return "unreachable", detail or "cannot reach server"
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return "http_error", f"HTTP {status}: {detail}"
    return "response_error", detail
