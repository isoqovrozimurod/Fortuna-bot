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
import copy
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from . import content, runtime, scoring_rules
from .auth import is_head_admin, is_staff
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
    """Kompyuterni Telegram akkauntiga bog'laydi (havola bir martalik). Sinov muddati shu paytdan boshlanadi.
    Xodim bo'lmagan odamda ham ishlaydi, lekin ask = auto: bosh admin belgilagan birinchi muddat uning o'rniga o'tadi."""
    d = await by_link(code)
    a = await app(d["app_key"]) if d else None
    if not a:
        return None
    v = {"user_id": user_id, "link_code": None, "link_until": None}
    if not d["expires_at"] and not d["permanent"]:              # bosh admin oldindan ruxsat bergan bo'lsa, o'shanisi; qayta ulanganda sinov yangidan berilmaydi
        v |= {"expires_at": (now() + timedelta(days=a["trial_days"])).isoformat(), "ask": "" if await is_staff(user_id) else "auto"}
    rows = await db.update("app_devices", v, returning=True, link_code=f"eq.{code}", user_id="is.null")
    if rows:
        await db.delete("bot_kv", key=f"eq.{GUIDE}{d['id']}")   # oldingi egasiga berilgan qo'llanma ruxsati yangisiga o'tmasin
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


def creator_links(text: str) -> list[list[str]]:
    """Muallif profillari: har qatorda nomi va https havolasi. Havolasiz qator o'tkazib yuboriladi."""
    out = []
    for line in content.lines(text):
        if m := re.search(r"https://[^\s<>\"]+", line):
            out.append([line[:m.start()].strip(" -–—:|") or m[0].split("/")[2], m[0]])
    return out[:8]


async def license_for(a: dict, d: dict, nonce: str) -> dict:
    """Dasturga beriladigan imzolangan ruxsat. Qoidalar faqat ruxsati borlarga beriladi."""
    st, t = state(d), int(time.time())
    out = {"v": 1, "app": a["key"], "hw": d["hw"], "nonce": nonce, "id": d["id"], "state": st, "now": t,
           "until": until_of(d), "offline": t + a["offline_days"] * 86400,
           "ip": d["ip"], "servers": a.get("servers") or [], "user": full_name(await owner(d)), "ask": d["ask"], "offer": await offer(d)}
    if rows := [{k: r[k] for k in ("version", "sha256")} for r in await asyncio.to_thread(releases, a["key"])]:
        out |= {"update": rows[0], "releases": rows}                # update: 1.1.0 faqat shuni biladi
    if links := creator_links(await content.get("creator_links")):
        out["creator"] = links
    if st == "link":
        out["link"] = await link_url(d)
    if st in ("full", "trial") and a["key"] == "scoring":
        own, guide = await extras(d)
        rules = await rules_for(own)
        out |= {"rules": rules, "local": rules != await full_rules(), "guide": guide, "head": is_head_admin(d["user_id"])}
    return await signed(out)


async def full_rules() -> dict:
    """Scoring qoidalari foizlari bilan (faqat ruxsatli dasturga)."""
    prods = {p["key"]: p for p in await content.products(True)}
    return {**await scoring_rules.load(),
            "rates": {t: float(prods[t]["rate"]) if prods.get(t) and prods[t].get("rate") else None for t in scoring_rules.TYPES}}


def clean_rules(raw: dict) -> dict:
    """Foizlari bilan birga tekshirilgan qoidalar; xato bo'lsa ValueError."""
    try:
        rates = {t: float(raw["rates"][t]) for t in scoring_rules.TYPES}
    except (KeyError, TypeError, ValueError):
        raise ValueError("Foizlar to'liq emas") from None
    if any(not 0 < r < 200 for r in rates.values()):
        raise ValueError("Foiz 0 dan katta va 200 dan kichik bo'lsin")
    return {**scoring_rules.clean(raw), "rates": rates}


async def save_rules(raw: dict) -> dict:
    """Chegaralar bot_kv ga, foizlar kredit turlari jadvaliga."""
    raw = clean_rules(raw)                                      # avval hammasi tekshiriladi, keyin yoziladi
    old = (await full_rules())["rates"]
    for t, r in raw["rates"].items():
        if r != old[t]:
            await db.update("products", {"rate": r, "updated_at": now().isoformat()}, key=f"eq.{t}")
    await scoring_rules.save(raw)
    content.invalidate()
    return await full_rules()


# ── Qoidalar o'zgarishi: tasdiqlash va qaytarish ──────────────────────────
# Bosh adminning o'z kompyuteridan o'zgartirilsa hamma joyda darhol kuchga kiradi. Boshqasidan bo'lsa, avval faqat o'sha
# kompyuterda (bot_kv "scoring_local_<kompyuter>": {"cap.pensiya": qiymat}), Telegramda tasdiqlansa hamma joyda.
# bot_kv "scoring_log:<id>": {st, at, device, changes: {"cap.pensiya": [eski, yangi]}};  st: wait → done | no, done → undone
LOG, LOG_DAYS, LOCAL, GUIDE = "scoring_log:", 180, "scoring_local_", "app_guide_"
_TUR = {"pensiya": "pensiya", "ish_haqi": "ish haqi", "budjet": "ish haqi, budjet", "xususiy": "ish haqi, xususiy", "hamkor": "hamkor"}
_NOM = {"rates": "Yillik foiz", "base": "Qarz yuki, o'z daromadi bilan", "raised": "Qarz yuki, qo'shimcha daromad bilan",
        "coef": "12 oylik daromaddan olinadigan ulush", "cap": "Eng katta summa", "raise": "Qo'shimcha daromad qoidasi summasi",
        "terms": "Muddatlar", "min": "Eng kichik summa", "step": "Yaxlitlash qadami"}


def _flat(rules: dict) -> dict:
    return {f"{k}.{t}" if t else k: x for k in _NOM for t, x in (rules[k] if isinstance(rules[k], dict) else {"": rules[k]}).items()}


def _show(path: str, v) -> str:
    k = path.partition(".")[0]
    if v is None:
        return "yo'q"
    if k == "rates":
        return f"{v:g}%"
    if k in ("base", "raised", "coef"):
        return f"{round(v * 100, 4):g}%"
    return ", ".join(map(str, v)) + " oy" if k == "terms" else f"{v:,} so'm".replace(",", " ")


def change_text(changes: dict) -> str:
    """Har qatorda bitta qiymat: eski → yangi."""
    def nom(path):
        k, _, t = path.partition(".")
        return _NOM[k] + (f" ({_TUR[t]})" if t else "")
    return "\n".join(f"• {nom(p)}: {_show(p, old)} → <b>{_show(p, new)}</b>" for p, (old, new) in changes.items())


async def _fresh_rules() -> dict:
    content.invalidate()                                        # boshqa server o'zgartirgan bo'lishi mumkin
    await scoring_rules.load(True)
    return copy.deepcopy(await full_rules())


def _put(rules: dict, path: str, v) -> None:
    k, _, t = path.partition(".")
    if t:
        rules[k][t] = v
    else:
        rules[k] = v


async def extras(d: dict) -> tuple[dict, bool]:
    """(shu kompyuterning o'z qoidalari, qo'llanma ochiqmi)."""
    rows = {r["key"]: r["value"] for r in await db.select("bot_kv", select="key,value", key=f"in.({LOCAL}{d['id']},{GUIDE}{d['id']})")}
    return rows.get(f"{LOCAL}{d['id']}") or {}, is_head_admin(d["user_id"]) or f"{GUIDE}{d['id']}" in rows


async def rules_for(own: dict) -> dict:
    """Umumiy qoidalar ustiga shu kompyuterniki. Umumiysi o'zgarib, ikkalasi to'g'ri kelmay qolsa, umumiysi olinadi."""
    common = await full_rules()
    if not own:
        return common
    rules = copy.deepcopy(common)
    try:
        for p, v in own.items():
            _put(rules, p, v)
        return clean_rules(rules)
    except (ValueError, KeyError, TypeError):
        logger.warning("Kompyuterning o'z qoidalari umumiysiga to'g'ri kelmadi, umumiysi berildi")
        return common


async def set_local(did: int, own: dict) -> None:
    if own:
        await db.upsert("bot_kv", {"key": f"{LOCAL}{did}", "value": own}, on_conflict="key")
    else:
        await db.delete("bot_kv", key=f"eq.{LOCAL}{did}")


async def propose_rules(d: dict, raw: dict) -> tuple[str, dict, bool, dict]:
    """(id, tasdiqlanadigan o'zgarishlar, hamma joyda yozildimi, kompyuterning o'z qoidalari). O'zgarish bo'lmasa id bo'sh.
    Oldin rad etilgan, faqat shu kompyuterda qolgan qiymatlar har safar qayta so'ralmaydi."""
    new, common = _flat(clean_rules(raw)), await _fresh_rules()
    old, seen_now = _flat(common), _flat(await rules_for((await extras(d))[0]))
    own, i = is_head_admin(d["user_id"]), secrets.token_hex(6)
    local_only = {} if own else {p: v for p, v in new.items() if v != old[p]}
    changes = {p: [old[p], v] for p, v in new.items() if v != old[p] and (own or v != seen_now[p])}
    if not changes:
        return "", {}, own, local_only
    await db.delete("bot_kv", key=f"like.{LOG}*", **{"value->>at": f"lt.{(now() - timedelta(days=LOG_DAYS)).isoformat()}"})
    await db.upsert("bot_kv", {"key": LOG + i, "value": {"st": "done" if own else "wait", "at": now().isoformat(), "device": d["id"], "changes": changes}},
                    on_conflict="key")
    if own:
        await save_rules(raw)
    return i, changes, own, local_only


async def rule_change(i: str) -> dict | None:
    rows = await db.select("bot_kv", select="value", key=f"eq.{LOG}{i}")
    return rows[0]["value"] if rows else None


async def _mark(i: str, r: dict, old: str, new: str) -> bool:
    """Holatni bir marta almashtiradi: tugma ikki marta bosilsa yoki ikki server bir vaqtda ishlasa, bittasi o'tadi."""
    return bool(await db.update("bot_kv", {"value": {**r, "st": new}}, returning=True, key=f"eq.{LOG}{i}", **{"value->>st": f"eq.{old}"}))


async def decide_rules(i: str, action: str) -> dict:
    """yes — hamma joyga yozish, no — rad etish (o'z kompyuterida qoladi), undo — yozilganini qaytarish, reset — o'z kompyuterida
    ham bekor qilish. Faqat shu o'zgarishdagi qiymatlarga tegadi."""
    r = await rule_change(i)
    if not r:
        raise ValueError("Bu o'zgarish topilmadi")
    frm, to = {"yes": ("wait", "done"), "no": ("wait", "no"), "undo": ("done", "undone"), "reset": ("no", "reset")}[action]
    rules, a, b = None, *((1, 0) if action == "undo" else (0, 1))
    if action in ("yes", "undo") and r["st"] == frm:
        rules = await _fresh_rules()
        cur = _flat(rules)
        if any(cur[p] != v[a] for p, v in r["changes"].items()):
            raise ValueError("Bu qiymatlar keyinroq yana o'zgargan. Dasturdagi Boshqaruv oynasidan tuzating")
        for p, v in r["changes"].items():
            _put(rules, p, v[b])
        clean_rules(rules)
    if not await _mark(i, r, frm, to):
        raise ValueError("Bu o'zgarish bo'yicha qaror allaqachon qabul qilingan")
    if rules:
        try:
            await save_rules(rules)
        except Exception:
            await _mark(i, r, to, frm)                          # yozilmadi: tugma yana ishlasin
            raise
    if action in ("yes", "reset"):                              # umumiy bo'ldi yoki bekor qilindi: alohida turishi shart emas
        own = (await extras({"id": r["device"], "user_id": None}))[0]
        await set_local(r["device"], {p: v for p, v in own.items() if p not in r["changes"] or v != r["changes"][p][1]})
    return {**r, "st": to}


# ── Xodimlar qo'llanmasi ──────────────────────────────────────────────────
# Matni dastur ichida yo'q: faqat bosh admin ruxsat bergan kompyuterga, so'ralganda beriladi.
async def set_guide(did: int, on: bool) -> None:
    if on:
        await db.upsert("bot_kv", {"key": f"{GUIDE}{did}", "value": True}, on_conflict="key")
    else:
        await db.delete("bot_kv", key=f"eq.{GUIDE}{did}")


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


async def guide(d: dict) -> list[dict]:
    """Bo'limlar: {title, note, blocks: [{title, pairs: [[nom, qiymat]]} yoki {title, items: [matn]}]}."""
    own = (await extras(d))[0]
    r, out = await rules_for(own), []
    pct = lambda v: f"{v:g}%"  # noqa: E731
    som = lambda v: f"{v:,} so'm".replace(",", " ")  # noqa: E731
    jobs = {"pensiya": ["pensiya"], "ish_haqi": ["budjet", "xususiy"], "hamkor": ["hamkor"]}
    for p in await content.products():
        rate = r["rates"].get(p["key"], p.get("rate"))
        pairs = [["Yillik foiz", pct(float(rate))] if rate else None,
                 ["Yangi avtomobil uchun yillik foiz", pct(float(p["new_car_rate"]))] if p.get("new_car_rate") else None,
                 ["Summasi", content.money_range(p.get("min_amount"), p.get("max_amount"))],
                 ["Muddati", content.month_range(p.get("min_months"), p.get("max_months"))],
                 ["Foizsiz davr", f"dastlabki {p['grace_days']} kun"] if p.get("grace_days") else None]
        blocks = [{"title": "Asosiy", "pairs": [x for x in pairs if x and x[1]]},
                  {"title": "Shartlar", "items": [_plain(x) for x in content.lines(p.get("conditions"))]},
                  {"title": "Kerakli hujjatlar", "items": [_plain(x) for x in content.documents(p)]}]
        if p["key"] in jobs:
            blocks.append({"title": "Skoringda", "pairs": [["Muddatlar", ", ".join(map(str, r["terms"][p["key"]])) + " oy"]] + [
                [f"Eng katta summa{', ' + j if len(jobs[p['key']]) > 1 else ''}", som(r["cap"][j]) + (
                    f" (qo'shimcha daromad bilan {som(r['raise'][j])} gacha)" if r["raise"][j] else " (qo'shimcha daromad hisobga olinmaydi)")] for j in jobs[p["key"]]]})
        out.append({"title": _plain(p["title"]), "note": _plain(p.get("audience") or ""), "blocks": [b for b in blocks if b.get("pairs") or b.get("items")]})
    out.append({"title": "Skoring qoidalari", "note": "Qarz yuki: barcha oylik to'lovlar oylik daromadning necha foizi", "blocks": [
        {"title": "Chegaralar", "pairs": [["O'z daromadi bilan", pct(round(r["base"] * 100, 2)) + " gacha"], ["Qo'shimcha daromad bilan", pct(round(r["raised"] * 100, 2)) + " gacha"],
                                         ["12 oylik daromaddan olinadigan ulush", pct(round(r["coef"] * 100, 2))], ["Pensiyada", "daromad solig'i olinmaydi, bir oylik pensiya to'liq olinadi"],
                                         ["Eng kichik summa", som(r["min"])]]}]})
    out.append({"title": "Dasturda ishlash", "note": "Avval jadval, keyin skoring", "blocks": [
        {"title": "Tartib", "items": ["«1. Jadval» sahifasida kredit turi, summa va muddatni tanlab, mijozga to'lov jadvalini ko'rsating.",
                                      "Mijoz rozi bo'lsa, «Skoringga o'tish» tugmasini bosing: summa va muddat o'zi ko'chadi.",
                                      "«2. Skoring» sahifasida daromad va amaldagi kreditlar to'lovini yozing.",
                                      "Xulosa chiqqach, rasmni nusxalab anderrayterga yuboring.",
                                      "«Yangi mijoz» tugmasi hamma katakni tozalab, jadvalga qaytaradi."]},
        {"title": "Jadvaldagi doira rangi (mijozga aytilmaydi)", "pairs": [["Yashil", "qo'shimcha daromadsiz beriladi"], ["Sariq", "qo'shimcha daromad bilan beriladi"],
                                                                         ["Qizil", "berilmaydi"], ["Bo'sh", "daromad hali yozilmagan"]]}]})
    part = {"title": "Qo'shimcha", "note": "", "blocks": [{"title": "", "items": []}]}
    for line in content.lines(await content.get("guide_extra")):
        if line.startswith("#"):
            part = {"title": _plain(line.lstrip("# ")) or "Qo'shimcha", "note": "", "blocks": [{"title": "", "items": []}]}
        elif text := _plain(line):
            part["blocks"][0]["items"].append(text)
            if part not in out:
                out.append(part)
    return out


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
    """Qolgan kunlar yo'qolmaydi: muddat tugamagan bo'lsa, ustiga qo'shiladi. O'zi ochilgan sinov (ask = auto) esa almashadi."""
    if d["ask"] == "auto":
        return (now() + timedelta(days=days)).isoformat()
    left = when(d["expires_at"])
    return (max(left, now()) if left and not d["permanent"] else now()).__add__(timedelta(days=days)).isoformat()


_IP = re.compile(r"(?<![\w.:])(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F]{0,4}(?::[0-9a-fA-F]{0,4}){2,7})(?![\w:])")
_NUM = re.compile(r"(?:№|#)\s*(\d{1,9})\b")
_TERM = re.compile(r"\b(\d{1,4})\s*kun\b", re.I)


def parse_query(text: str) -> tuple[str, int | None, int | None] | None:
    """Bosh admin yuborgan matndan (IP, kompyuter raqami, kun). IP ham, raqam ham bo'lmasa — None."""
    ip = ""
    for m in _IP.finditer(text):
        try:
            ip = str(ipaddress.ip_address(m[0]))
            break
        except ValueError:
            continue
    num, term = _NUM.search(text), _TERM.search(text) or (re.search(r"\s(\d{1,4})$", text.strip()) if ip else None)
    days = int(term[1]) if term and 1 <= int(term[1]) <= MAX_DAYS else None
    return (ip, int(num[1]) if num else None, days) if ip or num else None


async def search(ip: str, num: int | None) -> tuple[list[dict], bool]:
    """(kompyuterlar, IP mos keldimi). Bitta IP da (ofis, mobil internet) bir necha kompyuter bo'lishi mumkin; raqam aniqrog'i."""
    ids = [r["device_id"] for r in await db.select("app_ips", select="device_id", ip=f"eq.{ip}")] if ip else []
    if num is not None and (d := await device(num)):
        return [d], not ip or num in ids
    rows = await db.select("app_devices", id=f"in.({','.join(map(str, ids))})", order="last_seen.desc", limit=10) if ids else []
    return rows, True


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
        "permanent": d["permanent"], "blocked": False, "told": False, "ask": "", "expires_at": _extend(d, p["days"])}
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
    kv = {r["key"] for prefix in (GUIDE, LOCAL) for r in await db.select("bot_kv", select="key", key=f"like.{prefix}*")}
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
                         "guide": is_head_admin(d["user_id"]) or f"{GUIDE}{d['id']}" in kv, "local": f"{LOCAL}{d['id']}" in kv,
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
    note = ("\n\nℹ️ Bergan ruxsatingiz egasi Telegram orqali kirgach ishlaydi." if st == "link" and (d["permanent"] or d["expires_at"]) else
            "\n\nℹ️ Muddat o'zi ochilgan. Kun tanlasangiz, bugundan boshlab shuncha kun bo'ladi." if st == "trial" and d["ask"] == "auto" else "")
    own, guide_on = await extras(d)
    until = f", {local(d['expires_at'])} gacha" if st == "trial" else f" ({local(d['expires_at'])})" if st == "expired" and d["expires_at"] else ""
    return (f"<b>{title}</b>\n\n💻 Dastur: <b>{e(a['title'])}</b>\n🖥 Kompyuter: <b>{e(d['pc'])}</b> (№{d['id']})\n"
            f"{who}\n🏢 Filial: {e(d['branch'])}\n🌐 IP manzil: <code>{e(d['ip'])}</code>\n"
            f"🪟 {e(d['os'])}, Windows foydalanuvchisi: {e(d['win_user'])}\n"
            f"🕒 Birinchi: {local(d['first_seen'])}\n📖 Qo'llanma: {'ochiq' if guide_on else 'yopiq'}\n"
            + ("⚙️ Bu kompyuterda qoidalar o'zgartirilgan\n" if own else "") + f"\nHolati: <b>{label(d)}{until}</b>" + note)


async def take_expired() -> list[dict]:
    """Muddati endi tugaganlar (har biri bir marta: ikki servis bir vaqtda so'rasa ham takrorlanmaydi)."""
    return await db.update("app_devices", {"told": True}, returning=True, told="is.false", permanent="is.false",
                           blocked="is.false", user_id="not.is.null", expires_at=f"lt.{now().isoformat()}") or []
