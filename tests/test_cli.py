import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from iboot.cli import main
from iboot.core.database import Database
from iboot.models import User


async def test_cli_login(live: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    username = "测试" + uuid4().hex
    password = uuid4().hex
    monkeypatch.setenv("IBOOT_DATABASE_URL", os.environ["IBOOT_TEST_DATABASE_URL"])
    monkeypatch.setenv("IBOOT_NEW_PASSWORD", password)
    monkeypatch.setattr("sys.argv", ["iboot.cli", username])
    db: Database = live.state.db
    client = AsyncClient(transport=ASGITransport(app=live), base_url="http://test")
    try:
        await main()
        assert (
            await client.post("/api/auth/login", json={"username": username, "password": password})
        ).is_success
        with pytest.raises(SystemExit):
            await main()
    finally:
        async with db.sessions.begin() as session:
            await session.execute(delete(User).where(User.username == username))
    monkeypatch.setattr("sys.argv", ["iboot.cli", "²"])
    with pytest.raises(SystemExit):
        await main()
    assert (
        await client.post("/api/auth/login", json={"username": "²", "password": password})
    ).status_code == 422
    await client.aclose()
