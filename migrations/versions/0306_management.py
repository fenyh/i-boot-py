"""Management profiles, navigation, audit and process metrics."""

import sqlalchemy as sa
from alembic import op

revision = "0306"
down_revision = "0305"


def upgrade() -> None:
    op.add_column(
        "roles", sa.Column("display_name", sa.String(80), nullable=False, server_default="")
    )
    op.add_column(
        "roles", sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true")
    )
    op.add_column("roles", sa.Column("position", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("roles", sa.Column("remark", sa.String(500), nullable=False, server_default=""))
    op.add_column("users", sa.Column("nickname", sa.String(80), nullable=False, server_default=""))
    op.add_column("users", sa.Column("phone", sa.String(32), nullable=False, server_default=""))
    op.add_column("users", sa.Column("email", sa.String(254), nullable=False, server_default=""))
    op.add_column("users", sa.Column("remark", sa.String(500), nullable=False, server_default=""))
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("last_login_ip", sa.String(64), nullable=True))
    op.add_column("catalog", sa.Column("remark", sa.String(500), nullable=False, server_default=""))
    op.add_column("catalog", sa.Column("leader", sa.String(80), nullable=False, server_default=""))
    op.add_column("catalog", sa.Column("phone", sa.String(32), nullable=False, server_default=""))
    op.add_column("catalog", sa.Column("email", sa.String(254), nullable=False, server_default=""))
    op.add_column(
        "catalog", sa.Column("category", sa.String(40), nullable=False, server_default="")
    )
    op.add_column("catalog", sa.Column("icon", sa.String(40), nullable=False, server_default=""))
    op.add_column(
        "catalog", sa.Column("component", sa.String(120), nullable=False, server_default="")
    )
    op.add_column(
        "catalog", sa.Column("external_url", sa.String(500), nullable=False, server_default="")
    )
    op.add_column(
        "catalog", sa.Column("visible", sa.Boolean(), nullable=False, server_default="true")
    )
    op.add_column(
        "catalog", sa.Column("permission", sa.String(80), nullable=False, server_default="")
    )
    op.add_column("audit", sa.Column("module", sa.String(80), nullable=False, server_default=""))
    op.add_column(
        "audit", sa.Column("operation", sa.String(120), nullable=False, server_default="")
    )
    op.execute("INSERT INTO role_permissions(role, permission) VALUES ('admin', 'metrics:read')")


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission = 'metrics:read'")
    op.drop_column("roles", "display_name")
    op.drop_column("roles", "enabled")
    op.drop_column("roles", "position")
    op.drop_column("roles", "remark")
    op.drop_column("users", "nickname")
    op.drop_column("users", "phone")
    op.drop_column("users", "email")
    op.drop_column("users", "remark")
    op.drop_column("users", "last_login_at")
    op.drop_column("users", "last_login_ip")
    op.drop_column("catalog", "remark")
    op.drop_column("catalog", "leader")
    op.drop_column("catalog", "phone")
    op.drop_column("catalog", "email")
    op.drop_column("catalog", "category")
    op.drop_column("catalog", "icon")
    op.drop_column("catalog", "component")
    op.drop_column("catalog", "external_url")
    op.drop_column("catalog", "visible")
    op.drop_column("catalog", "permission")
    op.drop_column("audit", "module")
    op.drop_column("audit", "operation")
