import argparse
import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from iboot.core.database import Database
from iboot.generate import generate, project
from iboot.models import Grant
from iboot.modules.business import load


async def test_generated_resource(tmp_path: Path, app: FastAPI, admin: AsyncClient) -> None:
    target = tmp_path / "demo"
    project(target, False)
    assert (target / "iboot/static/index.html").is_file()
    assert not (target / ".env").exists()
    project(target, True)
    with pytest.raises(SystemExit):
        project(target, False)
    db: Database = app.state.db
    name = "biz_t" + uuid4().hex
    child = name + "_line"
    lookup = name + "_ref"
    settings = argparse.Namespace(
        table=name,
        title="Stores",
        detail=child + ".store",
        design=False,
        field=[
            "parent=tree",
            "score=range",
            "status=dict:sys_status_code",
            f"ref=lookup:{lookup}.title",
        ],
    )
    async with db.sessions.begin() as conn:
        await conn.execute(text(f"CREATE TABLE {lookup}(id bigint PRIMARY KEY,title text)"))
        await conn.execute(text(f"INSERT INTO {lookup} VALUES (1,'HQ')"))
        await conn.execute(
            text(
                f"CREATE TABLE {name}(id bigint PRIMARY KEY,title text NOT NULL,parent bigint REFERENCES {name},score numeric,status text,ref bigint REFERENCES {lookup})"
            )
        )
        await conn.execute(
            text(
                f"CREATE TABLE {child}(id bigint PRIMARY KEY,store bigint REFERENCES {name},description text)"
            )
        )
    settings.design = str(tmp_path / "design.html")
    await generate(settings, target, db)
    assert "__SPEC__" not in await asyncio.to_thread(Path(settings.design).read_text)
    settings.design = False
    await generate(settings, target, db)
    with pytest.raises(SystemExit):
        await generate(settings, target, db)
    async with db.sessions.begin() as session:
        await session.execute(text(f"ALTER TABLE {name} ADD COLUMN private_note text"))
    app.state.resources = await load(db, target / "iboot/business")
    url = "/api/business/" + name
    assert (await admin.get(url)).status_code == 403
    async with db.sessions.begin() as session:
        session.add_all(
            Grant(role="admin", permission=f"{name}:{action}") for action in ("read", "write")
        )
    spec = (await admin.get("/api/console")).json()["data"]["business"][0]
    assert spec["fields"]["ref"]["options"] == [["1", "HQ"]]
    body = {
        "title": "Store",
        "score": "12.34",
        "status": "1",
        "ref": "1",
        "parent": None,
        "details": [{"description": "first"}],
    }
    key = (await admin.post(url, json=body)).json()["data"]
    path = f"{url}/{key}"
    rows = (await admin.get(url, params={"name": "Sto", "status": "1", "scoreStart": "10"})).json()[
        "data"
    ]["list"]
    assert rows[0]["id"] == key
    assert "private_note" not in rows[0]
    for invalid in (
        {},
        {"private_note": "hidden"},
        {**body, "score": "oops"},
        {**body, "details": [{"id": "-1"}]},
    ):
        assert (await admin.put(path, json=invalid)).status_code == 400
    assert (await admin.put(url + "/-1", json=body)).status_code == 404
    details = rows[0]["details"]
    assert details[0]["description"] == "first"
    assert (await admin.get(url, params={"scoreEnd": "10"})).json()["data"]["size"] == 0
    assert (await admin.put(path, json={**body, "parent": key})).status_code == 409
    assert (await admin.put(path, json={**body, "details": details})).is_success
    assert (await admin.put(path, json={**body, "details": []})).is_success
    assert (await admin.delete(path)).is_success
