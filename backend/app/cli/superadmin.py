from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.base import Base
from app.models.user import User


settings = get_settings()

engine = create_async_engine(settings.database_url, echo=settings.database_echo)
async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def bootstrap_superadmin(email: str, password: str, full_name: str = "Super Admin") -> User:
    async with async_session() as session:
        # Check if superadmin already exists
        stmt = select(User).where(User.is_superadmin.is_(True))
        result = await session.execute(stmt)
        existing = result.scalar_one_or_none()
        if existing:
            print(f"Superadmin already exists: {existing.email}")
            return existing

        # Create superadmin user
        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name=full_name,
            is_active=True,
            is_superadmin=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        print(f"Superadmin created: {user.email} (id: {user.id})")
        return user


async def remove_superadmin(email: str) -> bool:
    async with async_session() as session:
        stmt = select(User).where(User.email == email, User.is_superadmin.is_(True))
        result = await session.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            print(f"No superadmin found with email: {email}")
            return False
        user.is_superadmin = False
        await session.commit()
        print(f"Superadmin flag removed from: {email}")
        return True


async def list_superadmins() -> list[User]:
    async with async_session() as session:
        stmt = select(User).where(User.is_superadmin.is_(True))
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def main() -> int:
    parser = argparse.ArgumentParser(description="Superadmin management CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # bootstrap
    bootstrap_parser = subparsers.add_parser("bootstrap", help="Create first superadmin")
    bootstrap_parser.add_argument("--email", required=True, help="Superadmin email")
    bootstrap_parser.add_argument("--password", required=True, help="Superadmin password")
    bootstrap_parser.add_argument("--full-name", default="Super Admin", help="Full name")

    # remove
    remove_parser = subparsers.add_parser("remove", help="Remove superadmin flag")
    remove_parser.add_argument("--email", required=True, help="Superadmin email")

    # list
    subparsers.add_parser("list", help="List all superadmins")

    args = parser.parse_args()

    try:
        if args.command == "bootstrap":
            await bootstrap_superadmin(args.email, args.password, args.full_name)
        elif args.command == "remove":
            await remove_superadmin(args.email)
        elif args.command == "list":
            superadmins = await list_superadmins()
            if not superadmins:
                print("No superadmins found")
            else:
                for sa in superadmins:
                    print(f"  {sa.email} (id: {sa.id}, active: {sa.is_active})")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))