"""Upstash Redis qulflari: bitta token — bitta polling; umumiy ishlar — bitta servisda."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Callable

from .config import settings

logger = logging.getLogger(__name__)

# Qulfni faqat egasi yangilaydi; Redis uzilib qulf muddati tugagan bo'lsa qayta oladi.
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


def build_redis():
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
    def __init__(self, redis, key: str, value: str, ttl: int):
        self.redis, self.key, self.value, self.ttl = redis, key, value, ttl
        self.task: asyncio.Task | None = None
        self.watcher: asyncio.Task | None = None
        self.held = False

    async def acquire(self) -> bool | None:
        """True — olindi, False — band, None — Redis xatosi (qulfsiz davom etamiz)."""
        try:
            self.held = bool(await self.redis.set(self.key, self.value, ex=self.ttl, nx=True))
            return self.held
        except Exception as e:  # noqa: BLE001
            logger.error("Redis qulf xatosi (%s): %s", self.key, e)
            return None

    def keep(self, on_lost: Callable[[], None] | None = None) -> None:
        self.task = asyncio.create_task(self._loop(on_lost))

    async def _loop(self, on_lost) -> None:
        interval, delay, last_ok = max(5, self.ttl // 2), max(5, self.ttl // 2), time.monotonic()
        while True:
            await asyncio.sleep(delay)
            try:
                if not await self.redis.eval(_REFRESH, keys=[self.key], args=[self.value, str(self.ttl)]):
                    logger.critical("Qulf boshqa servisga o'tdi: %s", self.key)
                    break
                delay, last_ok = interval, time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — bitta tarmoq xatosi qulfni yo'qotmasin
                logger.error("Qulf yangilanmadi (%s): %s", self.key, e)
                if time.monotonic() - last_ok < self.ttl * 0.8:
                    delay = 5
                    continue
                logger.critical("Qulf uzoq yangilanmadi: %s", self.key)
                break
        self.held = False
        if on_lost:
            on_lost()

    async def release(self) -> None:
        for task in (self.watcher, self.task):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self.held:
            try:
                await self.redis.eval(_RELEASE, keys=[self.key], args=[self.value])
            except Exception as e:  # noqa: BLE001
                logger.warning("Qulf bo'shatilmadi (%s): %s", self.key, e)
