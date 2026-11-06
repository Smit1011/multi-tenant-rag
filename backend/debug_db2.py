import asyncio
from app.db.engine import engine
from sqlalchemy import text

async def check_db():
    async with engine.begin() as conn:
        result = await conn.execute(text("""
            SELECT relname, relkind 
            FROM pg_class 
            WHERE relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = 'public')
            AND (relname LIKE '%audit%' OR relname LIKE '%ix_audit%')
        """)
        print('Audit-related relations:', result.fetchall())
        
        result = await conn.execute(text("SELECT * FROM pg_class WHERE relname = 'ix_audit_log_request_id'"))
        print('ix_audit_log_request_id:', result.fetchall())
        
        result = await conn.execute(text("SELECT * FROM pg_indexes WHERE indexname = 'ix_audit_log_request_id'"))
        print('ix_audit_log_request_id in pg_indexes:', result.fetchall())

asyncio.run(check_db())