import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Self

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, model_validator
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.models import Catalog, Rule

from .auth import require

router = APIRouter(prefix="/rules", tags=["Rate limits"])
public = APIRouter(prefix="/app", tags=["Public"])
AREA = "/api/app/areas"


class Policy(BaseModel):
    resource: str = Field(min_length=1, max_length=500)
    mode: Literal["local", "global", "hot", "outbound"]
    requests: int = Field(ge=1, le=1000000)
    seconds: int = Field(ge=1, le=86400)
    enabled: bool = True

    @model_validator(mode="after")
    def target(self) -> Self:
        if self.mode == "outbound":
            if not self.resource.startswith(("http://", "https://")):
                raise ValueError("Expected an outbound URL")
        elif not self.resource.startswith("/api/") or self.resource.startswith("/api/rules"):
            raise ValueError("Expected API path")
        return self


class RuleView(Policy):
    id: int


class Flow:
    def __init__(self, db: Database):
        self.db = db
        url = db.settings.redis_url
        self.redis = Redis.from_url(url.get_secret_value(), socket_timeout=3) if url else None
        self.rules: dict[str, Policy] = {}
        self.counts: dict[str, tuple[int, int]] = {}
        self.cache: dict[tuple[str, str], Any] = {}
        self.hot_paths = {AREA}
        self.client = httpx.AsyncClient(timeout=30, trust_env=False)

    async def reload(self) -> None:
        async with self.db.sessions() as session:
            rules = await session.scalars(select(Rule).where(Rule.enabled))
            self.rules = {r.resource: Policy.model_validate(r, from_attributes=True) for r in rules}
        self.counts.clear()
        self.cache.clear()

    def remove(self, resource: str) -> None:
        self.rules.pop(resource, None)
        self.counts.pop(resource, None)
        for key in list(self.cache):
            if key[0] == resource:
                del self.cache[key]

    def apply(self, rule: Policy) -> None:
        self.remove(rule.resource)
        if rule.enabled:
            self.rules[rule.resource] = rule

    async def cached[T](self, path: str, load: Callable[[], Awaitable[T]], *, scope: str) -> T:
        rule = self.rules.get(path)
        if not rule or rule.mode != "hot":
            return await load()
        key = (path, scope)
        if not await self.allowed(path):
            if key not in self.cache:
                raise Problem(Error.RATE_LIMIT, "Too many requests")
            value: T = self.cache[key]
            return value
        value = await load()
        if len(self.cache) >= 256:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = value
        return value

    async def outbound(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if not await self.allowed(url):
            raise Problem(Error.RATE_LIMIT, "Outbound limit reached")
        return await self.client.request(method, url, **kwargs)

    async def allowed(self, target: str) -> bool:
        try:
            return await self._allowed(target)
        except RedisError as exc:
            raise Problem(Error.LIMIT_UNAVAILABLE, "Rate limit service unavailable") from exc

    async def _allowed(self, target: str) -> bool:
        rule = self.rules.get(target)
        if not rule:
            return True
        window = int(time.time()) // rule.seconds
        if rule.mode == "global":
            if self.redis is None:
                return False
            key = f"iboot:{target}:{rule.seconds}:{window}"
            async with self.redis.pipeline() as pipe:
                pipe.execute_command("INCR", key)
                pipe.execute_command("EXPIRE", key, rule.seconds + 1)
                result = await pipe.execute()
            return bool(result[0] <= rule.requests)
        previous, count = self.counts.get(target, (window, 0))
        count = count + 1 if previous == window else 1
        self.counts[target] = (window, count)
        return count <= rule.requests


@router.get("", dependencies=[require("rules:read")])
async def rules(session: Session) -> Result[list[RuleView]]:
    rows = await session.scalars(select(Rule).order_by(Rule.id))
    return Result(data=[RuleView.model_validate(row, from_attributes=True) for row in rows])


@router.post("", dependencies=[require("rules:write")])
async def save(body: Policy, session: Session, request: Request) -> Result[None]:
    if body.mode == "hot" and body.resource not in request.app.state.flow.hot_paths:
        raise Problem(Error.INVALID_RECORD, "This query does not support hot caching")
    if body.mode == "global" and request.app.state.flow.redis is None:
        raise Problem(Error.REDIS_REQUIRED, "Global limits require Redis")
    values = body.model_dump()
    await session.execute(
        insert(Rule)
        .values(**values)
        .on_conflict_do_update(index_elements=[Rule.resource], set_=values)
    )
    await session.commit()
    request.app.state.flow.apply(body)
    return Result(data=None)


@router.delete("/{key}", dependencies=[require("rules:write")])
async def remove(key: int, request: Request, session: Session) -> Result[None]:
    resource = await session.scalar(delete(Rule).where(Rule.id == key).returning(Rule.resource))
    await session.commit()
    if resource:
        request.app.state.flow.remove(resource)
    return Result(data=None)


@public.get("/areas")
async def areas(request: Request, session: Session) -> Result[list[dict[str, object]]]:
    flow: Flow = request.app.state.flow

    async def load() -> list[dict[str, object]]:
        rows = await session.execute(
            select(Catalog.id, Catalog.name, Catalog.code, Catalog.parent_id)
            .where(Catalog.kind == "areas", Catalog.enabled)
            .order_by(Catalog.position, Catalog.id)
        )
        return [dict(row) for row in rows.mappings()]

    return Result(data=await flow.cached(AREA, load, scope="public"))


@public.get("/areas/{key}")
async def area(key: int, session: Session) -> Result[dict[str, object]]:
    row = (
        (
            await session.execute(
                select(Catalog.id, Catalog.name, Catalog.code, Catalog.parent_id).where(
                    Catalog.kind == "areas", Catalog.enabled, Catalog.id == key
                )
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise Problem(Error.CATALOG_NOT_FOUND, "Unknown area")
    return Result(data=dict(row))


@public.get("/areas/{key}/children")
async def children(key: int, session: Session) -> Result[list[dict[str, object]]]:
    rows = await session.execute(
        select(Catalog.id, Catalog.name, Catalog.code, Catalog.parent_id)
        .where(Catalog.kind == "areas", Catalog.enabled, Catalog.parent_id == key)
        .order_by(Catalog.position, Catalog.id)
    )
    return Result(data=[dict(r) for r in rows.mappings()])


@public.get("/areas/{key}/parent")
async def parent(key: int, session: Session) -> Result[dict[str, object] | None]:
    row = (await area(key, session)).data
    parent_id = row["parent_id"]
    return Result(
        data=(await area(parent_id, session)).data if isinstance(parent_id, int) else None
    )
