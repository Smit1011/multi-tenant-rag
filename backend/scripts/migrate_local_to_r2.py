from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from uuid import UUID

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.services.storage import (  # noqa: E402
    LocalStorageBackend,
    R2StorageBackend,
    StorageBackend,
    StorageError,
)

EXTENSION_TO_MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
}


@dataclass
class MigrationReport:
    dry_run: bool
    total_scanned: int = 0
    would_upload: int = 0
    uploaded: int = 0
    skipped_existing: int = 0
    skipped_invalid: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def format_report(self) -> str:
        mode = "DRY-RUN" if self.dry_run else "EXECUTE"
        lines = [
            f"Local-to-R2 Migration Report ({mode})",
            f"  Total scanned:    {self.total_scanned}",
            f"  Would upload:     {self.would_upload}",
            f"  Uploaded:         {self.uploaded}",
            f"  Skipped existing: {self.skipped_existing}",
            f"  Skipped invalid:  {self.skipped_invalid}",
            f"  Failed:           {self.failed}",
        ]
        if self.errors:
            lines.append("  Errors:")
            for err in self.errors:
                lines.append(f"    - {err}")
        return "\n".join(lines)


def _compute_sha256_and_size(file_path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    total_size = 0
    with open(file_path, "rb") as handle:
        while chunk := handle.read(8192):
            total_size += len(chunk)
            hasher.update(chunk)
    return hasher.hexdigest(), total_size


def migrate_local_documents(
    local_backend: LocalStorageBackend,
    r2_backend: StorageBackend,
    dry_run: bool = True,
) -> MigrationReport:
    """Copy local document files to R2 without deleting local files or overwriting existing R2 objects."""
    report = MigrationReport(dry_run=dry_run)
    root = local_backend.root

    if not root.exists():
        return report

    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.name.startswith("."):
            continue

        report.total_scanned += 1
        rel_key = path.relative_to(root).as_posix()

        try:
            local_backend._validate_storage_key(rel_key)
        except StorageError as exc:
            report.skipped_invalid += 1
            report.errors.append(f"Invalid key '{rel_key}': {exc}")
            continue

        parts = rel_key.split("/")
        tenant_id = UUID(parts[0])
        document_id = UUID(parts[1])
        ext = path.suffix.lower()
        mime_type = EXTENSION_TO_MIME.get(ext, "application/octet-stream")

        try:
            if r2_backend.file_exists(rel_key):
                report.skipped_existing += 1
                continue

            local_sha256, local_size = _compute_sha256_and_size(path)

            if dry_run:
                report.would_upload += 1
                continue

            with open(path, "rb") as file_obj:
                uploaded_key, uploaded_size, uploaded_sha256 = r2_backend.save_file(
                    tenant_id=tenant_id,
                    document_id=document_id,
                    file_obj=file_obj,
                    filename=path.name,
                    mime_type=mime_type,
                )

            if uploaded_key != rel_key or uploaded_size != local_size or uploaded_sha256 != local_sha256:
                raise StorageError(
                    f"Integrity verification failed for '{rel_key}': "
                    f"expected ({rel_key}, {local_size}, {local_sha256}), "
                    f"got ({uploaded_key}, {uploaded_size}, {uploaded_sha256})"
                )

            report.uploaded += 1
        except Exception as exc:
            report.failed += 1
            report.errors.append(f"Failed '{rel_key}': {exc}")

    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Safely migrate local document files to Cloudflare R2 (dry-run by default)."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Perform actual R2 uploads. Without this flag, runs in dry-run mode.",
    )
    args = parser.parse_args(argv)

    cfg = get_settings()
    local_backend = LocalStorageBackend(storage_root=cfg.storage_root)
    r2_backend = R2StorageBackend(settings_obj=cfg)
    report = migrate_local_documents(
        local_backend=local_backend,
        r2_backend=r2_backend,
        dry_run=not args.execute,
    )
    print(report.format_report())
    return 1 if report.failed > 0 else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
