"""Kompyuter dasturlari uchun API: /app/v1/... (nazorat qoidalari core/apps.py da).

  check    — dastur ochilganda va har 5 daqiqada: ro'yxatga olish, botga ulash havolasi, imzolangan ruxsat va qoidalar
  request  — "Promo kod olish" tugmasi: bosh adminga kim va qaysi IP dan so'rayotgani boradi;  promo — kodni kiritish
  guide    — xodimlar qo'llanmasi: faqat bosh admin ruxsat bergan kompyuterga
  file     — dasturning yangi yoki so'ralgan (?v=1.1.0) versiyasi (.exe); SHA-256 i imzolangan ruxsat ichida boradi
  admin/*  — parol bilan qoidalarni o'zgartirish va shu kompyuter muddatini kunlab cho'zish (faqat shu kompyuterda)
Baza kaliti dasturda yo'q: hamma narsa shu server orqali.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import time
from functools import wraps

from aiohttp import web

from core import apps, content
from core.db import DBError
from web.panel import _decode, _sign, epoch

logger = logging.getLogger(__name__)
ADMIN_TTL = 15 * 60                 # qoidalarni o'zgartirish
EXTEND_TTL = 12 * 3600              # muddatni cho'zish: internet uzilsa, ulanganda yoziladi
FIELDS = {"pc": 60, "win_user": 60, "branch": 60, "os": 80, "version": 20}
_hits: dict[tuple, list[float]] = {}


def limited(kind: str, who: str, n: int, per: int = 3600) -> bool:
    """Shu soatda n martadan oshdimi (xotirada, har server o'zicha)."""
    t, key = time.monotonic(), (kind, who)
    if len(_hits) > 5000:
        for k in [k for k, v in _hits.items() if not v or v[-1] < t - 3600]:
            _hits.pop(k)
    rows = [x for x in _hits.get(key, []) if x > t - per]
    _hits[key] = rows
    if len(rows) >= n:
        return True
    rows.append(t)
    return False


def client_ip(request: web.Request) -> str:
    """Render/Koyeb proksi orqasida: haqiqiy manzil sarlavhada keladi."""
    for raw in (request.headers.get("CF-Connecting-IP"), (request.headers.get("X-Forwarded-For") or "").split(",")[0], request.remote):
        try:
            return str(ipaddress.ip_address((raw or "").strip()))
        except ValueError:
            continue
    return ""


async def tell(title: str, a: dict, d: dict, ask: bool = False) -> None:
    from handlers import apps as bot_side
    try:
        await bot_side.notify(title, a, d, ask=ask)
    except Exception:  # noqa: BLE001 — xabar ketmasa ham dastur ishlayveradi
        logger.exception("Dastur haqida xabar yuborilmadi")


def api(fn):
    @wraps(fn)
    async def inner(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            if not isinstance(body, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(body.get("hw", ""))):
                raise ValueError("So'rov noto'g'ri")
            a = await apps.app(re.sub(r"[^a-z0-9_-]", "", str(body.get("app", "")))[:40])
            if not a:
                return web.json_response({"error": "Dastur ro'yxatda yo'q"}, status=404)
            return web.json_response(await fn(request, a, body), headers={"Cache-Control": "no-store"})
        except PermissionError as e:
            return web.json_response({"error": str(e)}, status=403)
        except ValueError as e:                                     # noto'g'ri JSON ham shu yerga tushadi
            text = "So'rov noto'g'ri" if type(e) is not ValueError else str(e)
            return web.json_response({"error": text}, status=400)
        except DBError as e:
            logger.error("Dastur so'rovi: %s", e)
            return web.json_response({"error": "Server hozir javob bera olmadi. Birozdan keyin urinib ko'ring"}, status=503)
    return inner


async def known(a: dict, body: dict) -> dict:
    d = await apps.find(a["key"], body["hw"])
    if not d:
        raise ValueError("Kompyuter ro'yxatda yo'q. Dasturni qayta oching")
    return d


@api
async def check(request: web.Request, a: dict, body: dict) -> dict:
    ip = client_ip(request)
    if limited("check", body["hw"], 600):
        raise PermissionError("So'rovlar juda ko'p. Birozdan keyin urinib ko'ring")
    info = {k: re.sub(r"\s+", " ", str(body.get(k) or "")).strip()[:n] for k, n in FIELDS.items()}
    if not await apps.find(a["key"], body["hw"]) and (limited("new", ip, 20) or limited("new", "*", 60)):
        raise PermissionError("Yangi kompyuterlar juda ko'p qo'shildi. Birozdan keyin urinib ko'ring")
    d = await apps.seen(a, body["hw"], info, ip)
    return await apps.license_for(a, d, str(body.get("nonce", ""))[:64])


@api
async def promo(request: web.Request, a: dict, body: dict) -> dict:
    d = await known(a, body)
    if limited("promo", body["hw"], 10) or limited("promo", "*", 200):
        raise PermissionError("Urinishlar juda ko'p. Bir soatdan keyin urinib ko'ring")
    d = await apps.use_promo(d, body.get("code", ""))
    await tell("🎟 Promo kod ishlatildi", a, d)
    return await apps.license_for(a, d, str(body.get("nonce", ""))[:64])


@api
async def ask(request: web.Request, a: dict, body: dict) -> dict:
    d = await known(a, body)
    if not d["user_id"]:
        raise ValueError("Avval Telegram bot orqali ro'yxatdan o'ting")
    if d["blocked"]:
        raise PermissionError("Bu kompyuter bloklangan. Dastur egasiga murojaat qiling")
    if limited("ask", body["hw"], 1, 300):
        raise PermissionError("So'rov yuborilgan. Javobni kuting")
    d = await apps.act(d["id"], "wait")
    await tell("🎟 Promo kod so'rayapti", a, d, ask=True)
    return await apps.license_for(a, d, str(body.get("nonce", ""))[:64])


@api
async def branches(request: web.Request, a: dict, body: dict) -> dict:
    return {"rows": sorted({b["name"] for b in await content.branches() if b.get("name")})}


@api
async def guide(request: web.Request, a: dict, body: dict) -> dict:
    d = await known(a, body)
    if apps.state(d) not in ("full", "trial") or not (await apps.extras(d))[1]:
        raise PermissionError("Qo'llanmani ko'rish uchun bosh admin ruxsati kerak")
    if limited("guide", body["hw"], 60):
        raise PermissionError("So'rovlar juda ko'p. Birozdan keyin urinib ko'ring")
    return {"rows": await apps.guide(d)}


async def file(request: web.Request) -> web.StreamResponse:
    want = request.query.get("v")
    r = next((x for x in await asyncio.to_thread(apps.releases, request.match_info["app"]) if not want or x["version"] == want), None)
    if not r:
        raise web.HTTPNotFound()
    if limited("file", client_ip(request), 60):
        raise web.HTTPTooManyRequests()
    return web.FileResponse(r["path"], headers={"Cache-Control": "no-cache", "Content-Type": "application/octet-stream",
                                               "Content-Disposition": f'attachment; filename="{r["path"].name}"'})


# ── Parol bilan o'zgartirish ──────────────────────────────────────────────
async def _admin(a: dict, body: dict, ttl: int = ADMIN_TTL) -> dict:
    d, t = await known(a, body), _decode(str(body.get("token", "")))
    if (not t or t.get("k") != "app" or t.get("d") != d["id"] or not time.time() - ttl < t.get("at", 0) <= time.time() + 60 or t.get("e") != await epoch()
            or apps.state(d) in ("blocked", "link")):
        raise PermissionError("Kirish muddati tugadi. Parolni qayta kiriting")
    return d


@api
async def admin_login(request: web.Request, a: dict, body: dict) -> dict:
    d = await known(a, body)
    if apps.state(d) in ("blocked", "link"):                    # muddati tugaganda kirish mumkin: shu yerda cho'ziladi
        raise PermissionError("Bu kompyuter bloklangan yoki ro'yxatdan o'tmagan")
    if limited("login", "*", 60):
        raise PermissionError("Urinishlar juda ko'p. Birozdan keyin urinib ko'ring")
    ok, shut = await apps.check_password(d, str(body.get("password", ""))[:200])
    if shut:
        await tell(f"⛔️ Parol {apps.FAILS} marta xato kiritildi, {apps.LOCK_MIN} daqiqaga yopildi", a, d)
    if not ok:
        raise PermissionError("Parol noto'g'ri")
    token = _sign({"k": "app", "d": d["id"], "at": int(time.time()), "exp": int(time.time()) + EXTEND_TTL, "e": await epoch()})
    return {"token": token, "rules": await apps.rules_for((await apps.extras(d))[0])}


@api
async def admin_save(request: web.Request, a: dict, body: dict) -> dict:
    d = await _admin(a, body)
    if body.get("reset") is True:                               # shu kompyuterda umumiy qoidalarga qaytish
        await apps.set_local(d["id"], {})
        return await apps.license_for(a, d, str(body.get("nonce", ""))[:64])
    if not isinstance(body.get("rules"), dict):
        raise ValueError("Qoidalar to'liq emas")
    if limited("save", body["hw"], 20):
        raise PermissionError("O'zgartirishlar juda ko'p. Bir soatdan keyin urinib ko'ring")
    i, changes, own, local = await apps.propose_rules(d, body["rules"])
    if i:
        from handlers import apps as bot_side
        try:
            await bot_side.notify_rules(i, "done" if own else "wait", changes, a, d)
        except Exception:  # noqa: BLE001 — bosh adminniki xabarsiz ham kuchda; boshqasiniki u bilmasdan o'zgarmasin
            logger.exception("Qoidalar o'zgarishi haqida xabar yuborilmadi")
            if not own:
                raise PermissionError("Bosh adminga xabar yuborib bo'lmadi, qoidalar o'zgarmadi. Birozdan keyin urinib ko'ring") from None
    await apps.set_local(d["id"], local)                        # tasdiqlanguncha (yoki rad etilsa) faqat shu kompyuterda
    return await apps.license_for(a, d, str(body.get("nonce", ""))[:64])


@api
async def admin_extend(request: web.Request, a: dict, body: dict) -> dict:
    """was — dastur ko'rib turgan muddat: javob yo'lda yo'qolib so'rov takrorlansa, ikki marta qo'shilmaydi."""
    d, days = await _admin(a, body, EXTEND_TTL), body.get("days")
    if isinstance(days, bool) or not isinstance(days, int):
        raise ValueError("Kunlar sonini butun son bilan yozing")
    if d["permanent"]:
        raise ValueError("Bu kompyuterda doimiy ruxsat bor, cho'zish shart emas")
    if body.get("was") == apps.until_of(d):
        d = await apps.act(d["id"], "days", days)
        await tell(f"⏳ Muddat dasturning o'zidan parol bilan {days} kunga cho'zildi", a, d)
    return await apps.license_for(a, d, str(body.get("nonce", ""))[:64])


# ── Bosh admin paneli (/panel, himoyasi panel.guard da) ───────────────────
async def panel_apps(request: web.Request) -> web.Response:
    if request.method == "POST":
        b = await request.json()
        days = int(b["days"]) if b.get("days") else None
        if b.get("code"):
            await apps.promo_act(str(b["code"]), str(b.get("action")), days or apps.STANDARD)
            return web.json_response(await apps.overview())
        if b.get("action") == "promo":
            if b.get("id"):                             # aynan shu kompyuterga: kod dasturning o'zida chiqadi
                d = await apps.device(int(b["id"]))
                if not d:
                    raise ValueError("Kompyuter topilmadi")
                return web.json_response({"code": await apps.make_promo(d["app_key"], days, d["id"])})
            return web.json_response({"code": await apps.make_promo(str(b["app"]), days)})
        if b.get("action") in ("guide_on", "guide_off"):
            await apps.set_guide(int(b["id"]), b["action"] == "guide_on")
        else:
            await apps.act(int(b["id"]), str(b.get("action")), days)
    return web.json_response(await apps.overview())


def setup(app: web.Application) -> None:
    """keep_alive.py chaqiradi."""
    for name, handler in (("check", check), ("promo", promo), ("request", ask), ("branches", branches), ("guide", guide),
                          ("admin/login", admin_login), ("admin/save", admin_save), ("admin/extend", admin_extend)):
        app.router.add_post(f"/app/v1/{name}", handler)
    app.router.add_get("/app/v1/file/{app:[a-z0-9_-]{1,40}}", file)
    app.router.add_get("/panel/api/apps", panel_apps)
    app.router.add_post("/panel/api/apps", panel_apps)
