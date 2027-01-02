from fastapi import APIRouter, Request
from sqlalchemy import select

from iboot.core.config import hidden_permissions
from iboot.core.database import Session
from iboot.core.http import Result
from iboot.models import Catalog, Grant, RoleMenu, RoleMenuHidden

from . import auth, business
from .auth import Current, permissions

router = APIRouter()


@router.get("/api/console")
async def console(request: Request, user: Current, session: Session) -> Result[dict[str, object]]:
    app = request.app
    config = app.state.db.settings
    resources: dict[str, business.Resource] = app.state.resources
    grants = set(await session.scalars(permissions(user)))
    grants -= hidden_permissions(config)
    menus = list(
        await session.scalars(
            select(Catalog).where(Catalog.kind == "menus").order_by(Catalog.position, Catalog.id)
        )
    )
    by_id = {m.id: m for m in menus}
    by_code = {m.code: m for m in menus}
    roles = list(await session.scalars(auth.active_roles(user)))
    by_role: dict[str, set[int]] = {}
    for role_name, menu_id in await session.execute(
        select(RoleMenu.role, RoleMenu.menu_id).where(RoleMenu.role.in_(roles))
    ):
        by_role.setdefault(role_name, set()).add(menu_id)
    hidden = set(
        await session.scalars(select(RoleMenuHidden.menu_id).where(RoleMenuHidden.role.in_(roles)))
    )
    role_grants: dict[str, set[str]] = {}
    for role_name, permission in await session.execute(
        select(Grant.role, Grant.permission).where(Grant.role.in_(roles))
    ):
        role_grants.setdefault(role_name, set()).add(permission)
    visible: dict[int, Catalog] = {}
    allowed_pages: set[str] = set()

    def reveal(menu: Catalog) -> None:
        chain = [menu]
        parent = by_id.get(menu.parent_id) if menu.parent_id else None
        while parent and parent.enabled:
            chain.append(parent)
            parent = by_id.get(parent.parent_id) if parent.parent_id else None
        if parent or any(
            not item.visible or (item.permission and item.permission not in grants)
            for item in chain
        ):
            return
        visible.update((item.id, item) for item in chain)
        allowed_pages.add(menu.code)

    for role in roles:
        if role == "admin":
            for menu in menus:
                if menu.enabled:
                    reveal(menu)
        else:
            for menu in menus:
                if menu.enabled and menu.id in by_role.get(role, set()) and menu.id not in hidden:
                    reveal(menu)
        for permission in sorted(role_grants.get(role, set())):
            if not permission.endswith(":read"):
                continue
            code = permission.split(":")[0]
            for page in [code, "runs"] if code == "jobs" else [code]:
                entry = by_code.get(page)
                if entry and entry.enabled and page != "menus" and entry.id not in hidden:
                    reveal(entry)
                elif not entry or page == "menus":
                    allowed_pages.add(page)
    pages = sorted(allowed_pages)
    specs = [
        resource.describe()
        for name, resource in resources.items()
        if name in pages and f"{name}:read" in grants
    ]
    deletable = {
        code
        for code in pages
        if (code == "sessions" and "sessions:revoke" in grants)
        or (code in {"roles", "rules"} and f"{code}:write" in grants)
        or (code not in {"roles", "rules", "sessions"} and f"{code}:delete" in grants)
    }
    return Result(
        data={
            "grantable": sorted(grants - auth.RESERVED - {"jobs:write", "sessions:write"})
            if user.role == "admin"
            else [],
            "pages": pages,
            "deletable": sorted(deletable),
            "menus": [
                {
                    "id": m.id,
                    "parent_id": m.parent_id,
                    "code": m.code,
                    "name": m.name,
                    "icon": m.icon,
                    "external_url": m.external_url,
                    "component": m.component,
                    "category": m.category,
                }
                for m in menus
                if m.id in visible
            ],
            "actions": [
                m.code for m in menus if m.code in grants and (not m.enabled or not m.visible)
            ],
            "products": config.products,
            "rules": config.rules,
            "upload": config.upload,
            "assistant": bool(config.assistant_url),
            "business": specs,
        }
    )
