import json
import hashlib
import re
import shutil
import numpy as np
from pathlib import Path
from typing import Dict, Any, List, Set
from datetime import datetime
import tiktoken
from llama_index.core.node_parser import SentenceSplitter

from rag.ingestion.parsers import get_parser
from rag.ingestion.chunker import Chunk
from rag.ingestion.acl_tagger import ACLTagger
from rag.ingestion.state_tracker import StateTracker
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.retrieval.bm25_indexer import BM25Indexer
from rag.ingestion.chunk_store import ChunkStore

PARENT_CHUNK_SIZE = 800
PARENT_CHUNK_OVERLAP = 80
CHILD_CHUNK_SIZE = 256
CHILD_CHUNK_OVERLAP = 32

DATASETS = {
    "acme": {
        "data_dir": Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/acme_dataset"),
        "acl_map": Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/dataset_acl_map.json"),
    },
    "globx": {
        "data_dir": Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/globx"),
        "acl_map": Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/dataset_globx_map.json"),
    },
}

OUTPUT_DIR = Path(__file__).parent / "output"
CHUNKS_DB = OUTPUT_DIR / "chunks.db"
STATE_FILE = OUTPUT_DIR / "ingestion_state.json"
FAISS_DIR = OUTPUT_DIR / "faiss_index"
BM25_DIR = OUTPUT_DIR / "bm25_index"
BATCH_SIZE = 8


def load_acl_map(path: Path, tenant_id: str) -> Dict[str, Dict[str, Any]]:
    with open(path, 'r') as f:
        data = json.load(f)
    result = {}
    for rel_path, meta in data.items():
        new_meta = dict(meta)
        new_meta["tenant_id"] = tenant_id
        result[f"{tenant_id}/{rel_path}"] = new_meta
    return result


def load_all_acl_maps() -> Dict[str, Dict[str, Any]]:
    merged = {}
    for tenant_id, config in DATASETS.items():
        merged.update(load_acl_map(config["acl_map"], tenant_id))
    return merged


def compute_content_hash(content: str) -> str:
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def collect_files(acl_map: Dict[str, Dict[str, Any]]) -> List[tuple]:
    files = []
    for tenant_id, config in DATASETS.items():
        data_dir = config["data_dir"]
        for file_path in data_dir.rglob("*.md"):
            rel_path = str(file_path.relative_to(data_dir))
            key = f"{tenant_id}/{rel_path}"
            if key in acl_map:
                files.append((key, file_path, tenant_id))
    return files


def make_chunk_id(tenant_id: str, rel_path: str, chunk_index: int, content_hash: str, prefix: str = "chunk") -> str:
    return f"{tenant_id}/{rel_path}/{prefix}_{chunk_index}/{content_hash[:12]}"


def make_faiss_meta(c: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "doc_id": c['chunk_id'],
        "chunk_index": c['chunk_index'],
        "section": c['section'],
        "content": c['content'][:1000],
        "sensitivity": c['sensitivity'],
        "allowed_roles": c['allowed_roles'],
        "allowed_groups": c['allowed_groups'],
        "allowed_users": c.get('allowed_users', []),
        "denied_users": c.get('denied_users', []),
        "tenant_id": c['tenant_id'],
        "acl_version": c.get('acl_version', 1)
    }


def make_bm25_text(c: Dict[str, Any]) -> str:
    """Build BM25-indexable text with document/section context so section chunks match doc-title queries."""
    doc_path = c.get("doc_path", "")
    readable_path = doc_path.replace(".md", "").replace("/", " ").replace("_", " ").replace("-", " ")
    tenant = c.get("tenant_id", "")
    tenant_alias = "globex" if tenant == "globx" else tenant
    section = c.get("section", "")
    header = f"Tenant: {tenant} {tenant_alias} | Document: {readable_path} | Section: {section}"
    return f"{header}\n{c.get('content', '')}"


def rebuild_indexes_from_db(chunk_store: ChunkStore, faiss_indexer: FAISSIndexer, bm25_indexer: BM25Indexer) -> tuple:
    """Rebuild FAISS and BM25 indexes from all embedded chunks in SQLite."""
    print("Building FAISS index...")
    all_embedded = chunk_store.get_all_embedded()
    if all_embedded:
        vectors = np.array([c['vector'] for c in all_embedded], dtype=np.float32)
        metadata = [make_faiss_meta(c) for c in all_embedded]
        faiss_indexer.rebuild(vectors, metadata)
        print(f"FAISS index built: {faiss_indexer.index.ntotal} vectors")
    else:
        print("No embedded chunks to index")

    print("Building BM25 index...")
    if all_embedded:
        all_texts = [make_bm25_text(c) for c in all_embedded]
        all_bm25_metas = [make_faiss_meta(c) for c in all_embedded]
        bm25_indexer.build(all_texts, all_bm25_metas)
        print(f"BM25 index built: {len(bm25_indexer.corpus)} docs")
    else:
        print("No chunks for BM25")

    return all_embedded


def run_unified_ingestion(rebuild_indexes_only: bool = False):
    print("=" * 60)
    print("UNIFIED INGESTION: Acme + Globx (Resumable, SQLite-backed)")
    print("=" * 60)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Step 1: Load unified ACL map
    acl_map = load_all_acl_maps()
    print(f"Loaded ACL map: {len(acl_map)} entries")

    # Step 2: Initialize ChunkStore (SQLite)
    chunk_store = ChunkStore(CHUNKS_DB)
    existing_hashes = chunk_store.get_content_hashes()
    stats = chunk_store.get_stats()
    print(f"Existing chunks in DB: {stats['total']} (embedded: {stats['embedded']}, pending: {stats['pending']})")

    # Step 3: Collect all files
    all_files = collect_files(acl_map)
    print(f"Found {len(all_files)} markdown files")

    # Step 4: Load state tracker
    state_tracker = StateTracker(STATE_FILE)

    parser_factory = get_parser
    tokenizer = tiktoken.get_encoding("cl100k_base").encode
    sentence_fn = lambda text: [s for s in re.split(r'(?<=[.!?])\s+', text) if s]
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
    tagger = ACLTagger()
    embedder = Embedder()
    faiss_indexer = FAISSIndexer(FAISS_DIR, embedder.dimension)
    bm25_indexer = BM25Indexer(BM25_DIR)

    processed_count = 0
    skipped_count = 0
    duplicate_count = 0
    new_chunk_records = []
    files_to_process = []

    if rebuild_indexes_only:
        rebuild_indexes_from_db(chunk_store, faiss_indexer, bm25_indexer)
        chunk_store.close()
        return

    # Step 5: Determine which files need processing
    for key, file_path, tenant_id in all_files:
        if not state_tracker.needs_processing(key, file_path):
            skipped_count += 1
            continue
        files_to_process.append((key, file_path, tenant_id))

    if not files_to_process and state_tracker.state:
        print(f"No changes detected. Skipped {skipped_count} unchanged files.")
        print(f"DB stats: {chunk_store.get_stats()}")
        chunk_store.close()
        return

    print(f"Processing {len(files_to_process)} new/changed files, skipped {skipped_count} unchanged")

    # Step 6: Process each file - chunk and store in SQLite
    for key, file_path, tenant_id in files_to_process:
        meta = acl_map[key]
        sensitivity = meta["sensitivity"]
        rel_path = key.split('/', 1)[1] if '/' in key else key
        department = rel_path.split('/')[0] if '/' in rel_path else rel_path

        ext = file_path.suffix
        parser = parser_factory(ext)
        parsed_doc = parser.parse(file_path)

        doc_chunks = []
        parent_idx = 0
        child_idx = 0

        for sec in parsed_doc.sections:
            sec_text = (sec.content or "").strip()
            if not sec_text:
                continue
            parent_texts = parent_splitter.split_text(sec_text)
            for p_text in parent_texts:
                p_text = p_text.strip()
                if not p_text:
                    continue
                p_hash = compute_content_hash(p_text)
                p_id = make_chunk_id(tenant_id, rel_path, parent_idx, p_hash, prefix="parent")
                p_chunk_obj = Chunk(
                    chunk_index=parent_idx,
                    section=sec.title,
                    content=p_text,
                    token_count=len(tokenizer(p_text)),
                    content_hash=p_hash,
                    sensitivity=sensitivity,
                )
                tagged_parent = tagger.tag([p_chunk_obj], sensitivity, department)[0]

                if not chunk_store.chunk_exists(p_id):
                    p_record = {
                        "chunk_id": p_id,
                        "tenant_id": tenant_id,
                        "doc_path": rel_path,
                        "chunk_index": parent_idx,
                        "section": tagged_parent.section,
                        "content": tagged_parent.content,
                        "content_hash": p_hash,
                        "sensitivity": tagged_parent.sensitivity,
                        "allowed_roles": tagged_parent.allowed_roles,
                        "allowed_groups": tagged_parent.allowed_groups,
                        "allowed_users": tagged_parent.allowed_users,
                        "denied_users": tagged_parent.denied_users,
                        "acl_version": tagged_parent.acl_version,
                        "parent_id": None,
                        "is_parent": True,
                        "vector": None,
                        "embedded_at": None,
                    }
                    doc_chunks.append(p_record)
                    new_chunk_records.append(p_record)

                child_texts = child_splitter.split_text(p_text)
                for c_text in child_texts:
                    c_text = c_text.strip()
                    if not c_text:
                        continue
                    c_hash = compute_content_hash(c_text)
                    c_id = make_chunk_id(tenant_id, rel_path, child_idx, c_hash, prefix="child")

                    if chunk_store.chunk_exists(c_id):
                        duplicate_count += 1
                        child_idx += 1
                        continue

                    c_chunk_obj = Chunk(
                        chunk_index=child_idx,
                        section=sec.title,
                        content=c_text,
                        token_count=len(tokenizer(c_text)),
                        content_hash=c_hash,
                        sensitivity=sensitivity,
                    )
                    tagged_child = tagger.tag([c_chunk_obj], sensitivity, department)[0]
                    c_record = {
                        "chunk_id": c_id,
                        "tenant_id": tenant_id,
                        "doc_path": rel_path,
                        "chunk_index": child_idx,
                        "section": tagged_child.section,
                        "content": tagged_child.content,
                        "content_hash": c_hash,
                        "sensitivity": tagged_child.sensitivity,
                        "allowed_roles": tagged_child.allowed_roles,
                        "allowed_groups": tagged_child.allowed_groups,
                        "allowed_users": tagged_child.allowed_users,
                        "denied_users": tagged_child.denied_users,
                        "acl_version": tagged_child.acl_version,
                        "parent_id": p_id,
                        "is_parent": False,
                        "vector": None,
                        "embedded_at": None,
                    }
                    doc_chunks.append(c_record)
                    new_chunk_records.append(c_record)
                    child_idx += 1

                parent_idx += 1

        if doc_chunks:
            chunk_store.upsert_chunks(doc_chunks)

        state_tracker.update(key, file_path, len(doc_chunks), f"{tenant_id}/{file_path.name}", sensitivity)
        processed_count += 1

        if processed_count % 50 == 0:
            print(f"  Processed {processed_count}/{len(files_to_process)} files...")

    print(f"Chunking complete. New chunks stored: {len(new_chunk_records)}, duplicates skipped: {duplicate_count}")

    # Refresh stats
    stats = chunk_store.get_stats()
    print(f"DB stats after chunking: {stats}")

    # Step 7: Embed pending chunks in two halves
    pending_chunks = chunk_store.get_pending_chunks()
    total_pending = len(pending_chunks)

    if total_pending == 0:
        print("No pending chunks to embed.")
    else:
        print(f"Embedding {total_pending} pending chunks in two halves...")
        mid = total_pending // 2
        halves = [
            ("first half", pending_chunks[:mid]),
            ("second half", pending_chunks[mid:]),
        ]

        for half_name, half_chunks in halves:
            half_total = len(half_chunks)
            if half_total == 0:
                continue

            total_batches = (half_total + BATCH_SIZE - 1) // BATCH_SIZE
            print(f"  {half_name}: {half_total} chunks ({total_batches} batches)")

            for batch_idx in range(0, half_total, BATCH_SIZE):
                batch = half_chunks[batch_idx:batch_idx + BATCH_SIZE]
                texts = [c['content'] for c in batch]
                chunk_ids = [c['chunk_id'] for c in batch]

                vectors = embedder.embed(texts, show_progress=False)

                embedded_at = datetime.utcnow().isoformat() + 'Z'
                chunk_store.update_vectors(chunk_ids, vectors, embedded_at)

                done = batch_idx + len(batch)
                pct = done / half_total * 100
                batch_num = batch_idx // BATCH_SIZE + 1
                print(f"    {half_name}: {done}/{half_total} chunks ({pct:.1f}%) - Batch {batch_num}/{total_batches}")

            print(f"  {half_name} complete: {half_total} vectors saved")

    # Step 8 & 9: Build FAISS and BM25 indexes from all embedded chunks
    all_embedded = rebuild_indexes_from_db(chunk_store, faiss_indexer, bm25_indexer)

    # Step 10: Save state
    state_tracker.save()
    chunk_store.close()

    # Final summary
    final_stats = ChunkStore(CHUNKS_DB).get_stats()
    print("\n" + "=" * 60)
    print("INGESTION COMPLETE")
    print("=" * 60)
    print(f"Processed: {processed_count} documents")
    print(f"Skipped (unchanged): {skipped_count}")
    print(f"Duplicates skipped: {duplicate_count}")
    print(f"New chunks added: {len(new_chunk_records)}")
    print(f"DB total chunks: {final_stats['total']}")
    print(f"DB embedded: {final_stats['embedded']}")
    print(f"DB pending: {final_stats['pending']}")
    print(f"FAISS vectors: {faiss_indexer.index.ntotal if all_embedded else 0}")
    print(f"BM25 docs: {len(bm25_indexer.corpus) if bm25_indexer.corpus else 0}")
    print(f"Output DB: {CHUNKS_DB}")
    print(f"FAISS index: {FAISS_DIR}")
    print(f"BM25 index: {BM25_DIR}")

    # Sensitivity & tenant distribution
    sensitivity_dist = {}
    tenant_dist = {}
    for c in all_embedded:
        sensitivity_dist[c["sensitivity"]] = sensitivity_dist.get(c["sensitivity"], 0) + 1
        tenant_dist[c["tenant_id"]] = tenant_dist.get(c["tenant_id"], 0) + 1
    print(f"\nSensitivity distribution: {dict(sorted(sensitivity_dist.items()))}")
    print(f"Tenant distribution: {dict(sorted(tenant_dist.items()))}")


if __name__ == "__main__":
    import sys
    rebuild_only = "--rebuild-indexes" in sys.argv
    run_unified_ingestion(rebuild_indexes_only=rebuild_only)