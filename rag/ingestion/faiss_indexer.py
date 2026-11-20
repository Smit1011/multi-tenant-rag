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

    @staticmethod
    def _normalize(vectors: np.ndarray) -> np.ndarray:
        """L2 normalize vectors for cosine similarity."""
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0] = 1  # avoid division by zero
        return vectors / norms

    def save(self):
        # Strip content field before saving metadata
        clean_metadata = []
        for meta in self.metadata:
            clean = {k: v for k, v in meta.items() if k != 'content'}
            clean.append(clean)
        
        faiss.write_index(self.index, str(self.index_file))
        with open(self.metadata_file, 'w') as f:
            json.dump(clean_metadata, f, indent=2)

    def add(self, vectors: np.ndarray, metadatas: List[Dict[str, Any]]):
        if vectors.shape[1] != self.dimension:
            raise ValueError(f"Vector dimension {vectors.shape[1]} != index dimension {self.dimension}")
        
        # L2 normalize vectors for cosine similarity
        vectors = self._normalize(vectors)
        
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
            # Rebuild index from remaining vectors
            self.index = faiss.IndexFlatIP(self.dimension)
            if keep_indices:
                vectors = np.zeros((len(keep_indices), self.dimension), dtype=np.float32)
                for new_i, old_i in enumerate(keep_indices):
                    self.index.reconstruct(old_i, vectors[new_i])
                self.index.add(vectors)
            self.metadata = new_metadata
            self.save()
        
        return removed

    def rebuild(self, vectors: np.ndarray, metadatas: List[Dict[str, Any]]):
        self.index = faiss.IndexFlatIP(self.dimension)
        self.add(vectors, metadatas)
        self.save()

    def search(self, query_vector: np.ndarray, k: int = 50) -> List[Dict[str, Any]]:
        if self.index.ntotal == 0:
            return []
        
        # Normalize query vector for cosine similarity
        query_vector = self._normalize(query_vector.reshape(1, -1))
        
        scores, indices = self.index.search(query_vector, k)
        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < len(self.metadata):
                result = self.metadata[idx].copy()
                result['similarity_score'] = float(score)
                results.append(result)
        return results

    def search_filtered(self, query_vector: np.ndarray, filtered_indices: List[int], k: int) -> List[Dict[str, Any]]:
        """
        Search FAISS index only on filtered indices.
        Uses IDSelector for efficient filtered search.
        """
        if self.index.ntotal == 0 or not filtered_indices:
            return []
        
        # Normalize query vector for cosine similarity
        query_vector = self._normalize(query_vector.reshape(1, -1))
        
        # Use FAISS IDSelector for filtered search
        selector = faiss.IDSelectorArray(np.array(filtered_indices, dtype=np.int64))
        scores, indices = self.index.search(query_vector, k, params=faiss.SearchParameters(sel=selector))
        
        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx >= 0 and idx < len(self.metadata):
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