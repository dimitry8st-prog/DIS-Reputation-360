from functools import lru_cache

from pydantic import ValidationError, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


WEAK_SECRETS = {
    "",
    "change-me",
    "replace-with-long-random-token",
    "replace-with-worker-token",
    "replace-with-operator-token",
    "replace-with-strong-password",
    "reviews_password",
}


class Settings(BaseSettings):
    app_env: str = "development"
    postgres_db: str = "reviews_db"
    postgres_user: str = "reviews_user"
    postgres_password: str = "reviews_password"
    postgres_host: str = "db"
    postgres_port: int = 5432
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    worker_api_token: str = "change-me"
    operator_token: str = ""
    ai_author_name: str = "ДИС AI"
    review_rate_limit: int = 5
    review_rate_window_seconds: int = 60
    # In production/pilot every draft waits for a human publish confirmation.
    require_human_publish: bool | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @computed_field
    @property
    def is_production(self) -> bool:
        return self.app_env.strip().casefold() == "production"

    @computed_field
    @property
    def human_publish_required(self) -> bool:
        return self.is_production or bool(self.require_human_publish)

    @computed_field
    @property
    def operator_access_token(self) -> str:
        return self.operator_token or self.worker_api_token

    @computed_field
    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @model_validator(mode="after")
    def validate_production_gates(self) -> "Settings":
        if not self.is_production:
            return self

        errors: list[str] = []
        if self.postgres_password.strip().casefold() in {item.casefold() for item in WEAK_SECRETS}:
            errors.append("POSTGRES_PASSWORD must be a strong non-default secret in production.")
        if self.worker_api_token.strip().casefold() in {item.casefold() for item in WEAK_SECRETS}:
            errors.append("WORKER_API_TOKEN must be a strong non-default secret in production.")
        if not self.operator_token.strip():
            errors.append("OPERATOR_TOKEN is required in production and must differ from WORKER_API_TOKEN.")
        elif self.operator_token == self.worker_api_token:
            errors.append("OPERATOR_TOKEN must differ from WORKER_API_TOKEN in production.")
        elif self.operator_token.strip().casefold() in {item.casefold() for item in WEAK_SECRETS}:
            errors.append("OPERATOR_TOKEN must be a strong non-default secret in production.")

        if errors:
            raise ValueError(" ".join(errors))
        return self


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        raise RuntimeError(str(exc)) from exc
