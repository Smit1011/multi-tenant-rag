import asyncio
from app.db.engine import engine
from sqlalchemy import text

async def check_db():
    async with engine.begin() as conn:
        result = await conn.execute(text("SELECT indexname, tablename FROM pg_indexes WHERE schemaname = 'public' AND indexname NOT LIKE 'pg_%'"))
        print('All indexes:', result.fetchall())
        
        result = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        print('Tables:', result.fetchall())
        
        result = await conn.execute(text("SELECT * FROM pg_class WHERE relname = 'audit_log'"))
        print('audit_log table:', result.fetchall())
        
        result = await conn.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = 'audit_log'"))
        print('audit_log indexes:', result.fetchall())

asyncio.run(check_db())