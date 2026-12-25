"""Guruhlar nazorati: bot qaysi guruhlarda admin, havola va .apk nazorati.

  • GROUP_ID (asosiy guruh) — oddiy a'zolarning havolasi jim o'chiriladi.
  • Boshqa guruhlar — guruh admini /link_sozlama bilan rejim tanlaydi.
  • .apk fayllar barcha guruhlarda o'chiriladi, bosh adminga xabar boradi.
  • /guruhlar, /guruhlar_tekshir — admin uchun.
Ma'lumot `tg_groups` jadvalida (har bot uchun alohida qator).
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import time
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import (CallbackQuery, ChatMemberUpdated, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup, Message)

from core import runtime
from core.auth import IsAdmin
from core.config import TZ, settings
from core.db import DBError, db

logger = logging.getLogger(__name__)
router = Router()

MODES = {"ogohlantirib_ochirish": "🗑️ O'chirish + ogohlantirish",
         "jim_ochirish": "🔇 Jim o'chirish",
         "ruxsat": "✅ Ruxsat berish"}
DEFAULT_MODE = "jim_ochirish"
_mode_cache: dict[int, tuple[str, float]] = {}
_status_lock = asyncio.Lock()
MODE_TTL = 300              # panelda yoki ikkinchi botda o'zgartirilsa, shuncha soniyada kuchga kiradi
LINK_RE = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.IGNORECASE)
GROUPS = {"group", "supergroup"}


def _now() -> str:
    return datetime.now(TZ).isoformat()


async def upsert_group(chat_id: int, title: str, chat_type: str, admin: bool) -> None:
    row = {"chat_id": chat_id, "bot": runtime.bot_username, "title": title, "chat_type": chat_type,
           "status": "Faol" if admin else "Faol emas", "checked_at": _now()}
    try:
        old = await db.select("tg_groups", select="first_admin_at", chat_id=f"eq.{chat_id}",
                              bot=f"eq.{runtime.bot_username}")
        if admin and not (old and old[0].get("first_admin_at")):
            row["first_admin_at"] = _now()
        await db.upsert("tg_groups", row, on_conflict="chat_id,bot")
    except DBError as e:
        logger.error("Guruh saqlanmadi (%s): %s", chat_id, e)


async def is_bot_admin(bot: Bot, chat_id: int) -> bool | None:
    """Bot hozir shu guruhda adminmi; None — aniqlab bo'lmadi (tarmoq xatosi)."""
    try:
        return (await bot.get_chat_member(chat_id, bot.id)).status in ("administrator", "creator")
    except (TelegramForbiddenError, TelegramBadRequest):          # chiqarilgan / topilmadi
        return False
    except Exception as e:  # noqa: BLE001
        logger.warning("Guruh tekshirilmadi (%s): %s", chat_id, e)
        return None


async def get_mode(chat_id: int) -> str:
    mode, at = _mode_cache.get(chat_id, (DEFAULT_MODE, None))
    if at is None or time.monotonic() - at > MODE_TTL:
        try:
            rows = await db.select("tg_groups", select="link_mode", chat_id=f"eq.{chat_id}", limit=1)
        except DBError:
            return mode                     # baza ishlamasa — oxirgi ma'lum sozlama
        mode = rows[0]["link_mode"] if rows else DEFAULT_MODE
        _mode_cache[chat_id] = mode, time.monotonic()
    return mode


@router.my_chat_member(F.chat.type.in_(GROUPS))
async def on_bot_status(update: ChatMemberUpdated, bot: Bot):
    """"A'zo bo'ldi" va "admin bo'ldi" xabarlari deyarli birga keladi va parallel ishlanadi: eskisi yangisining ustidan
    yozmasligi uchun navbat bilan yoziladi va holat Telegramdan qayta so'raladi."""
    async with _status_lock:
        admin = await is_bot_admin(bot, update.chat.id)
        if admin is None:
            admin = update.new_chat_member.status in ("administrator", "creator")
        await upsert_group(update.chat.id, update.chat.title or "Noma'lum", update.chat.type, admin)
    if update.new_chat_member.status not in ("left", "kicked"):
        from handlers import tanlov
        await tanlov.sync_menu(bot, update.chat.id)      # /tanlov_guruh: faqat bosh adminga, ulanmaguncha


async def recheck_groups(bot: Bot) -> int:
    """Bot har bir guruhda hali ham adminmi — kunlik tekshiruv (har bot o'zinikini)."""
    rows = await db.select_all("tg_groups", bot=f"eq.{runtime.bot_username}")
    for r in rows:
        admin = await is_bot_admin(bot, r["chat_id"])
        if admin is None:                       # tarmoq xatosi: "Faol emas" deb yozib qo'ymaymiz
            continue
        with contextlib.suppress(DBError):
            await db.update("tg_groups", {"status": "Faol" if admin else "Faol emas", "checked_at": _now()},
                            chat_id=f"eq.{r['chat_id']}", bot=f"eq.{runtime.bot_username}")
    logger.info("Guruhlar qayta tekshirildi: %s ta", len(rows))
    return len(rows)


# ── .apk ──────────────────────────────────────────────────────────────────
def is_apk(msg: Message) -> bool:
    d = msg.document
    return bool(d) and ((d.file_name or "").lower().endswith(".apk")
                        or (d.mime_type or "") == "application/vnd.android.package-archive")


@router.message(F.chat.type.in_(GROUPS), F.func(is_apk))
async def on_apk(msg: Message, bot: Bot):
    try:
        await msg.delete()
        status = "🗑 <b>O'chirildi.</b>"
    except Exception:  # noqa: BLE001
        status = "⚠️ <b>O'chirib bo'lmadi</b> — botda bu guruhda admin huquqi yo'q."
    u = msg.from_user
    who = (f'<a href="tg://user?id={u.id}">{html.escape(u.full_name)}</a>'
           + (f" (@{u.username})" if u.username else "")) if u else "Noma'lum"
    chat = msg.chat
    text = ("🚨 <b>.APK FAYL ANIQLANDI!</b>\n\n"
            f"👥 <b>Guruh:</b> {html.escape(chat.title or '')}{f' (@{chat.username})' if chat.username else ''}\n"
            f"🆔 <code>{chat.id}</code>\n\n👤 <b>Kim yubordi:</b> {who}\n"
            f"📄 <b>Fayl:</b> <code>{html.escape(msg.document.file_name or '(nomsiz)')}</code>\n"
            f"🕐 <b>Vaqt:</b> {msg.date.astimezone(TZ):%d.%m.%Y %H:%M:%S}\n\n{status}")
    if settings.admin_id:
        with contextlib.suppress(Exception):
            await bot.send_message(settings.admin_id, text)


# ── Havolalar ─────────────────────────────────────────────────────────────
def has_link(msg: Message) -> bool:
    if msg.chat.type not in GROUPS or not msg.from_user or msg.from_user.is_bot:
        return False
    ents = list(msg.entities or []) + list(msg.caption_entities or [])
    return any(e.type in ("url", "text_link") for e in ents) or bool(LINK_RE.search(msg.text or msg.caption or ""))


async def is_chat_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        return (await bot.get_chat_member(chat_id, user_id)).status in ("administrator", "creator")
    except Exception:  # noqa: BLE001
        return False


@router.message(F.func(has_link))
async def on_link(msg: Message, bot: Bot):
    if await is_chat_admin(bot, msg.chat.id, msg.from_user.id):
        raise SkipHandler                       # ruxsat etilgan havola: xabar odatdagidek qayta ishlanadi
    main = settings.group_id and msg.chat.id == settings.group_id
    mode = "jim_ochirish" if main else await get_mode(msg.chat.id)
    if mode == "ruxsat":
        raise SkipHandler
    if main:
        from handlers import reklama
        if reklama.is_image(msg):               # izohida havola bor screenshot: avval sanaladi, keyin o'chiriladi
            await reklama.on_screenshot(msg, bot)
            await reklama.keep_linked(msg.message_id)
    try:
        await msg.delete()
    except Exception:  # noqa: BLE001 — huquq yo'q yoki ikkinchi bot allaqachon o'chirgan
        return
    if mode == "ogohlantirib_ochirish":
        with contextlib.suppress(Exception):
            warn = await bot.send_message(msg.chat.id, f"⚠️ {html.escape(msg.from_user.full_name)}, bu guruhda "
                                                       "havola (reklama) tarqatish taqiqlangan. Xabar o'chirildi.")
            await asyncio.sleep(8)
            await warn.delete()


def mode_kb(current: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text=("✅ " if k == current else "▫️ ") + v, callback_data=f"lm_set_{k}")] for k, v in MODES.items()])


@router.message(Command("link_sozlama"))
async def cmd_link_mode(msg: Message, bot: Bot):
    if msg.chat.type not in GROUPS:
        return await msg.answer("ℹ️ Bu buyruq faqat guruhda ishlaydi.")
    if settings.group_id and msg.chat.id == settings.group_id:
        return await msg.answer("ℹ️ Bu guruhda havola nazorati qattiq (sozlanmaydigan) rejimda.")
    if not await is_chat_admin(bot, msg.chat.id, msg.from_user.id):
        return await msg.answer("⛔ Bu buyruq faqat guruh adminlari uchun.")
    mode = await get_mode(msg.chat.id)
    await msg.answer(f"🔗 <b>Havola (reklama) nazorati</b>\n\nJoriy holat: <b>{MODES[mode]}</b>",
                     reply_markup=mode_kb(mode))


@router.callback_query(F.data.startswith("lm_set_"))
async def cb_link_mode(call: CallbackQuery, bot: Bot):
    mode, chat = call.data[7:], call.message.chat
    if mode not in MODES or not await is_chat_admin(bot, chat.id, call.from_user.id):
        return await call.answer("⛔ Faqat guruh adminlari uchun", show_alert=True)
    try:
        await upsert_group(chat.id, chat.title or "", chat.type, True)
        await db.update("tg_groups", {"link_mode": mode}, chat_id=f"eq.{chat.id}")   # barcha botlar uchun
    except DBError:
        return await call.answer("❌ Saqlanmadi", show_alert=True)
    _mode_cache[chat.id] = mode, time.monotonic()
    await call.answer("✅ Saqlandi")
    with contextlib.suppress(Exception):
        await call.message.edit_text(f"🔗 <b>Havola (reklama) nazorati</b>\n\nJoriy holat: <b>{MODES[mode]}</b>",
                                     reply_markup=mode_kb(mode))


# ── Admin ─────────────────────────────────────────────────────────────────
async def groups_text() -> str:
    rows = await db.select_all("tg_groups", order="title.asc")
    if not rows:
        return "📭 Hozircha ro'yxatga olingan guruh yo'q."
    lines = ["👥 <b>Bot qo'shilgan guruhlar:</b>\n"]
    for r in rows[:60]:
        icon = "🟢" if r["status"] == "Faol" else "🔴"
        lines.append(f"{icon} {html.escape(r['title'] or 'Noma`lum')} — <code>{r['chat_id']}</code> · @{r['bot']}")
    if len(rows) > 60:
        lines.append(f"\n… va yana {len(rows) - 60} ta (/download orqali to'liq ro'yxat)")
    return "\n".join(lines)


@router.message(Command("guruhlar"), IsAdmin())
async def cmd_groups(msg: Message):
    await msg.answer(await groups_text())


@router.message(Command("guruhlar_tekshir"), IsAdmin())
async def cmd_recheck(msg: Message, bot: Bot):
    m = await msg.answer("🔍 Guruhlar tekshirilmoqda...")
    n = await recheck_groups(bot)
    await m.edit_text(f"✅ {n} ta guruh tekshirildi. /guruhlar orqali ko'ring.")
