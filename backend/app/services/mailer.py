"""Sends the app's few emails (password reset) over SMTP. Nothing is sent unless SMTP_HOST is set."""

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import settings

log = logging.getLogger(__name__)


def configured() -> bool:
    return bool(settings.smtp_host)


def send_email(to: str, subject: str, text: str) -> bool:
    """True when the message was handed to the mail server. Never raises: a mail problem must not break the request."""
    if not configured():
        return False
    message = EmailMessage()
    message["From"] = settings.smtp_from or settings.smtp_user
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    try:
        if settings.smtp_port == 465 and not settings.smtp_starttls:
            server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15)
            if settings.smtp_starttls:
                server.starttls(context=ssl.create_default_context())
        with server:
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
        return True
    except (OSError, smtplib.SMTPException) as exc:
        log.warning("Could not send email (%s)", type(exc).__name__)
        return False
