"""/start, bosh menyu, bog'lanish va telefon raqamni tasdiqlash.

Matnlar (manzil, telefonlar, ish vaqti) bazadan olinadi — /tahrir ->
"Matn va kontaktlar" orqali o'zgartiriladi.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup)

from core import content, media, menu, referral, users
from core.auth import is_admin
from core.db import DBError, db
from handlers import apps

logger = logging.getLogger(__name__)
router = Router()
# Bosh menyu tugmalari: boshqa routerlardan oldin ulanadi (main.py), shunda kalkulyator yoki
# boshqa so'rov ochiq turganda ham tugma bosilsa, matn o'sha so'rovga javob bo'lib ketmaydi.
menu_router = Router()
menu_router.message.filter(F.chat.type == "private")

# Eski xabarlardagi inline bosh menyu tugmalari (credit_types, contact, free_calc, branches) ishlashda davom etadi.
MAIN_KB = menu.MENU_KB
BACK_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="⬅️ Ortga", callback_data="back_to_menu")]])


async def send_promo(bot: Bot, chat_id: int) -> None:
    text = await content.promo_text()
    kb = MAIN_KB if chat_id > 0 else None        # guruhda pastki klaviatura hammaga chiqib qolmasin
    if len(text) <= 1024 and await media.send(bot, chat_id, "promo", caption=text,
                                              reply_markup=kb, fallback="fortuna.jpg"):
        return
    with contextlib.suppress(Exception):
        await bot.send_message(chat_id, text, reply_markup=kb)


@menu_router.message(F.text == menu.CREDITS)
async def menu_credits(msg: Message, bot: Bot, state: FSMContext):
    from handlers import products
    await state.clear()
    await products.send_menu(bot, msg.chat.id)


@menu_router.message(F.text == menu.CONTACT)
async def menu_contact(msg: Message, bot: Bot, state: FSMContext):
    await state.clear()
    await send_contact(bot, msg.chat.id)


@menu_router.message(F.text == menu.CALC)
async def menu_calc(msg: Message, state: FSMContext):
    from handlers import products
    await products.start_free_calc(msg, state, msg.from_user.id)


@menu_router.message(F.text == menu.BRANCHES)
async def menu_branches(msg: Message, state: FSMContext):
    from handlers import filial
    await filial.cmd_branches(msg, state)


@router.message(Command("start"))
async def cmd_start(msg: Message, bot: Bot, state: FSMContext):
    await state.clear()
    await send_promo(bot, msg.chat.id)


@router.callback_query(F.data == "back_to_menu")
async def cb_back(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await call.answer()
    with contextlib.suppress(Exception):
        await call.message.delete()
    await send_promo(bot, call.from_user.id)


async def send_contact(bot: Bot, chat_id: int) -> None:
    loc = await content.office_location()
    if loc:
        with contextlib.suppress(Exception):
            await bot.send_location(chat_id, latitude=loc[0], longitude=loc[1])
    await bot.send_message(chat_id, await content.contact_text(), reply_markup=BACK_KB)


@router.callback_query(F.data == "contact")
async def cb_contact(call: CallbackQuery, bot: Bot):
    await call.answer()
    await send_contact(bot, call.from_user.id)


@router.message(Command("manzil"))
async def cmd_contact(msg: Message, bot: Bot):
    await send_contact(bot, msg.chat.id)


# ── Telefon raqamni tasdiqlash ────────────────────────────────────────────
PHONE_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Raqamni ulashish", request_contact=True)]],
                               resize_keyboard=True, one_time_keyboard=True)
PROMPT = ("📱 <b>Botdan foydalanish uchun telefon raqamingizni tasdiqlang.</b>\n\n"
          "Quyidagi tugmani bosib, raqamingizni ulashing:")
PROMPT_COOLDOWN = 10
_last_prompt: dict[int, float] = {}
_locks: dict[int, asyncio.Lock] = {}


class PhoneGateMiddleware(BaseMiddleware):
    """Shaxsiy chatda telefon tasdiqlanmaguncha handlerlarga o'tkazmaydi.
    Guruhlar, adminlar va kontakt xabarining o'zi tekshirilmaydi.
    Baza ishlamasa — bloklamaydi (users.has_phone True qaytaradi)."""

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        msg = event if isinstance(event, Message) else getattr(event, "message", None)
        if (user is None or user.is_bot or msg is None or msg.chat.type != "private"
                or is_admin(user.id) or (isinstance(event, Message) and event.contact)):
            return await handler(event, data)
        # Handler try'dan tashqarida: uning xatosi bu yerda ushlansa, handler ikkinchi marta ishlab ketardi
        async with _locks.setdefault(user.id, asyncio.Lock()):
            if await self._allowed(user, event, data["bot"]):
                return await handler(event, data)
        if isinstance(event, CallbackQuery):
            with contextlib.suppress(Exception):
                await event.answer()
        return None

    @staticmethod
    async def _allowed(user, event, bot: Bot) -> bool:
        try:
            if await users.has_phone(user.id):
                return True
            await users.touch(user)
            if isinstance(event, Message) and (event.text or "").startswith("/start "):
                await referral.capture(user, event.text)     # yangi odam taklif havolasi bilan keldi
                apps.remember(user.id, event.text)           # yoki kompyuter dasturidan: raqamdan keyin davom etadi
            now = time.monotonic()
            if now - _last_prompt.get(user.id, 0.0) >= PROMPT_COOLDOWN:
                _last_prompt[user.id] = now
                with contextlib.suppress(Exception):
                    await bot.send_message(user.id, PROMPT, reply_markup=PHONE_KB)
            return False
        except Exception as e:  # noqa: BLE001 — middleware botni to'xtatmasin
            logger.error("phone_gate xato — o'tkazib yuborildi: %s", e)
            return True


# Adminning kontaktlari bu yerda ushlanmaydi (/xabar ichida kontakt tanlash uchun)
@router.message(F.chat.type == "private", F.contact, F.from_user.func(lambda u: not is_admin(u.id)))
async def on_contact(msg: Message, bot: Bot):
    contact, user = msg.contact, msg.from_user
    if contact.user_id != user.id:        # Telegram'i yo'q odamning kontaktida user_id umuman bo'lmaydi
        return await msg.answer("⚠️ Bu sizning raqamingiz emas. Iltimos, pastdagi «📱 Raqamni ulashish» tugmasi orqali "
                                "<b>faqat o'zingizning</b> raqamingizni yuboring.", reply_markup=PHONE_KB)
    async with _locks.setdefault(user.id, asyncio.Lock()):
        phone = "+" + (contact.phone_number or "").lstrip("+")
        await users.touch(user, phone=phone)
        with contextlib.suppress(DBError):      # xodim bo'lsa — xodimlar ro'yxatidagi bo'sh raqam ham to'ladi
            await db.update("staff", {"phone": phone}, id=f"eq.{user.id}", **{"or": "(phone.is.null,phone.eq.)"})
        users.mark_phone(user.id)
        _last_prompt.pop(user.id, None)
    await msg.answer("✅ <b>Raqamingiz tasdiqlandi!</b>", reply_markup=MAIN_KB)
    await referral.confirm(bot, user)
    if await apps.resume(bot, user.id):
        return
    await send_promo(bot, user.id)
