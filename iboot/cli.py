import argparse
import asyncio
import getpass
import os

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.dialects.postgresql import insert

from iboot.core.database import Database, Settings
from iboot.core.security import Username, hash_password
from iboot.models import Catalog, User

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
    parser.add_argument("username", nargs="?")
    parser.add_argument("--sample-areas", action="store_true")
    parser.add_argument("--role", choices=ROLES, default="viewer")
    args = parser.parse_args()
    if args.sample_areas:
        db = Database(Settings())
        try:
            async with db.sessions.begin() as session:
                parent = None
                for code, name in (
                    ("demo01", "示例省"),
                    ("demo0101", "示例市"),
                    ("demo010101", "示例区"),
                ):
                    parent = await session.scalar(
                        insert(Catalog)
                        .values(
                            kind="areas",
                            code=code,
                            name=name,
                            value="",
                            position=0,
                            parent_id=parent,
                            enabled=True,
                        )
                        .on_conflict_do_nothing()
                        .returning(Catalog.id)
                    )
                    if parent is None:
                        parser.error("Sample area already exists")
        finally:
            await db.engine.dispose()
        return
    if not args.username:
        parser.error("Username required")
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
