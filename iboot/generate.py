"""Generate checked-in CRUD descriptors and grants for existing business tables."""

import argparse
import asyncio
import json
import re
import shutil
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table

from .core.database import Database, Settings

root = Path(__file__).resolve().parents[1]


def project(target: Path, compare: bool) -> None:
    if not compare:
        target.mkdir(parents=True, exist_ok=True)
        if any(target.iterdir()):
            raise SystemExit("Destination must be empty")
    for relative in [
        "iboot",
        "migrations",
        "tests",
        "docs",
        "README.md",
        "CHANGELOG.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "uv.lock",
        "pyproject.toml",
        "alembic.ini",
        ".gitignore",
        ".env.example",
        ".python-version",
        "Dockerfile",
        "compose.yaml",
        ".dockerignore",
        ".github",
    ]:
        source = root / relative
        paths = list(source.rglob("*")) if source.is_dir() else [source]
        for path in paths:
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            dest = target / path.relative_to(root)
            if compare:
                if not dest.exists() or path.read_bytes() != dest.read_bytes():
                    print(path.relative_to(root))
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)


async def generate(args: argparse.Namespace, root: Path, db: Database) -> None:
    descriptors = root / "iboot" / "business"
    if not re.fullmatch("biz_[a-z][a-z0-9_]{0,40}", args.table):
        raise SystemExit("Expected biz_<name>")
    dest = descriptors / f"{args.table}.json"
    if dest.exists() and not args.design:
        raise SystemExit("Descriptor already exists")
    async with db.sessions() as session:
        conn = await session.connection()
        table = await conn.run_sync(lambda c: Table(args.table, MetaData(), autoload_with=c))
    await asyncio.to_thread(write_descriptor, table, args, root, dest)


def write_descriptor(table: Table, args: argparse.Namespace, root: Path, dest: Path) -> None:
    if list(table.primary_key.columns.keys()) != ["id"] or table.c.id.type.python_type is not int:
        raise SystemExit("Expected one integer primary key named id")
    fields = {}
    for column in table.columns:
        if column.name == "id":
            continue
        kind = {
            "str": "text",
            "int": "number",
            "Decimal": "number",
            "bool": "boolean",
            "date": "date",
            "datetime": "datetime-local",
        }.get(column.type.python_type.__name__)
        if not kind or not re.fullmatch("[a-z][a-z0-9_]*", column.name):
            raise SystemExit(f"Unsupported column: {column.name}")
        fields[column.name] = {
            "title": column.comment or column.name,
            "type": kind,
            "nullable": column.nullable,
        }
    for option in args.field:
        name, sep, value = option.partition("=")
        if (
            not sep
            or name not in fields
            or not re.fullmatch(
                r"(tree|range|image|attachment|dict:[\w.-]+|lookup:biz_\w+\.\w+)", value
            )
        ):
            raise SystemExit(f"Unexpected field option: {option}")
        fields[name]["widget"] = value
    if args.detail and not re.fullmatch(r"biz_[a-z0-9_]+\.[a-z][a-z0-9_]*", args.detail):
        raise SystemExit("Expected biz_detail.foreign_key")
    spec = {"id": args.table, "title": args.title, "fields": fields, "detail": args.detail}
    content = json.dumps(spec, indent=2, ensure_ascii=False) + "\n"
    if args.design:
        if args.design == "-":
            print(content)
            return
        template = (root / "iboot" / "design.html").read_text(encoding="utf-8")
        with open(args.design, "x", encoding="utf-8") as output:
            output.write(template.replace("__SPEC__", content.replace("<", r"\u003c")))
        return
    config = Config(str(root / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    revision = uuid4().hex[:12]
    migration = root / "migrations" / "versions" / f"{revision}_{args.table}.py"
    grants = f"""from alembic import op

revision = "{revision}"
down_revision = "{head}"


def upgrade() -> None:
    op.execute("INSERT INTO role_permissions VALUES ('admin','{args.table}:read'),('admin','{args.table}:write') ON CONFLICT DO NOTHING")


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission IN ('{args.table}:read','{args.table}:write')")
"""
    dest.parent.mkdir(exist_ok=True)
    with dest.open("x") as output:
        output.write(content)
    with migration.open("x") as output:
        output.write(grants)
    print(dest, migration)


async def run_generator(args: argparse.Namespace) -> None:
    db = Database(Settings())
    try:
        await generate(args, root, db)
    finally:
        await db.engine.dispose()


def main() -> None:
    cli = argparse.ArgumentParser()
    commands = cli.add_subparsers(required=True, dest="command")
    for command in ("init", "upgrade"):
        commands.add_parser(command).add_argument("target", type=Path)
    crud = commands.add_parser("crud")
    crud.add_argument("table")
    crud.add_argument("--title", required=True)
    crud.add_argument("--field", action="append", default=[])
    crud.add_argument("--detail")
    crud.add_argument("--design", nargs="?", const="-")
    args = cli.parse_args()
    if args.command == "crud":
        asyncio.run(run_generator(args))
    else:
        project(args.target, args.command == "upgrade")


if __name__ == "__main__":
    main()
