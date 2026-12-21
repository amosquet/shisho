"""Shared SMTP email delivery helpers."""

from email.message import EmailMessage
import mimetypes
import os
import smtplib
from typing import Iterable

from utils.env import parse_int_env

_UNSET = object()


def get_smtp_config(
    host: str | None | object = _UNSET,
    port: int | None | object = _UNSET,
    user: str | None | object = _UNSET,
    password: str | None | object = _UNSET,
) -> tuple[str | None, int, str | None, str | None]:
    """Resolve SMTP connection settings, falling back to environment variables for omitted args."""
    resolved_host = os.getenv("EMAIL_SMTP_HOST") if host is _UNSET else host
    resolved_port = parse_int_env("EMAIL_SMTP_PORT", 465) if port is _UNSET else port
    resolved_user = os.getenv("EMAIL_USER") if user is _UNSET else user
    resolved_pass = os.getenv("EMAIL_PASS") if password is _UNSET else password
    return resolved_host, resolved_port, resolved_user, resolved_pass


def is_smtp_configured(
    host: str | None | object = _UNSET,
    port: int | None | object = _UNSET,
    user: str | None | object = _UNSET,
    password: str | None | object = _UNSET,
) -> bool:
    """Return True when SMTP host, user, and password are all configured."""
    resolved_host, _, resolved_user, resolved_pass = get_smtp_config(
        host=host, port=port, user=user, password=password
    )
    return all([resolved_host, resolved_user, resolved_pass])


def build_email_message(
    from_addr: str,
    to_addr: str,
    subject: str,
    body: str,
    attachments: Iterable[tuple[str, bytes]] | None = None,
) -> EmailMessage:
    """Build a plain-text EmailMessage with optional binary attachments."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(body)

    if attachments:
        for filename, file_data in attachments:
            ctype, encoding = mimetypes.guess_type(filename)
            if ctype is None or encoding is not None:
                ctype = "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            msg.add_attachment(
                file_data,
                maintype=maintype,
                subtype=subtype,
                filename=filename,
            )

    return msg


def send_email(
    to_addr: str,
    subject: str,
    body: str,
    attachments: Iterable[tuple[str, bytes]] | None = None,
    *,
    smtp_host: str | None | object = _UNSET,
    smtp_port: int | None | object = _UNSET,
    smtp_user: str | None | object = _UNSET,
    smtp_pass: str | None | object = _UNSET,
) -> None:
    """Synchronously send a plain-text email with optional attachments over SMTP_SSL.

    Raises ``ValueError`` if required SMTP settings or ``to_addr`` are missing,
    and propagates any ``smtplib``/network errors to the caller.
    """
    host, port, user, password = get_smtp_config(
        host=smtp_host, port=smtp_port, user=smtp_user, password=smtp_pass
    )
    if not all([host, user, password, to_addr]):
        raise ValueError("SMTP settings or recipient address are not fully configured.")

    msg = build_email_message(
        from_addr=user,
        to_addr=to_addr,
        subject=subject,
        body=body,
        attachments=attachments,
    )

    with smtplib.SMTP_SSL(host, port) as server:
        server.login(user, password)
        server.send_message(msg)
