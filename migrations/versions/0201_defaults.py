"""Seed built-in roles independently of account creation."""

from alembic import op

revision = "0201"
down_revision = "0200"

modules = (
    "users",
    "roles",
    "menus",
    "departments",
    "posts",
    "areas",
    "dictionaries",
    "entries",
    "parameters",
    "notices",
    "files",
    "sessions",
    "audit",
    "jobs",
    "rules",
    "assistant",
)


def upgrade() -> None:
    op.execute("INSERT INTO roles(name) VALUES ('admin'),('viewer') ON CONFLICT DO NOTHING")
    op.execute("""INSERT INTO role_permissions(role,permission)
        VALUES ('admin','product:read'),('admin','product:write'),('viewer','product:read')
        ON CONFLICT DO NOTHING""")
    for module in modules:
        for action in ("read", "write"):
            if module in ("audit", "assistant") and action == "write":
                continue
            op.execute(
                f"INSERT INTO role_permissions VALUES ('admin','{module}:{action}') ON CONFLICT DO NOTHING"
            )
    op.execute("""INSERT INTO jobs VALUES
        ('cleanup','0 * * * *','清理过期会话和验证码','',true),
        ('heartbeat','*/5 * * * *','服务心跳','ok',false)""")
    op.execute("""INSERT INTO catalog(kind,code,name,value,enabled,position) VALUES
      ('dictionaries','sys_status_code','状态','',true,0),
      ('dictionaries','sys_yes_no','是否','',true,1)""")
    op.execute("""INSERT INTO catalog(kind,code,name,value,enabled,position,parent_id)
      SELECT 'entries',code||':'||v,CASE WHEN v='1' THEN yes ELSE no END,v,true,0,id
      FROM catalog CROSS JOIN (VALUES ('0'),('1')) AS t(v)
      CROSS JOIN LATERAL (SELECT CASE code WHEN 'sys_yes_no' THEN '是' ELSE '启用' END AS yes,
      CASE code WHEN 'sys_yes_no' THEN '否' ELSE '停用' END AS no) AS labels
      WHERE kind='dictionaries'""")


def downgrade() -> None:
    # Keep accounts and baseline product permissions usable by 0.1.
    for module in modules:
        op.execute(
            f"DELETE FROM role_permissions WHERE role='admin' AND permission IN ('{module}:read','{module}:write')"
        )
    op.execute("DELETE FROM jobs WHERE name IN ('cleanup','heartbeat')")
    op.execute(
        "DELETE FROM catalog WHERE kind='entries' AND code IN ('sys_status_code:0','sys_status_code:1','sys_yes_no:0','sys_yes_no:1')"
    )
    op.execute(
        "DELETE FROM catalog WHERE kind='dictionaries' AND code IN ('sys_status_code','sys_yes_no')"
    )
