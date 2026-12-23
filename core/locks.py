"""Qulflar: bitta token — bitta polling; umumiy ishlar — bitta servisda.

Qulf Supabase'dagi bot_locks jadvalida (lock_take / lock_release funksiyalari).
Upstash Redis 2026-12 da doimiy "rate-limited" bo'lib qoldi — uning kodi #eski deb qoldirilgan.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Callable

from .config import settings
from .db import db

logger = logging.getLogger(__name__)

class SupabaseLocks:
    """Qulf ombori: take — bo'sh, muddati o'tgan yoki o'ziniki bo'lsa oladi/uzaytiradi."""

    async def take(self, key: str, owner: str, ttl: int) -> bool:
        return bool(await db.rpc("lock_take", {"p_key": key, "p_owner": owner, "p_ttl": int(ttl)}))

    async def release(self, key: str, owner: str) -> None:
        await db.rpc("lock_release", {"p_key": key, "p_owner": owner})


def build_lock_store():
    if not db.enabled:
        logger.warning("Supabase sozlanmagan — qulflarsiz ishlaydi")
        return None
    return SupabaseLocks()


# #eski — Upstash Redis (endi ishlatilmaydi). Qulfni faqat egasi yangilaydi; muddati tugagan bo'lsa qayta oladi.
_REFRESH = """
local cur = redis.call("GET", KEYS[1])
if cur == ARGV[1] then return redis.call("EXPIRE", KEYS[1], ARGV[2]) end
if not cur then redis.call("SET", KEYS[1], ARGV[1], "EX", ARGV[2]) return 1 end
return 0
"""
_RELEASE = """
if redis.call("GET", KEYS[1]) == ARGV[1] then return redis.call("DEL", KEYS[1]) end
return 0
"""


class RedisLocks:  # #eski
    def __init__(self, redis):
        self.redis = redis

    async def take(self, key: str, owner: str, ttl: int) -> bool:
        return bool(await self.redis.eval(_REFRESH, keys=[key], args=[owner, str(ttl)]))

    async def release(self, key: str, owner: str) -> None:
        await self.redis.eval(_RELEASE, keys=[key], args=[owner])


def build_redis():  # #eski
    if not settings.redis_url or not settings.redis_token:
        logger.warning("Upstash Redis sozlanmagan — qulflarsiz ishlaydi")
        return None
    try:
        from upstash_redis.asyncio import Redis
        return Redis(url=settings.redis_url, token=settings.redis_token)
    except Exception as e:  # noqa: BLE001
        logger.error("Redis ulanmadi: %s", e)
        return None


class Lock:
    def __init__(self, store, key: str, value: str, ttl: int):
        self.store, self.key, self.value, self.ttl = store, key, value, ttl
        self.task: asyncio.Task | None = None
        self.watcher: asyncio.Task | None = None
        self.held = False

    async def acquire(self) -> bool | None:
        """True — olindi, False — band, None — baza xatosi (qulfsiz davom etamiz)."""
        try:
            self.held = await self.store.take(self.key, self.value, self.ttl)
            return self.held
        except Exception as e:  # noqa: BLE001
            logger.error("Qulf xatosi (%s): %s", self.key, e)
            return None

    def keep(self, on_lost: Callable[[], None] | None = None) -> None:
        self.task = asyncio.create_task(self._loop(on_lost))

    async def _loop(self, on_lost) -> None:
        """on_lost berilsa — qulf yo'qolganda chaqiriladi va kuzatuv tugaydi (umumiy ishlar to'xtaydi).
        Berilmasa (polling) — to'xtamaydi: baza uzoq ishlamay qolsa ham, tiklangach qulf qaytarib olinadi."""
        interval, delay, last_ok = max(5, self.ttl // 2), max(5, self.ttl // 2), time.monotonic()
        while True:
            await asyncio.sleep(delay)
            try:
                self.held = await self.store.take(self.key, self.value, self.ttl)
                delay = interval
                if not self.held:
                    logger.critical("Qulf boshqa servisga o'tdi: %s", self.key)
                    if on_lost:
                        break
                    continue
                last_ok = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — bitta tarmoq xatosi qulfni yo'qotmasin
                logger.error("Qulf yangilanmadi (%s): %s", self.key, e)
                if not on_lost or time.monotonic() - last_ok < self.ttl * 0.8:
                    delay = 5 if time.monotonic() - last_ok < self.ttl * 0.8 else interval
                    continue
                logger.critical("Qulf uzoq yangilanmadi: %s", self.key)
                break
        self.held = False
        on_lost()

    async def release(self) -> None:
        for task in (self.watcher, self.task):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self.held:
            try:
                await self.store.release(self.key, self.value)
            except Exception as e:  # noqa: BLE001
                logger.warning("Qulf bo'shatilmadi (%s): %s", self.key, e)
