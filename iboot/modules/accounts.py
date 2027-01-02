from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from iboot.core.config import hidden_permissions
from iboot.core.database import Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.pagination import Page, Paging, paginate
from iboot.core.security import NewPassword, Username, hash_password
from iboot.models import Audit, Grant, LoginSession, Membership, Role, User

from .auth import Current, require
from .catalog import Kind, lookup

router = APIRouter(tags=["Accounts"], responses=errors(401, 403, 404, 409))


class Account(BaseModel):
    username: Username
    role: str = Field(max_length=40)
    enabled: bool = True
    suspended_until: AwareDatetime | None = None
    additional_roles: list[str] = Field(default_factory=list)
    department_id: int | None = None
    post_id: int | None = None


class AccountInput(Account):
    password: NewPassword | None = None


class AccountView(Account):
    id: int


class RoleView(BaseModel):
    name: str = Field(pattern=r"^[\w.-]{1,40}$")
    permissions: list[str]


class Online(BaseModel):
    user_id: int
    id: int
    username: str
    expires_at: datetime


class Event(BaseModel):
    id: int
    created: datetime
    username: str
    action: str
    status: int
    trace: str


@router.get("/users", dependencies=[require("users:read")])
async def users(session: Session, params: Paging) -> Result[Page[AccountView]]:
    query = select(User).order_by(User.id)
    if params.name:
        query = query.where(User.username.icontains(params.name, autoescape=True))
    page = await paginate(session, query, params, AccountView)
    by_id = {u.id: u for u in page.list}
    memberships = await session.scalars(
        select(Membership).where(Membership.user_id.in_(by_id.keys())).order_by(Membership.role)
    )
    for membership in memberships:
        by_id[membership.user_id].additional_roles.append(membership.role)
    return Result(data=page)


@router.post("/users", dependencies=[require("users:write")])
async def save_account(body: AccountInput, user: Current, session: Session) -> Result[AccountView]:
    if await session.scalar(select(User.id).where(User.username == body.username)):
        raise Problem(Error.DUPLICATE, "Username already exists")
    return await write_account(body, user, session, None)


@router.put("/users/{key}", dependencies=[require("users:write")])
async def update_account(
    key: int, body: AccountInput, user: Current, session: Session
) -> Result[AccountView]:
    row = await session.get(User, key)
    if row is None or row.username != body.username:
        raise Problem(Error.USER_NOT_FOUND, "Unknown account")
    return await write_account(body, user, session, row)


async def write_account(
    body: AccountInput, user: User, session: Session, row: User | None
) -> Result[AccountView]:
    if not row and not body.password:
        raise Problem(Error.PASSWORD_REQUIRED, "New accounts require a password")
    if not await session.get(Role, body.role):
        raise Problem(Error.ROLE_NOT_FOUND, "Unknown role")
    additional = set(body.additional_roles) - {body.role}
    if additional:
        valid = set(await session.scalars(select(Role.name).where(Role.name.in_(additional))))
        if "admin" in additional or valid != additional:
            raise Problem(Error.INVALID_GRANT, "Unknown or reserved role")
    if body.department_id is not None:
        await lookup(session, Kind.departments, body.department_id)
    if body.post_id is not None:
        await lookup(session, Kind.posts, body.post_id)
    if (
        row
        and user.id == row.id
        and (not body.enabled or body.suspended_until or body.role != user.role)
    ):
        raise Problem(Error.OWN_ACCOUNT, "Cannot disable or demote yourself")
    if not row:
        row = User(username=body.username)
        session.add(row)
    row.suspended_until = body.suspended_until
    row.role, row.enabled = body.role, body.enabled
    row.department_id, row.post_id = body.department_id, body.post_id
    if body.password:
        row.password_hash = await hash_password(body.password.get_secret_value())
    if row.id and (not body.enabled or body.suspended_until or body.password):
        await session.execute(delete(LoginSession).where(LoginSession.user_id == row.id))
    await session.flush()
    await session.execute(delete(Membership).where(Membership.user_id == row.id))
    session.add_all(Membership(user_id=row.id, role=role) for role in additional)
    view = AccountView.model_validate(row, from_attributes=True)
    view.additional_roles = sorted(additional)
    return Result(data=view)


@router.delete("/users/{key}", dependencies=[require("users:write")])
async def delete_user(key: int, user: Current, session: Session) -> Result[None]:
    if key == user.id:
        raise Problem(Error.OWN_ACCOUNT, "Cannot delete yourself")
    await session.execute(delete(User).where(User.id == key))
    return Result(data=None)


@router.get("/roles", dependencies=[require("roles:read")])
async def roles(session: Session, request: Request, user: Current) -> Result[list[RoleView]]:
    rows = await session.execute(
        select(Role.name, Grant.permission).outerjoin(Grant).order_by(Role.name, Grant.permission)
    )
    hidden = hidden_permissions(request.app.state.db.settings)
    grouped: dict[str, list[str]] = {}
    for name, permission in rows:
        if name == "admin" and user.role != "admin":
            continue
        grants = grouped.setdefault(name, [])
        if permission and permission not in hidden:
            grants.append(permission)
    return Result(data=[RoleView(name=k, permissions=v) for k, v in grouped.items()])


@router.post("/roles", dependencies=[require("roles:write")])
async def save_role(body: RoleView, session: Session, request: Request) -> Result[None]:
    if body.name == "admin":
        raise Problem(Error.RESERVED_ROLE, "Administrator grants are reserved")
    available = set(await session.scalars(select(Grant.permission).where(Grant.role == "admin")))
    hidden = hidden_permissions(request.app.state.db.settings)
    if not set(body.permissions) <= available - hidden - {
        "roles:write",
        "users:write",
        "rules:write",
        "menus:read",
        "menus:write",
    }:
        raise Problem(Error.INVALID_GRANT, "Unknown or reserved permission")
    await session.execute(insert(Role).values(name=body.name).on_conflict_do_nothing())
    await session.execute(
        delete(Grant).where(Grant.role == body.name, Grant.permission.not_in(hidden))
    )
    session.add_all(Grant(role=body.name, permission=p) for p in set(body.permissions))
    return Result(data=None)


@router.delete("/roles/{name}", dependencies=[require("roles:write")])
async def delete_role(name: str, session: Session) -> Result[None]:
    if name in {"admin", "viewer"}:
        raise Problem(Error.RESERVED_ROLE, "Reserved role")
    try:
        await session.execute(delete(Role).where(Role.name == name))
    except IntegrityError as exc:
        raise Problem(Error.IN_USE, "Role in use") from exc
    return Result(data=None)


@router.get("/sessions", dependencies=[require("sessions:read")])
async def online(session: Session) -> Result[list[Online]]:
    rows = await session.execute(
        select(LoginSession.id, LoginSession.user_id, User.username, LoginSession.expires_at)
        .join(User)
        .where(LoginSession.expires_at > func.now())
        .order_by(LoginSession.id.desc())
    )
    return Result(data=[Online.model_validate(r) for r in rows.mappings()])


@router.delete("/sessions/{key}", dependencies=[require("sessions:write")])
async def revoke(key: int, session: Session) -> Result[None]:
    await session.execute(delete(LoginSession).where(LoginSession.id == key))
    return Result(data=None)


@router.get("/audit", dependencies=[require("audit:read")])
async def events(session: Session, params: Paging) -> Result[Page[Event]]:
    query = select(Audit).order_by(Audit.id.desc())
    if params.name:
        query = query.where(
            Audit.action.icontains(params.name, autoescape=True)
            | Audit.username.icontains(params.name, autoescape=True)
            | (Audit.trace == params.name)
        )
    return Result(data=await paginate(session, query, params, Event))


@router.get("/roles/{name}/members", dependencies=[require("users:read"), require("roles:read")])
async def members(name: str, session: Session, user: Current) -> Result[list[int]]:
    if name == "admin" and user.role != "admin":
        raise Problem(Error.FORBIDDEN, "Administrator required")
    ids = await session.scalars(
        select(User.id)
        .where(
            (User.role == name)
            | User.id.in_(select(Membership.user_id).where(Membership.role == name))
        )
        .order_by(User.id)
    )
    return Result(data=list(ids))


@router.put("/roles/{name}/members", dependencies=[require("users:write"), require("roles:write")])
async def assign_members(name: str, ids: list[int], session: Session) -> Result[None]:
    if name == "admin":
        raise Problem(Error.RESERVED_ROLE, "Edit administrator accounts individually")
    if not await session.get(Role, name):
        raise Problem(Error.ROLE_NOT_FOUND, "Unknown role")
    roles = dict(
        (await session.execute(select(User.id, User.role).where(User.id.in_(ids)))).tuples().all()
    )
    if set(roles) != set(ids):
        raise Problem(Error.USER_NOT_FOUND, "Unknown user")
    await session.execute(delete(Membership).where(Membership.role == name))
    session.add_all(
        Membership(role=name, user_id=k) for k, primary in roles.items() if primary != name
    )
    return Result(data=None)


@router.get("/audit/{key}", dependencies=[require("audit:read")])
async def event(key: int, session: Session) -> Result[Event]:
    row = await session.get(Audit, key)
    if not row:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown event")
    return Result(data=Event.model_validate(row, from_attributes=True))


class Suspension(BaseModel):
    until: AwareDatetime | None


@router.put("/users/{key}/suspension", dependencies=[require("users:write")])
async def suspend(key: int, body: Suspension, user: Current, session: Session) -> Result[None]:
    if user.id == key:
        raise Problem(Error.OWN_ACCOUNT, "Cannot suspend yourself")
    row = await session.get(User, key)
    if not row:
        raise Problem(Error.USER_NOT_FOUND, "Unknown account")
    row.suspended_until = body.until
    if body.until:
        await session.execute(delete(LoginSession).where(LoginSession.user_id == key))
    return Result(data=None)
