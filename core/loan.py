"""Kredit to'lov jadvali: hisoblash + Pillow rasmi (uzun jadval — A4 PDF).

Foydalanuvchi kalkulyatori (handlers/products.py) va admin /kredit
(handlers/admin_tools.py) ikkalasi shu moduldan foydalanadi.
"""
from __future__ import annotations

import asyncio
import io
import os
import re
import uuid
from functools import lru_cache, partial

from aiogram import Bot
from aiogram.types import BufferedInputFile
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FONTS = {
    False: [os.path.join(BASE_DIR, "fonts", "calibri.ttf"),
            os.path.join(BASE_DIR, "fonts", "Carlito-Regular.ttf"),
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    True: [os.path.join(BASE_DIR, "fonts", "calibrib.ttf"),
           os.path.join(BASE_DIR, "fonts", "Carlito-Bold.ttf"),
           "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
}


def fmt(n: float) -> str:
    return f"{round(n):,}".replace(",", " ")


def parse_int(text: str | None) -> int | None:
    digits = re.sub(r"\D", "", text or "")
    return int(digits) if digits else None


def parse_float(text: str | None) -> float | None:
    """20 | 17.5 | 22,4 -> float"""
    cleaned = re.sub(r"[^0-9.]", "", (text or "").replace(",", "."))
    if cleaned.count(".") > 1:
        i = cleaned.index(".")
        cleaned = cleaned[:i + 1] + cleaned[i + 1:].replace(".", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


# ── Hisoblash ─────────────────────────────────────────────────────────────
def annuity(pr: float, rate: float, m: int, grace_days: int = 0) -> list[list]:
    r = rate / 12 / 100
    pay = pr * r / (1 - (1 + r) ** -m) if r else pr / m
    bal, rows = pr, [["Boshlanish", 0.0, 0.0, 0.0, pr]]
    for i in range(1, m + 1):
        interest = bal * r
        principal = pay - interest
        free = i == 1 and grace_days >= 30          # dastlabki 30 kun foizsiz
        bal -= principal
        rows.append([f"{i}-oy", 0.0 if free else interest, principal,
                     principal if free else pay, max(0.0, bal)])
    return rows


def differential(pr: float, rate: float, m: int, grace_days: int = 0) -> list[list]:
    r = rate / 12 / 100
    principal, bal = pr / m, pr
    rows = [["Boshlanish", 0.0, 0.0, 0.0, pr]]
    for i in range(1, m + 1):
        interest = 0.0 if (i == 1 and grace_days >= 30) else bal * r
        bal -= principal
        rows.append([f"{i}-oy", interest, principal, principal + interest, max(0.0, bal)])
    return rows


# ── Rasm ──────────────────────────────────────────────────────────────────
_HEADERS = ["Sana", "Foizlar", "Asosiy qarz", "Oylik to'lov", "Qoldiq summa"]
_COL_W = [110, 170, 170, 170, 170]
_CLR = {"edge": "#A9D0F5", "pay": "#e6e6e6", "even": "#f4f4f4", "white": "#ffffff",
        "grid": "#cccccc"}
PHOTO_MAX_SUM, PHOTO_MAX_RATIO = 9500, 15     # Telegram foto cheklovlari (zaxira bilan)


@lru_cache(maxsize=16)
def _font(bold: bool, size: int):
    for path in _FONTS[bold]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _body(rows: list[list], amount: float) -> list[list]:
    body = [[r[0], *[fmt(x) for x in r[1:]]] for r in rows]
    body.append(["Jami", fmt(sum(r[1] for r in rows[1:])), fmt(amount),
                 fmt(sum(r[3] for r in rows[1:])), "—"])
    return body


def _draw(rows: list[list], title: str, s: int, height: int | None = None) -> Image.Image:
    """Sarlavha + ustun nomlari + qatorlar. title bo'sh bo'lsa — sarlavha ham, ustun nomlari
    ham yo'q (PDF davomi sahifalari); height berilsa — sahifa balandligi (PDF)."""
    body = ([_HEADERS] if title else []) + rows
    col_w = [w * s for w in _COL_W]
    row_h, pad, title_h, fs = 30 * s, 16 * s, (40 * s if title else 0), 15 * s
    font, bold, big = _font(False, fs), _font(True, fs), _font(True, int(fs * 1.15))
    w = sum(col_w) + pad * 2
    img = Image.new("RGB", (w, height or row_h * len(body) + pad * 2 + title_h), "white")
    draw = ImageDraw.Draw(img)
    if title:
        draw.text((pad, pad), title, fill="#003366", font=big)
    for ri, row in enumerate(body):
        y, x = pad + title_h + ri * row_h, pad
        edge = row is _HEADERS or row[0] == "Jami"
        for ci, (cell, cw) in enumerate(zip(row, col_w)):
            bg = (_CLR["edge"] if edge else _CLR["pay"] if ci == 3
                  else _CLR["even"] if ri % 2 == 0 else _CLR["white"])
            draw.rectangle([x, y, x + cw, y + row_h], fill=bg, outline=_CLR["grid"], width=1)
            f = bold if (edge or ci == 3) else font
            try:
                draw.text((x + cw / 2, y + row_h / 2), str(cell), fill="#111111", font=f, anchor="mm")
            except (ValueError, TypeError):
                tw = draw.textlength(str(cell), font=f)
                draw.text((x + (cw - tw) / 2, y + row_h / 2 - 6), str(cell), fill="#111111", font=f)
            x += cw
    return img


def _render_sync(rows: list[list], title: str, amount: float) -> tuple[bytes, bool]:
    return _png(_body(rows, amount), title)


def _png(body: list[list], title: str) -> tuple[bytes, bool]:
    img = _draw(body, title, 2 if len(body) < 70 else 1)
    w, h = img.size
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), (w + h <= PHOTO_MAX_SUM and max(w, h) / min(w, h) <= PHOTO_MAX_RATIO)


PDF_FROM_MONTHS = 48            # bundan uzun jadval A4 PDF bo'lib keladi
_PDF_SCALE = 2                  # ~200 dpi: shrift A4 sahifada ~11 pt, sahifa ~0.4 MB


def _render_pdf_sync(rows: list[list], title: str, amount: float) -> bytes:
    return _pdf(_body(rows, amount), title)


def _pdf(body: list[list], title: str) -> bytes:
    """Jadvalni A4 sahifalarga bo'ladi: sarlavha va ustun nomlari faqat 1-sahifada."""
    s = _PDF_SCALE
    w = (sum(_COL_W) + 32) * s
    h = round(w * 2 ** 0.5)                                    # A4 nisbati
    first = (h - 32 * s - 40 * s) // (30 * s) - 1              # 1-sahifa qatorlari (sarlavha bilan)
    per = (h - 32 * s) // (30 * s)                             # keyingi sahifalar (faqat qatorlar)
    chunks = [body[:first]] + [body[i:i + per] for i in range(first, len(body), per)]
    if len(chunks) > 1 and len(chunks[-1]) == 1:               # "Jami" yolg'iz qolmasin
        chunks[-2:] = [chunks[-2][:-1], chunks[-2][-1:] + chunks[-1]]
    pages = [_draw(c, title if i == 0 else "", s, h) for i, c in enumerate(chunks)]
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:],
                  resolution=w / 8.27, quality=80)            # 8.27 dyuym — A4 eni
    return buf.getvalue()


def konveyer_file(rows, title: str) -> tuple[bytes, bool]:
    """Konveyerdagidek grafik (core/konveyer.py), tiyini bilan. Qaytadi: (fayl, rasm sifatida yuborish mumkinmi; bo'lmasa PDF)."""
    def t(n: int) -> str:
        return f"{n / 100:,.2f}".replace(",", " ").replace(".", ",")
    body = [[r.sana.strftime("%d.%m.%Y"), t(r.foiz), t(r.asosiy), t(r.jami), t(r.qoldiq)] for r in rows]
    body.append(["Jami", t(sum(r.foiz for r in rows)), t(sum(r.asosiy for r in rows)), t(sum(r.jami for r in rows)), "—"])
    if len(rows) <= PDF_FROM_MONTHS:
        data, photo = _png(body, title)
        if photo:
            return data, True
    return _pdf(body, title), False


async def send_schedules(bot: Bot, chat_id: int, amount: float, rate: float, months: int,
                         label: str, footer: str = "", grace_days: int = 0,
                         show_rate: bool = False) -> None:
    """Annuitet va differensial jadvallar: 48 oygacha rasm, undan uzuni A4 PDF.
    Sarlavha: [label |] summa | oy | [foiz |] jadval turi. Foiz faqat show_rate bo'lsa
    (/kredit — foizni foydalanuvchining o'zi kiritgan); kredit turlarida foiz yopiq."""
    loop = asyncio.get_running_loop()
    head = [label, f"{fmt(amount)} so'm", f"{months} oy", f"{rate:g}%" if show_rate else ""]
    for kind, fn in (("Annuitet", annuity), ("Differensial", differential)):
        rows, title = fn(amount, rate, months, grace_days), " | ".join(x for x in head + [kind] if x)
        if months > PDF_FROM_MONTHS:
            data = await loop.run_in_executor(None, partial(_render_pdf_sync, rows, title, amount))
            file, as_photo = BufferedInputFile(data, filename=f"{kind}_{months}_oy.pdf"), False
        else:
            data, as_photo = await loop.run_in_executor(None, partial(_render_sync, rows, title, amount))
            file = BufferedInputFile(data, filename=f"{uuid.uuid4().hex[:8]}.png")
        caption = f"📄 <b>{kind} jadval</b>\n{fmt(amount)} so'm | {months} oy"
        if show_rate:                       # faqat /kredit: foizni foydalanuvchining o'zi kiritgan
            caption += f" | {rate:g}%"
        if footer:
            caption += f"\n{footer}"
        send = bot.send_photo if as_photo else bot.send_document
        await send(chat_id, file, caption=caption)
