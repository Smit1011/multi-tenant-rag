from typing import List, Dict, Any, Optional
import numpy as np
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.retrieval.acl_filter import filter_chunks, QueryIdentity

class FAISSRetriever:
    def __init__(self, index_dir, embedder: Embedder):
        self.indexer = FAISSIndexer(index_dir, embedder.dimension)
        self.embedder = embedder

    def retrieve(self, query: str, identity: QueryIdentity, k: int = 15, search_k: Optional[int] = None) -> tuple[List[Dict[str, Any]], int]:
        """
        Retrieve chunks using metadata-first filtering, then FAISS search.
        
        Strategy:
        1. Filter metadata by tenant + clearance + groups (before vector search)
        2. Search FAISS only on filtered vectors
        3. Apply ACL filter as final safety check
        """
        # 1. Embed query
        query_vector = self.embedder.embed_single(query)
        
        # 2. Get all metadata from indexer
        all_metadata = self.indexer.metadata
        
        # 3. Metadata filter - find indices of authorized chunks BEFORE vector search
        # search_k=None means search ALL authorized chunks
        filtered_indices = self._metadata_filter(identity, search_k)
        
        if not filtered_indices:
            return [], 0
        
        # 4. FAISS search only on filtered indices
        # If search_k is None, search all filtered indices
        effective_search_k = search_k if search_k is not None else len(filtered_indices)
        candidates = self.indexer.search_filtered(query_vector, filtered_indices, effective_search_k)
        
        # 5. ACL filter as final safety check
        authorized, blocked = filter_chunks(candidates, identity, k)
        
        return authorized, blocked
    
    def _metadata_filter(self, identity: QueryIdentity, max_candidates: Optional[int] = None) -> List[int]:
        """
        Filter metadata by tenant + clearance + groups BEFORE vector search.
        Returns list of FAISS indices that pass metadata filter.
        max_candidates=None means no limit (return all matching).
        """
        filtered = []
        limit = max_candidates if max_candidates is not None else len(self.indexer.metadata)
        for i, meta in enumerate(self.indexer.metadata):
            if self._metadata_matches_identity(meta, identity):
                filtered.append(i)
                if len(filtered) >= limit:
                    break
        return filtered
    
    def _metadata_matches_identity(self, meta: Dict[str, Any], identity: QueryIdentity) -> bool:
        """Check if chunk metadata matches user identity for retrieval."""
        # 1. Tenant isolation
        if meta.get('tenant_id') != identity.tenant_id:
            # Allow public (sensitivity=0) docs from other tenants
            if meta.get('sensitivity', 0) != 0:
                return False
        
        # 2. Sensitivity ceiling
        if meta.get('sensitivity', 0) > identity.clearance:
            return False
        
        # 3. Role/group allow check (loose check for retrieval, strict in ACL filter)
        # At retrieval time, we do a loose check to avoid missing authorized chunks
        allowed_roles = meta.get('allowed_roles', [])
        sensitivity = meta.get('sensitivity', 0)
        
        if sensitivity in [0, 1]:
            # Public/Internal: loose check - if any default role matches
            default_roles = ["member", "admin", "owner"]
            effective_roles = meta.get('allowed_roles', []) or default_roles
        elif sensitivity == 2:
            # Confidential: if clearance >= 2, allow default roles
            if identity.clearance >= 2:
                effective_roles = ["member", "admin", "owner"]
            else:
                effective_roles = meta.get('allowed_roles', [])
        elif sensitivity == 3:
            # Restricted: if clearance >= 3, allow default roles
            if identity.clearance >= 3:
                effective_roles = ["member", "admin", "owner"]
            else:
                effective_roles = meta.get('allowed_roles', [])
        else:
            effective_roles = meta.get('allowed_roles', [])
        
        if effective_roles and identity.role not in effective_roles:
            # Check if user's group matches
            allowed_groups = meta.get('allowed_groups', [])
            if not (allowed_groups and any(g in allowed_groups for g in identity.groups)):
                return False
        
        return True