import argparse
import asyncio
import getpass
import os
import re

from anyio import to_thread
from sqlalchemy.dialects.postgresql import insert

from .auth import hasher
from .db import Database, Settings
from .models import Grant, Role, User
from .products import READ, WRITE

ROLES = {"admin": [READ, WRITE], "viewer": [READ]}


async def create_user(db: Database, username: str, password: str, role: str) -> bool:
    encoded = await to_thread.run_sync(hasher.hash, password)
    async with db.sessions.begin() as session:
        new_role = await session.scalar(
            insert(Role).values(name=role).on_conflict_do_nothing().returning(Role.name)
        )
        if new_role:
            session.add_all(Grant(role=role, permission=p) for p in ROLES[role])
        user_id = await session.scalar(
            insert(User)
            .values(username=username, password_hash=encoded, role=role)
            .on_conflict_do_nothing(index_elements=[User.username])
            .returning(User.id)
        )
        return user_id is not None


async def main() -> None:
    parser = argparse.ArgumentParser(description="Create an i-boot-py account")
    parser.add_argument("username")
    parser.add_argument("--role", choices=ROLES, default="viewer")
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]{1,64}", args.username):
        parser.error("Use 1-64 letters, digits, underscores, dots or hyphens")
    password = os.environ.get("IBOOT_NEW_PASSWORD") or getpass.getpass("New password: ")
    if not 12 <= len(password) <= 256:
        parser.error("Password must contain 12-256 characters")
    db = Database(Settings())
    try:
        if not await create_user(db, args.username, password, args.role):
            parser.error("Username already exists")
    finally:
        await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
