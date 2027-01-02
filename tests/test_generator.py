import argparse
import asyncio
import json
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
    readme = target / "README.md"
    readme.write_text("custom")
    export = tmp_path / "changes"
    project(target, True, export)
    assert (export / "README.md").is_file() and readme.read_text() == "custom"
    with pytest.raises(FileExistsError):
        project(target, True, export)
    with pytest.raises(SystemExit):
        project(target, False)
    db: Database = app.state.db
    name = "biz_t" + uuid4().hex[:24]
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
    settings.detail = child + ".quantity"
    async with db.sessions.begin() as conn:
        await conn.execute(text(f"ALTER TABLE {child} ADD COLUMN quantity integer"))
    with pytest.raises(SystemExit, match="foreign key"):
        await generate(settings, target, db)
    settings.detail = child + ".store"
    helper = tmp_path / "advisor"
    helper.write_text('#!/bin/sh\necho \'{"title":"image"}\'\n')
    helper.chmod(0o700)
    settings.ai = str(helper)
    settings.design = "-"
    await generate(settings, target, db)
    settings.ai = None
    settings.design = str(tmp_path / "design.html")
    await generate(settings, target, db)
    assert "__SPEC__" not in await asyncio.to_thread(Path(settings.design).read_text)
    for bad in ("parent=tree", "score=image", "title=range", "title=tree", "unknown=image"):
        settings.field.append(bad)
        with pytest.raises(SystemExit):
            await generate(settings, target, db)
        settings.field.pop()
    settings.design = False
    await generate(settings, target, db)
    with pytest.raises(SystemExit):
        await generate(settings, target, db)
    settings.design = "-"
    settings.field.append("owner=tree")
    settings.data_scope = "self"
    settings.owner_field = "missing"
    with pytest.raises(SystemExit):
        await generate(settings, target, db)
    settings.field.pop()
    settings.design = False
    async with db.sessions.begin() as session:
        await session.execute(text(f"ALTER TABLE {child} ADD COLUMN internal_note text"))
        await session.execute(text(f"ALTER TABLE {name} ADD COLUMN private_note text"))
        await session.execute(text(f"ALTER TABLE {name} ADD COLUMN api_token text"))
    descriptors = tmp_path / "isolated"
    descriptors.mkdir()
    (target / "iboot/business" / f"{name}.json").rename(descriptors / f"{name}.json")
    app.state.resources = await load(db, descriptors)
    assert "internal_note" not in app.state.resources[name].detail_fields
    url = "/api/business/" + name
    assert (await admin.get(url)).status_code == 403
    async with db.sessions.begin() as session:
        session.add_all(
            Grant(role="admin", permission=f"{name}:{action}")
            for action in ("read", "write", "delete")
        )
    spec = (await admin.get("/api/console")).json()["data"]["business"][0]
    assert "options" not in spec["fields"]["ref"]
    assert (await admin.get(url + "/options/ref")).status_code == 404
    (descriptors / "lookup.json").write_text(
        json.dumps(
            {
                "id": lookup,
                "title": "Groups",
                "fields": {"title": {"title": "title", "type": "text", "nullable": True}},
            }
        )
    )
    app.state.resources = await load(db, descriptors)
    assert (await admin.get(url + "/options/ref")).status_code == 403
    async with db.sessions.begin() as session:
        session.add(Grant(role="admin", permission=lookup + ":read"))
    assert (await admin.get(url + "/options/ref")).json()["data"]["list"] == [["1", "HQ"]]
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
    assert "api_token" not in rows[0]
    assert "api_token" not in spec["fields"]
    for invalid in (
        {},
        {"private_note": "hidden"},
        {**body, "score": "oops"},
        {**body, "details": [{"id": "-1"}]},
    ):
        assert (await admin.put(path, json=invalid)).status_code == 400
    assert (await admin.put(url + "/-1", json=body)).status_code == 404
    assert rows[0]["details"] == 1
    details = (await admin.get(path + "/details")).json()["data"]["list"]
    assert details[0]["description"] == "first"
    assert spec["fields"]["details"]["columns"]["description"]["type"] == "text"
    query = {
        "source": name,
        "joins": [{"source": name + "_details", "left": "id", "right": name + "_details.store"}],
        "fields": ["title", name + "_details.description"],
    }
    data = (await admin.post("/api/assistant/query", json=query)).json()["data"]
    assert data["rows"] == [{"title": "Store", name + "_details.description": "first"}]
    assert (await admin.put(path, json={**body, "details": [{"other": 1}]})).status_code == 400
    assert (await admin.get(url, params={"scoreEnd": "10"})).json()["data"]["size"] == 0
    assert (await admin.put(path, json={**body, "parent": key})).status_code == 409
    assert (await admin.put(path, json={**body, "details": details})).is_success
    assert (await admin.put(path, json={**body, "details": []})).is_success

    owner_name = "biz_o" + uuid4().hex
    async with db.sessions.begin() as conn:
        await conn.execute(
            text(f"CREATE TABLE {owner_name}(id bigint PRIMARY KEY,owner bigint,title text)")
        )
    owner_spec = tmp_path / "owned"
    owner_spec.mkdir()
    (owner_spec / f"{owner_name}.json").write_text(
        json.dumps(
            {
                "id": owner_name,
                "title": "Owned",
                "fields": {
                    "owner": {"title": "owner", "type": "number", "nullable": False},
                    "title": {"title": "title", "type": "text", "nullable": False},
                },
                "data_scope": "self",
                "owner_field": "owner",
            }
        )
    )
    app.state.resources.update(await load(db, owner_spec))
    async with db.sessions.begin() as session:
        session.add_all(
            Grant(role="admin", permission=f"{owner_name}:{action}")
            for action in ("read", "write", "delete")
        )
    owned_url = "/api/business/" + owner_name
    created = await admin.post(owned_url, json={"title": "mine"})
    assert created.is_success
    assert (await admin.get(owned_url)).json()["data"]["size"] == 1
    owner_id = (await admin.get("/api/users?name=test_admin")).json()["data"]["list"][0]["id"]
    async with db.sessions.begin() as session:
        await session.execute(
            text(f"INSERT INTO {owner_name}(id,owner,title) VALUES (:id,:owner,'other')"),
            {"id": 9001, "owner": owner_id + 1},
        )
    assert (await admin.get(owned_url)).json()["data"]["size"] == 1
    assert (await admin.put(owned_url + "/9001", json={"title": "nope"})).status_code == 404
    assert (await admin.delete(owned_url + "/9001")).status_code == 404
    assistant = await admin.post(
        "/api/assistant/query", json={"source": owner_name, "fields": ["title"]}
    )
    assert assistant.json()["data"]["rows"] == [{"title": "mine"}]
    resource = app.state.resources[owner_name]
    resource.predicate = lambda table, uid, dept: table.c.title != "mine"
    assert (await admin.get(owned_url)).json()["data"]["size"] == 0
    assert (await admin.delete(owned_url + "/" + created.json()["data"])).status_code == 404
    assistant = await admin.post(
        "/api/assistant/query", json={"source": owner_name, "fields": ["title"]}
    )
    assert assistant.json()["data"]["rows"] == []
    assert (await admin.delete(path)).is_success


def test_scaffold_profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from iboot.generate import main

    target = tmp_path / "api"
    monkeypatch.setattr(
        "sys.argv",
        [
            "generate",
            "init",
            str(target),
            "--type",
            "api",
            "--redis",
            "--modules",
            "order",
            "customer",
            "--no-example",
            "--no-admin-web",
        ],
    )
    main()
    assert "redis:7-alpine" in (target / "compose.yaml").read_text()
    assert (target / "iboot/extensions/order/__init__.py").is_file()
    config = (target / ".env.example").read_text().splitlines()
    assert {
        "IBOOT_API_ONLY=true",
        "IBOOT_ADMIN_WEB=false",
        "IBOOT_PRODUCTS=false",
        "IBOOT_REDIS_URL=redis://127.0.0.1:6379/0",
    } <= set(config)
    monkeypatch.setattr(
        "sys.argv", ["generate", "upgrade", str(target), "--export", str(tmp_path / "patch")]
    )
    main()
    assert (tmp_path / "patch/.env.example").is_file()
    assert (target / ".env.example").read_text().splitlines() == config
