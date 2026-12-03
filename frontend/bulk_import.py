from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from frontend.api_client import ApiClient, ApiError
from frontend.config import config

EXTENSION_MIME_MAP: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
}


@dataclass
class BulkImportResult:
    uploaded: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)


def guess_mime_type(filename: str) -> str:
    ext = PurePosixPath(filename).suffix.lower()
    return EXTENSION_MIME_MAP.get(ext, "application/octet-stream")


def parse_acl_map(raw_json: bytes) -> dict[str, int]:
    """Parse documents_acl_map.json into normalized {relative_path: sensitivity}."""
    data = json.loads(raw_json.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("documents_acl_map.json must be a JSON object.")

    parsed: dict[str, int] = {}
    for raw_path, meta in data.items():
        if not isinstance(raw_path, str) or not isinstance(meta, dict):
            continue
        norm_path = raw_path.strip().replace("\\", "/").lstrip("/")
        if "sensitivity" not in meta:
            continue
        sensitivity = int(meta["sensitivity"])
        if not 0 <= sensitivity <= 3:
            raise ValueError(f"Sensitivity for '{norm_path}' must be between 0 and 3.")
        parsed[norm_path] = sensitivity
    return parsed


def _is_safe_zip_path(raw_name: str) -> bool:
    if not raw_name or "\x00" in raw_name or "\\" in raw_name or raw_name.startswith("/"):
        return False
    parts = PurePosixPath(raw_name).parts
    return not any(p in ("", ".", "..") for p in parts)


def resolve_acl_entry(zip_rel_path: str, acl_map: dict[str, int]) -> tuple[str | None, int]:
    """Match a zip entry path to (department_folder_name, sensitivity)."""
    norm = zip_rel_path.strip().replace("\\", "/").lstrip("/")
    parts = PurePosixPath(norm).parts

    candidates = [norm]
    if len(parts) >= 3:
        # Handle archives wrapped in a single top-level root folder (e.g. root/marketing/a.md)
        candidates.append("/".join(parts[1:]))

    matched_key = next((c for c in candidates if c in acl_map), None)
    sensitivity = acl_map[matched_key] if matched_key is not None else 0

    if matched_key and "/" in matched_key:
        dept_folder = matched_key.split("/", 1)[0]
    elif len(parts) >= 2:
        dept_folder = parts[-2]
    else:
        dept_folder = None

    return dept_folder, sensitivity


def bulk_import_zip(
    client: ApiClient,
    zip_bytes: bytes,
    acl_map: dict[str, int],
    existing_folders: list[dict[str, Any]],
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> BulkImportResult:
    """Extract supported files from a zip, create department folders, and apply sensitivities."""
    result = BulkImportResult()
    folder_id_by_name: dict[str, str] = {
        str(f["name"]): str(f["id"]) for f in existing_folders if f.get("name") and f.get("id")
    }
    allowed_exts = {f".{ext.lstrip('.')}" for ext in config.allowed_upload_types}

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        entries = [
            info
            for info in zf.infolist()
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and not PurePosixPath(info.filename).name.startswith(".")
        ]

        total = len(entries)
        for idx, info in enumerate(entries, start=1):
            rel_path = info.filename
            if progress_cb:
                progress_cb(idx, total, rel_path)

            if not _is_safe_zip_path(rel_path):
                result.skipped += 1
                result.errors.append(f"Skipped unsafe path: {rel_path}")
                continue

            filename = PurePosixPath(rel_path).name
            ext = PurePosixPath(filename).suffix.lower()
            if ext not in allowed_exts:
                result.skipped += 1
                continue

            raw_bytes = zf.read(info)
            if not raw_bytes or len(raw_bytes) > config.max_upload_bytes:
                result.skipped += 1
                result.errors.append(f"Skipped empty or oversized file: {rel_path}")
                continue

            dept_folder, sensitivity = resolve_acl_entry(rel_path, acl_map)

            folder_id: str | None = None
            if dept_folder:
                if dept_folder not in folder_id_by_name:
                    try:
                        created_folder = client.create_folder(dept_folder, sensitivity=0)
                        folder_id_by_name[dept_folder] = str(created_folder["id"])
                    except ApiError as exc:
                        result.failed += 1
                        result.errors.append(
                            f"Folder '{dept_folder}' failed ({exc.status_code}): {exc.detail}"
                        )
                        continue
                folder_id = folder_id_by_name[dept_folder]

            try:
                created_doc = client.upload_document(
                    file_bytes=raw_bytes,
                    filename=filename,
                    mime_type=guess_mime_type(filename),
                    folder_id=folder_id,
                )
                if int(created_doc.get("sensitivity", 0)) != sensitivity:
                    client.update_document(created_doc["id"], sensitivity=sensitivity)
                result.uploaded += 1
            except ApiError as exc:
                result.failed += 1
                result.errors.append(f"{rel_path}: ({exc.status_code}) {exc.detail}")

    return result
