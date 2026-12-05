import asyncio
import os
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db.session as session_module
import app.main as main_module
from app.config import get_settings
from app.main import app
from app.models.processing import ReviewEvent
from app.models.review import Review, ReviewStatus


POSTGRES_URL = os.getenv("PILOT_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="Set PILOT_DATABASE_URL to a dedicated PostgreSQL test database"
)
WORKER_TOKEN = "pilot-worker-test-token"
OPERATOR_TOKEN = "pilot-operator-test-token"


@pytest.fixture
async def pg_env(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pilot-test-settings-password")
    monkeypatch.setenv("WORKER_API_TOKEN", WORKER_TOKEN)
    monkeypatch.setenv("OPERATOR_TOKEN", OPERATOR_TOKEN)
    monkeypatch.setenv("REQUIRE_HUMAN_PUBLISH", "false")
    get_settings.cache_clear()

    engine = create_async_engine(POSTGRES_URL)
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(session_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(main_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(main_module, "engine", engine)
    try:
        async with app.router.lifespan_context(app):
            yield session_factory
    finally:
        await engine.dispose()
        get_settings.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("tone", ["negative", "neutral", "positive"])
async def test_postgres_operator_only_publication(pg_env, tone: str) -> None:
    marker = f"pilot-{uuid.uuid4().hex[:8]}"
    draft = f"Черновик для {marker}"
    worker_headers = {"X-Worker-Token": WORKER_TOKEN}
    operator_headers = {"X-Operator-Token": OPERATOR_TOKEN}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/reviews",
            json={"name": "Пилот", "text": f"Тестовый отзыв ({marker})"},
        )
        assert created.status_code == 201, created.text
        review_id = created.json()["id"]
        review_url = f"/api/reviews/{review_id}"
        worker_url = f"/api/worker/reviews/{review_id}"
        operator_url = f"/api/operator/reviews/{review_id}"

        claim = await client.post(f"{worker_url}/claim", headers=worker_headers, json={"worker_id": "test-worker"})
        assert claim.status_code == 200, claim.text
        assert claim.json()["claimed"] is True
        other_worker = await client.post(
            f"{worker_url}/analyze",
            headers=worker_headers,
            json={"worker_id": "other-worker", "tone": tone, "response": "Другой черновик"},
        )
        assert other_worker.json()["reason"] == "claim_required"
        stored = await client.post(
            f"{worker_url}/analyze",
            headers=worker_headers,
            json={"worker_id": "test-worker", "tone": tone, "response": draft},
        )
        assert stored.status_code == 200, stored.text
        assert stored.json()["decision"] == "pending_review"

        public_feed = await client.get("/api/reviews")
        assert public_feed.status_code == 200
        assert all(item["id"] != review_id for item in public_feed.json())

        worker_publish = await client.patch(
            review_url, headers=worker_headers, json={"status": "processed", "response": draft}
        )
        assert worker_publish.status_code == 403

        worker_ops = await client.get("/api/operator/reviews", headers=worker_headers)
        assert worker_ops.status_code == 401

        async def confirm():
            return await client.patch(
                operator_url, headers=operator_headers, json={"status": "processed"}
            )

        first, second = await asyncio.gather(confirm(), confirm())
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["status"] == "processed"
        assert second.json()["status"] == "processed"

        for update in ({"response": "Правка от воркера"}, {"status": "pending"}):
            worker_update = await client.patch(review_url, headers=worker_headers, json=update)
            assert worker_update.status_code == 403

        public_after = await client.get("/api/reviews")
        published = [item for item in public_after.json() if item["id"] == review_id]
        assert len(published) == 1
        assert published[0]["response"] == draft

    async with pg_env() as session:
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
