import argparse
import asyncio
import csv
import getpass
import os
from graphlib import TopologicalSorter
from itertools import batched
from pathlib import Path

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from iboot.core.cache import RedisCache
from iboot.core.database import Database, Settings
from iboot.core.security import Username, hash_password
from iboot.models import Catalog, User
from iboot.modules.catalog import Record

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


def read_areas(path: Path) -> dict[str, tuple[str, str]]:
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["code", "name", "parent_code"]:
            raise ValueError("Expected code,name,parent_code")
        for line, row in enumerate(reader, 2):
            item = Record(code=row["code"], name=row["name"])
            if item.code in rows or None in row or row["parent_code"] is None:
                raise ValueError(f"Invalid or duplicate area at line {line}")
            rows[item.code] = (item.name, row["parent_code"].strip())
    return rows


async def import_areas(db: Database, rows: dict[str, tuple[str, str]]) -> None:
    tree = TopologicalSorter(
        {code: [parent] if parent else [] for code, (_, parent) in rows.items()}
    )
    tree.prepare()
    ids: dict[str, int] = {}
    async with db.sessions.begin() as session:
        while tree.is_active():
            level = tree.get_ready()
            values = []
            for code in level:
                if code not in rows:
                    raise ValueError(f"Missing parent area: {code}")
                name, parent = rows[code]
                values.append(
                    dict(
                        kind="areas",
                        code=code,
                        name=name,
                        parent_id=ids.get(parent),
                        value="",
                        position=0,
                        enabled=True,
                    )
                )
            statement = insert(Catalog.metadata.tables["catalog"])
            await session.execute(
                statement.on_conflict_do_update(
                    constraint="uq_catalog_code",
                    set_={
                        "name": statement.excluded.name,
                        "parent_id": statement.excluded.parent_id,
                    },
                ),
                values,
            )
            for chunk in batched(level, 10000, strict=False):
                query = select(Catalog.code, Catalog.id).where(
                    Catalog.kind == "areas", Catalog.code.in_(chunk)
                )
                ids.update((await session.execute(query)).tuples().all())
            tree.done(*level)
    if db.settings.redis_url:
        cache = RedisCache(db.settings.redis_url.get_secret_value())
        try:
            await cache.invalidate("/api/app/areas")
        finally:
            await cache.close()


async def main() -> None:
    parser = argparse.ArgumentParser(description="Create an i-boot-py account")
    parser.add_argument("username", nargs="?")
    areas = parser.add_mutually_exclusive_group()
    areas.add_argument("--sample-areas", action="store_true")
    areas.add_argument("--areas", type=Path)
    parser.add_argument("--role", choices=ROLES, default="viewer")
    args = parser.parse_args()
    if args.sample_areas or args.areas:
        db = Database(Settings())
        try:
            rows = (
                await asyncio.to_thread(read_areas, args.areas)
                if args.areas
                else {
                    "990000": ("示例省", ""),
                    "990100": ("示例市", "990000"),
                    "990101": ("示例区", "990100"),
                }
            )
            await import_areas(db, rows)
            print(f"Imported {len(rows)} areas")
        except (ValueError, OSError, csv.Error) as exc:
            parser.error(str(exc))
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
