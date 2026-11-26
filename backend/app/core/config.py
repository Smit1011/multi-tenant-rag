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
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7

    cors_origins: str = "http://localhost:8501"
    frontend_url: str = "http://localhost:8501"

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@example.com"
    smtp_use_tls: bool = False
    smtp_start_tls: bool = True
    smtp_timeout_seconds: float = 10.0
    email_max_retries: int = 3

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

    def validate_production_settings(self) -> None:
        """Validate critical security settings in production."""
        if not self.is_production:
            return

        errors: list[str] = []

        if self.debug:
            errors.append("DEBUG must be False in production.")

        insecure_secrets = {
            "dev-only-insecure-secret-change-me",
            "replace_with_a_secure_random_secret",
            "change_me",
            "secret",
        }
        if not self.jwt_secret_key or self.jwt_secret_key in insecure_secrets or len(self.jwt_secret_key) < 32:
            errors.append("JWT_SECRET_KEY must be a strong secret of at least 32 characters in production.")

        if "*" in self.cors_origin_list:
            errors.append("Wildcard '*' CORS origin is forbidden in production.")

        if not self.database_platform_url:
            errors.append("DATABASE_PLATFORM_URL must be configured in production.")

        if errors:
            raise ValueError("Production configuration validation failed:\n- " + "\n- ".join(errors))



@lru_cache
def get_settings() -> Settings:
    return Settings()
