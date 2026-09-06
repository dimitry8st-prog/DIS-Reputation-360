import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.routes import router
from app.db.base import Base
from app.db.session import engine
from app.models import Review  # noqa: F401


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
