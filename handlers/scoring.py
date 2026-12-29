"""
Scoring — qarz yuki hisoblash (faqat xodimlar: admin, JOB_ID, faol sub-adminlar).
Foiz stavkasi faqat bazadan (kredit turlari jadvali, /tahrir) olinadi: kod ochiq, shuning uchun bu yerda yozilmaydi.

Qoida: qarz yuki 50% dan oshmasligi kerak. Pensiya va ish haqida yuk 75% gacha bo'lsa ham kredit mumkin, lekin
qo'shimcha daromad ko'rsatiladi: u qo'shilganda qarz yuki 50% ga tushishi shart. Qancha kerakligini bot hisoblaydi.
Qarz yuki odatda differensial jadvalning eng baland (1-oy) to'lovi bo'yicha; annuitetga natija ostidagi tugma o'tkazadi.
"""
from __future__ import annotations

import logging
import math
import re

from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from core import content, scoring_rules
from core.auth import is_staff
from kassa.logic import parse_amount
from aiogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    CallbackQuery,
)

logger = logging.getLogger(__name__)
router = Router()

# ===================== KREDIT KONFIGURATSIYASI =====================

# Qiymatlar bazada (core/scoring_rules.py), refresh() ularni shu yerga ko'chiradi
RULES: dict = {}
TERMS: dict = {}
BASE_LIMIT = RAISED_LIMIT = 0.0
STEP = MIN_SUM = 0


def _apply(r: dict) -> None:
    global RULES, TERMS, BASE_LIMIT, RAISED_LIMIT, STEP, MIN_SUM
    RULES, TERMS, BASE_LIMIT, RAISED_LIMIT, STEP, MIN_SUM = r, r["terms"], r["base"], r["raised"], r["step"], r["min"]


_apply(scoring_rules.DEFAULT)


async def refresh() -> None:
    """Hisoblashdan oldin chaqiriladi: bosh admin o'zgartirgan qoidalar 1 daqiqada kuchga kiradi."""
    _apply(await scoring_rules.load())


def pct(v: float) -> str:
    return f"{round(v * 100, 2):g}%"


def _job(kredit_turi: str, ish_joyi: str) -> str:
    if kredit_turi == "ish_haqi":
        return "xususiy" if ish_joyi == "xususiy" else "budjet"
    return kredit_turi


def max_cap(kredit_turi: str, ish_joyi: str = "") -> int:
    """Kredit turining eng katta summasi."""
    return RULES["cap"][_job(kredit_turi, ish_joyi)]


def raise_cap(kredit_turi: str, ish_joyi: str = "") -> int:
    """Qaysi summagacha 75% ga oshirish mumkin (0 — umuman mumkin emas)."""
    return RULES["raise"][_job(kredit_turi, ish_joyi)]


def _mln(n: int) -> str:
    return f"{n / 1_000_000:g}M"


def limit_text(kredit_turi: str) -> str:
    """Qarz yuki chegarasi haqida xodimga ko'rinadigan izoh (amaldagi qoidalar bo'yicha)."""
    base, up = pct(BASE_LIMIT), pct(RAISED_LIMIT)
    formula = f"• Formula: Yillik daromad × {pct(RULES['coef'])} ÷ 12 = oylik daromad"
    rule = f"• Qarz yuki <b>{base}</b> dan oshmasligi kerak\n"
    if kredit_turi == "hamkor":
        months = ", ".join(map(str, TERMS["hamkor"]))
        return f"📌 <b>Hamkor krediti — qarz yuki chegarasi:</b>\n{rule}{formula}\n• Muddat: faqat {months} oy"
    rule += f"• Qo'shimcha daromad bilan <b>{up}</b> gacha oshirish mumkin — qancha kerakligini bot hisoblab beradi\n"
    if kredit_turi == "pensiya":
        return f"📌 <b>Pensiya krediti — qarz yuki chegarasi:</b>\n{rule}• Oylik daromad sifatida oxirgi pensiya summasi kiritiladi"
    rows = "".join(f"  – {name} tashkilot{end}: {up} faqat {_mln(raise_cap('ish_haqi', j))} gacha, "
                   f"{_mln(raise_cap('ish_haqi', j))}–{_mln(max_cap('ish_haqi', j))} → <b>{base}</b>\n"
                   for j, name, end in (("budjet", "Budjet", "i"), ("xususiy", "Xususiy", "")))
    return f"📌 <b>Ish haqi krediti — qarz yuki chegarasi:</b>\n{rule}{rows}{formula}"


# ===================== HISOBLASH FUNKSIYALARI =====================

def ann_payment(principal: float, rate_annual: float, months: int) -> float:
    """Annuitet oylik to'lov"""
    r = rate_annual / 12 / 100
    if r == 0:
        return principal / months
    return principal * r / (1 - (1 + r) ** -months)


def diff_max_payment(principal: float, rate_annual: float, months: int) -> float:
    """Differensial — birinchi (eng katta) oylik to'lov"""
    r         = rate_annual / 12 / 100
    principal_part = principal / months
    interest  = principal * r
    return principal_part + interest


def max_loan_from_payment(max_payment: float, rate_annual: float, months: int) -> float:
    """Berilgan oylik to'lovdan maksimal kredit summasini hisoblaydi (annuitet)"""
    r = rate_annual / 12 / 100
    if r == 0:
        return max_payment * months
    return max_payment * (1 - (1 + r) ** -months) / r


def max_loan_diff(max_payment: float, rate_annual: float, months: int) -> float:
    """Differensial uchun maksimal kredit summasi (birinchi oydan hisoblaydi)"""
    r = rate_annual / 12 / 100
    # max_payment = P/m + P*r  =>  P = max_payment / (1/m + r)
    denom = 1 / months + r
    if denom == 0:
        return 0
    return max_payment / denom


JADVAL = {"diff": "Differensial", "ann": "Annuitet"}

fmt     = lambda n: f"{round(n):,}".replace(",", " ")


def parse_sum(text: str | None) -> float | None:
    """'2 500 000', '2.500.000 so'm', '2,5 mln', '800 ming' -> so'm; tushunarsiz bo'lsa None."""
    t = re.sub(r"\s*(so['’ʻ‘`]?m|сум)\.?$", "", (text or "").strip().lower())
    if m := re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(mln|million|млн|ming|минг)\.?", t):
        return round(float(m[1].replace(",", ".")) * (1_000 if m[2] in ("ming", "минг") else 1_000_000))
    return parse_amount(t)


def monthly_income(yearly: float) -> float:
    """Yillik daromad × 88% ÷ 12."""
    return yearly * RULES["coef"] / 12


def refusal(r: dict, turi: str, ish_joyi: str = "") -> str:
    """Kredit nega ajratilmasligi (status == "no")."""
    cap75 = raise_cap(turi, ish_joyi)
    if cap75 and r["load_pct"] <= RAISED_LIMIT:
        return f"{fmt(cap75)} so'mdan katta summada {pct(RAISED_LIMIT)} qo'llanmaydi, chegara {pct(BASE_LIMIT)}."
    return f"Qarz yuki {pct(r['limit_pct'])} dan oshib ketdi."


def extra_income(payments: float, income: float) -> int:
    """Jami to'lov daromadning 50% idan oshmasligi uchun oyiga qancha qo'shimcha daromad kerak (1 000 gacha yuqoriga)."""
    return max(0, math.ceil((payments / BASE_LIMIT - income) / 1_000 - 1e-9) * 1_000)


def calculate_scoring(
    kredit_turi: str,
    kredit_summasi: float,
    oylik_daromad: float,
    mavjud_tolovlar: float,
    ish_joyi: str,
    rate: float,
    muddat: int | None = None,
    jadval: str = "diff",
) -> dict:
    """
    Qaytaradi: {
        load_pct: float,      # qarz yuki, asosiy daromadga nisbatan (tanlangan jadval bo'yicha: "diff" yoki "ann")
        limit_pct: float,     # shu summa uchun eng yuqori chegara: 0.5 yoki 0.75
        status: str,          # "ok" | "extra" (qo'shimcha daromad bilan) | "no"
        extra: int,           # so'ralgan summa uchun kerakli qo'shimcha daromad (oyiga)
        max_base: dict,       # {muddat: {"ann": summa, "diff": summa}} — 50% gacha
        max_raised: dict,     # {muddat: {"ann": (summa, qo'shimcha daromad) | None, "diff": ...}} — 75% gacha
        ann_payment_requested, diff_payment_requested: float,
    }
    """
    terms = TERMS[kredit_turi]
    t0 = muddat if muddat in terms else min(terms)
    cap, cap75 = max_cap(kredit_turi, ish_joyi), raise_cap(kredit_turi, ish_joyi)
    limit = RAISED_LIMIT if kredit_summasi <= cap75 else BASE_LIMIT

    ann_pay = ann_payment(kredit_summasi, rate, t0)
    diff_pay = diff_max_payment(kredit_summasi, rate, t0)
    payments = (ann_pay if jadval == "ann" else diff_pay) + mavjud_tolovlar
    load = payments / oylik_daromad if oylik_daromad > 0 else 1.0
    status = "ok" if load <= BASE_LIMIT else "extra" if load <= limit else "no"

    kinds = {"ann": (max_loan_from_payment, ann_payment), "diff": (max_loan_diff, diff_max_payment)}
    free_base = max(0.0, oylik_daromad * BASE_LIMIT - mavjud_tolovlar)
    free_raised = max(0.0, oylik_daromad * RAISED_LIMIT - mavjud_tolovlar)
    max_base, max_raised = {}, {}
    for t in terms:
        max_base[t], max_raised[t] = {}, {}
        for kind, (to_loan, to_payment) in kinds.items():
            base = int(min(to_loan(free_base, rate, t), cap) // STEP) * STEP
            raised = int(min(to_loan(free_raised, rate, t), cap75) // STEP) * STEP
            max_base[t][kind] = base
            # 75% faqat o'z daromadidagidan ko'proq summa bersa ko'rsatiladi
            max_raised[t][kind] = (raised, extra_income(to_payment(raised, rate, t) + mavjud_tolovlar, oylik_daromad)
                                   ) if raised > base else None

    return {
        "load_pct": load, "limit_pct": limit, "status": status,
        "extra": extra_income(payments, oylik_daromad) if status == "extra" else 0,
        "max_base": max_base, "max_raised": max_raised,
        "ann_payment_requested": ann_pay,
        "diff_payment_requested": diff_pay,
    }


def result_text(data: dict, rate: float) -> str:
    """Yig'ilgan javoblar (FSM data) bo'yicha tayyor natija matni."""
    turi, ish_joyi = data["kredit_turi"], data.get("ish_joyi", "")
    summa, daromad, mavjud = data["kredit_summasi"], data["oylik_daromad"], data["mavjud_tolovlar"]
    muddat = data.get("muddat") or min(TERMS[turi])
    jadval = data.get("jadval", "diff")
    r = calculate_scoring(turi, summa, daromad, mavjud, ish_joyi, rate, muddat, jadval)
    load = r["load_pct"]

    nomi = {"pensiya": "✅ Pensiya", "ish_haqi": "💼 Ish haqi", "hamkor": "🤝 Hamkor"}[turi]
    if turi == "ish_haqi":
        nomi += " (Budjet)" if ish_joyi == "budjet" else " (Xususiy)"
    lines = ["📊 <b>SCORING NATIJASI</b>", "", f"👤 Kredit turi: {nomi}",
             f"💰 So'ralgan summa: <b>{fmt(summa)}</b> so'm, {muddat} oy"]
    if turi == "pensiya":
        lines.append(f"🏦 Pensiya: <b>{fmt(daromad)}</b> so'm")
    else:
        lines += [f"📈 Yillik daromad: <b>{fmt(data.get('yillik_daromad', daromad))}</b> so'm",
                  f"💵 Oylik daromad (×{pct(RULES['coef'])}÷12): <b>{fmt(daromad)}</b> so'm"]
    if mavjud > 0:
        lines.append(f"📋 Mavjud kredit to'lovlari: <b>{fmt(mavjud)}</b> so'm")
    lines += ["", f"📌 Annuitet oylik to'lov: <b>{fmt(r['ann_payment_requested'])}</b> so'm",
              f"📌 Differensial 1-oy to'lov: <b>{fmt(r['diff_payment_requested'])}</b> so'm", "",
              f"📊 Qarz yuki ({JADVAL[jadval].lower()} bo'yicha): <b>{load * 100:.1f}% {'&lt;' if r['status'] == 'ok' else '&gt;'} {pct(BASE_LIMIT)}</b>", ""]

    if r["status"] == "ok":
        lines.append("✅ <b>KREDIT AJRATILISHI MUMKIN</b>\nQo'shimcha daromad kerak emas.")
    elif r["status"] == "extra":
        jami = daromad + r["extra"]
        lines += ["🟡 <b>QO'SHIMCHA DAROMAD BILAN MUMKIN</b>",
                  f"➕ Kerak: oyiga kamida <b>{fmt(r['extra'])}</b> so'm qo'shimcha daromad",
                  f"Shunda jami daromad {fmt(jami)} so'm bo'lib, qarz yuki {pct(BASE_LIMIT)} dan oshmaydi."]
    else:
        lines += ["❌ <b>KREDIT AJRATILISHI MUMKIN EMAS</b>", f"⚠️ {refusal(r, turi, ish_joyi)}"]

    lines += ["", "──────────────────────────", f"📈 <b>Eng ko'pi (qarz yuki &lt; {pct(BASE_LIMIT)}):</b>"]
    names = {"diff": "🟢 Differensial", "ann": "🔵 Annuitet"}
    for kind, name in names.items():
        lines.append(f"{name}:")
        for t, v in r["max_base"].items():
            lines.append(f"  {t} oy → <b>{fmt(v[kind])}</b> so'm" if v[kind] else f"  {t} oy → ajratilmaydi")

    if any(v for row in r["max_raised"].values() for v in row.values()):
        lines += ["", f"📈 <b>Qo'shimcha daromad bilan ({pct(RAISED_LIMIT)} gacha):</b>"]
        for kind, name in names.items():
            rows = [(t, v[kind]) for t, v in r["max_raised"].items() if v[kind]]
            if rows:
                lines.append(f"{name}:")
                lines += [f"  {t} oy → <b>{fmt(s)}</b> (➕ {fmt(x)})" for t, (s, x) in rows]
        lines.append("<i>➕ — oyiga qo'shilishi kerak bo'lgan daromad, so'm</i>")
    return "\n".join(lines)


# ===================== FSM =====================

class ScoringFSM(StatesGroup):
    kredit_turi      = State()
    ish_joyi         = State()
    kredit_summasi   = State()
    muddat           = State()
    oylik_daromad    = State()
    mavjud_tolovlar  = State()


BAD_SUM = "❗ Summani raqamda kiriting, masalan: 2 500 000 yoki 2,5 mln"


# ===================== KLAVIATURALAR =====================

def kredit_turi_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Pensiya",  callback_data="sc_pensiya")],
        [InlineKeyboardButton(text="💼 Ish haqi", callback_data="sc_ish_haqi")],
        [InlineKeyboardButton(text="🤝 Hamkor",   callback_data="sc_hamkor")],
        [InlineKeyboardButton(text="❌ Bekor",    callback_data="sc_cancel")],
    ])


def ish_joyi_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏛 Budjet tashkiloti",   callback_data="sc_budjet")],
        [InlineKeyboardButton(text="🏢 Xususiy tashkilot",   callback_data="sc_xususiy")],
        [InlineKeyboardButton(text="❌ Bekor",               callback_data="sc_cancel")],
    ])


def cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="sc_cancel")]
    ])


def muddat_kb(terms: list[int]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=f"{t} oy", callback_data=f"sc_term_{t}")
        for t in terms
    ]
    rows = [buttons[i:i+3] for i in range(0, len(buttons), 3)]
    rows.append([InlineKeyboardButton(text="❌ Bekor", callback_data="sc_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


KOD = {"p": ("pensiya", ""), "b": ("ish_haqi", "budjet"), "x": ("ish_haqi", "xususiy"), "h": ("hamkor", "")}


def natija_kb(data: dict) -> InlineKeyboardMarkup:
    """Natija ostidagi tugmalar. Javoblar tugmaning o'zida: eski natija ham o'z sonlari bilan qayta hisoblanadi."""
    boshqa = "ann" if data.get("jadval", "diff") == "diff" else "diff"
    kod = {v: k for k, v in KOD.items()}[data["kredit_turi"], data.get("ish_joyi") or ""]
    nums = [round(data[k]) for k in ("kredit_summasi", "muddat", "yillik_daromad", "mavjud_tolovlar")]
    cb = ":".join(map(str, ["scj", boshqa, kod, *nums]))
    rows = [[InlineKeyboardButton(text="🔄 Yangi hisoblash", callback_data="sc_restart")]]
    if len(cb) <= 64:                                   # Telegram chegarasi
        rows.insert(0, [InlineKeyboardButton(text=f"📋 {JADVAL[boshqa]}da ko'rish", callback_data=cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ===================== HANDLERLAR =====================

@router.message(Command("scoring"))
async def cmd_scoring(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not await is_staff(uid):
        await message.answer("⛔ Bu buyruq faqat xodimlar uchun.")
        return
    await state.clear()
    await state.set_state(ScoringFSM.kredit_turi)
    await message.answer(
        "🧮 <b>Scoring — Qarz yuki hisoblash</b>\n\nKredit turini tanlang:",
        reply_markup=kredit_turi_kb(),
        parse_mode="HTML",
    )


@router.callback_query(ScoringFSM.kredit_turi, F.data.startswith("sc_"))
async def cb_kredit_turi(call: CallbackQuery, state: FSMContext):
    data = call.data
    if data == "sc_cancel":
        await state.clear()
        await call.message.edit_text("❌ Scoring bekor qilindi.")
        return

    turi_map = {"sc_pensiya": "pensiya", "sc_ish_haqi": "ish_haqi", "sc_hamkor": "hamkor"}
    turi = turi_map.get(data)
    if not turi:
        return

    await refresh()
    product = await content.product(turi)
    if not product or not product.get("rate"):
        await state.clear()
        await call.answer()
        await call.message.edit_text("⚠️ Bu kredit turining foizi bazada topilmadi. Birozdan keyin qayta urining; "
                                     "takrorlansa — bosh admin /tahrir da foizni kiritishi kerak.")
        return
    await state.update_data(kredit_turi=turi, ish_joyi="", rate=float(product["rate"]))
    await call.answer()

    # Izoh ko'rsatamiz
    izoh = limit_text(turi)
    await call.message.edit_text(izoh, parse_mode="HTML")

    if turi == "ish_haqi":
        await state.set_state(ScoringFSM.ish_joyi)
        await call.message.answer(
            "🏢 Ish joyi turini tanlang:",
            reply_markup=ish_joyi_kb(),
        )
    else:
        min_s, max_s = MIN_SUM, max_cap(turi)
        await state.update_data(min_summa=min_s, max_summa=max_s)
        await state.set_state(ScoringFSM.kredit_summasi)
        await call.message.answer(
            f"💰 Mijoz olmoqchi bo'lgan kredit summasini kiriting (so'mda):\n"
            f"📌 Minimal: <b>{fmt(min_s)}</b> | Maksimal: <b>{fmt(max_s)}</b>",
            reply_markup=cancel_kb(),
            parse_mode="HTML",
        )


@router.callback_query(ScoringFSM.ish_joyi, F.data.startswith("sc_"))
async def cb_ish_joyi(call: CallbackQuery, state: FSMContext):
    if call.data == "sc_cancel":
        await state.clear()
        await call.message.edit_text("❌ Scoring bekor qilindi.")
        return

    ish_joyi_map = {
        "sc_budjet": "budjet",
        "sc_xususiy": "xususiy"
    }

    ish_joyi = ish_joyi_map.get(call.data)
    if not ish_joyi:
        return

    await state.update_data(ish_joyi=ish_joyi)
    await call.answer()

    min_s, max_s = MIN_SUM, max_cap("ish_haqi", ish_joyi)

    await state.update_data(
        min_summa=min_s,
        max_summa=max_s
    )

    await state.set_state(ScoringFSM.kredit_summasi)

    await call.message.edit_text(
        f"💰 Mijoz olmoqchi bo'lgan kredit summasini kiriting (so'mda):\n"
        f"📌 Minimal: <b>{fmt(min_s)}</b> | "
        f"Maksimal: <b>{fmt(max_s)}</b>",
        reply_markup=cancel_kb(),
        parse_mode="HTML",
    )


@router.message(ScoringFSM.kredit_summasi, ~F.text.startswith("/"))
async def get_kredit_summasi(message: Message, state: FSMContext):
    summa = parse_sum(message.text)
    if summa is None:
        await message.answer(BAD_SUM, reply_markup=cancel_kb())
        return
    data_check = await state.get_data()
    min_s = data_check.get("min_summa", MIN_SUM)
    max_s = data_check.get("max_summa", 300_000_000)
    if summa < min_s:
        await message.answer(
            f"❗ Minimal kredit summasi: <b>{fmt(min_s)}</b> so'm",
            reply_markup=cancel_kb(), parse_mode="HTML"
        )
        return
    if summa > max_s:
        await message.answer(
            f"❗ Maksimal kredit summasi: <b>{fmt(max_s)}</b> so'm",
            reply_markup=cancel_kb(), parse_mode="HTML"
        )
        return
    await state.update_data(kredit_summasi=summa)

    data = await state.get_data()
    turi = data["kredit_turi"]
    terms = TERMS[turi]
    await state.set_state(ScoringFSM.muddat)
    await message.answer(
        "📆 Kredit muddatini tanlang:",
        reply_markup=muddat_kb(terms),
    )


@router.callback_query(ScoringFSM.muddat, F.data.startswith("sc_term_"))
async def cb_muddat(call: CallbackQuery, state: FSMContext):
    try:
        term = int(call.data.split("_")[-1])
    except ValueError:
        return
    await state.update_data(muddat=term)
    await call.answer()

    data = await state.get_data()
    turi = data["kredit_turi"]
    await state.set_state(ScoringFSM.oylik_daromad)

    daromad_prompt = (
        "🏦 Mijozning oxirgi pensiya summasini kiriting (so'mda):"
        if turi == "pensiya" else
        "💼 Mijozning yillik daromadini kiriting (so'mda):"
    )
    await call.message.edit_text(
        f"\u2705 Muddat: <b>{term} oy</b>\n\n{daromad_prompt}",
        reply_markup=cancel_kb(),
        parse_mode="HTML",
    )




@router.message(ScoringFSM.oylik_daromad, ~F.text.startswith("/"))
async def get_daromad(message: Message, state: FSMContext):
    kiritilgan = parse_sum(message.text)
    if kiritilgan is None:
        await message.answer(BAD_SUM, reply_markup=cancel_kb())
        return
    if kiritilgan <= 0:
        await message.answer("❗ Daromad 0 dan katta bo'lishi kerak:", reply_markup=cancel_kb())
        return

    data = await state.get_data()
    turi = data["kredit_turi"]

    if turi == "pensiya":
        oylik = kiritilgan  # Pensiyada to'g'ridan kiritiladi
    else:
        oylik = monthly_income(kiritilgan)

    await state.update_data(oylik_daromad=oylik, yillik_daromad=kiritilgan)
    await state.set_state(ScoringFSM.mavjud_tolovlar)
    await message.answer(
        f"✅ Oylik daromad: <b>{fmt(oylik)}</b> so'm\n\n"
        f"📋 Mavjud oylik kredit to'lovlarini kiriting (so'mda).\n"
        f"Agar yo'q bo'lsa — <b>0</b> kiriting:",
        reply_markup=cancel_kb(),
        parse_mode="HTML",
    )


@router.message(ScoringFSM.mavjud_tolovlar, ~F.text.startswith("/"))
async def get_mavjud_tolovlar(message: Message, state: FSMContext):
    mavjud = parse_sum(message.text)
    if mavjud is None and message.text and not re.search(r"\d", message.text):
        mavjud = 0                                   # "yo'q" deb yozilgan
    if mavjud is None:
        await message.answer(BAD_SUM, reply_markup=cancel_kb())
        return

    await state.update_data(mavjud_tolovlar=mavjud)
    data = await state.get_data()
    await state.clear()
    await message.answer(result_text(data, data["rate"]), parse_mode="HTML", reply_markup=natija_kb(data))


@router.callback_query(F.data.regexp(r"^scj:(ann|diff):([pbxh]):(\d+):(\d+):(\d+):(\d+)$"))
async def cb_jadval(call: CallbackQuery):
    """Shu natijani boshqa jadval turi (annuitet/differensial) bo'yicha ko'rsatadi."""
    if not await is_staff(call.from_user.id):
        return await call.answer("⛔ Bu bo'lim faqat xodimlar uchun.", show_alert=True)
    _, jadval, kod, *nums = call.data.split(":")
    turi, ish_joyi = KOD[kod]
    summa, muddat, kiritilgan, mavjud = map(int, nums)
    await refresh()
    p = await content.product(turi)
    if not p or not p.get("rate") or muddat not in TERMS[turi] or not kiritilgan or not MIN_SUM <= summa <= max_cap(turi, ish_joyi):
        return await call.answer("Qoidalar o'zgargan. Qaytadan hisoblang: /scoring", show_alert=True)
    data = {"kredit_turi": turi, "ish_joyi": ish_joyi, "kredit_summasi": summa, "muddat": muddat, "yillik_daromad": kiritilgan,
            "oylik_daromad": kiritilgan if turi == "pensiya" else monthly_income(kiritilgan), "mavjud_tolovlar": mavjud, "jadval": jadval}
    await call.answer()
    try:
        await call.message.edit_text(result_text(data, float(p["rate"])), parse_mode="HTML", reply_markup=natija_kb(data))
    except TelegramBadRequest as e:                     # tugma ikki marta bosilgan
        if "not modified" not in str(e):
            raise


# ===================== CANCEL / RESTART =====================

@router.callback_query(F.data == "sc_cancel")
async def cb_cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer()
    await call.message.edit_text("❌ Scoring bekor qilindi.")


@router.callback_query(F.data == "sc_restart")
async def cb_restart(call: CallbackQuery, state: FSMContext):
    if not await is_staff(call.from_user.id):           # eski xabardagi tugma: odam ishdan ketgan bo'lishi mumkin
        return await call.answer("⛔ Bu bo'lim faqat xodimlar uchun.", show_alert=True)
    await state.clear()
    await call.answer()
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(
        "🧮 <b>Scoring — Qarz yuki hisoblash</b>\n\nKredit turini tanlang:",
        reply_markup=kredit_turi_kb(),
        parse_mode="HTML",
    )
    await state.set_state(ScoringFSM.kredit_turi)
