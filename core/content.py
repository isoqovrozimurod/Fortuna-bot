"""Bot matnlari, kontaktlar va kredit turlari — bazadan o'qiladi.

Bosh admin ularni bot ichida (/admin -> Ma'lumotlar) o'zgartiradi, kod
o'zgartirish yoki qayta deploy kerak emas. Bazada qiymat bo'lmasa —
quyidagi standart qiymat ishlatiladi.
"""
from __future__ import annotations

import logging
import time

from .config import settings
from .db import DBError, db
from .loan import fmt

logger = logging.getLogger(__name__)

# key: (admin ko'radigan nom, standart qiymat, turi)
SETTINGS: dict[str, tuple[str, str, str]] = {
    "promo": ("Start xabari (asosiy matn)", (
        "<b>✅FORTUNA BIZNES ENDI G'ALLAOROLDA</b>\n\n"
        "💸SIZGA PUL KERAKMI? MUAMMOSIZ, 2 SOATDA NAQD PULDA KREDIT OLING\n\n"
        "🌐 FORTUNA BIZNES mikromoliya tashkiloti G'ALLAOROL filiali har doim sizga yordam berishga tayyor\n"
        "🗄Naqt pul ko'rinishidagi mikroqarzlar\n"
        "💎\"Fortuna Biznes\" mikromoliya tashkiloti G'ALLAOROL filiali bilan moliyaviy "
        "muammolaringizni tez va oson xal qiling"), "text"),
    "phones": ("Ofis telefonlari", (
        "☎️+998551510040\n📱+998992510040      24/7⏳\n"
        "☎️+998724321500\n📱+998953754540      24/7⏳"), "text"),
    "product_phones": ("Kredit kartasidagi telefonlar", "📱 +998 99 251 00 40\n📱 +998 95 375 45 40", "text"),
    "telegram": ("Telegram sahifa", "@Gallaorol_FB", "text"),
    "bot_link": ("Telegram bot", "@fortunakredit_bot", "text"),
    "work_hours": ("Ish vaqti", "Ish vaqti dushanbadan jumagacha 09:00 dan 18:00 gacha", "text"),
    "address": ("Ofis manzili", "G'allaorol tumani, G'.G'ulom MFY Mustaqillik ko'chasi 28-uy", "text"),
    "landmark": ("Mo'ljal", "1-son Sport maktabi yonida", "text"),
    "location": ("Ofis lokatsiyasi", "40.024361, 67.589167", "coords"),
    "call_center": ("Call-markaz raqami", "+998558084000", "text"),
    "ad_channel": ("Reklama kanali havolasi", settings.ad_channel_link, "text"),
    "calc_free": ("Kalkulyator: tekin imkoniyatlar soni", "1", "int"),
    "calc_per_ref": ("Kalkulyator: har bir taklif uchun imkoniyat", "3", "int"),
    "calc_admin_ref": ("Kalkulyator: admin havolasi bilan kelganga va sub_admin taklifi uchun bonus", "5", "int"),
    "calc_per_10": ("Kalkulyator: har 10 ta taklif uchun qo'shimcha bonus", "5", "int"),
    "tanlov_shart": ("Tanlov: xodimlarga ko'rinadigan shartlar", (
        "🎯 <b>HAFTALIK REKLAMA TANLOVI</b>\n\n"
        "Telegram va Instagram uchun reklama rasmi yoki videosini tayyorlang va shu yerga yuboring.\n\n"
        "📌 <b>Shartlar:</b>\n"
        "• Har bir xodim qatnashadi\n"
        "• Haftasiga faqat <b>bitta</b> fayl. Yuborilgach, almashtirib bo'lmaydi\n"
        "• Qabul: har juma soat 08:00 gacha (shanba va yakshanba ham hisobga olinadi)\n"
        "• Ishni boshliq 1 dan 10 gacha baholaydi, qo'yilgan ball o'zgarmaydi\n"
        "• 🖼 Rasm ham, 🎬 video ham bo'ladi. Videoning yuqori ball olish ehtimoli katta\n"
        "• 🎙 O'zingiz yoki boshqa odam gapirgan jonli videoning yutish imkoniyati eng yuqori\n"
        "• Ish o'zingizniki va yangi bo'lsin\n\n"
        "🏆 <b>Ikki yo'nalishda g'olib aniqlanadi:</b>\n"
        "1. 🎨 <b>Creator</b>: eng yuqori ball olgan reklama ishi\n"
        "2. 📣 <b>Screenshot</b>: hafta davomida eng ko'p reklama tarqatgan xodim (guruhdagi screenshotlar bo'yicha)\n\n"
        "🎁 G'oliblar rag'batlantiriladi va ismi yozilgan sertifikat oladi. Eng yaxshi ishlar sahifalarimizga joylanadi."), "text"),
    # Haqiqiy summalar faqat bazada (bot_kv): GitHub'dagi kod ochiq, bu yerga yozilmasin
    "tanlov_1": ("Tanlov: 1-yo'nalish (Creator) mukofoti, so'm (xodimlarga ko'rinmaydi)", "0", "int"),
    "tanlov_2": ("Tanlov: 2-yo'nalish (Screenshot) mukofoti, so'm (xodimlarga ko'rinmaydi)", "0", "int"),
    "creator_links": ("Scoring dasturidagi Creator oynasi: profillar. Har qatorda nomi va https havolasi, masalan: Instagram https://instagram.com/nom. Bo'sh bo'lsa Telegram profil va kanal chiqadi", "", "text"),
    "guide_extra": ("Xodimlar qo'llanmasi (Scoring dasturida): qo'shimcha bo'limlar. # bilan boshlangan qator yangi bo'lim sarlavhasi", "", "text"),
    "credit_intro": ("\"Kredit turlari\" sarlavhasi", "💸 <b>Kreditni quyidagi shaxslar olishlari mumkin:</b>", "text"),
}

_TTL = 60
_cache: dict = {"at": float("-inf"), "kv": {}, "products": [], "branches": []}


def invalidate() -> None:
    _cache["at"] = float("-inf")      # 0 emas: monotonic() yangi yongan serverda juda kichik, kesh "yangi" ko'rinib qolardi


async def _load() -> None:
    if time.monotonic() - _cache["at"] < _TTL:
        return
    try:
        kv = await db.select("bot_kv", select="key,value", key="like.s:*")
        prods = await db.select("products", order="sort.asc,title.asc")
        branches = await db.select_all("branches", order="region.asc,sort.asc,name.asc")
        _cache.update(kv={r["key"][2:]: r["value"] for r in kv}, products=prods,
                      branches=branches, at=time.monotonic())
    except DBError as e:
        logger.error("Kontent bazadan o'qilmadi (eski nusxa ishlatiladi): %s", e)
        _cache["at"] = time.monotonic() - _TTL + 10      # 10 s dan keyin qayta urinish


# ── Sozlamalar ────────────────────────────────────────────────────────────
async def get(key: str) -> str:
    await _load()
    value = _cache["kv"].get(key)
    return value if isinstance(value, str) and value.strip() else SETTINGS[key][1]


async def get_all() -> dict[str, str]:
    await _load()
    return {k: await get(k) for k in SETTINGS}


async def set_value(key: str, value: str | None) -> None:
    """value=None -> standart qiymatga qaytarish."""
    if value is None:
        await db.delete("bot_kv", key=f"eq.s:{key}")
    else:
        await db.upsert("bot_kv", {"key": f"s:{key}", "value": value}, on_conflict="key")
    invalidate()


async def office_location() -> tuple[float, float] | None:
    from .geo import parse_coords
    return parse_coords(await get("location"))


async def contact_text() -> str:
    s = await get_all()
    return (f"{s['work_hours']}\n📍Manzil: {s['address']}\n🔎Mo'ljal: {s['landmark']}\n"
            f"\n📲 Call-markaz: <b>{s['call_center']}</b>\n\n"
            f"{s['phones']}\n<b>Telegram:</b> {s['telegram']}\n\n"
            f"🤖 <b>Telegram bot:</b> {s['bot_link']}")


async def promo_text() -> str:
    s = await get_all()
    return (f"{s['promo']}\n\n📲 Call-markaz: <b>{s['call_center']}</b>\n\n"
            f"{s['phones']}\n{s['telegram']}\n\n{s['work_hours']}\n"
            f"📍Manzil: {s['address']}\n🔎Mo'ljal: {s['landmark']}")


# ── Kredit turlari ────────────────────────────────────────────────────────
async def products(include_inactive: bool = False) -> list[dict]:
    await _load()
    return [p for p in _cache["products"] if include_inactive or p.get("active")]


async def product(key: str) -> dict | None:
    return next((p for p in await products(True) if p["key"] == key), None)


def lines(text: str | None) -> list[str]:
    return [ln.strip().lstrip("-–•· ").strip() for ln in (text or "").splitlines() if ln.strip()]


def money_range(lo: int | None, hi: int | None) -> str:
    if not hi:
        return ""
    if lo and lo != hi:
        if lo % 1_000_000 == 0 and hi % 1_000_000 == 0:
            return f"{lo // 1_000_000} – {hi // 1_000_000} mln so'mgacha"
        return f"{fmt(lo)} – {fmt(hi)} so'mgacha"
    return f"{hi // 1_000_000} mln so'mgacha" if hi % 1_000_000 == 0 else f"{fmt(hi)} so'mgacha"


def month_range(lo: int | None, hi: int | None) -> str:
    if not (lo or hi):
        return ""
    return f"{lo} – {hi} oy" if lo and hi and lo != hi else f"{hi or lo} oy"


def has_calculator(p: dict) -> bool:
    return bool(p.get("rate") and p.get("max_amount") and p.get("max_months"))


def conditions(p: dict) -> list[str]:
    conds = lines(p.get("conditions"))
    if p.get("grace_days"):
        conds.append(f"Dastlabki {p['grace_days']} kun foizsiz")
    if month_range(p.get("min_months"), p.get("max_months")):
        conds.append(f"Kredit muddati: {month_range(p.get('min_months'), p.get('max_months'))}")
    if money_range(p.get("min_amount"), p.get("max_amount")):
        conds.append(f"Kredit summasi: {money_range(p.get('min_amount'), p.get('max_amount'))}")
    return conds


def documents(p: dict) -> list[str]:
    return lines(p.get("documents"))


async def product_card(p: dict) -> str:
    out = [f"{p['emoji']} <b>{p.get('heading') or p['title']}:</b>", ""]
    out += [f"– {c}" for c in conditions(p)]
    docs = documents(p)
    if docs:
        out += ["", "📋 <b>Talab qilinadigan hujjatlar:</b>"] + [f"  • {d}" for d in docs]
    out += ["", "<b>Murojaat uchun:</b>", f"📲 Call-markaz: <b>{await get('call_center')}</b>", "",
            await get("product_phones"), "",
            f"🤖 <b>Telegram bot:</b> {await get('bot_link')}"]
    return "\n".join(out)


async def credit_intro() -> str:
    rows = [f"{p['emoji']} {p.get('audience') or p['title']}" for p in await products()]
    return await get("credit_intro") + "\n\n" + "\n".join(rows)


# ── Filiallar ─────────────────────────────────────────────────────────────
async def branches(include_inactive: bool = False) -> list[dict]:
    await _load()
    return [b for b in _cache["branches"] if include_inactive or b.get("active")]


async def branch(branch_id: int) -> dict | None:
    return next((b for b in await branches(True) if b["id"] == branch_id), None)
