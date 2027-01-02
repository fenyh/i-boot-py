import argparse
import asyncio
import getpass
import os

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.dialects.postgresql import insert

from iboot.core.database import Database, Settings
from iboot.core.security import Username, hash_password
from iboot.models import User

ROLES = ("admin", "viewer")


async def create_user(db: Database, username: str, password: str, role: str) -> bool:
    encoded = await hash_password(password)
    async with db.sessions.begin() as session:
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
    try:
        TypeAdapter(Username).validate_python(args.username)
    except ValidationError:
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
