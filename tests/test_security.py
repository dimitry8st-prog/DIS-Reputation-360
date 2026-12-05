from pydantic import ValidationError

from app.schemas import ReviewCreate
from app.services.pipeline import needs_moderation
from app.services.security import (
    SlidingWindowLimiter,
    client_ip,
    is_reserved_ai_name,
    sanitize_review_text,
)
from app.models.review import ReviewTone


def test_reserved_ai_name() -> None:
    assert is_reserved_ai_name("ДИС AI")
    assert is_reserved_ai_name("дис ai")
    assert not is_reserved_ai_name("Анна")
    assert not is_reserved_ai_name(None)


def test_sanitize_review_text() -> None:
    assert sanitize_review_text("  Привет\x00\n\n\n\nмир   ") == "Привет\n\n\nмир"


def test_client_ip_prefers_forwarded_for() -> None:
    assert client_ip("10.0.0.2", "1.2.3.4, 10.0.0.1") == "1.2.3.4"
    assert client_ip("10.0.0.2", None) == "10.0.0.2"


def test_rate_limiter_blocks_after_limit() -> None:
    limiter = SlidingWindowLimiter(limit=2, window_seconds=60)
    assert limiter.allow("1.1.1.1")
    assert limiter.allow("1.1.1.1")
    assert not limiter.allow("1.1.1.1")
    assert limiter.allow("2.2.2.2")


def test_review_create_schema_strips_text() -> None:
    payload = ReviewCreate(name="  Анна  ", text="  Нормальный отзыв  ")
    assert payload.name == "Анна"
    assert payload.text == "Нормальный отзыв"
    try:
        ReviewCreate(text="   ")
    except ValidationError:
        return
    raise AssertionError("empty text must be rejected")


def test_moderation_rule(monkeypatch) -> None:
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("REQUIRE_HUMAN_PUBLISH", "false")
    get_settings.cache_clear()
    assert needs_moderation(ReviewTone.NEGATIVE)
    assert needs_moderation(ReviewTone.NEUTRAL)
    assert not needs_moderation(ReviewTone.POSITIVE)
    get_settings.cache_clear()
