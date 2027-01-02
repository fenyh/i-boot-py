"""Run separately from the monitored application: python -m iboot.monitor."""

import asyncio
import logging
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from html import escape
from pathlib import Path

import httpx
from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MonitorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IBOOT_MONITOR_", env_file=".env", extra="ignore")
    targets: dict[str, HttpUrl]
    dashboard: Path | None = None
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


def dashboard(path: Path, states: dict[str, bool], interval: int) -> None:
    rows = "".join(
        f"<li>{escape(name)} <b>{'UP' if ok else 'DOWN'}</b></li>" for name, ok in states.items()
    )
    page = f"""<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="{interval}">
    <title>i-boot · 服务巡检</title><style>body{{font:18px system-ui;margin:8%}}li{{padding:1em;border-bottom:1px solid #ddd}}</style>
    <h1>服务巡检</h1><time>{datetime.now(UTC).isoformat()}</time><ul>{rows}</ul>"""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(path)


async def watch(settings: MonitorSettings) -> None:
    previous = dict.fromkeys(settings.targets, True)
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        while True:
            results = await asyncio.gather(
                *(probe(client, url) for url in settings.targets.values())
            )
            if settings.dashboard:
                try:
                    await asyncio.to_thread(
                        dashboard,
                        settings.dashboard,
                        dict(zip(settings.targets, results, strict=True)),
                        settings.interval,
                    )
                except OSError:
                    logging.exception("Dashboard update failed")
            changes = []
            for name, ok in zip(settings.targets, results, strict=True):
                status = f"{name}: {'UP' if ok else 'DOWN'}"
                print(datetime.now(UTC).isoformat(), status, flush=True)
                if ok != previous[name]:
                    changes.append(status)

            if changes and settings.mail_host:
                try:
                    await asyncio.to_thread(notify, settings, "\n".join(changes))
                except OSError:
                    logging.exception("Monitor notification failed")
                    await asyncio.sleep(settings.interval)
                    continue
            previous.update(zip(settings.targets, results, strict=True))
            await asyncio.sleep(settings.interval)


if __name__ == "__main__":
    asyncio.run(watch(MonitorSettings()))
