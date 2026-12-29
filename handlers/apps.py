"""Kompyuter dasturlari: Telegram orqali ro'yxatdan o'tish, bosh adminga xabar va tugmalar (core/apps.py, web/apps.py)."""
from __future__ import annotations

import html
import ipaddress
import logging
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import apps, runtime
from core.auth import IsHeadAdmin, is_head_admin
from core.config import settings

logger = logging.getLogger(__name__)
router = Router()
router.message.filter(IsHeadAdmin())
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
    outsider = d["ask"] == "auto"                       # xodim emas: sinov muddati ochildi, qolganini bosh admin belgilaydi
    await call.message.edit_text(f"✅ <b>{html.escape(a['title'])}</b> ulandi: {html.escape(d['pc'])}\n\nDasturga qayting, u o'zi ochiladi."
                                 + (f" Hozircha {a['trial_days']} kun ishlaydi, keyingi muddatni dastur egasi belgilaydi." if outsider else ""))
    await notify(f"✋ Xodim bo'lmagan odam ochdi: siz belgilamaguncha {a['trial_days']} kun ishlaydi" if outsider else "🆕 Dastur yangi kompyuterda ochildi", a, d, bot)


# ── Bosh adminga xabarlar ─────────────────────────────────────────────────
def keyboard(d: dict, ask: bool = False, days: int | None = None) -> InlineKeyboardMarkup:
    i, rows = d["id"], []
    if ask:                                             # promo so'rovi: tasdiqlansa kod dasturga o'zi boradi
        return InlineKeyboardMarkup(inline_keyboard=[
            [Btn(text=f"✅ Tasdiqlash ({apps.STANDARD} kun)", callback_data=f"app:code:{i}:{apps.STANDARD}")],
            [Btn(text=f"{n} kun", callback_data=f"app:code:{i}:{n}") for n in apps.DAYS if n != apps.STANDARD]
            + [Btn(text="Doimiy", callback_data=f"app:code:{i}:0")],
            [Btn(text="❌ Rad etish", callback_data=f"app:no:{i}"), Btn(text="🚫 Bloklash", callback_data=f"app:block:{i}")]])
    if days and days not in apps.DAYS:                  # xabarda yozilgan muddat
        rows.append([Btn(text=f"⏳ {days} kun", callback_data=f"app:days:{i}:{days}")])
    if not d["permanent"]:
        rows.append([Btn(text="✅ Doimiy ruxsat", callback_data=f"app:full:{i}")])
    rows.append([Btn(text=f"⏳ {n} kun", callback_data=f"app:days:{i}:{n}") for n in apps.DAYS])
    rows.append([Btn(text="🎟 Promo kod", callback_data=f"app:promo:{i}"),
                 Btn(text="🔓 Ochish", callback_data=f"app:open:{i}") if d["blocked"] else
                 Btn(text="🚫 Bloklash", callback_data=f"app:block:{i}")])
    if not is_head_admin(d["user_id"]):
        rows.append([Btn(text="📖 Qo'llanmani ochish / yopish", callback_data=f"app:guide:{i}")])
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


# ── IP yoki raqam bo'yicha qidirish ───────────────────────────────────────
@router.message(F.chat.type == "private", StateFilter(None), F.text, F.func(lambda m: len(m.text) <= 300 and m.text[0] != "/" and apps.parse_query(m.text)))
async def on_search(msg: Message):
    """Dastur egasiga IP ni yozib yuborishadi: bosh admin uni (yoki o'sha xabarning o'zini) botga tashlaydi va muddat yoki promo kod beradi."""
    ip, num, days = apps.parse_query(msg.text)
    found, same = await apps.search(ip, num)
    if not found:
        private = ip and not ipaddress.ip_address(ip).is_global
        return await msg.answer("🔎 Bunday kompyuter topilmadi.\n\n" + (
            "Bu ichki tarmoq manzili, internetda ko'rinadigani emas. " if private else "") +
            "Dasturning pastki qismidagi kompyuter raqami va IP manzilini nusxalab yuborishini so'rang. Dastur internetga ulangan holda kamida bir marta ochilgan bo'lishi kerak.")
    if len(found) == 1:
        d = found[0]
        title = "🔎 Topildi" if same else "⚠️ Raqam bo'yicha topildi, lekin bu IP dan hech qachon kirmagan"
        return await msg.answer(await apps.card(title, await apps.app(d["app_key"]), d), reply_markup=keyboard(d, days=days))
    lines, rows = [], []
    for d in found:
        who = apps.full_name(await apps.owner(d)) or "ro'yxatdan o'tmagan"
        lines.append(f"№{d['id']} <b>{html.escape(d['pc'] or 'nomsiz')}</b>, {html.escape(who)}\n{apps.label(d)}, oxirgi marta {apps.local(d['last_seen'])}")
        rows.append([Btn(text=f"№{d['id']} {d['pc'] or 'nomsiz'}, {who}"[:60], callback_data=f"app:show:{d['id']}" + (f":{days}" if days else ""))])
    await msg.answer(f"🔎 Bu IP dan {len(found)} ta kompyuter kirgan. Keraklisini tanlang:\n\n" + "\n\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


# ── Scoring qoidalari o'zgarishi ──────────────────────────────────────────
RULE_TITLES = {"wait": "✋ Bir kompyuterda qoidalar o'zgartirildi", "done": "✏️ Scoring qoidalari hamma joyda o'zgartirildi",
               "no": "❌ Tasdiqlanmadi: o'zgarish faqat o'sha kompyuterda qoldi", "undone": "↩️ Qoidalar eski holiga qaytarildi",
               "reset": "🧹 O'zgarish o'sha kompyuterda ham bekor qilindi"}


async def rules_card(i: str, st: str, changes: dict, a: dict, d: dict) -> tuple[str, InlineKeyboardMarkup]:
    rows = {"wait": [[Btn(text="✅ Hamma joyda o'zgartirish", callback_data=f"apprule:yes:{i}")],
                     [Btn(text="❌ Faqat o'z kompyuterida qolsin", callback_data=f"apprule:no:{i}")]],
            "no": [[Btn(text="🧹 U yerda ham bekor qilish", callback_data=f"apprule:reset:{i}")]],
            "done": [[Btn(text="↩️ Qaytarish", callback_data=f"apprule:undo:{i}")]]}.get(st, [])
    block = [] if d["blocked"] else [[Btn(text="🚫 Kompyuterni bloklash", callback_data=f"app:block:{d['id']}")]]
    note = "\n\nHozir faqat shu kompyuterda amal qiladi. Tasdiqlasangiz, hamma joyda o'zgaradi." if st == "wait" else ""
    return (f"{await apps.card(RULE_TITLES[st], a, d)}\n\n<b>O'zgarishlar</b>\n{apps.change_text(changes)}{note}",
            InlineKeyboardMarkup(inline_keyboard=rows + block))


async def notify_rules(i: str, st: str, changes: dict, a: dict, d: dict) -> None:
    if not runtime.bot or not settings.admin_id:
        raise RuntimeError("Bot hali ishga tushmagan")
    text, kb = await rules_card(i, st, changes, a, d)
    await runtime.bot.send_message(settings.admin_id, text, reply_markup=kb)


@router.callback_query(F.data.startswith("apprule:"))
async def on_rules(call: CallbackQuery, bot: Bot):
    _, action, i = call.data.split(":")
    try:
        r = await apps.decide_rules(i, action)
    except ValueError as e:
        return await call.answer(str(e), show_alert=True)
    await call.answer({"yes": "Tasdiqlandi, bir necha daqiqada hamma joyda kuchga kiradi", "no": "Faqat o'z kompyuterida qoldi", "undo": "Eski holiga qaytarildi",
                       "reset": "Bekor qilindi, bir necha daqiqada u yerda ham umumiy qoidalar ishlaydi"}[action])
    d = await apps.device(r["device"])
    a = await apps.app(d["app_key"]) if d else None
    if not a:
        return
    if action != "undo":
        await tell_user(bot, d, {"yes": "✅ Scoring qoidalariga kiritgan o'zgarishingiz tasdiqlandi, u hamma joyda kuchga kiradi.",
                                 "no": "❌ Scoring qoidalariga kiritgan o'zgarishingiz tasdiqlanmadi: u faqat sizning kompyuteringizda amal qiladi.",
                                 "reset": "🧹 Scoring qoidalariga kiritgan o'zgarishingiz bekor qilindi, umumiy qoidalar qaytdi."}[action])
    text, kb = await rules_card(i, r["st"], r["changes"], a, d)
    try:
        await call.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:                       # matn o'zgarmagan bo'lsa
        pass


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
    if action == "show":
        await call.answer()
        return await call.message.edit_text(await apps.card("🔎 Topildi", a, d), reply_markup=keyboard(d, days=n))
    if action == "guide":
        on = not (await apps.extras(d))[1]
        await apps.set_guide(d["id"], on)
        await call.answer("Qo'llanma ochildi: tugmasi dasturda bir necha daqiqada chiqadi" if on else "Qo'llanma yopildi")
        try:
            await call.message.edit_text(await apps.card("🖥 Kompyuter", a, d), reply_markup=keyboard(d))
        except TelegramBadRequest:
            pass
        return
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
        fresh = d["ask"] == "auto" or apps.state(d) != "trial"
        d = await apps.act(d["id"], action, n)
        await call.answer({"full": "Doimiy ruxsat berildi", "days": f"Muddat: bugundan {n} kun" if fresh else f"{n} kun qo'shildi", "block": "Bloklandi", "open": "Ochildi", "no": "Rad etildi"}[action])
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
