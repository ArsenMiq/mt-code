"""Classify chat-model failures so analysis can fall back without a traceback."""

from __future__ import annotations

import urllib.error


class LLMHTTPError(RuntimeError):
    """The model endpoint answered with an HTTP error status."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status = status


def describe_llm_error(exc: BaseException) -> tuple[str, str]:
    """Return ``(category, detail)`` for operator-facing logs."""
    if isinstance(exc, LLMHTTPError):
        return "http_error", str(exc)
    if isinstance(exc, TimeoutError):
        return "timeout", "async wait limit exceeded"
    if isinstance(exc, urllib.error.URLError):
        return "unreachable", str(exc.reason) or "cannot reach server"
    httpx = _httpx()
    if httpx is not None:
        if isinstance(exc, httpx.TimeoutException):
            return "timeout", str(exc) or "HTTP client timeout"
        if isinstance(exc, httpx.ConnectError):
            return "unreachable", f"cannot reach server: {exc}"
        if isinstance(exc, httpx.NetworkError):
            return "unreachable", str(exc) or "network error"
        if isinstance(exc, httpx.HTTPStatusError):
            body = ""
            try:
                body = (exc.response.text or "")[:240]
            except Exception:
                pass
            status = exc.response.status_code
            return "http_error", f"HTTP {status}" + (f": {body}" if body else "")
    return "response_error", str(exc)[:500]


def is_transport_failure(category: str) -> bool:
    return category in {"timeout", "unreachable", "http_error"}


def _httpx() -> object | None:
    try:
        import httpx
    except ImportError:
        return None
    return httpx
