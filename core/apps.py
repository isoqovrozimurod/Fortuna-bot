"""Kompyuter dasturlari nazorati: qaysi dastur qaysi kompyuterda, ruxsat muddati, bloklash, promo kod.

Tartib: dastur ochiladi -> Telegram bot orqali ro'yxatdan o'tadi (telefon tasdiqlanadi) -> sinov muddati -> promo kod
so'raydi -> bosh admin tasdiqlaydi -> kod dasturning o'ziga boradi. Bitta akkaunt bir necha kompyuterda ishlaydi.
Yangi dastur qo'shish: apps jadvaliga bitta qator (key, title) — qolgani umumiy.
Server javobi RSA bilan imzolanadi: dasturda faqat ochiq kalit bor, ruxsatni o'zicha yasab bo'lmaydi.
Yopiq kalit va parolning SHA-256 kodi faqat bazada (bot_kv: apps_key, apps_admin) — repo ochiq, bu yerga yozilmasin.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from . import content, runtime, scoring_rules
from .auth import is_staff
from .config import TZ
from .db import DBError, db

logger = logging.getLogger(__name__)
DAYS = (7, 10, 15, 30)
STANDARD = 30                                        # promo kod standart muddati, kun
MAX_DAYS = 3650                                      # parol bilan kunlab cho'zishda eng ko'pi
PROMO_LIFE = 30                                      # ishlatilmagan promo kod necha kun yaroqli
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"         # adashtiradigan 0/O, 1/I/L yo'q
FAILS, LOCK_MIN = 5, 15                              # xato parol: 5 marta -> 15 daqiqa yopiladi
LINK_MIN = 15                                        # botga ulash havolasi necha daqiqa yaroqli
LINK_PREFIX = "app_"
STATES = {"link": "🔗 Ro'yxatdan o'tmagan", "full": "✅ Doimiy ruxsat", "trial": "⏳ Muddatli", "expired": "⌛ Muddati tugagan", "blocked": "🚫 Bloklangan"}
KEY_BITS = 3072
RELEASES = Path(__file__).resolve().parent.parent / "assets" / "apps"      # yangi versiya: shu yerga <dastur>-1.2.0.exe qo'yiladi
_key: dict = {}


def now() -> datetime:
    return datetime.now(timezone.utc)


def when(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


def local(v: str | None) -> str:
    return f"{when(v).astimezone(TZ):%d.%m.%Y %H:%M}" if v else ""


def state(d: dict) -> str:
    if d["blocked"]:
        return "blocked"
    if not d["user_id"]:
        return "link"
    if d["permanent"]:
        return "full"
    until = when(d["expires_at"])
    return "trial" if until and until > now() else "expired"


def label(d: dict) -> str:
    st = state(d)
    return "✋ Ruxsat berilmagan" if st == "expired" and not d["expires_at"] else STATES[st]


# ── Imzo (RSA PKCS#1 v1.5, SHA-256) ───────────────────────────────────────
_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def rsa_sign(data: bytes, n: int, d: int) -> bytes:
    size = (n.bit_length() + 7) // 8
    tail = _PREFIX + hashlib.sha256(data).digest()
    block = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail
    return pow(int.from_bytes(block, "big"), d, n).to_bytes(size, "big")


async def load_key() -> bool:
    if not _key and (rows := await db.select("bot_kv", select="value", key="eq.apps_key")):
        _key.update(n=int(rows[0]["value"]["n"], 16), d=int(rows[0]["value"]["d"], 16))
    return bool(_key)


async def ensure_key() -> None:
    """Kalit bazada yo'q bo'lsa, server uni bir marta o'zi yaratadi: yopiq qismi hech qayerda ko'rsatilmaydi.
    Ochiq qismi (n) dasturga yoziladi (scoring/dastur/Kalit.cs). Kalit almashsa, hamma .exe qayta yig'iladi."""
    if await load_key():
        return
    import rsa
    _, k = await asyncio.to_thread(rsa.newkeys, KEY_BITS)
    await db.upsert("bot_kv", {"key": "apps_key", "value": {"n": f"{k.n:x}", "d": f"{k.d:x}"}}, on_conflict="key", ignore=True)
    await load_key()                                 # boshqa server oldinroq yozgan bo'lsa, o'shaniki olinadi
    logger.info("Dasturlar uchun imzo kaliti yaratildi")


async def signed(payload: dict) -> dict:
    if not await load_key():
        raise DBError("Dasturlar kaliti bazada yo'q (apps_key)")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return {"data": base64.b64encode(data).decode(), "sig": base64.b64encode(rsa_sign(data, _key["n"], _key["d"])).decode()}


# ── Dasturning versiyalari ────────────────────────────────────────────────
@lru_cache
def releases(key: str) -> list[dict]:
    """Serverdagi .exe lar, yangisi birinchi: versiyasi, SHA-256 i va fayl yo'li. Kodlar imzolangan javobda boradi,
    dastur yuklangan faylni shu bilan tekshiradi. Eskisi ham tursin: xodim oldingi versiyaga qaytishi mumkin."""
    found = [(tuple(map(int, m[1].split("."))), p) for p in RELEASES.glob(f"{key}-*.exe")
             if (m := re.fullmatch(re.escape(key) + r"-(\d+\.\d+\.\d+)\.exe", p.name))]
    return [{"version": ".".join(map(str, ver)), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "path": path}
            for ver, path in sorted(found, reverse=True)[:5]]


# ── Kompyuterlar ──────────────────────────────────────────────────────────
async def app(key: str) -> dict | None:
    rows = await db.select("apps", key=f"eq.{key}")
    return rows[0] if rows else None


async def find(app_key: str, hw: str) -> dict | None:
    rows = await db.select("app_devices", app_key=f"eq.{app_key}", hw=f"eq.{hw}")
    return rows[0] if rows else None


async def device(did: int) -> dict | None:
    rows = await db.select("app_devices", id=f"eq.{int(did)}")
    return rows[0] if rows else None


async def seen(a: dict, hw: str, info: dict, ip: str) -> dict:
    """Kompyuter murojaat qildi: ro'yxatga oladi yoki yangilaydi. Sinov muddati bot orqali ulangandan boshlanadi."""
    stamp = now().isoformat()
    info = {k: v for k, v in info.items() if v}                 # bo'sh kelgan maydon eskisini o'chirmasin
    d = await find(a["key"], hw)
    if d is None:
        rows = await db.upsert("app_devices", {"app_key": a["key"], "hw": hw, "ip": ip, **info, "last_seen": stamp}, on_conflict="app_key,hw", ignore=True, returning=True)
        d = rows[0] if rows else await find(a["key"], hw)
    else:
        d = (await db.update("app_devices", {**info, "ip": ip or d["ip"], "last_seen": stamp}, returning=True, id=f"eq.{d['id']}"))[0]
    if ip:
        await db.upsert("app_ips", {"device_id": d["id"], "ip": ip, "last_seen": stamp}, on_conflict="device_id,ip")
    return d


# ── Telegram orqali ro'yxatdan o'tish ─────────────────────────────────────
async def link_url(d: dict) -> str:
    """Botga ulash havolasi. Muddati o'tmagan bo'lsa, o'sha havola qaytadi (dastur qayta-qayta so'raydi)."""
    code, until = d["link_code"], when(d["link_until"])
    if not code or not until or until < now() + timedelta(minutes=2):
        code = secrets.token_urlsafe(16)
        await db.update("app_devices", {"link_code": code, "link_until": (now() + timedelta(minutes=LINK_MIN)).isoformat()}, id=f"eq.{d['id']}")
    return f"https://t.me/{runtime.bot_username}?start={LINK_PREFIX}{code}"


async def by_link(code: str) -> dict | None:
    rows = await db.select("app_devices", link_code=f"eq.{code}", link_until=f"gt.{now().isoformat()}") if code else []
    return rows[0] if rows and not rows[0]["user_id"] else None


async def link(code: str, user_id: int) -> dict | None:
    """Kompyuterni Telegram akkauntiga bog'laydi (havola bir martalik). Sinov muddati shu paytdan, faqat xodimlarga:
    begona odamda muddat ham, qoidalar ham bo'lmaydi, bosh admin tasdig'ini kutadi (ask = wait)."""
    d = await by_link(code)
    a = await app(d["app_key"]) if d else None
    if not a:
        return None
    v = {"user_id": user_id, "link_code": None, "link_until": None}
    if not d["expires_at"]:                                     # qayta ulanganda sinov yangidan berilmaydi
        v |= {"expires_at": (now() + timedelta(days=a["trial_days"])).isoformat()} if await is_staff(user_id) else {"ask": "wait"}
    rows = await db.update("app_devices", v, returning=True, link_code=f"eq.{code}", user_id="is.null")
    return rows[0] if rows else None


async def owner(d: dict) -> dict | None:
    """Kompyuterdan foydalanayotgan odam (bot_users qatori)."""
    rows = await db.select("bot_users", id=f"eq.{d['user_id']}") if d["user_id"] else []
    return rows[0] if rows else None


def full_name(u: dict | None) -> str:
    return " ".join(x for x in ((u or {}).get("first_name"), (u or {}).get("last_name")) if x) or ("Ismsiz" if u else "")


async def offer(d: dict) -> dict | None:
    """Shu kompyuter uchun tasdiqlangan, hali kiritilmagan kod: dasturning o'zida chiqadi."""
    rows = await db.select("app_promos", device_id=f"eq.{d['id']}", used_at="is.null", off="is.false",
                           expires_at=f"gt.{now().isoformat()}", order="created_at.desc", limit=1)
    return {"code": rows[0]["code"], "days": rows[0]["days"]} if rows else None


def until_of(d: dict) -> int | None:
    """Muddat oxiri (soniyada); doimiy ruxsatda yo'q."""
    return int(when(d["expires_at"]).timestamp()) if d["expires_at"] and not d["permanent"] else None


async def license_for(a: dict, d: dict, nonce: str) -> dict:
    """Dasturga beriladigan imzolangan ruxsat. Qoidalar faqat ruxsati borlarga beriladi."""
    st, t = state(d), int(time.time())
    out = {"v": 1, "app": a["key"], "hw": d["hw"], "nonce": nonce, "id": d["id"], "state": st, "now": t,
           "until": until_of(d), "offline": t + a["offline_days"] * 86400,
           "servers": a.get("servers") or [], "user": full_name(await owner(d)), "ask": d["ask"], "offer": await offer(d)}
    if rows := [{k: r[k] for k in ("version", "sha256")} for r in await asyncio.to_thread(releases, a["key"])]:
        out |= {"update": rows[0], "releases": rows}                # update: 1.1.0 faqat shuni biladi
    if st == "link":
        out["link"] = await link_url(d)
    if st in ("full", "trial") and a["key"] == "scoring":
        out["rules"] = await full_rules()
    return await signed(out)


async def full_rules() -> dict:
    """Scoring qoidalari foizlari bilan (faqat ruxsatli dasturga)."""
    prods = {p["key"]: p for p in await content.products(True)}
    return {**await scoring_rules.load(),
            "rates": {t: float(prods[t]["rate"]) if prods.get(t) and prods[t].get("rate") else None for t in scoring_rules.TYPES}}


async def save_rules(raw: dict) -> dict:
    """Parol bilan kirilgan oynadan: chegaralar bot_kv ga, foizlar kredit turlari jadvaliga."""
    try:
        rates = {t: float(raw["rates"][t]) for t in scoring_rules.TYPES}
    except (KeyError, TypeError, ValueError):
        raise ValueError("Foizlar to'liq emas") from None
    if any(not 0 < r < 200 for r in rates.values()):
        raise ValueError("Foiz 0 dan katta va 200 dan kichik bo'lsin")
    scoring_rules.clean(raw)                                    # avval hammasi tekshiriladi, keyin yoziladi
    old = (await full_rules())["rates"]
    for t, r in rates.items():
        if r != old[t]:
            await db.update("products", {"rate": r, "updated_at": now().isoformat()}, key=f"eq.{t}")
    await scoring_rules.save(raw)
    content.invalidate()
    return await full_rules()


# ── Amallar (Telegram tugmalari va panel) ─────────────────────────────────
async def act(did: int, action: str, days: int | None = None) -> dict:
    """full — doimiy; days — muddat qo'shish; block / open — bloklash va ochish; wait / no — promo so'rovi kutyapti / rad etildi."""
    d = await device(did)
    if not d:
        raise ValueError("Kompyuter topilmadi")
    if action == "full":
        v = {"permanent": True, "blocked": False, "ask": ""}
    elif action == "days":
        if not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
            raise ValueError(f"Kunlar soni 1 dan {MAX_DAYS} gacha bo'lsin")
        v = {"permanent": False, "blocked": False, "told": False, "ask": "", "expires_at": _extend(d, days)}
    elif action == "block":
        v = {"blocked": True, "ask": ""}
    elif action == "open":
        v = {"blocked": False}
    elif action in ("wait", "no"):
        v = {"ask": action}
    else:
        raise ValueError("Noma'lum amal")
    return (await db.update("app_devices", v, returning=True, id=f"eq.{d['id']}"))[0]


def _extend(d: dict, days: int) -> str:
    """Qolgan kunlar yo'qolmaydi: muddat tugamagan bo'lsa, ustiga qo'shiladi."""
    left = when(d["expires_at"])
    return (max(left, now()) if left and not d["permanent"] else now()).__add__(timedelta(days=days)).isoformat()


async def make_promo(app_key: str, days: int | None, did: int | None = None) -> str:
    """Bir martalik kod. days=None — doimiy ruxsat; did — faqat shu kompyuterga."""
    if days is not None and days not in DAYS:
        raise ValueError("Muddat noto'g'ri")
    if not await app(app_key):
        raise ValueError("Dastur topilmadi")
    code = "FB-" + "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3))
    await db.insert("app_promos", {"code": code, "app_key": app_key, "days": days, "device_id": did,
                                   "expires_at": (now() + timedelta(days=PROMO_LIFE)).isoformat()})
    if did:
        await db.update("app_devices", {"ask": ""}, id=f"eq.{did}")
    return code


def norm_code(text: str) -> str:
    raw = "".join(c for c in str(text or "").upper() if c.isalnum())
    raw = raw[2:] if raw.startswith("FB") else raw
    return f"FB-{raw[:4]}-{raw[4:8]}-{raw[8:]}" if len(raw) == 12 else ""


async def use_promo(d: dict, text: str) -> dict:
    """Kodni ishlatadi. Bitta kod bir marta: shartli yangilash (used_at is null) ikki kompyuterga bermaydi."""
    code, bad = norm_code(text), ValueError("Promo kod noto'g'ri yoki ishlatilgan")
    rows = await db.select("app_promos", code=f"eq.{code}") if code else []
    p = rows[0] if rows else None
    if not p or p["app_key"] != d["app_key"] or p["used_at"] or p["off"] or when(p["expires_at"]) < now():
        raise bad
    if p["device_id"] and p["device_id"] != d["id"]:
        raise ValueError("Bu kod boshqa kompyuter uchun berilgan")
    if not d["user_id"]:
        raise ValueError("Avval Telegram bot orqali ro'yxatdan o'ting")
    if d["blocked"] and not p["device_id"]:
        raise ValueError("Bu kompyuter bloklangan. Dastur egasiga murojaat qiling")
    if not await db.update("app_promos", {"used_by": d["id"], "used_at": now().isoformat()}, returning=True,
                           code=f"eq.{code}", used_at="is.null", off="is.false"):
        raise bad
    v = {"permanent": True, "blocked": False} if p["days"] is None else {
        "permanent": d["permanent"], "blocked": False, "told": False, "expires_at": _extend(d, p["days"])}
    return (await db.update("app_devices", v, returning=True, id=f"eq.{d['id']}"))[0]


async def promo_act(code: str, action: str, days: int = STANDARD) -> dict:
    """off — faolsizlantirish, more — muddatini cho'zish. Ishlatilgan kodda bu kompyuterdagi ruxsatga tegishli."""
    rows = await db.select("app_promos", code=f"eq.{norm_code(code)}")
    if not rows:
        raise ValueError("Promo kod topilmadi")
    p = rows[0]
    d = await device(p["used_by"]) if p["used_by"] else None
    if action == "off":
        v = {"off": True}
        if d:
            await db.update("app_devices", {"permanent": False, "expires_at": now().isoformat(), "told": True}, id=f"eq.{d['id']}")
    elif action == "more":
        if days not in DAYS:
            raise ValueError("Muddat noto'g'ri")
        if d and d["permanent"]:
            raise ValueError("Bu kompyuterda doimiy ruxsat bor, cho'zish shart emas")
        if d:
            await act(d["id"], "days", days)
        v = {"off": False} if p["used_at"] else {
            "off": False, "expires_at": (max(when(p["expires_at"]), now()) + timedelta(days=days)).isoformat()}
    else:
        raise ValueError("Noma'lum amal")
    return (await db.update("app_promos", v, returning=True, code=f"eq.{p['code']}"))[0]


def promo_state(p: dict) -> str:
    if p["off"]:
        return "off"
    if p["used_at"]:
        return "used"
    return "wait" if when(p["expires_at"]) > now() else "late"


# ── Parol ─────────────────────────────────────────────────────────────────
async def check_password(d: dict, password: str) -> tuple[bool, bool]:
    """(to'g'rimi, hozir yopildimi). Yopiq bo'lsa yoki kod sozlanmagan bo'lsa ValueError."""
    locked = when(d["locked_until"])
    if locked and locked > now():
        raise ValueError(f"Ko'p marta xato kiritildi. {local(d['locked_until'])[-5:]} dan keyin urinib ko'ring")
    rows = await db.select("bot_kv", select="value", key="eq.apps_admin")
    want = str(rows[0]["value"].get("sha256", "")).lower() if rows else ""
    if len(want) != 64:
        raise ValueError("Parol hali sozlanmagan")
    if hmac.compare_digest(hashlib.sha256(password.encode()).hexdigest(), want):
        if d["fails"]:
            await db.update("app_devices", {"fails": 0, "locked_until": None}, id=f"eq.{d['id']}")
        return True, False
    fails = d["fails"] + 1
    shut = fails >= FAILS
    await db.update("app_devices", {"fails": 0 if shut else fails,
                                    "locked_until": (now() + timedelta(minutes=LOCK_MIN)).isoformat() if shut else None}, id=f"eq.{d['id']}")
    return False, shut


# ── Ro'yxat va xabar matni ────────────────────────────────────────────────
async def overview() -> dict:
    """Panel uchun: dasturlar, kompyuterlar (barcha IP lari bilan) va promo kodlar."""
    apps = await db.select("apps", order="title.asc")
    devices = await db.select_all("app_devices", order="last_seen.desc,id.desc")
    ids = sorted({d["user_id"] for d in devices if d["user_id"]})
    users = {u["id"]: u for u in (await db.select_all("bot_users", id=f"in.({','.join(map(str, ids))})", order="id.asc") if ids else [])}
    ips: dict[int, list] = {}
    for r in await db.select_all("app_ips", order="last_seen.desc,device_id.asc,ip.asc"):
        ips.setdefault(r["device_id"], []).append({"ip": r["ip"], "at": local(r["last_seen"])})
    fresh = (now() - timedelta(minutes=12)).isoformat()
    promos = await db.select("app_promos", order="created_at.desc", limit=200)
    titles = {a["key"]: a["title"] for a in apps}
    return {"apps": [{"key": a["key"], "title": a["title"], "trial_days": a["trial_days"], "offline_days": a["offline_days"]} for a in apps],
            "days": DAYS, "standard": STANDARD,
            "devices": [{"id": d["id"], "app": titles.get(d["app_key"], d["app_key"]), "pc": d["pc"], "win_user": d["win_user"],
                         "branch": d["branch"], "user": full_name(users.get(d["user_id"])), "user_id": d["user_id"],
                         "phone": (users.get(d["user_id"]) or {}).get("phone") or "", "username": (users.get(d["user_id"]) or {}).get("username") or "",
                         "ask": d["ask"], "os": d["os"], "version": d["version"], "ip": d["ip"],
                         "ips": ips.get(d["id"], []), "first": local(d["first_seen"]), "last": local(d["last_seen"]),
                         "online": when(d["last_seen"]) > when(fresh), "state": state(d), "label": label(d),
                         "until": local(d["expires_at"]) if state(d) in ("trial", "expired") else ""} for d in devices],
            "promos": [{"code": p["code"], "app": titles.get(p["app_key"], p["app_key"]), "days": p["days"],
                        "device": p["used_by"] or p["device_id"], "state": promo_state(p), "used": local(p["used_at"]), "until": local(p["expires_at"])} for p in promos]}


async def card(title: str, a: dict, d: dict) -> str:
    """Telegram xabari: kim, qaysi kompyuterda, qaysi IP dan. Matn kompyuterdan keladi — HTML dan tozalanadi."""
    def e(v):
        return html.escape(str(v or "ko'rsatilmagan"))
    u = await owner(d)
    who = "👤 Hali ro'yxatdan o'tmagan" if not u else (
        f"👤 <a href=\"tg://user?id={u['id']}\">{html.escape(full_name(u))}</a>" + (f" (@{html.escape(u['username'])})" if u.get("username") else "")
        + f"\n📱 Telefon: {e(u.get('phone'))}\n🪪 {'Xodim' if await is_staff(u['id']) else 'Xodimlar ro‘yxatida yo‘q'}, ID: <code>{u['id']}</code>")
    st = state(d)
    until = f", {local(d['expires_at'])} gacha" if st == "trial" else f" ({local(d['expires_at'])})" if st == "expired" and d["expires_at"] else ""
    return (f"<b>{title}</b>\n\n💻 Dastur: <b>{e(a['title'])}</b>\n🖥 Kompyuter: <b>{e(d['pc'])}</b> (№{d['id']})\n"
            f"{who}\n🏢 Filial: {e(d['branch'])}\n🌐 IP manzil: <code>{e(d['ip'])}</code>\n"
            f"🪟 {e(d['os'])}, Windows foydalanuvchisi: {e(d['win_user'])}\n"
            f"🕒 Birinchi: {local(d['first_seen'])}\n\nHolati: <b>{label(d)}{until}</b>")


async def take_expired() -> list[dict]:
    """Muddati endi tugaganlar (har biri bir marta: ikki servis bir vaqtda so'rasa ham takrorlanmaydi)."""
    return await db.update("app_devices", {"told": True}, returning=True, told="is.false", permanent="is.false",
                           blocked="is.false", user_id="not.is.null", expires_at=f"lt.{now().isoformat()}") or []
