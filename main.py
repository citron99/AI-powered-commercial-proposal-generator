"""main.py — FastAPI-приложение «AI-генератор КП TrailCamp».

Маршруты:
    GET  /                 — форма ввода
    POST /generate         — генерация КП через Gemini → редирект на результат
    GET  /result/{id}      — страница с текстом КП и кнопкой оплаты
    POST /pay/{id}         — создание платежа ЮKassa → редирект на оплату
    GET  /download/{id}    — polling статуса, при успехе — отдаёт PDF (+ email)
    GET  /history          — список всех сгенерированных КП

Запуск (из папки kp_generator):
    uvicorn main:app --reload
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import database as db
from email_sender import send_pdf_email
from pdf_generator import generate_pdf

# --- Стартовый конфиг ---
load_dotenv()

logger = logging.getLogger("kp_generator")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def get_config() -> dict:
    """Централизованно читает настройки окружения и флаги их наличия."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    shop_id = os.getenv("YOOKASSA_SHOP_ID", "").strip()
    secret_key = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
    app_url = os.getenv("APP_URL", "http://localhost:8000").strip()

    return {
        "gemini_key": gemini_key,
        "shop_id": shop_id,
        "secret_key": secret_key,
        "app_url": app_url,
        "gemini_configured": bool(gemini_key),
        "yookassa_configured": bool(shop_id and secret_key),
    }


CONFIG = get_config()

# --- Тарифы ---
PLANS = {
    "basic": {"name": "Базовый", "price": 299, "extended": False},
    "extended": {"name": "Расширенный", "price": 599, "extended": True},
}
DEFAULT_PLAN = "basic"

# --- Допустимые значения ---
ALLOWED_TONES = {"официальная", "дружелюбная", "агрессивная"}
DEFAULT_TONE = "официальная"

# Маркеры-разделители для разбора ответа расширенного промпта.
_SUMMARY_MARKER = "===SUMMARY==="
_COMPETITORS_MARKER = "===COMPETITORS==="

# Простой regex для проверки email.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Ленивая инициализация внешних SDK ---
_gemini_model = None
_yookassa_payment = None

if CONFIG["gemini_configured"]:
    try:
        import google.generativeai as genai

        genai.configure(api_key=CONFIG["gemini_key"])
        _gemini_model = genai.GenerativeModel("gemini-2.0-flash")
        logger.info("Gemini SDK настроен (gemini-2.0-flash).")
    except Exception as exc:  # pragma: no cover
        logger.warning("Не удалось инициализировать Gemini: %s", exc)
        _gemini_model = None

if CONFIG["yookassa_configured"]:
    try:
        from yookassa import Configuration, Payment

        Configuration.account_id = CONFIG["shop_id"]
        Configuration.secret_key = CONFIG["secret_key"]
        _yookassa_payment = Payment
        logger.info("ЮKassa SDK настроен (shop_id=%s).", CONFIG["shop_id"])
    except Exception as exc:  # pragma: no cover
        logger.warning("Не удалось инициализировать ЮKassa: %s", exc)
        _yookassa_payment = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Инициализация БД при старте приложения."""
    await db.init_db()
    logger.info("База данных готова (proposals.db).")
    yield


app = FastAPI(title="AI-генератор КП TrailCamp", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


# =====================================================================
#  Gemini: базовый и расширенный промпты
# =====================================================================

def _build_prompt(client: str, products: str, amount: str, tone: str) -> str:
    return f"""
Напиши профессиональное коммерческое предложение от компании TrailCamp
(интернет-магазин туристического снаряжения).

Клиент: {client}
Товары: {products}
Сумма: {amount} руб.
Тональность: {tone}

Структура: приветствие, описание товаров и их преимуществ, условия
сотрудничества, призыв к действию.
Объём: 250–350 слов. Только текст, без markdown и без заголовков.
"""


def _build_extended_prompt(client: str, products: str,
                           amount: str, tone: str) -> str:
    """Промпт для расширенного тарифа.

    Просит Gemini вернуть две секции со строго заданными маркерами-разделителями,
    чтобы потом надёжно распарсить ответ.
    """
    return f"""
Подготовь аналитические материалы для коммерческого предложения
компании TrailCamp (интернет-магазин туристического снаряжения).

Клиент: {client}
Товары: {products}
Сумма сделки: {amount} руб.
Тональность: {tone}

Верни ответ строго в таком виде (маркеры обязательны):

===SUMMARY===
Краткое резюме сделки (executive summary): 3–5 предложений — суть предложения,
ключевая выгода для клиента и коммерческие условия. Без воды.

===COMPETITORS===
Сравнение TrailCamp с 2–3 типичными конкурентами на рынке туристического
снаряжения: чем TrailCamp выгодно отличается (ассортимент, цена, сервис,
гарантия). Формат — короткие тезисы. Без выдуманных названий-конкурентов,
общие категории («рыночные аналоги», «масс-маркет сегмент»).

Только текст, без markdown. Сохраняй маркеры-разделители.
"""


def _call_gemini(prompt: str) -> str:
    """Синхронный вызов Gemini. Запускается через asyncio.to_thread."""
    if _gemini_model is None:
        raise RuntimeError("GEMINI_API_KEY не задан или SDK не инициализирован.")
    response = _gemini_model.generate_content(prompt)
    return (response.text or "").strip()


def _parse_extended(text: str) -> tuple[str, str]:
    """Разбирает ответ расширенного промпта на (summary, competitors).

    Если маркеров нет — fallback: весь текст уходит в summary.
    """
    if not text:
        return "", ""

    # Нормализуем разделители на случай лишних пробелов вокруг ===.
    normalized = re.sub(r"=\s*=+\s*SUMMARY\s*=+\s*=", _SUMMARY_MARKER, text,
                        flags=re.IGNORECASE)
    normalized = re.sub(r"=\s*=+\s*COMPETITORS\s*=+\s*=",
                        _COMPETITORS_MARKER, normalized, flags=re.IGNORECASE)

    has_summary = _SUMMARY_MARKER in normalized
    has_competitors = _COMPETITORS_MARKER in normalized

    if not has_summary and not has_competitors:
        return normalized.strip(), ""

    summary = ""
    competitors = ""

    if has_summary:
        after_s = normalized.split(_SUMMARY_MARKER, 1)[1]
        if has_competitors:
            summary = after_s.split(_COMPETITORS_MARKER, 1)[0]
        else:
            summary = after_s
        if has_competitors:
            competitors = normalized.split(_COMPETITORS_MARKER, 1)[1]

    elif has_competitors:
        competitors = normalized.split(_COMPETITORS_MARKER, 1)[1]
        summary = normalized.split(_COMPETITORS_MARKER, 1)[0]

    return summary.strip(), competitors.strip()


async def generate_proposal(
    client: str,
    products: str,
    amount: str,
    tone: str,
) -> str:
    """Асинхронная обёртка над синхронным Gemini SDK (базовый текст)."""
    prompt = _build_prompt(client, products, amount, tone)
    return await asyncio.to_thread(_call_gemini, prompt)


async def generate_extended(
    client: str,
    products: str,
    amount: str,
    tone: str,
) -> tuple[str, str]:
    """Асинхронная обёртка: executive summary + сравнение конкурентов."""
    prompt = _build_extended_prompt(client, products, amount, tone)
    raw = await asyncio.to_thread(_call_gemini, prompt)
    return _parse_extended(raw)


# =====================================================================
#  Валидация формы
# =====================================================================

def _validate_amount(raw: str) -> tuple[Optional[int], Optional[str]]:
    """Проверяет сумму. Возвращает (int, None) или (None, сообщение)."""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None, "Сумма сделки должна быть целым числом (например, 250000)."
    if value <= 0:
        return None, "Сумма сделки должна быть больше нуля."
    return value, None


def _validate_email(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Проверяет email (опциональное поле). Пусто — допустимо."""
    email = (raw or "").strip()
    if not email:
        return None, None
    if not _EMAIL_RE.match(email):
        return None, "Укажите корректный email или оставьте поле пустым."
    return email, None


def _render_form_error(request: Request, message: str, status: int = 400):
    """Возвращает index.html с сообщением об ошибке валидации."""
    return templates.TemplateResponse(
        request,
        "index.html",
        {"error": message, "gemini_configured": CONFIG["gemini_configured"]},
        status_code=status,
    )


# =====================================================================
#  Маршруты
# =====================================================================

@app.get("/")
async def index(request: Request):
    """Главная страница — форма ввода."""
    return templates.TemplateResponse(
        request,
        "index.html",
        {"error": None, "gemini_configured": CONFIG["gemini_configured"]},
    )


@app.post("/generate")
async def generate(
    request: Request,
    client: str = Form(...),
    products: str = Form(...),
    amount: str = Form(...),
    tone: str = Form(DEFAULT_TONE),
    plan: str = Form(DEFAULT_PLAN),
    email: str = Form(""),
):
    """Принимает форму, валидирует, генерирует КП, сохраняет в БД."""
    client = client.strip()
    products = products.strip()
    tone = tone.strip() if tone in ALLOWED_TONES else DEFAULT_TONE
    plan = plan.strip() if plan in PLANS else DEFAULT_PLAN

    # --- Валидация ---
    amount_value, err = _validate_amount(amount)
    if err:
        return _render_form_error(request, err, 400)

    email_value, err = _validate_email(email)
    if err:
        return _render_form_error(request, err, 400)

    # --- Проверка ключа Gemini ---
    if not CONFIG["gemini_configured"] or _gemini_model is None:
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "error": (
                    "Не задан GEMINI_API_KEY. Создайте файл .env "
                    "(по образцу .env.example), впишите ключ и перезапустите "
                    "приложение."
                ),
                "gemini_configured": False,
            },
            status_code=503,
        )

    # --- Генерация основного текста ---
    try:
        content = await generate_proposal(client, products, amount, tone)
    except Exception as exc:
        logger.exception("Ошибка генерации через Gemini")
        return _render_form_error(
            request,
            f"Не удалось сгенерировать КП через Gemini: {exc}. "
            "Проверьте GEMINI_API_KEY и доступность API.",
            502,
        )

    # --- Генерация доп. секций для расширенного тарифа ---
    summary_text = None
    competitors_text = None
    if PLANS[plan]["extended"]:
        try:
            summary_text, competitors_text = await generate_extended(
                client, products, amount, tone
            )
        except Exception as exc:
            # Доп. секции опциональны — логируем, но не роняем генерацию.
            logger.warning("Не удалось сгенерировать доп. секции: %s", exc)

    proposal_id = await db.save_proposal(
        client=client,
        products=products,
        amount=amount,
        tone=tone,
        content=content,
        plan=plan,
        email=email_value,
        content_summary=summary_text,
        content_competitors=competitors_text,
    )
    return RedirectResponse(f"/result/{proposal_id}", status_code=303)


@app.get("/history")
async def history(request: Request):
    """Страница со списком всех сгенерированных КП."""
    proposals = await db.list_proposals(limit=50)
    return templates.TemplateResponse(
        request,
        "history.html",
        {"proposals": proposals},
    )


@app.get("/result/{proposal_id}")
async def result(
    request: Request,
    proposal_id: int,
    payment: Optional[str] = None,
):
    """Страница с результатом и кнопкой оплаты."""
    proposal = await db.get_proposal(proposal_id)
    if not proposal:
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "error": f"Предложение #{proposal_id} не найдено.",
                "gemini_configured": CONFIG["gemini_configured"],
            },
            status_code=404,
        )

    payment_pending = payment == "pending"
    payment_status = proposal.get("payment_status") or "none"

    # Тариф и цена берутся из данных предложения, а не из хардкода.
    plan_key = proposal.get("plan") or DEFAULT_PLAN
    plan_info = PLANS.get(plan_key, PLANS[DEFAULT_PLAN])

    return templates.TemplateResponse(
        request,
        "result.html",
        {
            "proposal": proposal,
            "proposal_id": proposal_id,
            "plan_name": plan_info["name"],
            "price": plan_info["price"],
            "payment_pending": payment_pending,
            "payment_status": payment_status,
            "yookassa_configured": CONFIG["yookassa_configured"],
        },
    )


@app.post("/pay/{proposal_id}")
async def create_payment(proposal_id: int, request: Request):
    """Создаёт платёж ЮKassa и редиректит на страницу оплаты."""
    if not CONFIG["yookassa_configured"] or _yookassa_payment is None:
        proposal = await db.get_proposal(proposal_id)
        plan_key = (proposal or {}).get("plan") or DEFAULT_PLAN
        return templates.TemplateResponse(
            request,
            "result.html",
            {
                "proposal": proposal,
                "proposal_id": proposal_id,
                "plan_name": PLANS[plan_key]["name"],
                "price": PLANS[plan_key]["price"],
                "payment_pending": False,
                "payment_status": (proposal or {}).get("payment_status") or "none",
                "yookassa_configured": False,
            },
            status_code=503,
        )

    proposal = await db.get_proposal(proposal_id)
    if not proposal:
        return RedirectResponse("/", status_code=303)

    # Цена из тарифа предложения.
    plan_key = proposal.get("plan") or DEFAULT_PLAN
    plan_info = PLANS.get(plan_key, PLANS[DEFAULT_PLAN])
    price = plan_info["price"]
    plan_name = plan_info["name"]

    idempotence_key = str(uuid.uuid4())
    payment_payload = {
        "amount": {"value": f"{price}.00", "currency": "RUB"},
        "confirmation": {
            "type": "redirect",
            "return_url": f"{CONFIG['app_url']}/download/{proposal_id}",
        },
        "description": f"КП #{proposal_id} — TrailCamp ({plan_name})",
        "metadata": {"proposal_id": str(proposal_id)},
    }

    try:
        payment = await asyncio.to_thread(
            _yookassa_payment.create,
            payment_payload,
            idempotence_key,
        )
    except Exception as exc:
        logger.exception("Ошибка создания платежа ЮKassa")
        return templates.TemplateResponse(
            request,
            "result.html",
            {
                "proposal": proposal,
                "proposal_id": proposal_id,
                "plan_name": plan_name,
                "price": price,
                "payment_pending": False,
                "payment_status": proposal.get("payment_status") or "none",
                "yookassa_configured": True,
                "error": f"Не удалось создать платёж ЮKassa: {exc}",
            },
            status_code=502,
        )

    await db.save_payment_id(proposal_id, payment.id, status=payment.status)

    confirmation_url = payment.confirmation.confirmation_url
    return RedirectResponse(confirmation_url, status_code=303)


@app.get("/download/{proposal_id}")
async def download_pdf(proposal_id: int, request: Request):
    """Polling: проверяет статус платежа и при успехе отдаёт PDF (+ email)."""
    if not CONFIG["yookassa_configured"] or _yookassa_payment is None:
        return RedirectResponse(
            f"/result/{proposal_id}?payment=pending", status_code=303
        )

    proposal = await db.get_proposal(proposal_id)
    if not proposal:
        return RedirectResponse("/", status_code=303)

    payment_id = proposal.get("payment_id")
    if not payment_id:
        return RedirectResponse(
            f"/result/{proposal_id}?payment=pending", status_code=303
        )

    # Polling: сами спрашиваем ЮKassa о статусе.
    try:
        payment = await asyncio.to_thread(_yookassa_payment.find_one, payment_id)
    except Exception as exc:
        logger.exception("Ошибка polling платежа ЮKassa")
        return RedirectResponse(
            f"/result/{proposal_id}?payment=pending", status_code=303
        )

    status = getattr(payment, "status", None)
    if status != "succeeded":
        await db.update_payment_status(proposal_id, status or "unknown")
        return RedirectResponse(
            f"/result/{proposal_id}?payment=pending", status_code=303
        )

    # Платёж подтверждён — генерируем и отдаём PDF.
    await db.update_payment_status(proposal_id, "succeeded")

    plan_key = proposal.get("plan") or DEFAULT_PLAN
    plan_info = PLANS.get(plan_key, PLANS[DEFAULT_PLAN])

    try:
        pdf_bytes = await asyncio.to_thread(generate_pdf, proposal)
    except Exception as exc:
        logger.exception("Ошибка генерации PDF")
        return templates.TemplateResponse(
            request,
            "result.html",
            {
                "proposal": proposal,
                "proposal_id": proposal_id,
                "plan_name": plan_info["name"],
                "price": plan_info["price"],
                "payment_pending": False,
                "payment_status": "succeeded",
                "yookassa_configured": True,
                "error": f"Не удалось сгенерировать PDF: {exc}",
            },
            status_code=500,
        )

    # Email-отправка (опционально). Не блокирует отдачу PDF, не роняет поток.
    to_email = proposal.get("email")
    if to_email:
        await asyncio.to_thread(
            send_pdf_email, to_email, pdf_bytes, proposal_id, plan_info["name"]
        )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="kp_{proposal_id}.pdf"'
            )
        },
    )
