import json
import hashlib
from pathlib import Path
from typing import Dict, Any
from rag.ingestion.parsers import get_parser
from rag.ingestion.chunker import Chunker
from rag.ingestion.acl_tagger import ACLTagger

DATASET_DIR = Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/acme_dataset")
ACL_MAP_FILE = Path("/home/janmejaysinh/Desktop/Multi-tenant-rag/dataset/dataset_acl_map.json")
OUTPUT_DIR = Path(__file__).parent / "output"

def load_acl_map() -> Dict[str, Dict[str, Any]]:
    with open(ACL_MAP_FILE, 'r') as f:
        return json.load(f)

def compute_content_hash(content: str) -> str:
    return hashlib.sha256(content.encode('utf-8')).hexdigest()

def run_ingestion():
    acl_map = load_acl_map()
    parser_factory = get_parser
    chunker = Chunker()
    tagger = ACLTagger()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    all_chunks = []
    doc_count = 0

    for file_path in DATASET_DIR.rglob("*.md"):
        rel_path = str(file_path.relative_to(DATASET_DIR))
        if rel_path not in acl_map:
            continue

        meta = acl_map[rel_path]
        sensitivity = meta["sensitivity"]
        department = rel_path.split('/')[0]

        ext = file_path.suffix
        parser = parser_factory(ext)
        parsed_doc = parser.parse(file_path)

        chunks = chunker.chunk(parsed_doc, sensitivity)
        chunks = tagger.tag(chunks, sensitivity, department)

        doc_id = file_path.name
        for c in chunks:
            c.content_hash = compute_content_hash(c.content)
            all_chunks.append({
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
            })
        doc_count += 1

    output_file = OUTPUT_DIR / "chunks.json"
    with open(output_file, 'w') as f:
        json.dump(all_chunks, f, indent=2)

    print(f"Processed {doc_count} documents")
    print(f"Generated {len(all_chunks)} chunks")
    print(f"Output: {output_file}")

    sensitivity_dist = {}
    for c in all_chunks:
        sensitivity_dist[c["sensitivity"]] = sensitivity_dist.get(c["sensitivity"], 0) + 1
    print(f"Sensitivity distribution: {dict(sorted(sensitivity_dist.items()))}")

if __name__ == "__main__":
    run_ingestion()