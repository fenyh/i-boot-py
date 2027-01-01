import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from iboot import models  # noqa: F401
from iboot.db import Base, Database, Settings


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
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
