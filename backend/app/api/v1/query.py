from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from uuid import UUID, uuid4

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SYSTEM_TENANT_ID, get_current_user, get_db
from app.schemas.rag import RagQueryRequest, RagQueryResponse
from app.services.identity import resolve_identity
from app.services.retrieval import RetrievalService

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

router = APIRouter(prefix="/query", tags=["query"])


@router.post("", response_model=RagQueryResponse, status_code=status.HTTP_200_OK)
async def query(
    request: RagQueryRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RagQueryResponse:
    """
    Submit a RAG query.
    
    This endpoint provides a contract for the RAG pipeline integration.
    The actual RAG pipeline implementation is separate and will be
    integrated through the service layer.
    
    The backend resolves the authenticated user's identity and permissions,
    then passes the trusted context to the RAG service.
    """
    if UUID(current_user.get("tenant_id", "")) == SYSTEM_TENANT_ID:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin cannot query tenant documents directly",
        )

    tenant_id = UUID(current_user["tenant_id"])
    user_id = UUID(current_user["sub"])
    identity = await resolve_identity(db, user_id, tenant_id)
    if not identity or not identity.is_active or identity.membership_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive or unauthorized tenant membership",
        )

    from rag.generation.llm_client import GroqClient
    from rag.ingestion.embedder import Embedder
    from rag.retrieval.prompt_builder import build_prompt

    request_id = uuid4()
    embedder = Embedder()
    q_vec_np = await asyncio.to_thread(embedder.embed_single, request.question)
    norm = float(np.linalg.norm(q_vec_np)) or 1.0
    q_vec = (q_vec_np / norm).tolist()

    retrieval_service = RetrievalService(db)
    authorized_chunks = await retrieval_service.hybrid_search_parents(
        identity, request.question, q_vec, k=10
    )

    if not authorized_chunks:
        return RagQueryResponse(
            answer="I couldn't find a supported answer in the documents available to you.",
            citations=[],
            request_id=request_id,
            conversation_id=request.conversation_id,
            status="no_results",
            no_answer_reason="No authorized chunks matched the query",
        )

    rechecked_citations = await retrieval_service.build_authorized_citations(
        identity, authorized_chunks
    )

    context_parts = []
    for idx, item in enumerate(authorized_chunks, start=1):
        sec = item.chunk.section or "Section"
        context_parts.append(f"[{idx}] Document: {item.document.title} | Section: {sec}\n{item.chunk.content}")
    context = "\n\n---\n\n".join(context_parts)
    prompt = build_prompt(context, request.question)

    llm_client = GroqClient()
    full_answer = ""
    async for token in llm_client.generate(prompt):
        full_answer += token

    return RagQueryResponse(
        answer=full_answer.strip() or "I couldn't find a supported answer in the documents available to you.",
        citations=rechecked_citations,
        request_id=request_id,
        conversation_id=request.conversation_id,
        status="ok",
    )


@router.post("/stream")
async def query_stream(
    request: RagQueryRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Stream a RAG query response.
    
    This endpoint provides a streaming contract for the RAG pipeline integration.
    The actual streaming implementation will be added when the RAG pipeline is ready.
    """
    if UUID(current_user.get("tenant_id", "")) == SYSTEM_TENANT_ID:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin cannot query tenant documents directly",
        )

    tenant_id = UUID(current_user["tenant_id"])
    user_id = UUID(current_user["sub"])
    identity = await resolve_identity(db, user_id, tenant_id)
    if not identity or not identity.is_active or identity.membership_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive or unauthorized tenant membership",
        )

    from fastapi.responses import StreamingResponse
    import json
    
    async def generate():
        # Placeholder for streaming implementation
        chunk = {
            "delta": "RAG streaming service is not yet configured. ",
            "request_id": str(uuid4()),
            "conversation_id": str(request.conversation_id) if request.conversation_id else None,
            "done": False,
        }
        yield f"data: {json.dumps(chunk)}\n\n"
        
        chunk = {
            "delta": "This endpoint provides the contract for RAG pipeline integration.",
            "request_id": str(uuid4()),
            "conversation_id": str(request.conversation_id) if request.conversation_id else None,
            "done": True,
        }
        yield f"data: {json.dumps(chunk)}\n\n"
    
    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
    )