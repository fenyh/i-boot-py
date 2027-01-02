import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from asyncpg import PostgresError
from fastapi import Depends, Request, Response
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


async def transaction(request: Request, response: Response) -> AsyncIterator[AsyncSession]:
    db: Database = request.app.state.db
    async with db.sessions() as session:
        committed = False
        try:
            yield session
            from .http import WRITES, audit_event

            # Commit successful writes with their audit. Middleware covers failed and standalone requests.
            record = (
                session.in_transaction()
                and request.method in WRITES
                and hasattr(request.state, "actor")
            )
            if record:
                route = request.scope.get("route")
                session.add(
                    audit_event(
                        request, response.status_code or getattr(route, "status_code", None) or 200
                    )
                )
            await session.commit()
            committed = True
        finally:
            for callback in getattr(
                request.state, "after_commit" if committed else "after_rollback", ()
            ):
                result = callback()
                if inspect.isawaitable(result):
                    await result
        request.state.audited = record


# Commit before sending success: the commit itself can fail.
Session = Annotated[AsyncSession, Depends(transaction, scope="function")]


type Callback = Callable[[], Awaitable[None] | None]


def after_rollback(request: Request, callback: Callback) -> None:
    request.state.after_rollback = [*getattr(request.state, "after_rollback", ()), callback]


def after_commit(request: Request, callback: Callback) -> None:
    request.state.after_commit = [*getattr(request.state, "after_commit", ()), callback]


def constraint_name(exc: IntegrityError) -> str | None:
    # asyncpg wraps server diagnostics in the adapted DBAPI exception.
    cause = exc.orig.__cause__ if exc.orig else None
    return str(cause.constraint_name) if isinstance(cause, PostgresError) else None
