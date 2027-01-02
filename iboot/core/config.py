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
    upload_dir: Path = Path("uploads")
    products: bool = True
    api_only: bool = False
    admin_web: bool = True
    assistant_url: str | None = None
    assistant_key: SecretStr | None = None
    search_url: str | None = None
    assistant_model: str = "default"
    assistant_concurrency: int = Field(2, ge=1)
    upload_max_bytes: int = Field(64 * 1024 * 1024, ge=1)
    cleanup_batch_size: int = Field(10000, ge=1)
    audit_retention_days: int | None = Field(None, ge=1)
    run_retention_days: int | None = Field(None, ge=1)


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
