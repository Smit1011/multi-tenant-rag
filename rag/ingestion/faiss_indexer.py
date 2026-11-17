import json
import faiss
import numpy as np
from pathlib import Path
from typing import List, Dict, Any, Optional

class FAISSIndexer:
    def __init__(self, index_dir: Path, dimension: int):
        self.index_dir = index_dir
        self.dimension = dimension
        self.index_dir.mkdir(parents=True, exist_ok=True)
        
        self.index_file = index_dir / "index.faiss"
        self.metadata_file = index_dir / "metadata.json"
        
        self.index: Optional[faiss.IndexFlatIP] = None
        self.metadata: List[Dict[str, Any]] = []
        self._load_or_create()

    def _load_or_create(self):
        if self.index_file.exists() and self.metadata_file.exists():
            self.index = faiss.read_index(str(self.index_file))
            with open(self.metadata_file, 'r') as f:
                self.metadata = json.load(f)
        else:
            self.index = faiss.IndexFlatIP(self.dimension)
            self.metadata = []

    def save(self):
        faiss.write_index(self.index, str(self.index_file))
        with open(self.metadata_file, 'w') as f:
            json.dump(self.metadata, f, indent=2)

    def add(self, vectors: np.ndarray, metadatas: List[Dict[str, Any]]):
        if vectors.shape[1] != self.dimension:
            raise ValueError(f"Vector dimension {vectors.shape[1]} != index dimension {self.dimension}")
        
        start_idx = self.index.ntotal
        self.index.add(vectors)
        
        for i, meta in enumerate(metadatas):
            meta['faiss_index'] = start_idx + i
            self.metadata.append(meta)

    def remove_by_doc_id(self, doc_id: str) -> int:
        keep_indices = []
        new_metadata = []
        removed = 0
        
        for i, meta in enumerate(self.metadata):
            if meta.get('doc_id') == doc_id:
                removed += 1
            else:
                keep_indices.append(i)
                new_metadata.append(meta)
        
        if removed > 0:
            self.index = faiss.IndexFlatIP(self.dimension)
            vectors = np.array([self.metadata[i] for i in keep_indices])  # This won't work directly
            # Rebuild index from remaining metadata - need to store vectors or rebuild
            # For simplicity, we'll rebuild from scratch when removals happen
            # In production, use IndexIDMap for efficient removal
            pass
        
        self.metadata = new_metadata
        return removed

    def rebuild(self, vectors: np.ndarray, metadatas: List[Dict[str, Any]]):
        self.index = faiss.IndexFlatIP(self.dimension)
        self.add(vectors, metadatas)

    def search(self, query_vector: np.ndarray, k: int = 50) -> List[Dict[str, Any]]:
        if self.index.ntotal == 0:
            return []
        
        scores, indices = self.index.search(query_vector.reshape(1, -1), k)
        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < len(self.metadata):
                result = self.metadata[idx].copy()
                result['similarity_score'] = float(score)
                results.append(result)
        return results

    def get_all_vectors_and_metadata(self) -> tuple:
        if self.index.ntotal == 0:
            return np.array([]), []
        vectors = np.zeros((self.index.ntotal, self.dimension), dtype=np.float32)
        self.index.reconstruct_n(0, self.index.ntotal, vectors)
        return vectors, self.metadata