"""Tanlov g'olibi sertifikati: 2400×1600 rasm (logotip, ism, hafta, yo'nalish, ID, havola va QR-kod).

Rasm bir marta chiziladi va bazaga (contest_certs) yoziladi; havola bo'yicha web/certs.py ko'rsatadi.
Ball, screenshot soni va summa sertifikatga YOZILMAYDI: havolani olgan har kim ko'ra oladi.
"""
from __future__ import annotations

import asyncio
import io
import re
from functools import lru_cache
from pathlib import Path

import segno
from PIL import Image, ImageDraw, ImageFont

from .db import db

ROOT = Path(__file__).resolve().parent.parent
W, H = 2400, 1600
BLUE, RED, INK, GREY = "#002FA5", "#EA0000", "#1B2430", "#7A8593"          # ko'k va qizil — logotipdan
X0, X1 = 320, 2260                      # matn chegaralari
DIRECTIONS = {1: ("Creator", "eng yaxshi reklama ishi uchun"), 2: ("Screenshot", "eng ko'p reklama tarqatgani uchun")}


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(ROOT / "fonts" / f"Carlito-{'Bold' if bold else 'Regular'}.ttf"), size)


def clean_name(name: str) -> str:
    """Emoji va bezak belgilarsiz (shriftda yo'q — katakcha bo'lib chiqadi), bosh harflarda."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s'’‘ʻʼ`.\-]", "", name)).strip().upper() or "G'OLIB"


def _paragraph(d: ImageDraw.ImageDraw, y: int, runs: list[tuple[str, str]], size: int) -> int:
    """So'zma-so'z ko'chiriladigan matn; runs — (matn, rang). Rangli bo'lak tagiga chiziladi; bo'sh joydan
    boshlanmagan bo'lak oldingi so'zga yopishadi ("tanlovi" + "ning")."""
    font, space, x, last = _font(size), _font(size).getlength(" "), X0, ""
    parts = [(w, color, i > 0 or text[0] == " ") for text, color in runs for i, w in enumerate(text.split())]
    for i, (word, color, gap) in enumerate(parts):
        w = font.getlength(word)
        glued = font.getlength(parts[i + 1][0]) if i + 1 < len(parts) and not parts[i + 1][2] else 0
        step = space if gap and x > X0 else 0
        if gap and x > X0 and x + step + w + glued > X1:
            x, y, step = X0, y + int(size * 1.4), 0
        line = y + size * 1.02
        if color != INK:
            d.line((x if last == color else x + step, line, x + step + w, line), fill=color, width=5)
        x += step
        d.text((x, y), word, font=font, fill=color)
        x, last = x + w, color
    return y + int(size * 1.4)


@lru_cache(maxsize=1)
def _logo() -> Image.Image:
    """Rasmiy logotip (o'zgartirilmaydi, faqat foni tozalanadi)."""
    src = Image.open(ROOT / "assets" / "fortuna_logo.jpg").convert("RGB").point(lambda v: 255 if v > 244 else v)
    logo = src.crop((40, 66, 1992, 604))
    return logo.resize((1300, round(logo.height * 1300 / logo.width)), Image.LANCZOS)


def render(cert_id: str, url: str, name: str, period: str, direction: int, trial: bool = False) -> bytes:
    title, reason = DIRECTIONS[direction]
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 62, H), fill=RED)
    d.rectangle((62, 0, 190, H), fill=BLUE)

    logo = _logo()
    img.paste(logo, (int((X0 + X1 - logo.width) / 2), 110))

    y = _paragraph(d, 580, [(f"{period} haftasida", INK), (" G'allaorol filiali", BLUE), ("da o'tkazilgan", INK), (" Haftalik reklama tanlovi", BLUE),
                            (f"ning «{title}» yo'nalishida {reason}", INK)], 82)
    name, size = clean_name(name), 160
    while _font(size, True).getlength(name) > X1 - X0 and size > 60:
        size -= 4
    font, cx, cy = _font(size, True), (X0 + X1) / 2, y + 128
    w = font.getlength(name)
    d.text((cx, cy), name, font=font, fill=RED, anchor="mm")
    d.rectangle((cx - w / 2, cy + size * 0.42, cx + w / 2, cy + size * 0.42 + 8), fill=RED)
    _paragraph(d, int(cy + 138), [("ushbu g'oliblik sertifikati bilan taqdirlanadi", INK)], 82)

    qr = Image.open(io.BytesIO(_qr(url))).convert("RGB")
    qr = qr.resize((330, 330), Image.NEAREST)
    img.paste(qr, (X1 - 330, H - 80 - 330))
    small = 38
    while _font(small).getlength(f"URL: {url}") > X1 - 330 - 50 - X0 and small > 22:
        small -= 1
    d.text((X0, H - 176), f"ID: {cert_id}", font=_font(small), fill=GREY)
    d.text((X0, H - 122), f"URL: {url}", font=_font(small), fill=GREY)
    if trial:
        mark = Image.new("L", (1900, 520), 0)
        ImageDraw.Draw(mark).text((950, 260), "SINOV", font=_font(560, True), fill=20, anchor="mm")
        mark = mark.rotate(24, expand=True)
        img.paste("#000000", (1290 - mark.width // 2, 900 - mark.height // 2), mark)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92, optimize=True)
    return out.getvalue()


def _qr(url: str) -> bytes:
    out = io.BytesIO()
    segno.make(url, error="m", micro=False).save(out, kind="png", scale=12, border=2)
    return out.getvalue()


async def picture(c: dict, base: str, trial: bool) -> bytes:
    """Bazadagi sertifikat rasmi; bo'sh bo'lsa (zaxiradan tiklangan) qayta chizib, saqlab qo'yadi."""
    if len(c["image"]) > 2:
        return bytes.fromhex(c["image"][2:])                    # bytea: "\\x..." ko'rinishida
    body = await asyncio.to_thread(render, c["id"], f"{base}/certs/{c['id']}", c["name"], c["period"], c["direction"], trial)
    await db.update("contest_certs", {"image": "\\x" + body.hex()}, id=f"eq.{c['id']}")
    return body
