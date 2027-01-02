"""Run separately from the monitored application: python -m iboot.monitor."""

import asyncio
import logging
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage

import httpx
from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MonitorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IBOOT_MONITOR_", env_file=".env", extra="ignore")
    targets: dict[str, HttpUrl]
    interval: int = Field(60, ge=5)
    mail_host: str | None = None
    mail_port: int = 465
    mail_user: str = ""
    mail_password: SecretStr | None = None
    mail_from: str = ""
    mail_to: str = ""


async def probe(client: httpx.AsyncClient, url: HttpUrl) -> bool:
    try:
        response = await client.get(str(url))
        return bool(response.is_success and response.json()["data"] == "up")
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return False


def notify(settings: MonitorSettings, changes: str) -> None:
    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = settings.mail_to
    message["Subject"] = "i-boot service status changed"
    message.set_content(changes)
    with smtplib.SMTP_SSL(settings.mail_host or "", settings.mail_port, timeout=10) as smtp:
        if settings.mail_password:
            smtp.login(settings.mail_user, settings.mail_password.get_secret_value())
        smtp.send_message(message)


async def watch(settings: MonitorSettings) -> None:
    previous = dict.fromkeys(settings.targets, True)
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        while True:
            results = await asyncio.gather(
                *(probe(client, url) for url in settings.targets.values())
            )
            changes = []
            for name, ok in zip(settings.targets, results, strict=True):
                status = f"{name}: {'UP' if ok else 'DOWN'}"
                print(datetime.now(UTC).isoformat(), status, flush=True)
                if ok != previous[name]:
                    changes.append(status)
                    previous[name] = ok
            if changes and settings.mail_host:
                try:
                    await asyncio.to_thread(notify, settings, "\n".join(changes))
                except OSError:
                    logging.exception("Monitor notification failed")
            await asyncio.sleep(settings.interval)


if __name__ == "__main__":
    asyncio.run(watch(MonitorSettings()))
