from typing import List, Dict, Any, Tuple
import tiktoken

class ContextBuilder:
    def __init__(self, max_tokens: int = 7500):
        self.max_tokens = max_tokens
        self.encoder = tiktoken.get_encoding("cl100k_base")

    def build(self, chunks: List[Dict[str, Any]]) -> Tuple[str, Dict[int, Dict[str, Any]]]:
        context_parts = []
        citation_map = {}
        token_count = 0
        cite_id = 1

        for chunk in chunks:
            content = chunk.get('content', '')
            doc_id = chunk.get('doc_id', 'unknown')
            section = chunk.get('section', 'Unknown')
            chunk_index = chunk.get('chunk_index', 0)

            cite_marker = f"[{cite_id}]"
            chunk_text = f"{cite_marker} [DOC: {doc_id}] [SECTION: {section}]\n{content}\n"
            chunk_tokens = len(self.encoder.encode(chunk_text))

            if token_count + chunk_tokens > self.max_tokens:
                break

            context_parts.append(chunk_text)
            citation_map[cite_id] = {
                'doc_id': doc_id,
                'chunk_index': chunk_index,
                'section': section,
                'sensitivity': chunk.get('sensitivity', 0)
            }
            token_count += chunk_tokens
            cite_id += 1

        return "\n".join(context_parts), citation_map