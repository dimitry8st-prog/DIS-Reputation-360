from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.processing import ReviewEvent, ReviewProcessing
from app.models.review import Review, ReviewStatus, ReviewTone
from app.schemas import ReviewUpdate


LOCK_TTL = timedelta(minutes=2)
TERMINAL_STATUSES = {"published"}
QUEUE_STATUSES = {"pending_review", "taken"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def needs_moderation(tone: ReviewTone | str | None) -> bool:
    settings = get_settings()
    if settings.human_publish_required:
        return True
    value = tone.value if isinstance(tone, ReviewTone) else (tone or "")
    return value != ReviewTone.POSITIVE.value


def add_event(
    session: AsyncSession,
    review_id: int,
    event_type: str,
    source: str,
    operator_id: str | None = None,
    detail: str | None = None,
) -> None:
    session.add(
        ReviewEvent(
            review_id=review_id,
            event_type=event_type,
            source=source,
            operator_id=operator_id,
            detail=detail,
        )
    )


async def get_or_create_processing(session: AsyncSession, review_id: int) -> ReviewProcessing:
    processing = await session.get(ReviewProcessing, review_id)
    if processing is None:
        processing = ReviewProcessing(review_id=review_id, status="new")
        session.add(processing)
        await session.flush()
    return processing


async def ensure_processing_started(session: AsyncSession, review: Review) -> None:
    await get_or_create_processing(session, review.id)
    add_event(session, review.id, "created", "web")


def snapshot(processing: ReviewProcessing) -> dict:
    return {
        "review_id": processing.review_id,
        "claimed": False,
        "reason": processing.status,
        "pipeline_status": processing.status,
        "tone": processing.tone,
        "ai_draft": processing.ai_draft,
        "notified": processing.notified_at is not None,
    }


async def claim_review(session: AsyncSession, review_id: int, worker_id: str) -> dict:
    review = await session.get(Review, review_id)
    if review is None:
        return {"review_id": review_id, "claimed": False, "reason": "not_found", "pipeline_status": "missing"}

    result = await session.execute(
        select(ReviewProcessing)
        .where(ReviewProcessing.review_id == review_id)
        .with_for_update(skip_locked=True)
    )
    processing = result.scalar_one_or_none()
    if processing is None:
        existing = await session.get(ReviewProcessing, review_id)
        if existing is not None:
            payload = snapshot(existing)
            payload["reason"] = "skipped_locked"
            return payload
        processing = ReviewProcessing(review_id=review_id, status="new")
        session.add(processing)
        await session.flush()

    if processing.status in TERMINAL_STATUSES or review.status == ReviewStatus.PROCESSED:
        payload = snapshot(processing)
        payload["reason"] = "already_published"
        return payload

    if processing.status in QUEUE_STATUSES or review.status == ReviewStatus.PENDING:
        payload = snapshot(processing)
        payload["reason"] = "already_pending"
        return payload

    if (
        processing.status == "analyzing"
        and processing.lock_owner
        and processing.lock_owner != worker_id
        and processing.locked_at
        and processing.locked_at > utcnow() - LOCK_TTL
    ):
        payload = snapshot(processing)
        payload["reason"] = "skipped_locked"
        return payload

    processing.status = "analyzing"
    processing.lock_owner = worker_id
    processing.locked_at = utcnow()
    add_event(session, review_id, "claimed", "worker", operator_id=worker_id)
    await session.commit()
    return {
        "review_id": review_id,
        "claimed": True,
        "reason": "claimed",
        "pipeline_status": processing.status,
        "tone": processing.tone,
        "ai_draft": processing.ai_draft,
        "notified": processing.notified_at is not None,
    }


def _publish(review: Review, processing: ReviewProcessing, response_text: str, tone: str | None) -> None:
    now = utcnow()
    review.status = ReviewStatus.PROCESSED
    review.response = response_text
    if tone:
        review.tone = tone
    review.claimed = True
    processing.status = "published"
    if tone:
        processing.tone = tone
    processing.ai_draft = response_text
    processing.published_response = response_text
    processing.analyzed_at = processing.analyzed_at or now
    processing.processed_at = now
    processing.published_at = now
    processing.lock_owner = None
    processing.locked_at = None


def _queue_for_operator(review: Review, processing: ReviewProcessing, response_text: str, tone: str) -> None:
    now = utcnow()
    review.status = ReviewStatus.PENDING
    review.response = response_text
    review.tone = tone
    processing.status = "pending_review"
    processing.tone = tone
    processing.ai_draft = response_text
    processing.analyzed_at = now
    processing.processed_at = now
    processing.lock_owner = None
    processing.locked_at = None


async def complete_analysis(
    session: AsyncSession,
    review_id: int,
    worker_id: str,
    tone: ReviewTone,
    response_text: str,
) -> dict:
    review = await session.get(Review, review_id)
    if review is None:
        return {"already_done": True, "decision": "skipped", "reason": "not_found"}
    production = get_settings().is_production
    if production:
        if await session.get(ReviewProcessing, review_id) is None:
            return {"already_done": True, "decision": "skipped", "reason": "claim_required"}
    else:
        await get_or_create_processing(session, review_id)

    result = await session.execute(
        select(Review, ReviewProcessing)
        .join(ReviewProcessing, ReviewProcessing.review_id == Review.id)
        .where(Review.id == review_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    row = result.first()
    if row is None:
        return {"already_done": True, "decision": "skipped", "reason": "skipped_locked"}

    review, processing = row
    if processing.status == "published" or review.status == ReviewStatus.PROCESSED:
        return {"already_done": True, "decision": "published", "reason": "already_published"}

    if production and (
        review.status != ReviewStatus.NEW
        or processing.status != "analyzing"
        or processing.lock_owner != worker_id
    ):
        return {"already_done": True, "decision": "skipped", "reason": "claim_required"}

    draft = response_text.strip() or (processing.ai_draft or "")
    tone_value = tone.value
    if needs_moderation(tone):
        _queue_for_operator(review, processing, draft, tone_value)
        decision = "pending_review"
        add_event(session, review_id, "analyzed", "worker", operator_id=worker_id, detail=tone_value)
    else:
        _publish(review, processing, draft, tone_value)
        decision = "published"
        add_event(session, review_id, "analyzed", "worker", operator_id=worker_id, detail=tone_value)
        add_event(session, review_id, "published", "worker", operator_id=worker_id, detail="auto")

    await session.commit()
    await session.refresh(review)
    return {"already_done": False, "decision": decision, "reason": decision, "review": review}


async def mark_notified(session: AsyncSession, review_id: int, worker_id: str) -> dict:
    processing = await get_or_create_processing(session, review_id)
    if processing.notified_at is None:
        processing.notified_at = utcnow()
        add_event(session, review_id, "notified", "worker", operator_id=worker_id)
        await session.commit()
        return {"notified": True, "already_done": False}
    return {"notified": True, "already_done": True}


async def publish_review(
    session: AsyncSession,
    review_id: int,
    *,
    response_text: str | None = None,
    tone: ReviewTone | str | None = None,
    source: str,
    operator_id: str | None = None,
    claim: bool = True,
) -> dict:
    """Atomically publish one review. Concurrent callers yield a single publication."""
    review = await session.execute(select(Review).where(Review.id == review_id).with_for_update())
    review = review.scalar_one_or_none()
    if review is None:
        return {"ok": False, "reason": "not_found", "review": None, "created_publication": False}

    processing_result = await session.execute(
        select(ReviewProcessing).where(ReviewProcessing.review_id == review_id).with_for_update()
    )
    processing = processing_result.scalar_one_or_none()
    if processing is None:
        processing = ReviewProcessing(review_id=review_id, status="new")
        session.add(processing)
        await session.flush()

    if processing.status == "published" or review.status == ReviewStatus.PROCESSED:
        return {
            "ok": True,
            "reason": "already_published",
            "review": review,
            "created_publication": False,
        }

    draft = (response_text if response_text is not None else review.response or processing.ai_draft or "").strip()
    if not draft:
        return {"ok": False, "reason": "empty_draft", "review": review, "created_publication": False}

    tone_value: str | None
    if isinstance(tone, ReviewTone):
        tone_value = tone.value
    elif tone:
        tone_value = str(tone)
    else:
        tone_value = review.tone or processing.tone

    if claim:
        review.claimed = True
        processing.assigned_operator_id = operator_id or processing.assigned_operator_id or "operator"

    _publish(review, processing, draft, tone_value)
    add_event(session, review.id, "published", source, operator_id=operator_id)
    await session.flush()
    return {
        "ok": True,
        "reason": "published",
        "review": review,
        "created_publication": True,
    }


async def sync_processing_from_review(
    session: AsyncSession,
    review: Review,
    payload: ReviewUpdate,
    source: str,
    operator_id: str | None = None,
) -> dict:
    processing = await get_or_create_processing(session, review.id)
    now = utcnow()
    result = {"created_publication": False, "reason": processing.status}

    if payload.response is not None:
        processing.ai_draft = payload.response

    if payload.tone is not None:
        processing.tone = payload.tone.value

    if payload.claimed:
        processing.status = "taken"
        processing.assigned_operator_id = operator_id or "operator"
        add_event(session, review.id, "taken", source, operator_id=processing.assigned_operator_id)

    if payload.status == ReviewStatus.PROCESSED:
        publish_result = await publish_review(
            session,
            review.id,
            response_text=payload.response if payload.response is not None else review.response,
            tone=payload.tone or review.tone,
            source=source,
            operator_id=operator_id,
            claim=True,
        )
        result = {
            "created_publication": publish_result["created_publication"],
            "reason": publish_result["reason"],
        }
        if publish_result["review"] is not None:
            await session.refresh(review)
    elif payload.status == ReviewStatus.PENDING:
        if processing.status != "published" and review.status != ReviewStatus.PROCESSED:
            processing.status = "pending_review"
            review.status = ReviewStatus.PENDING
            add_event(session, review.id, "edited", source, operator_id=operator_id)
            processing.processed_at = processing.processed_at or now
            result = {"created_publication": False, "reason": "pending_review"}

    return result
