from datetime import UTC, datetime, timedelta
from secrets import token_hex
from urllib.parse import quote

from fastapi import APIRouter, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import LargeBinary, func, literal, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert

from iboot.core.database import Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import Upload, UploadPart, UploadSession

from .auth import Current, require

router = APIRouter(prefix="/files", tags=["Files"])


class FileView(BaseModel):
    id: int
    name: str
    owner: str
    size: int


@router.post("", dependencies=[require("files:write")], status_code=201)
async def upload(file: UploadFile, user: Current, session: Session) -> Result[FileView]:
    limit = 5 * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise Problem(Error.FILE_TOO_LARGE, "Maximum file size: 5 MiB")
    row = Upload(name=file.filename or "file", size=len(data), owner=user.username, content=data)
    session.add(row)
    await session.flush()
    return Result(data=FileView.model_validate(row, from_attributes=True))


@router.get("", dependencies=[require("files:read")])
async def files(session: Session, params: Paging) -> Result[Page[FileView]]:
    query = select(Upload).order_by(Upload.id.desc())
    if params.name:
        query = query.where(Upload.name.icontains(params.name, autoescape=True))
    return Result(data=await paginate(session, query, params, FileView))


@router.get("/{key}", dependencies=[require("files:read")], response_class=Response)
async def download(key: int, session: Session) -> Response:
    row = (
        await session.execute(select(Upload.name, Upload.content).where(Upload.id == key))
    ).one_or_none()
    if row is None:
        raise Problem(Error.FILE_NOT_FOUND, "File not found")
    return Response(
        row.content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row.name, safe=""),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{key}", dependencies=[require("files:delete")])
async def remove(key: int, session: Session) -> Result[None]:
    row = await session.get(Upload, key)
    if row:
        await session.delete(row)
    return Result(data=None)


PART_SIZE = 2 * 1024 * 1024


class Initiate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=64 * 1024 * 1024)


@router.post("/parts", dependencies=[require("files:write")])
async def initiate(body: Initiate, user: Current, session: Session) -> Result[str]:
    key = token_hex(16)
    session.add(
        UploadSession(
            key=key,
            owner_id=user.id,
            expires=datetime.now(UTC) + timedelta(days=1),
            **body.model_dump(),
        )
    )
    return Result(data=key)


async def pending(key: str, user: Current, session: Session) -> UploadSession:
    row = await session.scalar(
        select(UploadSession)
        .where(
            UploadSession.key == key,
            UploadSession.owner_id == user.id,
            UploadSession.expires > func.now(),
        )
        .with_for_update()
    )
    if row is None:
        raise Problem(Error.FILE_NOT_FOUND, "Unknown upload")
    return row


@router.put("/parts/{key}/{number}", dependencies=[require("files:write")])
async def put_part(
    key: str, number: int, file: UploadFile, user: Current, session: Session
) -> Result[None]:
    row = await pending(key, user, session)
    size = min(PART_SIZE, row.size - number * PART_SIZE)
    if number < 0 or size <= 0 or size != file.size:
        raise Problem(Error.INVALID_RECORD, "Invalid part number or length")
    content = await file.read(size)
    await session.execute(
        insert(UploadPart)
        .values(key=key, number=number, content=content)
        .on_conflict_do_update(
            index_elements=[UploadPart.key, UploadPart.number], set_={"content": content}
        )
    )
    return Result(data=None)


@router.post("/parts/{key}/complete", dependencies=[require("files:write")])
async def complete(key: str, user: Current, session: Session) -> Result[FileView]:
    pending_file = await pending(key, user, session)
    content = func.string_agg(
        UploadPart.content, aggregate_order_by(literal(b"", type_=LargeBinary), UploadPart.number)
    )
    source = (
        select(
            literal(pending_file.name), literal(pending_file.size), content, literal(user.username)
        )
        .where(UploadPart.key == key)
        .having(func.sum(func.octet_length(UploadPart.content)) == pending_file.size)
    )
    row = (
        (
            await session.execute(
                insert(Upload)
                .from_select(["name", "size", "content", "owner"], source)
                .returning(Upload.id, Upload.name, Upload.size, Upload.owner)
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise Problem(Error.WRITE_CONFLICT, "Missing parts")
    await session.delete(pending_file)
    return Result(data=FileView.model_validate(row))
