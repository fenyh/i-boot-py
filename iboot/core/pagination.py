from typing import Annotated

from fastapi import Query
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession


class PageParams(BaseModel):
    page_index: int = Field(1, alias="pageIndex", ge=1, le=1000000)
    page_size: int = Field(20, alias="pageSize", ge=1, le=100)
    name: str = Field("", max_length=120, pattern=r"^[^\x00]*$")


Paging = Annotated[PageParams, Query()]


class Page[T](BaseModel):
    page_index: int = Field(serialization_alias="pageIndex")
    page_size: int = Field(serialization_alias="pageSize")
    size: int
    pages: int
    list: list[T]


async def paginate[T, V: BaseModel](
    session: AsyncSession, query: Select[tuple[T]], params: PageParams, view: type[V]
) -> Page[V]:
    total = (
        await session.execute(select(func.count()).select_from(query.order_by(None).subquery()))
    ).scalar_one()
    size = params.page_size
    rows = await session.scalars(query.offset((params.page_index - 1) * size).limit(size))
    return Page(
        page_index=params.page_index,
        page_size=size,
        size=total,
        pages=(total + size - 1) // size,
        list=[view.model_validate(row, from_attributes=True) for row in rows],
    )
