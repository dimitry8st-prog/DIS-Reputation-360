import json
import logging
import re

from openai import AsyncOpenAI

from config import get_settings
from models import ReviewTone


logger = logging.getLogger("worker.processor")
settings = get_settings()

POSITIVE_MARKERS = {
    "спасибо", "отлично", "супер", "класс", "хорош", "понрав", "рекоменд",
    "быстро", "удобно", "прекрас", "идеально", "love", "great", "awesome",
}
NEGATIVE_MARKERS = {
    "плохо", "ужас", "отврат", "проблем", "не работает", "ошибка", "долго",
    "медленно", "разочар", "сломал", "недоволен", "bad", "terrible", "awful",
}
VALID_TONES = {item.value: item for item in ReviewTone}
TONE_ALIASES = {
    "положительный": ReviewTone.POSITIVE,
    "позитивный": ReviewTone.POSITIVE,
    "отрицательный": ReviewTone.NEGATIVE,
    "негативный": ReviewTone.NEGATIVE,
    "нейтральный": ReviewTone.NEUTRAL,
}


def detect_tone(review_text: str) -> ReviewTone:
    text = review_text.lower()
    positive_score = sum(1 for marker in POSITIVE_MARKERS if marker in text)
    negative_score = sum(1 for marker in NEGATIVE_MARKERS if marker in text)

    if negative_score > positive_score:
        return ReviewTone.NEGATIVE
    if positive_score > negative_score:
        return ReviewTone.POSITIVE
    return ReviewTone.NEUTRAL


def parse_tone(value: str | None) -> ReviewTone | None:
    if not value:
        return None
    normalized = value.strip().lower()
    return VALID_TONES.get(normalized) or TONE_ALIASES.get(normalized)


def build_fallback_response(review_text: str) -> str:
    tone = detect_tone(review_text)

    if tone == ReviewTone.NEGATIVE:
        return (
            "Нам жаль, что у вас остались негативные впечатления. "
            "Спасибо, что сообщили об этом. Пожалуйста, свяжитесь с нашей поддержкой, "
            "и мы постараемся помочь как можно быстрее."
        )

    if tone == ReviewTone.POSITIVE:
        return (
            "Спасибо за ваш отзыв и добрые слова. Нам очень приятно, "
            "что у вас остались положительные впечатления."
        )

    return (
        "Спасибо за ваш отзыв. Мы внимательно его изучили и учтем ваши замечания. "
        "Если захотите, можете поделиться деталями, чтобы мы смогли отреагировать точнее."
    )


def _extract_json_payload(raw: str) -> dict:
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fenced:
        text = fenced.group(1).strip()
    return json.loads(text)


def parse_analysis(raw: str) -> tuple[ReviewTone, str] | None:
    try:
        payload = _extract_json_payload(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None

    tone = parse_tone(str(payload.get("tone", "")))
    response = str(payload.get("response", "")).strip()
    if tone is None or not response:
        return None
    return tone, response


async def analyze_review(review_text: str) -> tuple[ReviewTone, str]:
    if not settings.openai_api_key:
        logger.info("OPENAI_API_KEY is not set, using fallback analysis")
        return detect_tone(review_text), build_fallback_response(review_text)

    client = AsyncOpenAI(api_key=settings.openai_api_key)
    prompt = (
        "Ты помощник поддержки, который анализирует отзывы и комментарии клиентов. "
        "Определи тональность текста и сформируй естественный, вежливый ответ от лица компании. "
        "Тональность должна быть строго одной из: positive, negative, neutral. "
        "Если текст негативный, извинись и предложи помочь. "
        "Если текст позитивный, поблагодари. "
        "Если текст нейтральный, коротко отреагируй по существу без просьбы обязательно что-то уточнять. "
        "Не используй markdown, канцелярит, шаблонные фразы и подписи. "
        "Не повторяй отзыв дословно. "
        "Ответ должен быть на русском языке и не длиннее 3 предложений.\n\n"
        f"Отзыв: {review_text}\n\n"
        "Верни строго JSON без пояснений и без markdown: "
        '{"tone":"positive|negative|neutral","response":"текст ответа"}'
    )

    try:
        response = await client.responses.create(
            model=settings.openai_model,
            input=prompt,
        )
        parsed = parse_analysis((response.output_text or "").strip())
        if parsed:
            return parsed
        logger.warning("OpenAI returned an unusable analysis payload, using fallback")
    except Exception as exc:  # noqa: BLE001
        logger.exception("OpenAI request failed, using fallback: %s", exc)

    return detect_tone(review_text), build_fallback_response(review_text)
