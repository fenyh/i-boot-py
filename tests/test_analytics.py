import asyncio
import json
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from iboot.core.database import Database
from tests.conftest import PASSWORD

URL = "/api/assistant/query"


async def test_full_database_aggregation(app: FastAPI, admin: AsyncClient) -> None:
    db: Database = app.state.db
    async with db.sessions.begin() as session:
        await session.execute(
            text("""INSERT INTO audit(username,action,status,trace)
            SELECT 'test_admin','sample',CASE WHEN i%2=0 THEN 401 ELSE 200 END,'test'
            FROM generate_series(1,20002) AS i""")
        )
    plan = {
        "source": "audit",
        "joins": [
            {"source": "users", "left": "username", "right": "users.username", "kind": "left"}
        ],
        "filters": [{"field": "action", "op": "contains", "value": "sample"}],
        "group": ["month:created", "users.role"],
        "metrics": {
            "events": {"function": "count", "field": "*"},
            "people": {"function": "distinct", "field": "users.id"},
            "rate": {
                "function": "percent",
                "condition": {"field": "status", "op": "ge", "value": 400},
            },
            "failed": {"function": "count", "condition": {"field": "status", "value": 401}},
        },
        "having": [{"field": "events", "op": "gt", "value": 20000}],
        "order": "rate",
    }
    result = await admin.post(URL, json=plan)
    row = result.json()["data"]["rows"][0]
    assert row["events"] == 20002 and row["people"] == 1
    assert float(row["rate"]) == 50 and row["failed"] == 10001 and row["users.role"] == "admin"
    details = {
        "source": "audit",
        "fields": ["id", "status"],
        "order": "id",
        "filters": plan["filters"],
        "limit": 12,
    }
    first = (await admin.post(URL, json=details)).json()["data"]
    second = (await admin.post(URL + "?page=2", json=first["plan"])).json()["data"]
    assert first["total"] == 12 and len(first["rows"]) == 10
    assert len(second["rows"]) == 2 and first["rows"][-1]["id"] > second["rows"][0]["id"]


async def test_scope_checked_again_for_every_page(admin: AsyncClient) -> None:
    for plan in [
        {"source": "users", "fields": ["password_hash"]},
        {"source": "parameters", "fields": ["value"]},
        {"source": "users", "group": ["month:username"]},
        {"source": "users", "group": "role", "metric": "sum", "field": "username"},
        {"source": "audit", "fields": ["id"], "order": "secret"},
        {
            "source": "users",
            "joins": [{"source": "audit", "left": "username", "right": "audit.id"}],
        },
        {"source": "users", "filters": [{"field": "id", "value": "not-a-number"}]},
    ]:
        assert (await admin.post(URL, json=plan)).status_code == 400
    role = {"name": "analyst", "permissions": ["assistant:read", "product:read"]}
    assert (await admin.post("/api/roles", json=role)).is_success
    login = {"username": "limited", "password": PASSWORD}
    assert (await admin.post("/api/users", json={**login, "role": "analyst"})).is_success
    token = (await admin.post("/api/auth/login", json=login)).json()["data"]["access_token"]
    headers = {"Authorization": "Bearer " + token}
    query = {"source": "product", "fields": ["sku"]}
    assert (await admin.post(URL, json=query, headers=headers)).is_success
    assert (
        await admin.post(
            URL,
            json={**query, "joins": [{"source": "users", "left": "id", "right": "users.id"}]},
            headers=headers,
        )
    ).status_code == 400
    assert (
        await admin.post("/api/roles", json={**role, "permissions": ["assistant:read"]})
    ).is_success
    assert (await admin.post(URL + "?page=2", json=query, headers=headers)).status_code == 403


async def test_web_search_requires_evidence(app: FastAPI, admin: AsyncClient) -> None:
    requests = []

    async def model(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        headers = await reader.readuntil(b"\r\n\r\n")
        size = next(
            int(h.split(b":")[1])
            for h in headers.splitlines()
            if h.lower().startswith(b"content-length:")
        )
        requests.append(json.loads(await reader.readexactly(size)))
        citation = {"type": "url_citation", "url": "https://example.org/", "title": "source"}
        output = [
            {"type": "web_search_call", "status": "completed"},
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "answer",
                        "annotations": [citation] if len(requests) == 1 else [],
                    }
                ],
            },
        ]
        data = json.dumps({"output": output}).encode()
        writer.write(
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(model, "127.0.0.1", 0) as server:
        app.state.db.settings.search_url = (
            f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/responses"
        )
        body = {"question": "public question", "history": ["private"], "key": "local"}
        r = await admin.post("/api/assistant/search", json=body)
        assert r.json()["data"]["citations"][0]["title"] == "source"
        assert requests[0] == {
            "input": "public question",
            "tools": [{"type": "web_search"}],
            "model": "default",
        }
        assert (await admin.post("/api/assistant/search", json=body)).status_code == 502


async def test_scoped_source(admin: AsyncClient, app: FastAPI) -> None:
    from sqlalchemy import select

    from iboot.models import User

    app.state.analytics["mine"] = (
        "users:read",
        lambda current: select(User.username).where(User.id == current.id),
    )
    assert (
        await admin.post(
            "/api/users", json={"username": "other", "password": PASSWORD, "role": "viewer"}
        )
    ).is_success
    query = {"source": "mine", "fields": ["username"]}
    assert (await admin.post(URL, json=query)).json()["data"]["rows"] == [
        {"username": "test_admin"}
    ]


async def test_unsafe_numbers_and_unrelated_join(app: FastAPI, admin: AsyncClient) -> None:
    from sqlalchemy import literal, select

    app.state.analytics["ids"] = (
        "users:read",
        lambda user: select(literal(9007199254740993).label("id")),
    )
    result = await admin.post(URL, json={"source": "ids", "fields": ["id"]})
    assert result.json()["data"]["rows"] == [{"id": "9007199254740993"}]
    result = await admin.post(
        URL,
        json={
            "source": "users",
            "joins": [{"source": "jobs", "left": "enabled", "right": "jobs.enabled"}],
        },
    )
    assert result.status_code == 400


async def test_revocation_during_model_call(app: FastAPI, admin: AsyncClient) -> None:
    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        async with app.state.db.sessions.begin() as session:
            await session.execute(
                text("DELETE FROM role_permissions WHERE permission='assistant:read'")
            )
        data = json.dumps(
            {
                "choices": [
                    {"message": {"content": json.dumps({"source": "users", "fields": ["id"]})}}
                ]
            }
        ).encode()
        writer.write(
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        app.state.db.settings.assistant_url = (
            f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        )
        assert (await admin.post(URL, json={"question": "users"})).status_code == 403


async def test_declared_source_and_model_filters(admin: AsyncClient, app: FastAPI) -> None:
    import pytest
    from sqlalchemy import select

    from iboot.core.http import Problem
    from iboot.main import register_routes
    from iboot.models import User
    from iboot.modules.analytics import Plan, compile_plan, sources
    from iboot.modules.auth import Current, require

    def projection(actor: User) -> Any:
        return select(User.username).where(User.id == actor.id)

    @app.get("/api/own", dependencies=[require("users:read", source=("own", projection))])
    async def own(user: Current) -> str:
        return user.username

    register_routes(app)
    response = await admin.post(URL, json={"source": "own", "fields": ["username"]})
    assert response.json()["data"]["rows"] == [{"username": "test_admin"}]
    tables = sources(app.state.db.settings, {"login:read"}, {}, False)
    plan = Plan.model_validate(
        {"source": "login", "filters": [{"field": "status", "op": "ge", "value": 400}]}
    )
    assert compile_plan(plan, tables, "登录失败次数").compile()
    plan.filters[0].field = "id"
    with pytest.raises(Problem):
        compile_plan(plan, tables, "登录失败次数")
