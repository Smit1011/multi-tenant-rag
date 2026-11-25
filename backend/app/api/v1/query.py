from __future__ import annotations

from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SYSTEM_TENANT_ID, get_current_user, get_db
from app.schemas.rag import RagQueryRequest, RagQueryResponse
from app.services.identity import resolve_identity
from app.services.retrieval import RetrievalService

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

    retrieval_service = RetrievalService(db)
    candidates = await retrieval_service.query_candidate_chunks(identity)
    authorized_chunks = await retrieval_service.filter_authorized_chunks(identity, candidates)
    rechecked_citations = await retrieval_service.build_authorized_citations(
        identity, authorized_chunks
    )

    request_id = uuid4()

    return RagQueryResponse(
        answer="RAG query service is not yet configured. This endpoint provides the contract for the RAG pipeline integration.",
        citations=[],
        request_id=request_id,
        conversation_id=request.conversation_id,
        status="not_configured",
        no_answer_reason=(
            "No authorized documents available"
            if not rechecked_citations
            else "RAG service not yet integrated"
        ),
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