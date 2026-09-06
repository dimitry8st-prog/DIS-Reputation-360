import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.pipeline import router as pipeline_router
from app.api.routes import router
from app.db.base import Base
from app.db.session import AsyncSessionLocal, engine
from app.models import Review, ReviewEvent, ReviewProcessing  # noqa: F401


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Initializing database schema")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS tone VARCHAR(32)"))
        await connection.execute(text("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS parent_id INTEGER"))
        await connection.execute(text("ALTER TABLE reviews ADD COLUMN IF NOT EXISTS claimed BOOLEAN NOT NULL DEFAULT FALSE"))
        await connection.execute(text("ALTER TYPE review_status ADD VALUE IF NOT EXISTS 'PENDING'"))
    yield


app = FastAPI(title="Reviews App", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.include_router(router)
app.include_router(pipeline_router)


@app.get("/health")
async def health() -> JSONResponse:
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        database = "ok"
        code = 200
        status_value = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.exception("Health check failed: %s", exc)
        database = "error"
        code = 503
        status_value = "error"

    return JSONResponse(
        status_code=code,
        content={"status": status_value, "api": "ok", "database": database},
    )
