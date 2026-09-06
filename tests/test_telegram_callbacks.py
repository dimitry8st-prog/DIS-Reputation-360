from telegram_bot import parse_callback_data


def test_parse_callback_data() -> None:
    assert parse_callback_data("pub:12") == ("pub", 12)
    assert parse_callback_data("edit:3") == ("edit", 3)
    assert parse_callback_data("take:7") == ("take", 7)
    assert parse_callback_data("unknown:1") is None
    assert parse_callback_data("pub:abc") is None
