from __future__ import annotations

import io
import json
import threading
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from frontend.api_client import ApiClient, ApiError
from frontend.config import config

try:
    from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx
except ImportError:  # pragma: no cover - headless fallback
    add_script_run_ctx = None  # type: ignore[assignment]
    get_script_run_ctx = None  # type: ignore[assignment]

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
    folders_created: int = 0
    departments_created: int = 0
    acls_applied: int = 0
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
    existing_groups: list[dict[str, Any]] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    max_workers: int | None = None,
) -> BulkImportResult:
    """Import zip documents, auto-create folders & departments, and apply ACLs concurrently."""
    result = BulkImportResult()
    workers = max(1, max_workers if max_workers is not None else config.bulk_import_workers)
    folder_id_by_name: dict[str, str] = {
        str(f["name"]): str(f["id"]) for f in existing_folders if f.get("name") and f.get("id")
    }
    dept_id_by_name: dict[str, str] = {
        str(g["name"]): str(g["id"])
        for g in (existing_groups or [])
        if g.get("name") and g.get("id")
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

        # Pre-scan paths & sizes only (avoid holding all extracted file bytes in RAM at once).
        pending: list[tuple[zipfile.ZipInfo, str, str, str | None, int]] = []
        discovered_depts: list[str] = []
        for info in entries:
            rel_path = info.filename
            if not _is_safe_zip_path(rel_path):
                result.skipped += 1
                result.errors.append(f"Skipped unsafe path: {rel_path}")
                continue
            filename = PurePosixPath(rel_path).name
            if PurePosixPath(filename).suffix.lower() not in allowed_exts:
                result.skipped += 1
                continue
            if info.file_size == 0 or info.file_size > config.max_upload_bytes:
                result.skipped += 1
                result.errors.append(f"Skipped empty or oversized file: {rel_path}")
                continue
            dept_folder, sensitivity = resolve_acl_entry(rel_path, acl_map)
            if dept_folder and dept_folder not in discovered_depts:
                discovered_depts.append(dept_folder)
            pending.append((info, rel_path, filename, dept_folder, sensitivity))

        with client.pooled():
            for dept in discovered_depts:
                if dept not in folder_id_by_name:
                    try:
                        created_folder = client.create_folder(dept, sensitivity=0)
                        folder_id_by_name[dept] = str(created_folder["id"])
                        result.folders_created += 1
                    except ApiError as exc:
                        result.errors.append(
                            f"Folder '{dept}' failed ({exc.status_code}): {exc.detail}"
                        )
                if dept not in dept_id_by_name:
                    try:
                        created_dept = client.create_group(dept, description=f"{dept} department")
                        dept_id_by_name[dept] = str(created_dept["id"])
                        result.departments_created += 1
                    except ApiError as exc:
                        result.errors.append(
                            f"Department '{dept}' failed ({exc.status_code}): {exc.detail}"
                        )

            all_dept_ids = list(dept_id_by_name.values())
            zip_lock = threading.Lock()
            script_ctx = get_script_run_ctx() if get_script_run_ctx is not None else None

            def _process_one(
                item: tuple[zipfile.ZipInfo, str, str, str | None, int],
            ) -> tuple[str, str, int, str | None]:
                if script_ctx is not None and add_script_run_ctx is not None:
                    add_script_run_ctx(threading.current_thread(), script_ctx)

                info, rel_path, filename, dept_folder, sensitivity = item
                with zip_lock:
                    raw_bytes = zf.read(info)
                if not raw_bytes or len(raw_bytes) > config.max_upload_bytes:
                    return ("skipped", rel_path, 0, f"Skipped empty or oversized file: {rel_path}")

                folder_id = folder_id_by_name.get(dept_folder) if dept_folder else None
                acls_done = 0
                try:
                    created_doc = client.upload_document(
                        file_bytes=raw_bytes,
                        filename=filename,
                        mime_type=guess_mime_type(filename),
                        folder_id=folder_id,
                    )
                    doc_id = str(created_doc["id"])
                    if int(created_doc.get("sensitivity", 0)) != sensitivity:
                        client.update_document(doc_id, sensitivity=sensitivity)

                    # Option B: Level 0 is shared across all departments; Level 1-3 is dept-only.
                    target_dept_ids = (
                        all_dept_ids
                        if sensitivity == 0
                        else (
                            [dept_id_by_name[dept_folder]]
                            if dept_folder in dept_id_by_name
                            else []
                        )
                    )
                    for dept_id in target_dept_ids:
                        client.upsert_document_acl(doc_id, "group", dept_id, "allow")
                        acls_done += 1
                    return ("uploaded", rel_path, acls_done, None)
                except ApiError as exc:
                    return (
                        "failed",
                        rel_path,
                        acls_done,
                        f"{rel_path}: ({exc.status_code}) {exc.detail}",
                    )

            total = len(pending)
            if total == 0:
                return result

            def _record(outcome: tuple[str, str, int, str | None], idx: int) -> None:
                status_kind, rel_path, acls_done, err = outcome
                result.acls_applied += acls_done
                if status_kind == "uploaded":
                    result.uploaded += 1
                elif status_kind == "skipped":
                    result.skipped += 1
                else:
                    result.failed += 1
                if err:
                    result.errors.append(err)
                if progress_cb:
                    progress_cb(idx, total, rel_path)

            if workers == 1 or total == 1:
                for idx, item in enumerate(pending, start=1):
                    _record(_process_one(item), idx)
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_process_one, item) for item in pending]
                    for idx, future in enumerate(as_completed(futures), start=1):
                        _record(future.result(), idx)

    return result
