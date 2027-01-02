from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import false, select, true

from iboot.models import Catalog

if TYPE_CHECKING:
    from .business import Resource


def departments(root: int) -> Any:
    tree = (
        select(Catalog.id)
        .where(Catalog.id == root, Catalog.kind == "departments")
        .cte(recursive=True)
    )
    return tree.union_all(
        select(Catalog.id).where(Catalog.parent_id == tree.c.id, Catalog.kind == "departments")
    )


def visibility(resource: Resource, user_id: int | None, department_id: int | None) -> Any:
    allowed = _scope(resource, user_id, department_id)
    if resource.predicate:
        allowed = allowed & resource.predicate(resource.table, user_id, department_id)
    return allowed


def _scope(resource: Resource, user_id: int | None, department_id: int | None) -> Any:
    scope = resource.spec.data_scope
    if scope == "all":
        return true()
    if user_id is None:
        return false()
    owner = resource.spec.owner_field
    assert owner is not None
    column = resource.table.c[owner]
    if scope == "self":
        return column == user_id
    if department_id is None:
        return false()
    if scope == "department":
        return column == department_id
    return column.in_(select(departments(department_id).c.id))
