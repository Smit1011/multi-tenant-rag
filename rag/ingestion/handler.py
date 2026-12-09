from __future__ import annotations

import asyncio
import functools
import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import tiktoken
from llama_index.core.node_parser import SentenceSplitter

from rag.ingestion.embedder import Embedder
from rag.ingestion.parsers.base import get_parser

PARENT_CHUNK_SIZE = 800
PARENT_CHUNK_OVERLAP = 80
CHILD_CHUNK_SIZE = 256
CHILD_CHUNK_OVERLAP = 32
EMBED_BATCH_SIZE = 8


def _compute_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_vectors(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    return vectors / norms


def build_contextual_embed_text(doc_title: str, section: str, content: str) -> str:
    """Prepend document and section context before embedding child chunks."""
    clean_title = (doc_title or "").strip()
    clean_section = (section or "").strip()
    if clean_title or clean_section:
        return f"Document: {clean_title} | Section: {clean_section}\n{content}"
    return content


def build_parent_child_chunks(
    storage_path: str,
    mime_type: Optional[str],
    doc_title: str,
    sensitivity: int,
    acl_source: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Parse a document and split each section into parent (800/80) and child (256/32) chunks."""
    file_path = Path(storage_path)
    parser = get_parser(mime_type or file_path.suffix)
    parsed_doc = parser.parse(file_path)

    tokenizer = tiktoken.get_encoding("cl100k_base").encode
    sentence_fn = lambda text: [s for s in re.split(r"(?<=[.!?])\s+", text) if s]

    parent_splitter = SentenceSplitter(
        chunk_size=PARENT_CHUNK_SIZE,
        chunk_overlap=PARENT_CHUNK_OVERLAP,
        tokenizer=tokenizer,
        chunking_tokenizer_fn=sentence_fn,
    )
    child_splitter = SentenceSplitter(
        chunk_size=CHILD_CHUNK_SIZE,
        chunk_overlap=CHILD_CHUNK_OVERLAP,
        tokenizer=tokenizer,
        chunking_tokenizer_fn=sentence_fn,
    )

    allowed_roles = list(acl_source.get("allowed_roles", []))
    allowed_groups = list(acl_source.get("allowed_groups", []))
    allowed_users = list(acl_source.get("allowed_users", []))
    denied_users = list(acl_source.get("denied_users", []))

    parents: List[Dict[str, Any]] = []
    children: List[Dict[str, Any]] = []
    parent_idx = 0
    child_idx = 0

    for sec in parsed_doc.sections:
        sec_text = (sec.content or "").strip()
        if not sec_text:
            continue

        sec_page = getattr(sec, "page", None)
        for p_text in parent_splitter.split_text(sec_text):
            p_text = p_text.strip()
            if not p_text:
                continue

            current_parent_idx = parent_idx
            parents.append(
                {
                    "chunk_index": current_parent_idx,
                    "page": sec_page,
                    "section": sec.title[:500] if sec.title else None,
                    "content": p_text,
                    "content_hash": _compute_sha256(p_text),
                    "allowed_roles": allowed_roles,
                    "allowed_groups": allowed_groups,
                    "allowed_users": allowed_users,
                    "denied_users": denied_users,
                    "sensitivity": sensitivity,
                    "is_parent": True,
                }
            )
            parent_idx += 1

            for c_text in child_splitter.split_text(p_text):
                c_text = c_text.strip()
                if not c_text:
                    continue
                children.append(
                    {
                        "chunk_index": child_idx,
                        "parent_ref_index": current_parent_idx,
                        "page": sec_page,
                        "section": sec.title[:500] if sec.title else None,
                        "content": c_text,
                        "embed_text": build_contextual_embed_text(doc_title, sec.title or "", c_text),
                        "content_hash": _compute_sha256(c_text),
                        "allowed_roles": allowed_roles,
                        "allowed_groups": allowed_groups,
                        "allowed_users": allowed_users,
                        "denied_users": denied_users,
                        "sensitivity": sensitivity,
                        "is_parent": False,
                    }
                )
                child_idx += 1

    return parents, children


async def embed_batch_async(
    embedder: Embedder,
    texts: List[str],
    max_retries: int = 3,
) -> List[List[float]]:
    """Embed a batch of texts off the event loop with exponential backoff retries."""
    last_error: Optional[Exception] = None
    for attempt in range(max_retries):
        try:
            vectors = await asyncio.to_thread(
                functools.partial(embedder.embed, texts, show_progress=False)
            )
            normalized = _normalize_vectors(np.asarray(vectors, dtype=np.float32))
            return normalized.tolist()
        except Exception as exc:
            last_error = exc
            if attempt < max_retries - 1:
                await asyncio.sleep(2 ** (attempt + 1))
    raise RuntimeError(f"Embedding batch failed after {max_retries} attempts: {last_error}") from last_error
