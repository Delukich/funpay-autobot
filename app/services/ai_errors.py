"""Shared errors and rate-limit bookkeeping for AI text providers."""

import re
import threading
import time


class AITextError(Exception):
    """Raised when no AI provider can generate a valid result."""


# key ("provider:model") -> monotonic time until which it must not be called.
_cooldowns: dict[str, float] = {}
_lock = threading.Lock()

_RETRY_RE = re.compile(
    r"(?:retry|try again)\s+(?:in|after)\s+"
    r"(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m(?!s))?(?:(?P<s>\d+(?:\.\d+)?)s)?(?:(?P<ms>\d+(?:\.\d+)?)ms)?",
    re.IGNORECASE,
)


def parse_retry_seconds(text: str | None) -> float | None:
    """Read "retry in 17h27m26s" / "try again in 1m3.5s" / "in 250ms" from an error."""
    if not text:
        return None
    for match in _RETRY_RE.finditer(text):
        parts = match.groupdict()
        if not any(parts.values()):
            continue
        return (
            int(parts["h"] or 0) * 3600
            + int(parts["m"] or 0) * 60
            + float(parts["s"] or 0)
            + float(parts["ms"] or 0) / 1000
        )
    return None


def cool_down(key: str, seconds: float) -> None:
    with _lock:
        _cooldowns[key] = max(_cooldowns.get(key, 0), time.monotonic() + max(seconds, 1))


def cooling_seconds(key: str) -> float:
    """Seconds left before `key` may be used again (0 when it is free)."""
    with _lock:
        until = _cooldowns.get(key)
    return 0 if until is None else max(0.0, until - time.monotonic())


def reset_cooldowns() -> None:
    with _lock:
        _cooldowns.clear()


def human_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600} год {seconds % 3600 // 60} хв"
    if seconds >= 60:
        return f"{seconds // 60} хв"
    return f"{seconds} с"
