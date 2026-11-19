import asyncio
from app.db.base import Base
from sqlalchemy import text
from app.db.safety import require_test_database
from app.core.config import get_settings
from sqlalchemy.ext.asyncio import create_async_engine
settings = get_settings()

if not settings.test_migration_database_url:
    raise RuntimeError("TEST_MIGRATION_DATABASE_URL is not configured.")

require_test_database(
    settings.test_migration_database_url,
    "database reset",
    expected_username="rag_migrate"
)

import os

if os.getenv("ALLOW_TEST_DATABASE_RESET") != "YES":
    raise RuntimeError(
        "Database reset disabled. Set ALLOW_TEST_DATABASE_RESET=YES "
        "only when intentionally resetting the disposable test database."
    )


engine = create_async_engine(
    settings.test_migration_database_url,
    pool_pre_ping=True,
)

async def test():
    async with engine.begin() as conn:
        # Drop all tables
        await conn.run_sync(Base.metadata.drop_all)
        print('Tables dropped')
        
        # Verify
        from sqlalchemy import text
        result = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        print('Tables after drop:', result.fetchall())
        
        # Create tables
        from app.models import tenant, user, invite, group, folder, document, chunk, job, audit
        await conn.run_sync(Base.metadata.create_all)
        print('Tables created')
        
        result = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        print('Tables after create:', result.fetchall())

asyncio.run(test())