from typing import List, Dict
from pathlib import Path
from rag.ingestion.chunk_store import ChunkStore


class ChunkContentResolver:
    def __init__(self, chunks_db_path: Path):
        self.store = ChunkStore(chunks_db_path)

    def enrich(self, chunks: List[Dict]) -> List[Dict]:
        """Resolve child chunks to parent content from SQLite and deduplicate by parent_id."""
        if not chunks:
            return chunks

        chunk_ids = [c['doc_id'] for c in chunks if c.get('doc_id')]
        parent_map = self.store.get_parent_content_by_ids(chunk_ids)

        deduped: List[Dict] = []
        seen_parents = set()

        for chunk in chunks:
            cid = chunk.get('doc_id')
            if cid and cid in parent_map:
                parent_id, parent_content = parent_map[cid]
                chunk['parent_id'] = parent_id
                chunk['content'] = parent_content
            else:
                parent_id = chunk.get('parent_id') or cid

            if parent_id and parent_id in seen_parents:
                continue
            if parent_id:
                seen_parents.add(parent_id)
            deduped.append(chunk)

        return deduped

    def close(self):
        self.store.close()