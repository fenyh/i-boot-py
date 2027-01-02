from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update

from iboot.cli import create_user
from iboot.core.database import Database, Session
from iboot.models import LoginSession
from iboot.modules.product_model import Product
from tests.conftest import PASSWORD

ITEM = {"sku": "P01", "name": "100% Cotton", "price": "19.90"}
URL = "/api/products"


async def test_products(admin: AsyncClient) -> None:
    created = await admin.post(URL, json=ITEM)
    assert created.status_code == 201
    assert created.json()["traceId"] == created.headers["X-Trace-Id"]
    product = created.json()["data"]
    path = f"{URL}/{product['id']}"
    assert (await admin.get(path)).json()["data"] == product
    duplicate = await admin.post(URL, json=ITEM)
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == 40901
    other = await admin.post(URL, json={**ITEM, "sku": "P02", "name": "100X Cotton"})
    assert other.status_code == 201
    page = (await admin.get(URL, params={"name": "%", "pageSize": 1})).json()["data"]
    assert page == {"pageIndex": 1, "pageSize": 1, "pages": 1, "size": 1, "list": [product]}
    second = (await admin.get(URL, params={"pageIndex": 2, "pageSize": 1})).json()["data"]
    assert second["pages"] == 2 and second["list"] == [other.json()["data"]]
    assert (await admin.put(path, json={**ITEM, "price": "0.05"})).json()["data"]["price"] == "0.05"
    assert (await admin.delete(path)).status_code == 200
    assert (await admin.get(path)).json()["code"] == 40401


async def test_permissions_and_logout(app: FastAPI, client: AsyncClient) -> None:
    assert await create_user(app.state.db, "reader", PASSWORD, "viewer")
    assert not await create_user(app.state.db, "reader", PASSWORD, "admin")
    assert (await client.get(URL)).status_code == 401
    credentials = {"username": "reader", "password": PASSWORD}
    for invalid in ({"username": "absent"}, {"password": "bad"}):
        denied = await client.post("/api/auth/login", json=credentials | invalid)
        assert denied.status_code == 401 and denied.json()["code"] == 40102
    login = await client.post("/api/auth/login", json=credentials)
    assert login.headers["cache-control"] == "no-store"
    client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
    assert (await client.get("/api/auth/me")).json()["data"] == {
        "username": "reader",
        "role": "viewer",
        "permissions": ["product:read"],
    }
    assert (await client.get(URL)).status_code == 200
    assert (await client.post(URL, json=ITEM)).status_code == 403
    assert (await client.post("/api/auth/logout")).status_code == 200
    expired = await client.get(URL)
    assert expired.status_code == 401 and expired.headers["www-authenticate"] == "Bearer"


async def test_expiration(app: FastAPI, admin: AsyncClient) -> None:
    db: Database = app.state.db
    async with db.sessions.begin() as session:
        await session.execute(
            update(LoginSession).values(expires_at=datetime.now(UTC) - timedelta(hours=1))
        )
    assert (await admin.get(URL)).status_code == 401


async def test_errors(admin: AsyncClient) -> None:
    invalid = await admin.post("/api/auth/login", json={"password": "never-echo-this"})
    assert invalid.status_code == 422 and "never-echo-this" not in invalid.text
    assert invalid.json()["data"][0]["field"] == "body.username"
    for patch in ({"price": "-1"}, {"price": "1.001"}, {"name": " "}, {"id": 3}):
        assert (await admin.post(URL, json=ITEM | patch)).status_code == 422
    assert (await admin.get(URL + "?pageSize=101")).status_code == 422
    missing = await admin.get("/unknown")
    assert missing.status_code == 404 and missing.json()["traceId"] == missing.headers["X-Trace-Id"]
    assert "GET" in (await admin.post("/health")).headers["allow"]
    assert (await admin.get("/health")).json()["data"] == "up"
    spec = (await admin.get("/openapi.json")).json()
    assert "HTTPValidationError" not in spec["components"]["schemas"]


async def test_unexpected_error_rolls_back(app: FastAPI, client: AsyncClient) -> None:
    @app.post("/fail")
    async def fail(session: Session) -> None:
        session.add(Product(**ITEM))
        await session.flush()
        raise RuntimeError("private details")

    response = await client.post("/fail")
    assert response.status_code == 500 and "private details" not in response.text
    assert response.json() == {
        "code": 50000,
        "msg": "Internal server error",
        "data": None,
        "traceId": response.headers["X-Trace-Id"],
    }
    db: Database = app.state.db
    async with db.sessions() as session:
        assert await session.scalar(select(Product.id)) is None
