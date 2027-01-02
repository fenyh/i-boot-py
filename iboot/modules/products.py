from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Path, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError

from iboot.core import excel
from iboot.core.database import Session, constraint_name
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.pagination import Page, Paging, paginate

from .auth import require
from .product_model import Product

READ = "product:read"
WRITE = "product:write"
DELETE = "product:delete"
router = APIRouter(prefix="/products", tags=["Products"], responses=errors(401, 403))
ProductId = Annotated[int, Path(gt=0, le=2147483647)]


class ProductInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    sku: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00]+$")
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class ProductView(ProductInput):
    id: int

    @field_serializer("price")
    def format_price(self, value: Decimal) -> str:
        return format(value, ".2f")


async def find_product(session: Session, product_id: int) -> Product:
    row = await session.get(Product, product_id)
    if row is None:
        raise Problem(Error.PRODUCT_NOT_FOUND, "Product not found")
    return row


async def save(session: Session, row: Product) -> Result[ProductView]:
    try:
        await session.flush()
    except IntegrityError as exc:
        if constraint_name(exc) == "uq_products_sku":
            raise Problem(Error.SKU_EXISTS, "SKU already exists") from exc
        raise
    return Result(data=ProductView.model_validate(row, from_attributes=True))


@router.post("", status_code=201, responses=errors(409), dependencies=[require(WRITE)])
async def create(body: ProductInput, session: Session) -> Result[ProductView]:
    row = Product(**body.model_dump())
    session.add(row)
    return await save(session, row)


def products(params: Paging) -> Select[tuple[Product]]:
    query = select(Product).order_by(Product.id)
    if params.name:
        query = query.where(Product.name.icontains(params.name, autoescape=True))
    return query


@router.get("/export", dependencies=[require(READ)])
async def export_sheet(session: Session, params: Paging) -> Response:
    rows = await session.scalars(products(params).limit(excel.LIMIT + 1))
    data = [ProductInput.model_validate(r, from_attributes=True).model_dump() for r in rows]
    await session.close()
    return await excel.download(list(ProductInput.model_fields), data)


@router.post("/import", dependencies=[require(WRITE)])
async def import_sheet(session: Session, file: UploadFile) -> Result[int]:
    await session.close()
    rows = await excel.read_sheet(file, list(ProductInput.model_fields))
    for i, row in rows:
        try:
            await create(ProductInput.model_validate(row), session)
        except ValidationError as exc:
            raise Problem(Error.INVALID_RECORD, f"Row {i}: {exc.errors()[0]['loc'][0]}") from exc
        except Problem as exc:
            raise Problem(exc.code, f"Row {i}: {exc.detail}") from exc
    return Result(data=len(rows))


@router.get("", dependencies=[require(READ)])
async def search(session: Session, params: Paging) -> Result[Page[ProductView]]:
    return Result(data=await paginate(session, products(params), params, ProductView))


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


@router.delete("/{product_id}", responses=errors(404), dependencies=[require(DELETE)])
async def remove(product_id: ProductId, session: Session) -> Result[None]:
    await session.delete(await find_product(session, product_id))
    return Result(data=None)
