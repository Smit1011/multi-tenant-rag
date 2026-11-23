from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Multi Tenant RAG"
    app_env: str = "development"
    debug: bool = True

    database_url: str = "postgresql+asyncpg://rag_app:change_me@localhost:5432/multi_tenant_rag"
    database_platform_url: str | None = None
    database_migration_url: str = "postgresql+asyncpg://rag_migrate:migrate_strong_pass@localhost:5432/multi_tenant_rag"
    database_echo: bool = False

    test_database_url: str | None = None
    test_database_platform_url: str | None = None
    test_migration_database_url: str | None = None

    jwt_secret_key: str = "dev-only-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    cors_origins: str = "http://localhost:8501"
    frontend_url: str = "http://localhost:8501"

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@example.com"
    smtp_use_tls: bool = True

    redis_url: str = "redis://localhost:6379/0"

    storage_root: str = "storage"
    max_upload_bytes: int = 25 * 1024 * 1024
    allowed_upload_types: str = "pdf,docx,md,txt"

    embedding_dim: int = 2560
    invite_ttl_hours: int = 72

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def allowed_upload_type_list(self) -> list[str]:
        return [
            item.strip().lower() for item in self.allowed_upload_types.split(",") if item.strip()
        ]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
