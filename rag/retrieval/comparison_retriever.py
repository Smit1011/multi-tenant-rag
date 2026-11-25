from typing import List, Dict, Any, Optional
from pathlib import Path
from rag.ingestion.embedder import Embedder
from rag.retrieval.faiss_retriever import FAISSRetriever
from rag.retrieval.bm25_retriever import BM25Retriever
from rag.retrieval.acl_filter import QueryIdentity


class ComparisonRetriever:
    def __init__(self, index_dir, embedder: Embedder):
        self.semantic_retriever = FAISSRetriever(index_dir, embedder)
        # BM25 index is in sibling directory 'bm25_index'
        bm25_index_dir = Path(index_dir).parent / "bm25_index"
        self.bm25_retriever = BM25Retriever(bm25_index_dir)

    def retrieve(self, query: str, identity: QueryIdentity, k: int = 10, search_k: Optional[int] = None) -> Dict[str, Any]:
        sem_chunks, sem_blocked = self.semantic_retriever.retrieve(query, identity, k=k, search_k=search_k)
        bm25_chunks, bm25_blocked = self.bm25_retriever.retrieve(query, identity, k=k, search_k=search_k)

        for i, chunk in enumerate(sem_chunks):
            chunk['retrieval_method'] = 'semantic'
            chunk['chunk_num'] = i + 1

        return {
            "semantic": {
                "chunks": sem_chunks,
                "blocked": sem_blocked,
                "count": len(sem_chunks)
            },
            "bm25": {
                "chunks": bm25_chunks,
                "blocked": bm25_blocked,
                "count": len(bm25_chunks)
            }
        }