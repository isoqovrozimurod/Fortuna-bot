"""Taklif (referral) tizimi va /kredit kalkulyatori limiti.

Qoida: har bir foydalanuvchiga 1 marta tekin; har bir taklif qilgan odami uchun +3.
Adminlar uchun cheklov yo'q, taklif qilish ixtiyoriy. Admin havolasi orqali kelgan
foydalanuvchiga esa +5 bonus beriladi (calc_admin_ref).
Sub_adminlar (faol xodimlar) har bir taklifi uchun +3 o'rniga +5 oladi (calc_admin_ref).
Raqamlar bosh admin tomonidan /tahrir yoki web paneldagi Sozlamalardan o'zgartiriladi
(calc_free, calc_per_ref, calc_admin_ref).

Taklif qachon hisoblanadi: yangi odam https://t.me/<bot>?start=ref_<id> havolasi
orqali kirib, telefon raqamini tasdiqlaganda (soxta akkauntlar bilan aldashning oldini oladi).
"""
from __future__ import annotations

import contextlib
import html
import logging
from urllib.parse import quote

from aiogram import Bot
from aiogram.types import User

from . import content, runtime
from .auth import is_admin, staff_ids
from .db import DBError, db

logger = logging.getLogger(__name__)
PREFIX = "ref_"


def link(user_id: int) -> str:
    return f"https://t.me/{runtime.bot_username}?start={PREFIX}{user_id}"


def share_url(user_id: int) -> str:
    text = "Fortuna Biznes — kredit kalkulyatori va kredit turlari. Shu havola orqali kiring:"
    return f"https://t.me/share/url?url={quote(link(user_id))}&text={quote(text)}"


async def limits() -> tuple[int, int]:
    def num(v: str, d: int) -> int:
        try:
            return max(int(str(v).strip()), 0)
        except ValueError:
            return d
    return num(await content.get("calc_free"), 1), num(await content.get("calc_per_ref"), 3)


async def capture(user: User, text: str | None) -> None:
    """/start ref_<id> — telefoni hali tasdiqlanmagan (yangi) foydalanuvchi uchun yoziladi."""
    arg = (text or "").partition(" ")[2].strip()
    if not arg.startswith(PREFIX) or not arg[len(PREFIX):].isdigit():
        return
    inviter = int(arg[len(PREFIX):])
    if inviter == user.id:
        return
    try:
        if not await db.select("bot_users", select="id", id=f"eq.{inviter}"):
            return
        await db.upsert("referrals", {"invited_id": user.id, "inviter_id": inviter, "bot": runtime.bot_username},
                        on_conflict="invited_id", ignore=True)
    except DBError as e:
        logger.error("Taklif yozilmadi (%s -> %s): %s", inviter, user.id, e)


async def admin_bonus() -> int:
    try:
        return max(int(str(await content.get("calc_admin_ref")).strip()), 0)
    except ValueError:
        return 5


async def add_bonus(user_id: int, n: int) -> None:
    rows = await db.select("calc_quota", select="bonus", user_id=f"eq.{user_id}")
    await db.upsert("calc_quota", {"user_id": user_id, "bonus": (rows[0]["bonus"] if rows else 0) + n},
                    on_conflict="user_id")


async def confirm(bot: Bot, user: User) -> None:
    """Telefon tasdiqlanganda: taklif hisobga olinadi va taklif qilganga xabar boradi.
    Taklif qilgan admin bo'lsa — yangi foydalanuvchining o'ziga bonus beriladi."""
    try:
        rows = await db.update("referrals", {"confirmed": True}, returning=True,
                               invited_id=f"eq.{user.id}", confirmed="eq.false")
    except DBError as e:
        logger.error("Taklif tasdiqlanmadi (%s): %s", user.id, e)
        return
    if not rows:
        return
    inviter = rows[0]["inviter_id"]
    if is_admin(inviter):
        bonus = await admin_bonus()
        try:
            await add_bonus(user.id, bonus)
        except DBError as e:
            logger.error("Admin taklif bonusi yozilmadi (%s): %s", user.id, e)
            return
        with contextlib.suppress(Exception):
            await bot.send_message(user.id, f"🎁 Sizga kredit kalkulyatori uchun <b>+{bonus}</b> bonus imkoniyat "
                                            "berildi!\n\nHisoblash: /kredit")
        with contextlib.suppress(Exception):
            await bot.send_message(inviter, f"🎉 Havolangiz orqali <b>{html.escape(user.full_name)}</b> qo'shildi. "
                                            f"Unga <b>+{bonus}</b> imkoniyat berildi.")
        return
    _, per_ref = await limits()
    if inviter in await staff_ids():                       # sub_admin: har bir taklif uchun +5
        per_ref = await admin_bonus()
        with contextlib.suppress(DBError):
            await db.update("referrals", {"reward": per_ref}, invited_id=f"eq.{user.id}")
    left = await remaining(inviter)
    with contextlib.suppress(Exception):
        await bot.send_message(inviter, f"🎉 Siz taklif qilgan <b>{html.escape(user.full_name)}</b> botga qo'shildi!\n"
                                        f"🧮 Kalkulyatorga <b>+{per_ref}</b> imkoniyat qo'shildi. "
                                        f"Hozir: <b>{left}</b> ta.\n\nHisoblash: /kredit")


async def remaining(user_id: int) -> int:
    free, per_ref = await limits()
    return int(await db.rpc("calc_quota_use", {"p_user": user_id, "p_free": free, "p_per_ref": per_ref,
                                               "p_consume": False}))


async def consume(user_id: int) -> int:
    """Bitta imkoniyatni ishlatadi. Qaytaradi: qolgan son, -1 — imkoniyat yo'q.
    Adminlar va baza ishlamay qolgan holat — cheklanmaydi (10**6)."""
    if is_admin(user_id):
        return 10 ** 6
    free, per_ref = await limits()
    try:
        return int(await db.rpc("calc_quota_use", {"p_user": user_id, "p_free": free, "p_per_ref": per_ref,
                                                   "p_consume": True}))
    except DBError as e:
        logger.error("Kalkulyator limiti tekshirilmadi (%s): %s", user_id, e)
        return 10 ** 6


async def invited_count(user_id: int) -> int:
    return await db.count("referrals", inviter_id=f"eq.{user_id}", confirmed="eq.true")


async def refund(user_id: int) -> None:
    """Jadval yuborilmay qolsa ishlatilgan imkoniyatni qaytaradi."""
    if is_admin(user_id):
        return
    with contextlib.suppress(DBError):
        rows = await db.select("calc_quota", select="used", user_id=f"eq.{user_id}")
        if rows and rows[0]["used"] > 0:
            await db.update("calc_quota", {"used": rows[0]["used"] - 1}, user_id=f"eq.{user_id}")
