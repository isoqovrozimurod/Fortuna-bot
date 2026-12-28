"""Bot foydalanuvchilari (bot_users + bot_user_bots jadvallari).

Har xabarda bazaga yozilmaydi: shu jarayonda ko'rilgan foydalanuvchilar
xotirada keshlanadi, bazaga faqat yangi yoki o'zgargan ma'lumot ketadi.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from aiogram.types import User

from . import runtime
from .config import TZ
from .db import DBError, db

logger = logging.getLogger(__name__)

# user_id -> (username, full_name) — oxirgi yozilgan holat
_seen: dict[int, tuple[str, str]] = {}
_phones: set[int] = set()          # telefoni tasdiqlanganlar
_locks: dict[int, asyncio.Lock] = {}


def _now() -> str:
    return datetime.now(TZ).isoformat()


def _split(full_name: str) -> tuple[str, str]:
    parts = (full_name or "").split(" ", 1)
    return parts[0], parts[1] if len(parts) > 1 else ""


async def touch(user: User, phone: str = "") -> None:
    """Foydalanuvchini ro'yxatga oladi / yangilaydi (o'zgargan bo'lsagina yozadi)."""
    if user is None or user.is_bot:
        return
    snapshot = (user.username or "", user.full_name or "")
    if not phone and _seen.get(user.id) == snapshot:
        return
    lock = _locks.setdefault(user.id, asyncio.Lock())
    async with lock:
        if not phone and _seen.get(user.id) == snapshot:
            return
        first, last = user.first_name or "", user.last_name or ""
        row = {"id": user.id, "username": user.username or None, "first_name": first,
               "last_name": last, "updated_at": _now()}
        if phone:
            row["phone"] = phone
        try:
            await db.upsert("bot_users", row, on_conflict="id")
            await db.upsert("bot_user_bots", {
                "user_id": user.id, "bot": runtime.bot_username, "status": "Faol",
                "last_seen": _now(),
            }, on_conflict="user_id,bot")
            _seen[user.id] = snapshot
            if phone:
                _phones.add(user.id)
        except DBError as e:
            logger.error("Foydalanuvchini saqlab bo'lmadi (%s): %s", user.id, e)


async def has_phone(user_id: int) -> bool:
    """Telefon tasdiqlanganmi. Baza ishlamasa True (foydalanuvchini to'smaymiz)."""
    if user_id in _phones:
        return True
    try:
        rows = await db.select("bot_users", select="phone", id=f"eq.{user_id}")
    except DBError as e:
        logger.error("has_phone xato — o'tkazib yuborildi: %s", e)
        return True
    ok = bool(rows and (rows[0].get("phone") or "").strip())
    if ok:
        _phones.add(user_id)
    return ok


def mark_phone(user_id: int) -> None:
    _phones.add(user_id)


async def active_ids(bot: str | None = None) -> list[int]:
    """Shu botning faol (bloklamagan) foydalanuvchilari."""
    rows = await db.select_all("bot_user_bots", select="user_id",
                               bot=f"eq.{bot or runtime.bot_username}", status="eq.Faol")
    return [r["user_id"] for r in rows]


async def set_status(changes: dict[int, str], bot: str | None = None) -> None:
    """Holatni yangilaydi: {user_id: 'Faol'|'Bloklagan'}. Chiqib ketgan vaqti (left_at) ham yoziladi."""
    b = bot or runtime.bot_username
    for status in ("Faol", "Bloklagan"):
        ids = [str(u) for u, s in changes.items() if s == status]
        for i in range(0, len(ids), 200):
            chunk = ",".join(ids[i:i + 200])
            await db.update("bot_user_bots", {"status": status, "left_at": _now() if status == "Bloklagan" else None},
                            bot=f"eq.{b}", user_id=f"in.({chunk})")


async def all_users() -> list[dict]:
    """Barcha foydalanuvchilar (shaxsiy xabar, eksport uchun)."""
    return await db.select_all("bot_users", order="created_at.asc")
