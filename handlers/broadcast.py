"""/broadcast — barcha faol foydalanuvchilarga ommaviy xabar (faqat bosh admin).
/telefon   — telefon raqamini kiritmaganlarga «Raqamni ulashish» tugmasini yuborish.

Tuzatildi / soddalashtirildi:
  • Har qanday kontent (matn, rasm, video, fayl, ovoz, lokatsiya…) copy_message bilan
    yuboriladi — formatlash saqlanadi, HTML-parse xatolari bo'lmaydi.
  • t.me/kanal/123 havolasi — post forward qilinadi (avvalgidek).
  • TelegramRetryAfter (flood) — kutib qayta urinadi, foydalanuvchi "yo'qolmaydi".
  • Holatlar (Faol/Bloklagan) bazaga bir martada yoziladi.
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import users
from core.auth import IsHeadAdmin, is_admin
from core.db import db, kv_get, kv_set
from handlers.start import PHONE_KB

logger = logging.getLogger(__name__)
router = Router()
router.message.filter(IsHeadAdmin())
router.callback_query.filter(IsHeadAdmin())
_asking = asyncio.Lock()


class BroadcastFSM(StatesGroup):
    collecting = State()
    confirming = State()


def parse_tg_link(text: str) -> tuple[str | int | None, int | None]:
    text = (text or "").strip()
    if m := re.fullmatch(r"(?:https?://)?t\.me/c/(\d+)/(\d+)/?", text):
        return int("-100" + m.group(1)), int(m.group(2))
    if m := re.fullmatch(r"(?:https?://)?t\.me/([A-Za-z0-9_]{4,})/(\d+)/?", text):
        return "@" + m.group(1), int(m.group(2))
    return None, None


COLLECT_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="✅ Tayyor", callback_data="bc_preview")],
                                                   [Btn(text="❌ Bekor qilish", callback_data="bc_cancel")]])
CONFIRM_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="✅ Yuborish", callback_data="bc_send"),
                                                    Btn(text="❌ Bekor qilish", callback_data="bc_cancel")]])


@router.message(Command("broadcast"))
async def cmd_broadcast(msg: Message, state: FSMContext):
    await state.clear()
    await state.set_state(BroadcastFSM.collecting)
    await state.update_data(items=[])
    count = len(await users.active_ids())
    await msg.answer(f"📢 <b>Ommaviy xabar</b>\n\n👥 Faol foydalanuvchilar: <b>{count}</b>\n\n"
                     "Yuboriladigan xabarlarni ketma-ket jo'nating (matn, rasm, video, fayl, lokatsiya…)\n"
                     "yoki Telegram post havolasini (t.me/kanal/123).\n\nTayyor bo'lgach — ✅ <b>Tayyor</b>.",
                     reply_markup=COLLECT_KB)


@router.message(BroadcastFSM.collecting, ~F.text.startswith("/"))
async def collect(msg: Message, state: FSMContext):
    items = (await state.get_data()).get("items", [])
    chat, mid = parse_tg_link(msg.text or "")
    items.append({"forward": True, "chat": chat, "id": mid} if chat else
                 {"forward": False, "chat": msg.chat.id, "id": msg.message_id})
    await state.update_data(items=items)
    await msg.answer(f"✅ Qo'shildi. Jami: <b>{len(items)}</b> ta.", reply_markup=COLLECT_KB)


async def send_items(bot: Bot, chat_id: int, items: list[dict]) -> None:
    for it in items:
        for _ in range(3):
            try:
                if it["forward"]:
                    await bot.forward_message(chat_id, it["chat"], it["id"])
                else:
                    await bot.copy_message(chat_id, it["chat"], it["id"])
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
        else:                       # uch marta ham bo'lmadi — "yuborildi" deb sanalmasin
            raise RuntimeError("flood")
        await asyncio.sleep(0.04)


@router.callback_query(BroadcastFSM.collecting, F.data == "bc_preview")
async def preview(call: CallbackQuery, state: FSMContext, bot: Bot):
    items = (await state.get_data()).get("items", [])
    if not items:
        return await call.answer("❌ Hech narsa qo'shilmadi!", show_alert=True)
    await call.answer()
    await call.message.edit_text("👁 <b>Ko'rib chiqish (faqat sizga):</b>")
    try:
        await send_items(bot, call.from_user.id, items)
    except TelegramBadRequest as e:
        return await call.message.answer(f"⚠️ Xabar yuborilmadi: {html.escape(str(e))}\nYopiq kanal posti bo'lsa — bot o'sha "
                                         "kanalda admin bo'lishi kerak. Qaytadan /broadcast.")
    count = len(await users.active_ids())
    await state.set_state(BroadcastFSM.confirming)
    await call.message.answer(f"📢 Yuqoridagilar <b>{count}</b> ta faol foydalanuvchiga yuboriladi. Tasdiqlaysizmi?",
                              reply_markup=CONFIRM_KB)


async def deliver(ids: list[int], send_one, status: Message) -> list[int]:
    """Har biriga send_one(uid); jarayonni status xabarida ko'rsatadi, bloklaganlarni belgilaydi.
    Qaytaradi: xabar yetib borganlar."""
    ok: list[int] = []
    changes: dict[int, str] = {}
    for i, uid in enumerate(ids, 1):
        try:
            await send_one(uid)
            ok.append(uid)
        except TelegramForbiddenError:
            changes[uid] = "Bloklagan"
        except Exception as e:  # noqa: BLE001
            logger.warning("Ommaviy xabar xato (%s): %s", uid, e)
        if i % 50 == 0:
            with contextlib.suppress(Exception):
                await status.edit_text(f"⏳ Yuborilmoqda... {i} / {len(ids)}")
    if changes:
        try:
            await users.set_status(changes)
        except Exception as e:  # noqa: BLE001
            logger.error("Holatlarni yozib bo'lmadi: %s", e)
    with contextlib.suppress(Exception):      # status xabari o'chirilgan bo'lsa ham natija qaytadi va yoziladi
        await status.edit_text(f"✅ <b>Yuborildi!</b>\n\n👥 Jami: {len(ids)}\n✅ Muvaffaqiyatli: {len(ok)}\n"
                               f"❌ Bloklagan / xato: {len(ids) - len(ok)}")
    return ok


@router.callback_query(BroadcastFSM.confirming, F.data == "bc_send")
async def send(call: CallbackQuery, state: FSMContext, bot: Bot):
    items = (await state.get_data()).get("items", [])
    await state.clear()
    if not items:                  # tugma ikki marta bosilgan: birinchisi yuborayapti
        return await call.answer()
    ids = await users.active_ids()
    if not ids:
        return await call.answer("❌ Foydalanuvchilar topilmadi!", show_alert=True)
    await call.answer()
    status = await call.message.edit_text(f"⏳ Yuborilmoqda... 0 / {len(ids)}")
    await deliver(ids, lambda uid: send_items(bot, uid, items), status)


# ── /telefon — raqamini kiritmaganlardan so'rash ──────────────────────────
PHONE_ASK = ("📱 <b>Telefon raqamingizni tasdiqlang</b>\n\nBotning barcha bo'limlari (kredit turlari, kalkulyator, "
             "filiallar) ochilishi uchun pastdagi «📱 Raqamni ulashish» tugmasini bosing.")
PHONE_PAUSE = 7 * 86400            # bir odamdan haftada bir martadan ko'p so'ralmaydi (ikkala bot bo'yicha)


async def phone_targets() -> tuple[list[int], dict[str, int]]:
    """(shu botda faol, raqami yo'q va oxirgi haftada so'ralmaganlar; kimdan qachon so'ralgani)."""
    asked = {k: v for k, v in (await kv_get("phone_asked", {}) or {}).items() if time.time() - v < PHONE_PAUSE}
    rows = await db.select_all("bot_users", select="id", order="id.asc", **{"or": "(phone.is.null,phone.eq.)"})
    empty = {r["id"] for r in rows}
    ids = [u for u in await users.active_ids() if u in empty and str(u) not in asked and not is_admin(u)]
    return ids, asked


@router.message(Command("telefon"), F.chat.type == "private")
async def cmd_phone(msg: Message):
    ids, asked = await phone_targets()
    no_phone = [s for s in await db.select_all("staff", status="eq.Faol") if not (s.get("phone") or "").strip()]
    names = ", ".join(html.escape(f"{s.get('first_name') or ''} {s.get('last_name') or ''}".strip()) for s in no_phone)
    text = (f"📱 <b>Telefon raqami kiritilmaganlar</b>\n\n👥 Shu botda so'rash mumkin: <b>{len(ids)}</b> ta\n"
            f"⏳ Oxirgi 7 kunda so'ralgan: {len(asked)} ta\n🛡 Xodimlar: {names or 'hammasida bor ✅'}")
    if not ids:
        return await msg.answer(text)
    await msg.answer(f"{text}\n\n<b>Ularga shu xabar boradi:</b>\n<blockquote>{PHONE_ASK}</blockquote>",
                     reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                         Btn(text=f"✅ {len(ids)} kishiga yuborish", callback_data="tel_send"),
                         Btn(text="❌ Bekor qilish", callback_data="bc_cancel")]]))


@router.callback_query(F.data == "tel_send")
async def send_phone_ask(call: CallbackQuery, bot: Bot):
    if _asking.locked():
        return await call.answer("⏳ Allaqachon yuborilmoqda", show_alert=True)
    async with _asking:
        await call.answer()
        ids, asked = await phone_targets()
        status = await call.message.edit_text(f"⏳ Yuborilmoqda... 0 / {len(ids)}")

        async def ask(uid: int) -> None:
            for _ in range(3):
                try:
                    await bot.send_message(uid, PHONE_ASK, reply_markup=PHONE_KB)
                    break
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
            else:
                raise RuntimeError("flood")
            asked[str(uid)] = int(time.time())
            if len(asked) % 25 == 0:            # bot qayta ishga tushsa ham takror yuborilmasin
                await kv_set("phone_asked", asked)
            await asyncio.sleep(0.05)

        await deliver(ids, ask, status)
        await kv_set("phone_asked", asked)


@router.callback_query(F.data == "bc_cancel")
async def cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer("Bekor qilindi.")
    await call.message.edit_text("❌ Bekor qilindi.")
