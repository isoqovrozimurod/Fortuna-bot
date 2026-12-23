"""/download — bazadagi ro'yxatlarni Excel (xlsx) qilib yuborish (admin).

Sheets o'rniga ko'rish usullari:
  1) Supabase -> Table Editor -> "hisobot" sxemasi (o'zbekcha ustunli tayyor jadvallar);
  2) /download -> "📦 Hammasi (Excel)" — har varaq formatlangan, qotirilgan sarlavha bilan;
  3) Kunlik hisobot — har kuni 08:00 da shu Excel bosh adminga keladi (shu menyuda yoqiladi).

Zaxira nusxa — haftada bir marta butun baza (core/backup.py) bosh adminning shaxsiy chatiga; qo'lda ham olinadi.
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import io
import logging
from datetime import date, datetime

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import backup, content
from core.auth import IsAdmin, is_head_admin
from core.config import TZ, settings
from core.db import db, kv_get, kv_set

logger = logging.getLogger(__name__)
router = Router()
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


def _dt(v) -> str:
    if not v:
        return ""
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(TZ).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(v)


async def users_sheet():
    links = await db.select_all("bot_user_bots")
    by_user: dict[int, list[str]] = {}
    for r in links:
        by_user.setdefault(r["user_id"], []).append(f"{r['bot']}: {r['status']}")
    rows = [[i, u["id"], f"@{u['username']}" if u.get("username") else "", u.get("first_name") or "",
             u.get("last_name") or "", u.get("phone") or "", _dt(u.get("created_at")), _dt(u.get("updated_at")),
             ", ".join(by_user.get(u["id"], []))]
            for i, u in enumerate(await db.select_all("bot_users", order="created_at.asc"), 1)]
    return ["T/r", "Telegram ID", "Username", "Ism", "Familiya", "Telefon", "Qo'shilgan", "Oxirgi faollik",
            "Botlar / holati"], rows


async def staff_sheet():
    rows = [[i, s["id"], f"@{s['username']}" if s.get("username") else "", s.get("first_name") or "",
             s.get("last_name") or "", s.get("phone") or "", s.get("birthday") or "", s["status"],
             _dt(s.get("joined_at"))]
            for i, s in enumerate(await db.select_all("staff", order="joined_at.asc"), 1)]
    return ["T/r", "Telegram ID", "Username", "Ism", "Familiya", "Telefon", "Tug'ilgan sana", "Holati",
            "Qo'shilgan"], rows


async def ads_sheet():
    """Sheets'dagi "sub_adminlar" tuzilishi: xodim ma'lumotlari, oylar jami, joriy oy kunlari."""
    from handlers import reklama
    g = await reklama.sheet_grid()
    head = ["T/r", "Telegram ID", "Username", "Ism", "Familiya", "Telefon raqami", "Qo'shilgan sana", "Holati",
            "Birthday"]
    cols: list[tuple[str, str]] = []
    for m in g["months"]:
        if m == g["month"]:
            cols += [("d", d) for d in g["days"]] + [("t", m)]
        else:
            cols.append(("m", m))
    head += [date.fromisoformat(v).strftime("%d.%m.%Y") if k == "d" else
             g["labels"][v] + (" (jami)" if k == "t" else "") for k, v in cols]
    rows = []
    for r in g["rows"]:
        bd = date.fromisoformat(r["birthday"]).strftime("%d.%m.%Y") if r.get("birthday") else ""
        line = [r["tr"], r["id"], f"@{r['username']}" if r["username"] else "", r["first_name"], r["last_name"],
                r["phone"], _dt(r["joined_at"]), r["status"], bd]
        for k, v in cols:
            n = r["days"].get(v, 0) if k == "d" else sum(r["days"].values()) if k == "t" else r["months"].get(v, 0)
            line.append(n or None)
        rows.append(line)
    return head, rows


async def groups_sheet():
    rows = [[g.get("title") or "", g["chat_id"], g["bot"], g["status"], g["link_mode"],
             _dt(g.get("first_admin_at")), _dt(g.get("checked_at"))]
            for g in await db.select_all("tg_groups", order="title.asc")]
    return ["Guruh", "Chat ID", "Bot", "Holati", "Havola sozlamasi", "Admin bo'lgan", "Tekshirilgan"], rows


async def branches_sheet():
    cols = [("region", "Viloyat"), ("district", "Tuman/shahar"), ("name", "Filial"), ("address", "Manzil"),
            ("manager", "Boshqaruvchi"), ("manager_phone", "Shaxsiy raqam"), ("office_phone", "Filial raqami"),
            ("reception", "Qabulxona"), ("credit_dept", "Kredit bo'limi"), ("collection_dept", "Unduruv"),
            ("accounting", "Buxgalteriya"), ("internal_number", "Ichki nomer"), ("responsible", "Mas'ul"),
            ("map_url", "Lokatsiya"), ("active", "Faol")]
    rows = [[("Ha" if b[k] else "Yo'q") if k == "active" else (b.get(k) or "") for k, _ in cols]
            for b in await content.branches(include_inactive=True)]
    return [t for _, t in cols], rows


async def products_sheet():
    rows = [[p["sort"], f"{p['emoji']} {p['title']}", p["rate"], p["min_amount"], p["max_amount"],
             p["min_months"], p["max_months"], "Ha" if p["active"] else "Yo'q", p["key"]]
            for p in await content.products(include_inactive=True)]
    return ["Tartib", "Kredit turi", "Foiz", "Min summa", "Max summa", "Min oy", "Max oy", "Faol", "Kalit"], rows


SHEETS = {
    "users": ("👥 Foydalanuvchilar", users_sheet),
    "staff": ("🛡 Xodimlar", staff_sheet),
    "ads": ("📸 Reklama", ads_sheet),
    "groups": ("👥 Guruhlar", groups_sheet),
    "branches": ("🏢 Filiallar", branches_sheet),
    "products": ("💳 Kredit turlari", products_sheet),
}


# Raqamlar probel bilan: 1 000 · 25 052 · 124 254 256 (Excel tili qanday bo'lishidan qat'i nazar)
NUM_FMT = '[>=1000000]# ### ##0;[>=1000]# ##0;0'
PLAIN_NUMBERS = {"T/r", "Telegram ID", "Chat ID", "Tartib"}


def _cell(v):
    """Ismdagi boshqaruv belgilari butun hisobotni yiqitmasin."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    return ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v


def to_xlsx(sheets: list[tuple[str, list[str], list[list]]]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    head_fill, head_font = PatternFill("solid", fgColor="1F4E78"), Font(bold=True, color="FFFFFF")
    for title, headers, rows in sheets:
        ws = wb.create_sheet(title[:31])
        ws.append(headers)
        for r in rows:
            ws.append([_cell(v) for v in r])
        for cell in ws[1]:
            cell.fill, cell.font = head_fill, head_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.freeze_panes = "E2" if title.startswith("Reklama") else "A2"
        plain = {i for i, h in enumerate(headers, 1) if h in PLAIN_NUMBERS}      # ID, T/r — formatsiz
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"                 # "=" bilan boshlangan ism formula emas, matn
                if cell.column not in plain and isinstance(cell.value, int) and not isinstance(cell.value, bool):
                    cell.number_format = NUM_FMT                                 # 1 000 / 124 254 256
        for i, h in enumerate(headers, 1):
            width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:500] if i - 1 < len(r)])
            ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 6), 45)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def build(keys: list[str]) -> bytes:
    sheets = []
    for k in keys:
        label, fn = SHEETS[k]
        headers, rows = await fn()
        sheets.append((label.split(" ", 1)[1], headers, rows))
    return await asyncio.to_thread(to_xlsx, sheets)          # bot javob berishda davom etsin


async def send_report(bot: Bot, chat_id: int, keys: list[str], caption: str) -> None:
    data = await build(keys)
    name = f"fortuna_{datetime.now(TZ):%Y-%m-%d}.xlsx" if len(keys) > 1 else f"{keys[0]}_{datetime.now(TZ):%Y-%m-%d}.xlsx"
    await bot.send_document(chat_id, BufferedInputFile(data, filename=name), caption=caption)


async def daily_report(bot: Bot) -> None:
    """Scheduler: har kuni 08:00 (faqat bitta bot yuboradi — SHARED_JOBS qulfi bilan)."""
    if settings.admin_id and await kv_get("daily_report", False):
        try:
            await send_report(bot, settings.admin_id, list(SHEETS), "🗓 <b>Kunlik hisobot</b>")
        except Exception as e:  # noqa: BLE001
            logger.error("Kunlik hisobot yuborilmadi: %s", e)


# ── Zaxira nusxa va baza hajmi ────────────────────────────────────────────
def size_line(size: int) -> str:
    mb = 1024 * 1024
    return f"💽 Baza: {size / mb:.1f} / {backup.LIMIT // mb} MB ({size * 100 // backup.LIMIT}%)".replace(".", ",")


async def send_backup(bot: Bot) -> None:
    """Faqat bosh adminning shaxsiy chatiga: ichida telefon raqamlari bor."""
    data, info = await backup.make()
    rows = sum(info["rows"].values())
    await bot.send_document(settings.admin_id, BufferedInputFile(data, filename=f"fortuna_zaxira_{datetime.now(TZ):%Y-%m-%d}.zip"),
                            caption=f"💾 <b>Baza zaxirasi</b>\n📚 {len(info['rows'])} ta jadval, {rows} ta yozuv\n{size_line(info['size'])}\n\n"
                                    "🔒 Ichida telefon raqamlari bor, hech kimga yubormang. Tiklash tartibi: OQING.txt")
    await kv_set("backup_last", datetime.now(TZ).date().isoformat())
    if info["size"] >= backup.WARN:
        await bot.send_message(settings.admin_id, f"⚠️ <b>Baza to'lib boryapti</b>\n{size_line(info['size'])}\n\n"
                               "Limitdan oshsa, yangi ma'lumotlar yozilmay qoladi. Eski sertifikat rasmlarini tozalash "
                               "yoki Supabase'da pullik tarifga o'tish kerak.")


async def weekly_backup(bot: Bot) -> None:
    """Scheduler: har kuni 07:30 tekshiradi, oxirgisidan 7 kun o'tgan bo'lsa yuboradi (o'tkazib yuborilsa — ertasiga)."""
    if not settings.admin_id:
        return
    last = await kv_get("backup_last")
    if last and (datetime.now(TZ).date() - date.fromisoformat(last)).days < 7:
        return
    try:
        await send_backup(bot)
    except Exception as e:  # noqa: BLE001
        logger.exception("Zaxira yuborilmadi")
        with contextlib.suppress(Exception):
            await bot.send_message(settings.admin_id, f"⚠️ Baza zaxirasi tayyorlanmadi, ertaga yana urinaman.\n<code>{html.escape(str(e))[:300]}</code>")


async def menu_kb(user_id: int) -> InlineKeyboardMarkup:
    rows = [[Btn(text=label, callback_data=f"dl_{k}")] for k, (label, _) in SHEETS.items()]
    rows.append([Btn(text="📦 Hammasi (bitta Excel)", callback_data="dl_all")])
    if is_head_admin(user_id):
        on = await kv_get("daily_report", False)
        rows.append([Btn(text=f"🗓 Kunlik hisobot (08:00): {'✅ yoqilgan' if on else '▫️ o‘chiq'}",
                         callback_data="dl_daily")])
        rows.append([Btn(text="💾 Zaxira nusxa (butun baza)", callback_data="dl_backup")])
    rows.append([Btn(text="✖️ Yopish", callback_data="dl_close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("download"))
async def cmd_download(msg: Message):
    await msg.answer("📥 <b>Yuklab olish (Excel)</b>\n\nQaysi ro'yxat kerak?\n\n"
                     "💡 Brauzerda ko'rish: Supabase → Table Editor → <b>hisobot</b> sxemasi.",
                     reply_markup=await menu_kb(msg.from_user.id))


@router.callback_query(F.data.startswith("dl_"))
async def cb_download(call: CallbackQuery, bot: Bot):
    key = call.data[3:]
    if key == "close":
        return await call.message.delete()
    if key == "daily":
        if not is_head_admin(call.from_user.id):
            return await call.answer("⛔ Faqat bosh admin", show_alert=True)
        await kv_set("daily_report", not await kv_get("daily_report", False))
        await call.answer("✅ Saqlandi")
        return await call.message.edit_reply_markup(reply_markup=await menu_kb(call.from_user.id))
    if key == "backup":
        if not is_head_admin(call.from_user.id):
            return await call.answer("⛔ Faqat bosh admin", show_alert=True)
        await call.answer("⏳ Zaxira tayyorlanmoqda, shaxsiy chatingizga yuboriladi")
        try:
            await send_backup(bot)
        except Exception as e:  # noqa: BLE001
            logger.exception("Zaxira yuborilmadi")
            await call.message.answer(f"❌ Zaxira tayyorlanmadi: <code>{html.escape(str(e))[:300]}</code>")
        return
    keys = list(SHEETS) if key == "all" else [key] if key in SHEETS else []
    if not keys:
        return await call.answer("❌ Topilmadi", show_alert=True)
    await call.answer("⏳ Tayyorlanmoqda...")
    try:
        await send_report(bot, call.from_user.id, keys,
                          "📦 <b>Barcha ro'yxatlar</b>" if key == "all" else f"📊 {SHEETS[key][0]}")
    except Exception as e:  # noqa: BLE001
        logger.error("Eksport xato (%s): %s", key, e)
        await call.message.answer(f"❌ Xato: <code>{html.escape(str(e))[:300]}</code>")
