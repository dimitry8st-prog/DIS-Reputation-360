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
from app.services.pipeline import (
    ensure_processing_started,
    publish_review,
    sync_processing_from_review,
)
from app.services.security import client_ip, is_reserved_ai_name, review_limiter


BASE_DIR = Path(__file__).resolve().parents[1]
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
router = APIRouter()


def has_worker_access(token: str | None) -> bool:
    settings = get_settings()
    return bool(token) and token == settings.worker_api_token


def has_operator_access(operator_token: str | None, worker_token: str | None) -> bool:
    settings = get_settings()
    expected = settings.operator_access_token
    if not expected:
        return False
    if operator_token and operator_token == expected:
        return True
    # In production the worker key must not unlock the operator panel.
    if settings.is_production:
        return False
    return bool(worker_token) and worker_token == expected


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


def is_system_ai_review(review: Review) -> bool:
    return is_reserved_ai_name(review.name)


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
    x_operator_token: str | None = Header(default=None),
) -> list[ReviewRead]:
    result = await session.execute(select(Review).order_by(Review.created_at.desc(), Review.id.desc()))
    reviews = list(result.scalars().all())
    if has_worker_access(x_worker_token) or has_operator_access(x_operator_token, x_worker_token):
        return [ReviewRead.model_validate(review) for review in reviews]
    # Public feed: only published items; drafts stay invisible.
    return [to_public_review(review) for review in reviews if review.status == ReviewStatus.PROCESSED]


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
    worker_ok = has_worker_access(x_worker_token)
    operator_ok = has_operator_access(x_operator_token, x_worker_token)
    if not worker_ok and not operator_ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid worker token.")

    settings = get_settings()
    if settings.is_production and not operator_ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Use the worker pipeline to save drafts. Review updates require an operator.",
        )

    review = await session.get(Review, review_id)
    if review is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found.")

    if (
        settings.human_publish_required
        and payload.status == ReviewStatus.PROCESSED
        and not operator_ok
        and not is_system_ai_review(review)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Worker token cannot publish customer reviews.",
        )

    source = "worker" if worker_ok and not operator_ok else "web"
    operator_id = "operator" if operator_ok else ("worker" if is_system_ai_review(review) else None)

    if payload.status == ReviewStatus.PROCESSED:
        publish_result = await publish_review(
            session,
            review_id,
            response_text=payload.response if payload.response is not None else review.response,
            tone=payload.tone or review.tone,
            source=source,
            operator_id=operator_id,
            claim=True,
        )
        if publish_result["reason"] == "empty_draft" and is_system_ai_review(review):
            # System AI rows may finalize without a customer-facing draft.
            publish_result = await publish_review(
                session,
                review_id,
                response_text=payload.response or review.response or review.text or "OK",
                tone=payload.tone or review.tone,
                source=source,
                operator_id=operator_id,
                claim=True,
            )
        if not publish_result["ok"] and publish_result["reason"] == "empty_draft":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Draft response is required before publish.",
            )
        await session.commit()
        published = publish_result["review"]
        assert published is not None
        await session.refresh(published)
        return published

    apply_review_update(review, payload)
    await sync_processing_from_review(
        session,
        review,
        payload,
        source=source,
        operator_id=operator_id,
    )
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

    if payload.status == ReviewStatus.PROCESSED:
        publish_result = await publish_review(
            session,
            review_id,
            response_text=payload.response,
            tone=payload.tone,
            source="web",
            operator_id="operator",
            claim=True,
        )
        if publish_result["reason"] == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found.")
        if publish_result["reason"] == "empty_draft":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Draft response is required before publish.",
            )
        await session.commit()
        review = publish_result["review"]
        assert review is not None
        await session.refresh(review)
        return review

    review = await session.get(Review, review_id)
    if review is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found.")

    apply_review_update(review, payload)
    await sync_processing_from_review(session, review, payload, source="web", operator_id="operator")
    await session.commit()
    await session.refresh(review)
    return review
