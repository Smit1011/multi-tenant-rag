from typing import List, Dict, Any, Tuple, Optional
import tiktoken


class ContextBuilder:
    def __init__(self, max_tokens: int = 7500, content_resolver: Optional[Any] = None):
        self.max_tokens = max_tokens
        self.encoder = tiktoken.get_encoding("cl100k_base")
        self.content_resolver = content_resolver

    def build(self, chunks: List[Dict[str, Any]], method_label: str = "") -> Tuple[str, Dict[int, Dict[str, Any]]]:
        context_parts = []
        citation_map = {}
        token_count = 0
        cite_id = 1

        for chunk in chunks:
            content = chunk.get('content', '')
            doc_id = chunk.get('doc_id', 'unknown')
            section = chunk.get('section', 'Unknown')
            chunk_index = chunk.get('chunk_index', 0)
            chunk_num = chunk.get('chunk_num', cite_id)
            method = chunk.get('retrieval_method', method_label.lower())
            prefix = 'S' if method == 'semantic' else 'B'

            cite_marker = f"[{prefix}{chunk_num}]"
            chunk_text = f"{cite_marker} [DOC: {doc_id}] [SECTION: {section}] [METHOD: {method.upper()}]\n{content}\n"
            chunk_tokens = len(self.encoder.encode(chunk_text))

            if token_count + chunk_tokens > self.max_tokens:
                break

            context_parts.append(chunk_text)
            citation_map[cite_id] = {
                'doc_id': doc_id,
                'chunk_index': chunk_index,
                'section': section,
                'sensitivity': chunk.get('sensitivity', 0),
                'retrieval_method': method,
                'chunk_num': chunk_num
            }
            token_count += chunk_tokens
            cite_id += 1

        return "\n".join(context_parts), citation_map

    def _enrich_chunks(self, chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Enrich chunks with content from SQLite if resolver is available."""
        if self.content_resolver and chunks:
            return self.content_resolver.enrich(chunks)
        return chunks

    def build_separated(self, semantic_chunks: List[Dict[str, Any]], bm25_chunks: List[Dict[str, Any]]) -> Tuple[str, Dict[int, Dict[str, Any]]]:
        # Enrich BOTH lists with full content from SQLite
        semantic_chunks = self._enrich_chunks(semantic_chunks)
        bm25_chunks = self._enrich_chunks(bm25_chunks)

        sem_context, sem_citations = self.build(semantic_chunks, "semantic")
        bm25_context, bm25_citations = self.build(bm25_chunks, "bm25")

        combined_context = (
            "=== SEMANTIC SEARCH RESULTS ===\n"
            f"{sem_context}\n\n"
            "=== BM25 SEARCH RESULTS ===\n"
            f"{bm25_context}"
        )

        combined_citations = {}
        for cid, meta in sem_citations.items():
            combined_citations[cid] = meta
        for cid, meta in bm25_citations.items():
            combined_citations[cid + len(sem_citations)] = meta

        return combined_context, combined_citations