import asyncio
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import delete, select

from iboot.cli import create_user
from iboot.core.database import Database, Session, Settings
from iboot.core.security import password_workers
from iboot.main import create_app
from iboot.models import User
from iboot.modules.product_model import Product


@pytest.mark.parametrize("operation", ["login", "create", "reset"])
async def test_no_connection_held_during_password_check(live: FastAPI, operation: str) -> None:
    db: Database = live.state.db
    username = uuid4().hex
    password = uuid4().hex
    assert await create_user(db, username, password, "admin")
    holders = range(int(password_workers.total_tokens))
    try:
        async with AsyncClient(transport=ASGITransport(app=live), base_url="http://test") as client:
            headers: dict[str, str] = {}
            target = None
            if operation != "login":
                login = await client.post(
                    "/api/auth/login", json={"username": username, "password": password}
                )
                headers = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}
                async with db.sessions() as session:
                    target = await session.scalar(select(User.id).where(User.username == username))
            for i in holders:
                await password_workers.acquire_on_behalf_of(i)
            if operation == "login":
                request = client.post(
                    "/api/auth/login", json={"username": username, "password": password}
                )
            elif operation == "create":
                request = client.post(
                    "/api/users",
                    headers=headers,
                    json={"username": uuid4().hex, "password": password, "role": "viewer"},
                )
            else:
                request = client.put(
                    f"/api/users/{target}/password",
                    headers=headers,
                    json={"password": password},
                )
            task = asyncio.create_task(request)
            try:
                async with asyncio.timeout(5):
                    while not password_workers.statistics().tasks_waiting:  # noqa: ASYNC110 - AnyIO exposes statistics, not a wait event
                        await asyncio.sleep(0.01)
                assert (await client.get("/health/ready")).status_code == 200
            finally:
                for i in holders:
                    password_workers.release_on_behalf_of(i)
                assert (await task).is_success
    finally:
        async with db.sessions.begin() as session:
            await session.execute(delete(User).where(User.username == username))


async def test_commit_failure(live: FastAPI) -> None:
    sku = uuid4().hex

    @live.post("/commit")
    async def commit(session: Session) -> dict[str, bool]:
        session.add_all([Product(sku=sku, name="demo", price=1) for _ in range(2)])
        return {"ok": True}

    async with AsyncClient(
        transport=ASGITransport(app=live, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        r = await client.post("/commit")
        assert r.status_code == 500 and r.json()["code"] == 50000
    db: Database = live.state.db
    async with db.sessions() as session:
        assert await session.scalar(select(Product.id).where(Product.sku == sku)) is None


async def test_unavailable_database() -> None:
    url = os.environ["IBOOT_TEST_DATABASE_URL"].rsplit("/", 1)[0] + "/missing_" + uuid4().hex
    app = create_app(Settings(database_url=SecretStr(url), rules=False))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/health/live")).status_code == 200
        response = await client.get("/health/ready")
        assert response.status_code == 503 and response.json()["code"] == 50300


async def test_structured_error_and_traces(app: FastAPI, client: AsyncClient) -> None:
    @app.get("/detail")
    async def detail() -> None:
        raise HTTPException(400, detail={"field": "name"})

    responses = await asyncio.gather(*(client.get("/detail") for _ in range(8)))
    assert len({r.headers["X-Trace-Id"] for r in responses}) == 8
    for response in responses:
        assert response.status_code == 400
        assert response.json()["data"] == {"field": "name"}
        assert response.headers["X-Trace-Id"] == response.json()["traceId"]
    schema = app.openapi()["components"]["schemas"]["Failure_NoneType_"]
    assert set(schema["required"]) == {"code", "msg", "traceId", "data"}
    assert "default" not in schema["properties"]["code"]


@pytest.mark.parametrize("price", ["12.3", "1E2", "1.2300"])
async def test_price(admin: AsyncClient, price: str) -> None:
    created = (
        await admin.post("/api/products", json={"name": "A", "sku": "a", "price": price})
    ).json()["data"]
    assert created == (await admin.get(f"/api/products/{created['id']}")).json()["data"]
    assert len(created["price"].split(".")[1]) == 2
    assert (await admin.get("/api/products?pageIndex=5")).json()["data"]["list"] == []


def test_route_collision() -> None:
    from iboot.main import register_routes

    app = FastAPI()

    @app.get("/api/items/{id}")
    async def first(id: int) -> int:
        return id

    @app.get("/api/items/{key}")
    async def second(key: int) -> int:
        return key

    with pytest.raises(ValueError, match="Duplicate route"):
        register_routes(app)
