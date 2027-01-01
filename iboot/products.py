from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .auth import require
from .db import Session
from .http import Problem, Result, errors
from .models import Product

READ = "product:read"
WRITE = "product:write"
router = APIRouter(prefix="/products", tags=["Products"], responses=errors(401, 403))
ProductId = Annotated[int, Path(gt=0, le=2147483647)]


class ProductInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    sku: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00]+$")
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class ProductView(ProductInput):
    id: int


class Page[T](BaseModel):
    page_index: int = Field(serialization_alias="pageIndex")
    page_size: int = Field(serialization_alias="pageSize")
    size: int
    pages: int
    list: list[T]


async def find_product(session: Session, product_id: int) -> Product:
    row = await session.get(Product, product_id)
    if row is None:
        raise Problem(404, 40401, "Product not found")
    return row


async def save(session: Session, row: Product) -> Result[ProductView]:
    try:
        await session.flush()
    except IntegrityError as exc:
        if exc.orig and getattr(exc.orig.__cause__, "constraint_name", None) == "products_sku_key":
            raise Problem(409, 40901, "SKU already exists") from exc
        raise
    return Result(data=ProductView.model_validate(row, from_attributes=True))


@router.post("", status_code=201, responses=errors(409), dependencies=[require(WRITE)])
async def create(body: ProductInput, session: Session) -> Result[ProductView]:
    row = Product(**body.model_dump())
    session.add(row)
    return await save(session, row)


@router.get("", dependencies=[require(READ)])
async def search(
    session: Session,
    name: Annotated[str, Query(max_length=120, pattern=r"^[^\x00]*$")] = "",
    page_index: Annotated[int, Query(alias="pageIndex", ge=1, le=1000000)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 20,
) -> Result[Page[ProductView]]:
    query = select(Product)
    if name:
        query = query.where(Product.name.icontains(name, autoescape=True))
    total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = await session.scalars(
        query.order_by(Product.id).offset((page_index - 1) * page_size).limit(page_size)
    )
    return Result(
        data=Page(
            page_index=page_index,
            page_size=page_size,
            size=total,
            pages=(total + page_size - 1) // page_size,
            list=[ProductView.model_validate(row, from_attributes=True) for row in rows],
        )
    )


@router.get("/{product_id}", responses=errors(404), dependencies=[require(READ)])
async def detail(product_id: ProductId, session: Session) -> Result[ProductView]:
    row = await find_product(session, product_id)
    return Result(data=ProductView.model_validate(row, from_attributes=True))


@router.put("/{product_id}", responses=errors(404, 409), dependencies=[require(WRITE)])
async def replace(
    product_id: ProductId, body: ProductInput, session: Session
) -> Result[ProductView]:
    row = await find_product(session, product_id)
    row.sku, row.name, row.price = body.sku, body.name, body.price
    return await save(session, row)


@router.delete("/{product_id}", responses=errors(404), dependencies=[require(WRITE)])
async def remove(product_id: ProductId, session: Session) -> Result[None]:
    await session.delete(await find_product(session, product_id))
    return Result(data=None)
