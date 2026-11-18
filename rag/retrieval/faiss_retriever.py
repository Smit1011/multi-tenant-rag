from typing import List, Dict, Any
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.retrieval.acl_filter import filter_chunks, QueryIdentity

class FAISSRetriever:
    def __init__(self, index_dir, embedder: Embedder):
        self.indexer = FAISSIndexer(index_dir, embedder.dimension)
        self.embedder = embedder

    def retrieve(self, query: str, identity: QueryIdentity, k: int = 5, search_k: int = 50) -> tuple[List[Dict[str, Any]], int]:
        query_vector = self.embedder.embed_single(query)
        candidates = self.indexer.search(query_vector, k=search_k)
        authorized, blocked = filter_chunks(candidates, identity, k)
        return authorized, blocked