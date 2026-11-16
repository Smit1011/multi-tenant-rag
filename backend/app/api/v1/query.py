from __future__ import annotations

from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.schemas.rag import RagQueryRequest, RagQueryResponse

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
    # Verify user is authenticated (get_current_user already does this)
    # The current_user dict contains the resolved identity with tenant context
    
    # TODO: Integrate with actual RAG service
    # For now, return a placeholder response indicating the service is not yet configured
    
    request_id = uuid4()
    
    return RagQueryResponse(
        answer="RAG query service is not yet configured. This endpoint provides the contract for the RAG pipeline integration.",
        citations=[],
        request_id=request_id,
        conversation_id=request.conversation_id,
        status="not_configured",
        no_answer_reason="RAG service not yet integrated",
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