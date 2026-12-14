"""Butun bazaning zaxira nusxasi: bitta zip ichida tuzilma, ma'lumot va tiklash yo'riqnomasi.

Jadvallar ro'yxatini bazaning o'zi beradi (backup_info), shuning uchun yangi jadval o'z-o'zidan qo'shiladi.
Sertifikat rasmi nusxaga kirmaydi (og'ir) — kerak bo'lganda qaytadan chiziladi (core/cert.py: picture).
"""
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

from .config import TZ
from .db import db

ROOT = Path(__file__).resolve().parent.parent
LIMIT = 500 * 1024 * 1024                  # Supabase bepul tarifi: oshsa baza "faqat o'qish" holatiga o'tadi
WARN = 400 * 1024 * 1024
EMPTY = {"contest_certs": {"image": "\\x"}}
HELP = """FORTUNA BOT — BAZA ZAXIRASI ({when})

Ichida xodim va mijozlarning telefon raqamlari bor: hech kimga yubormang.

Qanday tiklanadi:
1. supabase.com da yangi loyiha oching (yoki mavjudini tanlang).
2. SQL Editor'ni oching va fayllarni tartib bilan ishga tushiring:
   1_bot_schema.sql, 2_kassa_schema.sql, 3_malumotlar.sql
3. Render va Koyeb'da SUPABASE_URL va SUPABASE_SERVICE_KEY ni yangi loyihanikiga almashtiring.

Diqqat: 3_malumotlar.sql ishlab turgan bazada ishga tushirilsa, shu sanadan keyingi o'zgarishlar
eski holatiga qaytadi.
Sertifikat rasmlari nusxada yo'q: sahifasi birinchi ochilganda o'zi qaytadan chiziladi.

Jadvallar:
{tables}
"""


def ordered(tables: list[dict]) -> list[dict]:
    """Bog'langan jadvallar o'zi tayanganidan keyin tursin (staff → ad_counts)."""
    out, left = [], list(tables)
    while left:
        names = {t["name"] for t in left}
        ready = [t for t in left if not (set(t["refs"]) - {t["name"]}) & names] or left
        out += ready
        left = [t for t in left if t not in ready]
    return out


def table_sql(t: dict, rows: list[dict]) -> str:
    """Bitta jadval uchun tiklash buyrug'i: bor qator yangilanadi, yo'g'i qo'shiladi."""
    data, tag = json.dumps(rows, ensure_ascii=False), "$d$"
    while tag in data or data.endswith("$"):
        data, tag = data + " ", tag[:-1] + "d$"
    name, cols = f'public."{t["name"]}"', ", ".join(f'"{c}"' for c in t["cols"])
    rest = ", ".join(f'"{c}" = excluded."{c}"' for c in t["cols"] if c not in t["pk"])
    sql = (f"insert into {name} ({cols}) overriding system value\nselect {cols} from jsonb_populate_recordset(null::{name}, "
           f"{tag}{data}{tag}::jsonb)\non conflict ({', '.join(t['pk'])}) do {'update set ' + rest if rest else 'nothing'};\n")
    if t["serial"]:                                         # keyingi id takrorlanmasin
        sql += (f"select setval(pg_get_serial_sequence('{name}', '{t['serial']}'), "
                f"(select max(\"{t['serial']}\") from {name}));\n")
    return f"-- {t['name']}: {len(rows)} qator\n{sql}\n"


def pack(data: list[tuple[dict, list[dict]]]) -> bytes:
    """Yuklangan jadvallardan zip yasaydi (og'ir qism: alohida oqimda ishlaydi)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("OQING.txt", HELP.format(when=f"{datetime.now(TZ):%d.%m.%Y %H:%M}", tables="\n".join(
            f"  {k}: {v}" for k, v in sorted((t["name"], len(rows)) for t, rows in data))))
        z.write(ROOT / "sql" / "bot_schema.sql", "1_bot_schema.sql")
        z.write(ROOT / "sql" / "kassa_schema.sql", "2_kassa_schema.sql")
        z.writestr("3_malumotlar.sql", "begin;\n\n" + "".join(table_sql(t, rows) for t, rows in data) + "commit;\n")
    return buf.getvalue()


async def make() -> tuple[bytes, dict]:
    """(zip, {"size": baza hajmi, "rows": {jadval: qatorlar}})."""
    info = await db.rpc("backup_info")
    data = []
    for t in ordered(info["tables"]):
        blank = EMPTY.get(t["name"], {})
        rows = await db.select_all(t["name"], select=",".join(c for c in t["cols"] if c not in blank), order=",".join(t["pk"]))
        if rows:
            data.append((t, [{**r, **blank} for r in rows]))
    return await asyncio.to_thread(pack, data), {"size": int(info["size"]), "rows": {t["name"]: len(rows) for t, rows in data}}
