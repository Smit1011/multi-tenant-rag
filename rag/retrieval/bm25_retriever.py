from typing import List, Dict, Any, Optional
import numpy as np
from rag.ingestion.embedder import Embedder
from rag.retrieval.bm25_indexer import BM25Indexer
from rag.retrieval.acl_filter import filter_chunks, QueryIdentity


class BM25Retriever:
    def __init__(self, index_dir: Path):
        self.indexer = BM25Indexer(index_dir)

    def retrieve(self, query: str, identity: QueryIdentity, k: int = 10, search_k: Optional[int] = None) -> tuple[List[Dict[str, Any]], int]:
        filtered_indices = self._metadata_filter(identity, search_k)

        if not filtered_indices:
            return [], 0

        query_tokens = self.indexer._tokenize(query)
        effective_search_k = search_k if search_k is not None else len(filtered_indices)
        candidates = self.indexer.search_filtered(query_tokens, filtered_indices, effective_search_k)

        authorized, blocked = filter_chunks(candidates, identity, k)

        for i, chunk in enumerate(authorized):
            chunk['retrieval_method'] = 'bm25'
            chunk['chunk_num'] = i + 1

        return authorized, blocked

    def _metadata_filter(self, identity: QueryIdentity, max_candidates: Optional[int] = None) -> List[int]:
        filtered = []
        limit = max_candidates if max_candidates is not None else len(self.indexer.metadata)
        for i, meta in enumerate(self.indexer.metadata):
            if self._metadata_matches_identity(meta, identity):
                filtered.append(i)
                if len(filtered) >= limit:
                    break
        return filtered

    def _metadata_matches_identity(self, meta: Dict[str, Any], identity: QueryIdentity) -> bool:
        if meta.get('tenant_id') != identity.tenant_id:
            if meta.get('sensitivity', 0) != 0:
                return False

        if meta.get('sensitivity', 0) > identity.clearance:
            return False

        allowed_roles = meta.get('allowed_roles', [])
        sensitivity = meta.get('sensitivity', 0)

        if sensitivity in [0, 1]:
            default_roles = ["member", "admin", "owner"]
            effective_roles = meta.get('allowed_roles', []) or default_roles
        elif sensitivity == 2:
            if identity.clearance >= 2:
                effective_roles = ["member", "admin", "owner"]
            else:
                effective_roles = meta.get('allowed_roles', [])
        elif sensitivity == 3:
            if identity.clearance >= 3:
                effective_roles = ["member", "admin", "owner"]
            else:
                effective_roles = meta.get('allowed_roles', [])
        else:
            effective_roles = meta.get('allowed_roles', [])

        if effective_roles and identity.role not in effective_roles:
            allowed_groups = meta.get('allowed_groups', [])
            if not (allowed_groups and any(g in allowed_groups for g in identity.groups)):
                return False

        return True