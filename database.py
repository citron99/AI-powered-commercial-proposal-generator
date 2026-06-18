"""database.py — операции с SQLite через aiosqlite.

Хранит сгенерированные коммерческие предложения и статусы платежей.
Файл БД: proposals.db (создаётся автоматически рядом с main.py).
"""

from __future__ import annotations

import logging
from typing import Optional

import aiosqlite

logger = logging.getLogger("kp_generator.db")

# Путь к файлу базы данных. Относительно текущей рабочей директории,
# откуда запускается uvicorn (папка kp_generator).
DB_PATH = "proposals.db"

# Полная схема (для свежих БД). Содержит все колонки, включая добавленные
# в итерациях: plan, email, content_summary, content_competitors.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    client              TEXT,
    products            TEXT,
    amount              TEXT,
    tone                TEXT,
    content             TEXT,
    payment_id          TEXT,
    payment_status      TEXT DEFAULT 'none',
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    plan                TEXT DEFAULT 'basic',
    email               TEXT,
    content_summary     TEXT,
    content_competitors TEXT
);
"""

# Колонки, добавленные итерациями. Для уже существующих БД добавляем через
# ALTER TABLE; если колонка уже есть — SQLite вернёт ошибку, которую мы
# молча игнорируем (миграция idempotent).
_NEW_COLUMNS = {
    "plan": "TEXT DEFAULT 'basic'",
    "email": "TEXT",
    "content_summary": "TEXT",
    "content_competitors": "TEXT",
}


async def _migrate(db: aiosqlite.Connection) -> None:
    """Добавляет недостающие колонки в существующую таблицу (idempotent)."""
    for column, decl in _NEW_COLUMNS.items():
        try:
            await db.execute(
                f"ALTER TABLE proposals ADD COLUMN {column} {decl}"
            )
            logger.info("Миграция: добавлена колонка %s", column)
        except aiosqlite.OperationalError as exc:
            # "duplicate column name" — колонка уже есть, это нормально.
            if "duplicate column" not in str(exc).lower():
                raise


async def init_db() -> None:
    """Создаёт файл БД и таблицу, если их ещё нет + выполняет миграции.

    Вызывается один раз при старте приложения (см. lifespan в main.py).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(_SCHEMA)
        await db.commit()
        # Миграции для случая, когда таблица уже существовала раньше.
        await _migrate(db)
        await db.commit()


async def save_proposal(
    client: str,
    products: str,
    amount: str,
    tone: str,
    content: str,
    plan: str = "basic",
    email: Optional[str] = None,
    content_summary: Optional[str] = None,
    content_competitors: Optional[str] = None,
) -> int:
    """Сохраняет новое предложение и возвращает его id."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO proposals
                (client, products, amount, tone, content,
                 plan, email, content_summary, content_competitors)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                client, products, amount, tone, content,
                plan, email, content_summary, content_competitors,
            ),
        )
        await db.commit()
        return cursor.lastrowid


async def get_proposal(proposal_id: int) -> Optional[dict]:
    """Возвращает запись предложения по id или None."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM proposals WHERE id = ?",
            (proposal_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def list_proposals(limit: int = 50) -> list[dict]:
    """Возвращает последние предложения (для страницы /history)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, client, amount, tone, plan,
                   payment_status, created_at
              FROM proposals
             ORDER BY id DESC
             LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def save_payment_id(
    proposal_id: int,
    payment_id: str,
    status: str = "pending",
) -> None:
    """Сохраняет id и статус платежа ЮKassa для предложения."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE proposals
               SET payment_id = ?, payment_status = ?
             WHERE id = ?
            """,
            (payment_id, status, proposal_id),
        )
        await db.commit()


async def get_payment_id(proposal_id: int) -> Optional[str]:
    """Возвращает сохранённый payment_id для предложения или None."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT payment_id FROM proposals WHERE id = ?",
            (proposal_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


async def update_payment_status(proposal_id: int, status: str) -> None:
    """Обновляет статус платежа (используется после polling)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE proposals SET payment_status = ? WHERE id = ?",
            (status, proposal_id),
        )
        await db.commit()
