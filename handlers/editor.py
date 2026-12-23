"""Ma'lumotlarni bot ichida tahrirlash — FAQAT bosh admin (ADMIN_ID).

/tahrir (yoki /admin -> "🗂 Ma'lumotlar"):
  💳 Kredit turlari — foiz, limit, muddat, shartlar, hujjatlar, rasmlar; yangi tur
  📍 Filiallar       — manzil, telefonlar, lokatsiya; yangi filial
  ⚙️ Matn va kontaktlar — start matni, telefonlar, manzil, ish vaqti...
  🖼 Rasmlar          — har bir bo'lim rasmlari (qo'shish / almashtirish / o'chirish)

Har bir jadval quyidagi ENTITIES ro'yxatida tasvirlangan; yangi jadvalni
tahrirlanadigan qilish uchun shu yerga bitta Ent qo'shish kifoya.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import content, media
from core.auth import IsHeadAdmin
from core.db import DBError, db
from core.geo import resolve_coords
from core.loan import fmt, parse_float, parse_int

logger = logging.getLogger(__name__)
router = Router()
router.message.filter(IsHeadAdmin())
router.callback_query.filter(IsHeadAdmin())

PAGE = 15


@dataclass(frozen=True)
class Fld:
    name: str
    label: str
    kind: str = "text"      # text | lines | int | float | money | bool | coords
    hint: str = ""


@dataclass(frozen=True)
class Ent:
    code: str
    table: str
    pk: str
    label: str
    order: str
    fields: tuple[Fld, ...]
    has_updated_at: bool = False

    def field(self, name: str) -> Fld:
        return next(f for f in self.fields if f.name == name)


PRODUCT = Ent("p", "products", "key", "💳 Kredit turlari", "sort.asc,title.asc", (
    Fld("title", "Tugma nomi"),
    Fld("emoji", "Emoji"),
    Fld("heading", "Sarlavha"),
    Fld("audience", "Ro'yxatdagi tavsif", hint="\"Kredit turlari\" sahifasidagi qator"),
    Fld("conditions", "Shartlar", "lines", "Har qatorga bitta shart. Muddat va summa qatorlari avtomatik qo'shiladi."),
    Fld("documents", "Hujjatlar", "lines", "Har qatorga bitta hujjat."),
    Fld("rate", "Foiz %", "float", "Yillik foiz, masalan: 20 yoki 17.5"),
    Fld("min_amount", "Min summa", "money", "Masalan: 3000000 yoki 3 mln"),
    Fld("max_amount", "Max summa", "money", "Masalan: 30000000 yoki 30 mln"),
    Fld("min_months", "Min muddat (oy)", "int"),
    Fld("max_months", "Max muddat (oy)", "int"),
    Fld("grace_days", "Foizsiz kunlar", "int", "30 — birinchi oy foizsiz. 0 — yo'q."),
    Fld("car_year", "Avto yilini so'rash", "bool"),
    Fld("new_car_rate", "Yangi avto foizi %", "float", "So'nggi 5 yilda ishlab chiqarilgan avto uchun"),
    Fld("media_key", "Rasm kaliti", hint="Media ombordagi heshteg, masalan: pensiya"),
    Fld("sort", "Tartib raqami", "int", "Kichigi yuqorida turadi"),
    Fld("active", "Foydalanuvchilarga ko'rinadi", "bool"),
), has_updated_at=True)

BRANCH = Ent("b", "branches", "id", "📍 Filiallar", "region.asc,sort.asc,name.asc", (
    Fld("name", "Filial nomi"),
    Fld("region", "Viloyat"),
    Fld("district", "Tuman / shahar"),
    Fld("address", "Manzil"),
    Fld("manager", "Boshqaruvchi"),
    Fld("manager_phone", "Boshqaruvchi tel."),
    Fld("office_phone", "Filial tel."),
    Fld("reception", "Qabulxona"),
    Fld("credit_dept", "Kredit bo'limi"),
    Fld("collection_dept", "Unduruv bo'limi"),
    Fld("accounting", "Buxgalteriya"),
    Fld("internal_number", "Ichki nomer"),
    Fld("responsible", "Mas'ul xodim"),
    Fld("map_url", "Google Maps havola", hint="Havola yuborsangiz koordinata ham avtomatik olinadi"),
    Fld("coords", "Lokatsiya", "coords", "📎 -> Joylashuv yuboring yoki \"40.02, 67.58\" yozing"),
    Fld("sort", "Tartib raqami", "int"),
    Fld("active", "Foydalanuvchilarga ko'rinadi", "bool"),
))

ENTITIES = {e.code: e for e in (PRODUCT, BRANCH)}
NUMERIC = {"rate", "min_amount", "max_amount", "min_months", "max_months", "grace_days", "new_car_rate"}
MEDIA_SECTIONS = {"promo": "Start xabari rasmi", "kredit_banner": "\"Kredit turlari\" banneri"}


class EditFSM(StatesGroup):
    value = State()
    new = State()
    media = State()


# ── Yordamchilar ──────────────────────────────────────────────────────────
def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text=t, callback_data=d) for t, d in row] for row in rows if row])


def pairs(items: list[tuple[str, str]], n: int = 2) -> list[list[tuple[str, str]]]:
    return [items[i:i + n] for i in range(0, len(items), n)]


async def show(event: CallbackQuery | Message, text: str, markup: InlineKeyboardMarkup | None = None):
    """Callback bo'lsa — xabarni tahrirlaydi, aks holda yangisini yuboradi."""
    if isinstance(event, CallbackQuery):
        await event.answer()
        try:
            return await event.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
        except Exception:  # noqa: BLE001 — rasmli xabar yoki o'zgarmagan matn
            return await event.message.answer(text, reply_markup=markup, disable_web_page_preview=True)
    return await event.answer(text, reply_markup=markup, disable_web_page_preview=True)


def esc(v, limit: int = 0) -> str:
    s = "" if v is None else str(v)
    if limit and len(s) > limit:
        s = s[:limit] + "…"
    return html.escape(s)


def shown(f: Fld, row: dict) -> str:
    if f.kind == "coords":
        return f"{row['lat']}, {row['lng']}" if row.get("lat") is not None else "—"
    v = row.get(f.name)
    if v is None or v == "":
        return "—"
    if f.kind == "bool":
        return "✅ ha" if v else "❌ yo'q"
    if f.kind == "money":
        return f"{fmt(v)} so'm"
    if f.kind == "lines":
        return f"{len(str(v).splitlines())} qator"
    return esc(v, 50)


def title_of(ent: Ent, row: dict) -> str:
    if ent is PRODUCT:
        return f"{row.get('emoji') or ''} {row['title']}"
    return f"{row.get('name')} ({row.get('district') or row.get('region') or '—'})"


def parse_money(text: str | None) -> int | None:
    t = (text or "").lower().replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(mln|million|млн)", t)
    if m:
        return int(float(m.group(1)) * 1_000_000)
    return parse_int(t)


def slug(text: str) -> str:
    tr = str.maketrans("ʻʼ'`‘’", "      ")
    s = re.sub(r"[^a-z0-9]+", "_", text.lower().translate(tr)).strip("_")
    return s[:30] or "kredit"


async def fetch(ent: Ent, pk: str) -> dict | None:
    rows = await db.select(ent.table, **{ent.pk: f"eq.{pk}"})
    return rows[0] if rows else None


async def save(ent: Ent, pk: str, values: dict) -> None:
    if ent.has_updated_at:
        values = {**values, "updated_at": datetime.now(timezone.utc).isoformat()}
    await db.update(ent.table, values, **{ent.pk: f"eq.{pk}"})
    content.invalidate()


# ── Bosh menyu ────────────────────────────────────────────────────────────
HOME_KB = kb([("💳 Kredit turlari", "ed:l:p:0"), ("📍 Filiallar", "ed:l:b:0")],
             [("⚙️ Matn va kontaktlar", "ed:s")],
             [("🖼 Start rasmi", "ed:m:promo"), ("🖼 Kredit banneri", "ed:m:kredit_banner")],
             [("✖️ Yopish", "ed:close")])


@router.message(Command("tahrir"))
async def cmd_edit(msg: Message, state: FSMContext):
    await state.clear()
    await show(msg, "🗂 <b>Ma'lumotlarni tahrirlash</b>\nNimani o'zgartiramiz?", HOME_KB)


@router.callback_query(F.data == "ed:home")
async def cb_home(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(call, "🗂 <b>Ma'lumotlarni tahrirlash</b>\nNimani o'zgartiramiz?", HOME_KB)


@router.callback_query(F.data == "ed:close")
async def cb_close(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.answer()
    await call.message.delete()


@router.callback_query(F.data == "ed:x")
async def cb_cancel(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    back = data.get("back", "ed:home")
    await show(call, "❌ Bekor qilindi.", kb([("⬅️ Ortga", back)]))


# ── Ro'yxat ───────────────────────────────────────────────────────────────
@router.callback_query(F.data.startswith("ed:l:"))
async def cb_list(call: CallbackQuery, state: FSMContext):
    await state.clear()
    _, _, code, page = call.data.split(":")
    ent, page = ENTITIES[code], int(page)
    rows = await db.select_all(ent.table, order=ent.order)
    chunk = rows[page * PAGE:(page + 1) * PAGE]
    items = [((("" if r.get("active") else "🚫 ") + title_of(ent, r))[:60],
              f"ed:v:{code}:{r[ent.pk]}") for r in chunk]
    nav = []
    if page:
        nav.append(("◀️", f"ed:l:{code}:{page - 1}"))
    if (page + 1) * PAGE < len(rows):
        nav.append(("▶️", f"ed:l:{code}:{page + 1}"))
    text = f"<b>{ent.label}</b> — {len(rows)} ta\n🚫 — foydalanuvchilarga ko'rinmaydi"
    await show(call, text, kb(*pairs(items, 1 if ent is BRANCH else 2), nav,
                              [("➕ Yangi qo'shish", f"ed:n:{code}")], [("⬅️ Ortga", "ed:home")]))


# ── Bitta yozuv ───────────────────────────────────────────────────────────
async def render_card(event, ent: Ent, pk: str, note: str = ""):
    row = await fetch(ent, pk)
    if not row:
        return await show(event, "❗ Topilmadi (o'chirilgan bo'lishi mumkin).", kb([("⬅️ Ro'yxat", f"ed:l:{ent.code}:0")]))
    lines = [f"<b>{esc(title_of(ent, row))}</b>", ""]
    lines += [f"• {f.label}: {shown(f, row)}" for f in ent.fields]
    if note:
        lines += ["", note]
    edit_btns = [(f"✏️ {f.label}", f"ed:f:{ent.code}:{pk}:{f.name}") for f in ent.fields if f.kind != "bool"]
    bool_btns = [(("✅ " if row.get(f.name) else "❌ ") + f.label, f"ed:t:{ent.code}:{pk}:{f.name}")
                 for f in ent.fields if f.kind == "bool"]
    extra = [("👁 Ko'rinishi", f"ed:p:{ent.code}:{pk}")]
    if ent is PRODUCT:
        extra.append(("🖼 Rasmlar", f"ed:m:{row.get('media_key') or pk}"))
    await show(event, "\n".join(lines), kb(*pairs(edit_btns), *pairs(bool_btns, 1), extra,
                                           [("🗑 O'chirish", f"ed:d:{ent.code}:{pk}"),
                                            ("⬅️ Ro'yxat", f"ed:l:{ent.code}:0")]))


@router.callback_query(F.data.startswith("ed:v:"))
async def cb_view(call: CallbackQuery, state: FSMContext):
    await state.clear()
    _, _, code, pk = call.data.split(":", 3)
    await render_card(call, ENTITIES[code], pk)


@router.callback_query(F.data.startswith("ed:p:"))
async def cb_preview(call: CallbackQuery, bot: Bot):
    """Foydalanuvchi qanday ko'rishini ko'rsatadi."""
    _, _, code, pk = call.data.split(":", 3)
    await call.answer()
    if code == "p":
        from handlers.products import send_product   # aylanma importdan qochish
        await send_product(bot, call.from_user.id, pk, preview=True)
    else:
        from handlers.filial import branch_text
        row = await fetch(BRANCH, pk)
        if row:
            await call.message.answer(await branch_text(row, full=True), disable_web_page_preview=True)


@router.callback_query(F.data.startswith("ed:t:"))
async def cb_toggle(call: CallbackQuery):
    _, _, code, pk, name = call.data.split(":", 4)
    ent = ENTITIES[code]
    row = await fetch(ent, pk)
    if row:
        await save(ent, pk, {name: not row.get(name)})
    await render_card(call, ent, pk, "✅ Saqlandi.")


@router.callback_query(F.data.startswith("ed:f:"))
async def cb_field(call: CallbackQuery, state: FSMContext):
    _, _, code, pk, name = call.data.split(":", 4)
    ent = ENTITIES[code]
    f, row = ent.field(name), await fetch(ent, pk) or {}
    current = shown(f, row) if f.kind in ("coords", "money") else esc(row.get(name)) or "—"
    await state.set_state(EditFSM.value)
    await state.update_data(ent=code, pk=pk, field=name, back=f"ed:v:{code}:{pk}")
    text = (f"✏️ <b>{f.label}</b>\n\nHozirgi qiymat:\n<code>{current}</code>\n\n"
            f"{f.hint + chr(10) if f.hint else ''}Yangi qiymatni yuboring:")
    await show(call, text, kb([("🧹 Bo'shatish", "ed:c"), ("❌ Bekor", "ed:x")]))


async def parse_value(f: Fld, msg: Message):
    """(qiymatlar_dict | None, xato_matni)"""
    if f.kind == "coords":
        coords = ((msg.location.latitude, msg.location.longitude) if msg.location
                  else await resolve_coords(msg.text))
        return ({"lat": coords[0], "lng": coords[1]}, "") if coords else (None, "❗ Lokatsiyani aniqlab bo'lmadi.")
    if not msg.text:
        return None, "❗ Matn yuboring."
    if f.kind in ("int", "float", "money"):
        v = {"int": parse_int, "float": parse_float, "money": parse_money}[f.kind](msg.text)
        return ({f.name: v}, "") if v is not None else (None, "❗ Raqam kiriting.")
    # Filial maydonlari oddiy matn: ko'rsatishda ekranlanadi (aks holda havoladagi & buzilib ketadi)
    value = (slug(msg.text) if f.name == "media_key" else
             msg.text.strip() if f in BRANCH.fields else msg.html_text.strip())
    out = {f.name: value}
    if f.name == "map_url":                     # havoladan koordinata ham olamiz
        coords = await resolve_coords(msg.text)
        if coords:
            out.update(lat=coords[0], lng=coords[1])
    return out, ""


def sanity_note(row: dict) -> str:
    warn = []
    if row.get("min_amount") and row.get("max_amount") and row["min_amount"] > row["max_amount"]:
        warn.append("min summa max summadan katta")
    if row.get("min_months") and row.get("max_months") and row["min_months"] > row["max_months"]:
        warn.append("min muddat max muddatdan katta")
    return ("⚠️ Diqqat: " + ", ".join(warn)) if warn else ""


@router.message(EditFSM.value, ~F.text.startswith("/"))
async def on_value(msg: Message, state: FSMContext):
    data = await state.get_data()
    if data["ent"] == "s":
        return await on_setting_value(msg, state, data)
    ent = ENTITIES[data["ent"]]
    f = ent.field(data["field"])
    values, err = await parse_value(f, msg)
    if values is None:
        return await msg.answer(err, reply_markup=kb([("❌ Bekor", "ed:x")]))
    try:
        await save(ent, data["pk"], values)
    except DBError as e:
        return await msg.answer(f"❌ Saqlanmadi: {esc(e, 200)}")
    await state.clear()
    await after_save(msg, ent, data["pk"], f.name)


async def after_save(event, ent: Ent, pk: str, name: str):
    note = "✅ Saqlandi."
    if ent is PRODUCT:
        row = await fetch(ent, pk) or {}
        note = "\n".join(filter(None, [note, sanity_note(row)]))
        if name in NUMERIC and await media.items(row.get("media_key") or pk):
            note += ("\n\n🖼 <b>Rasmlarda eski raqamlar qolgan bo'lishi mumkin.</b>\n"
                     "\"🖼 Rasmlar\" bo'limida yangisi bilan almashtiring yoki eskilarini o'chiring.")
    await render_card(event, ent, pk, note)


@router.callback_query(F.data == "ed:c", EditFSM.value)
async def cb_clear_value(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    if data["ent"] == "s":
        await content.set_value(data["field"], None)
        return await render_setting(call, data["field"], "↩️ Standart qiymatga qaytarildi.")
    ent = ENTITIES[data["ent"]]
    name = data["field"]
    if name in ("title", "name", "emoji"):
        return await render_card(call, ent, data["pk"], "❗ Bu maydon bo'sh bo'lishi mumkin emas.")
    values = {"lat": None, "lng": None} if name == "coords" else {name: None}
    if name == "grace_days":
        values = {name: 0}
    await save(ent, data["pk"], values)
    await after_save(call, ent, data["pk"], name)


# ── Yangi yozuv ───────────────────────────────────────────────────────────
@router.callback_query(F.data.startswith("ed:n:"))
async def cb_new(call: CallbackQuery, state: FSMContext):
    code = call.data.split(":")[2]
    await state.set_state(EditFSM.new)
    await state.update_data(ent=code, back=f"ed:l:{code}:0")
    what = "kredit turi nomini (tugmadagi)" if code == "p" else "filial nomini"
    await show(call, f"➕ Yangi {what} yuboring:", kb([("❌ Bekor", "ed:x")]))


@router.message(EditFSM.new, F.text, ~F.text.startswith("/"))
async def on_new(msg: Message, state: FSMContext):
    code = (await state.get_data())["ent"]
    ent, name = ENTITIES[code], msg.text.strip()[:60]
    await state.clear()
    try:
        if ent is PRODUCT:
            keys = {p["key"] for p in await content.products(True)}
            key, i = slug(name), 2
            while key in keys:
                key, i = f"{slug(name)}_{i}", i + 1
            await db.insert("products", {"key": key, "title": name, "heading": name, "media_key": key,
                                         "sort": 100 + len(keys) * 10, "active": False})
            pk = key
        else:
            rows = await db.insert("branches", {"name": name, "active": False}, returning=True)
            pk = str(rows[0]["id"])
    except DBError as e:
        return await msg.answer(f"❌ Qo'shilmadi: {esc(e, 200)}")
    content.invalidate()
    await render_card(msg, ent, pk, "✅ Qo'shildi. Maydonlarni to'ldiring, so'ng "
                                    "\"Foydalanuvchilarga ko'rinadi\" ni yoqing.")


# ── O'chirish ─────────────────────────────────────────────────────────────
@router.callback_query(F.data.startswith("ed:d:"))
async def cb_delete(call: CallbackQuery):
    _, _, code, pk = call.data.split(":", 3)
    ent = ENTITIES[code]
    row = await fetch(ent, pk)
    if not row:
        return await call.answer("Topilmadi", show_alert=True)
    await show(call, f"🗑 <b>{esc(title_of(ent, row))}</b> butunlay o'chirilsinmi?\n\n"
                     "Faqat yashirish kerak bo'lsa — \"Foydalanuvchilarga ko'rinadi\" ni o'chiring.",
               kb([("✅ Ha, o'chirish", f"ed:D:{code}:{pk}"), ("❌ Yo'q", f"ed:v:{code}:{pk}")]))


@router.callback_query(F.data.startswith("ed:D:"))
async def cb_delete_yes(call: CallbackQuery):
    _, _, code, pk = call.data.split(":", 3)
    ent = ENTITIES[code]
    await db.delete(ent.table, **{ent.pk: f"eq.{pk}"})
    content.invalidate()
    await show(call, "🗑 O'chirildi.", kb([("⬅️ Ro'yxat", f"ed:l:{code}:0")]))


# ── Matn va kontaktlar ────────────────────────────────────────────────────
@router.callback_query(F.data == "ed:s")
async def cb_settings(call: CallbackQuery, state: FSMContext):
    await state.clear()
    items = [(label, f"ed:sv:{key}") for key, (label, _, _) in content.SETTINGS.items()]
    await show(call, "⚙️ <b>Matn va kontaktlar</b>\nO'zgartirmoqchi bo'lganingizni tanlang:",
               kb(*pairs(items), [("⬅️ Ortga", "ed:home")]))


async def render_setting(event, key: str, note: str = ""):
    label, default, _ = content.SETTINGS[key]
    value = await content.get(key)
    mark = " <i>(standart)</i>" if value == default else ""
    text = f"⚙️ <b>{label}</b>{mark}\n\n{value}\n\n{note}".strip()
    await show(event, text, kb([("✏️ O'zgartirish", f"ed:sf:{key}"), ("↩️ Standart", f"ed:sr:{key}")],
                               [("⬅️ Ortga", "ed:s")]))


@router.callback_query(F.data.startswith("ed:sv:"))
async def cb_setting(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await render_setting(call, call.data[6:])


@router.callback_query(F.data.startswith("ed:sr:"))
async def cb_setting_reset(call: CallbackQuery):
    key = call.data[6:]
    await content.set_value(key, None)
    await render_setting(call, key, "↩️ Standart qiymatga qaytarildi.")


@router.callback_query(F.data.startswith("ed:sf:"))
async def cb_setting_edit(call: CallbackQuery, state: FSMContext):
    key = call.data[6:]
    label, _, kind = content.SETTINGS[key]
    await state.set_state(EditFSM.value)
    await state.update_data(ent="s", field=key, back=f"ed:sv:{key}")
    hint = ("📎 -> Joylashuv yuboring yoki \"40.02, 67.58\" / Google Maps havolasini yozing."
            if kind == "coords" else "Butun son yuboring." if kind == "int"
            else "Telegram'dagi qalin/kursiv formatlash saqlanadi.")
    await show(call, f"✏️ <b>{label}</b>\n\nHozirgi qiymat:\n<code>{esc(await content.get(key))}</code>\n\n"
                     f"{hint}\nYangi qiymatni yuboring:",
               kb([("↩️ Standart", "ed:c"), ("❌ Bekor", "ed:x")]))


async def on_setting_value(msg: Message, state: FSMContext, data: dict):
    key = data["field"]
    if content.SETTINGS[key][2] == "coords":
        coords = ((msg.location.latitude, msg.location.longitude) if msg.location
                  else await resolve_coords(msg.text))
        if not coords:
            return await msg.answer("❗ Lokatsiyani aniqlab bo'lmadi.", reply_markup=kb([("❌ Bekor", "ed:x")]))
        value = f"{coords[0]:.6f}, {coords[1]:.6f}"
    elif content.SETTINGS[key][2] == "int":
        if not (msg.text or "").strip().isdigit():
            return await msg.answer("❗ Butun son yuboring (masalan: 3).", reply_markup=kb([("❌ Bekor", "ed:x")]))
        value = str(int(msg.text.strip()))
    elif msg.text:
        value = msg.html_text.strip()
    else:
        return await msg.answer("❗ Matn yuboring.")
    await state.clear()
    await content.set_value(key, value)
    await render_setting(msg, key, "✅ Saqlandi.")


# ── Rasmlar ───────────────────────────────────────────────────────────────
def media_title(key: str) -> str:
    return MEDIA_SECTIONS.get(key, f"#{key}")


@router.callback_query(F.data.startswith("ed:m:"))
async def cb_media(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    key = call.data[5:]
    await call.answer()
    active = await media.items(key)
    for i, m in enumerate(active[:10], 1):
        try:
            await bot.copy_message(call.from_user.id, m["chat_id"], m["message_id"],
                                   caption=f"{media_title(key)} — {i}",
                                   reply_markup=kb([("🗑 Shu rasmni o'chirish", f"ed:mx:{m['id']}")]))
        except Exception as e:  # noqa: BLE001
            logger.warning("media %s ko'rsatilmadi: %s", m["id"], e)
    local = media._local_files(key)
    if active:
        text = (f"🖼 <b>{media_title(key)}</b>: {len(active)} ta faol rasm (yuqorida).\n"
                "Foydalanuvchiga ulardan biri tasodifiy chiqadi.")
    elif local and not await media.items(key, active_only=False):
        text = (f"🖼 <b>{media_title(key)}</b>: serverdagi eski fayllar ishlatilmoqda ({len(local)} ta).\n"
                "Yangi rasm qo'shsangiz, faqat yangilari chiqadi.")
    else:
        text = f"🖼 <b>{media_title(key)}</b>: rasm yo'q — faqat matn chiqadi."
    text += ("\n\n♻️ <b>Almashtirish</b> — yangi rasm yuklanadi, eskilarining hammasi o'chadi "
             "(foiz yoki limit o'zgarganda shuni bosing).")
    await call.message.answer(text, reply_markup=kb(
        [("➕ Qo'shish", f"ed:ma:0:{key}"), ("♻️ Almashtirish", f"ed:ma:1:{key}")],
        [("🚫 Hammasini o'chirish", f"ed:mo:{key}")], [("⬅️ Ortga", "ed:home")]))


@router.callback_query(F.data.startswith("ed:mx:"))
async def cb_media_remove(call: CallbackQuery):
    await media.set_active(int(call.data[6:]), False)
    await call.answer("O'chirildi")
    await call.message.delete()


@router.callback_query(F.data.startswith("ed:mo:"))
async def cb_media_off(call: CallbackQuery):
    key = call.data[6:]
    await media.deactivate_key(key)
    await show(call, f"🚫 {media_title(key)}: barcha rasmlar o'chirildi. Endi faqat matn chiqadi.",
               kb([("➕ Yangi rasm qo'shish", f"ed:ma:0:{key}")], [("⬅️ Ortga", "ed:home")]))


@router.callback_query(F.data.startswith("ed:ma:"))
async def cb_media_add(call: CallbackQuery, state: FSMContext):
    _, _, replace, key = call.data.split(":", 3)
    await state.set_state(EditFSM.media)
    await state.update_data(mkey=key, replace=replace == "1", back=f"ed:m:{key}")
    what = "Yangi rasm/videoni yuboring — eskilari o'chadi." if replace == "1" else "Rasm yoki video yuboring:"
    await show(call, f"🖼 <b>{media_title(key)}</b>\n{what}", kb([("❌ Bekor", "ed:x")]))


@router.message(EditFSM.media, F.photo | F.video | F.animation)
async def on_media(msg: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    try:
        await media.store(bot, msg, data["mkey"], replace=data["replace"])
    except (RuntimeError, DBError) as e:
        await state.clear()
        return await msg.answer(f"❌ Saqlanmadi: {esc(e, 200)}")
    # Almashtirishdan keyin qo'shimcha rasmlar oddiy "qo'shish" bo'lib davom etadi
    await state.update_data(replace=False)
    done = "♻️ Almashtirildi — eski rasmlar o'chirildi." if data["replace"] else "✅ Qo'shildi."
    await msg.answer(f"{done}\nYana rasm yuborishingiz mumkin yoki tugating.",
                     reply_markup=kb([("✅ Tayyor", f"ed:m:{data['mkey']}")]))


@router.message(EditFSM.media, ~F.text.startswith("/"))
async def on_media_wrong(msg: Message):
    await msg.answer("❗ Rasm, video yoki GIF yuboring.", reply_markup=kb([("❌ Bekor", "ed:x")]))
