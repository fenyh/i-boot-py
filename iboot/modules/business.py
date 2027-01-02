"""Only tables declared by the local generator can become HTTP resources."""

import asyncio
import re
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, Self

from fastapi import APIRouter, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator
from sqlalchemy import (
    BigInteger,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Table,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.exc import DataError, IntegrityError

from iboot.core import excel
from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging
from iboot.models import Catalog, Grant, Upload, User

from .auth import Current, permissions, require
from .data_scope import departments, visibility
from .files import file_response, visible_files

router = APIRouter(prefix="/business", tags=["Generated"])
folder = Path(__file__).parent.parent / "business"
SENSITIVE = re.compile("password|passwd|psd|secret|token|private_?key|api_?key", re.I)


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
    data_scope: Literal["all", "self", "department", "department_tree"] = "all"
    owner_field: str | None = None

    @model_validator(mode="after")
    def relations(self) -> Self:
        if self.detail and "detail_fields" not in self.model_fields_set:
            raise ValueError(
                "Regenerate with crud --design and review detail_fields before upgrading"
            )
        if self.detail and self.detail.split(".")[0] == self.id:
            raise ValueError("Detail must be a different table")
        if (self.data_scope != "all") != (self.owner_field is not None):
            raise ValueError("Scoped resources require owner_field and vice versa")
        if self.owner_field and not re.fullmatch(r"[a-z][a-z0-9_]*", self.owner_field):
            raise ValueError("Invalid owner_field")
        return self


type Predicate = Callable[[Table, int | None, int | None], Any]
type SaveHook = Callable[[Session, User, int | None, dict[str, Any]], Awaitable[None]]


class Resource:
    predicate: Predicate | None = None
    before_save: SaveHook | None = None

    def __init__(self, spec: Descriptor, metadata: MetaData):
        self.spec = spec
        self.table = metadata.tables[spec.id]
        self.fields = {
            name: field for name, field in spec.fields.items() if not SENSITIVE.search(name)
        }
        if spec.data_scope != "all" and spec.owner_field not in self.fields:
            raise ValueError("owner_field must be an exposed field")
        self.tree = next((n for n, f in self.fields.items() if f.widget == "tree"), None)
        self.detail_fields = {
            name: field for name, field in spec.detail_fields.items() if not SENSITIVE.search(name)
        }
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
        for name, field in self.fields.items():
            widget = field.widget or ""
            if widget.startswith("lookup:"):
                target, column = widget[7:].split(".")
                self.lookups[name] = (metadata.tables[target], column)

    def describe(self) -> dict[str, Any]:
        fields = {name: field.model_dump(exclude_none=True) for name, field in self.fields.items()}
        if self.spec.owner_field:
            fields[self.spec.owner_field]["automatic"] = self.spec.data_scope != "department_tree"
            fields[self.spec.owner_field]["nullable"] = True
        if self.detail is not None:
            fields["details"] = {"title": "明细", "type": "details", "columns": self.detail_fields}
        return {
            "id": self.spec.id,
            "title": self.spec.title,
            "fields": fields,
            "detail": self.spec.detail,
        }


@router.get("/{name}/options/{field}")
async def options(
    name: str,
    field: str,
    request: Request,
    user: Current,
    session: Session,
    params: Paging,
    key: str | None = None,
) -> Result[Page[list[Any]]]:
    resource = await resolve(request, session, user, name, "read")
    spec = resource.fields.get(field)
    widget = spec.widget if spec else None
    code: Any
    title: Any
    cache_key = None
    if widget == "tree" or field in resource.lookups:
        if widget == "tree":
            target = resource
            label = next(
                (k for k, v in target.fields.items() if v.type == "text" and not v.widget), "id"
            )
        else:
            target, label = await lookup_target(request, session, user, resource, field)
        table = target.table
        code, title = table.c.id, table.c[label].cast(String)
        query = select(code, title).where(visibility(target, user.id, user.department_id))
        if key is not None:
            query = query.where(code == parse(table, "id", key))
    elif widget and widget.startswith("dict:"):
        cache = request.app.state.cache
        cache_key = f"iboot:dict:{await cache.version('dict')}:{widget}:{key!r}:{params.page_index}:{params.page_size}:{params.name}"
        cached = await cache.get(cache_key)
        if cached is not None:
            return Result(data=Page[list[Any]].model_validate(cached))
        parent = select(Catalog.id).where(
            Catalog.kind == "dictionaries", Catalog.code == widget[5:], Catalog.enabled
        )
        code, title = Catalog.value, Catalog.name
        query = select(code, title).where(
            Catalog.parent_id.in_(parent), Catalog.kind == "entries", Catalog.enabled
        )
        if key is not None:
            query = query.where(code == key)
    else:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown options")
    if params.name:
        query = query.where(title.icontains(params.name, autoescape=True))
    size = params.page_size
    total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = await session.execute(
        query.order_by(title, code).offset((params.page_index - 1) * size).limit(size)
    )
    page = Page[list[Any]](
        page_index=params.page_index,
        page_size=size,
        size=total,
        pages=(total + size - 1) // size,
        list=[[str(k), v] for k, v in rows],
    )
    if cache_key:
        await cache.set(cache_key, page.model_dump(), ttl=600)
    return Result(data=page)


async def lookup_target(
    request: Request, session: Session, user: Current, resource: Resource, field: str
) -> tuple[Resource, str]:
    table, label = resource.lookups[field]
    target = await resolve(request, session, user, table.name, "read")
    if label not in target.fields:
        raise Problem(Error.FORBIDDEN, "Label unavailable")
    return target, label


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
        parsed = TypeAdapter(column.type.python_type).validate_python(value)
        if isinstance(column.type, Integer):
            bits = (
                64
                if isinstance(column.type, BigInteger)
                else 16
                if isinstance(column.type, SmallInteger)
                else 32
            )
            if not -(1 << (bits - 1)) <= parsed < 1 << (bits - 1):
                raise Problem(Error.INVALID_RECORD, f"Out of range: {key}")
        if isinstance(parsed, str) and "\x00" in parsed:
            raise Problem(Error.INVALID_RECORD, f"Invalid field: {key}")
        return parsed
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


def filtered(resource: Resource, user: User, request: Request, params: Paging) -> Any:
    table = resource.table
    columns = [table.c[key] for key in resource.fields]
    query = select(table.c.id, *columns)
    query = query.where(visibility(resource, user.id, user.department_id))
    keyword = next(
        (c for c in columns if isinstance(c.type, String) and not resource.fields[c.name].widget),
        None,
    )
    if params.name and keyword is not None:
        query = query.where(keyword.icontains(params.name, autoescape=True))
    for key, field in resource.fields.items():
        widget = field.widget or ""
        for suffix in ("Start", "End") if widget == "range" else ("",):
            value = request.query_params.get(key + suffix)
            if not value or not widget.startswith(("range", "dict:", "lookup:", "tree")):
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
    return query


@router.get("/{name}/export")
async def export_sheet(
    name: str, user: Current, session: Session, request: Request, params: Paging
) -> Response:
    resource = await resolve(request, session, user, name, "read")
    query = (
        filtered(resource, user, request, params)
        .order_by(resource.table.c.id)
        .limit(excel.LIMIT + 1)
    )
    rows = [dict(r) for r in (await session.execute(query)).mappings()]
    await session.close()
    return await excel.download(list(resource.fields), rows)


@router.post("/{name}/import")
async def import_sheet(
    name: str, user: Current, session: Session, request: Request, file: UploadFile
) -> Result[int]:
    resource = await resolve(request, session, user, name, "write")
    if resource.detail is not None:
        raise Problem(Error.INVALID_RECORD, "Use the detail editor for master-detail records")
    await session.close()
    rows = await excel.read_sheet(file, list(resource.fields))
    for i, row in rows:
        try:
            await persist(request, resource, None, row, session, user)
        except Problem as exc:
            raise Problem(exc.code, f"Row {i}: {exc.detail}") from exc
    return Result(data=len(rows))


@router.get("/{name}")
async def search(
    name: str, user: Current, session: Session, request: Request, params: Paging
) -> Result[Page[dict[str, Any]]]:
    resource = await resolve(request, session, user, name, "read")
    table = resource.table
    query = filtered(resource, user, request, params)
    total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    size = params.page_size
    query = query.order_by(table.c.id).limit(size).offset((params.page_index - 1) * size)
    rows = [dict(r) for r in (await session.execute(query)).mappings()]
    child = resource.detail
    if child is not None:
        foreign = child.c[resource.foreign]
        counts = dict(
            (
                await session.execute(
                    select(foreign, func.count())
                    .where(foreign.in_([r["id"] for r in rows]))
                    .group_by(foreign)
                )
            )
            .tuples()
            .all()
        )
        for row in rows:
            row["details"] = counts.get(row["id"], 0)
    return Result(
        data=Page(
            page_index=params.page_index,
            page_size=size,
            size=total,
            pages=(total + size - 1) // size,
            list=[serialize(table, r) for r in rows],
        )
    )


@router.get("/{name}/{key}/attachment/{field}", dependencies=[require("files:read")])
async def attachment(
    name: str, key: int, field: str, request: Request, user: Current, session: Session
) -> FileResponse:
    resource = await resolve(request, session, user, name, "read")
    spec = resource.fields.get(field)
    if (
        not request.app.state.db.settings.upload
        or not spec
        or spec.widget not in {"image", "attachment"}
    ):
        raise Problem(Error.FILE_NOT_FOUND, "Unknown attachment")
    table = resource.table
    ref = await session.scalar(
        select(table.c[field]).where(
            table.c.id == key, visibility(resource, user.id, user.department_id)
        )
    )
    if not ref or not valid_file(ref):
        raise Problem(Error.FILE_NOT_FOUND, "Unknown attachment")
    return await file_response(await session.get(Upload, int(ref[6:])), session, request)


@router.get("/{name}/{key}/details")
async def details(
    name: str, key: int, request: Request, session: Session, user: Current, params: Paging
) -> Result[Page[dict[str, Any]]]:
    resource = await resolve(request, session, user, name, "read")
    child = resource.detail
    if child is None or await session.scalar(owned(resource, user, key)) is None:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown row")
    query = select(child.c.id, *(child.c[k] for k in resource.detail_fields)).where(
        child.c[resource.foreign] == key
    )
    size = params.page_size
    total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = await session.execute(
        query.order_by(child.c.id).offset((params.page_index - 1) * size).limit(size)
    )
    return Result(
        data=Page(
            page_index=params.page_index,
            page_size=size,
            size=total,
            pages=(total + size - 1) // size,
            list=[serialize(child, dict(r)) for r in rows.mappings()],
        )
    )


def owned(resource: Resource, user: User, key: int) -> Any:
    return select(resource.table.c.id).where(
        resource.table.c.id == key, visibility(resource, user.id, user.department_id)
    )


async def scoped_value(session: Session, resource: Resource, user: User, value: Any) -> Any:
    scope = resource.spec.data_scope
    if scope == "self":
        return user.id
    if user.department_id is None:
        raise Problem(Error.FORBIDDEN, "Department required")
    if scope == "department":
        return user.department_id
    if value is None:
        return user.department_id
    tree = departments(user.department_id)
    if await session.scalar(select(tree.c.id).where(tree.c.id == value)) is None:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown row")
    return value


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
    request: Request,
    resource: Resource,
    key: int | None,
    body: dict[str, Any],
    session: Session,
    user: User,
) -> Result[str]:
    table = resource.table
    allowed = set(resource.fields)
    if resource.detail is not None:
        allowed.add("details")
    if set(body) - allowed:
        raise Problem(Error.INVALID_RECORD, "Unexpected field")
    if (
        key is not None
        and await session.scalar(owned(resource, user, key).with_for_update()) is None
    ):
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown row")
    values = record(table, body)
    if resource.before_save:
        await resource.before_save(session, user, key, values)
    if resource.spec.data_scope != "all":
        owner = resource.spec.owner_field
        assert owner is not None
        if key is None or owner in values:
            values[owner] = await scoped_value(session, resource, user, values.get(owner))
    if not values:
        raise Problem(Error.INVALID_RECORD, "Expected at least one field")
    await validate_relations(request, session, resource, user, key, values)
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
    return await persist(
        request, await resolve(request, session, user, name, "write"), None, body, session, user
    )


@router.put("/{name}/{key}")
async def replace(
    name: str, key: int, body: dict[str, Any], user: Current, session: Session, request: Request
) -> Result[str]:
    return await persist(
        request, await resolve(request, session, user, name, "write"), key, body, session, user
    )


@router.delete("/{name}/{key}")
async def remove(
    name: str, key: int, user: Current, session: Session, request: Request
) -> Result[None]:
    resource = await resolve(request, session, user, name, "delete")
    table = resource.table
    if await session.scalar(owned(resource, user, key).with_for_update()) is None:
        raise Problem(Error.RESOURCE_NOT_FOUND, "Unknown row")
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


def valid_file(value: str) -> bool:
    return bool(re.fullmatch(r"files/[0-9]{1,10}", value)) and 0 < int(value[6:]) <= 2147483647


async def validate_relations(
    request: Request,
    session: Session,
    resource: Resource,
    user: User,
    key: int | None,
    values: dict[str, Any],
) -> None:
    table = resource.table
    for field in resource.lookups:
        if values.get(field) is not None:
            target, _ = await lookup_target(request, session, user, resource, field)
            if await session.scalar(owned(target, user, values[field])) is None:
                raise Problem(Error.INVALID_RECORD, "Invalid association")
    for field, spec in resource.fields.items():
        if spec.widget not in {"attachment", "image"} or not values.get(field):
            continue
        value = values[field]
        if not valid_file(value):
            raise Problem(Error.INVALID_RECORD, "Invalid attachment")
        if (
            key is not None
            and await session.scalar(
                select(table.c[field]).where(
                    table.c.id == key, visibility(resource, user.id, user.department_id)
                )
            )
            == value
        ):
            continue
        if not request.app.state.db.settings.upload or not await session.scalar(
            select(Upload.id).where(
                Upload.id == int(value[6:]), visible_files(user.role == "admin", user.id)
            )
        ):
            raise Problem(Error.INVALID_RECORD, "Invalid attachment")
    if resource.tree:
        parent = values.get(resource.tree)
        seen = {key}
        while parent is not None:
            if parent in seen:
                raise Problem(Error.CYCLE, "Hierarchy cycle")
            seen.add(parent)
            ancestor = (
                await session.execute(
                    select(table.c[resource.tree]).where(
                        table.c.id == parent, visibility(resource, user.id, user.department_id)
                    )
                )
            ).one_or_none()
            if ancestor is None:
                raise Problem(Error.INVALID_PARENT, "Unknown parent")
            parent = ancestor[0]
