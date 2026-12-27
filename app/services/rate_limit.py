import threading
import time

from app.errors import AppError

_WINDOW_SECONDS = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
}
_lock = threading.Lock()
_hits: dict[str, list[float]] = {}


def parse_rate_limit(spec: str) -> tuple[int, int]:
    raw = (spec or "").strip().lower()
    parts = raw.split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid rate limit specification: {spec!r}")
    limit_text, window_name = parts[0].strip(), parts[1].strip()
    if not limit_text.isdigit() or int(limit_text) <= 0:
        raise ValueError(f"Invalid rate limit count: {spec!r}")
    seconds = _WINDOW_SECONDS.get(window_name)
    if seconds is None:
        raise ValueError(f"Invalid rate limit window: {spec!r}")
    return int(limit_text), seconds


def reset_rate_limits() -> None:
    with _lock:
        _hits.clear()


def enforce_rate_limit(key: str, spec: str, now: float | None = None) -> None:
    limit, window_seconds = parse_rate_limit(spec)
    current = time.monotonic() if now is None else now
    cutoff = current - window_seconds
    with _lock:
        timestamps = [stamp for stamp in _hits.get(key, []) if stamp > cutoff]
        if len(timestamps) >= limit:
            _hits[key] = timestamps
            raise AppError(
                429,
                "RATE_LIMITED",
                "Too many requests. Please slow down and try again later.",
            )
        timestamps.append(current)
        _hits[key] = timestamps
