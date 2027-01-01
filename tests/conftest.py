import os
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from iboot.cli import create_user
from iboot.db import Database, Settings
from iboot.main import create_app

PASSWORD = "test-only-password"


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    url = os.environ["IBOOT_TEST_DATABASE_URL"]
    app = create_app(Settings(database_url=SecretStr(url)))
    async with app.router.lifespan_context(app):
        db: Database = app.state.db
        # Request commits release savepoints. The outer transaction rolls back each test.
        async with db.engine.connect() as connection:
            outer = await connection.begin()
            db.sessions = async_sessionmaker(
                connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            try:
                yield app
            finally:
                await outer.rollback()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
async def admin(app: FastAPI, client: AsyncClient) -> AsyncClient:
    assert await create_user(app.state.db, "test_admin", PASSWORD, "admin")
    response = await client.post(
        "/api/auth/login", json={"username": "test_admin", "password": PASSWORD}
    )
    assert response.status_code == 200
    client.headers["Authorization"] = "Bearer " + response.json()["data"]["access_token"]
    return client
