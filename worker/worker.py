import asyncio
import logging

from client import ReviewSiteClient
from config import get_settings
from models import RemoteReview, ReviewStatus, ReviewTone, ReviewUpdatePayload
from processor import analyze_review, detect_tone, parse_tone
from state import get_worker_state
from telegram_bot import send_new_review_notification


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("worker")
settings = get_settings()
state = get_worker_state()
client = ReviewSiteClient()


def is_ai_authored(review_name: str | None) -> bool:
    if not review_name:
        return False
    return review_name.strip().casefold() == settings.ai_author_name.strip().casefold()


def find_existing_ai_reply(review_id: int, reviews: list[RemoteReview]) -> RemoteReview | None:
    for item in reviews:
        if item.parent_id == review_id and is_ai_authored(item.name):
            return item
    return None


async def wait_for_site() -> None:
    logger.info("Waiting for target site at %s", settings.target_site_url)
    while True:
        try:
            await client.check_site()
            logger.info("Target site is ready")
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Target site is not ready yet: %s", exc)
            await asyncio.sleep(3)


async def notify_about_review(review: RemoteReview) -> None:
    if state.is_notified(review.id):
        return

    notification_sent = await send_new_review_notification(review)
    if notification_sent:
        state.mark_notified(review.id)


async def mark_site_processed(
    review: RemoteReview,
    *,
    tone: ReviewTone,
    response_text: str | None = None,
    extra_ids: tuple[int, ...] = (),
) -> None:
    payload = ReviewUpdatePayload(
        status=ReviewStatus.PROCESSED,
        tone=tone,
        response=response_text,
    )
    await client.update_review(review.id, payload)
    state.mark_processed(review.id)
    for extra_id in extra_ids:
        state.mark_processed(extra_id)


async def recover_existing_answer(
    review: RemoteReview,
    all_reviews: list[RemoteReview],
) -> bool:
    ai_reply = find_existing_ai_reply(review.id, all_reviews)
    response_text = (review.response or "").strip()
    if not response_text and ai_reply:
        response_text = ai_reply.text.strip()

    if not response_text:
        return False

    tone = parse_tone(review.tone) or detect_tone(review.text)
    review.tone = tone.value
    await notify_about_review(review)
    extra_ids: tuple[int, ...] = ()

    if ai_reply and ai_reply.status == ReviewStatus.NEW:
        await client.update_review(
            ai_reply.id,
            ReviewUpdatePayload(
                status=ReviewStatus.PROCESSED,
                tone=ReviewTone.NEUTRAL,
            ),
        )
        extra_ids = (ai_reply.id,)

    await mark_site_processed(review, tone=tone, response_text=response_text, extra_ids=extra_ids)
    logger.info("Review id=%s recovered from an existing answer", review.id)
    return True


async def process_new_reviews() -> int:
    all_reviews = await client.fetch_reviews()
    new_reviews = [review for review in all_reviews if review.status == ReviewStatus.NEW]

    for review in new_reviews:
        logger.info("Processing review id=%s", review.id)

        if is_ai_authored(review.name):
            logger.info("Review id=%s was created by AI, marking as processed without reply", review.id)
            await mark_site_processed(review, tone=ReviewTone.NEUTRAL)
            continue

        if await recover_existing_answer(review, all_reviews):
            continue

        tone, response_text = await analyze_review(review.text)
        review.tone = tone.value
        await notify_about_review(review)
        await mark_site_processed(review, tone=tone, response_text=response_text)
        logger.info("Review id=%s processed with tone=%s", review.id, tone.value)

    return len(new_reviews)


async def main() -> None:
    await wait_for_site()
    logger.info(
        "Worker started with poll interval=%s seconds, target site=%s",
        settings.worker_poll_interval,
        settings.target_site_url,
    )

    while True:
        processed_count = await process_new_reviews()
        if processed_count:
            logger.info("Processed %s review(s) in current iteration", processed_count)
        await asyncio.sleep(settings.worker_poll_interval)


if __name__ == "__main__":
    asyncio.run(main())
