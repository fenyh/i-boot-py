"""Only tables declared by the local generator can become HTTP resources."""

import asyncio
import secrets
from pathlib import Path
from typing import Any, Literal, Self

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator
from sqlalchemy import BigInteger, MetaData, String, Table, delete, func, insert, select, update
from sqlalchemy.exc import DataError, IntegrityError

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging
from iboot.models import Catalog, Grant

from .auth import Current, permissions

router = APIRouter(prefix="/business", tags=["Generated"])
folder = Path(__file__).parent.parent / "business"


class ColumnSpec(BaseModel, extra="forbid"):
    title: str
    type: Literal["text", "number", "boolean", "date", "datetime-local"]
    nullable: bool
    widget: str | None = Field(
        None, pattern=r"^(tree|range|image|attachment|dict:[\w.-]+|lookup:biz_\w+\.\w+)$"
    )


class Descriptor(BaseModel, extra="forbid"):
    id: str = Field(pattern="^biz_[a-z][a-z0-9_]{0,40}$")
    title: str
    fields: dict[str, ColumnSpec]
    detail: str | None = Field(None, pattern=r"^biz_[a-z0-9_]+\.[a-z][a-z0-9_]*$")
    detail_fields: dict[str, ColumnSpec] = Field(default_factory=dict)
    logical_detail: bool = False

    @model_validator(mode="after")
    def relations(self) -> Self:
        if self.detail and "detail_fields" not in self.model_fields_set:
            raise ValueError(
                "Regenerate with crud --design and review detail_fields before upgrading"
            )
        if self.detail and self.detail.split(".")[0] == self.id:
            raise ValueError("Detail must be a different table")
        return self


class Resource:
    def __init__(self, spec: Descriptor, metadata: MetaData):
        self.spec = spec
        self.table = metadata.tables[spec.id]
        self.tree = next((n for n, f in spec.fields.items() if f.widget == "tree"), None)
        self.detail_fields = spec.detail_fields
        self.detail: Table | None = None
        if spec.detail:
            child, self.foreign = spec.detail.split(".")
            self.detail = metadata.tables[child]
            relation = self.detail.c[self.foreign]
            if (relation.foreign_keys or not spec.logical_detail) and not relation.references(
                self.table.c.id
            ):
                raise ValueError(f"{spec.detail} must reference {self.table.name}.id")
            if self.foreign in self.detail_fields or "id" in self.detail_fields:
                raise ValueError("Detail keys cannot be editable")
        self.lookups = {}
        for name, field in spec.fields.items():
            widget = field.widget or ""
            if widget.startswith("lookup:"):
                target, column = widget[7:].split(".")
                self.lookups[name] = (metadata.tables[target], column)

    async def describe(self, session: Session) -> dict[str, Any]:
        fields = {}
        for name, field in self.spec.fields.items():
            descriptor = field.model_dump(exclude_none=True)
            widget = field.widget or ""
            if widget.startswith("dict:"):
                parent = select(Catalog.id).where(
                    Catalog.kind == "dictionaries", Catalog.code == widget[5:], Catalog.enabled
                )
                options = await session.execute(
                    select(Catalog.value, Catalog.name).where(
                        Catalog.parent_id.in_(parent), Catalog.enabled
                    )
                )
                descriptor["options"] = [list(pair) for pair in options]
            if name in self.lookups:
                target, column = self.lookups[name]
                choices = await session.execute(select(target.c.id, target.c[column]))
                descriptor["options"] = [[str(k), v] for k, v in choices]
            fields[name] = descriptor
        if self.detail is not None:
            fields["details"] = {"title": "明细", "type": "details", "columns": self.detail_fields}
        return {**self.spec.model_dump(exclude_none=True), "fields": fields}


def read_specs(folder: Path) -> list[Descriptor]:
    return [Descriptor.model_validate_json(p.read_bytes()) for p in sorted(folder.glob("*.json"))]


async def load(db: Database, directory: Path | None = None) -> dict[str, Resource]:
    specs = await asyncio.to_thread(read_specs, directory or folder)
    if not specs:
        return {}
    tables = set()
    for spec in specs:
        tables.add(spec.id)
        if spec.detail:
            tables.add(spec.detail.split(".")[0])
        for field in spec.fields.values():
            if field.widget and field.widget.startswith("lookup:"):
                tables.add(field.widget[7:].split(".")[0])
    metadata = MetaData()
    async with db.sessions() as session:
        conn = await session.connection()
        await conn.run_sync(lambda c: metadata.reflect(c, only=sorted(tables)))
    return {spec.id: Resource(spec, metadata) for spec in specs}


async def resolve(
    request: Request, session: Session, user: Current, name: str, action: str
) -> Resource:
    resource: Resource | None = request.app.state.resources.get(name)
    if resource is None:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown resource")
    if not await session.scalar(permissions(user).where(Grant.permission == f"{name}:{action}")):
        raise Problem(Error.FORBIDDEN, "Permission denied")
    return resource


def parse(table: Table, key: str, value: Any) -> Any:
    column = table.c[key]
    if value is None and column.nullable:
        return None
    try:
        return TypeAdapter(column.type.python_type).validate_python(value)
    except ValidationError as exc:
        raise Problem(Error.INVALID_RECORD, f"Invalid field: {key}") from exc


def record(table: Table, data: dict[str, Any]) -> dict[str, Any]:
    return {
        key: parse(table, key, value)
        for key, value in data.items()
        if key in table.c and key != "id"
    }


def serialize(table: Table, data: dict[str, Any]) -> dict[str, Any]:
    for key in table.c.keys():
        if key in data and isinstance(table.c[key].type, BigInteger) and data[key] is not None:
            data[key] = str(data[key])
    return data


@router.get("/{name}")
async def search(
    name: str, user: Current, session: Session, request: Request, params: Paging
) -> Result[Page[dict[str, Any]]]:
    resource = await resolve(request, session, user, name, "read")
    table = resource.table
    columns = [table.c[key] for key in resource.spec.fields]
    query = select(table.c.id, *columns)
    keyword = next(
        (
            c
            for c in columns
            if isinstance(c.type, String) and not resource.spec.fields[c.name].widget
        ),
        None,
    )
    if params.name and keyword is not None:
        query = query.where(keyword.icontains(params.name, autoescape=True))
    for key, field in resource.spec.fields.items():
        widget = field.widget or ""
        for suffix in ("Start", "End") if widget == "range" else ("",):
            value = request.query_params.get(key + suffix)
            if not value or not widget.startswith(("range", "dict:", "lookup:")):
                continue
            typed = parse(table, key, value)
            col = table.c[key]
            query = query.where(
                col >= typed
                if suffix == "Start"
                else col <= typed
                if suffix == "End"
                else col == typed
            )
    total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    size = params.page_size
    query = query.order_by(table.c.id)
    if not resource.tree:
        query = query.limit(size).offset((params.page_index - 1) * size)
    rows = [dict(r) for r in (await session.execute(query)).mappings()]
    child = resource.detail
    if child is not None:
        groups: dict[int, list[dict[str, Any]]] = {}
        details = await session.execute(
            select(
                child.c.id, child.c[resource.foreign], *(child.c[k] for k in resource.detail_fields)
            )
            .where(child.c[resource.foreign].in_([r["id"] for r in rows]))
            .order_by(child.c.id)
        )
        for detail in details.mappings():
            groups.setdefault(detail[resource.foreign], []).append(serialize(child, dict(detail)))
        for row in rows:
            row["details"] = groups.get(row["id"], [])
    return Result(
        data=Page(
            page_index=params.page_index,
            page_size=size,
            size=total,
            pages=1 if resource.tree else (total + size - 1) // size,
            list=[serialize(table, r) for r in rows],
        )
    )


def new_id(table: Table) -> dict[str, int]:
    col = table.c.id
    return (
        {}
        if col.server_default is not None or col.identity is not None
        else {"id": secrets.randbits(63 if isinstance(col.type, BigInteger) else 31)}
    )


async def sync_details(session: Session, resource: Resource, key: int, items: Any) -> None:
    child = resource.detail
    if child is None:
        return
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise Problem(Error.INVALID_RECORD, "Expected details array")
    owned = child.c[resource.foreign] == key
    keep = []
    for item in items:
        if set(item) - resource.detail_fields.keys() - {"id", resource.foreign}:
            raise Problem(Error.INVALID_RECORD, "Unexpected detail field")
        values = {**record(child, item), resource.foreign: key}
        if item.get("id") is None:
            child_id = await session.scalar(
                insert(child).values(**new_id(child), **values).returning(child.c.id)
            )
        else:
            child_id = await session.scalar(
                update(child)
                .where(owned, child.c.id == parse(child, "id", item["id"]))
                .values(**values)
                .returning(child.c.id)
            )
            if child_id is None:
                raise Problem(Error.INVALID_RECORD, "Unknown detail")
        keep.append(child_id)
    await session.execute(delete(child).where(owned, child.c.id.not_in(keep)))


async def persist(
    resource: Resource, key: int | None, body: dict[str, Any], session: Session
) -> Result[str]:
    table = resource.table
    allowed = set(resource.spec.fields)
    if resource.detail is not None:
        allowed.add("details")
    if set(body) - allowed:
        raise Problem(Error.INVALID_RECORD, "Unexpected field")
    values = record(table, body)
    if not values:
        raise Problem(Error.INVALID_RECORD, "Expected at least one field")
    if resource.tree:
        parent = values.get(resource.tree)
        seen = {key}
        while parent is not None:
            if parent in seen:
                raise Problem(Error.CYCLE, "Hierarchy cycle")
            seen.add(parent)
            ancestor = (
                await session.execute(select(table.c[resource.tree]).where(table.c.id == parent))
            ).one_or_none()
            if ancestor is None:
                raise Problem(Error.INVALID_PARENT, "Unknown parent")
            parent = ancestor[0]
    try:
        if key is None:
            key = (
                await session.execute(
                    insert(table).values(**new_id(table), **values).returning(table.c.id)
                )
            ).scalar_one()
        else:
            found = await session.scalar(
                update(table).where(table.c.id == key).values(**values).returning(table.c.id)
            )
            if found is None:
                raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown row")
        await sync_details(session, resource, key, body.get("details"))
    except (IntegrityError, DataError) as exc:
        raise Problem(Error.WRITE_CONFLICT, "Invalid values or duplicate record") from exc
    return Result(data=str(key))


@router.post("/{name}", status_code=201)
async def create(
    name: str, body: dict[str, Any], user: Current, session: Session, request: Request
) -> Result[str]:
    return await persist(await resolve(request, session, user, name, "write"), None, body, session)


@router.put("/{name}/{key}")
async def replace(
    name: str, key: int, body: dict[str, Any], user: Current, session: Session, request: Request
) -> Result[str]:
    return await persist(await resolve(request, session, user, name, "write"), key, body, session)


@router.delete("/{name}/{key}")
async def remove(
    name: str, key: int, user: Current, session: Session, request: Request
) -> Result[None]:
    resource = await resolve(request, session, user, name, "write")
    table = resource.table
    if (
        resource.tree
        and await session.scalar(select(table.c.id).where(table.c[resource.tree] == key).limit(1))
        is not None
    ):
        raise Problem(Error.IN_USE, "Delete children first")
    try:
        if resource.detail is not None:
            await session.execute(
                delete(resource.detail).where(resource.detail.c[resource.foreign] == key)
            )
        await session.execute(delete(table).where(table.c.id == key))
    except IntegrityError as exc:
        raise Problem(Error.IN_USE, "Record in use") from exc
    return Result(data=None)
