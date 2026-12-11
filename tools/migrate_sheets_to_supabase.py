"""Bir martalik ko'chirish: Google Sheets → Supabase (+ ixtiyoriy temp/ rasmlari → media kanali).

Ishga tushirish (loyiha papkasidan, .env to'ldirilgan holda):
    python tools/migrate_sheets_to_supabase.py              # faqat ko'rsatadi (hech narsa yozmaydi)
    python tools/migrate_sheets_to_supabase.py --apply      # Supabase'ga yozadi
    python tools/migrate_sheets_to_supabase.py --apply --media   # + temp/ rasmlarini kanalga yuklaydi

Kerak: SUPABASE_URL, SUPABASE_SERVICE_KEY, GOOGLE_CREDENTIALS_B64 (yoki credentials.json),
--media uchun BOT_TOKEN va MEDIA_CHANNEL_ID (bot kanalda admin bo'lishi shart).
Qayta ishga tushirish xavfsiz: hamma yozuvlar upsert qilinadi.

Varaqlar:
  user          → bot_users (+ bot_user_bots, BOT_USERNAME uchun holat)
  sub_adminlar  → staff + ad_counts (kunlik ustunlar dd.mm.yyyy) + ad_monthly_archive ("Oy YYYY")
  guruhlar      → tg_groups (BOT_USERNAME uchun)
  malumotlar    → branches
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")   # Windows konsolida emoji xato bermasin
os.chdir(ROOT)

from core.config import TZ, settings  # noqa: E402
from core.db import db                # noqa: E402

SPREADSHEET_ID = os.getenv("SPREADSHEET_ID", "1UU87w2q9zk8q5_3pQqfVhp0Zp2hnU70bWWgu1R9q3No")
BOT_USERNAME = os.getenv("BOT_USERNAME", "gallaorol_fbbot").lstrip("@").lower()
MONTHS = {"yanvar": 1, "fevral": 2, "mart": 3, "aprel": 4, "may": 5, "iyun": 6, "iyul": 7,
          "avgust": 8, "sentyabr": 9, "oktyabr": 10, "noyabr": 11, "dekabr": 12}
# temp/ dagi alohida fayllar → media kaliti (papkalar o'z nomi bilan ketadi)
LOOSE_FILES = {"fortuna.jpg": "promo", "banner_barchasi.jpg": "kredit_banner"}
SKIP_DIRS = {"full_banner", "eski"}                                # bot ishlatmaydi


# ── Yordamchilar ────────────────────────────────────────────────
def _gc():
    import gspread
    from google.oauth2.service_account import Credentials
    scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    b64 = os.getenv("GOOGLE_CREDENTIALS_B64")
    if b64:
        info = json.loads(base64.b64decode(b64))
        creds = Credentials.from_service_account_info(info, scopes=scopes)
    else:
        creds = Credentials.from_service_account_file("credentials.json", scopes=scopes)
    return gspread.authorize(creds)


def _rows(sh, title: str) -> list[list[str]]:
    import gspread
    try:
        return sh.worksheet(title).get_all_values()
    except gspread.WorksheetNotFound:
        print(f"  ⚠️  '{title}' varag'i topilmadi — o'tkazib yuborildi")
        return []


def _s(row: list, i: int) -> str:
    return str(row[i]).strip() if i < len(row) else ""


def _id(v: str) -> int | None:
    v = v.strip().replace(" ", "")
    try:
        return int(float(v)) if v else None
    except ValueError:
        return None


def _dt(v: str) -> str | None:
    v = v.strip()
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v, fmt).replace(tzinfo=TZ).isoformat()
        except ValueError:
            pass
    return None


def _date(v: str) -> str | None:
    d = _dt(v)
    return d[:10] if d else None


def _phone(v: str) -> str | None:
    digits = re.sub(r"\D", "", v)
    if not digits:
        return None
    if len(digits) == 9:
        digits = "998" + digits
    return "+" + digits


def _chunks(items: list, n: int = 500):
    for i in range(0, len(items), n):
        yield items[i:i + n]


async def _put(table: str, rows: list[dict], on_conflict: str, apply: bool) -> None:
    print(f"  → {table}: {len(rows)} ta qator")
    if not apply or not rows:
        return
    for part in _chunks(rows):
        await db.upsert(table, part, on_conflict=on_conflict)


# ── Varaqlar ───────────────────────────────────────────────────
async def users(sh, apply: bool) -> None:
    print("👥 user")
    seen, users_, links = set(), [], []
    for r in _rows(sh, "user")[1:]:
        uid = _id(_s(r, 1))
        if not uid or uid in seen:
            continue
        seen.add(uid)
        created = _dt(_s(r, 6)) or datetime.now(TZ).isoformat()
        users_.append({"id": uid, "username": _s(r, 2).lstrip("@") or None, "first_name": _s(r, 3) or None,
                       "last_name": _s(r, 4) or None, "phone": _phone(_s(r, 5)), "created_at": created})
        status = "Bloklagan" if _s(r, 7).lower().startswith("blok") else "Faol"
        links.append({"user_id": uid, "bot": BOT_USERNAME, "status": status, "first_seen": created})
    await _put("bot_users", users_, "id", apply)
    await _put("bot_user_bots", links, "user_id,bot", apply)


async def staff(sh, apply: bool) -> None:
    print("🛡 sub_adminlar")
    rows = _rows(sh, "sub_adminlar")
    if not rows:
        return
    head = [h.strip() for h in rows[0]]
    people, counts, archive = [], [], []
    for r in rows[1:]:
        sid = _id(_s(r, 1))
        if not sid:
            continue
        people.append({"id": sid, "username": _s(r, 2).lstrip("@") or None, "first_name": _s(r, 3) or None,
                       "last_name": _s(r, 4) or None, "phone": _phone(_s(r, 5)),
                       "joined_at": _dt(_s(r, 6)) or datetime.now(TZ).isoformat(),
                       "status": "Chiqib ketdi" if "chiq" in _s(r, 7).lower() else "Faol",
                       "birthday": _date(_s(r, 8))})
        for i, h in enumerate(head[9:], start=9):
            n = _id(_s(r, i))
            if not n:
                continue
            if day := _date(h):                                  # kunlik ustun: 05.12.2026
                counts.append({"staff_id": sid, "day": day, "count": n})
            elif (m := re.match(r"([A-Za-z']+)\s+(\d{4})", h)) and m.group(1).lower() in MONTHS:
                month = date(int(m.group(2)), MONTHS[m.group(1).lower()], 1).isoformat()
                archive.append({"staff_id": sid, "month": month, "total": n})
    people = list({p["id"]: p for p in people}.values())
    counts = list({(c["staff_id"], c["day"]): c for c in counts}.values())
    archive = list({(a["staff_id"], a["month"]): a for a in archive}.values())
    await _put("staff", people, "id", apply)
    await _put("ad_counts", counts, "staff_id,day", apply)
    await _put("ad_monthly_archive", archive, "staff_id,month", apply)


async def groups(sh, apply: bool) -> None:
    print("💬 guruhlar")
    out = []
    for r in _rows(sh, "guruhlar")[1:]:
        cid = _id(_s(r, 1))
        if not cid:
            continue
        mode = _s(r, 7) or "jim_ochirish"
        out.append({"chat_id": cid, "bot": BOT_USERNAME, "title": _s(r, 2) or None, "chat_type": _s(r, 3) or None,
                    "first_admin_at": _dt(_s(r, 4)), "status": "Faol" if _s(r, 5) == "Faol" else "Faol emas",
                    "checked_at": _dt(_s(r, 6)) or datetime.now(TZ).isoformat(),
                    "link_mode": mode if mode in ("ogohlantirib_ochirish", "jim_ochirish", "ruxsat") else "jim_ochirish",
                    "note": _s(r, 8) or None})
    out = list({g["chat_id"]: g for g in out}.values())         # takror qatorlar — oxirgisi qoladi
    await _put("tg_groups", out, "chat_id,bot", apply)


async def branches(sh, apply: bool) -> None:
    print("🏢 malumotlar")
    rows = _rows(sh, "malumotlar")
    if not rows:
        return
    head = [h.strip() for h in rows[0]]
    cols = {"Viloyat": "region", "Tuman yoki shashar": "district", "Manzil": "address", "Filial": "name",
            "Filial Boshqaruvchisi": "manager", "Boshqaruvchi (shaxsiy) raqami": "manager_phone",
            "Boshqaruvchi (filial) raqami": "office_phone", "Qabulxona": "reception",
            "Kredit bo'limi": "credit_dept", "Unduruv bo'limi": "collection_dept", "Buxgalteriya": "accounting",
            "Lokatsiya": "map_url", "Location": "map_url_full", "Ichki nomer": "internal_number",
            "Biriktirilgan masul xodim": "responsible"}
    idx = {cols[h]: i for i, h in enumerate(head) if h in cols}
    out = []
    for n, r in enumerate(rows[1:], start=1):
        rec = {k: (_s(r, i) or None) for k, i in idx.items()}
        if not rec.get("name"):
            continue
        rec["sort"], rec["lat"], rec["lng"] = n * 10, None, None   # hamma qatorda bir xil kalitlar
        if m := re.search(r"(-?\d{1,2}\.\d+)[,\s]+(-?\d{1,3}\.\d+)", rec.get("map_url_full") or ""):
            rec["lat"], rec["lng"] = float(m.group(1)), float(m.group(2))
        out.append(rec)
    print(f"  → branches: {len(out)} ta qator (mavjud filiallar nomi bo'yicha almashtiriladi)")
    if apply and out:
        names = ",".join(f'"{b["name"]}"' for b in out)
        await db.delete("branches", name=f"in.({names})")
        await db.insert("branches", out)


async def media(apply: bool) -> None:
    print("🖼 temp/ → media kanali")
    if not settings.media_channel_id:
        print("  ⚠️  MEDIA_CHANNEL_ID yo'q — o'tkazib yuborildi")
        return
    plan: list[tuple[str, Path]] = []
    for p in sorted(Path("temp").iterdir()):
        if p.is_dir() and p.name not in SKIP_DIRS:
            plan += [(p.name, f) for f in sorted(p.iterdir()) if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".mp4")]
        elif p.name in LOOSE_FILES:
            plan.append((LOOSE_FILES[p.name], p))
    for key, f in plan:
        print(f"  #{key:<14} {f}")
    if not apply:
        return
    from aiogram import Bot
    from aiogram.types import FSInputFile
    from core import media as m
    bot = Bot(settings.bot_token)
    try:
        done = {(x["key"], x["caption"]) for x in await db.select("media", select="key,caption")}
        for key, f in plan:
            cap = f"#{key} · {f.name}"
            if (key, cap) in done:
                continue
            send = bot.send_video if f.suffix.lower() == ".mp4" else bot.send_photo
            arg = "video" if f.suffix.lower() == ".mp4" else "photo"
            msg = await send(settings.media_channel_id, **{arg: FSInputFile(f)}, caption=cap)
            await m.register(msg.chat.id, msg.message_id, key, arg, cap)
            await asyncio.sleep(1.5)                               # Telegram limiti
    finally:
        await bot.session.close()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="Supabase'ga yozish (bo'lmasa faqat ko'rsatadi)")
    ap.add_argument("--media", action="store_true", help="temp/ rasmlarini media kanaliga yuklash")
    ap.add_argument("--only-media", action="store_true", help="Sheets'ga tegmay, faqat rasmlarni yuklash")
    a = ap.parse_args()
    print("REJIM:", "YOZISH" if a.apply else "SINOV (hech narsa yozilmaydi)")
    try:
        if not a.only_media:
            sh = _gc().open_by_key(SPREADSHEET_ID)
            await users(sh, a.apply)
            await staff(sh, a.apply)
            await groups(sh, a.apply)
            await branches(sh, a.apply)
        if a.media or a.only_media:
            await media(a.apply)
    finally:
        await db.close()
    print("✅ Tayyor" if a.apply else "ℹ️  Yozish uchun --apply qo'shing")


if __name__ == "__main__":
    asyncio.run(main())
