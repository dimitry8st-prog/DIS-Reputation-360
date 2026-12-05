from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import get_db_session
from app.schemas import (
    PipelineAnalysisRequest,
    PipelineClaimRequest,
    PipelineClaimResponse,
    PipelineNotifyRequest,
    ReviewRead,
)
from app.services.pipeline import claim_review, complete_analysis, mark_notified


router = APIRouter(prefix="/api/worker")


def require_worker(token: str | None) -> None:
    settings = get_settings()
    if not token or token != settings.worker_api_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid worker token.")


@router.post("/reviews/{review_id}/claim", response_model=PipelineClaimResponse)
async def claim_review_for_processing(
    review_id: int,
    payload: PipelineClaimRequest,
    session: AsyncSession = Depends(get_db_session),
    x_worker_token: str | None = Header(default=None),
) -> PipelineClaimResponse:
    require_worker(x_worker_token)
    result = await claim_review(session, review_id, payload.worker_id)
    if result.get("reason") == "not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found.")
    return PipelineClaimResponse.model_validate(result)


@router.post("/reviews/{review_id}/analyze")
async def complete_review_analysis(
    review_id: int,
    payload: PipelineAnalysisRequest,
    session: AsyncSession = Depends(get_db_session),
    x_worker_token: str | None = Header(default=None),
) -> dict:
    require_worker(x_worker_token)
    result = await complete_analysis(
        session,
        review_id,
        payload.worker_id,
        payload.tone,
        payload.response,
    )
    review = result.pop("review", None)
    if review is not None:
        result["review"] = ReviewRead.model_validate(review).model_dump(mode="json")
    return result


@router.post("/reviews/{review_id}/notify")
async def mark_review_notified(
    review_id: int,
    payload: PipelineNotifyRequest,
    session: AsyncSession = Depends(get_db_session),
    x_worker_token: str | None = Header(default=None),
) -> dict:
    require_worker(x_worker_token)
    return await mark_notified(session, review_id, payload.worker_id)
