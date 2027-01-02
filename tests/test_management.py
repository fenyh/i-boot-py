from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from iboot.modules.files import PART_SIZE
from tests.conftest import PASSWORD


async def test_multipart(admin: AsyncClient) -> None:
    data = b"0" * PART_SIZE + b"tail"
    key = (await admin.post("/api/files/parts", json={"name": "data", "size": len(data)})).json()[
        "data"
    ]
    url = "/api/files/parts/" + key
    assert (await admin.put(url + "/2", files={"file": b"tail"})).status_code == 400
    assert (await admin.put(url + "/1", files={"file": b"tail"})).is_success
    assert (await admin.post(url + "/complete")).status_code == 409
    for _ in range(2):
        assert (await admin.put(url + "/0", files={"file": data[:PART_SIZE]})).is_success
    result = await admin.post(url + "/complete")
    assert (await admin.get("/api/files/" + str(result.json()["data"]["id"]))).content == data
    assert (await admin.post(url + "/complete")).status_code == 404


async def test_upload_content_length_limit(admin: AsyncClient, app: FastAPI) -> None:
    app.state.db.settings.upload_max_bytes = 10
    response = await admin.post(
        "/api/files", content=b"01234567890", headers={"content-type": "application/octet-stream"}
    )
    assert response.status_code == 413


async def test_members_and_hidden_grants(admin: AsyncClient, app: FastAPI) -> None:
    role = {"name": "staff", "permissions": ["files:read", "notices:read"]}
    assert (await admin.post("/api/roles", json=role)).is_success
    user = await admin.post(
        "/api/users", json={"username": "member", "password": PASSWORD, "role": "viewer"}
    )
    uid = user.json()["data"]["id"]
    url = "/api/roles/staff/members"
    assert (await admin.put(url, json=[uid])).is_success
    assert (await admin.put(url, json=[-1])).status_code == 404
    assert (await admin.put("/api/roles/admin/members", json=[uid])).status_code == 409
    assert (await admin.get(url)).json()["data"] == [uid]
    app.state.db.settings.upload = False
    assert (await admin.post("/api/roles", json={"name": "staff", "permissions": []})).is_success
    assert "files:read" not in (await admin.get("/api/roles")).text
    app.state.db.settings.upload = True
    roles = (await admin.get("/api/roles")).json()["data"]["list"]
    assert next(r for r in roles if r["name"] == "staff")["permissions"] == ["files:read"]


async def test_area_and_dictionary(admin: AsyncClient) -> None:
    parent = (
        await admin.post("/api/catalog/areas", json={"name": "province", "code": "A"})
    ).json()["data"]["id"]
    child = (
        await admin.post(
            "/api/catalog/areas", json={"name": "city", "code": "B", "parent_id": parent}
        )
    ).json()["data"]["id"]
    assert (await admin.get(f"/api/app/areas/{parent}/children")).json()["data"][0]["id"] == child
    assert (await admin.get(f"/api/app/areas/{child}/parent")).json()["data"]["id"] == parent
    assert (await admin.get(f"/api/app/areas/{parent}/parent")).json()["data"] is None
    assert (await admin.get("/api/app/areas/-1")).status_code == 404
    assert (await admin.get(f"/api/catalog/areas/{child}")).json()["data"]["code"] == "B"
    entries = (await admin.get("/api/catalog/entries/by-code/sys_yes_no")).json()["data"]
    assert {item["name"] for item in entries} == {"是", "否"}
    event = (await admin.get("/api/audit")).json()["data"]["list"][0]
    assert (await admin.get("/api/audit/" + str(event["id"]))).json()["data"] == event


async def test_suspend_online(admin: AsyncClient) -> None:
    login = {"username": "account", "password": PASSWORD}
    uid = (await admin.post("/api/users", json={**login, "role": "viewer"})).json()["data"]["id"]
    assert (await admin.post("/api/auth/login", json=login)).is_success
    url = f"/api/users/{uid}/suspension"
    assert (await admin.put(url, json={"until": "2099-01-01T00:00:00Z"})).is_success
    assert (await admin.post("/api/auth/login", json=login)).status_code == 401
    assert (await admin.put(url, json={"until": None})).is_success
    assert (await admin.post("/api/auth/login", json=login)).is_success


async def test_monitor(client: AsyncClient) -> None:
    from pydantic import HttpUrl

    from iboot.monitor import probe

    assert await probe(client, HttpUrl("http://test/health/ready"))
    assert not await probe(client, HttpUrl("http://test/missing"))


async def test_monitor_down_notification(tmp_path: Path) -> None:
    import asyncio
    from unittest.mock import patch

    from pydantic import HttpUrl

    from iboot.monitor import MonitorSettings, watch

    async def unavailable(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(unavailable, "127.0.0.1", 0) as server:
        url = HttpUrl(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/health")
        settings = MonitorSettings(
            targets={"shop": url},
            dashboard=tmp_path / "monitor.html",
            mail_host="local",
            mail_from="a@example.org",
            mail_to="b@example.org",
        )
        sent = asyncio.Event()
        loop = asyncio.get_running_loop()
        with patch("iboot.core.mail.smtplib.SMTP_SSL") as smtp:
            delivery = smtp.return_value.__enter__.return_value.send_message
            settings.interval = 0.05  # type: ignore[assignment]

            def deliver(message: object) -> None:
                if delivery.call_count == 1:
                    raise OSError("SMTP unavailable")
                loop.call_soon_threadsafe(sent.set)

            delivery.side_effect = deliver
            task = asyncio.create_task(watch(settings))
            try:
                await asyncio.wait_for(sent.wait(), timeout=3)
                assert "DOWN" in (tmp_path / "monitor.html").read_text()
                assert delivery.call_count == 2
                assert "shop: DOWN" in delivery.call_args.args[0].get_content()
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


async def test_files_scope_and_retry(admin: AsyncClient, app: FastAPI, tmp_path: Path) -> None:
    role = {
        "name": "documents",
        "permissions": ["assistant:read", "files:read", "files:write", "files:delete"],
    }
    assert (await admin.post("/api/roles", json=role)).is_success
    creds = {"username": "docs", "password": PASSWORD}
    assert (await admin.post("/api/users", json={**creds, "role": "documents"})).is_success
    headers = {
        "Authorization": "Bearer "
        + (await admin.post("/api/auth/login", json=creds)).json()["data"]["access_token"]
    }
    assert (
        await admin.post("/api/files?shared=true", headers=headers, files={"file": b"x"})
    ).status_code == 403
    for shared in ("true", "false"):
        file = (
            await admin.post("/api/files?shared=" + shared, files={"file": (shared, b"ok")})
        ).json()["data"]
        url = f"/api/files/{file['id']}"
        assert (await admin.get(url, headers=headers)).status_code == (
            200 if shared == "true" else 404
        )
        assert (await admin.delete(url, headers=headers)).status_code == 404
    assert (await admin.get("/api/files", headers=headers)).json()["data"]["size"] == 1
    assert (
        await admin.post(
            "/api/assistant/query", headers=headers, json={"source": "files", "fields": ["name"]}
        )
    ).json()["data"]["rows"] == [{"name": "true"}]
    from iboot.modules.files import assemble

    folder = tmp_path / "parts"
    folder.mkdir()
    part = folder / "0.part"
    part.write_bytes(b"first")
    with pytest.raises(FileNotFoundError):
        assemble(folder, tmp_path / "file", PART_SIZE + 1)
    assert part.read_bytes() == b"first"


async def test_area_hot_invalidation(admin: AsyncClient) -> None:
    path = "/api/app/areas"
    assert (
        await admin.post(
            "/api/rules", json={"resource": path, "mode": "hot", "seconds": 86400, "requests": 1}
        )
    ).is_success
    assert (await admin.get(path)).is_success
    assert (
        await admin.post("/api/catalog/areas", json={"name": "city", "code": "testcity"})
    ).is_success
    assert (await admin.get(path)).status_code == 429
