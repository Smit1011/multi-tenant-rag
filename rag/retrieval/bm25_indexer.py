import re
import json
import pickle
import numpy as np
from pathlib import Path
from typing import List, Dict, Any, Optional
from rank_bm25 import BM25Okapi


class BM25Indexer:
    def __init__(self, index_dir: Path):
        self.index_dir = index_dir
        self.index_dir.mkdir(parents=True, exist_ok=True)

        self.index_file = index_dir / "bm25_index.pkl"
        self.metadata_file = index_dir / "metadata.json"

        self.bm25: Optional[BM25Okapi] = None
        self.corpus: List[List[str]] = []
        self.metadata: List[Dict[str, Any]] = []
        self._load_or_create()

    def _load_or_create(self):
        if self.index_file.exists() and self.metadata_file.exists():
            with open(self.index_file, 'rb') as f:
                self.bm25 = pickle.load(f)
            with open(self.metadata_file, 'r') as f:
                self.metadata = json.load(f)
            self.corpus = [self._tokenize(m.get('content', '')) for m in self.metadata]
        else:
            self.bm25 = None
            self.corpus = []
            self.metadata = []

    def _tokenize(self, text: str) -> List[str]:
        return re.findall(r'\w+', text.lower())

    def save(self):
        with open(self.index_file, 'wb') as f:
            pickle.dump(self.bm25, f)
        with open(self.metadata_file, 'w') as f:
            json.dump(self.metadata, f, indent=2)

    def build(self, texts: List[str], metadatas: List[Dict[str, Any]]):
        self.corpus = [self._tokenize(t) for t in texts]
        self.metadata = metadatas
        self.bm25 = BM25Okapi(self.corpus)
        self.save()

    def search_filtered(self, query_tokens: List[str], filtered_indices: List[int], k: int) -> List[Dict[str, Any]]:
        if not filtered_indices or self.bm25 is None or len(self.corpus) == 0:
            return []

        scores = self.bm25.get_scores(query_tokens)
        masked_scores = np.full_like(scores, -np.inf)
        valid_indices = [i for i in filtered_indices if i < len(scores)]
        if not valid_indices:
            return []
        masked_scores[valid_indices] = scores[valid_indices]

        top_k = min(k, len(valid_indices))
        top_indices = np.argpartition(masked_scores, -top_k)[-top_k:]
        top_indices = top_indices[np.argsort(masked_scores[top_indices])[::-1]]

        results = []
        for idx in top_indices:
            if masked_scores[idx] > -np.inf:
                result = self.metadata[idx].copy()
                result['similarity_score'] = float(masked_scores[idx])
                results.append(result)
        return results

    def get_all_metadata(self) -> List[Dict[str, Any]]:
        return self.metadata