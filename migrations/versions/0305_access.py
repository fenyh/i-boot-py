"""Keep file ownership stable and throttle login attempts independently of audit."""

import sqlalchemy as sa
from alembic import op

revision = "0305"
down_revision = "0304"


def upgrade() -> None:
    op.add_column(
        "uploads",
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.add_column(
        "uploads", sa.Column("shared", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "upload_sessions",
        sa.Column("shared", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "upload_sessions", sa.Column("version", sa.Integer(), nullable=False, server_default="0")
    )
    op.create_table(
        "login_limits",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("login_limits")
    op.drop_column("upload_sessions", "version")
    op.drop_column("upload_sessions", "shared")
    op.drop_column("uploads", "shared")
    op.drop_column("uploads", "owner_id")
