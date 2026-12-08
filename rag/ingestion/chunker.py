from dataclasses import dataclass, field
from typing import List, Optional
import tiktoken

@dataclass
class Chunk:
    content: str
    chunk_index: int
    section: str
    sensitivity: int = 0
    token_count: int = 0
    content_hash: str = ""
    allowed_roles: List[str] = field(default_factory=list)
    allowed_groups: List[str] = field(default_factory=list)
    allowed_users: List[str] = field(default_factory=list)
    denied_users: List[str] = field(default_factory=list)
    acl_version: int = 1

class Chunker:
    def __init__(self, token_limit: int = 1000, overlap: int = 200, min_tokens: int = 50, max_tokens: int = 1200):
        self.token_limit = token_limit
        self.overlap = overlap
        self.min_tokens = min_tokens
        self.max_tokens = max_tokens
        self._encoder = tiktoken.get_encoding("cl100k_base")

    def _count_tokens(self, text: str) -> int:
        return len(self._encoder.encode(text))

    def _split_by_tokens(self, text: str) -> List[str]:
        tokens = self._encoder.encode(text)
        chunks = []
        start = 0
        while start < len(tokens):
            end = min(start + self.token_limit, len(tokens))
            chunk_tokens = tokens[start:end]
            chunks.append(self._encoder.decode(chunk_tokens))
            if end == len(tokens):
                break
            start += self.token_limit - self.overlap
        return chunks

    def chunk(self, parsed_doc, document_sensitivity: int) -> List[Chunk]:
        chunks = []
        chunk_idx = 0

        for section in parsed_doc.sections:
            if not section.content.strip():
                continue

            section_chunks = self._split_by_tokens(section.content)

            for sc in section_chunks:
                token_count = self._count_tokens(sc)
                if token_count < self.min_tokens:
                    continue

                chunks.append(Chunk(
                    content=sc,
                    chunk_index=chunk_idx,
                    section=section.title,
                    sensitivity=document_sensitivity,
                    token_count=token_count,
                ))
                chunk_idx += 1

        return chunks