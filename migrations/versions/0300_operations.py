"""Persist run lifecycle, session context and operation permissions."""
from alembic import op
import sqlalchemy as sa

revision = "0300"
down_revision = "0203"

actions = ("jobs:configure", "jobs:status", "jobs:run", "files:delete",
           "users:create", "users:delete", "users:password", "users:status",
           "roles:grant", "sessions:revoke", "login:read")

def upgrade() -> None:
    for table in ("audit", "login_sessions"):
        op.add_column(table, sa.Column("ip", sa.String()))
        op.add_column(table, sa.Column("agent", sa.String()))
    op.create_index("ix_audit_login","audit",["username","ip","created"])
    op.add_column("audit", sa.Column("duration_ms", sa.Integer()))
    op.add_column("audit", sa.Column("reason", sa.String()))
    op.add_column("job_runs", sa.Column("finished", sa.DateTime(timezone=True)))
    op.add_column("job_runs", sa.Column("trigger", sa.String(), nullable=False, server_default="manual"))
    op.execute("UPDATE job_runs SET trigger='unknown'")
    op.alter_column("job_runs", "success", nullable=True)
    for action in actions:
        op.execute(f"INSERT INTO role_permissions VALUES ('admin','{action}') ON CONFLICT DO NOTHING")

def downgrade() -> None:
    op.drop_index("ix_audit_login",table_name="audit")
    for action in actions:
        op.execute(f"DELETE FROM role_permissions WHERE permission='{action}'")
    op.execute("UPDATE job_runs SET success=false WHERE success IS NULL")
    op.alter_column("job_runs", "success", nullable=False)
    for column in ("trigger","finished"):
        op.drop_column("job_runs",column)
    for column in ("duration_ms","reason"):
        op.drop_column("audit", column)
    for table in ("audit","login_sessions"):
        for column in ("agent","ip"):
            op.drop_column(table,column)
