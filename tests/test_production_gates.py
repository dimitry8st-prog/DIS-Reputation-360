import pytest
from pydantic import ValidationError

from app.config import Settings
from app.models.review import ReviewTone
from app.services.pipeline import needs_moderation


def test_production_requires_distinct_operator_token() -> None:
    with pytest.raises((ValidationError, ValueError, RuntimeError)):
        Settings(
            app_env="production",
            postgres_password="strong-db-secret-123",
            worker_api_token="worker-secret-abc",
            operator_token="worker-secret-abc",
        )


def test_production_accepts_distinct_strong_secrets() -> None:
    settings = Settings(
        app_env="production",
        postgres_password="strong-db-secret-123",
        worker_api_token="worker-secret-abc",
        operator_token="operator-secret-xyz",
    )
    assert settings.is_production
    assert settings.human_publish_required is True


def test_production_moderation_cannot_be_disabled(monkeypatch) -> None:
    settings = Settings(
        app_env="production",
        postgres_password="strong-db-secret-123",
        worker_api_token="worker-secret-abc",
        operator_token="operator-secret-xyz",
        require_human_publish=False,
    )
    monkeypatch.setattr("app.services.pipeline.get_settings", lambda: settings)
    assert all(needs_moderation(tone) for tone in ReviewTone)


@pytest.mark.parametrize(
    ("field", "placeholder"),
    [
        ("worker_api_token", "replace-with-worker-token"),
        ("operator_token", "replace-with-operator-token"),
    ],
)
def test_production_rejects_token_placeholders(field: str, placeholder: str) -> None:
    tokens = {"worker_api_token": "worker-secret-abc", "operator_token": "operator-secret-xyz"}
    tokens[field] = placeholder
    with pytest.raises(ValidationError, match=field.upper()):
        Settings(app_env="production", postgres_password="strong-db-secret-123", **tokens)
