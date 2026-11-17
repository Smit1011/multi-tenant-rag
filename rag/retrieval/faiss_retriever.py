from dataclasses import dataclass
from typing import List, Dict, Any, Optional
import numpy as np
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer

@dataclass
class Identity:
    user_id: str
    tenant_id: str
    role: str
    clearance: int
    groups: List[str]

class FAISSRetriever:
    def __init__(self, index_dir, embedder: Embedder):
        self.indexer = FAISSIndexer(index_dir, embedder.dimension)
        self.embedder = embedder

    def _check_access(self, chunk_meta: Dict[str, Any], identity: Identity) -> bool:
        chunk_tenant = chunk_meta.get('tenant_id', 'acme')
        tenant_match = chunk_tenant == identity.tenant_id
        if not tenant_match:
            return False

        sensitivity = chunk_meta.get('sensitivity', 0)
        if sensitivity > identity.clearance:
            return False

        allowed_roles = chunk_meta.get('allowed_roles', [])
        if allowed_roles and identity.role not in allowed_roles:
            return False

        allowed_groups = chunk_meta.get('allowed_groups', [])
        if allowed_groups and not any(g in allowed_groups for g in identity.groups):
            return False

        denied_users = chunk_meta.get('denied_users', [])
        if identity.user_id in denied_users:
            return False

        return True

    def retrieve(self, query: str, identity: Identity, k: int = 10, search_k: int = 50) -> List[Dict[str, Any]]:
        query_vector = self.embedder.embed_single(query)
        candidates = self.indexer.search(query_vector, k=search_k)
        
        authorized = []
        for chunk in candidates:
            if self._check_access(chunk, identity):
                authorized.append(chunk)
                if len(authorized) >= k:
                    break
        
        return authorized

    def search_raw(self, query: str, k: int = 50) -> List[Dict[str, Any]]:
        query_vector = self.embedder.embed_single(query)
        return self.indexer.search(query_vector, k=k)