"""Ruxsatlar: kim bosh admin, kim admin, kim xodim.

  IsHeadAdmin — ADMIN_ID: ma'lumotni qo'shish, tahrirlash, o'chirish
  IsAdmin     — ADMIN_ID + ADMINS env: ko'rish, statistika, yuklab olish
  IsStaff     — adminlar + JOB_ID + faol xodimlar

Misol: @router.message(Command("admin"), IsHeadAdmin())
"""
from __future__ import annotations

import logging
import time

from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message

from .config import settings
from .db import DBError, db

logger = logging.getLogger(__name__)


def is_admin(user_id: int | None) -> bool:
    return bool(user_id) and user_id in settings.admins


def is_head_admin(user_id: int | None) -> bool:
    return bool(user_id) and user_id == settings.admin_id


_staff_cache: dict = {"at": float("-inf"), "ids": frozenset()}


async def staff_ids(force: bool = False) -> frozenset[int]:
    """Faol xodimlar (sub-adminlar) ID lari, 5 daqiqa keshlanadi."""
    if not force and time.monotonic() - _staff_cache["at"] < 300:
        return _staff_cache["ids"]
    try:
        rows = await db.select_all("staff", select="id", status="neq.Chiqib ketdi")
        _staff_cache["ids"] = frozenset(r["id"] for r in rows)
        _staff_cache["at"] = time.monotonic()
    except DBError as e:
        logger.error("Xodimlar ro'yxatini olib bo'lmadi: %s", e)
    return _staff_cache["ids"]


async def is_staff(user_id: int | None) -> bool:
    """Admin, JOB_ID yoki sub-admin."""
    if not user_id:
        return False
    if is_admin(user_id) or user_id == settings.job_id:
        return True
    return user_id in await staff_ids()


def _uid(event: Message | CallbackQuery) -> int | None:
    return event.from_user.id if event.from_user else None


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return is_admin(_uid(event))


class IsHeadAdmin(BaseFilter):
    """Ma'lumotni o'zgartirish / o'chirish faqat bosh admin (ADMIN_ID) uchun."""
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return is_head_admin(_uid(event))


class IsStaff(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return await is_staff(_uid(event))
