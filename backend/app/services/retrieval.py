from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional, Sequence
from uuid import UUID

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import and_, cast, func, not_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chunk import Chunk
from app.models.document import Document, DocumentStatus
from app.schemas.rag import RagCitation
from app.services.identity import IdentityContext, resolve_identity
from app.services.policy import PolicyEvaluator


@dataclass(slots=True)
class AuthorizedChunk:
    chunk: Chunk
    document: Document
    score: float = 0.0


RerankFn = Callable[[str, list[AuthorizedChunk]], Awaitable[list[AuthorizedChunk]]]
GenerateFn = Callable[[str, list[AuthorizedChunk]], Awaitable[str]]


class RetrievalService:
    """ACL-enforced chunk retrieval and RAG pipeline orchestration."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.policy = PolicyEvaluator(db)

    async def _build_acl_conditions(self, identity: IdentityContext) -> list:
        """Build shared SQL-level ACL, tenant, and child-chunk pre-filter conditions."""
        user_group_ids = await self.policy._get_user_group_ids(
            identity.user_id, identity.tenant_id
        )

        conditions = [
            Chunk.tenant_id == identity.tenant_id,
            Chunk.is_parent.is_(False),
            Chunk.embedding.is_not(None),
            Document.tenant_id == identity.tenant_id,
            Document.deleted_at.is_(None),
            Document.status == DocumentStatus.ready.value,
            Chunk.sensitivity <= identity.clearance,
            not_(Chunk.denied_users.contains([identity.user_id])),
        ]

        is_admin = any(r in ("admin", "owner") for r in (identity.roles or []))
        if not is_admin:
            allow_clauses = [Chunk.allowed_users.contains([identity.user_id])]
            if user_group_ids:
                allow_clauses.append(Chunk.allowed_groups.overlap(user_group_ids))
            if identity.roles:
                allow_clauses.append(Chunk.allowed_roles.overlap(identity.roles))
            conditions.append(or_(*allow_clauses))

        return conditions

    async def query_candidate_chunks(
        self,
        identity: IdentityContext,
        limit: int = 50,
    ) -> list[tuple[Chunk, Document]]:
        """Query tenant-scoped, clearance-filtered, non-deleted candidate chunks from DB."""
        if not identity.is_active or identity.membership_status != "active":
            return []

        conditions = await self._build_acl_conditions(identity)
        stmt = (
            select(Chunk, Document)
            .join(Document, Document.id == Chunk.document_id)
            .where(and_(*conditions))
            .limit(limit)
        )
        result = await self.db.execute(stmt)
        return list(result.all())

    async def hybrid_search_parents(
        self,
        identity: IdentityContext,
        query_text: str,
        query_embedding: list[float],
        k: int = 10,
        candidate_limit: int = 25,
        rrf_k: int = 60,
    ) -> list[AuthorizedChunk]:
        """Run ACL-filtered pgvector + tsvector RRF search on child chunks and deduplicate by parent_id."""
        if not identity.is_active or identity.membership_status != "active":
            return []

        conditions = await self._build_acl_conditions(identity)

        bind = self.db.get_bind() if hasattr(self.db, "get_bind") else None
        dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
        if dialect_name == "postgresql":
            await self.db.execute(text("SET LOCAL hnsw.ef_search = 100"))
            await self.db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))

        halfvec_col = cast(Chunk.embedding, HALFVEC(2560))
        halfvec_query = cast(query_embedding, HALFVEC(2560))

        vec_stmt = (
            select(Chunk, Document)
            .join(Document, Document.id == Chunk.document_id)
            .where(and_(*conditions))
            .order_by(halfvec_col.cosine_distance(halfvec_query))
            .limit(candidate_limit)
        )
        vec_rows = list((await self.db.execute(vec_stmt)).all())

        tokens = re.findall(r"\w+", query_text)
        if tokens:
            ts_query = func.to_tsquery("english", " | ".join(tokens))
        else:
            ts_query = func.websearch_to_tsquery("english", query_text)
        lex_stmt = (
            select(Chunk, Document)
            .join(Document, Document.id == Chunk.document_id)
            .where(and_(*conditions, Chunk.tsv.is_not(None), Chunk.tsv.op("@@")(ts_query)))
            .order_by(func.ts_rank_cd(Chunk.tsv, ts_query).desc())
            .limit(candidate_limit)
        )
        lex_rows = list((await self.db.execute(lex_stmt)).all())

        rrf_scores: dict[UUID, float] = {}
        pair_by_id: dict[UUID, tuple[Chunk, Document]] = {}
        for rank, (chunk, doc) in enumerate(vec_rows, start=1):
            rrf_scores[chunk.id] = rrf_scores.get(chunk.id, 0.0) + 1.0 / (rrf_k + rank)
            pair_by_id[chunk.id] = (chunk, doc)
        for rank, (chunk, doc) in enumerate(lex_rows, start=1):
            rrf_scores[chunk.id] = rrf_scores.get(chunk.id, 0.0) + 1.0 / (rrf_k + rank)
            pair_by_id[chunk.id] = (chunk, doc)

        ranked_candidates = [
            (pair_by_id[cid][0], pair_by_id[cid][1], score)
            for cid, score in sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)
        ]
        authorized = await self.filter_authorized_chunks(identity, ranked_candidates)

        # Resolve child -> parent content and deduplicate by parent_id
        parent_ids = [a.chunk.parent_id for a in authorized if a.chunk.parent_id is not None]
        parents_by_id: dict[UUID, Chunk] = {}
        if parent_ids:
            p_rows = (
                await self.db.execute(select(Chunk).where(Chunk.id.in_(parent_ids)))
            ).scalars().all()
            parents_by_id = {p.id: p for p in p_rows}

        deduped: list[AuthorizedChunk] = []
        seen_parents: set[UUID] = set()
        for item in authorized:
            pid = item.chunk.parent_id or item.chunk.id
            if pid in seen_parents:
                continue
            seen_parents.add(pid)
            resolved_chunk = parents_by_id.get(pid, item.chunk)
            deduped.append(AuthorizedChunk(chunk=resolved_chunk, document=item.document, score=item.score))
            if len(deduped) >= k:
                break

        return deduped

    async def filter_authorized_chunks(
        self,
        identity: Optional[IdentityContext],
        candidates: Sequence[tuple[Chunk, Document, float] | tuple[Chunk, Document]],
    ) -> list[AuthorizedChunk]:
        """Strictly enforce document + chunk ACLs before reranking, context assembly, or LLM."""
        if identity is None:
            return []

        authorized: list[AuthorizedChunk] = []
        for item in candidates:
            if len(item) == 3:
                chunk, document, score = item
            else:
                chunk, document = item
                score = 0.0

            if document.deleted_at is not None:
                continue

            doc_res = await self.policy.evaluate_document_access(identity, document)
            if not doc_res.allowed:
                continue

            is_admin = any(r in ("admin", "owner") for r in (identity.roles or []))
            if is_admin and identity.user_id not in (chunk.denied_users or []) and chunk.sensitivity <= identity.clearance:
                authorized.append(AuthorizedChunk(chunk=chunk, document=document, score=score))
                continue

            chunk_res = await self.policy.evaluate_chunk_access(identity, chunk)
            if not chunk_res.allowed:
                continue

            authorized.append(AuthorizedChunk(chunk=chunk, document=document, score=score))

        return authorized

    async def execute_authorized_rag(
        self,
        identity: Optional[IdentityContext],
        question: str,
        candidates: Sequence[tuple[Chunk, Document, float]],
        rerank_fn: Optional[RerankFn] = None,
        generate_fn: Optional[GenerateFn] = None,
    ) -> tuple[Optional[str], list[AuthorizedChunk]]:
        """Run RAG pipeline with ACL enforcement strictly BEFORE reranking and LLM generation."""
        # Step 1: Pre-filter with full ACL policy BEFORE reranking, context construction, or LLM
        authorized = await self.filter_authorized_chunks(identity, candidates)
        if not authorized:
            return None, []

        # Step 2: Rerank only authorized chunks
        ranked = await rerank_fn(question, authorized) if rerank_fn else authorized

        # Step 3: Build context & call LLM only with authorized, reranked chunks
        answer = await generate_fn(question, ranked) if generate_fn else None

        # Step 4: Post-retrieval authorization recheck before returning chunks
        rechecked = await self.recheck_authorized_chunks(identity, ranked)
        if not rechecked:
            return None, []
        return answer, rechecked

    async def recheck_authorized_chunks(
        self,
        identity: Optional[IdentityContext],
        chunks: Sequence[AuthorizedChunk],
    ) -> list[AuthorizedChunk]:
        """Re-verify fresh identity, document status, and ACLs immediately before returning chunks."""
        if identity is None or not chunks:
            return []

        fresh_identity = await resolve_identity(self.db, identity.user_id, identity.tenant_id)
        if not fresh_identity or not fresh_identity.is_active or fresh_identity.membership_status != "active":
            return []

        verified: list[AuthorizedChunk] = []
        for item in chunks:
            fresh_doc = await self.db.get(Document, item.document.id)
            if (
                not fresh_doc
                or fresh_doc.deleted_at is not None
                or fresh_doc.status != DocumentStatus.ready.value
            ):
                continue

            doc_res = await self.policy.evaluate_document_access(fresh_identity, fresh_doc)
            if not doc_res.allowed:
                continue

            chunk_res = await self.policy.evaluate_chunk_access(fresh_identity, item.chunk)
            if not chunk_res.allowed:
                continue

            verified.append(
                AuthorizedChunk(chunk=item.chunk, document=fresh_doc, score=item.score)
            )

        return verified

    async def build_authorized_citations(
        self,
        identity: Optional[IdentityContext],
        chunks: Sequence[AuthorizedChunk],
    ) -> list[RagCitation]:
        """Recheck authorization and convert authorized chunks into RagCitation payloads."""
        verified = await self.recheck_authorized_chunks(identity, chunks)
        return [
            RagCitation(
                chunk_id=item.chunk.id,
                document_id=item.document.id,
                document_title=item.document.title,
                page=item.chunk.page,
                section=item.chunk.section,
                content=item.chunk.content,
                score=item.score,
            )
            for item in verified
        ]
