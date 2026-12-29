"""Foydalanuvchi sahifasi: /web — botdagi ochiq bo'limlar brauzerda (oddiy odam va sub_admin uchun).

Bosh admin paneliga (/panel) aloqasi yo'q: havola va seans turi boshqa ("wl"/"ws"), bu yerdan panelga o'tib bo'lmaydi.
  • Kirish faqat bot orqali: /web -> 5 daqiqalik BIR MARTALIK havola, har kimniki o'ziga. Seans 12 soat.
  • Rol havolaga yozilmaydi: har so'rovda ID bo'yicha qayta tekshiriladi (ishdan ketgan xodimga Scoring yopiladi).
  • Cheklovlar botdagidek: kalkulyator limiti umumiy, filial boshqaruvchisi ma'lumoti faqat adminlarga beriladi.
  • Kredit foizi hech qachon yuborilmaydi: hisob shu yerda bajariladi, natija botdagi jadvalning o'zi.
  • /panel_yopish bu seanslarni ham yopadi.
  • Ko'rish rejimi ("v"): bosh admin sahifani oddiy odam yoki xodim ko'zi bilan ko'radi. Belgi faqat bosh adminda ishlaydi.
"""
from __future__ import annotations

import html
import io
import logging
import os
import re
import time
from datetime import datetime
from functools import lru_cache, wraps
from pathlib import Path

from aiohttp import web
from PIL import Image

from core import content, loan, referral, runtime
from core.auth import is_admin, is_head_admin, is_staff, staff_ids
from core.config import TZ
from core.db import DBError, db
from web.panel import LOGIN_TTL, SESSION_TTL, _b64, _decode, _not_found, _sign, epoch

logger = logging.getLogger(__name__)

COOKIE = "fw_s"
COOKIE_AGE = 30 * 86400            # seansdan uzoq: muddati tugaganini bilib, 404 emas, tushuntirish chiqarish uchun
ROOT = Path(__file__).resolve().parent.parent
HTML = Path(__file__).with_name("cabinet.html")
TILES = "https://tile.openstreetmap.org"       # filiallar xaritasi; bu sayt faqat manzilimizni (Referer) bilgan so'rovga javob beradi
HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "strict-origin-when-cross-origin",
           "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                      f"img-src 'self' data: {TILES}; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                                      "frame-ancestors 'none'"}
EXPIRED = """<!DOCTYPE html><html lang="uz"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Fortuna Biznes</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;text-align:center;
font:17px/1.5 system-ui,"Segoe UI",Roboto,sans-serif;background:#f2f5fa;color:#16202e}p{margin:6px 0 0;color:#5a6779}
@media(prefers-color-scheme:dark){body{background:#10151d;color:#e8edf5}p{color:#9aa7b8}}</style>
<div><b>Havola eskirgan yoki ishlatilgan</b><p>Botga <b>/web</b> deb yozing, yangi havola keladi.</p></div></html>"""
_used: dict[str, float] = {}
VIEWS = {"odam": "oddiy odam", "xodim": "xodim"}


# ── Kirish ────────────────────────────────────────────────────────────────
async def login_link(base_url: str, uid: int, view: str = "") -> str:
    """Bot /web buyrug'ida chaqiradi. view — bosh admin uchun ko'rish rejimi (VIEWS)."""
    tok = _sign({"k": "wl", "u": uid, "v": view, "exp": int(time.time()) + LOGIN_TTL, "e": await epoch(), "n": _b64(os.urandom(9))})
    return f"{base_url.rstrip('/')}/web?t={tok}"


async def _who(token: str | None, kind: str) -> tuple[int, str] | None:
    """(ID, ko'rish rejimi) yoki None."""
    data = _decode(token) if token else None
    if not data or data.get("k") != kind or data.get("exp", 0) < time.time() or data.get("e") != await epoch():
        return None
    uid, view = data["u"], data.get("v") or ""
    if view and (view not in VIEWS or not is_head_admin(uid)):
        return None
    return uid, view


def _expired() -> web.Response:
    return web.Response(text=EXPIRED, status=403, content_type="text/html", headers=HEADERS)


def _to_page() -> web.Response:
    """Token manzil satrida va brauzer tarixida qolmasin."""
    return web.Response(status=303, headers={**HEADERS, "Location": "/web"})


async def page(request: web.Request) -> web.StreamResponse:
    t, cookie = request.query.get("t"), request.cookies.get(COOKIE)
    current = await _who(cookie, "ws")
    if not t:
        if current:
            return web.Response(text=HTML.read_text(encoding="utf-8"), content_type="text/html", headers=HEADERS)
        return _expired() if cookie and _decode(cookie) else _not_found()     # begona odam sahifa borligini bilmaydi
    if not _decode(t):
        return _not_found()
    who, now = await _who(t, "wl"), time.time()
    if not who or t in _used:
        if who and who == current:              # havola shu brauzerda ochilgan edi: qayta bosilsa ham kiraveradi
            return _to_page()
        return _expired()
    for k in [k for k, v in _used.items() if v < now]:
        _used.pop(k)
    _used[t] = now + LOGIN_TTL
    resp = _to_page()
    resp.set_cookie(COOKIE, _sign({"k": "ws", "u": who[0], "v": who[1], "exp": int(now) + SESSION_TTL, "e": await epoch()}),
                    max_age=COOKIE_AGE, httponly=True, secure=True, samesite="Lax", path="/web")
    return resp


def api(staff: bool = False):
    """Har so'rovda seans va rol tekshiriladi; handler(request, uid) lug'at qaytaradi."""
    def wrap(handler):
        @wraps(handler)
        async def run(request: web.Request) -> web.Response:
            who = await _who(request.cookies.get(COOKIE), "ws")
            if not who:
                return web.json_response({"error": "Seans tugagan"}, status=401, headers=HEADERS)
            uid, view = who
            request["view"], request["admin"] = view, not view and is_admin(uid)
            request["staff"] = view == "xodim" if view else await is_staff(uid)
            if staff and not request["staff"]:
                return web.json_response({"error": "Bu bo'lim faqat xodimlar uchun"}, status=403, headers=HEADERS)
            if request.method != "GET" and request.content_type != "application/json":      # begona saytdan yozib bo'lmasin
                return web.json_response({"error": "So'rov turi noto'g'ri"}, status=415, headers=HEADERS)
            try:
                return web.json_response(await handler(request, uid), headers=HEADERS)
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400, headers=HEADERS)
            except DBError as e:
                logger.error("Web (%s): %s", request.path, e)
                return web.json_response({"error": "Hozir ma'lumotni olib bo'lmadi. Birozdan keyin qayta urinib ko'ring."},
                                         status=503, headers=HEADERS)
        return run
    return wrap


async def _body(request: web.Request) -> dict:
    data = await request.json()                 # buzuq JSON ham ValueError
    if not isinstance(data, dict):
        raise ValueError("So'rov noto'g'ri")
    return {k: str(v) for k, v in data.items() if v is not None}


def plain(text) -> str:
    """Telegram uchun yozilgan matn (<b>, <i>, &amp;) — oddiy matnga."""
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", str(text or ""))).strip()


# ── Ma'lumotlar ───────────────────────────────────────────────────────────
async def _left(request: web.Request, uid: int) -> int | None:
    """Kalkulyatorda qolgan imkoniyat; None — cheklovsiz (admin) yoki aniqlab bo'lmadi."""
    if request["admin"]:
        return None
    if request["view"]:                         # yangi kelgan odamdagidek
        return (await referral.limits())[0]
    try:
        return max(await referral.remaining(uid), 0)
    except DBError as e:
        logger.error("Kalkulyator limiti o'qilmadi (%s): %s", uid, e)
        return None


@api()
async def me(request: web.Request, uid: int) -> dict:
    rows = await db.select("bot_users", select="first_name", id=f"eq.{uid}")
    staff = request["staff"]
    return {"name": rows[0]["first_name"] if rows else "", "staff": staff, "bot": runtime.bot_username, "view": VIEWS.get(request["view"], ""),
            "role": "Admin" if request["admin"] else "Xodim" if staff else ""}


@api()
async def products(request: web.Request, uid: int) -> dict:
    """Foiz (rate, new_car_rate) ataylab yo'q: ro'yxatga yangi maydon qo'shganda ham qo'shilmasin."""
    return {"intro": plain(await content.get("credit_intro")), "phones": plain(await content.get("product_phones")),
            "call_center": plain(await content.get("call_center")),
            "rows": [{"key": p["key"], "emoji": p["emoji"], "title": p["title"], "heading": p.get("heading") or p["title"],
                      "audience": p.get("audience") or "", "conditions": [plain(c) for c in content.conditions(p)],
                      "documents": [plain(d) for d in content.documents(p)], "calc": content.has_calculator(p),
                      "min_amount": p.get("min_amount") or 0, "max_amount": p.get("max_amount"),
                      "min_months": p.get("min_months") or p.get("max_months"), "max_months": p.get("max_months"),
                      "car_year": bool(p.get("car_year") and p.get("new_car_rate"))} for p in await content.products()]}


def _tables(amount: int, rate: float, months: int, grace: int = 0) -> dict:
    return {"ann": loan._body(loan.annuity(amount, rate, months, grace), amount),
            "diff": loan._body(loan.differential(amount, rate, months, grace), amount)}


@api()
async def calc(request: web.Request, uid: int) -> dict:
    """Kredit turi bo'yicha hisob (limitsiz, botdagi "📊 Kredit hisoblash")."""
    b = await _body(request)
    p = await content.product(b.get("key", ""))
    if not p or not p["active"] or not content.has_calculator(p):
        raise ValueError("Bu tur uchun kalkulyator yo'q")
    rate = float(p["rate"])
    if p.get("car_year") and p.get("new_car_rate"):
        year, now = loan.parse_int(b.get("year")), datetime.now(TZ).year
        if not year or not 2000 <= year <= now:
            raise ValueError(f"Avtomobil yilini 2000 – {now} oralig'ida kiriting")
        if now - year <= 5:
            rate = float(p["new_car_rate"])
    amount, lo, hi = loan.parse_int(b.get("amount")), p.get("min_amount") or 0, p["max_amount"]
    if amount is None or not lo <= amount <= hi:
        raise ValueError(f"Summani {loan.fmt(lo)} – {loan.fmt(hi)} so'm oralig'ida kiriting")
    mmax = p["max_months"]
    mmin = p.get("min_months") or mmax
    months = mmax if mmin == mmax else loan.parse_int(b.get("months"))
    if not months or not mmin <= months <= mmax:
        raise ValueError(f"Muddatni {mmin} – {mmax} oy oralig'ida kiriting")
    return {"title": f"{plain(p.get('heading') or p['title'])}: {loan.fmt(amount)} so'm, {months} oy",
            **_tables(amount, rate, months, p.get("grace_days") or 0)}


@api()
async def free(request: web.Request, uid: int) -> dict:
    """Erkin kalkulyator (/kredit): limit bot bilan bitta hisobda."""
    b = await _body(request)
    amount, months, rate = loan.parse_int(b.get("amount")), loan.parse_int(b.get("months")), loan.parse_float(b.get("rate"))
    if not amount or not 100_000 <= amount <= 1_000_000_000:
        raise ValueError("Summani 100 000 – 1 000 000 000 so'm oralig'ida kiriting")
    if not months or not 1 <= months <= 360:
        raise ValueError("Muddatni 1 – 360 oy oralig'ida kiriting")
    if rate is None or not 0 < rate < 200:
        raise ValueError("Foizni to'g'ri kiriting (masalan: 20 yoki 17.5)")
    tables = _tables(amount, rate, months)              # avval hisob: xato bo'lsa imkoniyat sarflanmaydi
    left = max(await _left(request, uid) - 1, 0) if request["view"] else await referral.consume(uid)     # ko'rish rejimida sarflanmaydi
    if left < 0:
        raise ValueError("Hisoblash imkoniyatlaringiz tugadi. Do'stingizni taklif qilsangiz, yangisi qo'shiladi")
    return {"title": f"{loan.fmt(amount)} so'm, {months} oy, {rate:g}%", "left": left if left < 10 ** 6 else None, **tables}


@api()
async def invite(request: web.Request, uid: int) -> dict:
    _, per_ref = await referral.limits()
    if request["view"] == "xodim" or not request["view"] and (request["admin"] or uid in await staff_ids()):
        per_ref = await referral.admin_bonus()
    return {"left": await _left(request, uid), "admin": request["admin"], "invited": await referral.invited_count(uid),
            "per_ref": per_ref, "step": referral.STEP, "step_bonus": await referral.step_bonus(),
            "link": referral.link(uid), "share": referral.share_url(uid)}


BRANCH = ("region", "name", "address", "reception", "credit_dept", "collection_dept", "accounting", "internal_number")
BRANCH_FULL = ("district", "manager", "manager_phone", "office_phone", "responsible")       # botda ham faqat adminga


@api()
async def branches(request: web.Request, uid: int) -> dict:
    keys = BRANCH + (BRANCH_FULL if request["admin"] else ())
    rows = []
    for b in await content.branches():
        row = {k: str(b[k]) for k in keys if b.get(k)}
        url = b.get("map_url") or b.get("map_url_full") or ""
        if url.startswith("https://"):
            row["map"] = url
        if b.get("lat") is not None and b.get("lng") is not None:
            row["lat"], row["lng"] = float(b["lat"]), float(b["lng"])
        rows.append(row)
    return {"rows": rows, "call_center": plain(await content.get("call_center"))}


@api()
async def contact(request: web.Request, uid: int) -> dict:
    s, loc = await content.get_all(), await content.office_location()
    return {**{k: plain(s[k]) for k in ("work_hours", "address", "landmark", "call_center", "phones", "telegram", "bot_link")},
            "map": f"https://www.google.com/maps?q={loc[0]},{loc[1]}" if loc else ""}


@api()
async def rates(request: web.Request, uid: int) -> dict:
    from handlers import valyuta
    try:
        day, banks, old = await valyuta.load_rates()
    except Exception:  # noqa: BLE001 — sababi load_rates jurnalida
        raise ValueError("Kurslarni hozir olib bo'lmadi. Birozdan keyin qayta urinib ko'ring") from None
    return {"date": f"{day:%d.%m.%Y}", "old": old, "rows": [{"bank": n, "buy": b, "sell": s} for n, b, s in banks]}


@api()
async def vacancies(request: web.Request, uid: int) -> dict:
    rows = await db.select("vacancies", select="id,text,media_id", order="id.desc")
    return {"rows": [{"text": plain(v["text"]), "photo": bool(v.get("media_id"))} for v in rows]}


# ── Scoring (faqat xodimlar) ──────────────────────────────────────────────
@api(staff=True)
async def scoring_meta(request: web.Request, uid: int) -> dict:
    from handlers import scoring as sc
    await sc.refresh()
    return {"min": sc.MIN_SUM, "rows": [
        {"key": k, "title": t, "terms": sc.TERMS[k], "rule": plain(sc.limit_text(k)),
         "max": {j: sc.max_cap(k, j) for j in (("budjet", "xususiy") if k == "ish_haqi" else ("",))}}
        for k, t in (("pensiya", "Pensiya"), ("ish_haqi", "Ish haqi"), ("hamkor", "Hamkor"))]}


@api(staff=True)
async def scoring(request: web.Request, uid: int) -> dict:
    from handlers import scoring as sc
    await sc.refresh()
    b = await _body(request)
    turi, joy = b.get("type", ""), b.get("job", "")
    if turi not in sc.TERMS:
        raise ValueError("Kredit turini tanlang")
    if turi != "ish_haqi":
        joy = ""
    elif joy not in ("budjet", "xususiy"):
        raise ValueError("Ish joyi turini tanlang")
    jadval = b.get("schedule") or "diff"
    if jadval not in ("diff", "ann"):
        raise ValueError("Jadval turini tanlang")
    p = await content.product(turi)
    if not p or not p.get("rate"):
        raise ValueError("Bu kredit turining foizi bazada topilmadi. Bosh adminga ayting")
    summa, daromad, mavjud = sc.parse_sum(b.get("amount")), sc.parse_sum(b.get("income")), sc.parse_sum(b.get("payments") or "0")
    hi = sc.max_cap(turi, joy)
    if summa is None or not sc.MIN_SUM <= summa <= hi:
        raise ValueError(f"Kredit summasini {loan.fmt(sc.MIN_SUM)} – {loan.fmt(hi)} so'm oralig'ida kiriting")
    if not daromad or daromad <= 0:
        raise ValueError("Daromadni raqamda kiriting, masalan: 2 500 000 yoki 2,5 mln")
    if mavjud is None:
        raise ValueError("Mavjud to'lovlarni raqamda kiriting. Yo'q bo'lsa 0 yozing")
    muddat = loan.parse_int(b.get("months"))
    if muddat not in sc.TERMS[turi]:
        raise ValueError("Muddatni tanlang")
    oylik = daromad if turi == "pensiya" else sc.monthly_income(daromad)
    r = sc.calculate_scoring(turi, summa, oylik, mavjud, joy, float(p["rate"]), muddat, jadval)
    return {"status": r["status"], "schedule": jadval, "load": round(r["load_pct"] * 100, 1), "income": round(oylik), "extra": r["extra"],
            "ann": round(r["ann_payment_requested"]), "diff": round(r["diff_payment_requested"]),
            "limits": [sc.pct(sc.BASE_LIMIT), sc.pct(sc.RAISED_LIMIT)], "reason": sc.refusal(r, turi, joy) if r["status"] == "no" else "",
            "base": [{"term": t, **v} for t, v in r["max_base"].items()],
            "raised": [{"term": t, **v} for t, v in r["max_raised"].items() if any(v.values())]}


@api()
async def logout(request: web.Request, uid: int) -> dict:
    return {"ok": True}


async def do_logout(request: web.Request) -> web.Response:
    resp = await logout(request)
    resp.del_cookie(COOKIE, path="/web")
    return resp


@lru_cache(maxsize=1)
def _logo() -> bytes:
    """Rasmiy logotipning belgisi (assets/fortuna_logo.jpg dan qirqib olinadi)."""
    src = Image.open(ROOT / "assets" / "fortuna_logo.jpg").convert("RGB").point(lambda v: 255 if v > 244 else v)
    buf = io.BytesIO()
    src.crop((74, 80, 634, 467)).resize((224, 155), Image.LANCZOS).save(buf, "PNG", optimize=True)
    return buf.getvalue()


async def logo(request: web.Request) -> web.Response:
    return web.Response(body=_logo(), content_type="image/png", headers={"Cache-Control": "public, max-age=604800"})


async def leaflet(request: web.Request) -> web.StreamResponse:
    """Xarita kutubxonasi (Leaflet 1.9.4): begona saytdan emas, o'zimizdan beriladi."""
    return web.FileResponse(ROOT / "web" / "vendor" / "leaflet" / f"leaflet.{request.match_info['ext']}",
                            headers={"Cache-Control": "public, max-age=604800"})


def setup(app: web.Application) -> None:
    """keep_alive.py chaqiradi."""
    app.router.add_get("/web", page)
    app.router.add_get("/web/logo.png", logo)
    app.router.add_get("/web/leaflet.{ext:js|css}", leaflet)
    for name, handler in (("me", me), ("products", products), ("invite", invite), ("branches", branches), ("contact", contact),
                          ("rates", rates), ("vacancies", vacancies), ("scoring", scoring_meta)):
        app.router.add_get(f"/web/api/{name}", handler)
    for name, handler in (("calc", calc), ("free", free), ("scoring", scoring), ("logout", do_logout)):
        app.router.add_post(f"/web/api/{name}", handler)
