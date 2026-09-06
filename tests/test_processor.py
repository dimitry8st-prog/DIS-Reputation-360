from models import ReviewTone
from processor import (
    analyze_review,
    build_fallback_response,
    detect_tone,
    parse_analysis,
    parse_tone,
)


def test_detect_tone_positive() -> None:
    assert detect_tone("Спасибо, всё отлично и очень удобно") is ReviewTone.POSITIVE


def test_detect_tone_negative() -> None:
    assert detect_tone("Это ужасно, ничего не работает и очень плохо") is ReviewTone.NEGATIVE


def test_detect_tone_neutral() -> None:
    assert detect_tone("Нужно уточнить детали по заказу") is ReviewTone.NEUTRAL


def test_parse_tone_aliases() -> None:
    assert parse_tone("positive") is ReviewTone.POSITIVE
    assert parse_tone("негативный") is ReviewTone.NEGATIVE
    assert parse_tone("weird") is None


def test_parse_analysis_from_json_and_fence() -> None:
    assert parse_analysis('{"tone":"positive","response":"Спасибо за отзыв."}') == (
        ReviewTone.POSITIVE,
        "Спасибо за отзыв.",
    )
    fenced = """```json
{"tone":"neutral","response":"Приняли ваш комментарий."}
```"""
    assert parse_analysis(fenced) == (ReviewTone.NEUTRAL, "Приняли ваш комментарий.")
    assert parse_analysis("not json") is None


def test_fallback_response_follows_tone() -> None:
    positive = build_fallback_response("Супер, очень удобно")
    negative = build_fallback_response("Ужасно и плохо")
    assert "приятно" in positive.lower() or "спасибо" in positive.lower()
    assert "жаль" in negative.lower()


async def test_analyze_review_falls_back_without_api_key(monkeypatch) -> None:
    import processor

    monkeypatch.setattr(processor.settings, "openai_api_key", "")
    tone, response = await analyze_review("Спасибо, всё отлично")
    assert tone is ReviewTone.POSITIVE
    assert response
