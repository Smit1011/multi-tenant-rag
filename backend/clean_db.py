import asyncio
from app.db.engine import engine
from app.db.base import Base
from sqlalchemy import text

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