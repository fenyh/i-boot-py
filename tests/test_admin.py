from pathlib import Path

from fastapi import FastAPI
from httpx import AsyncClient

from iboot.cli import create_user
from iboot.core.database import Database
from iboot.models import Role
from tests.conftest import PASSWORD


async def test_roles_and_revocation(admin: AsyncClient, app: FastAPI) -> None:
    db: Database = app.state.db
    assert not await create_user(db, "test_admin", PASSWORD, "viewer")
    async with db.sessions() as session:
        assert await session.get(Role, "viewer")
    role = {"name": "custom", "permissions": ["product:read"]}
    assert (await admin.post("/api/roles", json=role)).is_success
    account = {"username": "custom", "role": "custom", "password": PASSWORD}
    created = await admin.post("/api/users", json=account)
    assert created.is_success
    user_url = "/api/users/" + str(created.json()["data"]["id"])
    assert (await admin.post("/api/users", json=account)).status_code == 409
    login = await admin.post("/api/auth/login", json={"username": "custom", "password": PASSWORD})
    headers = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}
    assert (await admin.get("/api/products", headers=headers)).is_success
    assert (await admin.post("/api/roles", json={**role, "permissions": []})).is_success
    assert (await admin.get("/api/products", headers=headers)).status_code == 403
    assert (
        await admin.put(user_url, json={"username": "custom", "role": "custom", "enabled": False})
    ).is_success
    assert (await admin.get("/api/auth/me", headers=headers)).status_code == 401
    assert (await admin.post("/api/auth/login", json=account)).status_code == 401
    assert (await admin.get("/api/audit?name=login")).json()["data"]["size"] >= 3
    online = (await admin.get("/api/sessions")).json()["data"]["list"]
    assert len(online) == 1
    assert (await admin.delete(f"/api/sessions/{online[0]['id']}")).is_success
    assert (await admin.get("/api/auth/me")).status_code == 401


async def test_hierarchy(admin: AsyncClient) -> None:
    url = "/api/catalog/departments"
    root = {"code": "hq", "name": "HQ"}
    key = (await admin.post(url, json=root)).json()["data"]["id"]
    child = (await admin.post(url, json={"code": "rd", "name": "RD", "parent_id": key})).json()[
        "data"
    ]
    assert (
        await admin.put(f"{url}/{key}", json={**root, "parent_id": child["id"]})
    ).status_code == 409
    assert (await admin.delete(f"{url}/{key}")).status_code == 409
    assert (await admin.get(url)).json()["data"]["size"] == 2


async def test_jobs(admin: AsyncClient, app: FastAPI) -> None:
    assert (await admin.get("/api/jobs/preview", params={"cron": "invalid"})).status_code == 400
    assert (
        len((await admin.get("/api/jobs/preview", params={"cron": "0 * * * *"})).json()["data"])
        == 3
    )
    config = {"cron": "*/5 * * * *", "enabled": False, "description": "demo", "parameter": "pong"}
    assert (await admin.put("/api/jobs/cleanup", json=config)).is_success
    response = await admin.post("/api/jobs/cleanup/run")
    assert response.status_code == 202
    await app.state.scheduler.stop()
    runs = (await admin.get("/api/jobs/runs")).json()["data"]["list"]
    assert runs[0]["id"] == response.json()["data"] and runs[0]["success"]
    assert (await admin.get("/api/jobs/runs")).json()["data"]["size"] == 1


async def test_files(admin: AsyncClient, app: FastAPI, tmp_path: Path) -> None:
    r = await admin.post("/api/files", files={"file": ("资料.txt", b"example")})
    url = f"/api/files/{r.json()['data']['id']}"
    assert (await admin.get(url)).content == b"example"
    assert (await admin.delete(url)).is_success
    assert (await admin.get(url)).status_code == 404
    assert not any(tmp_path.joinpath("uploads").iterdir())


async def test_rules(admin: AsyncClient) -> None:
    url = "/api/app/areas"
    for mode in ("local", "hot"):
        assert (
            await admin.post(
                "/api/rules", json={"resource": url, "requests": 1, "seconds": 3600, "mode": mode}
            )
        ).is_success
        assert (await admin.get(url)).is_success
        assert (await admin.get(url)).status_code == (429 if mode == "local" else 200)
        key = (await admin.get("/api/rules")).json()["data"][0]["id"]
        assert (await admin.delete(f"/api/rules/{key}")).is_success
        assert (await admin.get(url)).is_success


async def test_account_write_paths(admin: AsyncClient) -> None:
    account = {"username": "clerk", "password": PASSWORD, "role": "viewer"}
    assert (await admin.post("/api/users", json=account)).is_success
    assert (await admin.post("/api/users", json=account)).status_code == 409
    assert (
        await admin.post("/api/users", json={**account, "username": "orphan", "role": "missing"})
    ).status_code == 404
    assert (
        await admin.post(
            "/api/users", json={**account, "username": "spare", "additional_roles": ["admin"]}
        )
    ).status_code == 400
    listing = (await admin.get("/api/users", params={"name": "clerk"})).json()["data"]["list"]
    uid = listing[0]["id"]
    body = {"username": "clerk", "role": "viewer"}
    assert (
        await admin.put(f"/api/users/{uid}", json={**body, "password": PASSWORD})
    ).status_code == 400
    assert (
        await admin.put(f"/api/users/{uid}", json={**body, "role": "missing"})
    ).status_code == 404
    assert (
        await admin.put(f"/api/users/{uid}", json={**body, "username": "other"})
    ).status_code == 404
    assert (await admin.put(f"/api/users/{uid}", json=body)).is_success
