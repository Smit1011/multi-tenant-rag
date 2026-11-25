import json
import hashlib
import numpy as np
from pathlib import Path
from typing import Dict, Any, List
from rag.ingestion.parsers import get_parser
from rag.ingestion.chunker import Chunker
from rag.ingestion.acl_tagger import ACLTagger
from rag.ingestion.state_tracker import StateTracker
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.retrieval.bm25_indexer import BM25Indexer

DATASET_DIR = Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/acme_dataset")
ACL_MAP_FILE = Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/dataset_acl_map.json")
OUTPUT_DIR = Path(__file__).parent / "output"
CHUNKS_FILE = OUTPUT_DIR / "chunks.json"
STATE_FILE = OUTPUT_DIR / "ingestion_state.json"
FAISS_DIR = OUTPUT_DIR / "faiss_index"
BM25_DIR = OUTPUT_DIR / "bm25_index"

def load_acl_map() -> Dict[str, Dict[str, Any]]:
    with open(ACL_MAP_FILE, 'r') as f:
        return json.load(f)

def load_existing_chunks() -> List[Dict[str, Any]]:
    if CHUNKS_FILE.exists():
        with open(CHUNKS_FILE, 'r') as f:
            return json.load(f)
    return []

def save_chunks(chunks: List[Dict[str, Any]]):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(CHUNKS_FILE, 'w') as f:
        json.dump(chunks, f, indent=2)

def compute_content_hash(content: str) -> str:
    return hashlib.sha256(content.encode('utf-8')).hexdigest()

def filter_chunks_by_doc_ids(chunks: List[Dict[str, Any]], doc_ids_to_remove: List[str]) -> List[Dict[str, Any]]:
    return [c for c in chunks if c['doc_id'] not in doc_ids_to_remove]

def run_ingestion():
    acl_map = load_acl_map()
    parser_factory = get_parser
    chunker = Chunker()
    tagger = ACLTagger()
    embedder = Embedder()
    state_tracker = StateTracker(STATE_FILE)
    faiss_indexer = FAISSIndexer(FAISS_DIR, embedder.dimension)
    bm25_indexer = BM25Indexer(BM25_DIR)
    
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    existing_chunks = load_existing_chunks()
    processed_count = 0
    skipped_count = 0
    new_chunks = []
    all_vectors = []
    all_metadata = []
    
    files_to_reprocess = []
    
    for file_path in DATASET_DIR.rglob("*.md"):
        rel_path = str(file_path.relative_to(DATASET_DIR))
        if rel_path not in acl_map:
            continue

        if not state_tracker.needs_processing(rel_path, file_path):
            skipped_count += 1
            continue

        files_to_reprocess.append((rel_path, file_path))

    if not files_to_reprocess and state_tracker.state:
        print(f"No changes detected. Skipped {skipped_count} unchanged files.")
        print(f"Existing chunks: {len(existing_chunks)}, FAISS vectors: {faiss_indexer.index.ntotal}")
        return

    print(f"Processing {len(files_to_reprocess)} new/changed files, skipped {skipped_count} unchanged")

    for rel_path, file_path in files_to_reprocess:
        meta = acl_map[rel_path]
        sensitivity = meta["sensitivity"]
        department = rel_path.split('/')[0]

        ext = file_path.suffix
        parser = parser_factory(ext)
        parsed_doc = parser.parse(file_path)

        chunks = chunker.chunk(parsed_doc, sensitivity)
        chunks = tagger.tag(chunks, sensitivity, department)

        doc_id = file_path.name
        doc_chunks = []
        
        for c in chunks:
            c.content_hash = compute_content_hash(c.content)
            chunk_data = {
                "doc_id": doc_id,
                "chunk_index": c.chunk_index,
                "section": c.section,
                "content": c.content,
                "token_count": c.token_count,
                "content_hash": c.content_hash,
                "sensitivity": c.sensitivity,
                "allowed_roles": c.allowed_roles,
                "allowed_groups": c.allowed_groups,
                "allowed_users": c.allowed_users,
                "denied_users": c.denied_users,
                "acl_version": c.acl_version,
            }
            doc_chunks.append(chunk_data)
            new_chunks.append(chunk_data)
        
        existing_chunks = filter_chunks_by_doc_ids(existing_chunks, [doc_id])
        state_tracker.update(rel_path, file_path, len(doc_chunks), doc_id, sensitivity)
        processed_count += 1

    if new_chunks:
        texts = [c['content'] for c in new_chunks]
        vectors = embedder.embed(texts, show_progress=True)
        
        for i, chunk in enumerate(new_chunks):
            chunk['vector'] = vectors[i].tolist()
        
        all_chunks = existing_chunks + new_chunks
        save_chunks(all_chunks)
        
        all_vectors, all_metadata = faiss_indexer.get_all_vectors_and_metadata()
        
        def make_faiss_meta(c):
            return {
                "doc_id": c['doc_id'],
                "chunk_index": c['chunk_index'],
                "section": c['section'],
                "content": c['content'][:100],
                "sensitivity": c['sensitivity'],
                "allowed_roles": c['allowed_roles'],
                "allowed_groups": c['allowed_groups'],
                "allowed_users": c.get('allowed_users', []),
                "denied_users": c.get('denied_users', []),
                "tenant_id": "acme",
                "acl_version": c.get('acl_version', 1)
            }
        
        def make_bm25_meta(c):
            return {
                "doc_id": c['doc_id'],
                "chunk_index": c['chunk_index'],
                "section": c['section'],
                "content": c['content'],
                "sensitivity": c['sensitivity'],
                "allowed_roles": c['allowed_roles'],
                "allowed_groups": c['allowed_groups'],
                "allowed_users": c.get('allowed_users', []),
                "denied_users": c.get('denied_users', []),
                "tenant_id": "acme",
                "acl_version": c.get('acl_version', 1)
            }
        
        if len(all_vectors) > 0:
            combined_vectors = np.vstack([all_vectors, vectors])
            combined_metadata = all_metadata + [make_faiss_meta(c) for c in new_chunks]
            faiss_indexer.rebuild(combined_vectors, combined_metadata)
        else:
            faiss_metadata = [make_faiss_meta(c) for c in new_chunks]
            faiss_indexer.rebuild(vectors, faiss_metadata)
        
        faiss_indexer.save()
        
        all_texts = [c['content'] for c in all_chunks]
        all_bm25_metas = [make_bm25_meta(c) for c in all_chunks]
        bm25_indexer.build(all_texts, all_bm25_metas)
        bm25_indexer.save()
        
        state_tracker.save()

    print(f"Processed {processed_count} documents, skipped {skipped_count} unchanged")
    print(f"Total chunks: {len(all_chunks) if 'all_chunks' in locals() else len(existing_chunks)}")
    print(f"FAISS vectors: {faiss_indexer.index.ntotal}")
    print(f"BM25 docs: {len(bm25_indexer.corpus) if bm25_indexer.corpus else 0}")
    print(f"Output: {CHUNKS_FILE}")
    print(f"FAISS index: {FAISS_DIR}")
    print(f"BM25 index: {BM25_DIR}")

    sensitivity_dist = {}
    final_chunks = all_chunks if 'all_chunks' in locals() else existing_chunks
    for c in final_chunks:
        sensitivity_dist[c["sensitivity"]] = sensitivity_dist.get(c["sensitivity"], 0) + 1
    print(f"Sensitivity distribution: {dict(sorted(sensitivity_dist.items()))}")

if __name__ == "__main__":
    import numpy as np
    run_ingestion()