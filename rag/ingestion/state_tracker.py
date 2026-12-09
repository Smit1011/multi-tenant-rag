import json
import hashlib
from pathlib import Path
from typing import Dict, Any, Optional
from dataclasses import dataclass, asdict

@dataclass
class FileState:
    content_hash: str
    chunk_count: int
    doc_id: str
    sensitivity: int

class StateTracker:
    def __init__(self, state_file: Path):
        self.state_file = state_file
        self.state: Dict[str, FileState] = {}
        self.load()

    def load(self):
        if self.state_file.exists():
            with open(self.state_file, 'r') as f:
                data = json.load(f)
                self.state = {k: FileState(**v) for k, v in data.items()}

    def save(self):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.state_file, 'w') as f:
            json.dump({k: asdict(v) for k, v in self.state.items()}, f, indent=2)

    def get_file_hash(self, file_path: Path) -> str:
        return hashlib.sha256(file_path.read_bytes()).hexdigest()

    def needs_processing(self, rel_path: str, file_path: Path) -> bool:
        current_hash = self.get_file_hash(file_path)
        if rel_path not in self.state:
            return True
        return self.state[rel_path].content_hash != current_hash

    def update(self, rel_path: str, file_path: Path, chunk_count: int, doc_id: str, sensitivity: int):
        self.state[rel_path] = FileState(
            content_hash=self.get_file_hash(file_path),
            chunk_count=chunk_count,
            doc_id=doc_id,
            sensitivity=sensitivity
        )

    def remove(self, rel_path: str):
        if rel_path in self.state:
            del self.state[rel_path]

    def get_doc_ids_to_remove(self, rel_paths: list) -> list:
        return [self.state[rp].doc_id for rp in rel_paths if rp in self.state]