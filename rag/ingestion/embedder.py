import requests
import numpy as np
import os
from typing import List, Optional
from dotenv import load_dotenv

load_dotenv()

class Embedder:
    def __init__(self):
        self.api_url = os.getenv("EMBED_API_URL")
        self.api_key = os.getenv("EMBED_API_KEY")
        self._dimension = int(os.getenv("EMBEDDING_DIMENSION", 2560))

    @property
    def dimension(self) -> int:
        return self._dimension

    def _embed_batch(self, texts: List[str]) -> List[List[float]]:
        response = requests.post(
            f"{self.api_url}/embed",
            json={"texts": texts},
            headers={"Authorization": f"Bearer {self.api_key}"}
        )
        try:
            response.raise_for_status()
        except requests.HTTPError as error:
            if len(texts) == 1 or error.response is None or error.response.status_code != 413:
                raise

            midpoint = len(texts) // 2
            return self._embed_batch(texts[:midpoint]) + self._embed_batch(texts[midpoint:])

        return response.json()["embeddings"]

    def embed(self, texts: List[str], batch_size: int = 8, show_progress: bool = False) -> np.ndarray:
        all_embeddings = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            all_embeddings.extend(self._embed_batch(batch))
        
        return np.array(all_embeddings, dtype=np.float32)

    def embed_single(self, text: str) -> np.ndarray:
        return self.embed([text])[0]