import time
from typing import Literal, Self

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, model_validator
from redis.asyncio import Redis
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
        if self.mode == "hot" and self.resource != AREA:
            raise ValueError("Hot caching requires a public area query")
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
        self.areas: list[dict[str, object]] | None = None

    async def reload(self) -> None:
        async with self.db.sessions() as session:
            rules = await session.scalars(select(Rule).where(Rule.enabled))
            self.rules = {r.resource: Policy.model_validate(r, from_attributes=True) for r in rules}
        self.counts.clear()
        self.areas = None

    async def allowed(self, target: str) -> bool:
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
    if body.mode == "global" and request.app.state.flow.redis is None:
        raise Problem(Error.REDIS_REQUIRED, "Global limits require Redis")
    values = body.model_dump()
    await session.execute(
        insert(Rule)
        .values(**values)
        .on_conflict_do_update(index_elements=[Rule.resource], set_=values)
    )
    request.state.reload_rules = True
    return Result(data=None)


@router.delete("/{key}", dependencies=[require("rules:write")])
async def remove(key: int, request: Request, session: Session) -> Result[None]:
    await session.execute(delete(Rule).where(Rule.id == key))
    request.state.reload_rules = True
    return Result(data=None)


@public.get("/areas")
async def areas(request: Request, session: Session) -> Result[list[dict[str, object]]]:
    flow: Flow = request.app.state.flow
    rule = flow.rules.get(AREA)
    if rule and rule.mode == "hot" and not await flow.allowed(AREA):
        if flow.areas is None:
            raise Problem(Error.RATE_LIMIT, "Too many requests")
        return Result(data=flow.areas)
    rows = await session.execute(
        select(Catalog.id, Catalog.name, Catalog.code, Catalog.parent_id)
        .where(Catalog.kind == "areas", Catalog.enabled)
        .order_by(Catalog.position, Catalog.id)
    )
    data = [dict(row) for row in rows.mappings()]
    if rule and rule.mode == "hot":
        flow.areas = data
    return Result(data=data)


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
