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
from app.services.memory import DEFAULT_WINDOW_K, ConversationMemoryService
from app.services.retrieval import RetrievalService

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

router = APIRouter(prefix="/query", tags=["query"])


async def _condense_followup_question(
    llm_client,
    history: list[dict[str, str]],
    question: str,
) -> str:
    """Rewrite a follow-up question into a standalone search query using sliding window history."""
    if not history:
        return question
    turns = "\n".join(
        f"User: {t['question']}\nAssistant: {t['answer'][:300]}" for t in history
    )
    condense_prompt = (
        "Given the recent conversation and the follow-up question, rewrite the follow-up "
        "into a clear, standalone search query. Keep exact document names, IDs, and entities. "
        "Output ONLY the rewritten search query, nothing else.\n\n"
        f"Conversation:\n{turns}\n\n"
        f"Follow-up question: {question}\n\n"
        "Standalone search query:"
    )
    try:
        rewritten = ""
        async for token in llm_client.generate(condense_prompt):
            rewritten += token
        cleaned = rewritten.strip().strip('"').strip("'")
        return cleaned if cleaned else question
    except Exception:
        return question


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
    memory_svc = ConversationMemoryService(db)
    conv = await memory_svc.get_or_create_conversation(
        tenant_id=tenant_id,
        user_id=user_id,
        conversation_id=request.conversation_id,
        title_hint=request.question,
    )
    history = await memory_svc.get_last_k_turns(
        conversation_id=conv.id,
        tenant_id=tenant_id,
        user_id=user_id,
        clearance=identity.clearance,
        k=DEFAULT_WINDOW_K,
    )

    llm_client = GroqClient()
    search_query = await _condense_followup_question(llm_client, history, request.question)

    embedder = Embedder()
    q_vec_np = await asyncio.to_thread(embedder.embed_single, search_query)
    norm = float(np.linalg.norm(q_vec_np)) or 1.0
    q_vec = (q_vec_np / norm).tolist()

    retrieval_service = RetrievalService(db)
    authorized_chunks = await retrieval_service.hybrid_search_parents(
        identity, search_query, q_vec, k=10
    )

    if not authorized_chunks:
        refusal = "I couldn't find a supported answer in the documents available to you."
        await memory_svc.append_turn(
            conversation_id=conv.id,
            tenant_id=tenant_id,
            user_id=user_id,
            question=request.question,
            answer=refusal,
            cited_chunk_ids=[],
            max_sensitivity=0,
        )
        await db.commit()
        return RagQueryResponse(
            answer=refusal,
            citations=[],
            request_id=request_id,
            conversation_id=conv.id,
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
    prompt = build_prompt(context, request.question, history=history)

    full_answer = ""
    async for token in llm_client.generate(prompt):
        full_answer += token
    final_answer = (
        full_answer.strip()
        or "I couldn't find a supported answer in the documents available to you."
    )

    max_sens = max((item.chunk.sensitivity for item in authorized_chunks), default=0)
    await memory_svc.append_turn(
        conversation_id=conv.id,
        tenant_id=tenant_id,
        user_id=user_id,
        question=request.question,
        answer=final_answer,
        cited_chunk_ids=[c.chunk_id for c in rechecked_citations],
        max_sensitivity=max_sens,
    )
    await db.commit()

    return RagQueryResponse(
        answer=final_answer,
        citations=rechecked_citations,
        request_id=request_id,
        conversation_id=conv.id,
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