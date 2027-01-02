from typing import Annotated

from anyio import CapacityLimiter, to_thread
from argon2 import PasswordHasher
from pydantic import Field, SecretStr

Username = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]
NewPassword = Annotated[SecretStr, Field(min_length=12, max_length=256)]
hasher = PasswordHasher()
password_workers = CapacityLimiter(4)


async def hash_password(password: str) -> str:
    return await to_thread.run_sync(hasher.hash, password, limiter=password_workers)
