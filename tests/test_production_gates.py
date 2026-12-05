import os

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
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


def test_human_publish_forces_moderation(monkeypatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("POSTGRES_PASSWORD", "strong-db-secret-123")
    monkeypatch.setenv("WORKER_API_TOKEN", "worker-secret-abc")
    monkeypatch.setenv("OPERATOR_TOKEN", "operator-secret-xyz")
    get_settings.cache_clear()
    assert needs_moderation(ReviewTone.POSITIVE) is True
    get_settings.cache_clear()
    for key in ("APP_ENV", "POSTGRES_PASSWORD", "WORKER_API_TOKEN", "OPERATOR_TOKEN"):
        os.environ.pop(key, None)
