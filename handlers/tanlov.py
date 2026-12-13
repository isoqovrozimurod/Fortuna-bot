"""Haftalik reklama tanlovi (beta). Standart holat — O'CHIQ: yoqilmaguncha xodimlar hech narsa ko'rmaydi.

  1-yo'nalish — eng yaxshi rasm/video: xodim /tanlov orqali haftasiga BITTA fayl yuboradi, boshliq 1–10 ball qo'yadi.
  2-yo'nalish — eng ko'p reklama tarqatgan xodim (dushanba–yakshanba screenshotlari, handlers/reklama.py).

Hafta (contest_rounds.status):
  qabul     juma 08:00 gacha fayl olinadi → guruhga va boshliqqa boradi
  baholash  dushanba 10:00 gacha; kechikkanlarga muddatni faqat bosh admin cho'zadi
  natija    dushanba 09:30 (hammasi baholangan bo'lsa): shaxsiy ballar, g'oliblar, boshliqqa "taqdirlang" eslatmasi
  elon      boshliq "e'lon qilindi" bosdi → bosh admin tasdiqlaydi (yopiq) yoki ortga qaytaradi (natija)

Ish yubormagan xodimga har kuni 11:00 va 17:30 da eslatma boradi (nudge).
/goliblar — qaysi haftada kim, qaysi fayli bilan yutgani (boshliq va bosh admin; tanlov o'chiq bo'lsa ham).
Guruhda faqat bosh admin va boshliq bo'ladi: hamma ballar o'sha yerda ochiq turadi.
Summani faqat boshliq va bosh admin ko'radi va o'zgartiradi (shaxsiy chatda); u guruhga ham, kodga ham yozilmaydi. Holat bazada — qayta ishga tushsa ham davom etadi.
Tanlovni /tanlov_guruh qaysi botda bosilgan bo'lsa, o'sha bot yuritadi (file_id botga bog'liq).
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
from datetime import date, datetime, time, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core import content, runtime
from core.auth import IsHeadAdmin, is_head_admin, staff_ids
from core.config import TZ, settings
from core.db import DBError, db, kv_get, kv_set
from core.loan import fmt
from handlers.reklama import active_staff, has_plan, mention, name_of, totals

logger = logging.getLogger(__name__)
router = Router()

OFF, TEST, ON = "ochiq_emas", "sinov", "yoniq"
KV = "tanlov"
KINDS = {"photo": "🖼 Rasm", "video": "🎬 Video", "animation": "🎞 Animatsiya", "document": "📎 Fayl"}
SUBMIT_AT, ANNOUNCE_AT, JUDGE_AT = time(8, 0), time(9, 30), time(10, 0)
WORK_SLOTS = (time(9, 30), time(12, 30), time(15, 30), time(17, 0))     # Du–Ju eslatmalar (har 3 soat)
EARLY_SLOTS = {6: time(18, 0), 0: time(9, 0)}                           # baholash tugashidan oldin: Ya 18:00, Du 09:00
NUDGE_SLOTS = (time(11, 0), time(17, 30))                               # ish yubormaganlarga, har kuni
PAGE = 5                                                                # /goliblar: bir sahifada nechta hafta
SLOT_WINDOW = timedelta(minutes=25)
_lock = asyncio.Lock()


HOWTO = ("📝 <b>Qanday qatnashiladi:</b>\n"
         "1. Telegram va Instagram uchun bitta reklama rasmi yoki videosini tayyorlang\n"
         "2. Pastdagi «📤 Ishtirok etish» tugmasini bosing yoki shu botga /tanlov deb yozing\n"
         "3. Rasm yoki videoni shu yerga yuboring\n"
         "4. «✅ Ha, yuborilsin» tugmasini bosing. Bot sizga ish raqamini beradi")


class TanlovFSM(StatesGroup):
    file = State()
    prize = State()


def now() -> datetime:
    return datetime.now(TZ)


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(TZ)


def kb(*rows: list[Btn]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


# ── Sozlama va rollar ─────────────────────────────────────────────────────
async def config() -> dict:
    return {"mode": OFF, "chat": 0, "bot": "", **(await kv_get(KV) or {})}


def here(cfg: dict) -> bool:
    """Tanlov shu botda o'tkaziladimi."""
    return cfg["mode"] != OFF and cfg["bot"] == runtime.bot_username


def is_judge(cfg: dict, uid: int) -> bool:
    """Baholash faqat boshliqda; sinov rejimida uning o'rnida bosh admin."""
    return uid == settings.kassa_boss_id or (cfg["mode"] == TEST and is_head_admin(uid))


async def can_join(cfg: dict, uid: int) -> bool:
    if cfg["mode"] == TEST:
        return is_head_admin(uid)
    return has_plan(uid) and uid in await staff_ids()


async def participants(cfg: dict) -> list[dict]:
    return [s for s in await active_staff() if await can_join(cfg, s["id"])]


async def push(bot: Bot, cfg: dict, uid: int, text: str, markup=None, entry: dict | None = None) -> bool:
    """Shaxsiy xabar (entry bo'lsa — fayli bilan). Sinovda boshqalarga emas, hammasi bosh adminga boradi."""
    if cfg["mode"] == TEST and uid != settings.admin_id:
        text = f"🧪 <i>{'Boshliqqa' if uid == settings.kassa_boss_id else 'Xodimga'} boradigan xabar:</i>\n\n{text}"
        uid = settings.admin_id
    try:
        await send(bot, uid, text, markup, entry)
        return True
    except Exception as e:  # noqa: BLE001
        logger.error("Tanlov xabari yuborilmadi (%s): %s", uid, e)
        return False


async def send(bot: Bot, chat_id: int, text: str, markup=None, entry: dict | None = None):
    if entry:
        return await getattr(bot, f"send_{entry['kind']}")(chat_id, entry["file_id"], caption=text, reply_markup=markup)
    return await bot.send_message(chat_id, text, reply_markup=markup, disable_web_page_preview=True)


# ── Hafta va ishlar ───────────────────────────────────────────────────────
def next_friday(at: datetime) -> date:
    """Qabul tugaydigan eng yaqin juma (juma 08:00 dan keyin — keyingi hafta)."""
    d = at.date() + timedelta(days=(4 - at.weekday()) % 7)
    return d if at < datetime.combine(d, SUBMIT_AT, TZ) else d + timedelta(days=7)


def period(r: dict) -> str:
    w = date.fromisoformat(r["week"])
    return f"{w - timedelta(days=7):%d.%m} – {w:%d.%m.%Y}"


def ad_days(r: dict) -> tuple[date, date]:
    """2-yo'nalish: shu jumali haftaning dushanbasidan yakshanbasigacha (haftalik reyting bilan bir xil)."""
    w = date.fromisoformat(r["week"])
    return w - timedelta(days=4), w + timedelta(days=2)


async def ensure_round(cfg: dict) -> None:
    w = next_friday(now())
    if await db.select("contest_rounds", select="id", week=f"eq.{w}", test=f"is.{str(cfg['mode'] == TEST).lower()}"):
        return
    monday = w + timedelta(days=3)
    await db.upsert("contest_rounds", {
        "week": w.isoformat(), "test": cfg["mode"] == TEST,
        "submit_until": datetime.combine(w, SUBMIT_AT, TZ).isoformat(),
        "announce_at": datetime.combine(monday, ANNOUNCE_AT, TZ).isoformat(),
        "judge_until": datetime.combine(monday, JUDGE_AT, TZ).isoformat()}, on_conflict="week,test", ignore=True)


async def rounds(cfg: dict, **f) -> list[dict]:
    return await db.select("contest_rounds", order="week.asc", test=f"is.{str(cfg['mode'] == TEST).lower()}", **f)


async def one(table: str, _id: int) -> dict | None:
    return next(iter(await db.select(table, id=f"eq.{int(_id)}")), None)


async def entries(*round_ids: int) -> list[dict]:
    """Hafta(lar) ishlari (kelgan tartibda), xodim ismi bilan."""
    rows = await db.select("contest_entries", round_id=f"in.({','.join(map(str, round_ids))})", order="id.asc")
    if rows:
        ids = ",".join(str(e["staff_id"]) for e in rows)
        names = {s["id"]: name_of(s) for s in await db.select("staff", select="id,first_name,last_name", id=f"in.({ids})")}
        for e in rows:
            e["name"] = names.get(e["staff_id"], "Xodim")
    return rows


async def extensions(round_id: int) -> dict[int, datetime]:
    """Hali amalda bo'lgan qo'shimcha muddatlar: xodim → qachongacha."""
    rows = await db.select("contest_extensions", round_id=f"eq.{round_id}")
    return {x["staff_id"]: ts(x["until"]) for x in rows if ts(x["until"]) > now()}


async def move(r: dict, status: str, **extra) -> bool:
    """Bosqichni almashtirish (atomik): ikki marta bosilsa yoki ikki jarayon kelsa — faqat bittasi o'tadi."""
    return bool(await db.update("contest_rounds", {"status": status, **extra}, returning=True,
                                id=f"eq.{r['id']}", status=f"eq.{r['status']}"))


async def place_for(cfg: dict, uid: int) -> tuple[dict | None, datetime | None, dict | None]:
    """Xodimning fayli qaysi haftaga tushadi: (hafta, muddat, shu haftaga avval yuborgan ishi)."""
    await ensure_round(cfg)
    current = None
    for r in await rounds(cfg, status="in.(qabul,baholash)"):
        mine = next(iter(await db.select("contest_entries", round_id=f"eq.{r['id']}", staff_id=f"eq.{uid}")), None)
        if ts(r["submit_until"]) > now():
            current = current or (r, ts(r["submit_until"]), mine)
        elif not mine and (until := (await extensions(r["id"])).get(uid)):
            return r, until, None
    return current or (None, None, None)


# ── Matnlar ───────────────────────────────────────────────────────────────
def link(cfg: dict, e: dict) -> str | None:
    chat = str(cfg["chat"])
    return f"https://t.me/c/{chat[4:]}/{e['group_msg']}" if e.get("group_msg") and chat.startswith("-100") else None


def caption(e: dict, r: dict) -> str:
    mark = f"⭐ Ball: <b>{e['score']}/10</b>" if e.get("score") else "⏳ Hali baholanmagan"
    return (f"🎯 <b>Tanlov ishi №{e['id']}</b> · {KINDS[e['kind']]}\n👤 {mention(e['staff_id'], e['name'])}\n"
            f"📅 Hafta: {period(r)}\n🕒 Yuborildi: {ts(e['created_at']):%d.%m %H:%M}\n{mark}")


def ranked(rows: list[dict]) -> list[tuple[int, dict]]:
    """Ball bo'yicha o'rinlar; teng ball — bir xil o'rin."""
    done = sorted((e for e in rows if e.get("score")), key=lambda e: (-e["score"], e["id"]))
    return [(1 + sum(x["score"] > e["score"] for x in done), e) for e in done]


def winners(rows: list[dict]) -> list[dict]:
    return [e for place, e in ranked(rows) if place == 1]


def top_ads(stats: list[dict]) -> list[dict]:
    best = max((u["total"] for u in stats), default=0)
    return [{"id": u["id"], "name": u["name"], "total": u["total"]} for u in stats if best and u["total"] == best]


def rating(cfg: dict, r: dict, rows: list[dict], title: str) -> str:
    """Hamma ballar — faqat boshliq, bosh admin va yopiq guruh uchun."""
    lines = [f"🏆 <b>{title}</b>", f"📅 Hafta: {period(r)}", f"📂 Ishlar: {len(rows)} ta", "➖" * 10]

    def ref(e):
        url = link(cfg, e)
        return f'<a href="{url}">№{e["id"]}</a>' if url else f"№{e['id']}"
    for place, e in ranked(rows):
        head = {1: "🥇", 2: "🥈", 3: "🥉"}.get(place, f"{place}.")
        lines.append(f"{head} {mention(e['staff_id'], e['name'])} — <b>{e['score']} ball</b> · {KINDS[e['kind']]} {ref(e)}")
    if wait := [e for e in rows if not e.get("score")]:
        lines.append("\n⏳ <b>Baholanmagan:</b>")
        lines += [f"• {mention(e['staff_id'], e['name'])} · {KINDS[e['kind']]} {ref(e)}" for e in wait]
    if not rows:
        lines.append("Bu hafta ish yuborilmadi.")
    return "\n".join(lines)


def winners_text(r: dict, rows: list[dict]) -> str:
    best, ads = winners(rows), r.get("ads") or []
    d1, d2 = ad_days(r)
    one_ = ", ".join(f"{mention(e['staff_id'], e['name'])} — <b>{e['score']} ball</b>" for e in best) or "g'olib yo'q"
    two = ", ".join(f"{mention(a['id'], a['name'])} — <b>{a['total']} ta</b>" for a in ads) or "g'olib yo'q"
    return (f"🎨 <b>1-yo'nalish</b> (eng yaxshi reklama ishi):\n{one_}\n\n"
            f"📣 <b>2-yo'nalish</b> (eng ko'p reklama tarqatgan, {d1:%d.%m}–{d2:%d.%m}):\n{two}")


async def prizes(r: dict) -> tuple[int, int]:
    """Shu hafta uchun belgilangan summa; belgilanmagan bo'lsa — /tahrir dagi reja (bazada, kodda emas)."""
    out = []
    for n in (1, 2):
        v = r.get(f"prize_{n}")
        out.append(int(await content.get(f"tanlov_{n}")) if v is None else v)
    return out[0], out[1]


async def shares(r: dict, rows: list[dict]) -> list[dict]:
    """Kimga qancha tegadi: yo'nalish summasi g'oliblariga teng bo'linadi, ikkalasida yutgan — ikkalasini oladi.
    Summasi 0 yoki g'olibi yo'q yo'nalish hisobga kirmaydi; hech narsa tegmasa — bo'sh ro'yxat."""
    out: dict[int, dict] = {}
    for n, total, people in zip((1, 2), await prizes(r), (winners(rows), r.get("ads") or [])):
        part = total // len(people) if people else 0
        for p in people if part else []:
            who = out.setdefault(p.get("staff_id") or p["id"], {"name": p["name"], "sum": 0, "parts": []})
            who["sum"] += part
            who["parts"].append(f"{n}-yo'nalish {fmt(part)}")
    return sorted(({"id": k, **v} for k, v in out.items()), key=lambda x: -x["sum"])


async def prize_text(r: dict, rows: list[dict]) -> str:
    """Pul taqsimoti (oldida bo'sh qator bilan) — faqat boshliq va bosh admin uchun. Summa 0 bo'lsa — bo'sh matn."""
    people = await shares(r, rows)
    if not people:
        return ""
    lines = [f"• {mention(p['id'], p['name'])} — <b>{fmt(p['sum'])} so'm</b> ({' + '.join(p['parts'])})" for p in people]
    return (f"\n\n💰 <b>Kimga qancha (jami {fmt(sum(p['sum'] for p in people))} so'm):</b>\n" + "\n".join(lines)
            + "\n🔒 Xodimlarga summa aytilmaydi.")


# ── /tanlov: fayl yuborish ────────────────────────────────────────────────
CANCEL = [Btn(text="❌ Bekor qilish", callback_data="tn:cancel")]
_albums: dict[int, str] = {}


def file_of(m: Message | None) -> tuple[str, str, str] | None:
    """(tur, file_id, file_unique_id) yoki None."""
    if not m:
        return None
    if m.photo:
        return "photo", m.photo[-1].file_id, m.photo[-1].file_unique_id
    if m.video:
        return "video", m.video.file_id, m.video.file_unique_id
    if m.animation:                  # animatsiyada document ham to'ldirilgan bo'ladi — oldin tekshiriladi
        return "animation", m.animation.file_id, m.animation.file_unique_id
    if m.document and (m.document.mime_type or "").startswith(("image/", "video/")):
        return "document", m.document.file_id, m.document.file_unique_id
    return None


@router.message(Command("tanlov", "tonlov"), F.chat.type == "private")
async def cmd_contest(msg: Message, state: FSMContext):
    await open_form(msg, msg.from_user.id, state)


@router.callback_query(F.data == "tn:join")
async def cb_join(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await open_form(call.message, call.from_user.id, state)


async def open_form(msg: Message, uid: int, state: FSMContext):
    cfg = await config()
    if cfg["mode"] == OFF:
        if is_head_admin(uid):
            await msg.answer("🎯 Tanlov hozir o'chiq. Sozlash: /tanlov_sozlama")
        return
    if uid == settings.kassa_boss_id and cfg["mode"] == ON:
        return await msg.answer("👔 Siz hakamsiz. Ishlarni ko'rish va baholash: /baholash")
    if not await can_join(cfg, uid):
        return
    if not here(cfg):
        return await msg.answer(f"🎯 Tanlov @{cfg['bot']} botida o'tkaziladi. O'sha yerda /tanlov buyrug'ini yuboring.")
    await state.clear()
    r, until, mine = await place_for(cfg, uid)
    text = await content.get("tanlov_shart")
    if not r:
        return await msg.answer(f"{text}\n\n⌛ Hozir ish qabul qilinmayapti.")
    if mine:
        return await msg.answer(f"{text}\n\n✅ Siz bu hafta ishingizni yuborgansiz (№{mine['id']}). Haftasiga faqat bitta "
                                f"fayl qabul qilinadi.\n➡️ Keyingisini {until:%d.%m} soat {until:%H:%M} dan keyin yuborasiz.")
    await state.set_state(TanlovFSM.file)
    await msg.answer(f"{text}\n\n⏰ Muddat: <b>{until:%d.%m.%Y} soat {until:%H:%M}</b> gacha\n\n"
                     "📤 <b>Rasm yoki videoni shu yerga yuboring</b> va «✅ Ha, yuborilsin» tugmasini bosing.", reply_markup=kb(CANCEL))


@router.message(TanlovFSM.file, F.chat.type == "private", ~F.text.startswith("/"))
async def on_file(msg: Message):
    if msg.media_group_id:
        if _albums.get(msg.from_user.id) != msg.media_group_id:
            _albums[msg.from_user.id] = msg.media_group_id
            await msg.answer("⚠️ Albom emas, <b>bitta</b> rasm yoki video yuboring.", reply_markup=kb(CANCEL))
        return
    if not file_of(msg):
        return await msg.answer("⚠️ Rasm yoki video yuboring.", reply_markup=kb(CANCEL))
    # Fayl shu xabarga javob (reply) orqali saqlanadi: bot qayta ishga tushsa ham tugma ishlaydi
    await msg.reply("❗ <b>Haftasiga faqat bitta fayl qabul qilinadi.</b>\nYuborilgach, almashtirib yoki o'chirib "
                    "bo'lmaydi.\n\nShu faylni tanlovga yuboramizmi?",
                    reply_markup=kb([Btn(text="✅ Ha, yuborilsin", callback_data="tn:send")],
                                    [Btn(text="🔄 Boshqasini tanlayman", callback_data="tn:other")]))


@router.callback_query(F.data.in_({"tn:cancel", "tn:other"}))
async def cb_cancel(call: CallbackQuery, state: FSMContext):
    other = call.data == "tn:other"
    await state.set_state(TanlovFSM.file if other else None)
    await call.answer()
    with contextlib.suppress(Exception):
        await call.message.edit_text("📤 Boshqa rasm yoki video yuboring." if other else "❌ Bekor qilindi.",
                                     reply_markup=kb(CANCEL) if other else None)


async def publish_entry(bot: Bot, cfg: dict, r: dict, e: dict) -> None:
    """Ishni yopiq guruhga joylaydi (bir marta) va havolasini bazaga yozadi."""
    try:
        sent = await send(bot, cfg["chat"], caption(e, r), None, e)
    except Exception as err:  # noqa: BLE001 — tick keyinroq qayta urinadi
        return logger.error("Tanlov ishi guruhga joylanmadi (№%s): %s", e["id"], err)
    e["group_msg"] = sent.message_id
    await db.update("contest_entries", {"group_msg": sent.message_id}, id=f"eq.{e['id']}")


@router.callback_query(F.data == "tn:send")
async def cb_send(call: CallbackQuery, bot: Bot, state: FSMContext):
    uid, cfg = call.from_user.id, await config()
    found = file_of(call.message.reply_to_message)
    if not here(cfg) or not await can_join(cfg, uid) or not found:
        return await call.answer("⚠️ Yuborib bo'lmadi. /tanlov buyrug'ini qaytadan bosing.", show_alert=True)
    async with _lock:
        r, _, mine = await place_for(cfg, uid)
        if not r or mine:
            return await call.answer("⚠️ Siz bu hafta ishingizni yuborgansiz." if mine else "⌛ Qabul muddati tugagan.",
                                     show_alert=True)
        kind, file_id, file_uid = found
        try:
            e = (await db.insert("contest_entries", {"round_id": r["id"], "staff_id": uid, "kind": kind,
                                                     "file_id": file_id, "file_uid": file_uid}, returning=True))[0]
        except DBError as err:
            if "contest_file_once" in str(err):
                return await call.answer("⚠️ Bu fayl tanlovga avval yuborilgan. Yangi ish tayyorlang.", show_alert=True)
            if "contest_one_per_week" in str(err):
                return await call.answer("⚠️ Siz bu hafta ishingizni yuborgansiz.", show_alert=True)
            logger.error("Tanlov ishi saqlanmadi (%s): %s", uid, err)
            return await call.answer("❌ Saqlanmadi. Birozdan keyin qayta urining.", show_alert=True)
        e["name"] = next((x["name"] for x in await entries(r["id"]) if x["id"] == e["id"]), call.from_user.full_name)
        await publish_entry(bot, cfg, r, e)
    await state.clear()
    await call.answer("✅ Qabul qilindi")
    with contextlib.suppress(Exception):
        await call.message.edit_text(f"✅ <b>Ishingiz qabul qilindi!</b> Raqami: <b>№{e['id']}</b>\n"
                                     f"📅 Hafta: {period(r)}\n\nBalingiz natija chiqqanda shu yerga, faqat o'zingizga yuboriladi.")
    await push(bot, cfg, settings.kassa_boss_id, caption(e, r), card_kb(cfg, e, await entries(r["id"]), True), e)
    if not e["group_msg"]:
        await push(bot, cfg, settings.admin_id, f"⚠️ №{e['id']} ish qabul qilindi, lekin tanlov guruhiga joylanmadi. Bot guruhda "
                                                "adminmi? Har 5 daqiqada qayta urinaman.")


# ── Boshliq: ko'rish va baholash ──────────────────────────────────────────
def card_kb(cfg: dict, e: dict, rows: list[dict], judge: bool) -> InlineKeyboardMarkup:
    ids = [x["id"] for x in rows]
    i = ids.index(e["id"]) if e["id"] in ids else 0
    nums = [Btn(text=str(n), callback_data=f"tn:s:{e['id']}:{n}") for n in range(1, 11)] \
        if judge and not e.get("score") else []
    url = link(cfg, e)
    nav = [Btn(text="◀️", callback_data=f"tn:v:{ids[i - 1]}"), Btn(text=f"{i + 1}/{len(ids)}", callback_data="tn:x0"),
           Btn(text="▶️", callback_data=f"tn:v:{ids[(i + 1) % len(ids)]}")] if len(ids) > 1 else []
    return kb(nums[:5], nums[5:], [Btn(text="🔗 Guruhda ko'rish", url=url)] if url else [], nav,
              [Btn(text="📋 Ro'yxat va ballar", callback_data=f"tn:l:{e['round_id']}"),
               Btn(text="🏆 G'oliblar", callback_data="tn:h:0")])


async def access(call: CallbackQuery, view: bool = False) -> dict | None:
    """Ballarni faqat boshliq va bosh admin ko'radi. view — faqat ko'rish: tanlov o'chiq bo'lsa ham ochiq."""
    cfg = await config()
    if (here(cfg) or (view and cfg["bot"] == runtime.bot_username)) and (is_judge(cfg, call.from_user.id) or is_head_admin(call.from_user.id)):
        return cfg
    await call.answer("⛔ Ruxsat yo'q yoki tanlov o'chiq", show_alert=True)
    return None


async def list_view(cfg: dict, r: dict, uid: int) -> tuple[str, InlineKeyboardMarkup]:
    rows, all_ = await entries(r["id"]), await rounds(cfg)
    names = {"qabul": "📥 Ish qabul qilinmoqda", "baholash": "⭐ Baholanmoqda", "natija": "🎁 Taqdirlash kutilmoqda",
             "elon": "⏳ Bosh admin tasdig'i kutilmoqda", "yopiq": "✅ Yakunlangan"}
    text = rating(cfg, r, rows, "TANLOV ISHLARI VA BALLAR") + f"\n\n{names[r['status']]}"
    if r["status"] in ("natija", "elon", "yopiq"):
        text += f"\n\n{winners_text(r, rows)}{await prize_text(r, rows)}"
    wait = [e for e in rows if not e.get("score")]
    ids = [x["id"] for x in all_]
    i = ids.index(r["id"])
    act = []
    if rows:
        first = wait[0] if wait else rows[0]
        act = [Btn(text=f"⭐ Baholash ({len(wait)})" if wait and is_judge(cfg, uid) else "👁 Ishlarni ko'rish",
                   callback_data=f"tn:v:{first['id']}")]
    late = [Btn(text="⏳ Muddatni cho'zish", callback_data=f"tn:x:{r['id']}")] \
        if is_head_admin(uid) and r["status"] == "baholash" else []
    award = award_kb(r).inline_keyboard if is_judge(cfg, uid) and r["status"] == "natija" else []
    check = confirm_kb(r).inline_keyboard if is_head_admin(uid) and r["status"] == "elon" else []
    if r["status"] in ("natija", "elon") and not award and not check:
        check = [[prize_btn(r)]]
    nav = ([Btn(text="◀️ Oldingi hafta", callback_data=f"tn:l:{ids[i - 1]}")] if i else []) + \
          ([Btn(text="Keyingi hafta ▶️", callback_data=f"tn:l:{ids[i + 1]}")] if i + 1 < len(ids) else [])
    return text, kb(act, late, *award, *check, nav, [Btn(text="🏆 G'oliblar tarixi", callback_data="tn:h:0")])


async def history_view(cfg: dict, page: int) -> tuple[str, InlineKeyboardMarkup]:
    """Qaysi haftada kim va qaysi fayli bilan yutgan (yangisi tepada). Tugma — yutgan faylning o'zi."""
    all_ = [r for r in reversed(await rounds(cfg, status="in.(natija,elon,yopiq)"))]
    if not all_:
        return "🏆 <b>G'OLIBLAR TARIXI</b>\n\nHali natijasi chiqqan hafta yo'q.", kb()
    pages = -(-len(all_) // PAGE)
    page = min(max(page, 0), pages - 1)
    part = all_[page * PAGE:(page + 1) * PAGE]
    works, lines, btns = await entries(*(r["id"] for r in part)), ["🏆 <b>G'OLIBLAR TARIXI</b>"], []
    for r in part:
        rows = [e for e in works if e["round_id"] == r["id"]]
        best, ads = winners(rows), r.get("ads") or []
        lines.append(f"\n{'➖' * 10}\n📅 <b>{period(r)}</b>" + ("" if r["status"] == "yopiq" else " · ⏳ hali taqdirlanmagan"))
        for e in best:
            url = link(cfg, e)
            no = f'<a href="{url}">№{e["id"]}</a>' if url else f"№{e['id']}"
            lines.append(f"🎨 {mention(e['staff_id'], e['name'])} — <b>{e['score']} ball</b> · {KINDS[e['kind']]} {no}")
            btns.append([Btn(text=f"{KINDS[e['kind']].split()[0]} {period(r)[:13]} · {e['name']} ({e['score']})",
                             callback_data=f"tn:v:{e['id']}")])
        lines += [f"📣 {mention(a['id'], a['name'])} — <b>{a['total']} ta</b> reklama" for a in ads]
        if money := await shares(r, rows):
            lines.append("💰 " + ", ".join(f"{html.escape(p['name'])}: <b>{fmt(p['sum'])} so'm</b>" for p in money))
        if not best and not ads:
            lines.append("G'olib yo'q")
    nav = [Btn(text="◀️ Yangiroq", callback_data=f"tn:h:{page - 1}")] if page else []
    if page + 1 < pages:
        nav.append(Btn(text="Oldingilari ▶️", callback_data=f"tn:h:{page + 1}"))
    return "\n".join(lines) + "\n\n👇 Yutgan faylni ko'rish:" * bool(btns), kb(*btns, nav)


@router.message(Command("goliblar"), F.chat.type == "private")
async def cmd_history(msg: Message):
    uid, cfg = msg.from_user.id, await config()
    if not (uid == settings.kassa_boss_id or is_head_admin(uid)):
        return
    if cfg["bot"] and cfg["bot"] != runtime.bot_username:
        return await msg.answer(f"🎯 Tanlov @{cfg['bot']} botida. O'sha yerda /goliblar yuboring.")
    text, markup = await history_view(cfg, 0)
    await msg.answer(text, reply_markup=markup, disable_web_page_preview=True)


@router.message(Command("baholash"), F.chat.type == "private")
async def cmd_judge(msg: Message, state: FSMContext):
    uid, cfg = msg.from_user.id, await config()
    if not (uid == settings.kassa_boss_id or is_head_admin(uid)):
        return
    await state.clear()
    if not here(cfg):
        return await msg.answer("🎯 Tanlov hozir o'chiq. O'tgan g'oliblar: /goliblar" if cfg["mode"] == OFF else f"🎯 Tanlov @{cfg['bot']} botida.")
    await ensure_round(cfg)
    all_ = await rounds(cfg)
    r = next((x for x in all_ if x["status"] != "yopiq"), all_[-1])      # eng eski yakunlanmagan hafta
    text, markup = await list_view(cfg, r, uid)
    await msg.answer(text, reply_markup=markup, disable_web_page_preview=True)


@router.callback_query(F.data == "tn:x0")
async def cb_noop(call: CallbackQuery):
    await call.answer()


@router.callback_query(F.data.regexp(r"^tn:[lvh]:\d+$"))
async def cb_view(call: CallbackQuery, bot: Bot):
    """Ro'yxat yoki bitta ish: eski xabar o'rniga yangisi (rasm ↔ matn tahrirlab bo'lmaydi)."""
    if not (cfg := await access(call, view=True)):
        return
    _, what, _id = call.data.split(":")
    uid, e = call.from_user.id, None
    row = None if what == "h" else await one("contest_rounds" if what == "l" else "contest_entries", int(_id))
    if not row and what != "h":
        return await call.answer("Topilmadi", show_alert=True)
    await call.answer()
    if what == "h":
        text, markup = await history_view(cfg, int(_id))
    elif what == "l":
        text, markup = await list_view(cfg, row, uid)
    else:
        r, rows = await one("contest_rounds", row["round_id"]), await entries(row["round_id"])
        e = next(x for x in rows if x["id"] == row["id"])
        text, markup = caption(e, r), card_kb(cfg, e, rows, is_judge(cfg, uid))
    await send(bot, uid, text, markup, e)
    with contextlib.suppress(Exception):
        await call.message.delete()


@router.callback_query(F.data.regexp(r"^tn:s:\d+:\d+$"))
async def cb_ask(call: CallbackQuery):
    """Ball tanlandi — tasdiq so'raladi: qo'yilgan ball o'zgarmaydi. 0 — tanlovga qaytish."""
    if not (cfg := await access(call)):
        return
    _, _, _id, n = call.data.split(":")
    if not is_judge(cfg, call.from_user.id):
        return await call.answer("⛔ Faqat boshliq baholaydi", show_alert=True)
    e = await one("contest_entries", int(_id))
    if not e:
        return await call.answer("Topilmadi", show_alert=True)
    await call.answer(f"{n} ball tanlandi. Tasdiqlang." if int(n) and not e["score"] else "")
    markup = card_kb(cfg, e, await entries(e["round_id"]), True) if e["score"] or not int(n) else kb(
        [Btn(text=f"✅ {n} ball — tasdiqlayman (o'zgarmaydi)", callback_data=f"tn:S:{_id}:{n}")],
        [Btn(text="⬅️ Boshqa ball", callback_data=f"tn:s:{_id}:0")])
    with contextlib.suppress(Exception):
        await call.message.edit_reply_markup(reply_markup=markup)


@router.callback_query(F.data.regexp(r"^tn:S:\d+:([1-9]|10)$"))
async def cb_score(call: CallbackQuery, bot: Bot):
    if not (cfg := await access(call)):
        return
    if not is_judge(cfg, call.from_user.id):
        return await call.answer("⛔ Faqat boshliq baholaydi", show_alert=True)
    _, _, _id, n = call.data.split(":")
    got = await db.update("contest_entries", {"score": int(n), "scored_at": now().isoformat()}, returning=True,
                          id=f"eq.{_id}", score="is.null")
    e0 = got[0] if got else await one("contest_entries", int(_id))
    if not e0:
        return await call.answer("Topilmadi", show_alert=True)
    r, rows = await one("contest_rounds", e0["round_id"]), await entries(e0["round_id"])
    e = next(x for x in rows if x["id"] == e0["id"])
    await call.answer(f"✅ {n} ball qo'yildi" if got else f"🔒 Allaqachon baholangan: {e['score']} ball", show_alert=not got)
    wait = [x for x in rows if not x["score"]]
    markup = card_kb(cfg, e, rows, True)
    if wait:
        markup.inline_keyboard.insert(0, [Btn(text=f"⏭ Keyingi baholanmagan ({len(wait)})", callback_data=f"tn:v:{wait[0]['id']}")])
    with contextlib.suppress(Exception):
        await call.message.edit_caption(caption=caption(e, r), reply_markup=markup)
    if not got:
        return
    if e["group_msg"]:
        with contextlib.suppress(Exception):
            await bot.edit_message_caption(chat_id=cfg["chat"], message_id=e["group_msg"], caption=caption(e, r))
    if not wait and r["status"] == "baholash":
        text = rating(cfg, r, rows, "HAMMA ISHLAR BAHOLANDI")
        if ts(r["announce_at"]) > now():
            text += f"\n\n📣 Natija {ts(r['announce_at']):%d.%m soat %H:%M} da e'lon qilinadi."
        for uid in {settings.kassa_boss_id, settings.admin_id}:
            await push(bot, cfg, uid, text)
        await tick(bot)


# ── Bosqichlar: har 5 daqiqada tekshiriladi ───────────────────────────────
def slot_key(at: datetime, slots) -> str | None:
    """Hozir eslatma vaqti bo'lsa — uning kaliti (bir vaqtda ikki marta yuborilmasligi uchun)."""
    for t in slots:
        start = datetime.combine(at.date(), t, TZ)
        if start <= at < start + SLOT_WINDOW:
            return f"{start:%Y-%m-%d %H:%M}"
    return None


def due_slot(r: dict, at: datetime) -> str | None:
    if r["status"] == "baholash" and at < ts(r["judge_until"]):
        slots = [EARLY_SLOTS[at.weekday()]] if at.weekday() in EARLY_SLOTS else []
    else:
        slots = WORK_SLOTS if at.weekday() < 5 else []
    key = slot_key(at, slots)
    return key if key and key != r.get("remind_key") else None


def prize_btn(r: dict) -> Btn:
    return Btn(text="💰 Summani o'zgartirish", callback_data=f"tn:p:{r['id']}")


def award_kb(r: dict) -> InlineKeyboardMarkup:
    return kb([Btn(text="✅ Natija e'lon qilindi", callback_data=f"tn:a:{r['id']}")], [prize_btn(r)])


def confirm_kb(r: dict) -> InlineKeyboardMarkup:
    return kb([Btn(text="✅ Ha, taqdirlandi — yakunlash", callback_data=f"tn:c:{r['id']}")],
              [Btn(text="↩️ Yo'q, ortga qaytarish", callback_data=f"tn:b:{r['id']}")], [prize_btn(r)])


async def close_submissions(bot: Bot, cfg: dict, r: dict) -> None:
    if not await move(r, "baholash"):
        return
    r["status"] = "baholash"
    rows = await entries(r["id"])
    wait = [e for e in rows if not e["score"]]
    sent = {e["staff_id"] for e in rows}
    missed = [s for s in await participants(cfg) if s["id"] not in sent]
    boss = f"⌛ <b>Tanlovga ish qabul qilish tugadi</b>\n📅 Hafta: {period(r)}\n📂 Ishlar: {len(rows)} ta"
    if wait:
        await push(bot, cfg, settings.kassa_boss_id, f"{boss}\n⏳ Baholanmagan: <b>{len(wait)} ta</b>\n\n"
                   f"⭐ {ts(r['judge_until']):%d.%m soat %H:%M} gacha 1 dan 10 gacha ball qo'ying.",
                   kb([Btn(text=f"⭐ Baholash ({len(wait)})", callback_data=f"tn:v:{wait[0]['id']}")]))
    text = boss + (f"\n\n🚫 <b>Yubormaganlar ({len(missed)}):</b>\n" + "\n".join(
        f"• {mention(s['id'], name_of(s))}" for s in missed) if missed else "\n\n✅ Hamma ish yubordi.")
    await push(bot, cfg, settings.admin_id, text,
               kb([Btn(text="⏳ Muddatni cho'zish", callback_data=f"tn:x:{r['id']}")]) if missed else None)


async def publish(bot: Bot, cfg: dict, r: dict, rows: list[dict]) -> None:
    """Natija: ball — har kimning o'ziga; g'oliblik — g'olib, boshliq va bosh adminga; hammasi — yopiq guruhga."""
    at = now()
    r["ads"] = top_ads(await totals(*ad_days(r)))
    nothing = not winners(rows) and not r["ads"]
    if not await move(r, "yopiq" if nothing else "natija", ads=r["ads"], remind_key=slot_key(at, WORK_SLOTS)):
        return
    r["status"] = "yopiq" if nothing else "natija"
    if nothing:
        await push(bot, cfg, settings.admin_id, f"🎯 Tanlov ({period(r)}): ish ham, screenshot ham yo'q. Hafta yopildi.")
        return
    best, ads, failed = {e["staff_id"] for e in winners(rows)}, {a["id"]: a for a in r["ads"]}, []
    names = {**{a["id"]: a["name"] for a in r["ads"]}, **{e["staff_id"]: e["name"] for e in rows}}
    mine = {e["staff_id"]: e for e in rows}
    for uid, name in names.items():
        text = f"🎯 <b>Haftalik tanlov natijasi</b>\n📅 {period(r)}\n"
        if uid in mine:
            text += f"\n⭐ №{mine[uid]['id']} ishingiz: <b>{mine[uid]['score']}/10 ball</b>"
        if uid in best:
            text += "\n🏆 <b>Tabriklaymiz! Siz eng yaxshi ish bo'yicha g'olibsiz!</b>"
        if uid in ads:
            text += f"\n📣 <b>Tabriklaymiz! Siz eng ko'p reklama tarqatdingiz: {ads[uid]['total']} ta!</b>"
        if uid in best or uid in ads:
            text += "\n\n🤫 G'oliblar taqdirlash paytida e'lon qilinadi, ungacha hech kimga aytmang."
        else:
            text += "\n\n💪 Qatnashganingiz uchun rahmat! Keyingi haftada ham ishingizni kutamiz."
        if not await push(bot, cfg, uid, text):
            failed.append(mention(uid, name))
        await asyncio.sleep(0.05)
    full = f"{rating(cfg, r, rows, 'TANLOV NATIJASI')}\n\n{winners_text(r, rows)}"
    try:
        await send(bot, cfg["chat"], full + "\n\n🎉 <b>G'oliblarni tabriklaymiz!</b>")
    except Exception as e:  # noqa: BLE001
        logger.error("Tanlov natijasi guruhga yuborilmadi: %s", e)
    await ask_award(bot, cfg, r, rows, full)
    note = f"\n\n⚠️ Natija yetib bormadi: {', '.join(failed)}" if failed else ""
    await push(bot, cfg, settings.admin_id, f"{full}{await prize_text(r, rows)}{note}",
               kb([Btn(text="👁 Ishlarni ko'rish", callback_data=f"tn:v:{ranked(rows)[0][1]['id']}")] if rows else [],
                  [prize_btn(r)]))


async def ask_award(bot: Bot, cfg: dict, r: dict, rows: list[dict], head: str = "") -> None:
    head = head or f"⏰ <b>Eslatma: tanlov g'oliblari hali taqdirlanmadi</b>\n📅 Hafta: {period(r)}\n\n{winners_text(r, rows)}"
    await push(bot, cfg, settings.kassa_boss_id,
               f"{head}{await prize_text(r, rows)}\n\n🎁 <b>G'oliblarni taqdirlang va natijani barcha xodimlarga e'lon "
               "qiling.</b> Shundan keyin tugmani bosing:", award_kb(r))


async def step(bot: Bot, cfg: dict, r: dict, force: bool) -> None:
    at = now()
    if r["status"] == "qabul" and at >= ts(r["submit_until"]):
        await close_submissions(bot, cfg, r)
    if r["status"] == "qabul":
        return
    rows = await entries(r["id"])
    for e in rows:
        if not e["group_msg"]:
            await publish_entry(bot, cfg, r, e)
    if r["status"] == "baholash":
        wait = [e for e in rows if not e["score"]]
        sent = {e["staff_id"] for e in rows}
        late = [u for u in await extensions(r["id"]) if u not in sent]
        if not wait:
            # Kechasi emas: 08:00–20:00 oralig'ida
            if not late and at >= ts(r["announce_at"]) and (force or 8 <= at.hour < 20):
                await publish(bot, cfg, r, rows)
            return
        over = at >= ts(r["judge_until"])
        key = due_slot(r, at)
        if (over and not r["overdue"]) or key:
            await db.update("contest_rounds", {"overdue": over, "remind_key": key or r["remind_key"]}, id=f"eq.{r['id']}")
            head = "🚨 <b>Baholash muddati tugadi, lekin baholanmagan ishlar bor</b>" if over else \
                f"⏰ <b>Eslatma: {ts(r['judge_until']):%d.%m soat %H:%M} gacha baholash kerak</b>"
            text = f"{head}\n📅 Hafta: {period(r)}\n\n" + "\n".join(
                f"{i}. №{e['id']} — {mention(e['staff_id'], e['name'])} · {KINDS[e['kind']]}" for i, e in enumerate(wait, 1))
            await push(bot, cfg, settings.kassa_boss_id, text,
                       kb([Btn(text=f"⭐ Baholash ({len(wait)})", callback_data=f"tn:v:{wait[0]['id']}")]))
            await push(bot, cfg, settings.admin_id, text)
        return
    if key := due_slot(r, at):
        await db.update("contest_rounds", {"remind_key": key}, id=f"eq.{r['id']}")
        if r["status"] == "natija":
            await ask_award(bot, cfg, r, rows)
        else:
            await ask_confirm(bot, cfg, r, rows)


def left(until: datetime) -> str:
    d = until - now()
    return f"{d.days} kun" if d.days else f"{max(d.seconds // 3600, 1)} soat"


async def nudge(bot: Bot, cfg: dict) -> None:
    """Shu haftaga ish yubormagan xodimlarga kuniga ikki marta eslatma (muddati cho'zilganlarga ham)."""
    at = now()
    r = next((x for x in await rounds(cfg, status="eq.qabul") if ts(x["submit_until"]) > at), None)
    key = slot_key(at, NUDGE_SLOTS)
    if not r or not key or key == r["nudge_key"]:
        return
    await db.update("contest_rounds", {"nudge_key": key}, id=f"eq.{r['id']}")
    failed = []
    for s in await participants(cfg):
        target, until, mine = await place_for(cfg, s["id"])
        if not target or mine:
            continue
        head = "📣 <b>Yangi tanlov haftasi boshlandi!</b>" if not r["nudge_key"] and target["id"] == r["id"] else \
            "⏰ <b>Siz bu haftalik tanlovga hali ish yubormadingiz!</b>"
        ok = await push(bot, cfg, s["id"], f"{head}\n\n🎯 Har bir xodim tanlovda ishtirok etishi kerak.\n\n{HOWTO}"
                        f"\n\n⏳ Muddat: <b>{until:%d.%m soat %H:%M}"
                        f"</b> gacha ({left(until)} qoldi)\n🎁 G'oliblar rag'batlantiriladi.",
                        kb([Btn(text="📤 Ishtirok etish", callback_data="tn:join")]))
        if not ok:
            failed.append(mention(s["id"], name_of(s)))
        await asyncio.sleep(0.05)
    if failed and not r["nudge_key"]:           # haftada bir marta yetarli
        await push(bot, cfg, settings.admin_id, "⚠️ Tanlov eslatmasi yetib bormadi (botda /start bosmagan yoki bloklagan): "
                   + ", ".join(failed))


async def tick(bot: Bot, force: bool = False) -> None:
    cfg = await config()
    if not here(cfg):
        return
    async with _lock:
        try:
            await ensure_round(cfg)
            for r in await rounds(cfg, status="neq.yopiq"):
                await step(bot, cfg, r, force)
            await nudge(bot, cfg)
        except DBError as e:
            logger.error("Tanlov bosqichi bajarilmadi: %s", e)


# ── Taqdirlash: boshliq → bosh admin ──────────────────────────────────────
async def ask_confirm(bot: Bot, cfg: dict, r: dict, rows: list[dict]) -> None:
    await push(bot, cfg, settings.admin_id,
               f"👔 <b>Boshliq natija e'lon qilinganini bildirdi</b>\n📅 Hafta: {period(r)}\n\n{winners_text(r, rows)}"
               f"{await prize_text(r, rows)}\n\nG'oliblar haqiqatan taqdirlandimi?", confirm_kb(r))


@router.callback_query(F.data.regexp(r"^tn:[acb]:\d+$"))
async def cb_award(call: CallbackQuery, bot: Bot):
    """a — boshliq e'lon qildi; c — bosh admin tasdiqladi; b — bosh admin ortga qaytardi."""
    if not (cfg := await access(call)):
        return
    _, act, _id = call.data.split(":")
    if not (is_judge(cfg, call.from_user.id) if act == "a" else is_head_admin(call.from_user.id)):
        return await call.answer("⛔ Bu tugma siz uchun emas", show_alert=True)
    r = await one("contest_rounds", int(_id))
    p1, p2 = await prizes(r or {})
    need, new, extra = {"a": ("natija", "elon", {"boss_at": now().isoformat()}),
                        "c": ("elon", "yopiq", {"admin_at": now().isoformat(), "prize_1": p1, "prize_2": p2}),
                        "b": ("elon", "natija", {"boss_at": None})}[act]
    if not r or r["status"] != need or not await move(r, new, **extra):
        return await call.answer("ℹ️ Bu bosqich allaqachon o'tgan", show_alert=True)
    await call.answer("✅")
    r["status"] = new
    with contextlib.suppress(Exception):
        await call.message.edit_reply_markup(reply_markup=None)
    rows = await entries(r["id"])
    if act == "a":
        await call.message.answer("✅ Qabul qilindi. Bosh admin tasdiqlagach, hafta yakunlanadi.")
        await ask_confirm(bot, cfg, r, rows)
    elif act == "b":
        await call.message.answer("↩️ Jarayon ortga qaytarildi. Boshliqqa eslatma boradi.")
        await ask_award(bot, cfg, r, rows, f"↩️ <b>Bosh admin tasdiqlamadi: natija hali e'lon qilinmagan</b>\n"
                                           f"📅 Hafta: {period(r)}\n\n{winners_text(r, rows)}")
    else:
        for uid in {settings.kassa_boss_id, settings.admin_id}:
            await push(bot, cfg, uid, f"🏁 <b>Tanlov yakunlandi</b>\n📅 Hafta: {period(r)}\nG'oliblar taqdirlandi. Rahmat!")


@router.callback_query(F.data.regexp(r"^tn:p:\d+$"))
async def cb_prize(call: CallbackQuery, state: FSMContext):
    if not await access(call):
        return
    await call.answer()                                         # access: faqat boshliq yoki bosh admin
    await state.set_state(TanlovFSM.prize)
    await state.update_data(round=int(call.data.split(":")[2]))
    await call.message.answer("💰 1- va 2-yo'nalish summasini orasiga bo'sh joy qo'yib yuboring.\n"
                              "Masalan: <code>60000 40000</code>\nMablag' ajratilmasa: <code>0 0</code>", reply_markup=kb(CANCEL))


@router.message(TanlovFSM.prize, F.chat.type == "private", F.text, ~F.text.startswith("/"))
async def on_prize(msg: Message, bot: Bot, state: FSMContext):
    found = re.fullmatch(r"\s*(\d{1,9})\s+(\d{1,9})\s*", msg.text)
    if not found:
        return await msg.answer("⚠️ Ikkita son yuboring, masalan: <code>60000 40000</code>", reply_markup=kb(CANCEL))
    uid, cfg, _id = msg.from_user.id, await config(), (await state.get_data()).get("round")
    await state.clear()
    if not here(cfg) or not (is_judge(cfg, uid) or is_head_admin(uid)) or not _id:
        return
    got = await db.update("contest_rounds", {"prize_1": int(found[1]), "prize_2": int(found[2])}, returning=True,
                          id=f"eq.{_id}", status="in.(natija,elon)")
    if not got:
        return await msg.answer("ℹ️ Bu hafta uchun summani endi o'zgartirib bo'lmaydi.")
    r, rows = got[0], await entries(_id)
    text = await prize_text(r, rows) or "\n\nBu hafta mablag' ajratilmadi: xabarlarda summa yozilmaydi."
    await msg.answer(f"✅ Saqlandi.{text}",
                     reply_markup=award_kb(r) if is_judge(cfg, uid) and r["status"] == "natija" else kb([prize_btn(r)]))
    # Ikkinchi tomon ham bilib turadi
    other, who = (settings.kassa_boss_id, "Bosh admin") if is_head_admin(uid) else (settings.admin_id, "Boshliq")
    await push(bot, cfg, other, f"💰 <b>{who} summani o'zgartirdi</b>\n📅 Hafta: {period(r)}{text}")


# ── Muddatni cho'zish — faqat bosh admin ──────────────────────────────────
def until_options(at: datetime) -> list[datetime]:
    """Bugun 18:00, ertaga 18:00, yakshanba 20:00 — hali kelmaganlari."""
    day = at.date()
    out = {datetime.combine(day, time(18), TZ), datetime.combine(day + timedelta(days=1), time(18), TZ),
           datetime.combine(day + timedelta(days=(6 - day.weekday()) % 7), time(20), TZ)}
    return sorted(t for t in out if t > at + timedelta(minutes=30))


async def missing(cfg: dict, round_id: int) -> list[dict]:
    sent = {e["staff_id"] for e in await entries(round_id)}
    return [s for s in await participants(cfg) if s["id"] not in sent]


@router.callback_query(F.data.regexp(r"^tn:x:\d+(:\d+){0,2}$"), IsHeadAdmin())
async def cb_extend(call: CallbackQuery, bot: Bot):
    """tn:x:<hafta>[:<xodim, 0 — hammasi>[:<vaqt>]] — kim → qachongacha → saqlash."""
    if not (cfg := await access(call)):
        return
    _id, *rest = (int(x) for x in call.data.split(":")[2:])
    r = await one("contest_rounds", _id)
    if not r or r["status"] != "baholash":
        return await call.answer("ℹ️ Bu hafta uchun muddatni cho'zib bo'lmaydi", show_alert=True)
    people = await missing(cfg, _id)
    if not people:
        return await call.answer("✅ Hamma ish yuborgan", show_alert=True)
    if not rest:
        await call.answer()
        rows = [[Btn(text=name_of(s), callback_data=f"tn:x:{_id}:{s['id']}")] for s in people]
        return await call.message.answer(f"⏳ <b>Muddatni kimga cho'zamiz?</b>\n📅 Hafta: {period(r)}", reply_markup=kb(
            [Btn(text=f"👥 Hammasiga ({len(people)})", callback_data=f"tn:x:{_id}:0")], *rows))
    chosen = [s for s in people if rest[0] in (0, s["id"])]
    if not chosen:
        return await call.answer("ℹ️ Bu xodim ishini yuborgan", show_alert=True)
    if len(rest) == 1:
        await call.answer()
        who = "Hammasiga" if not rest[0] else html.escape(name_of(chosen[0]))
        return await call.message.edit_text(f"⏳ <b>{who}</b> — qachongacha?", reply_markup=kb(*[
            [Btn(text=f"{t:%d.%m soat %H:%M} gacha", callback_data=f"tn:x:{_id}:{rest[0]}:{int(t.timestamp())}")]
            for t in until_options(now())]))
    until = datetime.fromtimestamp(rest[1], TZ)
    if until <= now():
        return await call.answer("⚠️ Bu vaqt o'tib ketgan", show_alert=True)
    await db.upsert("contest_extensions", [{"round_id": _id, "staff_id": s["id"], "until": until.isoformat()} for s in chosen],
                    on_conflict="round_id,staff_id")
    await call.answer("✅ Cho'zildi")
    failed = [mention(s["id"], name_of(s)) for s in chosen if not await push(
        bot, cfg, s["id"], f"⏳ <b>Tanlov uchun muddatingiz cho'zildi</b>\n📅 Hafta: {period(r)}\n"
                           f"Ishingizni <b>{until:%d.%m soat %H:%M}</b> gacha /tanlov orqali yuboring.")]
    names = ", ".join(mention(s["id"], name_of(s)) for s in chosen)
    done = f"⏳ Muddat <b>{until:%d.%m soat %H:%M}</b> gacha cho'zildi: {names}"
    await call.message.edit_text(done + (f"\n\n⚠️ Xabar yetib bormadi: {', '.join(failed)}" if failed else ""))
    await push(bot, cfg, settings.kassa_boss_id, f"ℹ️ Tanlov ({period(r)}). {done}")


# ── Sozlash — faqat bosh admin ────────────────────────────────────────────
@router.message(Command("tanlov_guruh"), IsHeadAdmin())
async def cmd_group(msg: Message, bot: Bot):
    if msg.chat.type == "private":
        return await msg.answer("ℹ️ Bu buyruqni tanlov uchun ochilgan yopiq guruhda yuboring (bot o'sha yerda admin bo'lsin).")
    if msg.chat.type != "supergroup":
        return await msg.answer("⚠️ Guruh sozlamalarida \"Yangi a'zolar uchun chat tarixi\"ni <b>Ko'rinadigan</b> qiling va "
                                "buyruqni qayta yuboring. Shunda har bir ishga havola ishlaydi.")
    if msg.chat.id == settings.group_id:
        return await msg.answer("⚠️ Bu reklama guruhi: bu yerda ballarni hamma ko'radi. Tanlov uchun alohida guruh oching.")
    cfg = await config()
    await kv_set(KV, {**cfg, "chat": msg.chat.id, "bot": runtime.bot_username})
    await msg.answer("✅ <b>Tanlov guruhi sifatida saqlandi.</b>\n\n🔒 Bu yerda hamma ishlar va ballar ochiq ko'rinadi, "
                     "shuning uchun guruhda faqat bosh admin va boshliq bo'lsin.\nDavomi: botning o'zida /tanlov_sozlama")


async def settings_view(bot: Bot, cfg: dict) -> tuple[str, InlineKeyboardMarkup]:
    mode = {OFF: "🔴 O'chiq", TEST: "🧪 Sinov (faqat siz ko'rasiz)", ON: "🟢 Yoniq"}[cfg["mode"]]
    group = "ulanmagan ❌"
    if cfg["chat"]:
        group = f"ulangan (@{cfg['bot']})"
        with contextlib.suppress(Exception):
            n = await bot.get_chat_member_count(cfg["chat"])
            group = f"{html.escape((await bot.get_chat(cfg['chat'])).title or '')} — {n} a'zo (@{cfg['bot']})"
    plan = await prizes({})
    money = " + ".join(fmt(p) for p in plan) + " so'm" if any(plan) else "mablag' ajratilmagan"
    text = (f"🎯 <b>Haftalik tanlov — sozlama</b>\n\nHolati: <b>{mode}</b>\n👥 Guruh: {group}\n"
            f"👔 Boshliq: {'bor ✅' if settings.kassa_boss_id else 'BOSS_ID kiritilmagan ❌'}\n"
            f"💰 Reja: {money}\n\n"
            "📥 Juma 08:00 gacha qabul → ⭐ dushanba 10:00 gacha baho → 📣 dushanba 09:30 natija\n"
            "🔔 Ish yubormaganlarga har kuni 11:00 va 17:30 da eslatma\n🏆 O'tgan g'oliblar: /goliblar\n\n"
            "Shart matni va summalar: /tahrir → Matn va kontaktlar\nGuruhni ulash: guruhda /tanlov_guruh")
    btns = {OFF: Btn(text="🔴 O'chirish", callback_data=f"tn:m:{OFF}"), TEST: Btn(text="🧪 Sinov", callback_data=f"tn:m:{TEST}"),
            ON: Btn(text="🟢 Yoqish", callback_data=f"tn:m:{ON}")}
    test = [[Btn(text="⏩ Keyingi bosqich (muddat tugadi)", callback_data="tn:fast")],
            [Btn(text="🔄 Sinovni boshidan", callback_data=f"tn:m:{TEST}")]] if cfg["mode"] == TEST else []
    return text, kb([b for k, b in btns.items() if k != cfg["mode"]], *test)


@router.message(Command("tanlov_sozlama"), IsHeadAdmin(), F.chat.type == "private")
async def cmd_settings(msg: Message, bot: Bot):
    text, markup = await settings_view(bot, await config())
    await msg.answer(text, reply_markup=markup)


async def mode_problem(bot: Bot, cfg: dict, mode: str) -> str | None:
    if mode == OFF:
        return None
    if not cfg["chat"]:
        return "Avval yopiq guruhda /tanlov_guruh buyrug'ini yuboring"
    if cfg["bot"] != runtime.bot_username:
        return f"Guruh @{cfg['bot']} botiga ulangan. Shu botni guruhga qo'shib, /tanlov_guruh yuboring"
    if not settings.kassa_boss_id:
        return "Serverda BOSS_ID kiritilmagan"
    for chat, who in [(cfg["chat"], "guruhga")] + ([(settings.kassa_boss_id, "boshliqqa")] if mode == ON else []):
        try:
            await bot.send_chat_action(chat, "typing")          # xabar bormaydi, faqat yozish huquqi tekshiriladi
        except Exception:  # noqa: BLE001
            return f"Bot {who} yoza olmayapti"
    return None


@router.callback_query(F.data.startswith("tn:m:"), IsHeadAdmin())
async def cb_mode(call: CallbackQuery, bot: Bot):
    mode, cfg = call.data[5:], await config()
    if mode not in (OFF, TEST, ON):
        return await call.answer()
    if problem := await mode_problem(bot, cfg, mode):
        return await call.answer(f"⚠️ {problem}", show_alert=True)
    await db.delete("contest_rounds", test="is.true")           # faqat sinov yozuvlari (haqiqiylari qoladi)
    cfg["mode"] = mode
    await kv_set(KV, cfg)
    if mode != OFF:
        for r in await rounds(cfg, status="eq.qabul", submit_until=f"lt.{now().isoformat()}"):
            if not await entries(r["id"]):      # tanlov o'chiq turgan davrdan qolgan bo'sh hafta
                await db.delete("contest_rounds", id=f"eq.{r['id']}")
        await ensure_round(cfg)
    await call.answer("✅ Saqlandi")
    text, markup = await settings_view(bot, cfg)
    with contextlib.suppress(Exception):
        await call.message.edit_text(text, reply_markup=markup)
    from handlers.commands import set_bot_commands
    await set_bot_commands(bot)


@router.callback_query(F.data == "tn:fast", IsHeadAdmin())
async def cb_fast(call: CallbackQuery, bot: Bot):
    """Sinov: kutib o'tirmasdan joriy muddatni tugatish."""
    cfg = await config()
    if cfg["mode"] != TEST or not here(cfg):
        return await call.answer("Faqat sinov rejimida", show_alert=True)
    r = next(iter(await rounds(cfg, status="in.(qabul,baholash)")), None)
    if not r:
        return await call.answer("Muddatli bosqich qolmadi: xabarlardagi tugmalar bilan davom eting", show_alert=True)
    past = (now() - timedelta(seconds=1)).isoformat()
    await db.update("contest_rounds", {"submit_until": past} if r["status"] == "qabul"
                    else {"announce_at": past, "judge_until": past}, id=f"eq.{r['id']}")
    await call.answer("⏩")
    await tick(bot, force=True)
