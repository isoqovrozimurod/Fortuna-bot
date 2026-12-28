"""Fortuna bot — kirish nuqtasi. Bitta kod ikki servisda ishlaydi:
  @fortunakredit_bot (render.com) va @gallaorol_fbbot (koyeb.com) — farqi faqat BOT_TOKEN.

  • keep_alive.py  — health-check + bosh admin web paneli (/panel)
  • Qulf (Supabase bot_locks) — bitta bot tokeni bilan faqat bitta polling (TelegramConflict bo'lmaydi)
  • Umumiy ishlar  — reklama nazorati, kunlik hisobot: ikkala botdan faqat bittasida
                     (SHARED_JOBS=1/0 yoki umumiy qulf)
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramConflictError
from aiogram.fsm.storage.memory import MemoryStorage
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from core import runtime
from core.config import TZ, settings
from core.db import db
from core.locks import Lock, build_lock_store
from keep_alive import keep_alive

logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("FortunaBot")

ALLOWED_UPDATES = ["message", "callback_query", "chat_member", "my_chat_member", "channel_post"]


def setup_dispatcher() -> Dispatcher:
    from handlers import (apps, broadcast, commands, download, editor, filial, groups, members, panel, personal_message,
                          products, reklama, scoring, start, subscription, tanlov, vacancy, valyuta)
    from kassa import router as kassa_router
    from konvertatsiya import router as konv_router

    dp = Dispatcher(storage=MemoryStorage())
    for observer in (dp.message, dp.callback_query):
        observer.middleware(subscription.SubscriptionMiddleware())
        observer.middleware(start.PhoneGateMiddleware())
    for r in (start.menu_router, commands.router, apps.router, apps.user_router, panel.web_router, panel.router, members.router, editor.router,
              subscription.router, groups.router, kassa_router, reklama.router, tanlov.router, start.router, konv_router, products.router, filial.router, valyuta.router,
              vacancy.router, broadcast.router, download.router, scoring.router, personal_message.router):
        dp.include_router(r)
    return dp


def build_scheduler(bot: Bot, shared: bool) -> AsyncIOScheduler:
    """shared=False — shu botning o'z ishlari; shared=True — ikkala botga umumiy ishlar."""
    from core.apps import ensure_key
    from handlers import apps, download, groups, members, reklama, tanlov, valyuta
    sch = AsyncIOScheduler(timezone=TZ)
    opts = {"misfire_grace_time": 600, "coalesce": True, "max_instances": 1}
    if not shared:
        sch.add_job(groups.recheck_groups, "cron", hour=0, minute=10, args=[bot], **opts)
        # Tanlovni guruhga ulangan bot yuritadi (boshqasida va o'chiq holatda tick hech narsa qilmaydi)
        sch.add_job(tanlov.tick, "cron", minute="*/5", args=[bot], **opts)
        return sch
    for func, cron in reklama.JOBS:
        sch.add_job(func, "cron", args=[bot], **cron, **opts)
    sch.add_job(download.daily_report, "cron", hour=8, minute=0, args=[bot], **opts)
    sch.add_job(members.daily_members, "cron", hour=8, minute=1, args=[bot], **opts)
    sch.add_job(valyuta.refresh_job, "cron", hour="9-12", minute=5, args=[bot], **opts)      # ochilmasa, keyingi soatda yana
    sch.add_job(apps.expire_job, "cron", minute="*/15", args=[bot], **opts)
    sch.add_job(ensure_key, **opts)            # bir marta, ishga tushganda
    sch.add_job(download.weekly_backup, "cron", hour=7, minute=30, args=[bot], **opts)
    return sch


async def run_shared_jobs(store, bot: Bot, sch: AsyncIOScheduler, tag: str) -> Lock | None:
    """SHARED_JOBS=1 — doim; 0 — hech qachon; bo'sh — umumiy qulf bo'yicha."""
    if settings.shared_jobs == "1":
        sch.start()
        logger.info("Umumiy ishlar shu servisda (SHARED_JOBS=1)")
        return None
    if settings.shared_jobs == "0" or store is None:
        logger.info("Umumiy ishlar bu servisda bajarilmaydi")
        return None
    lock = Lock(store, "fortuna:scheduler:lock", tag, ttl=120)

    async def watch() -> None:
        # Boshqa servis to'xtab qolsa, umumiy ishlarni shu servis o'z zimmasiga oladi
        while True:
            if not lock.held and await lock.acquire() is True:
                if sch.running:
                    sch.resume()
                else:
                    sch.start()
                lock.keep(on_lost=sch.pause)
                logger.info("Umumiy ishlar qulfi olindi — shu servisda bajariladi")
            await asyncio.sleep(60)

    lock.watcher = asyncio.create_task(watch())
    return lock


async def main() -> None:
    if not settings.bot_token:
        logger.critical("BOT_TOKEN topilmadi")
        raise SystemExit(1)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML),
              session=AiohttpSession(timeout=60))

    async def tell_admin(text: str) -> None:
        if settings.admin_id:
            await bot.send_message(settings.admin_id, text)

    http = keep_alive(tell_admin)
    store, locks, schedulers, code = build_lock_store(), [], [], 0
    tag = f"{settings.instance_id}:{uuid.uuid4().hex}"
    try:
        me = await bot.get_me()
        runtime.bot, runtime.bot_username, runtime.bot_id = bot, (me.username or "").lower(), me.id   # bazada kichik harfda
        logger.info("Bot: @%s", me.username)
        with suppress(Exception):      # kutib turgan xabarlar o'chirilmaydi: deploy paytidagi screenshotlar ham sanaladi
            await bot.delete_webhook(drop_pending_updates=False)

        # Bitta token — bitta polling (Render/Koyeb yangi deploy paytida ikki nusxa ishlab qolmasin)
        if store is not None:
            polling = Lock(store, f"fortuna:polling:lock:{settings.bot_token[:10]}", tag, ttl=90)
            delay = 15
            while (got := await polling.acquire()) is False:
                logger.warning("Polling qulfi band, %s s dan keyin qayta urinamiz", delay)
                await asyncio.sleep(delay)
                delay = min(delay + 5, 30)
            if got is None:
                logger.warning("Baza javob bermadi: polling qulfsiz boshlanadi, qulf fonda olinadi")
            polling.keep()
            locks.append(polling)

        dp = setup_dispatcher()
        with suppress(Exception):
            from handlers.commands import set_bot_commands
            await set_bot_commands(bot)

        own = build_scheduler(bot, shared=False)
        own.start()
        schedulers.append(own)
        shared = build_scheduler(bot, shared=True)
        if (lock := await run_shared_jobs(store, bot, shared, tag)) is not None:
            locks.append(lock)
        schedulers.append(shared)

        logger.info("Polling boshlandi")
        await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)
    except TelegramConflictError:
        logger.critical("Shu token bilan boshqa polling ishlayapti")
        code = 1
    except Exception:  # noqa: BLE001
        logger.exception("Kutilmagan xato")
        code = 1
    finally:
        for sch in schedulers:
            with suppress(Exception):
                sch.shutdown(wait=False)
        for lock in locks:
            await lock.release()
        http.cancel()
        with suppress(Exception):
            await db.close()
        with suppress(Exception):
            await bot.session.close()
        logger.info("Bot to'xtatildi")
        if code:
            raise SystemExit(code)   # platforma qayta ishga tushirsin


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        asyncio.run(main())
