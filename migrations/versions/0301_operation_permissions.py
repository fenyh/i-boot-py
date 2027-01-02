"""Add generated-business deletion permissions to existing administrators."""

import sqlalchemy as sa
from alembic import op

revision = "0301"
down_revision = "0300"


def upgrade() -> None:
    op.execute(
        sa.text("""
        INSERT INTO role_permissions(role, permission)
        SELECT DISTINCT role, split_part(permission, ':', 1) || :suffix
        FROM role_permissions
        WHERE role = 'admin'
          AND permission LIKE :write_pattern
          AND (
              permission LIKE :business_pattern
              OR split_part(permission, ':', 1) IN (
                  'product', 'menus', 'departments', 'posts', 'areas',
                  'dictionaries', 'entries', 'parameters', 'notices'
              )
          )
        ON CONFLICT DO NOTHING
    """).bindparams(
            suffix=":delete",
            write_pattern="%:write",
            business_pattern="biz_%:write",
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """DELETE FROM role_permissions
            WHERE role = 'admin'
              AND permission LIKE :pattern
              AND split_part(permission, ':', 1) IN (
                  'product', 'menus', 'departments', 'posts', 'areas',
                  'dictionaries', 'entries', 'parameters', 'notices'
              )
              OR role = 'admin' AND permission LIKE :business_pattern"""
        ).bindparams(pattern="%:delete", business_pattern="biz_%:delete")
    )
