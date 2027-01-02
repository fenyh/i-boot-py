from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from httpx import AsyncClient

from iboot.core.database import Database
from iboot.main import create_app
from tests.conftest import PASSWORD


async def test_account_constraints(admin: AsyncClient) -> None:
    roles = "/api/roles"
    users = "/api/users"
    assert (await admin.post(roles, json={"name": "admin", "permissions": []})).status_code == 409
    assert (await admin.delete(roles + "/viewer")).status_code == 409
    assert (
        await admin.post(roles, json={"name": "staff", "permissions": ["roles:write"]})
    ).status_code == 400
    assert (
        await admin.post(roles, json={"name": "staff", "permissions": ["product:read"]})
    ).is_success
    company = (
        await admin.post("/api/catalog/departments", json={"code": "hq", "name": "HQ"})
    ).json()["data"]["id"]
    post = (
        await admin.post("/api/catalog/posts", json={"code": "engineer", "name": "Engineer"})
    ).json()["data"]["id"]
    data = {"username": "worker", "role": "staff", "department_id": company, "post_id": post}
    assert (await admin.post(users, json=data)).status_code == 400
    assert (
        await admin.post(users, json={**data, "role": "missing", "password": PASSWORD})
    ).status_code == 404
    assert (
        await admin.post(users, json={**data, "post_id": company, "password": PASSWORD})
    ).status_code == 404
    assert (await admin.post(users, json={**data, "password": PASSWORD})).is_success
    assert (await admin.delete(roles + "/staff")).status_code == 409
    staff = (await admin.get(users, params={"name": "worker"})).json()["data"]["list"][0]
    assert (await admin.delete(users + "/" + str(staff["id"]))).is_success
    assert (await admin.delete(roles + "/staff")).is_success
    me = (await admin.get(users)).json()["data"]["list"][0]
    own = users + "/" + str(me["id"])
    assert (await admin.delete(own)).status_code == 409
    assert (
        await admin.put(own, json={"username": "test_admin", "role": "viewer"})
    ).status_code == 409
    assert (await admin.put(own, json={"username": "someone", "role": "admin"})).status_code == 404


async def test_dictionary_and_areas(admin: AsyncClient) -> None:
    url = "/api/catalog/"
    group = (await admin.get(url + "dictionaries?name=sys_status")).json()["data"]["list"][0]
    item = {"name": "隐藏", "code": "hidden", "value": "hidden"}
    assert (await admin.post(url + "entries", json=item)).status_code == 400
    item["parent_id"] = str(group["id"])
    assert (await admin.post(url + "entries", json=item)).is_success
    assert (await admin.post(url + "entries", json=item)).status_code == 409
    assert (await admin.post(url + "posts", json=item)).status_code == 400
    area = {"name": "Test", "code": "area", "enabled": False}
    key = (await admin.post(url + "areas", json=area)).json()["data"]["id"]
    assert not (await admin.get("/api/app/areas")).json()["data"]
    assert (await admin.put(url + "areas/" + str(key), json={**area, "enabled": True})).is_success
    assert (await admin.get("/api/app/areas")).json()["data"][0]["id"] == key


async def test_optional_modules(app: FastAPI) -> None:
    db: Database = app.state.db
    service = create_app(db.settings.model_copy(update={"products": False, "api_only": True}))
    paths = service.openapi()["paths"]
    assert "/api/app/areas" in paths
    assert (
        not {"/api/products", "/api/roles", "/api/jobs", "/api/rules", "/api/console"}
        & paths.keys()
    )


async def test_membership_and_suspension(admin: AsyncClient) -> None:
    role = {"name": "extra", "permissions": ["notices:read"]}
    assert (await admin.post("/api/roles", json=role)).is_success
    login = {"username": "worker", "password": PASSWORD}
    profile = {"username": "worker", "role": "viewer", "additional_roles": ["extra"]}
    result = await admin.post("/api/users", json={**login, **profile})
    path = "/api/users/" + str(result.json()["data"]["id"])
    assert (await admin.delete("/api/roles/extra")).status_code == 409
    assert (
        await admin.put(path, json={**profile, "additional_roles": ["admin"]})
    ).status_code == 400
    response = await admin.post("/api/auth/login", json=login)
    headers = {"Authorization": "Bearer " + response.json()["data"]["access_token"]}
    me = await admin.get("/api/auth/me", headers=headers)
    assert {"notices:read", "product:read"} <= set(me.json()["data"]["permissions"])
    assert (await admin.get("/api/catalog/notices", headers=headers)).is_success
    until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert (await admin.put(path, json={**profile, "suspended_until": until})).is_success
    assert (await admin.post("/api/auth/login", json=login)).status_code == 401
    assert (await admin.put(path, json=profile)).is_success
    assert (await admin.get("/api/auth/me", headers=headers)).status_code == 401
    assert (await admin.post("/api/auth/login", json=login)).is_success
