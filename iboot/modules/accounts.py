from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import delete, select

from iboot.core.database import Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.pagination import Page, Paging, paginate
from iboot.core.security import NewPassword, Username, hash_password
from iboot.models import (
    LoginSession,
    Membership,
    Role,
    User,
)

from .auth import Current, check_permission, require
from .catalog import Kind, lookup

router = APIRouter(tags=["Accounts"], responses=errors(401, 403, 404, 409))


class Account(BaseModel):
    username: Username
    nickname: str = Field("", max_length=80)
    phone: str = Field("", max_length=32)
    email: str = Field("", max_length=254)
    remark: str = Field("", max_length=500)
    role: str = Field(max_length=40)
    enabled: bool = True
    suspended_until: AwareDatetime | None = None
    additional_roles: list[str] = Field(default_factory=list)
    department_id: int | None = None
    post_id: int | None = None


class AccountInput(Account):
    password: NewPassword | None = None


class AccountView(Account):
    last_login_at: AwareDatetime | None
    last_login_ip: str | None
    id: int


@router.get("/users", dependencies=[require("users:read")])
async def users(session: Session, params: Paging) -> Result[Page[AccountView]]:
    query = select(User).order_by(User.id)
    if params.name:
        query = query.where(
            User.username.icontains(params.name, autoescape=True)
            | User.nickname.icontains(params.name, autoescape=True)
        )
    page = await paginate(session, query, params, AccountView)
    by_id = {u.id: u for u in page.list}
    memberships = await session.scalars(
        select(Membership).where(Membership.user_id.in_(by_id.keys())).order_by(Membership.role)
    )
    for membership in memberships:
        by_id[membership.user_id].additional_roles.append(membership.role)
    return Result(data=page)


async def account_roles(session: Session, body: AccountInput) -> set[str]:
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
    return additional


@router.post("/users", dependencies=[require("users:create")])
async def save_account(body: AccountInput, user: Current, session: Session) -> Result[AccountView]:
    if not body.password:
        raise Problem(Error.PASSWORD_REQUIRED, "New accounts require a password")
    await session.close()
    encoded = await hash_password(body.password.get_secret_value())
    if await session.scalar(select(User.id).where(User.username == body.username)):
        raise Problem(Error.DUPLICATE, "Username already exists")
    additional = await account_roles(session, body)
    row = User(username=body.username, password_hash=encoded)
    session.add(row)
    for field, value in body.model_dump(exclude={"password", "additional_roles"}).items():
        setattr(row, field, value)
    await session.flush()
    session.add_all(Membership(user_id=row.id, role=role) for role in additional)
    view = AccountView.model_validate(row, from_attributes=True)
    view.additional_roles = sorted(additional)
    return Result(data=view)


@router.put("/users/{key}", dependencies=[require("users:write")])
async def update_account(
    key: int, body: AccountInput, user: Current, session: Session
) -> Result[AccountView]:
    if body.password:
        raise Problem(
            Error.INVALID_RECORD, "Use PUT /api/users/{key}/password to change a password"
        )
    current = set(await session.scalars(select(Membership.role).where(Membership.user_id == key)))
    if set(body.additional_roles) - {body.role} != current:
        await check_permission(user, session, "roles:grant")
    row = await session.get(User, key)
    if row is None or row.username != body.username:
        raise Problem(Error.USER_NOT_FOUND, "Unknown account")
    if body.enabled != row.enabled or body.suspended_until != row.suspended_until:
        await check_permission(user, session, "users:status")
    additional = await account_roles(session, body)
    if user.id == row.id and (not body.enabled or body.suspended_until or body.role != user.role):
        raise Problem(Error.OWN_ACCOUNT, "Cannot disable or demote yourself")
    for field, value in body.model_dump(exclude={"password", "additional_roles"}).items():
        setattr(row, field, value)
    if not body.enabled or body.suspended_until:
        await session.execute(delete(LoginSession).where(LoginSession.user_id == row.id))
    await session.flush()
    await session.execute(delete(Membership).where(Membership.user_id == row.id))
    session.add_all(Membership(user_id=row.id, role=role) for role in additional)
    view = AccountView.model_validate(row, from_attributes=True)
    view.additional_roles = sorted(additional)
    return Result(data=view)


@router.delete("/users/{key}", dependencies=[require("users:delete")])
async def delete_user(key: int, user: Current, session: Session) -> Result[None]:
    if key == user.id:
        raise Problem(Error.OWN_ACCOUNT, "Cannot delete yourself")
    await session.execute(delete(User).where(User.id == key))
    return Result(data=None)


class PasswordReset(BaseModel):
    password: NewPassword


@router.put("/users/{key}/password", dependencies=[require("users:password")])
async def reset_password(key: int, body: PasswordReset, session: Session) -> Result[None]:
    await session.close()
    encoded = await hash_password(body.password.get_secret_value())
    row = await session.get(User, key)
    if not row:
        raise Problem(Error.USER_NOT_FOUND, "Unknown account")
    row.password_hash = encoded
    await session.execute(delete(LoginSession).where(LoginSession.user_id == key))
    return Result(data=None)


class Status(BaseModel):
    enabled: bool


@router.put("/users/{key}/status", dependencies=[require("users:status")])
async def status(key: int, body: Status, user: Current, session: Session) -> Result[None]:
    if user.id == key and not body.enabled:
        raise Problem(Error.OWN_ACCOUNT, "Cannot disable yourself")
    row = await session.get(User, key)
    if not row:
        raise Problem(Error.USER_NOT_FOUND, "Unknown account")
    row.enabled = body.enabled
    if not body.enabled:
        await session.execute(delete(LoginSession).where(LoginSession.user_id == key))
    return Result(data=None)


class Suspension(BaseModel):
    until: AwareDatetime | None


@router.put("/users/{key}/suspension", dependencies=[require("users:status")])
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
