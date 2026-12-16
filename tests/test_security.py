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


def test_moderation_rule() -> None:
    assert needs_moderation(ReviewTone.NEGATIVE)
    assert needs_moderation(ReviewTone.NEUTRAL)
    assert not needs_moderation(ReviewTone.POSITIVE)


async def test_positive_draft_requires_operator_and_retry_preserves_edits(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from app.models.processing import ReviewProcessing
    from app.models.review import Review, ReviewStatus
    from app.services import pipeline

    review = Review(id=1)
    state = ReviewProcessing(review_id=1, status="processing")
    result = Mock()
    result.first.return_value = (review, state)
    session = Mock()
    session.get = AsyncMock(return_value=review)
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    monkeypatch.setattr(pipeline, "get_or_create_processing", AsyncMock(return_value=state))
    decision = await pipeline.complete_analysis(session, 1, "worker", ReviewTone.POSITIVE, "draft")
    assert decision["decision"] == "pending_review"
    assert review.status == ReviewStatus.PENDING
    assert state.published_at is None
    review.response = "edited"
    retry = await pipeline.complete_analysis(session, 1, "worker", ReviewTone.POSITIVE, "retry")
    assert retry["already_done"]
    assert review.response == "edited"
    session.commit.assert_awaited_once()
