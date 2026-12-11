"""Kredit to'lov jadvali: hisoblash + Pillow rasmi.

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
    """49 | 17.5 | 32,4 -> float"""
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


def _render_sync(rows: list[list], title: str, amount: float) -> tuple[bytes, bool]:
    body = [_HEADERS] + [[r[0], *[fmt(x) for x in r[1:]]] for r in rows]
    body.append(["Jami", fmt(sum(r[1] for r in rows[1:])), fmt(amount),
                 fmt(sum(r[3] for r in rows[1:])), "—"])
    n = len(body)
    s = 2 if n <= 70 else 1
    col_w = [w * s for w in _COL_W]
    row_h, pad, title_h, fs = 30 * s, 16 * s, 40 * s, 15 * s
    font, bold, big = _font(False, fs), _font(True, fs), _font(True, int(fs * 1.15))
    w, h = sum(col_w) + pad * 2, row_h * n + pad * 2 + title_h
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    draw.text((pad, pad), title, fill="#003366", font=big)
    for ri, row in enumerate(body):
        y, x = pad + title_h + ri * row_h, pad
        edge = ri in (0, n - 1)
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
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), (w + h <= PHOTO_MAX_SUM and max(w, h) / min(w, h) <= PHOTO_MAX_RATIO)


async def send_schedules(bot: Bot, chat_id: int, amount: float, rate: float, months: int,
                         label: str, footer: str = "", grace_days: int = 0,
                         show_rate: bool = False) -> None:
    """Annuitet va differensial jadvallarni rasm (yoki juda uzun bo'lsa fayl) qilib yuboradi."""
    loop = asyncio.get_running_loop()
    for kind, fn in (("Annuitet", annuity), ("Differensial", differential)):
        rows = fn(amount, rate, months, grace_days)
        data, as_photo = await loop.run_in_executor(
            None, partial(_render_sync, rows, f"{label} | {kind}", amount))
        file = BufferedInputFile(data, filename=f"{uuid.uuid4().hex[:8]}.png")
        caption = f"📄 <b>{kind} jadval</b>\n{fmt(amount)} so'm | {months} oy"
        if show_rate:                       # faqat /kredit: foizni foydalanuvchining o'zi kiritgan
            caption += f" | {rate:g}%"
        if footer:
            caption += f"\n{footer}"
        send = bot.send_photo if as_photo else bot.send_document
        await send(chat_id, file, caption=caption)
