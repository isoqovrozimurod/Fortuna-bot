"""Kredit turlari, kredit kartasi va kalkulyator.

Avval 9 ta deyarli bir xil fayl edi (pensiya.py, oila.py, ...) va
calculator.py dagi qattiq yozilgan CFG. Endi hammasi `products` jadvalidan
olinadi — bosh admin /tahrir orqali o'zgartiradi yoki yangi tur qo'shadi.

/kredit — erkin kalkulyator (istalgan summa/muddat/foiz). Har kimga 1 marta tekin,
har bir taklif qilgan odami uchun +3 marta, sub_adminga +5, har 10 ta taklifga yana +5 (core/referral.py). Adminlarga cheklovsiz.
/taklif — shaxsiy taklif havolasi va qolgan imkoniyatlar.
"""
from __future__ import annotations

import contextlib
import logging
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import content, loan, media, referral, runtime
from core.auth import is_admin, staff_ids
from core.config import TZ

logger = logging.getLogger(__name__)
router = Router()

CAPTION_LIMIT = 1024
# Eski xabarlardagi tugmalar ham ishlashi uchun
LEGACY_PRODUCTS = {"pensiya", "ish_haqi", "garov", "biznes", "hamkor", "avto_drive",
                   "taxi_bandlik", "oila", "oson"}
LEGACY_CALC = {"calc_pension": "pensiya", "calc_salary": "ish_haqi", "calc_auto": "garov"}
BACK_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="⬅️ Kredit turlari", callback_data="credit_types")]])


# ── Kredit turlari menyusi ────────────────────────────────────────────────
async def menu_kb() -> InlineKeyboardMarkup:
    btns = [Btn(text=f"{p['emoji']} {p['title']}", callback_data=f"prd:{p['key']}")
            for p in await content.products()]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([Btn(text="⬅️ Ortga", callback_data="back_to_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_menu(bot: Bot, chat_id: int) -> None:
    text, markup = await content.credit_intro(), await menu_kb()
    if len(text) <= CAPTION_LIMIT and await media.send(
            bot, chat_id, "kredit_banner", caption=text, reply_markup=markup,
            fallback="banner_barchasi.jpg"):
        return
    await bot.send_message(chat_id, text, reply_markup=markup)


@router.message(Command("kredit_turlari"))
async def cmd_menu(msg: Message, bot: Bot, state: FSMContext):
    await state.clear()
    await send_menu(bot, msg.chat.id)


@router.callback_query(F.data == "credit_types")
async def cb_menu(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await call.answer()
    await send_menu(bot, call.from_user.id)


# ── Kredit kartasi ────────────────────────────────────────────────────────
async def send_product(bot: Bot, chat_id: int, key: str, preview: bool = False) -> bool:
    p = await content.product(key)
    if not p or not (p["active"] or preview):
        await bot.send_message(chat_id, "❗ Bu kredit turi hozircha mavjud emas.", reply_markup=BACK_KB)
        return False
    text = await content.product_card(p)
    rows = []
    if content.has_calculator(p):
        rows.append([Btn(text="📊 Kredit hisoblash", callback_data=f"calc:{p['key']}")])
    rows.append([Btn(text="⬅️ Ortga", callback_data="credit_types")])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    mkey = p.get("media_key") or p["key"]
    if len(text) <= CAPTION_LIMIT:
        if await media.send(bot, chat_id, mkey, caption=text, reply_markup=markup):
            return True
    else:                                   # matn uzun — rasm alohida, matn alohida
        await media.send(bot, chat_id, mkey)
    await bot.send_message(chat_id, text, reply_markup=markup)
    return True


@router.callback_query(F.data.startswith("prd:") | F.data.in_(LEGACY_PRODUCTS))
async def cb_product(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await call.answer()
    if await send_product(bot, call.from_user.id, call.data.removeprefix("prd:")):
        with contextlib.suppress(Exception):
            await call.message.delete()


# ── Foydalanuvchi kalkulyatori ────────────────────────────────────────────
class CalcFSM(StatesGroup):
    year = State()
    amount = State()
    months = State()


def _calc_key(data: str) -> str:
    if data.startswith("calc:"):
        return data[5:]
    return LEGACY_CALC.get(data, data.removeprefix("calc_"))


@router.callback_query(F.data.startswith("calc:") | F.data.startswith("calc_"))
async def cb_calc(call: CallbackQuery, state: FSMContext):
    p = await content.product(_calc_key(call.data))
    if not p or not content.has_calculator(p):
        return await call.answer("Bu tur uchun kalkulyator yo'q", show_alert=True)
    await call.answer()
    # Mahsulot nusxasi saqlanadi — hisob davomida admin o'zgartirsa ham buzilmaydi
    snap = {k: p.get(k) for k in ("key", "title", "heading", "rate", "min_amount", "max_amount",
                                  "min_months", "max_months", "grace_days", "car_year", "new_car_rate")}
    snap["rate"] = float(snap["rate"])
    await state.clear()
    await state.update_data(p=snap)
    if p.get("car_year") and p.get("new_car_rate"):
        await state.set_state(CalcFSM.year)
        return await call.message.answer(
            "🚘 So'nggi 5 yilda ishlab chiqarilgan avtomashinalar uchun "
            "foiz stavkasidan chegirma mavjud.\n\n"
            "<b>Avtomobil ishlab chiqarilgan yilini kiriting:👇</b>", reply_markup=BACK_KB)
    await ask_amount(call.message, state, snap)


async def ask_amount(msg: Message, state: FSMContext, p: dict):
    await state.set_state(CalcFSM.amount)
    lo, hi = p.get("min_amount") or 0, p["max_amount"]
    await msg.answer(f"💳 <b>{p.get('heading') or p['title']}</b>\n"
                     f"Kredit summasini kiriting:\n({loan.fmt(lo)} – {loan.fmt(hi)}) so'm", reply_markup=BACK_KB)


@router.message(CalcFSM.year, ~F.text.startswith("/"))
async def on_year(msg: Message, state: FSMContext):
    year, now = loan.parse_int(msg.text), datetime.now(TZ).year
    if not year or not 2000 <= year <= now:
        return await msg.answer(f"❗ Yilni 2000 – {now} oralig'ida kiriting (masalan, 2022).")
    p = (await state.get_data())["p"]
    if now - year <= 5:
        p["rate"] = float(p["new_car_rate"])
    await state.update_data(p=p)
    await ask_amount(msg, state, p)


@router.message(CalcFSM.amount, ~F.text.startswith("/"))
async def on_amount(msg: Message, bot: Bot, state: FSMContext):
    p = (await state.get_data())["p"]
    amount, lo, hi = loan.parse_int(msg.text), p.get("min_amount") or 0, p["max_amount"]
    if amount is None:
        return await msg.answer("❗ Faqat raqam kiriting.")
    if not lo <= amount <= hi:
        return await msg.answer(f"❗ {loan.fmt(lo)} – {loan.fmt(hi)} so'm oralig'ida kiriting.")
    await state.update_data(amount=amount)
    mmin, mmax = p.get("min_months") or p["max_months"], p["max_months"]
    if mmin == mmax:
        return await finish(msg, bot, state, mmax)
    await state.set_state(CalcFSM.months)
    await msg.answer(f"📆 Muddatni kiriting ({mmin} – {mmax}) oy:", reply_markup=BACK_KB)


@router.message(CalcFSM.months, ~F.text.startswith("/"))
async def on_months(msg: Message, bot: Bot, state: FSMContext):
    p = (await state.get_data())["p"]
    months, mmin = loan.parse_int(msg.text), p.get("min_months") or p["max_months"]
    if not months or not mmin <= months <= p["max_months"]:
        return await msg.answer(f"❗ {mmin} – {p['max_months']} oy oralig'ida kiriting.")
    await finish(msg, bot, state, months)


async def finish(msg: Message, bot: Bot, state: FSMContext, months: int):
    data = await state.get_data()
    await state.clear()
    p, amount = data["p"], data["amount"]
    wait = await msg.answer("⏳ Jadval tayyorlanmoqda...")
    try:
        await loan.send_schedules(bot, msg.chat.id, amount, p["rate"], months,
                                  label=p.get('heading') or p['title'],
                                  footer=f"@{runtime.bot_username}" if runtime.bot_username else "",
                                  grace_days=p.get("grace_days") or 0)
        await msg.answer("✅ Hisob-kitob tayyor!", reply_markup=BACK_KB)
    except Exception:  # noqa: BLE001
        logger.exception("Kalkulyator jadvali yuborilmadi")
        await msg.answer("❌ Jadvalni tayyorlashda xato. Qayta urinib ko'ring.", reply_markup=BACK_KB)
    finally:
        with contextlib.suppress(Exception):
            await wait.delete()


# ── /kredit — erkin kalkulyator (limit + taklif) ──────────────────────────
class FreeCalcFSM(StatesGroup):
    amount = State()
    months = State()
    rate = State()


CANCEL_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="❌ Bekor qilish", callback_data="kredit_cancel")]])
RESULT_KB = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="🔁 Yana hisoblash", callback_data="free_calc")],
                                                  [Btn(text="⬅️ Ortga", callback_data="back_to_menu")]])


async def invite_text(user_id: int, left: int) -> tuple[str, InlineKeyboardMarkup]:
    invited = await referral.invited_count(user_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[Btn(text="📤 Do'stlarga yuborish", url=referral.share_url(user_id))]])
    if is_admin(user_id):                     # admin: hamma imkoniyat ochiq, taklif ixtiyoriy
        bonus = await referral.admin_bonus()
        return (f"🧮 Siz uchun kalkulyator <b>cheklovsiz</b>. Taklif qilish majburiy emas.\n\n"
                f"🎁 Havolangiz orqali kirib, raqamini tasdiqlagan har bir yangi foydalanuvchiga "
                f"<b>+{bonus}</b> bonus imkoniyat beriladi.\n\n"
                f"👥 Taklif qilganlaringiz: <b>{invited}</b>\n🔗 Havolangiz:\n{referral.link(user_id)}"), kb
    _, per_ref = await referral.limits()
    if user_id in await staff_ids():          # sub_admin: har bir taklif uchun ko'proq
        per_ref = await referral.admin_bonus()
    head = (f"🧮 Sizda <b>{left}</b> ta hisoblash imkoniyati bor." if left > 0 else
            "🧮 <b>Hisoblash imkoniyatlaringiz tugadi.</b>")
    step = await referral.step_bonus()
    tens = (f"🏆 Har {referral.STEP} ta taklif uchun yana <b>+{step}</b> bonus "
            f"(keyingisigacha {referral.STEP - invited % referral.STEP} ta qoldi).\n" if step else "")
    text = (f"{head}\n\n🎁 Har bir do'stingizni taklif qilsangiz — <b>+{per_ref}</b> imkoniyat.\n{tens}"
            "Do'stingiz havolangiz orqali botga kirib, raqamini tasdiqlashi kerak.\n\n"
            f"👥 Siz taklif qilganlar: <b>{invited}</b>\n🔗 Havolangiz:\n{referral.link(user_id)}")
    return text, kb


async def start_free_calc(msg: Message, state: FSMContext, user_id: int):
    await state.clear()
    if not is_admin(user_id):
        try:
            left = await referral.remaining(user_id)
        except Exception:  # noqa: BLE001 — baza ishlamasa foydalanuvchini to'smaymiz
            logger.exception("Kalkulyator limiti o'qilmadi")
            left = 1
        if left <= 0:
            text, kb = await invite_text(user_id, 0)
            return await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)
        note = f"\n\n<i>🧮 Qolgan imkoniyat: {left} ta</i>"
    else:
        note = ""
    await state.set_state(FreeCalcFSM.amount)
    await msg.answer(f"💰 Kredit summasini kiriting:\n<i>100 000 – 1 000 000 000 so'm</i>{note}", reply_markup=CANCEL_KB)


@router.message(Command("kredit"), F.chat.type == "private")
async def cmd_free_calc(msg: Message, state: FSMContext):
    await start_free_calc(msg, state, msg.from_user.id)


@router.callback_query(F.data == "free_calc")
async def cb_free_calc(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await start_free_calc(call.message, state, call.from_user.id)


@router.message(Command("taklif"), F.chat.type == "private")
async def cmd_invite(msg: Message):
    left = 10 ** 6 if is_admin(msg.from_user.id) else await referral.remaining(msg.from_user.id)
    text, kb = await invite_text(msg.from_user.id, left)
    await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)


@router.message(FreeCalcFSM.amount, ~F.text.startswith("/"))
async def free_amount(msg: Message, state: FSMContext):
    v = loan.parse_int(msg.text)
    if not v or not 100_000 <= v <= 1_000_000_000:
        return await msg.answer("❗ 100 000 – 1 000 000 000 so'm oralig'ida kiriting:", reply_markup=CANCEL_KB)
    await state.update_data(amount=v)
    await state.set_state(FreeCalcFSM.months)
    await msg.answer("📆 Kredit muddatini kiriting (1 – 360 oy):", reply_markup=CANCEL_KB)


@router.message(FreeCalcFSM.months, ~F.text.startswith("/"))
async def free_months(msg: Message, state: FSMContext):
    v = loan.parse_int(msg.text)
    if not v or not 1 <= v <= 360:
        return await msg.answer("❗ 1 – 360 oy oralig'ida kiriting:", reply_markup=CANCEL_KB)
    await state.update_data(months=v)
    await state.set_state(FreeCalcFSM.rate)
    await msg.answer("📊 Yillik foiz stavkasini kiriting (%):\n<i>Masalan: 20 | 17.5 | 22,4</i>",
                     reply_markup=CANCEL_KB)


@router.message(FreeCalcFSM.rate, ~F.text.startswith("/"))
async def free_rate(msg: Message, bot: Bot, state: FSMContext):
    rate = loan.parse_float(msg.text)
    if rate is None or not 0 < rate < 200:
        return await msg.answer("❗ Foizni to'g'ri kiriting (masalan: 20 yoki 17.5):", reply_markup=CANCEL_KB)
    data = await state.get_data()
    await state.clear()
    left = await referral.consume(msg.from_user.id)
    if left < 0:
        text, kb = await invite_text(msg.from_user.id, 0)
        return await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)
    wait = await msg.answer("⏳ Jadval tayyorlanmoqda...")
    try:
        await loan.send_schedules(bot, msg.chat.id, data["amount"], rate, data["months"],
                                  label="", show_rate=True)
    except Exception:  # noqa: BLE001
        logger.exception("/kredit jadvali yuborilmadi")
        await msg.answer("❌ Jadvalni tayyorlashda xato. Qayta urinib ko'ring: /kredit")
        await referral.refund(msg.from_user.id)          # xato bo'lsa imkoniyat qaytariladi
        return
    finally:
        with contextlib.suppress(Exception):
            await wait.delete()
    note = ""
    if left == 0:
        text, kb = await invite_text(msg.from_user.id, 0)
        await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)
    elif 0 < left < 10 ** 6:
        note = (f"\n\n🧮 Qolgan imkoniyat: <b>{left}</b> ta.\n"
                "🎁 Ko'proq imkoniyat uchun do'stlaringizni taklif qiling: /taklif")
    await msg.answer(f"✅ Hisob-kitob tayyor!{note}", reply_markup=RESULT_KB)


@router.callback_query(F.data == "kredit_cancel")
async def free_cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer()
    await call.message.edit_text("❌ Bekor qilindi.")
