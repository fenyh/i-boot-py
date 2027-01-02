from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from iboot.core.database import Base


class Role(Base):
    __tablename__ = "roles"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)


class Grant(Base):
    __tablename__ = "role_permissions"

    role: Mapped[str] = mapped_column(
        ForeignKey("roles.name", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(80), primary_key=True)


class Membership(Base):
    __tablename__ = "memberships"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(ForeignKey("roles.name"), primary_key=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str]
    suspended_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enabled: Mapped[bool] = mapped_column(server_default="true")
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("catalog.id", name="fk_department")
    )
    post_id: Mapped[int | None] = mapped_column(ForeignKey("catalog.id", name="fk_post"))
    role: Mapped[str] = mapped_column(ForeignKey("roles.name"))


class LoginSession(Base):
    __tablename__ = "login_sessions"
    __table_args__ = (UniqueConstraint("id", name="uq_session_id"),)

    id: Mapped[int] = mapped_column(Identity())
    ip: Mapped[str | None]
    agent: Mapped[str | None]
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Catalog(Base):
    __tablename__ = "catalog"
    __table_args__ = (UniqueConstraint("kind", "code", name="uq_catalog_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))
    code: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(120))
    value: Mapped[str]
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("catalog.id"))
    enabled: Mapped[bool]
    position: Mapped[int]


class Audit(Base):
    __tablename__ = "audit"
    __table_args__ = (Index("ix_audit_login", "username", "ip", "created"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    username: Mapped[str]
    action: Mapped[str]
    status: Mapped[int]
    ip: Mapped[str | None]
    agent: Mapped[str | None]
    duration_ms: Mapped[int | None]
    reason: Mapped[str | None]
    trace: Mapped[str] = mapped_column(index=True)


class Upload(Base):
    __tablename__ = "uploads"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    owner: Mapped[str]
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    size: Mapped[int]


class Job(Base):
    __tablename__ = "jobs"
    name: Mapped[str] = mapped_column(primary_key=True)
    cron: Mapped[str]
    description: Mapped[str]
    parameter: Mapped[str]
    enabled: Mapped[bool]


class Run(Base):
    __tablename__ = "job_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    started: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    success: Mapped[bool | None]
    finished: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(server_default="manual")
    result: Mapped[str]


class Rule(Base):
    __tablename__ = "rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    resource: Mapped[str] = mapped_column(unique=True)
    mode: Mapped[str]
    requests: Mapped[int]
    seconds: Mapped[int]
    enabled: Mapped[bool]


class Challenge(Base):
    __tablename__ = "challenges"
    key: Mapped[str] = mapped_column(primary_key=True)
    answer: Mapped[int]
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UploadSession(Base):
    __tablename__ = "upload_sessions"
    key: Mapped[str] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    size: Mapped[int]
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UploadPart(Base):
    __tablename__ = "upload_parts"
    key: Mapped[str] = mapped_column(
        ForeignKey("upload_sessions.key", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)
