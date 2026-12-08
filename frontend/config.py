from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load root .env if present (without overriding explicit environment variables)
_ROOT_ENV = Path(__file__).resolve().parents[1] / ".env"
if _ROOT_ENV.exists():
    load_dotenv(_ROOT_ENV, override=False)


@dataclass(frozen=True)
class FrontendConfig:
    app_name: str = os.getenv("APP_NAME", "Multi Tenant RAG")
    api_base_url: str = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
    request_timeout_seconds: float = float(os.getenv("FRONTEND_API_TIMEOUT", "30.0"))
    query_timeout_seconds: float = float(os.getenv("FRONTEND_QUERY_TIMEOUT", "60.0"))
    max_upload_bytes: int = int(os.getenv("MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
    bulk_import_workers: int = max(1, int(os.getenv("BULK_IMPORT_WORKERS", "3")))
    allowed_upload_types: tuple[str, ...] = tuple(
        ext.strip().lower().lstrip(".")
        for ext in os.getenv("ALLOWED_UPLOAD_TYPES", "pdf,docx,md,txt").split(",")
        if ext.strip()
    )


config = FrontendConfig()
