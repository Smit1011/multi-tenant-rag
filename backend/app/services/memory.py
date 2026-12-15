from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, ConversationMessage

DEFAULT_WINDOW_K = 3


class ConversationMemoryService:
    """Tenant- and user-isolated sliding window conversation memory (default k=3)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_or_create_conversation(
        self,
        tenant_id: UUID,
        user_id: UUID,
        conversation_id: Optional[UUID],
        title_hint: str,
    ) -> Conversation:
        if conversation_id is not None:
            stmt = select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.tenant_id == tenant_id,
                Conversation.user_id == user_id,
                Conversation.deleted_at.is_(None),
            )
            existing = (await self.db.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                return existing

        conv = Conversation(
            tenant_id=tenant_id,
            user_id=user_id,
            title=(title_hint or "New Conversation").strip()[:255],
        )
        self.db.add(conv)
        await self.db.flush()
        return conv

    async def get_last_k_turns(
        self,
        conversation_id: UUID,
        tenant_id: UUID,
        user_id: UUID,
        clearance: int,
        k: int = DEFAULT_WINDOW_K,
    ) -> list[dict[str, str]]:
        """Fetch last k turns in chronological order, excluding turns above current clearance."""
        stmt = (
            select(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.tenant_id == tenant_id,
                ConversationMessage.user_id == user_id,
                ConversationMessage.max_sensitivity <= clearance,
            )
            .order_by(ConversationMessage.turn_index.desc())
            .limit(k)
        )
        rows = list((await self.db.execute(stmt)).scalars().all())
        rows.reverse()
        return [{"question": r.question, "answer": r.answer} for r in rows]

    async def append_turn(
        self,
        conversation_id: UUID,
        tenant_id: UUID,
        user_id: UUID,
        question: str,
        answer: str,
        cited_chunk_ids: list[UUID],
        max_sensitivity: int,
    ) -> ConversationMessage:
        """Persist one Q&A turn sequentially and bump conversation updated_at."""
        last_turn = (
            await self.db.execute(
                select(func.coalesce(func.max(ConversationMessage.turn_index), 0)).where(
                    ConversationMessage.conversation_id == conversation_id,
                    ConversationMessage.tenant_id == tenant_id,
                )
            )
        ).scalar_one()

        msg = ConversationMessage(
            conversation_id=conversation_id,
            tenant_id=tenant_id,
            user_id=user_id,
            turn_index=int(last_turn) + 1,
            question=question,
            answer=answer,
            cited_chunk_ids=cited_chunk_ids,
            max_sensitivity=max(0, min(3, int(max_sensitivity))),
        )
        self.db.add(msg)

        conv = await self.db.get(Conversation, conversation_id)
        if conv is not None and conv.tenant_id == tenant_id:
            conv.updated_at = datetime.now(timezone.utc)

        await self.db.flush()
        return msg
