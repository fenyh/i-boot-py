"""Generate checked-in CRUD descriptors and grants for existing business tables."""

import argparse
import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table

from . import __version__
from .core.database import Database, Settings

root = Path(__file__).resolve().parents[1]


def project(target: Path, compare: bool, export: Path | None = None) -> None:
    if export:
        export.mkdir(parents=True, exist_ok=False)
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
            if {"business", "extensions"} & set(path.relative_to(root).parts):
                continue
            dest = target / path.relative_to(root)
            if compare:
                if "versions" in path.parts and dest.exists():
                    continue
                if not dest.exists() or path.read_bytes() != dest.read_bytes():
                    print(path.relative_to(root))
                    if export:
                        candidate = export / path.relative_to(root)
                        candidate.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(path, candidate)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)


def merge_business(target: Path) -> None:
    scripts = ScriptDirectory.from_config(Config(str(target / "alembic.ini")))
    heads = sorted(scripts.get_heads())
    if len(heads) < 2:
        return
    if len(heads) != 2:
        raise SystemExit(f"Review unrelated migration heads: {heads}")
    framework = [h for h in heads if len(h) == 4 and h.isdecimal()]
    if len(framework) != 1:
        raise SystemExit(f"Review unrelated migration heads: {heads}")
    other = next(h for h in heads if h != framework[0])
    ancestors = {r.revision for r in scripts.iterate_revisions(framework[0], "base")}
    if not any(
        r.revision in ancestors and len(r.revision) == 4
        for r in scripts.iterate_revisions(other, "base")
    ):
        raise SystemExit("Unknown migration branch")
    revision = uuid4().hex[:12]
    path = target / "migrations" / "versions" / f"{revision}_merge_framework.py"
    with path.open("x") as out:
        out.write(f"""revision = "{revision}"
down_revision = {tuple(heads)!r}


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
""")
    print(path)


def release(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as directory:
        project(Path(directory), False)
        archive = Path(
            shutil.make_archive(str(target / f"i-boot-py-{__version__}"), "zip", directory)
        )
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (target / "SHA256SUMS").write_text(f"{digest}  {archive.name}\n")


async def generate(args: argparse.Namespace, root: Path, db: Database) -> None:
    descriptors = root / "iboot" / "business"
    if not re.fullmatch("biz_[a-z][a-z0-9_]{0,40}", args.table):
        raise SystemExit("Expected biz_<name>")
    dest = descriptors / f"{args.table}.json"
    if dest.exists() and not args.design:
        raise SystemExit("Descriptor already exists")
    async with db.sessions() as session:
        conn = await session.connection()
        tables = {args.table}
        if args.detail:
            tables.add(args.detail.split(".")[0])
        for option in args.field:
            if "=lookup:" in option:
                tables.add(option.split("=lookup:")[1].split(".")[0])
        metadata = MetaData()
        await conn.run_sync(lambda c: metadata.reflect(c, only=sorted(tables)))
        table = metadata.tables[args.table]
    await asyncio.to_thread(write_descriptor, table, args, root, dest)


def describe(table: Table, foreign: str = "") -> dict[str, dict[str, Any]]:
    if list(table.primary_key.columns.keys()) != ["id"] or table.c.id.type.python_type is not int:
        raise SystemExit("Expected one integer primary key named id")
    fields = {}
    for column in table.columns:
        if column.name in {"id", foreign}:
            continue
        if re.search("password|passwd|psd|secret|token|private_?key|api_?key", column.name, re.I):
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
    return fields


def write_descriptor(table: Table, args: argparse.Namespace, root: Path, dest: Path) -> None:
    fields = describe(table)
    detail_fields = {}
    if args.detail:
        child, _, foreign = args.detail.partition(".")
        if (
            not re.fullmatch(r"biz_[a-z0-9_]+", child)
            or child == args.table
            or not foreign
            or child not in table.metadata.tables
        ):
            raise SystemExit("Expected biz_detail.foreign_key")
        detail = table.metadata.tables[child]
        if (
            foreign == "id"
            or foreign not in detail.c
            or detail.c[foreign].type.python_type is not int
        ):
            raise SystemExit("Expected integer foreign key")
        if not detail.c[foreign].references(table.c.id):
            if detail.c[foreign].foreign_keys or not getattr(args, "logical_detail", False):
                raise SystemExit(
                    f"Expected foreign key to {table.name}.id; use --logical-detail only for unconstrained keys"
                )
        detail_fields = describe(detail, foreign)
    options = list(args.field)
    if getattr(args, "ai", None):
        if not args.design:
            raise SystemExit("--ai requires --design")
        response = subprocess.run(
            [args.ai],
            input=json.dumps(
                {
                    "table": args.table,
                    "fields": fields,
                    "task": "Return JSON mapping columns to tree, range, image, attachment, dict:code or lookup:biz_table.label",
                }
            ),
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        suggestions = json.loads(response.stdout)
        options.extend(f"{k}={v}" for k, v in suggestions.items())
    for option in options:
        name, sep, value = option.partition("=")
        if (
            not sep
            or name not in fields
            or not re.fullmatch(
                r"(tree|range|image|attachment|dict:[\w.-]+|lookup:biz_\w+\.\w+)", value
            )
        ):
            raise SystemExit(f"Unexpected field option: {option}")
        field = fields[name]
        if "widget" in field or (
            value == "tree"
            and (not field["nullable"] or any(f.get("widget") == "tree" for f in fields.values()))
        ):
            raise SystemExit(f"Invalid or duplicate binding: {name}")
        if value.startswith(("tree", "lookup:")) and table.c[name].type.python_type is not int:
            raise SystemExit("Relations require integer keys")
        if value in {"image", "attachment"} and field["type"] != "text":
            raise SystemExit("Upload references require text")
        if value == "range" and field["type"] not in {"number", "date", "datetime-local"}:
            raise SystemExit("Range requires a number or date")
        if value.startswith("lookup:"):
            target, label = value[7:].split(".")
            other = table.metadata.tables.get(target)
            if (
                other is None
                or "id" not in other.c
                or re.search("password|passwd|psd|secret|token|private_?key|api_?key", label, re.I)
                or label not in other.c
                or other.c[label].type.python_type is not str
            ):
                raise SystemExit("Unknown lookup or non-text label")
        field["widget"] = value
    if args.detail and not re.fullmatch(r"biz_[a-z0-9_]+\.[a-z][a-z0-9_]*", args.detail):
        raise SystemExit("Expected biz_detail.foreign_key")
    spec = {
        "id": args.table,
        "title": args.title,
        "fields": fields,
        "detail": args.detail,
        "detail_fields": detail_fields,
        "logical_detail": bool(args.detail and not detail.c[foreign].foreign_keys),
    }
    if (scope := getattr(args, "data_scope", "all")) != "all":
        owner = getattr(args, "owner_field", None)
        if owner not in fields or table.c[owner].type.python_type is not int:
            raise SystemExit("Expected an exposed integer owner field")
        spec["data_scope"] = scope
        spec["owner_field"] = owner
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
    op.execute("INSERT INTO role_permissions VALUES ('admin','{args.table}:read'),('admin','{args.table}:write'),('admin','{args.table}:delete') ON CONFLICT DO NOTHING")


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission IN ('{args.table}:read','{args.table}:write','{args.table}:delete')")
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
        parser = commands.add_parser(command)
        parser.add_argument("target", type=Path, nargs="?" if command == "init" else None)
        if command == "init":
            parser.add_argument("--modules", nargs="+", default=[])
            parser.add_argument("--type", choices=["admin", "api"], default="admin")
            parser.add_argument("--no-admin-web", action="store_true")
            parser.add_argument("--no-example", action="store_true")
            parser.add_argument("--redis", action="store_true")
        if command == "upgrade":
            parser.add_argument("--export", type=Path)
    commands.add_parser("merge").add_argument("target", type=Path)
    commands.add_parser("release").add_argument("target", type=Path)
    crud = commands.add_parser("crud")
    crud.add_argument("table")
    crud.add_argument("--title", required=True)
    crud.add_argument("--field", action="append", default=[])
    crud.add_argument("--detail")
    crud.add_argument("--logical-detail", action="store_true")
    crud.add_argument(
        "--data-scope",
        choices=["all", "self", "department", "department_tree"],
        default="all",
    )
    crud.add_argument("--owner-field")
    crud.add_argument("--ai")
    crud.add_argument("--design", nargs="?", const="-")
    args = cli.parse_args()
    if args.command == "release":
        release(args.target)
        return
    if args.command == "merge":
        merge_business(args.target)
        return
    if args.command == "crud":
        asyncio.run(run_generator(args))
    else:
        if args.target is None:
            args.target = Path(input("Project directory: ").strip())
            args.type = "api" if input("Profile [admin/api]: ").strip() == "api" else "admin"
            args.redis = input("Enable Redis [y/N]: ").strip().lower() == "y"
        project(args.target, args.command == "upgrade", getattr(args, "export", None))
        if args.command == "init":
            for name in args.modules:
                if not re.fullmatch("[a-z][a-z0-9_]*", name):
                    raise SystemExit("Invalid module name")
                module = args.target / "iboot" / "extensions" / name
                module.mkdir(parents=True)
                (module / "__init__.py").write_text(
                    f'from fastapi import APIRouter\n\nrouter = APIRouter(prefix="/{name}")\n'
                )
            config = args.target / ".env.example"
            sample = config.read_text()
            for name, enabled in {
                "API_ONLY": args.type == "api",
                "ADMIN_WEB": not args.no_admin_web,
                "PRODUCTS": not args.no_example,
            }.items():
                sample = re.sub(
                    rf"^(?:# )?IBOOT_{name}=.*$",
                    f"IBOOT_{name}={str(enabled).lower()}",
                    sample,
                    flags=re.MULTILINE,
                )
            if args.redis:
                compose = args.target / "compose.yaml"
                compose.write_text(
                    compose.read_text().replace(
                        "\nvolumes:",
                        """
  redis:
    image: redis:7-alpine
    ports: ["127.0.0.1:6379:6379"]
volumes:""",
                    )
                )
                sample = sample.replace(
                    "# IBOOT_REDIS_URL=redis://127.0.0.1:6379/0",
                    "IBOOT_REDIS_URL=redis://127.0.0.1:6379/0",
                )
            config.write_text(sample)


if __name__ == "__main__":
    main()
