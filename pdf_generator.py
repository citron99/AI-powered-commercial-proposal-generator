"""pdf_generator.py — создание PDF-документа через ReportLab.

Принимает данные предложения (dict из БД) и возвращает готовый PDF
в виде байтов. Используется только после успешной оплаты.
"""

from __future__ import annotations

import io
import os
import re
from typing import List

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# --- Шрифты с поддержкой кириллицы ---
# Базовые Helvetica/Times не содержат глифов для русского языка, поэтому
# регистрируем свободный шрифт DejaVu Sans (полная поддержка Unicode/Cyrillic).
# Файлы лежат в static/fonts/ (см. _setup_fonts.py).
_FONTS_DIR = os.path.join(os.path.dirname(__file__), "static", "fonts")
_FONT_REGISTERED = False


def _register_fonts() -> None:
    """Регистрирует семейство DejaVu Sans в ReportLab. Вызывается один раз."""
    global _FONT_REGISTERED
    if _FONT_REGISTERED:
        return

    # Имена наших шрифтов внутри ReportLab.
    FONT = "DejaVu"
    FONT_BOLD = "DejaVu-Bold"
    FONT_OBLIQUE = "DejaVu-Oblique"

    pdfmetrics.registerFont(TTFont(FONT,
                                   os.path.join(_FONTS_DIR, "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_BOLD,
                                   os.path.join(_FONTS_DIR, "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_OBLIQUE,
                                   os.path.join(_FONTS_DIR, "DejaVuSans-Oblique.ttf")))

    # Связываем начертания в одно семейство — так <b>/<i> в Paragraph работают.
    from reportlab.pdfbase.pdfmetrics import registerFontFamily

    registerFontFamily(
        FONT,
        normal=FONT,
        bold=FONT_BOLD,
        italic=FONT_OBLIQUE,
        boldItalic=FONT_BOLD,  # отдельного BoldItalic нет, используем Bold
    )

    _FONT_REGISTERED = True


# Имена шрифтов для использования в стилях/таблицах.
_FONT = "DejaVu"
_FONT_BOLD = "DejaVu-Bold"
_FONT_OBLIQUE = "DejaVu-Oblique"

# --- Реквизиты компании (константы) ---
COMPANY_NAME = "TrailCamp"
COMPANY_TAGLINE = "Туристическое снаряжение для тех, кто идёт дальше"
COMPANY_PHONE = "+7 (495) 000-00-00"
COMPANY_EMAIL = "sales@trailcamp.example"
PRICE_LABEL = "299 ₽"

# Фирменный синий цвет TrailCamp.
BRAND_BLUE = colors.HexColor("#1a56db")
LIGHT_BLUE = colors.HexColor("#e8eefb")
DARK_GREY = colors.HexColor("#374151")


def _build_styles() -> dict:
    """Возвращает набор стилей для разных элементов документа."""
    _register_fonts()
    base = getSampleStyleSheet()

    return {
        "logo": ParagraphStyle(
            "Logo",
            parent=base["Normal"],
            fontName=_FONT_BOLD,
            fontSize=26,
            textColor=BRAND_BLUE,
            alignment=TA_LEFT,
            spaceAfter=2,
        ),
        "tagline": ParagraphStyle(
            "Tagline",
            parent=base["Normal"],
            fontName=_FONT_OBLIQUE,
            fontSize=9,
            textColor=DARK_GREY,
            alignment=TA_LEFT,
            spaceAfter=14,
        ),
        "h2": ParagraphStyle(
            "H2",
            parent=base["Normal"],
            fontName=_FONT_BOLD,
            fontSize=12,
            textColor=BRAND_BLUE,
            spaceBefore=10,
            spaceAfter=6,
        ),
        "meta": ParagraphStyle(
            "Meta",
            parent=base["Normal"],
            fontName=_FONT,
            fontSize=10,
            textColor=DARK_GREY,
            spaceAfter=2,
        ),
        "body": ParagraphStyle(
            "Body",
            parent=base["Normal"],
            fontName=_FONT,
            fontSize=10.5,
            leading=15,
            alignment=TA_LEFT,
            spaceAfter=8,
        ),
        "footer": ParagraphStyle(
            "Footer",
            parent=base["Normal"],
            fontName=_FONT,
            fontSize=8.5,
            textColor=DARK_GREY,
            alignment=TA_CENTER,
        ),
    }


def _parse_products(products_raw: str) -> List[List[str]]:
    """Разбивает строку товаров в список строк таблицы.

    Поддерживает разделители: новая строка, запятая, точка с запятой.
    Каждый элемент — одна строка таблицы (колонка «Наименование»).
    """
    if not products_raw:
        return [["—", ""]]
    parts = re.split(r"[\n;,]+", products_raw)
    rows: List[List[str]] = []
    for part in parts:
        clean = part.strip().strip("•-*").strip()
        if clean:
            rows.append([clean, ""])
    return rows if rows else [["—", ""]]


def _xml_escape(text: str) -> str:
    """Экранирует спецсимволы XML, чтобы Paragraph не ломался на <, >, &."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _paragraphs_from_content(content: str, style: ParagraphStyle) -> List:
    """Разбивает сгенерированный текст на абзацы и оборачивает в Paragraph.

    ReportLab сам перенесёт длинные строки. Переносы \n из Gemini
    интерпретируем как границы абзацев.
    """
    paragraphs = []
    for chunk in re.split(r"\n\s*\n", content):
        text = chunk.strip()
        if not text:
            continue
        # Внутри абзаца сохраняем одинарные переносы через <br/>.
        html = _xml_escape(text).replace("\n", "<br/>")
        paragraphs.append(Paragraph(html, style))
    return paragraphs


def _on_page(canvas, doc):
    """Колбэк: рисует подвал (контакты) и номер страницы на каждой странице."""
    canvas.saveState()
    styles = _build_styles()
    width, height = A4

    footer_text = (
        f"{COMPANY_NAME} · {COMPANY_PHONE} · {COMPANY_EMAIL}   "
        f"—   стр. {doc.page}"
    )
    p = Paragraph(footer_text, styles["footer"])
    p.wrapOn(canvas, width - 40 * mm, 20 * mm)
    p.drawOn(canvas, 20 * mm, 10 * mm)

    canvas.restoreState()


def generate_pdf(proposal: dict) -> bytes:
    """Собирает PDF из данных предложения и возвращает байты.

    :param proposal: dict с ключами client, products, amount, tone, content.
    :return: содержимое PDF-файла в виде байтов.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=22 * mm,
        title=f"КП TrailCamp — {proposal.get('client', 'клиент')}",
        author=COMPANY_NAME,
    )

    styles = _build_styles()
    story: List = []

    # --- Шапка: логотип-текст + слоган ---
    story.append(Paragraph(COMPANY_NAME, styles["logo"]))
    story.append(Paragraph(COMPANY_TAGLINE, styles["tagline"]))

    # --- Реквизиты клиента ---
    client = proposal.get("client") or "—"
    amount = proposal.get("amount") or "—"
    tone = proposal.get("tone") or "—"
    created = proposal.get("created_at") or ""
    plan = proposal.get("plan") or "basic"
    plan_label = "Расширенный" if plan == "extended" else "Базовый"

    story.append(Paragraph("Реквизиты", styles["h2"]))
    story.append(Paragraph(f"<b>Клиент:</b> {_xml_escape(client)}", styles["meta"]))
    story.append(
        Paragraph(f"<b>Сумма сделки:</b> {_xml_escape(str(amount))} руб.",
                  styles["meta"])
    )
    story.append(
        Paragraph(f"<b>Тариф:</b> {_xml_escape(plan_label)}", styles["meta"])
    )
    story.append(
        Paragraph(f"<b>Тональность:</b> {_xml_escape(tone)}", styles["meta"])
    )
    if created:
        story.append(Paragraph(f"<b>Дата:</b> {_xml_escape(str(created))}",
                               styles["meta"]))
    story.append(Spacer(1, 6))

    # --- Таблица товаров ---
    story.append(Paragraph("Состав заказа", styles["h2"]))
    product_rows = _parse_products(proposal.get("products", ""))
    table_data = [["№", "Наименование", "Примечание"]] + [
        [str(i + 1), row[0], row[1]] for i, row in enumerate(product_rows)
    ]
    table = Table(
        table_data,
        colWidths=[12 * mm, 100 * mm, 58 * mm],
        repeatRows=1,
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), BRAND_BLUE),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), _FONT_BOLD),
                ("FONTSIZE", (0, 0), (-1, 0), 10),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("FONTNAME", (0, 1), (-1, -1), _FONT),
                ("FONTSIZE", (0, 1), (-1, -1), 10),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1),
                 [colors.white, LIGHT_BLUE]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(table)
    story.append(Spacer(1, 14))

    # --- Текст коммерческого предложения ---
    story.append(Paragraph("Коммерческое предложение", styles["h2"]))
    content = proposal.get("content") or ""
    story.extend(_paragraphs_from_content(content, styles["body"]))

    # --- Доп. секции расширенного тарифа ---
    # Только если тариф extended и есть сгенерированные тексты.
    is_extended = (proposal.get("plan") == "extended")
    summary = (proposal.get("content_summary") or "").strip()
    competitors = (proposal.get("content_competitors") or "").strip()
    if is_extended and (summary or competitors):
        if summary:
            story.append(Spacer(1, 6))
            story.append(Paragraph("Executive Summary", styles["h2"]))
            story.extend(_paragraphs_from_content(summary, styles["body"]))
        if competitors:
            story.append(Spacer(1, 6))
            story.append(Paragraph("Сравнение с конкурентами", styles["h2"]))
            story.extend(_paragraphs_from_content(competitors, styles["body"]))

    doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page)

    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
