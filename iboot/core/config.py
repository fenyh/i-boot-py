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
    scheduler: bool = False
    rules: bool = False
    captcha: bool = False
    upload: bool = False
    products: bool = True
    api_only: bool = False
    assistant_url: str | None = None
    assistant_key: SecretStr | None = None
    assistant_model: str = "default"
