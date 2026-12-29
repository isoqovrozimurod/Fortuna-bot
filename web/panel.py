"""Bosh admin web paneli: /panel — ko'rish, real vaqtda kuzatish, joyida tahrirlash.

Xavfsizlik (panel boshqa hech kimga ko'rinmaydi):
  • Kirish faqat bot orqali: /panel (faqat ADMIN_ID) -> 5 daqiqalik BIR MARTALIK havola.
  • Havolasiz /panel ochilsa — oddiy 404 (sahifa ham, ma'lumot ham berilmaydi).
  • Har so'rovda: HMAC imzo (BOT_TOKEN + PANEL_SECRET dan), muddat, uid == ADMIN_ID, "epoch" tekshiriladi.
  • /panel_yopish — barcha ochiq seanslarni darhol bekor qiladi (epoch +1).
  • Supabase kaliti brauzerga hech qachon chiqmaydi — barcha so'rov shu server orqali.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from aiohttp import web

from core import content, referral
from core.auth import staff_ids
from core.config import TZ, settings
from core.db import DBError, db, kv_get, kv_set

logger = logging.getLogger(__name__)

LOGIN_TTL = 300            # bir martalik havola: 5 daqiqa
SESSION_TTL = 12 * 3600    # seans: 12 soat
COOKIE = "fp_s"
HTML = Path(__file__).with_name("panel.html")
_SECRET = hashlib.sha256(f"fortuna-panel:{settings.bot_token}:{os.getenv('PANEL_SECRET', '')}".encode()).digest()
_used: dict[str, float] = {}
_epoch: dict = {"v": 0, "at": float("-inf")}


# ── Tokenlar ──────────────────────────────────────────────────────────────
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _sign(payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_b64(hmac.new(_SECRET, body.encode(), hashlib.sha256).digest()[:24])}"


def _decode(token: str) -> dict | None:
    """Faqat imzoni tekshiradi (soxta token -> None)."""
    try:
        body, sig = token.split(".", 1)
        good = _b64(hmac.new(_SECRET, body.encode(), hashlib.sha256).digest()[:24])
        if not hmac.compare_digest(sig, good):
            return None
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, json.JSONDecodeError):
        return None


def _verify(token: str, kind: str) -> dict | None:
    data = _decode(token)
    if not data or data.get("k") != kind or data.get("exp", 0) < time.time() or data.get("u") != settings.admin_id:
        return None
    return data


async def epoch() -> int:
    if time.monotonic() - _epoch["at"] > 30:
        _epoch.update(v=int(await kv_get("panel_epoch", 0) or 0), at=time.monotonic())
    return _epoch["v"]


async def login_link(base_url: str) -> str:
    """Bot /panel buyrug'ida chaqiradi."""
    tok = _sign({"k": "login", "u": settings.admin_id, "exp": int(time.time()) + LOGIN_TTL,
                 "e": await epoch(), "n": _b64(os.urandom(9))})
    return f"{base_url.rstrip('/')}/panel?t={tok}"


async def revoke_all() -> None:
    await kv_set("panel_epoch", await epoch() + 1)
    _epoch["at"] = float("-inf")


async def _session_ok(token: str | None) -> bool:
    data = _verify(token or "", "s") if token else None
    return bool(data) and data.get("e") == await epoch()


def _not_found() -> web.Response:
    return web.Response(status=404, text="404: Not Found")


SEC_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer",
               "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"}


# ── Sahifa va kirish ──────────────────────────────────────────────────────
async def page(request: web.Request) -> web.StreamResponse:
    t = request.query.get("t")
    session = None
    if t:
        if not settings.admin_id or not _decode(t):
            return _not_found()                     # soxta havola — panel borligi ham bildirilmaydi
        data = _verify(t, "login")
        if not data or data.get("e") != await epoch() or t in _used:
            return web.Response(status=403, text="Havola eskirgan yoki ishlatilgan. Botda qaytadan /panel yoki /web yuboring.",
                                headers=SEC_HEADERS)
        now = time.time()
        for k in [k for k, v in _used.items() if v < now]:
            _used.pop(k)
        _used[t] = now + LOGIN_TTL
        session = _sign({"k": "s", "u": settings.admin_id, "exp": int(now) + SESSION_TTL, "e": await epoch()})
    elif not await _session_ok(request.cookies.get(COOKIE)):
        return _not_found()
    html = HTML.read_text(encoding="utf-8").replace("__SESSION__", session or "")
    resp = web.Response(text=html, content_type="text/html", headers=SEC_HEADERS)
    if session:
        resp.set_cookie(COOKIE, session, max_age=SESSION_TTL, httponly=True, secure=True, samesite="None",
                        path="/panel")
    return resp


@web.middleware
async def guard(request: web.Request, handler):
    if not request.path.startswith("/panel/api/"):
        return await handler(request)
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else request.cookies.get(COOKIE)
    if not settings.admin_id or not await _session_ok(token):
        return _not_found()
    # Begona sayt seans cookie'si bilan oddiy so'rov yubora olmasin: JSON turi brauzerda alohida ruxsat (CORS) talab
    # qiladi, uni bermaymiz. Panelning o'zi doim JSON yuboradi.
    if request.method not in ("GET", "HEAD") and request.content_type != "application/json":
        return web.json_response({"error": "So'rov turi noto'g'ri"}, status=415, headers=SEC_HEADERS)
    try:
        resp = await handler(request)
    except web.HTTPException:
        raise
    except DBError as e:
        resp = web.json_response({"error": f"Baza xatosi: {e}"}, status=502)
    except (ValueError, KeyError) as e:
        resp = web.json_response({"error": str(e)}, status=400)
    resp.headers.update(SEC_HEADERS)
    return resp


# ── Jadvallar tavsifi ─────────────────────────────────────────────────────
# turlar: ro | key (faqat qo'shishda) | text | long | int | float | money | bool | date | sel:a,b
def C(name, label, kind="text", w=None):
    return {"name": name, "label": label, "kind": kind, "w": w}


TABLES: dict[str, dict] = {
    "staff": {"label": "🛡 Xodimlar", "pk": ["id"], "order": "joined_at.asc", "add": True, "del": True,
              "search": ["first_name", "last_name", "username", "phone"], "after": "staff",
              "cols": [C("id", "Telegram ID", "key"), C("first_name", "Ism"), C("last_name", "Familiya"),
                       C("username", "Username"), C("phone", "Telefon"), C("birthday", "Tug'ilgan sana", "date"),
                       C("status", "Holati", "sel:Faol,Chiqib ketdi"), C("joined_at", "Qo'shilgan", "ro")]},
    # O'qish panel_users ko'rinishidan (T/r, har bot holati), yozish/o'chirish bot_users jadvaliga.
    "bot_users": {"label": "👥 Foydalanuvchilar", "pk": ["id"], "order": "created_at.desc", "add": False, "del": True,
                  "search": ["first_name", "last_name", "username", "phone"], "src": "panel_users",
                  "filter": {"col": "status", "label": "Holati", "opts": ["Faol", "Bloklagan", "Qisman"]},
                  "cols": [C("tr", "T/r", "ro", 50), C("id", "Telegram ID", "ro"), C("first_name", "Ism"),
                           C("last_name", "Familiya"), C("username", "Username"), C("phone", "Telefon"),
                           C("status", "Holati", "ro"), C("bots", "Botlar bo'yicha", "ro"),
                           C("created_at", "Qo'shilgan", "ro"), C("last_seen", "Oxirgi faollik", "ro")]},
    "products": {"label": "💳 Kredit turlari", "pk": ["key"], "order": "sort.asc,title.asc", "add": True, "del": True,
                 "search": ["title", "key"], "after": "content", "touch": True,
                 "cols": [C("key", "Kalit (lotin, masalan: ipoteka)", "key"), C("sort", "Tartib", "int"), C("emoji", "Emoji", w=60),
                          C("title", "Nomi"), C("heading", "Sarlavha"), C("audience", "Kimlar uchun", "long"),
                          C("rate", "Foiz %", "float"), C("min_amount", "Min summa", "money"),
                          C("max_amount", "Max summa", "money"), C("min_months", "Min oy", "int"),
                          C("max_months", "Max oy", "int"), C("grace_days", "Foizsiz kun", "int"),
                          C("car_year", "Avto yili", "bool"), C("new_car_rate", "Yangi avto %", "float"),
                          C("conditions", "Shartlar", "long"), C("documents", "Hujjatlar", "long"),
                          C("media_key", "Rasm kaliti"), C("active", "Faol", "bool")]},
    "branches": {"label": "🏢 Filiallar", "pk": ["id"], "order": "region.asc,sort.asc,name.asc", "add": True,
                 "del": True, "search": ["name", "region", "district", "manager", "address"], "after": "content",
                 "cols": [C("id", "№", "ro", 50), C("region", "Viloyat"), C("district", "Tuman/shahar"),
                          C("name", "Filial"), C("address", "Manzil", "long"), C("manager", "Boshqaruvchi"),
                          C("manager_phone", "Shaxsiy tel."), C("office_phone", "Filial tel."),
                          C("reception", "Qabulxona"), C("credit_dept", "Kredit bo'limi"),
                          C("collection_dept", "Unduruv"), C("accounting", "Buxgalteriya"),
                          C("internal_number", "Ichki nomer"), C("responsible", "Mas'ul"),
                          C("map_url", "Xarita havolasi"), C("lat", "Lat", "float"), C("lng", "Lng", "float"),
                          C("sort", "Tartib", "int"), C("active", "Faol", "bool")]},
    "tg_groups": {"label": "👥 Guruhlar", "pk": ["chat_id", "bot"], "order": "title.asc", "add": False, "del": True,
                  "search": ["title"], "after": "groups",
                  "cols": [C("title", "Guruh", "ro"), C("chat_id", "Chat ID", "ro"), C("bot", "Bot", "ro"),
                           C("status", "Holati", "ro"),
                           C("link_mode", "Havola", "sel:jim_ochirish,ogohlantirib_ochirish,ruxsat"),
                           C("checked_at", "Tekshirilgan", "ro")]},
    "sub_channels": {"label": "📡 Majburiy obuna", "pk": ["channel"], "order": "added_at.asc", "add": True,
                     "del": True, "search": ["channel"], "after": "channels",
                     "cols": [C("channel", "Kanal (@kanal yoki -100…)", "key"), C("turi", "Turi", "ro"),
                              C("added_at", "Qo'shilgan", "ro")]},
    "media": {"label": "🖼 Media", "pk": ["id"], "order": "key.asc,id.desc", "add": False, "del": True,
              "search": ["key", "caption"],
              "cols": [C("id", "№", "ro", 50), C("key", "Kalit"), C("kind", "Turi", "ro"),
                       C("message_id", "Post", "ro"), C("caption", "Izoh", "long"), C("active", "Faol", "bool"),
                       C("created_at", "Qo'shilgan", "ro")]},
    # O'qish panel_quota ko'rinishidan (barcha foydalanuvchilar), yozish calc_quota jadvaliga.
    "calc_quota": {"label": "🧮 Kalkulyator limiti", "pk": ["user_id"], "src": "panel_quota", "add": False, "del": False,
                   "order": "inv_count.desc,inv_wait.desc,used.desc,updated_at.desc.nullslast,created_at.desc,user_id.asc",
                   "search": ["name", "username", "phone", "inviter_name"],
                   "filter": {"col": "inv_state", "label": "Takliflari", "opts": ["Bor", "Yo'q"]},
                   "cols": [C("user_id", "Telegram ID", "ro"), C("name", "Ism familiya", "ro"),
                            C("username", "Username", "ro"), C("phone", "Telefon", "ro"), C("role", "Toifa", "ro"),
                            C("status", "Holati", "ro"), C("limit", "Limit (jami)", "ro"), C("used", "Ishlatgan", "int"),
                            C("left", "Qolgan", "ro"), C("bonus", "Qo'shimcha (admin)", "int"),
                            C("inviter_id", "Kim taklif qilgan", "ro", 150),
                            C("inv_count", "Takliflar soni", "ro"), C("invited", "Kimlarni taklif qilgan", "ro", 190),
                            C("parts", "Limit tarkibi", "ro", 200),
                            C("updated_at", "Oxirgi hisoblash", "ro"), C("created_at", "Botga qo'shilgan", "ro")]},
    "referrals": {"label": "🤝 Takliflar", "pk": ["invited_id"], "order": "created_at.desc", "add": False,
                  "del": True, "search": [],
                  "cols": [C("inviter_id", "Taklif qilgan", "ro"), C("invited_id", "Taklif qilingan", "ro"),
                           C("bot", "Bot", "ro"), C("confirmed", "Tasdiqlangan", "bool"),
                           C("created_at", "Sana", "ro")]},
    "vacancies": {"label": "📋 Vakansiyalar", "pk": ["id"], "order": "id.desc", "add": True, "del": True,
                  "search": ["text"], "cols": [C("id", "№", "ro", 50), C("text", "Matn", "long"),
                                               C("created_at", "Qo'shilgan", "ro")]},
}


def _coerce(kind: str, v):
    if v is None or (isinstance(v, str) and not v.strip() and kind != "text" and kind != "long"):
        return None
    if kind in ("int", "money"):
        s = str(v).lower().replace(" ", "").replace(",", ".")
        mult = 1_000_000 if "mln" in s else 1
        return int(float(s.replace("mln", "").replace("so'm", "")) * mult)
    if kind == "float":
        return float(str(v).replace(",", ".").replace(" ", ""))
    if kind == "bool":
        return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "ha", "on")
    if kind == "date":
        s = str(v).strip()
        for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
            try:
                return datetime.strptime(s, fmt).date().isoformat()
            except ValueError:
                pass
        raise ValueError(f"Sana noto'g'ri: {s} (masalan 25.03.1990)")
    if kind == "key":
        s = str(v).strip()
        if not s:
            raise ValueError("Kalit bo'sh bo'lmasin")
        return int(s) if s.lstrip("-").isdigit() and not s.startswith("@") else s
    if kind.startswith("sel:"):
        if v not in kind[4:].split(","):
            raise ValueError(f"Ruxsat etilmagan qiymat: {v}")
        return v
    return str(v)


def _clean(t: dict, values: dict, creating: bool = False) -> dict:
    cols = {c["name"]: c for c in t["cols"]}
    out = {}
    for k, v in values.items():
        c = cols.get(k)
        if not c or c["kind"] == "ro" or (c["kind"] == "key" and not creating):
            continue
        out[k] = _coerce(c["kind"], v)
        if c["kind"] == "key" and not k.endswith("id"):
            out[k] = str(out[k])                    # matnli kalit (masalan kanal -100...)
    if t.get("touch"):
        out["updated_at"] = datetime.now(TZ).isoformat()
    return out


def _pk_filters(t: dict, rid: str) -> dict:
    parts = rid.split("|")
    if len(parts) != len(t["pk"]):
        raise ValueError("Qator identifikatori noto'g'ri")
    return {k: f"eq.{v}" for k, v in zip(t["pk"], parts)}


async def _after(t: dict) -> None:
    what = t.get("after")
    if what == "content":
        content.invalidate()
    elif what == "staff":
        await staff_ids(force=True)
    elif what == "groups":
        from handlers import groups
        groups._mode_cache.clear()
    elif what == "channels":
        from handlers import subscription
        await subscription.extra_channels(force=True)
        subscription._ok_until.clear()


def _table(request: web.Request) -> dict:
    t = TABLES.get(request.match_info["t"])
    if not t:
        raise web.HTTPNotFound()
    return t


# ── API ───────────────────────────────────────────────────────────────────
async def api_meta(request: web.Request) -> web.Response:
    return web.json_response({
        "tables": {k: {kk: v.get(kk) for kk in ("label", "pk", "add", "del", "cols", "filter")}
                   for k, v in TABLES.items()},
        "settings": [{"key": k, "label": lbl, "kind": kind} for k, (lbl, _, kind) in content.SETTINGS.items()],
        "media_channel": settings.media_channel_id})


async def api_rows(request: web.Request) -> web.Response:
    t = _table(request)
    q = request.query.get("q", "").strip().replace(",", " ").replace("(", " ").replace(")", " ")
    filters = {}
    if q:
        ors = [f"{c}.ilike.*{q}*" for c in t["search"]]
        if q.lstrip("-").isdigit():
            ors += [f"{c['name']}.eq.{q}" for c in t["cols"] if c["name"].endswith("id")]
        if ors:
            filters["or"] = f"({','.join(ors)})"
    f, fv = t.get("filter"), request.query.get("f", "")
    if f and fv:
        if fv not in f["opts"]:
            raise ValueError("Noto'g'ri filtr")
        filters[f["col"]] = f"eq.{fv}"
    src = t.get("src", request.match_info["t"])
    rows = await db.select(src, order=t["order"], limit=min(int(request.query.get("limit", 200)), 1000),
                           offset=request.query.get("offset", "0"), **filters)
    total = await db.count(src, **filters)
    if src == "panel_quota":
        rows = await referral.quota_rows(rows)
    if src == "sub_channels":
        # Doimiy kanal bazada emas, sozlamada (PERMANENT_CHANNEL) — ro'yxat boshida, o'chirib bo'lmaydi
        perm = settings.permanent_channel
        dup = [r for r in rows if r["channel"] == perm]
        rows = [{**r, "turi": "Qo'shimcha"} for r in rows if r not in dup]
        total -= len(dup)
        if perm and q.lower() in perm.lower():
            rows.insert(0, {"channel": perm, "turi": "Doimiy", "added_at": None, "_lock": True})
            total += 1
    return web.json_response({"rows": rows, "total": total})


async def api_update(request: web.Request) -> web.Response:
    t = _table(request)
    values = _clean(t, await request.json())
    if not values:
        raise ValueError("O'zgarish yo'q")
    if request.match_info["t"] == "calc_quota":         # hali /kredit ochmagan odamda qator yo'q — yaratiladi
        values = {k: v or 0 for k, v in values.items()}
        if values.get("used", 0) < 0:
            raise ValueError("Ishlatgan soni 0 dan kichik bo'lmasin")
        rows = await db.upsert("calc_quota", {"user_id": int(request.match_info["id"]), **values},
                               on_conflict="user_id", returning=True)
        return web.json_response({"row": rows[0] if rows else None})
    keys = _pk_filters(t, request.match_info["id"])
    rows = await db.update(request.match_info["t"], values, returning=True, **keys)
    if request.match_info["t"] == "tg_groups":          # havola rejimi guruhniki: ikkala bot qatorida bir xil bo'lsin
        await db.update("tg_groups", values, chat_id=keys["chat_id"])
    await _after(t)
    return web.json_response({"row": rows[0] if rows else None})


async def api_create(request: web.Request) -> web.Response:
    t = _table(request)
    if not t["add"]:
        raise web.HTTPForbidden()
    values = {k: v for k, v in _clean(t, await request.json(), creating=True).items() if v not in (None, "")}
    if request.match_info["t"] == "sub_channels":
        from handlers import subscription
        values["channel"] = subscription.normalize(values.get("channel", ""))     # t.me/kanal -> @kanal
        if not values["channel"]:
            raise ValueError("Kanal noto'g'ri. Masalan: @kanal, t.me/kanal yoki -100…")
        if values["channel"] == settings.permanent_channel:
            raise ValueError("Bu kanal doimiy — allaqachon majburiy obunada")
    rows = await db.insert(request.match_info["t"], values, returning=True)
    await _after(t)
    return web.json_response({"row": rows[0] if rows else None})


async def api_delete(request: web.Request) -> web.Response:
    t = _table(request)
    if not t["del"]:
        raise web.HTTPForbidden()
    await db.delete(request.match_info["t"], **_pk_filters(t, request.match_info["id"]))
    await _after(t)
    return web.json_response({"ok": True})


async def api_settings(request: web.Request) -> web.Response:
    if request.method == "PUT":
        body = await request.json()
        if body.get("key") not in content.SETTINGS:
            raise ValueError("Noma'lum sozlama")
        if content.SETTINGS[body["key"]][2] == "int" and body.get("value") is not None:
            if not str(body["value"]).strip().isdigit():
                raise ValueError("Butun son kiriting")
            body["value"] = str(int(str(body["value"]).strip()))
        await content.set_value(body["key"], body.get("value"))
    return web.json_response({"values": await content.get_all()})


async def api_dashboard(request: web.Request) -> web.Response:
    from handlers import reklama
    today = datetime.now(TZ).date()
    since = (datetime.now(TZ) - timedelta(days=1)).isoformat()
    week = (datetime.now(TZ) - timedelta(days=7)).isoformat()
    # so'rovlar parallel: ketma-ket bo'lsa bosh sahifa ~5 soniya yuklanardi
    bots, ads, total, phone, day, wk, groups = await asyncio.gather(
        db.select_all("bot_user_bots", select="bot,status"), reklama.today_rows(),
        db.count("bot_users"), db.count("bot_users", phone="not.is.null"),
        db.count("bot_users", created_at=f"gte.{since}"), db.count("bot_users", created_at=f"gte.{week}"),
        db.count("tg_groups", status="eq.Faol"))
    per_bot: dict[str, dict[str, int]] = {}
    for b in bots:
        per_bot.setdefault(b["bot"], {"Faol": 0, "Bloklagan": 0})[b["status"]] += 1
    return web.json_response({
        "now": datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"),
        "users": {"total": total, "phone": phone, "day": day, "week": wk},
        "bots": per_bot,
        "staff": len(ads),
        "groups": groups,
        "ads_today": [{"id": r["id"], "name": r["name"], "count": r["count"], "goal": r["goal"]} for r in ads],
        "ads_total_today": sum(r["count"] for r in ads),
        "date": today.strftime("%d.%m.%Y")})


async def api_ads(request: web.Request) -> web.Response:
    """Sheets'dagidek jadval: xodim ma'lumotlari × oylar jami × tanlangan oy kunlari.
    PUT {staff_id, day, count} — kunni, {staff_id, month, total} — o'tgan oy jamisini to'g'rilash."""
    from handlers import reklama
    if request.method == "PUT":
        body = await request.json()
        staff_id = int(body["staff_id"])
        n = int(body.get("count", body.get("total", 0)) or 0)
        if n < 0 or n > 100_000:
            raise ValueError("Son 0 dan kichik bo'lmasin")
        if body.get("month"):
            await reklama.set_month_total(staff_id, str(body["month"])[:7], n)
        else:
            if n > 500:
                raise ValueError("Kunlik son 0..500 oralig'ida bo'lsin")
            await reklama.set_day(staff_id, date.fromisoformat(body["day"]), n)
        return web.json_response({"ok": True})
    return web.json_response(await reklama.sheet_grid(request.query.get("month") or None))


async def api_contest(request: web.Request) -> web.Response:
    """Haftalik tanlov natijalari (faqat ko'rish: ballar o'zgarmaydi)."""
    from handlers import tanlov
    return web.json_response(await tanlov.panel_data())


async def api_logout(request: web.Request) -> web.Response:
    """"Chiqish": shu brauzerdagi seans cookie'sini o'chiradi."""
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE, path="/panel")
    return resp


def public_url() -> str:
    """Servisning tashqi manzili: PUBLIC_URL, Render yoki Koyeb o'zgaruvchilaridan."""
    url = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or ""
    if not url and os.getenv("KOYEB_PUBLIC_DOMAIN"):
        url = "https://" + os.getenv("KOYEB_PUBLIC_DOMAIN", "")
    return url.rstrip("/")


def setup(app: web.Application) -> None:
    """keep_alive.py chaqiradi: panel marshrutlarini ulaydi."""
    app.middlewares.append(guard)
    app.router.add_get("/panel", page)
    app.router.add_get("/panel/api/meta", api_meta)
    app.router.add_post("/panel/api/logout", api_logout)
    app.router.add_get("/panel/api/dashboard", api_dashboard)
    app.router.add_route("*", "/panel/api/ads", api_ads)
    app.router.add_get("/panel/api/contest", api_contest)
    app.router.add_route("*", "/panel/api/settings", api_settings)
    app.router.add_get("/panel/api/rows/{t}", api_rows)
    app.router.add_post("/panel/api/rows/{t}", api_create)
    app.router.add_patch("/panel/api/rows/{t}/{id}", api_update)
    app.router.add_delete("/panel/api/rows/{t}/{id}", api_delete)
