import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from anyio import CapacityLimiter, to_thread
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, Request, Response, params
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, func, select

from .db import Database, Session
from .http import Problem, Result, errors
from .models import Grant, LoginSession, User

router = APIRouter(prefix="/auth", tags=["Authentication"], responses=errors(401))
hasher = PasswordHasher()
password_workers = CapacityLimiter(4)
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    password: SecretStr = Field(min_length=1, max_length=256)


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
    return Problem(401, 40101, "Authentication required", {"WWW-Authenticate": "Bearer"})


async def current_user(session: Session, bearer: Bearer) -> User:
    if not bearer:
        raise unauthorized()
    user = await session.scalar(
        select(User)
        .join(LoginSession)
        .where(
            LoginSession.digest == digest(bearer.credentials), LoginSession.expires_at > func.now()
        )
    )
    if not user:
        raise unauthorized()
    return user


Current = Annotated[User, Depends(current_user, scope="function")]


def require(permission: str) -> params.Depends:
    async def check(user: Current, session: Session) -> None:
        if not await session.get(Grant, (user.role, permission)):
            raise Problem(403, 40301, "Permission denied")

    return params.Depends(check, scope="function")


@router.post("/login")
async def login(
    body: Credentials, request: Request, response: Response, session: Session
) -> Result[Token]:
    db: Database = request.app.state.db
    user = await session.scalar(select(User).where(User.username == body.username))
    # Unknown accounts take the same password verification path.
    encoded = user.password_hash if user else request.app.state.dummy_hash
    try:
        await to_thread.run_sync(
            hasher.verify, encoded, body.password.get_secret_value(), limiter=password_workers
        )
    except VerifyMismatchError:
        raise Problem(401, 40102, "Invalid credentials", {"WWW-Authenticate": "Bearer"}) from None
    if not user:
        raise unauthorized()
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(hours=db.settings.session_hours)
    await session.execute(
        delete(LoginSession).where(
            LoginSession.user_id == user.id, LoginSession.expires_at <= func.now()
        )
    )
    session.add(LoginSession(digest=digest(token), user_id=user.id, expires_at=expires))
    response.headers["Cache-Control"] = "no-store"
    return Result(data=Token(access_token=token, expires_at=expires))


@router.get("/me")
async def me(user: Current, session: Session) -> Result[Profile]:
    permissions = await session.scalars(
        select(Grant.permission).where(Grant.role == user.role).order_by(Grant.permission)
    )
    return Result(
        data=Profile(username=user.username, role=user.role, permissions=list(permissions))
    )


@router.post("/logout")
async def logout(bearer: Bearer, session: Session) -> Result[None]:
    if not bearer:
        raise unauthorized()
    await session.execute(
        delete(LoginSession).where(LoginSession.digest == digest(bearer.credentials))
    )
    return Result(data=None)
