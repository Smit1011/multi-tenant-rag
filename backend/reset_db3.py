import asyncio
from app.db.engine import engine
from app.db.base import Base
from sqlalchemy import text

async def test():
    async with engine.begin() as conn:
        # Drop schema and recreate
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        print('Dropped schema and recreated')
        
        # Create tables
        from app.db.base import Base
        from app.models import tenant, user, invite, group, folder, document, chunk, job, audit
        await conn.run_sync(Base.metadata.create_all)
        print('Tables created')
        
        result = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        print('Tables:', result.fetchall())

asyncio.run(test())