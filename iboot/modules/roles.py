from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from iboot.core.config import hidden_permissions
from iboot.core.database import Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.pagination import Page, Paging
from iboot.models import (
    Catalog,
    Grant,
    Membership,
    Role,
    RoleMenu,
    RoleMenuHidden,
    User,
)

from .auth import RESERVED, Current, check_permission, require

router = APIRouter(tags=["Roles"], responses=errors(401, 403, 404, 409))


class RoleView(BaseModel):
    name: str = Field(pattern=r"^[\w.-]{1,40}$")
    display_name: str = Field("", max_length=80)
    position: int = Field(0, ge=0, le=1000000)
    enabled: bool = True
    remark: str = Field("", max_length=500)
    permissions: list[str]


class RoleMenuView(BaseModel):
    menu_ids: list[int]
    hidden_ids: list[int] = Field(default_factory=list)


@router.get("/roles", dependencies=[require("roles:read")])
async def roles(
    session: Session, request: Request, user: Current, params: Paging
) -> Result[Page[RoleView]]:
    query = select(Role.name)
    if user.role != "admin":
        query = query.where(Role.name != "admin")
    if params.name:
        query = query.where(
            Role.name.icontains(params.name, autoescape=True)
            | Role.display_name.icontains(params.name, autoescape=True)
        )
    size = params.page_size
    total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    names = (
        query.order_by(Role.position, Role.name).limit(size).offset((params.page_index - 1) * size)
    )
    rows = await session.execute(
        select(Role, Grant.permission)
        .outerjoin(Grant)
        .where(Role.name.in_(names))
        .order_by(Role.position, Role.name, Grant.permission)
    )
    hidden = hidden_permissions(request.app.state.db.settings)
    grouped: dict[str, RoleView] = {}
    for role, permission in rows:
        if role.name not in grouped:
            grouped[role.name] = RoleView(
                name=role.name,
                display_name=role.display_name,
                enabled=role.enabled,
                position=role.position,
                remark=role.remark,
                permissions=[],
            )
        if permission and permission not in hidden:
            grouped[role.name].permissions.append(permission)
    return Result(
        data=Page(
            page_index=params.page_index,
            page_size=size,
            size=total,
            pages=(total + size - 1) // size,
            list=list(grouped.values()),
        )
    )


@router.post("/roles", dependencies=[require("roles:write")])
async def save_role(
    body: RoleView, session: Session, request: Request, user: Current
) -> Result[None]:
    if body.name == "admin":
        raise Problem(Error.RESERVED_ROLE, "Administrator grants are reserved")
    available = set(await session.scalars(select(Grant.permission).where(Grant.role == "admin")))
    hidden = hidden_permissions(request.app.state.db.settings)
    await check_permission(user, session, "roles:grant")
    if not set(body.permissions) <= available - hidden - RESERVED:
        raise Problem(Error.INVALID_GRANT, "Unknown or reserved permission")
    attributes = body.model_dump(exclude={"name", "permissions"})
    await session.execute(
        insert(Role)
        .values(name=body.name, **attributes)
        .on_conflict_do_update(index_elements=[Role.name], set_=attributes)
    )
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


@router.get(
    "/roles/{name}/menus",
    dependencies=[require("roles:read"), require("menus:read")],
)
async def role_menus(name: str, session: Session) -> Result[RoleMenuView]:
    role = await session.get(Role, name)
    if not role:
        raise Problem(Error.ROLE_NOT_FOUND, "Unknown role")
    ids = list(
        await session.scalars(
            select(RoleMenu.menu_id).where(RoleMenu.role == name).order_by(RoleMenu.menu_id)
        )
    )
    hidden = list(
        await session.scalars(
            select(RoleMenuHidden.menu_id)
            .where(RoleMenuHidden.role == name)
            .order_by(RoleMenuHidden.menu_id)
        )
    )
    return Result(data=RoleMenuView(menu_ids=ids, hidden_ids=hidden))


@router.put(
    "/roles/{name}/menus",
    dependencies=[require("roles:grant"), require("menus:read")],
)
async def assign_role_menus(name: str, body: RoleMenuView, session: Session) -> Result[None]:
    if name == "admin":
        raise Problem(Error.RESERVED_ROLE, "Administrator menus are reserved")
    role = await session.get(Role, name)
    if not role:
        raise Problem(Error.ROLE_NOT_FOUND, "Unknown role")
    ids = set(body.menu_ids)
    if ids:
        menus = set(
            await session.scalars(
                select(Catalog.id).where(Catalog.id.in_(ids), Catalog.kind == "menus")
            )
        )
        if menus != ids:
            raise Problem(Error.INVALID_RECORD, "Unknown menu")
    await session.execute(delete(RoleMenu).where(RoleMenu.role == name))
    session.add_all(RoleMenu(role=name, menu_id=menu_id) for menu_id in ids)
    hidden = set(body.hidden_ids)
    if hidden & ids:
        raise Problem(Error.INVALID_RECORD, "A menu cannot be assigned and hidden")
    if hidden:
        menus = set(
            await session.scalars(
                select(Catalog.id).where(Catalog.id.in_(hidden), Catalog.kind == "menus")
            )
        )
        if menus != hidden:
            raise Problem(Error.INVALID_RECORD, "Unknown hidden menu")
    await session.execute(delete(RoleMenuHidden).where(RoleMenuHidden.role == name))
    session.add_all(RoleMenuHidden(role=name, menu_id=menu_id) for menu_id in hidden)
    return Result(data=None)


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


@router.put("/roles/{name}/members", dependencies=[require("users:write"), require("roles:grant")])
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
