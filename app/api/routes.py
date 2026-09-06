from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import get_db_session
from app.models.review import Review, ReviewStatus
from app.schemas import ReviewCreate, ReviewRead, ReviewUpdate
from app.services.pipeline import ensure_processing_started, sync_processing_from_review
from app.services.security import client_ip, is_reserved_ai_name, review_limiter


BASE_DIR = Path(__file__).resolve().parents[1]
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
router = APIRouter()
settings = get_settings()


def has_worker_access(token: str | None) -> bool:
    return bool(token) and token == settings.worker_api_token


def has_operator_access(operator_token: str | None, worker_token: str | None) -> bool:
    expected = settings.operator_access_token
    return bool(expected) and (operator_token == expected or worker_token == expected)


def require_operator(operator_token: str | None, worker_token: str | None) -> None:
    if not has_operator_access(operator_token, worker_token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid operator token.")


def to_public_review(review: Review) -> ReviewRead:
    item = ReviewRead.model_validate(review)
    if review.status != ReviewStatus.PROCESSED:
        return item.model_copy(update={"response": None})
    return item


def apply_review_update(review: Review, payload: ReviewUpdate) -> Review:
    if payload.status is not None:
        review.status = payload.status
    if payload.response is not None:
        review.response = payload.response
    if payload.tone is not None:
        review.tone = payload.tone.value
    if payload.claimed is not None:
        review.claimed = payload.claimed
    return review


@router.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse("index.html", {"request": request})


@router.get("/operator", response_class=HTMLResponse)
async def operator_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse("operator.html", {"request": request})


@router.get("/api/reviews", response_model=list[ReviewRead])
async def list_reviews(
    session: AsyncSession = Depends(get_db_session),
    x_worker_token: str | None = Header(default=None),
) -> list[ReviewRead]:
    result = await session.execute(select(Review).order_by(Review.created_at.desc(), Review.id.desc()))
    reviews = list(result.scalars().all())
    if has_worker_access(x_worker_token):
        return [ReviewRead.model_validate(review) for review in reviews]
    return [to_public_review(review) for review in reviews]


@router.post("/api/reviews", response_model=ReviewRead, status_code=status.HTTP_201_CREATED)
async def create_review(
    request: Request,
    payload: ReviewCreate,
    session: AsyncSession = Depends(get_db_session),
) -> Review:
    if not payload.text.strip():
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Review text is required.")

    if is_reserved_ai_name(payload.name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Это имя зарезервировано для системных ответов.",
        )

    ip_address = client_ip(
        request.client.host if request.client else None,
        request.headers.get("x-forwarded-for"),
    )
    if not review_limiter.allow(ip_address):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Слишком много отзывов. Подождите минуту и попробуйте снова.",
        )

    if payload.parent_id is not None:
        parent_review = await session.get(Review, payload.parent_id)
        if parent_review is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent review not found.")

    review = Review(
        parent_id=payload.parent_id,
        name=payload.name,
        text=payload.text,
        status=ReviewStatus.NEW,
    )
    session.add(review)
    await session.flush()
    await ensure_processing_started(session, review)
    await session.commit()
    await session.refresh(review)
    return review


@router.patch("/api/reviews/{review_id}", response_model=ReviewRead)
async def update_review(
    review_id: int,
    payload: ReviewUpdate,
    session: AsyncSession = Depends(get_db_session),
    x_worker_token: str | None = Header(default=None),
    x_operator_token: str | None = Header(default=None),
) -> Review:
    if not has_worker_access(x_worker_token) and not has_operator_access(x_operator_token, x_worker_token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid worker token.")

    review = await session.get(Review, review_id)
    if review is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found.")

    apply_review_update(review, payload)
    await sync_processing_from_review(session, review, payload, source="worker")
    await session.commit()
    await session.refresh(review)
    return review


@router.get("/api/operator/reviews", response_model=list[ReviewRead])
async def list_operator_reviews(
    session: AsyncSession = Depends(get_db_session),
    x_operator_token: str | None = Header(default=None),
    x_worker_token: str | None = Header(default=None),
) -> list[ReviewRead]:
    require_operator(x_operator_token, x_worker_token)
    result = await session.execute(select(Review).order_by(Review.created_at.desc(), Review.id.desc()))
    return [ReviewRead.model_validate(review) for review in result.scalars().all()]


@router.patch("/api/operator/reviews/{review_id}", response_model=ReviewRead)
async def update_operator_review(
    review_id: int,
    payload: ReviewUpdate,
    session: AsyncSession = Depends(get_db_session),
    x_operator_token: str | None = Header(default=None),
    x_worker_token: str | None = Header(default=None),
) -> Review:
    require_operator(x_operator_token, x_worker_token)
    review = await session.get(Review, review_id)
    if review is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found.")

    apply_review_update(review, payload)
    await sync_processing_from_review(session, review, payload, source="web", operator_id="operator")
    await session.commit()
    await session.refresh(review)
    return review
