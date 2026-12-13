"""Render/Koyeb uchun HTTP server: health-check (servis uxlab qolmasligi uchun)
va bosh admin web paneli (/panel — faqat bot bergan bir martalik havola bilan ochiladi).
"""
import asyncio
import logging
import os

from aiohttp import web

logger = logging.getLogger(__name__)


async def health_check(request):
    """Health check endpoint"""
    return web.Response(text="Fortuna-bot is running and alive ✅", status=200)


async def start_server():
    """Asinxron HTTP server ishga tushirish"""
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

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()

    port = int(os.environ.get("PORT", 8000))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()

    print(f"✅ Keep-alive server started on http://0.0.0.0:{port}")

    # Serverni abadiy ishlab turish
    while True:
        await asyncio.sleep(3600)  # Har soatda tekshirish


def keep_alive():
    """Asinxron task yaratish"""
    return asyncio.create_task(start_server())
