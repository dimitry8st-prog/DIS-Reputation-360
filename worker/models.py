from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class ReviewStatus(StrEnum):
    NEW = "new"
    PENDING = "pending"
    PROCESSED = "processed"


class ReviewTone(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"


class RemoteReview(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    parent_id: int | None = None
    name: str | None
    text: str
    status: ReviewStatus
    response: str | None = None
    tone: str | None = None
    claimed: bool = False
    created_at: datetime


class ReviewCreatePayload(BaseModel):
    parent_id: int | None = None
    name: str | None = None
    text: str


class ReviewUpdatePayload(BaseModel):
    status: ReviewStatus | None = None
    response: str | None = None
    tone: ReviewTone | None = None
    claimed: bool | None = None


class PipelineClaimResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    review_id: int
    claimed: bool
    reason: str
    pipeline_status: str = "new"
    tone: str | None = None
    ai_draft: str | None = None
    notified: bool = False
