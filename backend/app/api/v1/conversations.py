from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SYSTEM_TENANT_ID, get_current_user, get_db
from app.db.session import set_tenant_context
from app.models.conversation import Conversation, ConversationMessage
from app.services.identity import IdentityContext, resolve_identity

router = APIRouter(prefix="/conversations", tags=["conversations"])


async def _require_active_chat_identity(
    current_user: dict,
    db: AsyncSession,
) -> IdentityContext:
    tenant_raw = current_user.get("tenant_id", "")
    if not tenant_raw or UUID(tenant_raw) == SYSTEM_TENANT_ID:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin cannot access tenant chat history",
        )
    tenant_id = UUID(tenant_raw)
    user_id = UUID(current_user["sub"])
    await set_tenant_context(db, tenant_id)
    identity = await resolve_identity(db, user_id, tenant_id)
    if not identity or not identity.is_active or identity.membership_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive or unauthorized tenant membership",
        )
    return identity


@router.get("", status_code=status.HTTP_200_OK)
async def list_conversations(
    skip: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List non-deleted conversations owned by the current user in the active tenant."""
    identity = await _require_active_chat_identity(current_user, db)
    base_filter = (
        Conversation.tenant_id == identity.tenant_id,
        Conversation.user_id == identity.user_id,
        Conversation.deleted_at.is_(None),
    )

    total = (
        await db.execute(select(func.count(Conversation.id)).where(*base_filter))
    ).scalar_one()

    rows = (
        await db.execute(
            select(Conversation)
            .where(*base_filter)
            .order_by(Conversation.updated_at.desc(), Conversation.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
    ).scalars().all()

    return {
        "conversations": [
            {
                "id": str(c.id),
                "title": c.title,
                "created_at": c.created_at.isoformat(),
                "updated_at": c.updated_at.isoformat(),
            }
            for c in rows
        ],
        "total": int(total),
    }


@router.get("/{conversation_id}/messages", status_code=status.HTTP_200_OK)
async def get_conversation_messages(
    conversation_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return chronological Q&A turns for a conversation owned by the current user."""
    identity = await _require_active_chat_identity(current_user, db)
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.tenant_id == identity.tenant_id,
                Conversation.user_id == identity.user_id,
                Conversation.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    messages = (
        await db.execute(
            select(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conv.id,
                ConversationMessage.tenant_id == identity.tenant_id,
                ConversationMessage.user_id == identity.user_id,
                ConversationMessage.max_sensitivity <= identity.clearance,
            )
            .order_by(ConversationMessage.turn_index.asc())
        )
    ).scalars().all()

    return {
        "conversation_id": str(conv.id),
        "title": conv.title,
        "messages": [
            {
                "id": str(m.id),
                "turn_index": m.turn_index,
                "question": m.question,
                "answer": m.answer,
                "max_sensitivity": m.max_sensitivity,
                "created_at": m.created_at.isoformat(),
            }
            for m in messages
        ],
    }


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Soft-delete a conversation owned by the current user."""
    identity = await _require_active_chat_identity(current_user, db)
    conv = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.tenant_id == identity.tenant_id,
                Conversation.user_id == identity.user_id,
                Conversation.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    conv.deleted_at = datetime.now(timezone.utc)
    await db.flush()
