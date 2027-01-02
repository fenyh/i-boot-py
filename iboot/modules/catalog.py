from enum import StrEnum

from fastapi import APIRouter, Request, params
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from iboot.core.database import Session, after_commit
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import Catalog, Grant

from .auth import Current, permissions, require

router = APIRouter(prefix="/catalog", tags=["Configuration"], responses=errors(401, 403, 404, 409))


class Kind(StrEnum):
    menus = "menus"
    departments = "departments"
    posts = "posts"
    areas = "areas"
    dictionaries = "dictionaries"
    entries = "entries"
    parameters = "parameters"
    notices = "notices"


class Record(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    code: str = Field(min_length=1, max_length=80, pattern=r"^[\w.:-]+$")
    name: str = Field(min_length=1, max_length=120)
    value: str = Field("", max_length=10000)
    parent_id: int | None = Field(None, gt=0, le=2147483647)
    enabled: bool = True
    remark: str = Field("", max_length=500)
    leader: str = Field("", max_length=80)
    phone: str = Field("", max_length=32)
    email: str = Field("", max_length=254)
    category: str = Field("", max_length=40)
    icon: str = Field("", max_length=40)
    component: str = Field("", max_length=120)
    permission: str = Field("", max_length=80)
    external_url: str = Field("", max_length=500)
    visible: bool = True
    position: int = Field(0, ge=0, le=1000000)

    @field_validator("external_url")
    @classmethod
    def external_link(cls, value: str) -> str:
        if value and not value.lower().startswith(("http://", "https://")):
            raise ValueError("Use an HTTP(S) URL")
        if value:
            HttpUrl(value)
        return value


class View(Record):
    id: int


def access(action: str) -> params.Depends:
    async def check(request: Request, kind: Kind, user: Current, session: Session) -> None:
        if action != "read":
            if kind == Kind.areas:
                after_commit(request, lambda: request.app.state.cache.invalidate("/api/app/areas"))
            if kind in {Kind.dictionaries, Kind.entries}:
                after_commit(request, lambda: request.app.state.cache.invalidate("dict"))
        if kind == Kind.menus and user.role != "admin":
            raise Problem(Error.FORBIDDEN, "Administrator required")
        if not await session.scalar(
            permissions(user).where(Grant.permission == f"{kind}:{action}")
        ):
            raise Problem(Error.FORBIDDEN, "Permission denied")

    return params.Depends(check, scope="function")


async def lookup(session: Session, kind: Kind, key: int) -> Catalog:
    row = await session.get(Catalog, key)
    if row is None or row.kind != kind:
        raise Problem(Error.CATALOG_NOT_FOUND, "Catalog record not found")
    return row


async def validate_parent(
    session: Session, kind: Kind, body: Record, key: int | None = None
) -> None:
    if kind == Kind.entries:
        if not body.parent_id:
            raise Problem(Error.INVALID_PARENT, "Choose a dictionary")
        await lookup(session, Kind.dictionaries, body.parent_id)
        return
    parent = body.parent_id
    if parent and kind not in {Kind.menus, Kind.departments, Kind.areas}:
        raise Problem(Error.INVALID_PARENT, "This catalog has no hierarchy")
    while parent:
        if parent == key:
            raise Problem(Error.CYCLE, "Hierarchy cycle")
        parent = (await lookup(session, kind, parent)).parent_id


@router.get("/{kind}", dependencies=[access("read")])
async def records(kind: Kind, session: Session, params: Paging) -> Result[Page[View]]:
    query = select(Catalog).where(Catalog.kind == kind).order_by(Catalog.position, Catalog.id)
    if params.name:
        query = query.where(
            Catalog.name.icontains(params.name, autoescape=True)
            | Catalog.code.icontains(params.name, autoescape=True)
        )
    return Result(data=await paginate(session, query, params, View))


async def save(session: Session, row: Catalog) -> Result[View]:
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Problem(Error.DUPLICATE, "Duplicate code or invalid parent") from exc
    return Result(data=View.model_validate(row, from_attributes=True))


@router.post("/{kind}", dependencies=[access("write")], status_code=201)
async def create(kind: Kind, body: Record, session: Session) -> Result[View]:
    await validate_parent(session, kind, body)
    row = Catalog(kind=kind, **body.model_dump())
    session.add(row)
    return await save(session, row)


@router.put("/{kind}/{key}", dependencies=[access("write")])
async def replace(
    user: Current, kind: Kind, key: int, body: Record, session: Session
) -> Result[View]:
    row = await lookup(session, kind, key)
    if kind == Kind.departments and row.parent_id != body.parent_id and user.role != "admin":
        raise Problem(Error.FORBIDDEN, "Only administrators can move departments")
    await validate_parent(session, kind, body, key)
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    return await save(session, row)


@router.delete("/{kind}/{key}", dependencies=[access("delete")])
async def remove(kind: Kind, key: int, session: Session) -> Result[None]:
    await session.delete(await lookup(session, kind, key))
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Problem(Error.IN_USE, "Record is still referenced") from exc
    return Result(data=None)


@router.get("/{kind}/{key}", dependencies=[access("read")])
async def detail(kind: Kind, key: int, session: Session) -> Result[View]:
    return Result(data=View.model_validate(await lookup(session, kind, key), from_attributes=True))


@router.get("/entries/by-code/{code}", dependencies=[require("entries:read")])
async def dictionary(code: str, session: Session) -> Result[list[View]]:
    parent = select(Catalog.id).where(
        Catalog.kind == "dictionaries", Catalog.enabled, Catalog.code == code
    )
    rows = await session.scalars(
        select(Catalog)
        .where(Catalog.kind == "entries", Catalog.enabled, Catalog.parent_id.in_(parent))
        .order_by(Catalog.position, Catalog.id)
    )
    return Result(data=[View.model_validate(r, from_attributes=True) for r in rows])


async def parameter(session: Session, code: str) -> str | None:
    return await session.scalar(
        select(Catalog.value).where(
            Catalog.kind == Kind.parameters, Catalog.enabled, Catalog.code == code
        )
    )


@router.get("/parameters/by-code/{code}", dependencies=[require("parameters:read")])
async def by_code(code: str, session: Session) -> Result[str | None]:
    return Result(data=await parameter(session, code))
