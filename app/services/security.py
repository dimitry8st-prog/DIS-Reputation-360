import re
import time
from collections import defaultdict

from app.config import get_settings


CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MULTI_SPACE = re.compile(r"[ \t]{3,}")
MULTI_NEWLINE = re.compile(r"\n{4,}")


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._hits: dict[str, list[float]] = defaultdict(list)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        recent = [stamp for stamp in self._hits[key] if now - stamp < self.window_seconds]
        if len(recent) >= self.limit:
            self._hits[key] = recent
            return False
        recent.append(now)
        self._hits[key] = recent
        return True


def _limiter() -> SlidingWindowLimiter:
    settings = get_settings()
    return SlidingWindowLimiter(
        limit=settings.review_rate_limit,
        window_seconds=settings.review_rate_window_seconds,
    )


review_limiter = _limiter()


def sanitize_review_text(value: str) -> str:
    cleaned = CONTROL_CHARS.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = MULTI_SPACE.sub("  ", cleaned)
    cleaned = MULTI_NEWLINE.sub("\n\n\n", cleaned)
    return cleaned.strip()


def is_reserved_ai_name(name: str | None) -> bool:
    if not name:
        return False
    reserved = get_settings().ai_author_name.strip().casefold()
    return bool(reserved) and name.strip().casefold() == reserved


def client_ip(request_client_host: str | None, forwarded_for: str | None) -> str:
    if forwarded_for:
        return forwarded_for.split(",")[0].strip() or "unknown"
    return request_client_host or "unknown"
