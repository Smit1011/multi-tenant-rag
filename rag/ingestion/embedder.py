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

    def embed(self, texts: List[str], batch_size: int = 8, show_progress: bool = False) -> np.ndarray:
        all_embeddings = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            response = requests.post(
                f"{self.api_url}/embed",
                json={"texts": batch},
                headers={"Authorization": f"Bearer {self.api_key}"}
            )
            response.raise_for_status()
            all_embeddings.extend(response.json()["embeddings"])
        
        return np.array(all_embeddings, dtype=np.float32)

    def embed_single(self, text: str) -> np.ndarray:
        return self.embed([text])[0]