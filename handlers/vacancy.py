"""Vakansiyalar: /vakansiya — hamma uchun ko'rish; /job — bosh admin qo'shadi/tahrirlaydi/o'chiradi.

Avval vakansiyalar.json faylida edi (Render/Koyeb qayta ishga tushganda o'chib ketardi).
Endi `vacancies` jadvalida; rasm media ombori kanalida saqlanadi (ikkala bot ham ko'ra oladi).
"""
from __future__ import annotations

import html
import contextlib
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import media
from core.auth import IsHeadAdmin
from core.db import DBError, db

logger = logging.getLogger(__name__)
router = Router()
admin = Router()                                  # faqat bosh admin
admin.message.filter(IsHeadAdmin())
admin.callback_query.filter(IsHeadAdmin())
router.include_router(admin)


class VacFSM(StatesGroup):
    photo = State()
    text = State()


def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[Btn(text=t, callback_data=d) for t, d in row] for row in rows])


async def send_vacancy(bot: Bot, chat_id: int, v: dict, markup=None) -> None:
    text = v["text"]
    if v.get("media_id") and len(text) <= 1024 and await media.send(
            bot, chat_id, "", caption=text, reply_markup=markup, media_id=v["media_id"]):
        return
    await bot.send_message(chat_id, text, reply_markup=markup)


@router.message(Command("vakansiya"))
async def cmd_list(msg: Message, bot: Bot):
    try:
        rows = await db.select("vacancies", order="id.desc")
    except DBError:
        return await msg.answer("❗ Hozir vakansiyalarni olib bo'lmadi. Birozdan so'ng urinib ko'ring.")
    if not rows:
        return await msg.answer("❌ Hozircha vakansiya yo'q.")
    for v in rows:
        await send_vacancy(bot, msg.chat.id, v)


# ── Bosh admin ────────────────────────────────────────────────────────────
@admin.message(Command("job"))
async def cmd_job(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer("💼 <b>Vakansiyalar</b>", reply_markup=kb([("➕ Qo'shish", "vac:add")], [("📋 Ro'yxat", "vac:list")]))


@admin.callback_query(F.data == "vac:list")
async def cb_list(call: CallbackQuery, bot: Bot):
    await call.answer()
    rows = await db.select("vacancies", order="id.desc")
    if not rows:
        return await call.message.answer("❌ Hozircha vakansiya yo'q.")
    for v in rows:
        await send_vacancy(bot, call.from_user.id, v,
                           kb([("✏️ Tahrirlash", f"vac:edit:{v['id']}"), ("🗑 O'chirish", f"vac:del:{v['id']}")]))


@admin.callback_query(F.data.startswith("vac:del:"))
async def cb_delete(call: CallbackQuery):
    vid = call.data.split(":")[2]
    await call.answer()
    await call.message.answer("🗑 Shu vakansiya o'chirilsinmi?",
                              reply_markup=kb([("✅ Ha, o'chirish", f"vac:rm:{vid}"), ("❌ Yo'q", "vac:no")]))


@admin.callback_query(F.data.startswith("vac:rm:"))
async def cb_remove(call: CallbackQuery):
    await db.delete("vacancies", id=f"eq.{call.data.split(':')[2]}")
    await call.answer("O'chirildi")
    with contextlib.suppress(Exception):
        await call.message.edit_text("🗑 Vakansiya o'chirildi.")


@admin.callback_query(F.data == "vac:no")
async def cb_no(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer()
    with contextlib.suppress(Exception):
        await call.message.edit_text("❌ Bekor qilindi.")


@admin.callback_query(F.data == "vac:add")
@admin.callback_query(F.data.startswith("vac:edit:"))
async def cb_add_or_edit(call: CallbackQuery, state: FSMContext):
    await call.answer()
    vid = int(call.data.split(":")[2]) if call.data.startswith("vac:edit:") else None
    await state.set_state(VacFSM.photo)
    await state.update_data(vid=vid)
    skip = "⏭ Rasmni o'zgartirmaslik" if vid else "⏭ Rasmsiz"
    await call.message.answer("📸 Vakansiya rasmini yuboring yoki o'tkazib yuboring:",
                              reply_markup=kb([(skip, "vac:skip")], [("❌ Bekor", "vac:no")]))


async def ask_text(msg: Message, state: FSMContext):
    data = await state.get_data()
    await state.set_state(VacFSM.text)
    extra = ""
    if data.get("vid"):
        rows = await db.select("vacancies", select="text", id=f"eq.{data['vid']}")
        extra = f"\n\n<b>Hozirgi matn:</b>\n{rows[0]['text']}" if rows else ""
    markup = kb([("⏭ Matnni o'zgartirmaslik", "vac:keep")], [("❌ Bekor", "vac:no")]) if data.get("vid") else \
        kb([("❌ Bekor", "vac:no")])
    await msg.answer(f"✍️ Vakansiya matnini yuboring:{extra}", reply_markup=markup)


@admin.message(VacFSM.photo, F.photo | F.video)
async def on_photo(msg: Message, bot: Bot, state: FSMContext):
    try:
        row = await media.store(bot, msg, "vakansiya")
    except Exception as e:  # noqa: BLE001
        return await msg.answer(f"❗ Rasm saqlanmadi: {html.escape(str(e))}\nRasmsiz davom etish uchun «⏭» ni bosing.")
    await state.update_data(media_id=row["id"] if row else None)
    await ask_text(msg, state)


@admin.callback_query(VacFSM.photo, F.data == "vac:skip")
async def on_skip_photo(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await ask_text(call.message, state)


async def save(state: FSMContext, text: str | None) -> str:
    data = await state.get_data()
    await state.clear()
    values = {k: v for k, v in (("text", text), ("media_id", data.get("media_id"))) if v is not None}
    if data.get("vid"):
        if values:
            await db.update("vacancies", values, id=f"eq.{data['vid']}")
        return "✅ Vakansiya yangilandi."
    await db.insert("vacancies", values)
    return "✅ Vakansiya saqlandi. Ko'rish: /vakansiya"


@admin.message(VacFSM.text, F.text, ~F.text.startswith("/"))
async def on_text(msg: Message, state: FSMContext):
    await msg.answer(await save(state, msg.html_text))


@admin.callback_query(VacFSM.text, F.data == "vac:keep")
async def on_keep_text(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await call.message.answer(await save(state, None))
