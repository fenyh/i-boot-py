import logging
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_hex

from anyio import to_thread
from fastapi import APIRouter, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql.elements import ColumnElement

from iboot.core.database import Session, after_commit, after_rollback
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import Upload, UploadPart, UploadSession

from .auth import Current, require

router = APIRouter(prefix="/files", tags=["Files"])
PART_SIZE = 2 * 1024 * 1024


def visible_files(admin: bool, user_id: int | None) -> ColumnElement[bool]:
    if admin:
        return true()
    return (
        Upload.shared | (Upload.owner_id == user_id)
        if user_id is not None
        else Upload.shared.is_(True)
    )


def check_shared(shared: bool, user: Current) -> None:
    if shared and user.role != "admin":
        raise Problem(Error.FORBIDDEN, "Only administrators may share files")


class FileView(BaseModel):
    id: int
    name: str
    owner: str
    shared: bool
    size: int


def storage(request: Request) -> Path:
    directory: Path = request.app.state.db.settings.upload_dir
    return directory if directory.is_absolute() else Path.cwd() / directory


async def write(path: Path, data: bytes) -> None:
    def save() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + f".{token_hex(6)}.tmp")
        try:
            temporary.write_bytes(data)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    await to_thread.run_sync(save)


@router.post("", dependencies=[require("files:write")], status_code=201)
async def upload(
    file: UploadFile, user: Current, session: Session, request: Request, shared: bool = False
) -> Result[FileView]:
    check_shared(shared, user)
    await session.close()
    limit = 5 * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise Problem(Error.FILE_TOO_LARGE, "Maximum file size: 5 MiB")
    relative = f"{token_hex(16)}.bin"
    after_rollback(request, lambda: discard(storage(request) / relative))
    await write(storage(request) / relative, data)
    row = Upload(
        shared=shared,
        owner_id=user.id,
        name=file.filename or "file",
        size=len(data),
        owner=user.username,
        path=relative,
    )
    session.add(row)
    await session.flush()
    return Result(data=FileView.model_validate(row, from_attributes=True))


@router.get("", dependencies=[require("files:read")])
async def files(user: Current, session: Session, params: Paging) -> Result[Page[FileView]]:
    query = (
        select(Upload)
        .where(visible_files(user.role == "admin", user.id))
        .order_by(Upload.id.desc())
    )
    if params.name:
        query = query.where(Upload.name.icontains(params.name, autoescape=True))
    return Result(data=await paginate(session, query, params, FileView))


@router.get("/{key}", dependencies=[require("files:read")], response_class=Response)
async def download(key: int, user: Current, session: Session, request: Request) -> FileResponse:
    row = await session.scalar(
        select(Upload).where(Upload.id == key, visible_files(user.role == "admin", user.id))
    )
    return await file_response(row, session, request)


async def file_response(row: Upload | None, session: Session, request: Request) -> FileResponse:
    if row is None:
        raise Problem(Error.FILE_NOT_FOUND, "File not found")
    await session.close()
    path = storage(request) / row.path
    if not await to_thread.run_sync(path.is_file):
        raise Problem(Error.FILE_NOT_FOUND, "File not found")
    return FileResponse(path, filename=row.name, media_type="application/octet-stream")


@router.delete("/{key}", dependencies=[require("files:delete")])
async def remove(key: int, user: Current, session: Session, request: Request) -> Result[None]:
    stmt = delete(Upload).where(Upload.id == key)
    if user.role != "admin":
        stmt = stmt.where(Upload.owner_id == user.id)
    path = await session.scalar(stmt.returning(Upload.path))
    if not path:
        raise Problem(Error.FILE_NOT_FOUND, "File not found")
    after_commit(request, lambda: discard(storage(request) / path))
    return Result(data=None)


class Initiate(BaseModel):
    shared: bool = False
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=64 * 1024 * 1024)


def parts_root(request: Request) -> Path:
    return storage(request) / "parts"


def part_path(request: Request, key: str, number: int) -> Path:
    return parts_root(request) / key / f"{number}.part"


@router.post("/parts", dependencies=[require("files:write")])
async def initiate(body: Initiate, user: Current, session: Session) -> Result[str]:
    check_shared(body.shared, user)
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
    key: str, number: int, file: UploadFile, user: Current, session: Session, request: Request
) -> Result[None]:
    row = await pending(key, user, session)
    size = min(PART_SIZE, row.size - number * PART_SIZE)
    if number < 0 or size <= 0 or size != file.size:
        raise Problem(Error.INVALID_RECORD, "Invalid part number or length")
    data = await file.read(size)
    row.version += 1
    await write(part_path(request, key, number), data)
    await session.execute(
        insert(UploadPart)
        .values(key=key, number=number, size=size)
        .on_conflict_do_update(
            index_elements=[UploadPart.key, UploadPart.number], set_={"size": size}
        )
    )
    return Result(data=None)


def assemble(source: Path, target: Path, size: int) -> None:
    staging = target.with_name(target.name + ".tmp")
    try:
        with staging.open("wb") as out:
            for number in range((size + PART_SIZE - 1) // PART_SIZE):
                with (source / f"{number}.part").open("rb") as piece:
                    shutil.copyfileobj(piece, out)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)


@router.post("/parts/{key}/complete", dependencies=[require("files:write")])
async def complete(key: str, user: Current, session: Session, request: Request) -> Result[FileView]:
    pending_file = await pending(key, user, session)
    stored = (
        await session.execute(select(func.sum(UploadPart.size)).where(UploadPart.key == key))
    ).scalar()
    if stored != pending_file.size:
        raise Problem(Error.WRITE_CONFLICT, "Missing parts")
    relative = f"{token_hex(16)}.bin"
    target = storage(request) / relative
    await session.close()
    after_rollback(request, lambda: discard(target))
    await to_thread.run_sync(assemble, parts_root(request) / key, target, pending_file.size)
    current = await pending(key, user, session)
    if current.version != pending_file.version:
        raise Problem(Error.WRITE_CONFLICT, "Parts changed, retry completion")
    after_commit(request, lambda: discard(parts_root(request) / key))
    row = Upload(
        owner_id=user.id,
        shared=pending_file.shared,
        name=pending_file.name,
        size=pending_file.size,
        owner=user.username,
        path=relative,
    )
    session.add(row)
    await session.flush()
    await session.execute(delete(UploadPart).where(UploadPart.key == key))
    await session.delete(current)
    return Result(data=FileView.model_validate(row, from_attributes=True))


async def discard(path: Path) -> None:
    try:
        await to_thread.run_sync(remove_path, path)
    except OSError:
        logging.exception("Storage cleanup failed: %s", path)


def remove_path(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)
