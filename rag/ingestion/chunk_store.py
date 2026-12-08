import sqlite3
import json
import numpy as np
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime


class ChunkStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = sqlite3.connect(str(db_path))
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id      TEXT PRIMARY KEY,
                tenant_id     TEXT NOT NULL,
                doc_path      TEXT NOT NULL,
                chunk_index   INTEGER NOT NULL,
                section       TEXT,
                content       TEXT NOT NULL,
                content_hash  TEXT NOT NULL,
                sensitivity   INTEGER NOT NULL,
                allowed_roles TEXT,
                allowed_groups TEXT,
                allowed_users TEXT,
                denied_users  TEXT,
                acl_version   INTEGER DEFAULT 1,
                parent_id     TEXT,
                is_parent     INTEGER NOT NULL DEFAULT 0,
                vector        BLOB,
                embedded_at   TEXT,
                created_at    TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_tenant ON chunks(tenant_id);
            CREATE INDEX IF NOT EXISTS idx_pending ON chunks(vector) WHERE vector IS NULL;
            CREATE INDEX IF NOT EXISTS idx_doc_path ON chunks(doc_path);
            CREATE INDEX IF NOT EXISTS idx_content_hash ON chunks(content_hash);
            CREATE INDEX IF NOT EXISTS idx_parent_id ON chunks(parent_id);
        """)
        # Safe migration for existing DBs
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(chunks)").fetchall()}
        if "parent_id" not in cols:
            self.conn.execute("ALTER TABLE chunks ADD COLUMN parent_id TEXT")
        if "is_parent" not in cols:
            self.conn.execute("ALTER TABLE chunks ADD COLUMN is_parent INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    def upsert_chunks(self, chunks: List[Dict[str, Any]]) -> int:
        if not chunks:
            return 0
        sql = """
            INSERT OR REPLACE INTO chunks (
                chunk_id, tenant_id, doc_path, chunk_index, section,
                content, content_hash, sensitivity,
                allowed_roles, allowed_groups, allowed_users, denied_users,
                acl_version, parent_id, is_parent, vector, embedded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        data = []
        for c in chunks:
            data.append((
                c["chunk_id"],
                c["tenant_id"],
                c["doc_path"],
                c["chunk_index"],
                c.get("section", ""),
                c["content"],
                c["content_hash"],
                c["sensitivity"],
                json.dumps(c.get("allowed_roles", [])),
                json.dumps(c.get("allowed_groups", [])),
                json.dumps(c.get("allowed_users", [])),
                json.dumps(c.get("denied_users", [])),
                c.get("acl_version", 1),
                c.get("parent_id"),
                1 if c.get("is_parent") else 0,
                c.get("vector"),
                c.get("embedded_at"),
            ))
        self.conn.executemany(sql, data)
        self.conn.commit()
        return len(data)

    def get_pending_chunks(self) -> List[Dict[str, Any]]:
        sql = """
            SELECT chunk_id, tenant_id, doc_path, chunk_index, section,
                   content, content_hash, sensitivity,
                   allowed_roles, allowed_groups, allowed_users, denied_users,
                   acl_version, parent_id, is_parent, vector, embedded_at
            FROM chunks WHERE is_parent = 0 AND vector IS NULL
        """
        rows = self.conn.execute(sql).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_all_embedded(self) -> List[Dict[str, Any]]:
        sql = """
            SELECT chunk_id, tenant_id, doc_path, chunk_index, section,
                   content, content_hash, sensitivity,
                   allowed_roles, allowed_groups, allowed_users, denied_users,
                   acl_version, parent_id, is_parent, vector, embedded_at
            FROM chunks WHERE is_parent = 0 AND vector IS NOT NULL
        """
        rows = self.conn.execute(sql).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_vectors(self, chunk_ids: List[str], vectors: np.ndarray, embedded_at: str) -> int:
        if not chunk_ids:
            return 0
        sql = "UPDATE chunks SET vector=?, embedded_at=? WHERE chunk_id=?"
        data = []
        for i, chunk_id in enumerate(chunk_ids):
            data.append((vectors[i].tobytes(), embedded_at, chunk_id))
        self.conn.executemany(sql, data)
        self.conn.commit()
        return len(data)

    def chunk_exists(self, chunk_id: str) -> bool:
        sql = "SELECT 1 FROM chunks WHERE chunk_id=?"
        return self.conn.execute(sql, (chunk_id,)).fetchone() is not None

    def get_content_hashes(self) -> set:
        sql = "SELECT content_hash FROM chunks WHERE vector IS NOT NULL"
        rows = self.conn.execute(sql).fetchall()
        return {r[0] for r in rows}

    def get_stats(self) -> Dict[str, int]:
        total = self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        parents = self.conn.execute("SELECT COUNT(*) FROM chunks WHERE is_parent = 1").fetchone()[0]
        children = total - parents
        embedded = self.conn.execute("SELECT COUNT(*) FROM chunks WHERE is_parent = 0 AND vector IS NOT NULL").fetchone()[0]
        pending = children - embedded
        return {"total": total, "parents": parents, "children": children, "embedded": embedded, "pending": pending}

    def _row_to_dict(self, row: Tuple) -> Dict[str, Any]:
        vector_blob = row[15]
        vector = None
        if vector_blob:
            vector = np.frombuffer(vector_blob, dtype=np.float32)
        return {
            "chunk_id": row[0],
            "tenant_id": row[1],
            "doc_path": row[2],
            "chunk_index": row[3],
            "section": row[4],
            "content": row[5],
            "content_hash": row[6],
            "sensitivity": row[7],
            "allowed_roles": json.loads(row[8]) if row[8] else [],
            "allowed_groups": json.loads(row[9]) if row[9] else [],
            "allowed_users": json.loads(row[10]) if row[10] else [],
            "denied_users": json.loads(row[11]) if row[11] else [],
            "acl_version": row[12],
            "parent_id": row[13],
            "is_parent": bool(row[14]),
            "vector": vector,
            "embedded_at": row[16],
        }

    def get_content_by_ids(self, chunk_ids: List[str]) -> Dict[str, str]:
        """Return {chunk_id: content} for given IDs."""
        if not chunk_ids:
            return {}
        
        # Process in batches to avoid SQLite parameter limit (999)
        batch_size = 500
        content_map = {}
        
        for i in range(0, len(chunk_ids), batch_size):
            batch = chunk_ids[i:i + batch_size]
            placeholders = ','.join(['?'] * len(batch))
            sql = f"SELECT chunk_id, content FROM chunks WHERE chunk_id IN ({placeholders})"
            rows = self.conn.execute(sql, batch).fetchall()
            content_map.update({row[0]: row[1] for row in rows})
        
        return content_map

    def get_parent_content_by_ids(self, chunk_ids: List[str]) -> Dict[str, Tuple[Optional[str], str]]:
        """Return {child_chunk_id: (parent_id, parent_or_child_content)} for given child IDs."""
        if not chunk_ids:
            return {}

        batch_size = 500
        result: Dict[str, Tuple[Optional[str], str]] = {}

        for i in range(0, len(chunk_ids), batch_size):
            batch = chunk_ids[i:i + batch_size]
            placeholders = ','.join(['?'] * len(batch))
            sql = f"""
                SELECT c.chunk_id, COALESCE(c.parent_id, c.chunk_id) AS resolved_parent_id,
                       COALESCE(p.content, c.content) AS resolved_content
                FROM chunks c
                LEFT JOIN chunks p ON c.parent_id = p.chunk_id
                WHERE c.chunk_id IN ({placeholders})
            """
            rows = self.conn.execute(sql, batch).fetchall()
            for child_id, parent_id, content in rows:
                result[child_id] = (parent_id, content)

        return result

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()