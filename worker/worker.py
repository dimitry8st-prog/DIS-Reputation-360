import asyncio
import logging
import os
import socket

from client import ReviewSiteClient
from config import get_settings
from health import health, start_health_server
from models import RemoteReview, ReviewStatus, ReviewTone, ReviewUpdatePayload
from processor import analyze_review, detect_tone, parse_tone
from state import get_worker_state
from telegram_bot import (
    answer_callback_query,
    fetch_telegram_updates,
    get_target_chat_id,
    is_telegram_configured,
    parse_callback_data,
    send_chat_message,
    send_new_review_notification,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("worker")
settings = get_settings()
state = get_worker_state()
client = ReviewSiteClient()
WORKER_ID = f"{socket.gethostname()}-{os.getpid()}"


def is_ai_authored(review_name: str | None) -> bool:
    if not review_name:
        return False
    return review_name.strip().casefold() == settings.ai_author_name.strip().casefold()


def find_existing_ai_reply(review_id: int, reviews: list[RemoteReview]) -> RemoteReview | None:
    for item in reviews:
        if item.parent_id == review_id and is_ai_authored(item.name):
            return item
    return None


def find_review(review_id: int, reviews: list[RemoteReview]) -> RemoteReview | None:
    for item in reviews:
        if item.id == review_id:
            return item
    return None


async def wait_for_site() -> None:
    logger.info("Waiting for target site at %s", settings.target_site_url)
    while True:
        try:
            await client.check_site()
            health.mark_site_ready()
            logger.info("Target site is ready")
            return
        except Exception as exc:  # noqa: BLE001
            health.mark_error(str(exc))
            logger.warning("Target site is not ready yet: %s", exc)
            await asyncio.sleep(3)


async def notify_about_review(review: RemoteReview, already_notified: bool = False) -> None:
    if already_notified:
        return

    notification_sent = await send_new_review_notification(review)
    if notification_sent:
        await client.mark_notified(review.id, WORKER_ID)


async def push_review_update(
    review: RemoteReview,
    *,
    tone: ReviewTone | None = None,
    response_text: str | None = None,
    status: ReviewStatus,
    claimed: bool | None = None,
    as_operator: bool = False,
) -> RemoteReview:
    payload = ReviewUpdatePayload(
        status=status,
        tone=tone,
        response=response_text,
        claimed=claimed,
    )
    if as_operator:
        return await client.operator_update_review(review.id, payload)
    return await client.update_review(review.id, payload)


async def finish_with_existing_draft(review: RemoteReview, all_reviews: list[RemoteReview], draft: str, tone_value: str | None) -> dict:
    if not settings.is_production:
        ai_reply = find_existing_ai_reply(review.id, all_reviews)
        if ai_reply and ai_reply.status == ReviewStatus.NEW:
            await client.update_review(
                ai_reply.id,
                ReviewUpdatePayload(status=ReviewStatus.PROCESSED, tone=ReviewTone.NEUTRAL),
            )

    tone = parse_tone(tone_value) or detect_tone(review.text)
    return await client.complete_analysis(review.id, WORKER_ID, tone, draft)


async def process_new_reviews() -> int:
    all_reviews = await client.fetch_reviews()
    new_reviews = [review for review in all_reviews if review.status == ReviewStatus.NEW]
    pending_reviews = [review for review in all_reviews if review.status == ReviewStatus.PENDING]

    for review in new_reviews:
        logger.info("Processing review id=%s", review.id)
        claim = await client.claim_review(review.id, WORKER_ID)

        if not claim.claimed:
            logger.info("Review id=%s was not claimed: %s", review.id, claim.reason)
            if claim.reason == "already_pending":
                review.tone = claim.tone or review.tone
                review.response = claim.ai_draft or review.response
                await notify_about_review(review, already_notified=claim.notified)
            continue

        if is_ai_authored(review.name):
            if settings.is_production:
                await client.complete_analysis(review.id, WORKER_ID, ReviewTone.NEUTRAL, review.text)
            else:
                logger.info("Review id=%s was created by AI, marking as processed without reply", review.id)
                await push_review_update(review, tone=ReviewTone.NEUTRAL, status=ReviewStatus.PROCESSED)
            continue

        existing_draft = (claim.ai_draft or review.response or "").strip()
        if existing_draft:
            result = await finish_with_existing_draft(review, all_reviews, existing_draft, claim.tone or review.tone)
        else:
            tone, response_text = await analyze_review(review.text)
            result = await client.complete_analysis(review.id, WORKER_ID, tone, response_text)
            review.tone = tone.value
            review.response = response_text

        decision = result.get("decision")
        payload = result.get("review") or {}
        if payload:
            review.tone = payload.get("tone") or review.tone
            review.response = payload.get("response") or review.response

        if decision == "pending_review":
            await notify_about_review(review)
            logger.info("Review id=%s sent to operator queue with tone=%s", review.id, review.tone)
        elif decision == "published" and not result.get("already_done"):
            logger.info("Review id=%s auto-published with tone=%s", review.id, review.tone)
        else:
            logger.info("Review id=%s analysis skipped: %s", review.id, result.get("reason"))

    for review in pending_reviews:
        claim = await client.claim_review(review.id, WORKER_ID)
        if claim.reason == "already_pending":
            review.tone = claim.tone or review.tone
            review.response = claim.ai_draft or review.response
            await notify_about_review(review, already_notified=claim.notified)

    return len(new_reviews)


async def handle_callback(callback: dict) -> None:
    callback_id = str(callback.get("id") or "")
    from_chat = str((callback.get("message") or {}).get("chat", {}).get("id") or "")
    if from_chat != str(get_target_chat_id()):
        await answer_callback_query(callback_id, "Нет доступа")
        return

    parsed = parse_callback_data(str(callback.get("data") or ""))
    if parsed is None:
        await answer_callback_query(callback_id, "Неизвестная команда")
        return

    action, review_id = parsed
    reviews = await client.fetch_reviews()
    review = find_review(review_id, reviews)
    if review is None:
        await answer_callback_query(callback_id, "Отзыв не найден")
        return

    if action == "take":
        updated = await push_review_update(review, status=review.status, claimed=True, as_operator=True)
        await answer_callback_query(callback_id, "Отзыв взят в работу")
        await send_chat_message(f"Отзыв #{review.id} взят в работу.", updated)
        return

    if action == "edit":
        state.set_edit_wait(from_chat, review.id)
        await answer_callback_query(callback_id, "Пришлите новый текст")
        await send_chat_message(f"Пришлите новый текст ответа для отзыва #{review.id}.")
        return

    if not (review.response or "").strip():
        await answer_callback_query(callback_id, "Сначала заполните черновик")
        return

    updated = await push_review_update(
        review,
        status=ReviewStatus.PROCESSED,
        response_text=review.response,
        claimed=True,
        as_operator=True,
    )
    await answer_callback_query(callback_id, "Ответ опубликован")
    await send_chat_message(f"Ответ на отзыв #{review.id} опубликован.")
    logger.info("Review id=%s published from Telegram", updated.id)


async def handle_text_message(message: dict) -> None:
    chat_id = str((message.get("chat") or {}).get("id") or "")
    if chat_id != str(get_target_chat_id()):
        return

    review_id = state.get_edit_wait(chat_id)
    text = str(message.get("text") or "").strip()
    if review_id is None or not text:
        return

    reviews = await client.fetch_reviews()
    review = find_review(review_id, reviews)
    if review is None:
        state.set_edit_wait(chat_id, None)
        await send_chat_message(f"Отзыв #{review_id} уже недоступен.")
        return

    updated = await push_review_update(
        review,
        status=ReviewStatus.PENDING,
        response_text=text,
        claimed=True,
        as_operator=True,
    )
    state.set_edit_wait(chat_id, None)
    await send_chat_message(f"Черновик для отзыва #{review.id} обновлён. Можно публиковать.", updated)
    logger.info("Review id=%s draft updated from Telegram", updated.id)


async def telegram_update_loop() -> None:
    if not is_telegram_configured():
        logger.info("Telegram polling is disabled")
        return

    logger.info("Telegram polling started")
    while True:
        try:
            updates = await fetch_telegram_updates(state.get_telegram_offset())
            for update in updates:
                state.set_telegram_offset(int(update["update_id"]) + 1)
                if update.get("callback_query"):
                    await handle_callback(update["callback_query"])
                elif update.get("message"):
                    await handle_text_message(update["message"])
        except Exception as exc:  # noqa: BLE001
            logger.exception("Telegram polling failed: %s", exc)
            await asyncio.sleep(3)


async def review_loop() -> None:
    logger.info(
        "Worker started with poll interval=%s seconds, target site=%s",
        settings.worker_poll_interval,
        settings.target_site_url,
    )
    while True:
        try:
            processed_count = await process_new_reviews()
            health.mark_poll_ok()
            if processed_count:
                logger.info("Processed %s review(s) in current iteration", processed_count)
        except Exception as exc:  # noqa: BLE001
            health.mark_error(str(exc))
            logger.exception("Review loop failed: %s", exc)
        await asyncio.sleep(settings.worker_poll_interval)


async def main() -> None:
    await start_health_server("0.0.0.0", settings.worker_health_port)
    logger.info("Worker health endpoint is listening on port %s", settings.worker_health_port)
    await wait_for_site()
    await asyncio.gather(review_loop(), telegram_update_loop())


if __name__ == "__main__":
    asyncio.run(main())
