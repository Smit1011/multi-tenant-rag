import asyncio
from app.db.engine import engine
from app.db.base import Base
from sqlalchemy import text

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