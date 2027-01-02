from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IBOOT_", env_file=".env", extra="ignore")

    database_url: SecretStr
    session_hours: int = Field(8, ge=1, le=720)
    pool_size: int = Field(5, ge=1)
    max_overflow: int = Field(10, ge=0)
    pool_timeout: float = Field(10, gt=0)
    pool_recycle: int = Field(1800, gt=0)
    connect_timeout: float = Field(5, gt=0)
    command_timeout: float = Field(30, gt=0)
    redis_url: SecretStr | None = None
    job_timezone: str = "UTC"
    analysis_concurrency: int = Field(2, ge=1)
    analysis_timeout: int = Field(10, ge=1)
    login_attempts: int = Field(8, ge=1)
    scheduler: bool = False
    rules: bool = False
    ip_regions: Path | None = None
    login_key: Path | None = None
    captcha: bool = False
    upload: bool = False
    products: bool = True
    api_only: bool = False
    admin_web: bool = True
    assistant_url: str | None = None
    assistant_key: SecretStr | None = None
    search_url: str | None = None
    assistant_model: str = "default"


def hidden_permissions(settings: Settings) -> set[str]:
    features = {
        "assistant": settings.assistant_url,
        "rules": settings.rules,
        "files": settings.upload,
        "product": settings.products,
    }
    return {
        f"{name}:{action}"
        for name, enabled in features.items()
        if not enabled
        for action in ("read", "write", "delete")
    }
