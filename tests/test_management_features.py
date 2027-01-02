from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from openpyxl import Workbook, load_workbook

from iboot.cli import import_areas, read_areas
from iboot.core.mail import MailSettings, send_mail
from tests.conftest import PASSWORD


def workbook(*rows: tuple[str, ...]) -> bytes:
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


async def test_products_excel(admin: AsyncClient) -> None:
    path = "/api/products"
    header = ("sku", "name", "price")
    good = ("S1", "苹果", "1.20")

    async def upload(data: bytes) -> int:
        return (await admin.post(path + "/import", files={"file": ("data.xlsx", data)})).status_code

    assert await upload(b"bad") == 400
    assert await upload(workbook(header, good, good)) == 409
    assert await upload(workbook(header, good, ("S2", "bad", "-1"))) == 400
    assert await upload(workbook(header, ("S2", "=1", "2"))) == 400
    assert (await admin.get(path)).json()["data"]["size"] == 0
    assert await upload(workbook(header, good)) == 200
    assert (await admin.post(path, json={"sku": "S2", "name": "=1+1", "price": "3.10"})).is_success
    data = (await admin.get(path + "/export?name=S2")).content
    assert list(load_workbook(BytesIO(data)).active.values) == [header]
    data = (await admin.get(path + "/export?name=1")).content
    sheet = load_workbook(BytesIO(data)).active
    assert list(sheet.values) == [header, ("S2", "=1+1", "3.10")]
    assert sheet["B2"].data_type == "s"


async def test_area_import(app: FastAPI, tmp_path: Path, admin: AsyncClient) -> None:
    csv = tmp_path / "areas.csv"
    csv.write_text("code,name,parent_code\n02,市,01\n01,省,\n")
    await import_areas(app.state.db, read_areas(csv))
    csv.write_text("code,name,parent_code\n01,省,\n02,市2,01\n")
    await import_areas(app.state.db, read_areas(csv))
    rows = (await admin.get("/api/app/areas")).json()["data"]
    assert len(rows) == 2 and rows[1]["parent_id"] == rows[0]["id"] and rows[1]["name"] == "市2"
    with pytest.raises(ValueError, match="Missing parent"):
        await import_areas(app.state.db, {"03": ("县", "unknown")})
    with pytest.raises(ValueError):
        await import_areas(app.state.db, {"03": ("县", "03")})


async def test_management(admin: AsyncClient) -> None:
    role = {
        "name": "ops",
        "display_name": "运维",
        "permissions": ["metrics:read"],
        "remark": "test",
    }
    assert (await admin.post("/api/roles", json=role)).is_success
    assert (await admin.get("/api/roles?name=运维")).json()["data"]["list"][0]["remark"] == "test"
    credentials = {"username": "ops1", "password": PASSWORD}
    assert (
        await admin.post("/api/users", json={**credentials, "nickname": "小李", "role": "ops"})
    ).is_success
    token = (await admin.post("/api/auth/login", json=credentials)).json()["data"]["access_token"]
    headers = {"Authorization": "Bearer " + token}
    account = (await admin.get("/api/users?name=小李")).json()["data"]["list"][0]
    assert account["last_login_ip"] and account["last_login_at"]
    assert (await admin.get("/api/metrics", headers=headers)).json()["data"][0]["requests"] > 0
    assert (await admin.post("/api/roles", json={**role, "enabled": False})).is_success
    assert (await admin.get("/api/metrics", headers=headers)).status_code == 403
    assert (
        "metrics" not in (await admin.get("/api/console", headers=headers)).json()["data"]["pages"]
    )
    assert (await admin.get("/api/products/export", headers=headers)).status_code == 403
    assert (
        await admin.post("/api/products/import", files={"file": b"x"}, headers=headers)
    ).status_code == 403
    audit = (await admin.get("/api/audit?name=save_role")).json()["data"]["list"]
    assert audit[0]["module"] == "Roles"
    item = {"code": "site", "name": "网站", "value": "demo"}
    assert (await admin.post("/api/catalog/parameters", json=item)).is_success
    assert (await admin.get("/api/catalog/parameters/by-code/site")).json()["data"] == "demo"
    assert (
        await admin.post("/api/catalog/menus", json={**item, "external_url": "javascript:void(0)"})
    ).status_code == 422
    assert (
        await admin.post(
            "/api/catalog/menus",
            json={**item, "external_url": "https://example.org", "visible": False},
        )
    ).is_success
    assert "site" not in (await admin.get("/api/console")).json()["data"]["pages"]


async def test_mail() -> None:
    config = MailSettings(mail_host="smtp.example.org", mail_from="a@example.org")
    with patch("iboot.core.mail.smtplib.SMTP_SSL") as smtp:
        await send_mail(
            config,
            "b@example.org",
            "通知",
            "ok",
            html="<b>ok</b>",
            attachments=(("demo.txt", b"abc"),),
        )
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        assert message.get_body().get_content().strip() == "<b>ok</b>"
        assert next(message.iter_attachments()).get_payload(decode=True) == b"abc"
