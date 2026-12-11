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

    storage_provider: str = "local"
    storage_root: str = "storage"
    max_upload_bytes: int = 25 * 1024 * 1024
    allowed_upload_types: str = "pdf,docx,md,txt"

    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""
    r2_endpoint_url: str = ""
    r2_region: str = "auto"

    b2_access_key_id: str = ""
    b2_secret_access_key: str = ""
    b2_bucket_name: str = ""
    b2_endpoint_url: str = ""
    b2_region: str = ""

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

    @property
    def resolved_r2_endpoint_url(self) -> str:
        if self.r2_endpoint_url.strip():
            return self.r2_endpoint_url.strip().rstrip("/")
        if self.r2_account_id.strip():
            return f"https://{self.r2_account_id.strip()}.r2.cloudflarestorage.com"
        return ""

    @property
    def resolved_s3_access_key_id(self) -> str:
        return self.b2_access_key_id.strip() or self.r2_access_key_id.strip()

    @property
    def resolved_s3_secret_access_key(self) -> str:
        return self.b2_secret_access_key.strip() or self.r2_secret_access_key.strip()

    @property
    def resolved_s3_bucket_name(self) -> str:
        return self.b2_bucket_name.strip() or self.r2_bucket_name.strip()

    @property
    def resolved_s3_endpoint_url(self) -> str:
        return self.b2_endpoint_url.strip().rstrip("/") or self.resolved_r2_endpoint_url

    @property
    def resolved_s3_region(self) -> str:
        return self.b2_region.strip() or self.r2_region.strip() or "auto"

    def validate_storage_settings(self) -> None:
        """Validate storage provider settings without requiring R2/B2 credentials in local mode."""
        provider = (self.storage_provider or "local").strip().lower()
        if provider == "local":
            return
        if provider not in ("r2", "b2"):
            raise ValueError(
                f"Unsupported STORAGE_PROVIDER '{self.storage_provider}'. Expected 'local', 'r2', or 'b2'."
            )

        prefix = "B2" if provider == "b2" else "R2"
        missing: list[str] = []
        if not self.resolved_s3_access_key_id:
            missing.append(f"{prefix}_ACCESS_KEY_ID")
        if not self.resolved_s3_secret_access_key:
            missing.append(f"{prefix}_SECRET_ACCESS_KEY")
        if not self.resolved_s3_bucket_name:
            missing.append(f"{prefix}_BUCKET_NAME")
        if not self.resolved_s3_endpoint_url:
            missing.append(
                "B2_ENDPOINT_URL" if provider == "b2" else "R2_ENDPOINT_URL (or R2_ACCOUNT_ID)"
            )

        if missing:
            raise ValueError(
                f"Object storage selected (STORAGE_PROVIDER={provider}), but required settings are missing: "
                + ", ".join(missing)
            )

    def validate_production_settings(self) -> None:
        """Validate critical security settings in production."""
        if not self.is_production:
            return

        errors: list[str] = []

        try:
            self.validate_storage_settings()
        except ValueError as exc:
            errors.append(str(exc))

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
