import asyncio
import logging

from client import ReviewSiteClient
from config import get_settings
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


async def push_review_update(
    review: RemoteReview,
    *,
    tone: ReviewTone | None = None,
    response_text: str | None = None,
    status: ReviewStatus,
    claimed: bool | None = None,
    extra_ids: tuple[int, ...] = (),
) -> RemoteReview:
    payload = ReviewUpdatePayload(
        status=status,
        tone=tone,
        response=response_text,
        claimed=claimed,
    )
    updated = await client.update_review(review.id, payload)
    if status == ReviewStatus.PROCESSED:
        state.mark_processed(review.id)
    for extra_id in extra_ids:
        state.mark_processed(extra_id)
    return updated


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
    review.response = response_text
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

    updated = await push_review_update(
        review,
        tone=tone,
        response_text=response_text,
        status=ReviewStatus.PENDING,
        extra_ids=extra_ids,
    )
    await notify_about_review(updated)
    logger.info("Review id=%s recovered as a pending draft", review.id)
    return True


async def notify_pending_reviews(all_reviews: list[RemoteReview]) -> None:
    for review in all_reviews:
        if review.status == ReviewStatus.PENDING and not state.is_notified(review.id):
            await notify_about_review(review)


async def process_new_reviews() -> int:
    all_reviews = await client.fetch_reviews()
    new_reviews = [review for review in all_reviews if review.status == ReviewStatus.NEW]

    for review in new_reviews:
        logger.info("Processing review id=%s", review.id)

        if is_ai_authored(review.name):
            logger.info("Review id=%s was created by AI, marking as processed without reply", review.id)
            await push_review_update(review, tone=ReviewTone.NEUTRAL, status=ReviewStatus.PROCESSED)
            continue

        if await recover_existing_answer(review, all_reviews):
            continue

        tone, response_text = await analyze_review(review.text)
        review.tone = tone.value
        review.response = response_text
        updated = await push_review_update(
            review,
            tone=tone,
            response_text=response_text,
            status=ReviewStatus.PENDING,
        )
        await notify_about_review(updated)
        logger.info("Review id=%s sent to operator queue with tone=%s", review.id, tone.value)

    await notify_pending_reviews(await client.fetch_reviews())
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
        updated = await push_review_update(review, status=review.status, claimed=True)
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
        processed_count = await process_new_reviews()
        if processed_count:
            logger.info("Processed %s review(s) in current iteration", processed_count)
        await asyncio.sleep(settings.worker_poll_interval)


async def main() -> None:
    await wait_for_site()
    await asyncio.gather(review_loop(), telegram_update_loop())


if __name__ == "__main__":
    asyncio.run(main())
