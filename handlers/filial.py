"""Filiallar: viloyat -> filial, eng yaqin 3 ta filial.

Ma'lumot `branches` jadvalidan. Bosh admin /tahrir -> Filiallar orqali
o'zgartiradi. /filiallar hamma uchun ochiq (avval foydalanuvchiga "⛔" chiqardi).
"""
from __future__ import annotations

import contextlib
import html
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup)

from core import content
from core.menu import MENU_KB
from core.auth import is_admin
from core.db import DBError, db
from core.geo import distance_km, resolve_coords

logger = logging.getLogger(__name__)
router = Router()


class FilialFSM(StatesGroup):
    location = State()


def ikb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[Btn(text=t, callback_data=d) for t, d in r] for r in rows])


MAIN_KB = ikb([[("📋 Barcha filiallar", "br:list"), ("📍 Eng yaqin filial", "br:near")],
               [("🔙 Orqaga", "back_to_menu")]])
LOCATION_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📍 Lokatsiyamni yuborish", request_location=True)],
                                            [KeyboardButton(text="❌ Bekor qilish")]],
                                  resize_keyboard=True, one_time_keyboard=True)


async def regions() -> list[str]:
    return sorted({b["region"] for b in await content.branches() if b.get("region")})


async def coords_of(b: dict) -> tuple[float, float] | None:
    if b.get("lat") is not None and b.get("lng") is not None:
        return b["lat"], b["lng"]
    url = b.get("map_url_full") or b.get("map_url")
    coords = await resolve_coords(url) if url else None
    if coords:            # bir marta aniqlangan koordinata bazaga yoziladi
        with contextlib.suppress(DBError):
            await db.update("branches", {"lat": coords[0], "lng": coords[1]}, id=f"eq.{b['id']}")
        b["lat"], b["lng"] = coords
    return coords


async def branch_text(b: dict, full: bool = False) -> str:
    def line(label: str, key: str) -> str | None:
        return f"{label}: {html.escape(str(b[key]))}" if b.get(key) else None

    esc = lambda v: html.escape(str(v)) if v else "—"   # noqa: E731
    head = [f"🏢 <b>{esc(b.get('name'))}</b>", ""]
    if full:
        head += [f"🏙 Viloyat: {esc(b.get('region'))}", f"🏘 Tuman: {esc(b.get('district'))}"]
    body = [line("📍 Manzil", "address")]
    if full:
        body += ["", line("👤 Boshqaruvchi", "manager"), line("📱 Shaxsiy", "manager_phone"),
                 line("☎️ Filial tel", "office_phone"), ""]
    body += [line("📞 Qabulxona", "reception"), line("💳 Kredit bo'limi", "credit_dept"),
             line("📤 Unduruv", "collection_dept"), line("📊 Buxgalteriya", "accounting")]
    if full:
        body.append(line("👷 Mas'ul xodim", "responsible"))
    body += ["", f"📲 Call-markaz: <b>{await content.get('call_center')}</b>"]
    if b.get("internal_number"):
        num = html.escape(str(b["internal_number"]))
        body += [f"🔢 Ichki nomer: <b>{num}</b>", f"<i>(Qo'ng'iroq qiling va <b>{num}</b> ni tering)</i>"]
    url = b.get("map_url") or b.get("map_url_full")      # qisqa havola afzal
    if url:   # URL'da ' va & bo'lishi mumkin — ekranlanmasa Telegram matnni rad etadi
        body.append(f'\n🗺 <a href="{html.escape(url, quote=True)}">Google Maps</a>')
    return "\n".join(x for x in head + body if x is not None)


async def edit_or_send(call: CallbackQuery, text: str, markup: InlineKeyboardMarkup):
    await call.answer()
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            await call.message.delete()
        await call.message.answer(text, reply_markup=markup)


@router.message(Command("filiallar"))
async def cmd_branches(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer(f"📍 <b>Filiallar</b> ({len(await content.branches())} ta)", reply_markup=MAIN_KB)


@router.callback_query(F.data == "branches")
async def cb_branches(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await edit_or_send(call, "📍 <b>Filiallar</b>\n\nQuyidagilardan birini tanlang:", MAIN_KB)


@router.callback_query(F.data == "br:list")
async def cb_regions(call: CallbackQuery):
    regs = await regions()
    if not regs:
        return await call.answer("❌ Ma'lumot topilmadi", show_alert=True)
    btns = [(r, f"br:r:{i}") for i, r in enumerate(regs)]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)] + [[("🔙 Orqaga", "branches")]]
    await edit_or_send(call, f"🏙 <b>Viloyatni tanlang:</b>\n({len(await content.branches())} ta filial)", ikb(rows))


async def region_view(i: int) -> tuple[str, InlineKeyboardMarkup] | None:
    regs = await regions()
    if not 0 <= i < len(regs):
        return None
    items = [b for b in await content.branches() if b.get("region") == regs[i]]
    btns = [(b["name"], f"br:f:{b['id']}") for b in items]
    rows = [btns[j:j + 2] for j in range(0, len(btns), 2)] + [[("🔙 Orqaga", "br:list")]]
    return f"🏙 <b>{html.escape(regs[i])}</b> — {len(items)} ta filial\n\nFilialni tanlang:", ikb(rows)


@router.callback_query(F.data.startswith("br:r:"))
async def cb_region(call: CallbackQuery):
    view = await region_view(int(call.data[5:]))
    if not view:
        return await call.answer("❌ Topilmadi", show_alert=True)
    await edit_or_send(call, *view)


@router.callback_query(F.data.startswith("br:f:"))
async def cb_branch(call: CallbackQuery, bot: Bot, state: FSMContext):
    b = await content.branch(int(call.data[5:]))
    if not b:
        return await call.answer("❌ Filial topilmadi", show_alert=True)
    await call.answer()
    uid = call.from_user.id
    for mid in (await state.get_data()).get("br_msgs", []):
        with contextlib.suppress(Exception):
            await bot.delete_message(uid, mid)
    with contextlib.suppress(Exception):
        await call.message.delete()
    sent = []
    coords = await coords_of(b)
    if coords:
        sent.append((await bot.send_location(uid, latitude=coords[0], longitude=coords[1])).message_id)
    regs = await regions()
    back = f"br:back:{regs.index(b['region'])}" if b.get("region") in regs else "br:list"
    text, kb = await branch_text(b, full=is_admin(uid)), ikb([[("⬅️ Orqaga", back)]])
    try:
        msg = await bot.send_message(uid, text, reply_markup=kb, disable_web_page_preview=True)
    except Exception:  # noqa: BLE001 — matn buzilgan bo'lsa ham ma'lumot va tugma chiqsin
        logger.exception("Filial matni yuborilmadi (id=%s)", b.get("id"))
        msg = await bot.send_message(uid, text, reply_markup=kb, parse_mode=None,
                                     disable_web_page_preview=True)
    sent.append(msg.message_id)
    await state.update_data(br_msgs=sent)


@router.callback_query(F.data.startswith("br:back:"))
async def cb_back(call: CallbackQuery, bot: Bot, state: FSMContext):
    await call.answer()
    for mid in (await state.get_data()).get("br_msgs", []):
        with contextlib.suppress(Exception):
            await bot.delete_message(call.from_user.id, mid)
    await state.update_data(br_msgs=[])
    view = await region_view(int(call.data[8:]))
    text, markup = view or ("📍 <b>Filiallar</b>", MAIN_KB)
    await bot.send_message(call.from_user.id, text, reply_markup=markup)


# ── Eng yaqin filial ──────────────────────────────────────────────────────
@router.callback_query(F.data == "br:near")
async def cb_near(call: CallbackQuery, state: FSMContext):
    await state.set_state(FilialFSM.location)
    await call.answer()
    with contextlib.suppress(Exception):
        await call.message.edit_text("📍 <b>Eng yaqin filialni topish</b>\n\nLokatsiyangizni yuboring:")
    await call.message.answer("Quyidagi tugmani bosing 👇", reply_markup=LOCATION_KB)


@router.message(FilialFSM.location, F.location)
async def on_location(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer("🔍 Qidirilmoqda...", reply_markup=MENU_KB)   # bosh menyu tugmalari qaytadi
    lat, lng = msg.location.latitude, msg.location.longitude
    found = []
    for b in await content.branches():
        c = await coords_of(b)
        if c:
            found.append((distance_km(lat, lng, *c), b))
    found.sort(key=lambda x: x[0])
    if not found:
        return await msg.answer("❌ Filiallar koordinatasi aniqlanmadi.", reply_markup=ikb([[("🔙 Orqaga", "branches")]]))
    rows = [[(f"{b['name']} — {d:.1f} km", f"br:f:{b['id']}")] for d, b in found[:3]]
    await msg.answer("✅ <b>Eng yaqin 3 ta filial:</b>", reply_markup=ikb(rows + [[("🔙 Orqaga", "branches")]]))


@router.message(FilialFSM.location)
async def on_location_cancel(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer("Bekor qilindi.", reply_markup=MENU_KB)
    await msg.answer("📍 <b>Filiallar</b>", reply_markup=MAIN_KB)
