import logging

import httpx

from config import get_settings
from models import RemoteReview, ReviewTone


logger = logging.getLogger("worker.telegram")
settings = get_settings()

TONE_LABELS = {
    ReviewTone.POSITIVE.value: "положительный",
    ReviewTone.NEGATIVE.value: "отрицательный",
    ReviewTone.NEUTRAL.value: "нейтральный",
}


def get_target_chat_id() -> str:
    return settings.telegram_user_chat_id or settings.telegram_chat_id


def is_telegram_configured() -> bool:
    return not settings.is_production and bool(settings.telegram_bot_token and get_target_chat_id())


def _api_url(method: str) -> str:
    return f"https://api.telegram.org/bot{settings.telegram_bot_token}/{method}"


def build_moderation_keyboard(review_id: int) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "Опубликовать", "callback_data": f"pub:{review_id}"},
                {"text": "Изменить", "callback_data": f"edit:{review_id}"},
            ],
            [
                {"text": "Взять себе", "callback_data": f"take:{review_id}"},
            ],
        ]
    }


def build_review_message(review: RemoteReview) -> str:
    tone_label = TONE_LABELS.get(review.tone or "", "не определен")
    author = review.name or "Аноним"
    draft = (review.response or "").strip() or "черновик ещё не готов"
    claimed = "да" if review.claimed else "нет"
    return (
        "Отзыв на модерации\n"
        f"ID: {review.id}\n"
        f"Имя: {author}\n"
        f"Тон: {tone_label}\n"
        f"Взято: {claimed}\n"
        f"Дата: {review.created_at}\n"
        f"Текст:\n{review.text}\n\n"
        f"Черновик ответа:\n{draft}"
    )


def parse_callback_data(data: str) -> tuple[str, int] | None:
    if ":" not in data:
        return None
    action, raw_id = data.split(":", 1)
    if action not in {"pub", "edit", "take"} or not raw_id.isdigit():
        return None
    return action, int(raw_id)


async def send_new_review_notification(review: RemoteReview) -> bool:
    chat_id = get_target_chat_id()
    if not is_telegram_configured():
        logger.info("Telegram personal chat settings are not configured, skipping notification")
        return False

    payload = {
        "chat_id": chat_id,
        "text": build_review_message(review),
        "reply_markup": build_moderation_keyboard(review.id),
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(_api_url("sendMessage"), json=payload)
            response.raise_for_status()
        logger.info("Telegram notification sent to personal chat for review id=%s", review.id)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to send Telegram notification for review id=%s: %s", review.id, exc)
        return False


async def send_chat_message(text: str, review: RemoteReview | None = None) -> bool:
    chat_id = get_target_chat_id()
    if not is_telegram_configured():
        return False

    payload: dict = {"chat_id": chat_id, "text": text}
    if review is not None:
        payload["reply_markup"] = build_moderation_keyboard(review.id)

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(_api_url("sendMessage"), json=payload)
            response.raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to send Telegram chat message: %s", exc)
        return False


async def answer_callback_query(callback_id: str, text: str) -> None:
    if not settings.telegram_bot_token:
        return

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                _api_url("answerCallbackQuery"),
                json={"callback_query_id": callback_id, "text": text},
            )
            response.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to answer Telegram callback: %s", exc)


async def fetch_telegram_updates(offset: int) -> list[dict]:
    if not is_telegram_configured():
        return []

    async with httpx.AsyncClient(timeout=25.0) as client:
        response = await client.get(
            _api_url("getUpdates"),
            params={"offset": offset, "timeout": 20},
        )
        response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        return []
    return list(payload.get("result") or [])
