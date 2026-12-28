"""Botga kim qo'shildi, kim chiqib ketdi.

  • Foydalanuvchi botni to'xtatsa (bloklasa) yoki qaytsa, Telegram darhol xabar beradi: holat va vaqti bazaga yoziladi.
  • Har kuni 08:00 da bosh adminga kechagi kun bo'yicha ro'yxat boradi (ikkala bot birga), kunlik hisobot yoqilgan bo'lsa
    (/download → "Kunlik hisobot"). Ichida telefon raqamlari bor, shuning uchun faqat bosh adminning shaxsiy chatiga.
"""
from __future__ import annotations

import html
import logging
from datetime import date, datetime, time, timedelta

from aiogram import Bot, F, Router
from aiogram.types import ChatMemberUpdated

from core import users
from core.auth import staff_ids
from core.config import TZ, settings
from core.db import DBError, db, kv_get
from handlers.reklama import mention, send_long

logger = logging.getLogger(__name__)
router = Router()


@router.my_chat_member(F.chat.type == "private")
async def on_private_status(update: ChatMemberUpdated):
    """"kicked" — bot to'xtatildi, "member" — qayta yoqildi."""
    left = update.new_chat_member.status in ("kicked", "left")
    try:
        await users.set_status({update.chat.id: "Bloklagan" if left else "Faol"})
    except DBError as e:
        logger.error("Foydalanuvchi holati yozilmadi (%s): %s", update.chat.id, e)


async def _by_ids(ids: set[int]) -> dict[int, dict]:
    out, ordered = {}, sorted(ids)
    for i in range(0, len(ordered), 100):
        chunk = ",".join(map(str, ordered[i:i + 100]))
        out.update({u["id"]: u for u in await db.select_all("bot_users", id=f"in.({chunk})")})
    return out


def _name(u: dict | None) -> str:
    return " ".join(x for x in ((u or {}).get("first_name"), (u or {}).get("last_name")) if x) or "Ismsiz"


def _when(v: str, fmt: str = "%H:%M") -> str:
    return datetime.fromisoformat(v).astimezone(TZ).strftime(fmt)


async def day_text(day: date) -> str:
    """Bir kun (Toshkent vaqti) ichida qo'shilgan va chiqib ketganlar."""
    start = datetime.combine(day, time(), TZ)
    span = [f"gte.{start.isoformat()}", f"lt.{(start + timedelta(days=1)).isoformat()}"]
    came = await db.select_all("bot_user_bots", order="first_seen.asc,user_id.asc", **{"and": f"(first_seen.{span[0]},first_seen.{span[1]})"})
    gone = await db.select_all("bot_user_bots", order="left_at.asc,user_id.asc", status="eq.Bloklagan",
                               **{"and": f"(left_at.{span[0]},left_at.{span[1]})"})
    ids = {r["user_id"] for r in came + gone}
    refs = {}
    if came:
        chunk = ",".join(str(i) for i in sorted({r["user_id"] for r in came}))
        refs = {r["invited_id"]: r["inviter_id"] for r in await db.select_all("referrals", invited_id=f"in.({chunk})")}
    people, staff = await _by_ids(ids | set(refs.values())), await staff_ids()

    def group(rows: list[dict]) -> dict[int, list[dict]]:       # ikkala botda bir kunda: bitta odam — bitta yozuv
        out: dict[int, list[dict]] = {}
        for r in rows:
            out.setdefault(r["user_id"], []).append(r)
        return out

    def card(n: int, uid: int, rows: list[dict], key: str) -> str:
        u = people.get(uid) or {}
        tag = f" · @{html.escape(u['username'])}" if u.get("username") else ""
        lines = [f"<b>{n}.</b> {mention(uid, _name(u))}{tag}{' · 🛡 xodim' if uid in staff else ''}",
                 f"   📱 {html.escape(u.get('phone') or 'raqami kiritilmagan')}", f"   🆔 <code>{uid}</code>"]
        lines += [f"   🕐 {_when(r[key])} · @{html.escape(r['bot'])}" for r in rows]
        if key == "left_at" and u.get("created_at"):
            lines.append(f"   📅 Qo'shilgan edi: {_when(u['created_at'], '%d.%m.%Y %H:%M')}")
        if key == "first_seen":
            if u.get("created_at") and datetime.fromisoformat(u["created_at"]) < start:
                lines.append(f"   🔁 Boshqa botimizda {_when(u['created_at'], '%d.%m.%Y')} dan beri bor")
            if uid in refs:
                lines.append(f"   🤝 Taklif qilgan: {mention(refs[uid], _name(people.get(refs[uid])))}")
        return "\n".join(lines)

    parts = [f"👥 <b>Botga kelgan va ketganlar</b>\n📅 {day:%d.%m.%Y}"]
    for title, rows, key in (("🟢 Qo'shildi", group(came), "first_seen"), ("🔴 Chiqib ketdi", group(gone), "left_at")):
        parts.append(f"<b>{title}: {len(rows)} ta</b>")
        parts += [card(i, uid, r, key) for i, (uid, r) in enumerate(rows.items(), 1)]
    return "\n\n".join(parts)


async def daily_members(bot: Bot) -> None:
    """Scheduler: har kuni 08:00 da kechagi kun (umumiy ish: faqat bitta bot yuboradi)."""
    if not settings.admin_id or not await kv_get("daily_report", False):
        return
    try:
        await send_long(bot, settings.admin_id, await day_text(datetime.now(TZ).date() - timedelta(days=1)))
    except Exception as e:  # noqa: BLE001
        logger.error("Kelgan-ketganlar xabari yuborilmadi: %s", e)
