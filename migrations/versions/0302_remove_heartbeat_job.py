"""Remove the synthetic heartbeat task; health endpoints own liveness."""

from alembic import op

revision = "0302"
down_revision = "0301"


def upgrade() -> None:
    op.execute("DELETE FROM jobs WHERE name = 'heartbeat'")


def downgrade() -> None:
    op.execute(
        """INSERT INTO jobs(name, cron, description, parameter, enabled)
        VALUES ('heartbeat', '*/5 * * * *', '服务心跳', 'ok', false)
        ON CONFLICT DO NOTHING"""
    )
