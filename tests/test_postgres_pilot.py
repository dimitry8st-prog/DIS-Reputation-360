import asyncio
import os
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db.base import Base
from app.main import app
from app.models.processing import ReviewEvent
from app.models.review import Review, ReviewStatus
from app.services.pipeline import publish_review


POSTGRES_URL = os.getenv(
    "PILOT_DATABASE_URL",
    "postgresql+asyncpg://pilot_user:pilot_db_secret_9f3a@127.0.0.1:15432/reviews_db",
)


def postgres_available() -> bool:
    async def _check() -> bool:
        engine = create_async_engine(POSTGRES_URL, future=True)
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            return False
        finally:
            await engine.dispose()

    return asyncio.run(_check())


pytestmark = pytest.mark.skipif(not postgres_available(), reason="PostgreSQL pilot stand is not reachable")


@pytest.fixture
async def pg_env(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("POSTGRES_PORT", "15432")
    monkeypatch.setenv("POSTGRES_DB", "reviews_db")
    monkeypatch.setenv("POSTGRES_USER", "pilot_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pilot_db_secret_9f3a")
    monkeypatch.setenv("WORKER_API_TOKEN", "pilot-worker-token-111")
    monkeypatch.setenv("OPERATOR_TOKEN", "pilot-operator-token-222")
    monkeypatch.setenv("REQUIRE_HUMAN_PUBLISH", "true")
    get_settings.cache_clear()

    settings = get_settings()
    engine = create_async_engine(settings.database_url, future=True)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS tone VARCHAR(32)"))
        await connection.execute(text("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS parent_id INTEGER"))
        await connection.execute(text("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS claimed BOOLEAN NOT NULL DEFAULT FALSE"))
        await connection.execute(text("ALTER TYPE review_status ADD VALUE IF NOT EXISTS 'PENDING'"))

    # Rebind app session maker to the pilot database.
    import app.db.session as session_module
    import app.main as main_module

    session_module.engine = engine
    session_module.AsyncSessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)
    main_module.engine = engine
    main_module.AsyncSessionLocal = session_module.AsyncSessionLocal

    yield settings

    await engine.dispose()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_postgres_draft_hidden_worker_cannot_publish_and_single_concurrent_publish(pg_env) -> None:
    marker = f"pilot-{uuid.uuid4().hex[:8]}"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/reviews",
            json={"name": "Пилот", "text": f"Ужасно и плохо, ничего не работает ({marker})"},
        )
        assert created.status_code == 201, created.text
        review_id = created.json()["id"]

        # Simulate worker analysis -> draft queue.
        analyze = await client.post(
            f"/api/worker/reviews/{review_id}/claim",
            headers={"X-Worker-Token": "pilot-worker-token-111"},
            json={"worker_id": "test-worker"},
        )
        assert analyze.status_code == 200, analyze.text
        stored = await client.post(
            f"/api/worker/reviews/{review_id}/analyze",
            headers={"X-Worker-Token": "pilot-worker-token-111"},
            json={
                "worker_id": "test-worker",
                "tone": "negative",
                "response": f"Черновик для {marker}",
            },
        )
        assert stored.status_code == 200, stored.text
        assert stored.json()["decision"] == "pending_review"

        public_feed = await client.get("/api/reviews")
        assert public_feed.status_code == 200
        assert all(item["id"] != review_id for item in public_feed.json())

        worker_publish = await client.patch(
            f"/api/reviews/{review_id}",
            headers={"X-Worker-Token": "pilot-worker-token-111"},
            json={"status": "processed", "response": f"Черновик для {marker}"},
        )
        assert worker_publish.status_code == 403

        worker_ops = await client.get(
            "/api/operator/reviews",
            headers={"X-Worker-Token": "pilot-worker-token-111"},
        )
        assert worker_ops.status_code == 401

        async def confirm(session_label: str):
            return await client.patch(
                f"/api/operator/reviews/{review_id}",
                headers={"X-Operator-Token": "pilot-operator-token-222"},
                json={"status": "processed", "response": f"Черновик для {marker}", "claimed": True},
            )

        first, second = await asyncio.gather(confirm("a"), confirm("b"))
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["status"] == "processed"
        assert second.json()["status"] == "processed"

        public_after = await client.get("/api/reviews")
        published = [item for item in public_after.json() if item["id"] == review_id]
        assert len(published) == 1
        assert published[0]["response"] == f"Черновик для {marker}"

    session_factory = async_sessionmaker(bind=create_async_engine(POSTGRES_URL, future=True), expire_on_commit=False)
    async with session_factory() as session:
        events = (
            await session.execute(
                select(func.count())
                .select_from(ReviewEvent)
                .where(ReviewEvent.review_id == review_id, ReviewEvent.event_type == "published")
            )
        ).scalar_one()
        assert events == 1
        review = await session.get(Review, review_id)
        assert review is not None
        assert review.status == ReviewStatus.PROCESSED
