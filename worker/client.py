import logging

import httpx

from config import get_settings
from models import (
    PipelineClaimResult,
    RemoteReview,
    ReviewCreatePayload,
    ReviewStatus,
    ReviewTone,
    ReviewUpdatePayload,
)


logger = logging.getLogger("worker.client")
settings = get_settings()


class ReviewSiteClient:
    def __init__(self) -> None:
        self._base_url = settings.target_site_url.rstrip("/")
        self._worker_headers = {"X-Worker-Token": settings.worker_api_token}

    async def check_site(self) -> None:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(f"{self._base_url}/")
            response.raise_for_status()

    async def fetch_reviews(self) -> list[RemoteReview]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(f"{self._base_url}/api/reviews", headers=self._worker_headers)
            response.raise_for_status()
        payload = response.json()
        return [RemoteReview.model_validate(item) for item in payload]

    async def fetch_new_reviews(self) -> list[RemoteReview]:
        reviews = await self.fetch_reviews()
        return [review for review in reviews if review.status == ReviewStatus.NEW]

    async def create_review(self, payload: ReviewCreatePayload) -> RemoteReview:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{self._base_url}/api/reviews",
                json=payload.model_dump(mode="json", exclude_none=True),
            )
            response.raise_for_status()
        logger.info("Created reply review for parent id=%s", payload.parent_id)
        return RemoteReview.model_validate(response.json())

    async def update_review(self, review_id: int, payload: ReviewUpdatePayload) -> RemoteReview:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.patch(
                f"{self._base_url}/api/reviews/{review_id}",
                headers=self._worker_headers,
                json=payload.model_dump(mode="json", exclude_none=True),
            )
            response.raise_for_status()
        logger.info("Review id=%s updated on target site", review_id)
        return RemoteReview.model_validate(response.json())

    async def operator_update_review(self, review_id: int, payload: ReviewUpdatePayload) -> RemoteReview:
        if settings.is_production:
            raise RuntimeError("Production review updates must use the operator panel.")
        headers = {**self._worker_headers, "X-Operator-Token": settings.operator_access_token}
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.patch(
                f"{self._base_url}/api/operator/reviews/{review_id}",
                headers=headers,
                json=payload.model_dump(mode="json", exclude_none=True),
            )
            response.raise_for_status()
        logger.info("Review id=%s updated by operator path", review_id)
        return RemoteReview.model_validate(response.json())

    async def claim_review(self, review_id: int, worker_id: str) -> PipelineClaimResult:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{self._base_url}/api/worker/reviews/{review_id}/claim",
                headers=self._worker_headers,
                json={"worker_id": worker_id},
            )
            response.raise_for_status()
        return PipelineClaimResult.model_validate(response.json())

    async def complete_analysis(
        self,
        review_id: int,
        worker_id: str,
        tone: ReviewTone,
        response_text: str,
    ) -> dict:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{self._base_url}/api/worker/reviews/{review_id}/analyze",
                headers=self._worker_headers,
                json={"worker_id": worker_id, "tone": tone.value, "response": response_text},
            )
            response.raise_for_status()
        logger.info("Review id=%s analysis stored on target site", review_id)
        return response.json()

    async def mark_notified(self, review_id: int, worker_id: str) -> dict:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{self._base_url}/api/worker/reviews/{review_id}/notify",
                headers=self._worker_headers,
                json={"worker_id": worker_id},
            )
            response.raise_for_status()
        return response.json()
