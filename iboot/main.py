import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from importlib import import_module
from ipaddress import ip_network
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
from .core.config import hidden_permissions
from .core.logging import configure_logging
from .core.login_key import LoginKey
from .core.security import hasher
from .models import Catalog
from .modules import accounts, assistant, auth, business, catalog, files, flow, jobs
from .modules.auth import Current, permissions


def regions(path: Path) -> dict[str, str]:
    data: dict[str, str] = json.loads(path.read_text())
    return {str(ip_network(k)): v for k, v in data.items()}


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        app.state.regions = (
            await to_thread.run_sync(regions, config.ip_regions) if config.ip_regions else {}
        )
        app.state.login_key = (
            await to_thread.run_sync(LoginKey, config.login_key) if config.login_key else None
        )
        db = Database(config)
        app.state.db = db
        limiter = flow.Flow(db)
        app.state.flow = limiter
        limiter.hot_paths.update(app.state.hot_paths)
        scheduler = jobs.Scheduler(db, app.state.handlers)
        app.state.scheduler = scheduler
        app.state.analysis_slots = asyncio.Semaphore(config.analysis_concurrency)
        task = None
        try:
            app.state.resources = await business.load(db)
            if config.rules:
                await limiter.reload()
            app.state.dummy_hash = await to_thread.run_sync(hasher.hash, secrets.token_hex())
            if not config.api_only:
                try:
                    await scheduler.register()
                except (OSError, PostgresError, TimeoutError):
                    if config.scheduler:
                        raise
                    jobs.logger.warning(
                        "Database unavailable during job registration", exc_info=True
                    )
                if config.scheduler:
                    task = asyncio.create_task(scheduler.loop())
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await scheduler.stop()
            await limiter.client.aclose()
            if limiter.redis:
                await limiter.redis.aclose()
            await db.engine.dispose()

    config = settings or Settings()
    app = FastAPI(
        title="i-boot-py", version=__version__, lifespan=lifespan, responses=errors(422, 500)
    )
    app.state.analytics = {}
    app.state.hot_paths = set()
    app.state.handlers = {"cleanup": jobs.cleanup, "heartbeat": jobs.heartbeat}
    for init in sorted(Path(__file__).with_name("extensions").glob("*/__init__.py")):
        module = import_module("iboot.extensions." + init.parent.name)
        app.include_router(module.router, prefix="/api")
        app.state.hot_paths.update(getattr(module, "hot_paths", ()))
        for target, entries in (
            (app.state.handlers, getattr(module, "handlers", {})),
            (app.state.analytics, getattr(module, "analytics", {})),
        ):
            if target.keys() & entries.keys():
                raise ValueError(f"Duplicate extension in {init.parent.name}")
            target.update(entries)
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
        grants -= hidden_permissions(config)
        menus = list(
            await session.scalars(
                select(Catalog)
                .where(Catalog.kind == "menus")
                .order_by(Catalog.position, Catalog.id)
            )
        )
        by_id = {m.id: m for m in menus}
        by_code = {m.code: m for m in menus}
        visible: dict[int, Catalog] = {}
        pages = []
        for permission in sorted(grants):
            if not permission.endswith(":read"):
                continue
            code = permission.split(":")[0]
            for page in [code, "runs"] if code == "jobs" else [code]:
                chain = []
                entry = by_code.get(page)
                while entry and entry.enabled:
                    chain.append(entry)
                    entry = by_id.get(entry.parent_id) if entry.parent_id else None
                if not entry or page == "menus":
                    pages.append(page)
                    visible.update((m.id, m) for m in chain)
        specs = [
            await resource.describe(session)
            for name, resource in resources.items()
            if name in pages
        ]
        return Result(
            data={
                "grantable": sorted(grants - auth.RESERVED - {"jobs:write", "sessions:write"})
                if user.role == "admin"
                else [],
                "pages": pages,
                "menus": [
                    {"id": m.id, "parent_id": m.parent_id, "code": m.code, "name": m.name}
                    for m in menus
                    if m.id in visible
                ],
                "actions": [m.code for m in menus if m.code in grants and not m.enabled],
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
