"""Majburiy obuna: doimiy kanal (PERMANENT_CHANNEL) + bazadagi qo'shimcha kanallar.

/chanel — bosh admin kanal qo'shadi / o'chiradi (avval channels.json edi,
Render/Koyeb qayta ishga tushganda yo'qolib ketardi).

Tuzatildi: har bir xabarda har kanal uchun get_chat_member chaqirilardi;
endi obuna bo'lganlar 10 daqiqa keshlanadi. Har xabarda Sheets'ga yozish ham olib tashlandi.
"""
from __future__ import annotations

import contextlib
import logging
import html
import re
import time

from aiogram import BaseMiddleware, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import users
from core.auth import IsHeadAdmin, is_admin
from core.config import settings
from core.db import DBError, db

logger = logging.getLogger(__name__)
router = Router()

MEMBER_TTL = 600
_ok_until: dict[int, float] = {}
_channels: dict = {"at": float("-inf"), "list": []}


class ChannelFSM(StatesGroup):
    channel = State()


def normalize(text: str) -> str | None:
    text = (text or "").strip()
    m = re.search(r"(?:https?://)?t\.me/([A-Za-z0-9_]{4,})", text)
    if m:
        return "@" + m.group(1)
    if re.fullmatch(r"@[A-Za-z0-9_]{4,}|-100\d+", text):
        return text
    return None


async def extra_channels(force: bool = False) -> list[str]:
    if force or time.monotonic() - _channels["at"] > 300:
        try:
            rows = await db.select("sub_channels", select="channel", order="added_at.asc")
            _channels.update(list=[r["channel"] for r in rows], at=time.monotonic())
        except DBError as e:
            logger.error("Obuna kanallari o'qilmadi: %s", e)
    return _channels["list"]


async def all_channels() -> list[str]:
    perm = [settings.permanent_channel] if settings.permanent_channel else []
    return perm + [c for c in await extra_channels() if c not in perm]


async def missing(bot, user_id: int) -> list[str]:
    out = []
    for ch in await all_channels():
        try:
            member = await bot.get_chat_member(ch, user_id)
            if member.status in ("left", "kicked"):
                out.append(ch)
        except TelegramBadRequest as e:
            # Bot kanalda admin emas yoki kanal noto'g'ri — foydalanuvchini bloklamaymiz
            logger.warning("Kanal %s tekshirilmadi: %s", ch, e)
        except Exception as e:  # noqa: BLE001
            logger.warning("Obuna tekshiruvi xato (%s): %s", ch, e)
    return out


def sub_kb(channels: list[str]) -> InlineKeyboardMarkup:
    rows = [[Btn(text=f"📢 Kanal {i}", url=f"https://t.me/{ch[1:]}" if ch.startswith("@")
                 else f"https://t.me/c/{ch[4:]}")] for i, ch in enumerate(channels, 1)]
    rows.append([Btn(text="✅ Tekshirish", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


class SubscriptionMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        msg = event if isinstance(event, Message) else getattr(event, "message", None)
        if user is None or user.is_bot or msg is None or msg.chat.type != "private":
            return await handler(event, data)
        await users.touch(user)               # keshlangan: o'zgarmagan bo'lsa bazaga yozmaydi
        text = (event.text or "") if isinstance(event, Message) else ""
        if (is_admin(user.id) or text.startswith("/start")
                or (isinstance(event, Message) and event.contact)      # ulashilgan raqam yo'qolmasin
                or getattr(event, "data", None) == "check_sub"
                or _ok_until.get(user.id, 0) > time.monotonic()):
            return await handler(event, data)
        need = await missing(data["bot"], user.id)
        if not need:
            _ok_until[user.id] = time.monotonic() + MEMBER_TTL
            return await handler(event, data)
        with contextlib.suppress(Exception):
            await data["bot"].send_message(user.id, "❗ Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling:",
                                           reply_markup=sub_kb(need))
        if isinstance(event, CallbackQuery):
            with contextlib.suppress(Exception):
                await event.answer()
        return None


@router.callback_query(F.data == "check_sub")
async def check_sub(call: CallbackQuery):
    if await missing(call.bot, call.from_user.id):
        return await call.answer("❌ Hali obuna bo'lmadingiz!", show_alert=True)
    _ok_until[call.from_user.id] = time.monotonic() + MEMBER_TTL
    await call.answer("✅ Obuna tasdiqlandi!")
    with contextlib.suppress(Exception):
        await call.message.delete()
    from handlers.start import send_promo
    await send_promo(call.bot, call.from_user.id)


# ── /chanel — bosh admin ──────────────────────────────────────────────────
def panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[Btn(text="➕ Kanal qo'shish", callback_data="ch:add"),
                                                  Btn(text="📋 Ro'yxat", callback_data="ch:list")]])


@router.message(Command("chanel"), IsHeadAdmin())
async def cmd_panel(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer(f"📡 <b>Majburiy obuna</b>\n\n🔒 Doimiy kanal: {settings.permanent_channel}",
                     reply_markup=panel_kb())


@router.callback_query(F.data == "ch:add", IsHeadAdmin())
async def cb_add(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(ChannelFSM.channel)
    await call.message.answer("➕ Kanal yuboring: @kanal | t.me/kanal | -100xxxxxxxxxx\n"
                              "Bot o'sha kanalda admin bo'lishi shart.\n❌ Bekor qilish: /cancel")


@router.message(ChannelFSM.channel, IsHeadAdmin())
async def on_channel(msg: Message, state: FSMContext):
    if (msg.text or "").strip() == "/cancel":
        await state.clear()
        return await msg.answer("❌ Bekor qilindi.")
    ch = normalize(msg.text)
    if not ch:
        return await msg.answer("⚠️ Noto'g'ri format. @kanal | t.me/kanal | -100xxxxxxxxxx  (❌ /cancel)")
    await state.clear()
    if ch in await all_channels():
        return await msg.answer("⚠️ Bu kanal allaqachon ro'yxatda.")
    try:
        await db.upsert("sub_channels", {"channel": ch}, on_conflict="channel")
    except DBError as e:
        return await msg.answer(f"❌ Saqlanmadi: {html.escape(str(e))}")
    await extra_channels(force=True)
    _ok_until.clear()
    await msg.answer(f"✅ Qo'shildi: {ch}")


@router.callback_query(F.data == "ch:list", IsHeadAdmin())
async def cb_list(call: CallbackQuery):
    await call.answer()
    extra = await extra_channels(force=True)
    rows = [[Btn(text=f"🗑 {ch}", callback_data=f"ch:del:{ch}")] for ch in extra]
    await call.message.answer(f"🔒 Doimiy: {settings.permanent_channel}\n"
                              + ("O'chirish uchun bosing:" if extra else "Qo'shimcha kanal yo'q."),
                              reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)


@router.callback_query(F.data.startswith("ch:del:"), IsHeadAdmin())
async def cb_delete(call: CallbackQuery):
    ch = call.data[7:]
    await db.delete("sub_channels", channel=f"eq.{ch}")
    await extra_channels(force=True)
    await call.answer(f"🗑 O'chirildi: {ch}")
    with contextlib.suppress(Exception):
        await call.message.delete()
