"""Move upload content from bytea columns to the local filesystem."""

from iboot.core.config import Settings
import secrets
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0304"
down_revision = "0303"


def root() -> Path:
    value = Settings().upload_dir
    return value if value.is_absolute() else Path.cwd() / value


def store(data: bytes) -> str:
    relative = f"{secrets.token_hex(16)}.bin"
    target = root() / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(target)
    return relative


def upgrade() -> None:
    conn = op.get_bind()
    # Incomplete parts cannot be migrated to files; they expire within a day anyway.
    conn.execute(sa.text("DELETE FROM upload_sessions"))
    op.add_column("uploads", sa.Column("path", sa.String(255), nullable=True))
    for key in conn.scalars(sa.text("SELECT id FROM uploads ORDER BY id")):
        content = conn.scalar(sa.text("SELECT content FROM uploads WHERE id=:id"), {"id": key})
        conn.execute(
            sa.text("UPDATE uploads SET path = :path WHERE id = :id"),
            {"path": store(content), "id": key},
        )
    conn.execute(sa.text("ALTER TABLE uploads ALTER COLUMN path SET NOT NULL"))
    op.drop_column("uploads", "content")
    op.drop_column("upload_parts", "content")
    op.add_column("upload_parts", sa.Column("size", sa.Integer(), nullable=False))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM upload_sessions"))
    op.drop_column("upload_parts", "size")
    op.add_column("upload_parts", sa.Column("content", sa.LargeBinary(), nullable=False))
    op.add_column("uploads", sa.Column("content", sa.LargeBinary(), nullable=True))
    for key, path in conn.execute(sa.text("SELECT id, path FROM uploads")):
        conn.execute(
            sa.text("UPDATE uploads SET content=:data WHERE id=:id"),
            {"id": key, "data": (root() / path).read_bytes()},
        )
    op.alter_column("uploads", "content", nullable=False)
    op.drop_column("uploads", "path")
