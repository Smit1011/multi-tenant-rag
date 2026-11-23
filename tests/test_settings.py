from __future__ import annotations

from app.core.config import Settings, get_settings


def test_settings_defaults() -> None:
    settings = get_settings()

    assert settings.embedding_dim == 2560
    assert settings.invite_ttl_hours == 72
    assert settings.jwt_algorithm == "HS256"


def test_cors_origins_are_split_and_trimmed() -> None:
    settings = Settings(cors_origins="http://localhost:8501, http://192.168.1.10:8501")

    assert settings.cors_origin_list == [
        "http://localhost:8501",
        "http://192.168.1.10:8501",
    ]


def test_upload_types_are_normalized() -> None:
    settings = Settings(allowed_upload_types="PDF, Docx ,md")

    assert settings.allowed_upload_type_list == ["pdf", "docx", "md"]


def test_database_platform_url_setting() -> None:
    settings = Settings(
        database_platform_url="postgresql+asyncpg://rag_platform:secret@localhost:5432/multi_tenant_rag",
        test_database_platform_url="postgresql+asyncpg://rag_platform:secret@localhost:5432/multi_tenant_rag_test",
    )

    assert settings.database_platform_url == "postgresql+asyncpg://rag_platform:secret@localhost:5432/multi_tenant_rag"
    assert settings.test_database_platform_url == "postgresql+asyncpg://rag_platform:secret@localhost:5432/multi_tenant_rag_test"

