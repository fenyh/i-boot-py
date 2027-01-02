import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from importlib import import_module
from ipaddress import ip_network
from pathlib import Path
from typing import Literal

from anyio import to_thread
from asyncpg import PostgresError
from fastapi import FastAPI, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from iboot.core.cache import Cache, MemoryCache, RedisCache
from iboot.core.database import Database, Session, Settings
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors, install_http

from . import __version__
from .core.logging import configure_logging
from .core.login_key import LoginKey
from .core.security import hasher
from .modules import (
    accounts,
    activity,
    assistant,
    auth,
    business,
    catalog,
    console,
    files,
    flow,
    jobs,
    roles,
)


def regions(path: Path) -> dict[str, str]:
    data: dict[str, str] = json.loads(path.read_text())
    return {str(ip_network(k)): v for k, v in data.items()}


def install_docs(app: FastAPI) -> None:
    from importlib.resources import files as resources

    directory = Path(str(resources("swagger_ui"))) / "static"

    @app.get("/docs", include_in_schema=False)
    async def docs() -> HTMLResponse:
        return HTMLResponse(
            '<!doctype html><link rel="icon" href="data:,"><title>i-boot API</title><link rel="stylesheet" href="/docs/swagger-ui.css"><div id="swagger-ui"></div><script src="/docs/swagger-ui-bundle.js"></script><script src="/docs/init.js"></script>'
        )

    @app.get("/docs/init.js", include_in_schema=False)
    async def init() -> Response:
        return Response(
            'SwaggerUIBundle({url:"/openapi.json",dom_id:"#swagger-ui",validatorUrl:null})',
            media_type="text/javascript",
        )

    @app.get("/docs/{asset}", include_in_schema=False)
    async def asset_file(asset: Literal["swagger-ui.css", "swagger-ui-bundle.js"]) -> FileResponse:
        return FileResponse(directory / asset)


def register_routes(app: FastAPI) -> None:
    import re

    from fastapi.routing import APIRoute, iter_route_contexts

    seen = set()
    for route in iter_route_contexts(app.routes):
        for method in getattr(route, "methods", None) or ():
            key = (method, re.sub(r"{[^}]+}", "{}", route.path_format or route.path or ""))
            if key in seen:
                raise ValueError(f"Duplicate route: {method} {route.path}")
            seen.add(key)
        original = route.original_route
        if not isinstance(original, APIRoute) or "GET" not in (original.methods or ()):
            continue
        for dependency in original.dependencies:
            source = getattr(dependency.dependency, "analytics", None)
            if source:
                name, permission, projection = source
                if name in app.state.analytics:
                    raise ValueError(f"Duplicate source: {name}")
                app.state.analytics[name] = (permission, projection)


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
        cache: Cache = (
            RedisCache(config.redis_url.get_secret_value()) if config.redis_url else MemoryCache()
        )
        app.state.cache = cache
        app.state.db = db
        limiter = flow.Flow(db, cache)
        app.state.flow = limiter
        limiter.hot_paths.update(app.state.hot_paths)
        scheduler = jobs.Scheduler(db, app.state.handlers)
        app.state.scheduler = scheduler
        app.state.analysis_slots = asyncio.Semaphore(config.analysis_concurrency)
        app.state.model_slots = asyncio.Semaphore(config.assistant_concurrency)
        task = None
        try:
            app.state.resources = await business.load(db)
            for name, predicate in app.state.predicates.items():
                app.state.resources[name].predicate = predicate
            for name, hook in app.state.before_save.items():
                app.state.resources[name].before_save = hook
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
            await cache.close()
            await db.engine.dispose()

    config = settings or Settings()
    app = FastAPI(
        title="i-boot-py",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        responses=errors(422, 500),
    )
    install_docs(app)
    app.state.analytics = {}
    app.state.predicates = {}
    app.state.before_save = {}
    app.state.hot_paths = set()
    app.state.handlers = {"cleanup": jobs.cleanup}
    for init in sorted(Path(__file__).with_name("extensions").glob("*/__init__.py")):
        module = import_module("iboot.extensions." + init.parent.name)
        app.include_router(module.router, prefix="/api")
        app.state.hot_paths.update(getattr(module, "hot_paths", ()))
        for target, entries in (
            (app.state.predicates, getattr(module, "predicates", {})),
            (app.state.before_save, getattr(module, "before_save", {})),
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
        for module in (accounts, roles, activity, catalog, jobs):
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

    if not config.api_only and config.admin_web:
        app.include_router(console.router)
    register_routes(app)
    if config.api_only or not config.admin_web:
        return app

    @app.get("/", include_in_schema=False)
    async def index() -> RedirectResponse:
        return RedirectResponse("/admin/")

    app.mount("/admin", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return app
