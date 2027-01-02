import asyncio
import smtplib
import ssl
from email.message import EmailMessage

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MailSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IBOOT_", env_file=".env", extra="ignore")
    mail_host: str | None = None
    mail_port: int = 465
    mail_user: str = ""
    mail_password: SecretStr | None = None
    mail_from: str = ""


async def send_mail(
    settings: MailSettings,
    to: str,
    subject: str,
    text: str,
    *,
    html: str | None = None,
    attachments: tuple[tuple[str, bytes], ...] = (),
) -> None:
    if not settings.mail_host or not settings.mail_from or not to:
        raise ValueError("Mail host, sender and recipient required")

    def deliver() -> None:
        message = EmailMessage()
        message["From"] = settings.mail_from
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text)
        if html:
            message.add_alternative(html, subtype="html")
        for name, data in attachments:
            message.add_attachment(
                data, maintype="application", subtype="octet-stream", filename=name
            )
        with smtplib.SMTP_SSL(
            settings.mail_host or "",
            settings.mail_port,
            timeout=10,
            context=ssl.create_default_context(),
        ) as smtp:
            if settings.mail_password:
                smtp.login(settings.mail_user, settings.mail_password.get_secret_value())
            smtp.send_message(message)

    await asyncio.to_thread(deliver)
