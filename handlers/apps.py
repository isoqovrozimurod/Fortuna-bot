"""Kompyuter dasturlari: Telegram orqali ro'yxatdan o'tish, bosh adminga xabar va tugmalar (core/apps.py, web/apps.py)."""
from __future__ import annotations

import html
import logging
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import apps, runtime
from core.auth import IsHeadAdmin
from core.config import settings

logger = logging.getLogger(__name__)
router = Router()
router.callback_query.filter(IsHeadAdmin())
user_router = Router()                                  # hamma uchun: dasturni akkauntga ulash
_waiting: dict[int, tuple[str, float]] = {}             # telefon tasdiqlashni kutayotganlar


# ── Dasturni Telegram akkauntiga ulash ────────────────────────────────────
def _code(text: str | None) -> str:
    arg = (text or "").partition(" ")[2].strip()
    return arg[len(apps.LINK_PREFIX):] if arg.startswith(apps.LINK_PREFIX) else ""


def remember(user_id: int, text: str | None) -> None:
    """Yangi odam dasturdagi havola bilan keldi: telefonini tasdiqlagach shu yerdan davom etadi."""
    if code := _code(text):
        _waiting[user_id] = (code, time.monotonic() + apps.LINK_MIN * 60)


async def resume(bot: Bot, user_id: int) -> bool:
    code, until = _waiting.pop(user_id, ("", 0.0))
    if not code or until < time.monotonic():
        return False
    await offer_link(bot, user_id, code)
    return True


async def offer_link(bot: Bot, user_id: int, code: str) -> None:
    """Avval kompyuterni ko'rsatib so'raydi: birov o'z havolasini boshqaga bosdirib, uning nomidan kira olmasin."""
    d = await apps.by_link(code)
    a = await apps.app(d["app_key"]) if d else None
    if not a:
        await bot.send_message(user_id, "⌛ Havola eskirgan. Kompyuterdagi dasturda <b>Telegram orqali kirish</b> tugmasini qayta bosing.")
        return
    await bot.send_message(
        user_id, f"💻 <b>{html.escape(a['title'])}</b> dasturiga kirish\n\n🖥 Kompyuter: <b>{html.escape(d['pc']) or 'nomsiz'}</b>\n"
                 f"🌐 IP manzil: <code>{html.escape(d['ip'])}</code>\n\nBu kompyuterni hozir siz ishlatyapsizmi?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[Btn(text="✅ Ha, meniki", callback_data=f"applink:{code}")],
                                                           [Btn(text="❌ Yo'q", callback_data="applink:")]]))


@user_router.message(CommandStart(deep_link=True, magic=F.args.startswith(apps.LINK_PREFIX)), F.chat.type == "private")
async def cmd_link(msg: Message, bot: Bot):
    await offer_link(bot, msg.from_user.id, _code(msg.text))


@user_router.callback_query(F.data.startswith("applink:"))
async def cb_link(call: CallbackQuery, bot: Bot):
    code = call.data.partition(":")[2]
    if not code:
        await call.answer()
        return await call.message.edit_text("❌ Bekor qilindi. Kompyuter ulanmadi.")
    d = await apps.link(code, call.from_user.id)
    if not d:
        await call.answer()
        return await call.message.edit_text("⌛ Havola eskirgan yoki ishlatilgan. Dasturda <b>Telegram orqali kirish</b> tugmasini qayta bosing.")
    a = await apps.app(d["app_key"])
    await call.answer("Ulandi")
    waits = d["ask"] == "wait"                          # xodim emas: bosh admin tasdiqlamaguncha ochilmaydi
    await call.message.edit_text(f"✅ <b>{html.escape(a['title'])}</b> ulandi: {html.escape(d['pc'])}\n\n" + (
        "Siz xodimlar ro'yxatida yo'qsiz, shuning uchun so'rovingiz dastur egasiga yuborildi. Tasdiqlansa, promo kod dasturning o'zida chiqadi."
        if waits else "Dasturga qayting, u o'zi ochiladi."))
    await notify("✋ Xodim bo'lmagan odam ruxsat so'rayapti" if waits else "🆕 Dastur yangi kompyuterda ochildi", a, d, bot, waits)


# ── Bosh adminga xabarlar ─────────────────────────────────────────────────
def keyboard(d: dict, ask: bool = False) -> InlineKeyboardMarkup:
    i, rows = d["id"], []
    if ask:                                             # promo so'rovi: tasdiqlansa kod dasturga o'zi boradi
        return InlineKeyboardMarkup(inline_keyboard=[
            [Btn(text=f"✅ Tasdiqlash ({apps.STANDARD} kun)", callback_data=f"app:code:{i}:{apps.STANDARD}")],
            [Btn(text=f"{n} kun", callback_data=f"app:code:{i}:{n}") for n in apps.DAYS if n != apps.STANDARD]
            + [Btn(text="Doimiy", callback_data=f"app:code:{i}:0")],
            [Btn(text="❌ Rad etish", callback_data=f"app:no:{i}"), Btn(text="🚫 Bloklash", callback_data=f"app:block:{i}")]])
    if not d["permanent"]:
        rows.append([Btn(text="✅ Doimiy ruxsat", callback_data=f"app:full:{i}")])
    rows.append([Btn(text=f"⏳ {n} kun", callback_data=f"app:days:{i}:{n}") for n in apps.DAYS])
    rows.append([Btn(text="🎟 Promo kod", callback_data=f"app:promo:{i}"),
                 Btn(text="🔓 Ochish", callback_data=f"app:open:{i}") if d["blocked"] else
                 Btn(text="🚫 Bloklash", callback_data=f"app:block:{i}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def code_keyboard(d: dict, code: str) -> InlineKeyboardMarkup:
    """Kod berilgandan keyin: uni to'xtatish yoki cho'zish ham shu xabarda."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text=f"➕ {apps.STANDARD} kun cho'zish", callback_data=f"appcode:more:{code}")],
        [Btn(text="⛔️ Kodni faolsizlantirish", callback_data=f"appcode:off:{code}")], *keyboard(d).inline_keyboard])


def promo_keyboard(i: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text=f"{n} kun", callback_data=f"app:code:{i}:{n}") for n in apps.DAYS],
        [Btn(text="Doimiy", callback_data=f"app:code:{i}:0"), Btn(text="⬅️ Orqaga", callback_data=f"app:back:{i}")]])


async def notify(title: str, a: dict, d: dict, bot: Bot | None = None, ask: bool = False) -> None:
    bot = bot or runtime.bot
    if bot and settings.admin_id:
        await bot.send_message(settings.admin_id, await apps.card(title, a, d), reply_markup=keyboard(d, ask))


async def expire_job(bot: Bot) -> None:
    """Muddati tugaganlar haqida xabar (umumiy ishlar servisi, har 15 daqiqada)."""
    for d in await apps.take_expired():
        a = await apps.app(d["app_key"])
        if a:
            await notify("⌛ Ruxsat muddati tugadi", a, d, bot)


async def tell_user(bot: Bot, d: dict, text: str) -> None:
    """So'rov javobi odamning o'ziga ham boradi (u shu botni ochmagan bo'lsa, dasturda baribir ko'rinadi)."""
    try:
        if d["user_id"]:
            await bot.send_message(d["user_id"], text)
    except Exception as e:  # noqa: BLE001
        logger.info("Foydalanuvchiga xabar bormadi (%s): %s", d["user_id"], e)


@router.callback_query(F.data.startswith("app:"))
async def on_button(call: CallbackQuery, bot: Bot):
    _, action, i, *rest = call.data.split(":")
    n = int(rest[0]) if rest else None
    d = await apps.device(int(i))
    a = await apps.app(d["app_key"]) if d else None
    if not a:
        return await call.answer("Bu kompyuter ro'yxatda yo'q.", show_alert=True)
    if action in ("promo", "back"):
        await call.answer()
        return await call.message.edit_reply_markup(reply_markup=promo_keyboard(d["id"]) if action == "promo" else keyboard(d))
    code = ""
    title, name, where = "🖥 Kompyuter", html.escape(a["title"]), html.escape(d["pc"])
    if action == "code":
        code = await apps.make_promo(d["app_key"], n or None, d["id"])
        term = f"{n} kun" if n else "doimiy"
        await call.answer("Tasdiqlandi, kod dasturga yuborildi")
        title = f"✅ Promo kod yuborildi: {term}"
        await tell_user(bot, d, f"✅ <b>{name}</b> uchun so'rovingiz tasdiqlandi ({where}, {term}).\n\nPromo kod dasturning o'zida chiqdi: <code>{code}</code>\n"
                                "Dasturda <b>Faollashtirish</b> tugmasini bosing.")
        d = await apps.device(d["id"])
    else:
        d = await apps.act(d["id"], action, n)
        await call.answer({"full": "Doimiy ruxsat berildi", "days": f"{n} kun qo'shildi", "block": "Bloklandi", "open": "Ochildi", "no": "Rad etildi"}[action])
        if action == "no":
            title = "❌ Promo so'rovi rad etildi"
            await tell_user(bot, d, f"❌ <b>{name}</b> uchun promo kod so'rovingiz rad etildi ({where}).")
    try:
        await call.message.edit_text(await apps.card(title, a, d), reply_markup=code_keyboard(d, code) if code else keyboard(d))
    except TelegramBadRequest:                       # matn o'zgarmagan bo'lsa
        pass


@router.callback_query(F.data.startswith("appcode:"))
async def on_code(call: CallbackQuery):
    _, action, code = call.data.split(":")
    try:
        p = await apps.promo_act(code, action)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    if action == "off":
        text = "Kod faolsizlantirildi" + (", kompyuterdagi ruxsat ham to'xtadi" if p["used_at"] else "")
    else:
        text = f"{apps.STANDARD} kun qo'shildi" + ("" if p["used_at"] else f": kodni {apps.local(p['expires_at'])} gacha kiritsa bo'ladi")
    await call.answer(text, show_alert=True)
    d = await apps.device(p["used_by"] or p["device_id"])
    a = await apps.app(p["app_key"])
    try:
        await call.message.edit_text(await apps.card(("⛔️ " if action == "off" else "➕ ") + text, a, d), reply_markup=code_keyboard(d, p["code"]))
    except TelegramBadRequest:
        pass
