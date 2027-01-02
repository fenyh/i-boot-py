"""Allow roles to assign and hide visible menus independently from API permissions."""

import sqlalchemy as sa
from alembic import op

revision = "0303"
down_revision = "0302"


def upgrade() -> None:
    op.create_table(
        "role_menus",
        sa.Column("role", sa.String(length=40), nullable=False),
        sa.Column("menu_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["menu_id"], ["catalog.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["role"], ["roles.name"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("role", "menu_id"),
    )
    op.create_table(
        "role_menu_hidden",
        sa.Column("role", sa.String(length=40), nullable=False),
        sa.Column("menu_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["menu_id"], ["catalog.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["role"], ["roles.name"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("role", "menu_id"),
    )


def downgrade() -> None:
    op.drop_table("role_menu_hidden")
    op.drop_table("role_menus")
