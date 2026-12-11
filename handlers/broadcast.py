"""/broadcast — barcha faol foydalanuvchilarga ommaviy xabar (faqat bosh admin).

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
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import users
from core.auth import IsHeadAdmin

logger = logging.getLogger(__name__)
router = Router()
router.message.filter(IsHeadAdmin())
router.callback_query.filter(IsHeadAdmin())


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


@router.message(BroadcastFSM.collecting)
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
        return await call.message.answer(f"⚠️ Xabar yuborilmadi: {e}\nYopiq kanal posti bo'lsa — bot o'sha "
                                         "kanalda admin bo'lishi kerak. Qaytadan /broadcast.")
    count = len(await users.active_ids())
    await state.set_state(BroadcastFSM.confirming)
    await call.message.answer(f"📢 Yuqoridagilar <b>{count}</b> ta faol foydalanuvchiga yuboriladi. Tasdiqlaysizmi?",
                              reply_markup=CONFIRM_KB)


@router.callback_query(BroadcastFSM.confirming, F.data == "bc_send")
async def send(call: CallbackQuery, state: FSMContext, bot: Bot):
    items = (await state.get_data()).get("items", [])
    await state.clear()
    ids = await users.active_ids()
    if not ids:
        return await call.answer("❌ Foydalanuvchilar topilmadi!", show_alert=True)
    await call.answer()
    status = await call.message.edit_text(f"⏳ Yuborilmoqda... 0 / {len(ids)}")
    ok = fail = 0
    changes: dict[int, str] = {}
    for i, uid in enumerate(ids, 1):
        try:
            await send_items(bot, uid, items)
            ok += 1
        except TelegramForbiddenError:
            fail += 1
            changes[uid] = "Bloklagan"
        except Exception as e:  # noqa: BLE001
            fail += 1
            logger.warning("Broadcast xato (%s): %s", uid, e)
        if i % 50 == 0:
            with contextlib.suppress(Exception):
                await status.edit_text(f"⏳ Yuborilmoqda... {i} / {len(ids)}")
    if changes:
        try:
            await users.set_status(changes)
        except Exception as e:  # noqa: BLE001
            logger.error("Holatlarni yozib bo'lmadi: %s", e)
    await status.edit_text(f"✅ <b>Yuborildi!</b>\n\n👥 Jami: {len(ids)}\n✅ Muvaffaqiyatli: {ok}\n"
                           f"❌ Bloklagan / xato: {fail}")


@router.callback_query(F.data == "bc_cancel")
async def cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer("Bekor qilindi.")
    await call.message.edit_text("❌ Ommaviy xabar bekor qilindi.")
