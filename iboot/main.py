import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from anyio import to_thread
from asyncpg import PostgresError
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from iboot.core.database import Database, Session, Settings
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors, install_http

from . import __version__
from .core.logging import configure_logging
from .core.login_key import LoginKey
from .core.security import hasher
from .models import Catalog
from .modules import accounts, assistant, auth, business, catalog, files, flow, jobs
from .modules.auth import Current, permissions


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        app.state.login_key = (
            await to_thread.run_sync(LoginKey, config.login_key) if config.login_key else None
        )
        db = Database(config)
        app.state.db = db
        limiter = flow.Flow(db)
        app.state.flow = limiter
        task = (
            asyncio.create_task(jobs.scheduler(db))
            if config.scheduler and not config.api_only
            else None
        )
        try:
            app.state.resources = await business.load(db)
            if config.rules:
                await limiter.reload()
            app.state.dummy_hash = await to_thread.run_sync(hasher.hash, secrets.token_hex())
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if limiter.redis:
                await limiter.redis.aclose()
            await db.engine.dispose()

    config = settings or Settings()
    app = FastAPI(
        title="i-boot-py", version=__version__, lifespan=lifespan, responses=errors(422, 500)
    )
    app.state.analytics = {}
    install_http(app)
    app.include_router(auth.router, prefix="/api")
    app.include_router(business.router, prefix="/api")
    if not config.api_only:
        for module in (accounts, catalog, jobs):
            app.include_router(module.router, prefix="/api")
    app.include_router(flow.public, prefix="/api")
    if config.rules and not config.api_only:
        app.include_router(flow.router, prefix="/api")
    if config.assistant_url and not config.api_only:
        app.include_router(assistant.router, prefix="/api")
    if config.upload:
        app.include_router(files.router, prefix="/api")
    if config.products:
        from .modules import products

        app.include_router(products.router, prefix="/api")

    @app.get("/health/live")
    async def live() -> Result[str]:
        return Result(data="up")

    @app.get("/health/ready", responses=errors(503))
    @app.get("/health", tags=["Operations"], responses=errors(503))
    async def health(session: Session) -> Result[str]:
        try:
            await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, PostgresError, OSError, TimeoutError) as exc:
            raise Problem(Error.DATABASE_UNAVAILABLE, "Database unavailable") from exc
        return Result(data="up")

    if config.api_only or not config.admin_web:
        return app

    @app.get("/api/console")
    async def console(user: Current, session: Session) -> Result[dict[str, object]]:
        resources: dict[str, business.Resource] = app.state.resources
        grants = set(await session.scalars(permissions(user)))
        specs = [
            await resource.describe(session)
            for name, resource in resources.items()
            if name + ":read" in grants
        ]
        menus = await session.scalars(
            select(Catalog).where(Catalog.kind == "menus").order_by(Catalog.position)
        )
        return Result(
            data={
                "menus": [{"code": m.code, "name": m.name, "enabled": m.enabled} for m in menus],
                "products": config.products,
                "rules": config.rules,
                "upload": config.upload,
                "assistant": bool(config.assistant_url),
                "business": specs,
            }
        )

    @app.get("/", include_in_schema=False)
    async def index() -> RedirectResponse:
        return RedirectResponse("/admin/")

    app.mount("/admin", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return app
