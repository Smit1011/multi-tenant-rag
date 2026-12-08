from __future__ import annotations

from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class RagQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=5000)
    conversation_id: Optional[UUID] = None
    filters: Optional[dict] = None


class RagCitation(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    page: Optional[int] = None
    section: Optional[str] = None
    content: str
    score: float


class RagQueryResponse(BaseModel):
    answer: str
    citations: list[RagCitation]
    request_id: UUID
    conversation_id: Optional[UUID] = None
    status: str = "completed"
    no_answer_reason: Optional[str] = None


class RagStreamChunk(BaseModel):
    delta: str
    request_id: UUID
    conversation_id: Optional[UUID] = None
    done: bool = False
    citations: Optional[list[RagCitation]] = None