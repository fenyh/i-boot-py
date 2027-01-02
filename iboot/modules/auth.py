import hashlib
import secrets
from base64 import b64encode
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from anyio import to_thread
from argon2.exceptions import VerifyMismatchError
from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, Request, Response, params
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import Select, case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result, errors
from iboot.core.security import Username, hasher, password_workers
from iboot.models import Challenge, Grant, LoginLimit, LoginSession, Membership, Role, User

router = APIRouter(prefix="/auth", tags=["Authentication"], responses=errors(401))
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class Credentials(BaseModel):
    username: Username
    challenge: str = ""
    answer: int | None = None
    password: SecretStr = Field(min_length=1, max_length=4096)


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime


class Profile(BaseModel):
    username: str
    role: str
    permissions: list[str]


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def unauthorized() -> Problem:
    return Problem(Error.AUTH_REQUIRED, "Authentication required", {"WWW-Authenticate": "Bearer"})


def active_roles(user: User) -> Select[tuple[str]]:
    additional = select(Membership.role).where(Membership.user_id == user.id)
    return select(Role.name).where(
        Role.enabled, (Role.name == user.role) | Role.name.in_(additional)
    )


def permissions(user: User) -> Select[tuple[str]]:
    return select(Grant.permission).where(Grant.role.in_(active_roles(user))).distinct()


active = User.enabled & (User.suspended_until.is_(None) | (User.suspended_until <= func.now()))


async def current_user(request: Request, session: Session, bearer: Bearer) -> User:
    if not bearer:
        raise unauthorized()
    user = await session.scalar(
        select(User)
        .join(LoginSession)
        .where(
            active,
            LoginSession.digest == digest(bearer.credentials),
            LoginSession.expires_at > func.now(),
        )
    )
    if not user:
        raise unauthorized()
    request.state.actor = user.username
    return user


Current = Annotated[User, Depends(current_user, scope="function")]


RESERVED = {
    "users:write",
    "users:create",
    "users:delete",
    "users:password",
    "users:status",
    "roles:write",
    "roles:grant",
    "menus:write",
    "menus:read",
    "rules:write",
}


async def check_permission(user: User, session: Session, permission: str) -> None:
    if permission in RESERVED and user.role != "admin":
        raise Problem(Error.FORBIDDEN, "Administrator required")
    if not await session.scalar(permissions(user).where(Grant.permission == permission)):
        raise Problem(Error.FORBIDDEN, "Permission denied")


def require(
    permission: str, *, source: tuple[str, Callable[[User], Select[Any]]] | None = None
) -> params.Depends:
    async def check(user: Current, session: Session) -> None:
        await check_permission(user, session, permission)

    if source:
        name, projection = source
        vars(check)["analytics"] = (name, permission, projection)
    return params.Depends(check, scope="function")


class Puzzle(BaseModel):
    key: str
    image: str | None = None
    question: str


@router.get("/captcha")
async def captcha(request: Request, session: Session) -> Result[Puzzle | None]:
    db: Database = request.app.state.db
    if not db.settings.captcha:
        return Result(data=None)
    key = secrets.token_hex(16)
    a, b = secrets.randbelow(50), secrets.randbelow(50)
    await session.execute(delete(Challenge).where(Challenge.expires <= func.now()))
    session.add(Challenge(key=key, answer=a + b, expires=datetime.now(UTC) + timedelta(minutes=2)))
    digits = (
        "abcdef",
        "bc",
        "abdeg",
        "abcdg",
        "bcfg",
        "acdfg",
        "acdefg",
        "abc",
        "abcdefg",
        "abcdfg",
    )
    paths = dict(
        zip(
            "abcdefg",
            ("M1 0h10", "M11 0v10", "M11 10v10", "M1 20h10", "M1 10v10", "M1 0v10", "M1 10h10"),
            strict=True,
        )
    )
    glyphs = []
    for i, ch in enumerate(f"{a}+{b}"):
        strokes = "M1 10h10M6 5v10" if ch == "+" else "".join(paths[k] for k in digits[int(ch)])
        glyphs.append(
            f'<path transform="translate({10 + i * 21} {7 + secrets.randbelow(5)}) rotate({secrets.randbelow(13) - 6})" d="{strokes}"/>'
        )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="125" height="40" stroke="#183262" stroke-width="2.4" fill="none"><rect width="125" height="40" fill="#edf3ff"/>'
        + "".join(glyphs)
        + "</svg>"
    )
    return Result(
        data=Puzzle(
            key=key,
            question="计算图中算式",
            image="data:image/svg+xml;base64," + b64encode(svg.encode()).decode(),
        )
    )


@router.get("/key")
async def public_key(request: Request) -> Result[str | None]:
    key = request.app.state.login_key
    return Result(data=key.public if key else None)


@router.post("/login")
async def login(body: Credentials, request: Request, response: Response) -> Result[Token]:
    db: Database = request.app.state.db
    request.state.actor = body.username
    ip = request.client.host if request.client else None
    limits = [
        (f"account:{ip}:{body.username}", db.settings.login_attempts),
        (f"ip:{ip}", db.settings.login_attempts * 20),
    ]
    async with db.sessions.begin() as session:
        expired = LoginLimit.expires <= func.now()
        until = func.now() + timedelta(minutes=5)
        for key_name, limit in limits:
            reserve = insert(LoginLimit).values(key=key_name, attempts=1, expires=until)
            reserved = await session.scalar(
                reserve.on_conflict_do_update(
                    index_elements=[LoginLimit.key],
                    set_={
                        "attempts": case((expired, 1), else_=LoginLimit.attempts + 1),
                        "expires": case((expired, until), else_=LoginLimit.expires),
                    },
                    where=expired | (LoginLimit.attempts < limit),
                ).returning(LoginLimit.key)
            )
            if not reserved:
                raise Problem(Error.RATE_LIMIT, "Please retry later")
    if db.settings.captcha:
        async with db.sessions.begin() as session:
            answer = await session.scalar(
                delete(Challenge)
                .where(Challenge.key == body.challenge, Challenge.expires > func.now())
                .returning(Challenge.answer)
            )
        if answer is None or answer != body.answer:
            raise Problem(Error.BAD_CHALLENGE, "Invalid challenge")

    async with db.sessions() as session:
        user = await session.scalar(select(User).where(User.username == body.username, active))

    # Never hold a connection while waiting for a password worker.
    password = body.password.get_secret_value()
    key = request.app.state.login_key
    if key:
        try:
            password = await to_thread.run_sync(key.open, password)
        except (ValueError, InvalidTag):
            raise unauthorized() from None
    if not 1 <= len(password) <= 256:
        raise unauthorized()
    encoded = user.password_hash if user else request.app.state.dummy_hash
    try:
        await to_thread.run_sync(hasher.verify, encoded, password, limiter=password_workers)
    except VerifyMismatchError:
        raise Problem(
            Error.BAD_CREDENTIALS, "Invalid credentials", {"WWW-Authenticate": "Bearer"}
        ) from None
    if not user:
        raise unauthorized()

    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(hours=db.settings.session_hours)
    async with db.sessions.begin() as session:
        current = await session.scalar(
            select(User)
            .where(User.id == user.id, active, User.password_hash == encoded)
            .with_for_update()
        )
        if not current:
            raise unauthorized()
        current.last_login_at = datetime.now(UTC)
        current.last_login_ip = ip
        await session.execute(
            delete(LoginSession).where(
                LoginSession.user_id == user.id, LoginSession.expires_at <= func.now()
            )
        )
        for key_name, _ in limits:
            await session.execute(
                update(LoginLimit)
                .where(LoginLimit.key == key_name, LoginLimit.attempts > 0)
                .values(attempts=LoginLimit.attempts - 1)
            )
        session.add(
            LoginSession(
                ip=ip,
                agent=request.headers.get("user-agent", "")[:256],
                digest=digest(token),
                user_id=user.id,
                expires_at=expires,
            )
        )
    response.headers["Cache-Control"] = "no-store"
    return Result(data=Token(access_token=token, expires_at=expires))


@router.get("/me")
async def me(user: Current, session: Session) -> Result[Profile]:
    granted = await session.scalars(permissions(user).order_by(Grant.permission))
    return Result(data=Profile(username=user.username, role=user.role, permissions=list(granted)))


@router.post("/logout")
async def logout(bearer: Bearer, session: Session, request: Request) -> Result[None]:
    if not bearer:
        raise unauthorized()
    uid = await session.scalar(
        delete(LoginSession)
        .where(LoginSession.digest == digest(bearer.credentials))
        .returning(LoginSession.user_id)
    )
    if uid:
        request.state.actor = await session.scalar(select(User.username).where(User.id == uid))
    return Result(data=None)
