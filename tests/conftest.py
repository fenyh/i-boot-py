import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from iboot.cli import create_user
from iboot.core.database import Database, Settings
from iboot.main import create_app
from iboot.modules import business

PASSWORD = "test-only-password"


@pytest.fixture(autouse=True)
def framework_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Generated business tables belong to the host project, not the framework test DB.
    monkeypatch.setattr(business, "folder", tmp_path / "resources")
    for key in ("CAPTCHA", "API_ONLY", "SCHEDULER"):
        monkeypatch.setenv("IBOOT_" + key, "false")
    monkeypatch.delenv("IBOOT_AUDIT_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("IBOOT_RUN_RETENTION_DAYS", raising=False)
    monkeypatch.setenv("IBOOT_PRODUCTS", "true")
    monkeypatch.setenv("IBOOT_ADMIN_WEB", "true")


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[FastAPI]:
    url = os.environ["IBOOT_TEST_DATABASE_URL"]
    app = create_app(
        Settings(
            database_url=SecretStr(url),
            upload_dir=tmp_path / "uploads",
            assistant_url="http://127.0.0.1",
            redis_url=SecretStr(os.environ["IBOOT_TEST_REDIS_URL"])
            if os.getenv("IBOOT_TEST_REDIS_URL")
            else None,
            upload=True,
            rules=True,
            scheduler=False,
            captcha=False,
        )
    )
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


@pytest.fixture
async def live(tmp_path: Path) -> AsyncIterator[FastAPI]:
    app = create_app(
        Settings(
            database_url=SecretStr(os.environ["IBOOT_TEST_DATABASE_URL"]),
            upload_dir=tmp_path / "uploads",
            pool_size=1,
            max_overflow=0,
            pool_timeout=1,
            rules=True,
            upload=True,
        )
    )
    async with app.router.lifespan_context(app):
        yield app
