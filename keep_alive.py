"""Render/Koyeb uchun HTTP server: health-check (servis uxlab qolmasligi uchun)
va web sahifalar: /panel (bosh admin), /web (foydalanuvchilar) — faqat bot bergan bir martalik havola bilan ochiladi.
"""
import asyncio
import html
import logging
import os
from contextlib import suppress

import aiohttp
from aiohttp import web

logger = logging.getLogger(__name__)
CHECK_EVERY, PING_AGAIN, RETRY_AFTER = 300, 5, 30      # soniya: tekshirish; qayta so'rash; qayta ishga tushirish


async def health_check(request):
    """Health check endpoint"""
    return web.Response(text="Fortuna-bot is running and alive ✅", status=200)


async def start_server() -> tuple[web.AppRunner, int]:
    """HTTP serverni ishga tushiradi: (runner, port)."""
    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.router.add_get('/', health_check)
    app.router.add_get('/health', health_check)
    app.router.add_head('/', health_check)  # Render HEAD so'rovi uchun
    try:
        from web import panel
        panel.setup(app)
    except Exception:  # noqa: BLE001 — panel ishlamasa ham health-check ishlashi shart
        logger.exception("Web panel ulanmadi")
    try:
        from web import certs
        certs.setup(app)
    except Exception:  # noqa: BLE001
        logger.exception("Sertifikat sahifasi ulanmadi")
    try:
        from web import cabinet
        cabinet.setup(app)
    except Exception:  # noqa: BLE001
        logger.exception("Foydalanuvchi sahifasi ulanmadi")
    try:
        from web import apps
        apps.setup(app)
    except Exception:  # noqa: BLE001
        logger.exception("Dasturlar nazorati ulanmadi")

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()

    port = int(os.environ.get("PORT", 8000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()

    print(f"✅ Keep-alive server started on http://0.0.0.0:{port}")
    return runner, port


async def alive(port: int) -> bool:
    """Server o'ziga javob beryaptimi (3 urinish: bir lahzalik bandlik xato hisoblanmasin)."""
    for attempt in range(3):
        with suppress(aiohttp.ClientError, asyncio.TimeoutError, OSError):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                async with s.get(f"http://127.0.0.1:{port}/health") as r:
                    if r.status == 200:
                        return True
        if attempt < 2:
            await asyncio.sleep(PING_AGAIN)
    return False


async def supervise(notify=None) -> None:
    """Serverni kuzatib turadi: ishdan chiqsa qayta ishga tushiradi va bosh adminga xabar beradi."""
    async def tell(text: str) -> None:
        if notify:
            with suppress(Exception):
                await notify(text)

    down = False
    while True:
        runner = None
        try:
            runner, port = await start_server()
            if down:
                down = False
                await tell("✅ Web server qayta ishga tushdi: panel va sertifikat sahifalari ochiladi.")
            while await alive(port):
                await asyncio.sleep(CHECK_EVERY)
            raise RuntimeError("/health javob bermayapti")
        except Exception as e:  # noqa: BLE001
            logger.exception("Web server ishdan chiqdi")
            if not down:
                down = True
                await tell(f"⚠️ <b>Web server ishdan chiqdi</b>\n<code>{html.escape(str(e))[:300]}</code>\n\n"
                           "Panel va sertifikat sahifalari vaqtincha ochilmaydi. O'zim qayta ishga tushiraman.")
            if runner:
                with suppress(Exception):
                    await runner.cleanup()
        await asyncio.sleep(RETRY_AFTER)


def keep_alive(notify=None):
    """Asinxron task yaratish. notify(matn) — bosh adminga xabar yuboruvchi funksiya."""
    return asyncio.create_task(supervise(notify))
