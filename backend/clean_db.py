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

async def clean_db():
    async with engine.begin() as conn:
        # Get all indexes
        from sqlalchemy import text
        result = await conn.execute(text("""
            SELECT indexname, tablename 
            FROM pg_indexes 
            WHERE schemaname = 'public' 
            AND indexname NOT LIKE 'pg_%'
        """))
        indexes = result.fetchall()
        for idx in indexes:
            await conn.execute(text(f'DROP INDEX IF EXISTS {idx[0]} CASCADE'))
            print(f'Dropped index: {idx[0]} on {idx[1]}')
        
        # Drop all tables
        await conn.run_sync(Base.metadata.drop_all)
        print('All tables and indexes dropped')

asyncio.run(clean_db())