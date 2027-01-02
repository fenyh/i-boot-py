from collections.abc import AsyncIterator
from typing import Annotated

from asyncpg import PostgresError
from fastapi import Depends, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import Settings as Settings


class Base(DeclarativeBase):
    pass


class Database:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            hide_parameters=True,
            pool_size=settings.pool_size,
            max_overflow=settings.max_overflow,
            pool_timeout=settings.pool_timeout,
            pool_recycle=settings.pool_recycle,
            connect_args={
                "timeout": settings.connect_timeout,
                "command_timeout": settings.command_timeout,
            },
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)


async def transaction(request: Request) -> AsyncIterator[AsyncSession]:
    db: Database = request.app.state.db
    async with db.sessions.begin() as session:
        yield session


# Commit before sending success: the commit itself can fail.
Session = Annotated[AsyncSession, Depends(transaction, scope="function")]


def constraint_name(exc: IntegrityError) -> str | None:
    # asyncpg wraps server diagnostics in the adapted DBAPI exception.
    cause = exc.orig.__cause__ if exc.orig else None
    return str(cause.constraint_name) if isinstance(cause, PostgresError) else None
