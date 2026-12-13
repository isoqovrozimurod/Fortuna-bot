"""Tanlov sertifikatini tekshirish sahifasi: /certs/<id> (QR-kod shu yerga olib keladi) va /certs/<id>.jpg.

Ochiq sahifa: faqat havolani (tasodifiy UUID) bilgan odam ko'radi, ro'yxat yo'q, ball va summa ko'rsatilmaydi.
Boshqaruv paneliga aloqasi yo'q.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime

from aiohttp import web

from core.cert import DIRECTIONS, clean_name, picture
from core.config import TZ
from core.db import DBError, db
from web.panel import public_url

logger = logging.getLogger(__name__)
HEADERS = {"X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
ID = r"{id:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}}"
PAGE = """<!DOCTYPE html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Sertifikat — %(title)s</title><style>
:root{--bg:#f3f5f9;--card:#fff;--ink:#1b2430;--mute:#667283;--line:#dfe4ec;--blue:#002fa5}
@media (prefers-color-scheme:dark){:root{--bg:#11151b;--card:#1a2028;--ink:#e8edf4;--mute:#96a1b1;--line:#2b333e;--blue:#7ea2ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,"Segoe UI",Roboto,sans-serif}
main{max-width:1000px;margin:0 auto;padding:20px 16px 40px}h1{font-size:22px;margin:0 0 4px}p{margin:0;color:var(--mute)}
.ok{color:#1f9d55;font-weight:600}.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px;margin:16px 0}
img{display:block;width:100%%;height:auto;border-radius:8px}dl{display:grid;grid-template-columns:auto 1fr;gap:6px 18px;margin:0;padding:6px}
dt{color:var(--mute)}dd{margin:0;font-weight:600;overflow-wrap:anywhere}
a.b{display:inline-block;background:var(--blue);color:var(--card);padding:10px 18px;border-radius:10px;text-decoration:none;font-weight:600}
</style></head><body><main>%(body)s</main></body></html>"""


def _page(title: str, body: str, status: int = 200) -> web.Response:
    return web.Response(text=PAGE % {"title": html.escape(title), "body": body}, content_type="text/html", status=status,
                        headers={**HEADERS, "Cache-Control": "no-store"})


async def _find(request: web.Request, columns: str) -> dict | None:
    rows = await db.select("contest_certs", select=columns, id=f"eq.{request.match_info['id']}", limit=1)
    return rows[0] if rows else None


async def page(request: web.Request) -> web.Response:
    try:
        c = await _find(request, "id,direction,name,period,created_at,contest_rounds(test)")
    except DBError as e:
        logger.error("Sertifikat o'qilmadi: %s", e)
        return _page("xato", "<h1>Hozir ochib bo'lmadi</h1><p>Birozdan keyin qayta urinib ko'ring.</p>", 503)
    if not c:
        return _page("topilmadi", "<h1>❌ Sertifikat topilmadi</h1><p>Bunday ID bilan sertifikat berilmagan.</p>", 404)
    title, reason = DIRECTIONS[c["direction"]]
    name, trial = html.escape(clean_name(c["name"])), (c.get("contest_rounds") or {}).get("test")
    state = "🧪 Sinov namunasi: haqiqiy sertifikat emas" if trial else "✅ Haqiqiy sertifikat. Fortuna Biznes G'allaorol filiali bergan"
    rows = {"G'olib": name, "Yo'nalish": f"{title} — {reason.removesuffix(' uchun')}", "Hafta": html.escape(c["period"]),
            "Berilgan sana": f"{datetime.fromisoformat(c['created_at']).astimezone(TZ):%d.%m.%Y}", "ID": c["id"]}
    img = f"/certs/{c['id']}.jpg"
    return _page(clean_name(c["name"]), f'<h1>Sertifikat</h1><p class="{"" if trial else "ok"}">{state}</p>'
                 f'<div class="card"><img src="{img}" width="2400" height="1600" alt="{name} sertifikati"></div><div class="card"><dl>'
                 + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows.items())
                 + f'</dl></div><a class="b" href="{img}" download="sertifikat-{c["id"][:8]}.jpg">⬇️ Yuklab olish</a>')


async def image(request: web.Request) -> web.Response:
    try:
        c = await _find(request, "id,name,period,direction,image,contest_rounds(test)")
        if not c:
            return web.Response(status=404, headers=HEADERS)
        body = await picture(c, public_url(), bool((c.get("contest_rounds") or {}).get("test")))
    except DBError:
        return web.Response(status=503, headers=HEADERS)
    return web.Response(body=body, content_type="image/jpeg",
                        headers={**HEADERS, "Cache-Control": "private, max-age=86400"})


def setup(app: web.Application) -> None:
    app.router.add_get(f"/certs/{ID}", page)
    app.router.add_get(f"/certs/{ID}.jpg", image)
