from datetime import datetime
from ipaddress import ip_address, ip_network
from time import perf_counter

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import Select, delete, func, select

from iboot.core.database import Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import (
    Audit,
    LoginSession,
    User,
)

from .auth import require

router = APIRouter(tags=["Activity"], responses=errors(401, 403, 404, 409))


class Online(BaseModel):
    user_id: int
    id: int
    username: str
    ip: str | None
    agent: str | None
    location: str | None = None
    expires_at: datetime


class Event(BaseModel):
    id: int
    created: datetime
    username: str
    action: str
    module: str
    operation: str
    status: int
    ip: str | None
    agent: str | None
    duration_ms: int | None
    reason: str | None
    trace: str


@router.get("/sessions", dependencies=[require("sessions:read")])
async def online(session: Session, request: Request, params: Paging) -> Result[Page[Online]]:
    query = (
        select(
            LoginSession.id,
            LoginSession.user_id,
            User.username,
            LoginSession.ip,
            LoginSession.agent,
            LoginSession.expires_at,
        )
        .join(User)
        .where(LoginSession.expires_at > func.now())
        .order_by(LoginSession.id.desc())
    )
    if params.name:
        query = query.where(User.username.icontains(params.name, autoescape=True))
    size = params.page_size
    total = (
        await session.execute(select(func.count()).select_from(query.order_by(None).subquery()))
    ).scalar_one()
    rows = await session.execute(query.limit(size).offset((params.page_index - 1) * size))
    online_users = [Online.model_validate(r) for r in rows.mappings()]
    await session.close()
    for user in online_users:
        if user.ip and request.app.state.regions:
            try:
                address = ip_address(user.ip)
            except ValueError:
                continue
            for network in range(address.max_prefixlen, -1, -1):
                location = request.app.state.regions.get(
                    str(ip_network((address, network), strict=False))
                )
                if location:
                    user.location = location
                    break
    return Result(
        data=Page(
            page_index=params.page_index,
            page_size=size,
            size=total,
            pages=(total + size - 1) // size,
            list=online_users,
        )
    )


@router.delete("/sessions/{key}", dependencies=[require("sessions:revoke")])
async def revoke(key: int, session: Session) -> Result[None]:
    await session.execute(delete(LoginSession).where(LoginSession.id == key))
    return Result(data=None)


@router.get("/audit", dependencies=[require("audit:read")])
async def events(
    session: Session,
    params: Paging,
    status: int | None = None,
    ip: str | None = None,
    username: str | None = None,
    operations: bool = False,
) -> Result[Page[Event]]:
    query = select(Audit).order_by(Audit.id.desc())
    if operations:
        query = query.where(Audit.action != "POST /api/auth/login")
    query = filter_events(query, status, ip, username)
    if params.name:
        query = query.where(
            Audit.module.icontains(params.name, autoescape=True)
            | Audit.operation.icontains(params.name, autoescape=True)
            | Audit.action.icontains(params.name, autoescape=True)
            | Audit.username.icontains(params.name, autoescape=True)
            | (Audit.trace == params.name)
        )
    return Result(data=await paginate(session, query, params, Event))


@router.get("/audit/{key}", dependencies=[require("audit:read")])
async def event(key: int, session: Session) -> Result[Event]:
    row = await session.get(Audit, key)
    if not row:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown event")
    return Result(data=Event.model_validate(row, from_attributes=True))


def filter_events(
    query: Select[tuple[Audit]], status: int | None, ip: str | None, username: str | None
) -> Select[tuple[Audit]]:
    if status is not None:
        query = query.where(Audit.status == status)
    if ip:
        query = query.where(Audit.ip == ip)
    if username:
        query = query.where(Audit.username == username)
    return query


@router.get("/login", dependencies=[require("login:read")])
async def login_events(
    session: Session,
    params: Paging,
    status: int | None = None,
    ip: str | None = None,
    username: str | None = None,
) -> Result[Page[Event]]:
    query = select(Audit).where(Audit.action == "POST /api/auth/login").order_by(Audit.id.desc())
    return Result(
        data=await paginate(
            session, filter_events(query, status, ip, username or params.name), params, Event
        )
    )


@router.get("/metrics", dependencies=[require("metrics:read")])
async def metrics(request: Request) -> Result[list[dict[str, str | int | float]]]:
    state = request.app.state
    return Result(
        data=[
            {
                "uptime": int(perf_counter() - state.started),
                "requests": state.requests,
                "failures": state.failures,
                "mean_ms": round(1000 * state.elapsed / max(1, state.requests), 2),
                "checked_out": state.db.engine.pool.checkedout(),
                "pool_limit": state.db.settings.pool_size + state.db.settings.max_overflow,
                "cache": type(state.cache).__name__,
                "scheduler": "ON" if state.db.settings.scheduler else "OFF",
            }
        ]
    )
