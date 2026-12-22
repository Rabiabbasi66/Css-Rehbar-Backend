"""Helpers for transient network/DNS failures in API and MongoDB jobs."""

from __future__ import annotations

import re
from typing import Iterator

_TRANSIENT_CLASS_NAMES = frozenset(
    {
        "AutoReconnect",
        "NetworkTimeout",
        "ConnectionFailure",
        "ServerSelectionTimeoutError",
        "NotPrimaryError",
        "RemoteDisconnected",
        "TimeoutError",
        "LifetimeTimeout",
        "NoNameservers",
    }
)

_NETWORK_DNS_CLASS_NAMES = frozenset(
    {
        "NXDOMAIN",
        "NoAnswer",
        "YXDOMAIN",
        "NoNameservers",
        "LifetimeTimeout",
        "DNSException",
        "Timeout",
    }
)

_TRANSIENT_MESSAGE_MARKERS = (
    "remotedisconnected",
    "remote end closed",
    "timed out",
    "timeout",
    "deadline exceeded",
    "connection reset",
    "connection aborted",
    "connection refused",
    "broken pipe",
    "temporary failure",
    "name or service not known",
    "nodename nor servname",
    "getaddrinfo failed",
    "name resolution",
    "nameserver",
    "resolution lifetime",
    "dns",
)

_RATE_LIMIT_MARKERS = ("429", "rate limit", "quota", "resource_exhausted")


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _looks_like_gemini_error(exc: BaseException) -> bool:
    cls = type(exc)
    return (
        cls.__name__ == "GeminiError"
        or "gemini_client" in cls.__module__
        or str(exc).lower().startswith("gemini ")
    )


def _message(exc: BaseException) -> str:
    return re.sub(r"\s+", " ", str(exc)).strip()


def is_transient_error(exc: BaseException) -> bool:
    """Return True for retryable network, DNS, timeout and rate-limit errors."""
    for item in _exception_chain(exc):
        name = type(item).__name__
        if name in _TRANSIENT_CLASS_NAMES:
            return True
        if isinstance(item, (ConnectionError, TimeoutError)):
            return True
        msg = _message(item).lower()
        if any(marker in msg for marker in _TRANSIENT_MESSAGE_MARKERS):
            return True
        if _looks_like_gemini_error(item) and re.search(
            r"\b(?:429|500|502|503|504)\b", msg
        ):
            return True
    return False


def is_network_error(exc: BaseException) -> bool:
    """Return True for DNS/network failures that should not print a traceback."""
    if is_transient_error(exc):
        return True
    for item in _exception_chain(exc):
        cls = type(item)
        if cls.__module__.startswith("dns.") or cls.__name__ in _NETWORK_DNS_CLASS_NAMES:
            return True
        if isinstance(item, (ConnectionError, TimeoutError)):
            return True
        msg = _message(item).lower()
        if any(marker in msg for marker in _TRANSIENT_MESSAGE_MARKERS):
            return True
    return False


def transient_retry_delay(exc: BaseException, attempt: int = 0) -> float:
    """Seconds to wait before retry ``attempt`` (0-based) of a transient error."""
    msg = _message(exc).lower()
    if any(marker in msg for marker in _RATE_LIMIT_MARKERS):
        return 70.0
    return min(30.0, 2.0 * (2**max(0, attempt)))


def friendly_network_error(exc: BaseException) -> str:
    """One concise, secret-safe line for CLI network/DNS failures."""
    detail = _message(exc) or type(exc).__name__
    if len(detail) > 220:
        detail = detail[:217].rstrip() + "..."
    return (
        f"Network/DNS error ({type(exc).__name__}): {detail}. "
        "Check the internet/VPN connection and the relevant DNS/timeout "
        "settings, then retry."
    )
