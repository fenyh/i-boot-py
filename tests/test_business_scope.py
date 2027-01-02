import json
from pathlib import Path

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from iboot.core.database import Database
from iboot.models import Grant
from iboot.modules.business import load
from tests.conftest import PASSWORD


async def test_department_tree_scope(app: FastAPI, admin: AsyncClient, tmp_path: Path) -> None:
    db: Database = app.state.db
    root = (
        await admin.post("/api/catalog/departments", json={"code": "root", "name": "Root"})
    ).json()["data"]["id"]
    child = (
        await admin.post(
            "/api/catalog/departments",
            json={"code": "child", "name": "Child", "parent_id": root},
        )
    ).json()["data"]["id"]
    async with db.sessions.begin() as session:
        session.add_all(
            Grant(role="admin", permission=f"biz_dept:{action}")
            for action in ("read", "write", "delete")
        )
    assert (
        await admin.post(
            "/api/roles",
            json={
                "name": "scoped",
                "permissions": [
                    "assistant:read",
                    "files:read",
                    "departments:write",
                    "biz_dept:read",
                    "biz_dept:write",
                    "biz_dept:delete",
                ],
            },
        )
    ).is_success
    for username, department in (("dept-root", root), ("dept-child", child)):
        assert (
            await admin.post(
                "/api/users",
                json={
                    "username": username,
                    "password": PASSWORD,
                    "role": "scoped",
                    "department_id": department,
                },
            )
        ).is_success
    table = "biz_dept"
    async with db.sessions.begin() as session:
        await session.execute(
            text(f"CREATE TABLE {table}(id bigint PRIMARY KEY, department_id bigint, title text)")
        )
        await session.execute(
            text(
                f"INSERT INTO {table}(id, department_id, title) "
                "VALUES (1, :root, 'root'), (2, :child, 'child')"
            ),
            {"root": root, "child": child},
        )
        await session.execute(
            text(
                "ALTER TABLE biz_dept ADD COLUMN parent bigint, ADD COLUMN related bigint, ADD COLUMN attachment text"
            )
        )
        await session.execute(
            text(
                "CREATE TABLE biz_line(id bigint PRIMARY KEY,dept bigint REFERENCES biz_dept, note text)"
            )
        )
        await session.execute(text("INSERT INTO biz_line VALUES (1,1,'root'),(2,2,'child')"))
    private = (await admin.post("/api/files", files={"file": b"protected"})).json()["data"]["id"]
    async with db.sessions.begin() as session:
        await session.execute(
            text("UPDATE biz_dept SET attachment=:ref WHERE id=2"), {"ref": f"files/{private}"}
        )
    spec = tmp_path / "dept.json"
    spec.write_text(
        json.dumps(
            {
                "id": table,
                "title": "Department records",
                "detail": "biz_line.dept",
                "detail_fields": {"note": {"title": "note", "type": "text", "nullable": True}},
                "fields": {
                    "parent": {
                        "title": "parent",
                        "type": "number",
                        "nullable": True,
                        "widget": "tree",
                    },
                    "related": {
                        "title": "related",
                        "type": "number",
                        "nullable": True,
                        "widget": "lookup:biz_dept.title",
                    },
                    "attachment": {
                        "title": "attachment",
                        "type": "text",
                        "nullable": True,
                        "widget": "attachment",
                    },
                    "department_id": {
                        "title": "department",
                        "type": "number",
                        "nullable": False,
                    },
                    "title": {"title": "title", "type": "text", "nullable": False},
                },
                "data_scope": "department_tree",
                "owner_field": "department_id",
            }
        )
    )
    app.state.resources.update(await load(db, spec.parent))
    for username, expected in (("dept-root", 2), ("dept-child", 1)):
        token = (
            await admin.post(
                "/api/auth/login",
                json={"username": username, "password": PASSWORD},
            )
        ).json()["data"]["access_token"]
        headers = {"Authorization": "Bearer " + token}
        rows = (await admin.get("/api/business/biz_dept", headers=headers)).json()["data"]
        assert rows["size"] == expected
        assert (
            await admin.post(
                "/api/assistant/query",
                headers=headers,
                json={"source": "biz_dept", "fields": ["title"]},
            )
        ).json()["data"]["total"] == expected
    token = (
        await admin.post(
            "/api/auth/login",
            json={"username": "dept-child", "password": PASSWORD},
        )
    ).json()["data"]["access_token"]
    headers = {"Authorization": "Bearer " + token}
    assert (
        await admin.put("/api/business/biz_dept/1", headers=headers, json={"title": "denied"})
    ).status_code == 404
    assert (
        await admin.post(
            "/api/business/biz_dept",
            headers=headers,
            json={"department_id": root, "title": "denied"},
        )
    ).status_code == 404

    path = "/api/business/biz_dept"
    for field in ("related", "parent"):
        options = (await admin.get(path + "/options/" + field, headers=headers)).json()["data"]
        assert options["list"] == [["2", "child"]]
        assert (
            await admin.post(path, headers=headers, json={field: 1, "details": []})
        ).status_code == 400
    assert (await admin.get(path + "/1/details", headers=headers)).status_code == 404
    assert (await admin.get(path + "/2/details", headers=headers)).json()["data"]["list"][0][
        "note"
    ] == "child"
    query = {
        "source": table,
        "joins": [{"source": "biz_dept_details", "left": "id", "right": "biz_dept_details.dept"}],
        "fields": ["title", "biz_dept_details.note"],
    }
    assert (await admin.post("/api/assistant/query", headers=headers, json=query)).json()["data"][
        "rows"
    ] == [{"title": "child", "biz_dept_details.note": "child"}]
    assert (await admin.get(f"/api/files/{private}", headers=headers)).status_code == 404
    assert (
        await admin.get(path + "/2/attachment/attachment", headers=headers)
    ).content == b"protected"
    assert (await admin.get(path + "/1/attachment/attachment", headers=headers)).status_code == 404
    assert (
        await admin.post(
            path, headers=headers, json={"attachment": f"files/{private}", "details": []}
        )
    ).status_code == 400
    assert (
        await admin.put(
            f"/api/catalog/departments/{child}",
            headers=headers,
            json={"name": "new", "code": "child"},
        )
    ).status_code == 403
