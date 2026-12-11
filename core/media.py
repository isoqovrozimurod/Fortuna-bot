"""Media ombori — rasm va videolar yopiq Telegram kanalda saqlanadi.

Qanday ishlaydi:
  1. Yopiq kanal yarating, IKKALA botni ham admin qiling.
  2. MEDIA_CHANNEL_ID env ga kanal ID sini yozing (-100...).
  3. Kanalga rasm/video joylang va izohiga heshteg yozing: #pensiya
     Bot postni avtomatik ro'yxatga oladi (media jadvali).
  4. Bot foydalanuvchiga copy_message orqali yuboradi — fayl qayta
     yuklanmaydi, server diskiga ham bog'liq emas.

Eski rasmni almashtirish (masalan, foiz o'zgarganda):
  /admin -> Kredit turlari -> tur -> 🖼 Rasmlar -> "♻️ Almashtirish" —
  yangi rasm yuklanadi, eskilari nofaol bo'ladi va random'ga tushmaydi.
  Yoki kanalga izohda "#pensiya #almashtir" deb joylang.
Kanal postini o'chirsangiz, bot uni keyingi urinishda o'zi nofaol qiladi.
Kalit bazada umuman bo'lmasa — eski temp/<papka> fayllari ishlatiladi.
"""
from __future__ import annotations

import logging
import os
import random
import re

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, Message

from .config import settings
from .db import DBError, db

logger = logging.getLogger(__name__)

TEMP_DIR = "temp"
_EXT = {".jpg": "photo", ".jpeg": "photo", ".png": "photo", ".webp": "photo",
        ".mp4": "video", ".mov": "video", ".gif": "animation"}
TAG_RE = re.compile(r"#([A-Za-z0-9_]+)")

# Har chat uchun oxirgi ko'rsatilgan rasm — ketma-ket bir xil rasm chiqmasin
_last: dict[tuple[int, str], object] = {}


def _shuffle(chat_id: int, key: str, pool: list, ident) -> list:
    """Tasodifiy tartib; oldingi safar ko'rsatilgani (agar boshqasi bo'lsa) oxiriga suriladi."""
    order = random.sample(pool, len(pool))
    prev = _last.get((chat_id, key))
    if len(order) > 1 and prev is not None:
        order.sort(key=lambda x: ident(x) == prev)
    return order


# Mahalliy fayllar uchun file_id keshi (jarayon davomida)
_local_ids: dict[str, str] = {}


def kind_of(msg: Message) -> str | None:
    if msg.photo:
        return "photo"
    if msg.video:
        return "video"
    if msg.animation:
        return "animation"
    if msg.document:
        return "document"
    return None


async def items(key: str, active_only: bool = True) -> list[dict]:
    flt = {"active": "is.true"} if active_only else {}
    try:
        return await db.select("media", key=f"eq.{key}", order="id.desc", **flt)
    except DBError as e:
        logger.warning("media(%s) o'qilmadi: %s", key, e)
        return []


async def register(chat_id: int, message_id: int, key: str, kind: str,
                   caption: str | None = None) -> dict | None:
    rows = await db.upsert("media", {"chat_id": chat_id, "message_id": message_id, "key": key,
                                     "kind": kind, "caption": caption, "active": True},
                           on_conflict="chat_id,message_id", returning=True)
    return rows[0] if rows else None


async def store(bot: Bot, msg: Message, key: str, replace: bool = False) -> dict:
    """Admin yuborgan rasm/videoni omborga ko'chiradi va ro'yxatga oladi.

    replace=True — shu kalitdagi eski rasmlar nofaol qilinadi (o'chirilmaydi,
    kerak bo'lsa qayta yoqish mumkin). Shunda eski raqamli rasm chiqmaydi.
    """
    kind = kind_of(msg)
    if not kind:
        raise ValueError("Bu xabarda rasm yoki video yo'q")
    if not settings.media_channel_id:
        raise RuntimeError("MEDIA_CHANNEL_ID sozlanmagan")
    copied = await bot.copy_message(settings.media_channel_id, msg.chat.id, msg.message_id,
                                    caption=f"#{key}")
    row = await register(settings.media_channel_id, copied.message_id, key, kind)
    if replace and row:
        await db.update("media", {"active": False}, key=f"eq.{key}", id=f"neq.{row['id']}")
    return row


async def on_channel_post(post: Message) -> None:
    """Ombor kanaliga heshteg bilan joylangan postni ro'yxatga oladi."""
    kind = kind_of(post)
    tags = TAG_RE.findall(post.caption or "")
    if not kind or not tags or any(t.lower() == "eski" for t in tags):   # #eski — arxiv, botda chiqmaydi
        return
    key = tags[0].lower()
    replace = any(t.lower() in ("almashtir", "replace") for t in tags[1:])
    try:
        row = await register(post.chat.id, post.message_id, key, kind)
        if replace and row:
            await db.update("media", {"active": False}, key=f"eq.{key}", id=f"neq.{row['id']}")
        logger.info("Media qo'shildi: #%s (%s)%s", key, post.message_id,
                    " — eskilari o'chirildi" if replace else "")
    except DBError as e:
        logger.error("Media ro'yxatga olinmadi: %s", e)


async def set_active(media_id: int, active: bool) -> None:
    try:
        await db.update("media", {"active": active}, id=f"eq.{media_id}")
    except DBError as e:
        logger.warning("media %s holati o'zgarmadi: %s", media_id, e)


async def deactivate_key(key: str) -> None:
    """Kalitdagi barcha rasmlarni o'chirish (karta rasmsiz, faqat matn bilan chiqadi)."""
    await db.update("media", {"active": False}, key=f"eq.{key}")


def _local_files(folder: str) -> list[str]:
    if not folder:
        return []
    path = os.path.join(TEMP_DIR, folder)
    if os.path.isfile(path):
        return [path]
    if not os.path.isdir(path):
        return []
    return sorted(os.path.join(path, f) for f in os.listdir(path)
                  if os.path.splitext(f)[1].lower() in _EXT)


async def _send_local(bot: Bot, chat_id: int, path: str, **kw) -> Message:
    kind = _EXT.get(os.path.splitext(path)[1].lower(), "document")
    method = {"photo": bot.send_photo, "video": bot.send_video,
              "animation": bot.send_animation}.get(kind, bot.send_document)
    cached = _local_ids.get(path)
    if cached:
        try:
            return await method(chat_id, cached, **kw)
        except TelegramBadRequest:
            _local_ids.pop(path, None)
    sent = await method(chat_id, FSInputFile(path), **kw)
    media = sent.photo[-1] if sent.photo else (sent.video or sent.animation or sent.document)
    if media:
        _local_ids[path] = media.file_id
    return sent


async def send(bot: Bot, chat_id: int, key: str, *, caption: str | None = None,
               reply_markup=None, fallback: str | None = None, pick: str = "random",
               media_id: int | None = None) -> bool:
    """Ombordagi `key` guruhidan bitta media yuboradi.

    pick="random" — tasodifiy, "first" — birinchisi.
    fallback — omborda bo'lmasa temp/ ichidagi papka yoki fayl nomi.
    Hech narsa yuborilmasa False qaytaradi (chaqiruvchi matn yuboradi).
    """
    pool, known = [], False
    if media_id:
        try:
            pool = await db.select("media", id=f"eq.{media_id}", active="is.true")
        except DBError:
            pool = []
    elif key:
        every = await items(key, active_only=False)
        known = bool(every)                    # bazada bu kalit bor (hammasi o'chirilgan bo'lsa ham)
        pool = [m for m in every if m["active"]]
    if pool:
        order = _shuffle(chat_id, key, pool, lambda m: m["id"]) if pick == "random" else pool
        for item in order[:3]:
            try:
                await bot.copy_message(chat_id, item["chat_id"], item["message_id"],
                                       caption=caption or "", reply_markup=reply_markup)
                if len(_last) > 50_000:
                    _last.clear()
                _last[(chat_id, key)] = item["id"]
                return True
            except TelegramBadRequest as e:
                # Post kanaldan o'chirilgan yoki bot admin emas
                logger.warning("media #%s (%s) yuborilmadi: %s", key, item["id"], e)
                if "not found" in str(e).lower():
                    await set_active(item["id"], False)
    if known:
        # Admin bazadagi rasmlarni o'chirgan — eski temp/ fayllari qaytib chiqmasin
        return False
    files = _local_files(fallback or key or "")
    if files:
        path = _shuffle(chat_id, key, files, str)[0] if pick == "random" else files[0]
        try:
            await _send_local(bot, chat_id, path, caption=caption, reply_markup=reply_markup)
            _last[(chat_id, key)] = path
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("Mahalliy media yuborilmadi (%s): %s", path, e)
    return False
