import asyncio
import json
import os
from base64 import b64decode
from uuid import uuid4
from xml.etree import ElementTree

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from iboot.core.database import Database
from tests.conftest import PASSWORD


async def test_captcha_is_single_use(app: FastAPI, admin: AsyncClient) -> None:
    db: Database = app.state.db
    db.settings.captcha = True
    puzzle = (await admin.get("/api/auth/captcha?graphic=true")).json()["data"]
    svg = ElementTree.fromstring(b64decode(puzzle["image"].partition(",")[2]))
    assert svg.tag == "{http://www.w3.org/2000/svg}svg" and len(svg) > 2
    challenge = (await admin.get("/api/auth/captcha")).json()["data"]
    from iboot.models import Challenge

    async with db.sessions() as session:
        puzzle_row = await session.get(Challenge, challenge["key"])
        assert puzzle_row and challenge["image"]
        answer = puzzle_row.answer
    data = {
        "username": "test_admin",
        "password": PASSWORD,
        "challenge": challenge["key"],
        "answer": answer,
    }
    assert (await admin.post("/api/auth/login", json=data)).is_success
    assert (await admin.post("/api/auth/login", json=data)).json()["code"] == 40103


async def test_assistant_plan(app: FastAPI, admin: AsyncClient) -> None:
    prompts = []

    async def model(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        headers = await reader.readuntil(b"\r\n\r\n")
        size = next(
            int(h.split(b":")[1])
            for h in headers.splitlines()
            if h.lower().startswith(b"content-length:")
        )
        prompts.append((await reader.readexactly(size)).decode())
        group = "role" if len(prompts) == 1 else "password_hash"
        content = json.dumps({"source": "users", "group": group})
        data = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        writer.write(
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(model, "127.0.0.1", 0) as server:
        db: Database = app.state.db
        db.settings.assistant_url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/chat"
        r = await admin.post("/api/assistant", json={"question": "按角色统计人数"})
        assert {"group": "admin", "value": 1} in r.json()["data"]
        assert "test_admin" not in prompts[0] and "password_hash" not in prompts[0]
        assert (await admin.post("/api/assistant", json={"question": "no"})).status_code == 400


@pytest.mark.skipif(not os.getenv("IBOOT_TEST_REDIS_URL"), reason="No test Redis")
async def test_global_rule(admin: AsyncClient) -> None:
    resource = "/api/test-" + uuid4().hex
    rule = {"resource": resource, "mode": "global", "requests": 1, "seconds": 60}
    assert (await admin.post("/api/rules", json=rule)).is_success
    assert (await admin.get(resource)).status_code == 404
    assert (await admin.get(resource)).status_code == 429


async def test_job_cleanup_and_navigation(admin: AsyncClient, app: FastAPI) -> None:
    assert (await admin.get("/api/jobs")).is_success
    response = await admin.post("/api/jobs/cleanup/run")
    assert response.status_code == 202
    await app.state.scheduler.stop()
    runs = (await admin.get("/api/jobs/runs")).json()["data"]["list"]
    assert runs[0]["id"] == response.json()["data"] and runs[0]["success"]
    for path in ("users", "roles", "sessions", "files", "jobs/runs", "catalog/entries", "console"):
        assert (await admin.get("/api/" + path)).is_success
    assert (await admin.get("/admin/")).is_success


async def test_redis_failure_and_unrelated_limit(app: FastAPI, admin: AsyncClient) -> None:
    from redis.asyncio import Redis

    flow = app.state.flow
    old = flow.redis
    flow.redis = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.1)
    try:
        body = {"resource": "/api/app/areas", "mode": "local", "requests": 1, "seconds": 86400}
        assert (await admin.post("/api/rules", json=body)).is_success
        assert (await admin.get("/api/app/areas")).is_success
        assert (
            await admin.post(
                "/api/rules", json={**body, "resource": "/api/files", "mode": "global"}
            )
        ).is_success
        assert (await admin.get("/api/files")).status_code == 503
        assert (await admin.get("/api/app/areas")).status_code == 429
    finally:
        await flow.redis.aclose()
        flow.redis = old
