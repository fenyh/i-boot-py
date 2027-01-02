from urllib.parse import quote

from fastapi import APIRouter, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import select

from iboot.core.database import Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import Upload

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


@router.delete("/{key}", dependencies=[require("files:write")])
async def remove(key: int, session: Session) -> Result[None]:
    row = await session.get(Upload, key)
    if row:
        await session.delete(row)
    return Result(data=None)
