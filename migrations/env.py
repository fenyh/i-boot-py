import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from iboot import models  # noqa: F401
from iboot.core.database import Base, Database, Settings
from iboot.modules import product_model  # noqa: F401


def managed(
    obj: object, name: str | None, kind: str, reflected: bool, compare_to: object | None
) -> bool:
    # External tables are inputs to the generator, not owned by Alembic.
    return not (kind == "table" and reflected and compare_to is None)


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, include_object=managed)
    with context.begin_transaction():
        context.run_migrations()


async def run() -> None:
    db = Database(Settings())
    try:
        async with db.engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await db.engine.dispose()


asyncio.run(run())
