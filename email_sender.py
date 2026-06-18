"""email_sender.py — отправка готового PDF на почту клиента через SMTP.

Использует стандартный smtplib. Настройки читаются из .env:
    SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM

Если SMTP не настроен — функции тихо возвращают False и пишут в лог,
НЕ выбрасывая исключений, чтобы не мешать основному потоку (отдаче PDF).
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

logger = logging.getLogger("kp_generator.email")


def get_smtp_config() -> Optional[dict]:
    """Возвращает настройки SMTP или None, если они не заданы.

    SMTP считается настроенным, если указаны HOST, USER и PASSWORD.
    PORT и FROM имеют значения по умолчанию.
    """
    host = os.getenv("SMTP_HOST", "").strip()
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()

    if not (host and user and password):
        return None

    port = int(os.getenv("SMTP_PORT", "465") or "465")
    sender = os.getenv("SMTP_FROM", "").strip() or user

    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
    }


def _send_with_smtp(config: dict, message: EmailMessage) -> None:
    """Подключается к серверу по заданному порту и отправляет письмо.

    Порт 465 → SMTP_SSL (неявный TLS); иначе — STARTTLS.
    """
    port = config["port"]

    if port == 465:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(config["host"], port, context=context,
                              timeout=30) as server:
            server.login(config["user"], config["password"])
            server.send_message(message)
    else:
        with smtplib.SMTP(config["host"], port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            server.login(config["user"], config["password"])
            server.send_message(message)


def send_pdf_email(
    to_email: str,
    pdf_bytes: bytes,
    proposal_id: int,
    plan_name: str = "Базовый",
) -> bool:
    """Отправляет PDF во вложении на указанный адрес.

    :return: True, если письмо отправлено; False, если SMTP не настроен
             или возникла ошибка (логируется, исключение не выбрасывается).
    """
    if not to_email or not to_email.strip():
        logger.info("Email не отправлен: адрес не указан (КП #%s).",
                    proposal_id)
        return False

    config = get_smtp_config()
    if config is None:
        logger.info("Email пропущен: SMTP не настроен (КП #%s). "
                    "Заполните SMTP_* в .env, чтобы включить отправку.",
                    proposal_id)
        return False

    message = EmailMessage()
    message["Subject"] = f"Коммерческое предложение #{proposal_id} — TrailCamp"
    message["From"] = config["sender"]
    message["To"] = to_email.strip()
    message.set_content(
        f"Здравствуйте!\n\n"
        f"Во вложении — готовое коммерческое предложение #{proposal_id} "
        f"(тариф «{plan_name}») от компании TrailCamp.\n\n"
        f"Спасибо за доверие!\n— Команда TrailCamp"
    )

    message.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=f"kp_{proposal_id}.pdf",
    )

    try:
        _send_with_smtp(config, message)
        logger.info("PDF отправлен на %s (КП #%s).", to_email, proposal_id)
        return True
    except Exception as exc:
        # Логируем, но НЕ роняем основной поток — PDF уже отдаётся пользователю.
        logger.warning("Не удалось отправить email на %s (КП #%s): %s",
                       to_email, proposal_id, exc)
        return False
