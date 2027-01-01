import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio import to_thread
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import auth, products
from .db import Database, Session, Settings
from .http import Problem, Result, errors, install_http


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings or Settings())
        app.state.db = db
        try:
            app.state.dummy_hash = await to_thread.run_sync(auth.hasher.hash, secrets.token_hex())
            yield
        finally:
            await db.engine.dispose()

    app = FastAPI(title="i-boot-py", version="0.1.0", lifespan=lifespan, responses=errors(422, 500))
    install_http(app)
    app.include_router(auth.router, prefix="/api")
    app.include_router(products.router, prefix="/api")

    @app.get("/health", tags=["Operations"], responses=errors(503))
    async def health(session: Session) -> Result[str]:
        try:
            await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise Problem(503, 50300, "Database unavailable") from exc
        return Result(data="up")

    return app
