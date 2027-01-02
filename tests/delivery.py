"""Exercise the released CLI and generated app against an empty disposable database."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile


def verify(root: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("IBOOT_") and k != "PYTHONPATH"}
    env.update(
        IBOOT_DATABASE_URL=os.environ["IBOOT_DELIVERY_DATABASE_URL"], IBOOT_NEW_PASSWORD=uuid4().hex
    )
    project = root / "shop"
    source = root / "source"

    def run(*args: str, cwd: Path = project) -> None:
        subprocess.run([sys.executable, *args], env=env, cwd=cwd, check=True)

    run("-m", "iboot.generate", "release", str(root / "dist"), cwd=Path.cwd())
    with ZipFile(next((root / "dist").glob("*.zip"))) as bundle:
        bundle.extractall(source)
    run(
        "-m",
        "iboot.generate",
        "init",
        str(project),
        "--modules",
        "orders",
        "--no-example",
        cwd=source,
    )
    (project / ".env").write_bytes((project / ".env.example").read_bytes())
    run("-m", "alembic", "upgrade", "head")
    run(
        "-c",
        """import asyncio
from sqlalchemy import text
from iboot.core.database import Database,Settings
async def create():
    db=Database(Settings())
    async with db.engine.begin() as conn:
        await conn.execute(text("CREATE TABLE biz_orders (id bigint PRIMARY KEY, title text NOT NULL)"))
    await db.engine.dispose()
asyncio.run(create())""",
    )
    run("-m", "iboot.generate", "crud", "biz_orders", "--title", "订单")
    run("-m", "alembic", "upgrade", "head")
    run("-m", "iboot.cli", "delivery", "--role", "admin")
    (project / "iboot/extensions/order_rules").mkdir()
    (project / "iboot/extensions/order_rules/policy.py").write_text("""
async def normalize(session, user, key, values):
    values["title"]=values["title"].upper()

def visible(table,user_id,department_id):
    return table.c.title!='DRAFT'
""")
    (
        project / "iboot/extensions/order_rules/__init__.py"
    ).write_text("""from fastapi import APIRouter
from .policy import normalize,visible
router=APIRouter()
before_save={"biz_orders": normalize}
predicates={"biz_orders": visible}
""")
    run(
        "-c",
        """import os
from fastapi.testclient import TestClient
from iboot.main import create_app
with TestClient(create_app()) as client:
    assert client.get('/health/ready').is_success
    assert client.get('/admin/').is_success
    assert client.get('/api/products').status_code==404
    res=client.post('/api/auth/login',json=dict(username='delivery',password=os.environ['IBOOT_NEW_PASSWORD']))
    client.headers['Authorization']='Bearer '+res.json()['data']['access_token']
    path='/api/business/biz_orders'
    for title in ['order','draft']:
        assert client.post(path,json={'title':title}).is_success
    rows=client.get(path).json()['data']['list']
    assert [r['title'] for r in rows]==['ORDER']
    book=client.get(path+'/export')
    assert client.post(path+'/import',files={'file':book.content}).json()['data']==1
    assert client.get(path).json()['data']['size']==2
    assert client.delete(path+'/'+rows[0]['id']).is_success
""",
    )


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        verify(Path(folder))
