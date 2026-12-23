"""Reklama nazorati: xodimlar GROUP_ID guruhiga reklama screenshotini tashlaydi, bot hisoblaydi.

Avval Google Sheets'da har kun uchun ustun ochilardi (to'lib qolgan, sekin, tozalash kerak edi).
Endi: staff (xodimlar), ad_counts (kunlik son), ad_events (har bir rasm) jadvallari.
  • Ikkala bot ham guruhda bo'lsa — bir rasm bir marta sanaladi (ad_register, atomik).
  • Bir rasm bir kunda qayta yuborilsa — "dublikat" deyiladi.
  • Xodim rasmni guruhdan o'chirsa — sondan ham ayriladi (recheck). Telegram botga o'chirish haqida
    xabar bermaydi, shuning uchun bot rasmlar joyidaligini o'zi tekshirib turadi.
  • Sana ustunlari, tozalash, oylik birlashtirish kerak emas (/reklama_tozala olib tashlandi).
Ko'rish: web panel (/panel), Supabase -> hisobot.reklama_joriy_oy, yoki /download.
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import random
from datetime import date, datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import IS_MEMBER, IS_NOT_MEMBER, ChatMemberUpdatedFilter, Command
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from core.auth import IsAdmin, IsHeadAdmin, staff_ids
from core.config import TZ, settings
from core.db import DBError, db, kv_set

logger = logging.getLogger(__name__)
router = Router()

CHANNEL_LINK = "https://t.me/FORTUNABIZNES_GALLAOROL"
DAILY_TARGET, BIRTHDAY_TARGET = 2, 3
LEFT = "Chiqib ketdi"


def now() -> datetime:
    return datetime.now(TZ)


def in_group(m: Message) -> bool:
    return bool(settings.group_id) and m.chat.id == settings.group_id


# ── Xodimlar ──────────────────────────────────────────────────────────────
_known: set[int] = set()


async def notify_new(bot: Bot, user, back: bool) -> None:
    """Xodimlar ro'yxatiga kimdir tushganini bosh admin darhol bilsin."""
    if not settings.admin_id or user.id == settings.admin_id:
        return
    uname = f" · @{html.escape(user.username)}" if user.username else ""
    title = "🔄 <b>Xodim guruhga qaytdi</b>" if back else "🆕 <b>Xodimlar ro'yxatiga yangi odam tushdi</b>"
    with contextlib.suppress(Exception):
        await bot.send_message(settings.admin_id, f"{title}\n\n👤 {mention(user.id, user.full_name or 'Ismsiz')}{uname}\n"
                               f"🆔 <code>{user.id}</code>\n\nXodim bo'lmasa: uni guruhdan chiqaring yoki "
                               f"/panel → Xodimlar bo'limida holatini «{LEFT}» qiling.")


async def register(user, revive: bool = False, bot: Bot | None = None) -> bool:
    """Xodimni ro'yxatga oladi. True — yangi qo'shildi. bot berilsa — bosh adminga xabar boradi.

    Guruhda ikkala bot ham bo'lishi mumkin: bazadagi qatorni haqiqatan o'zgartirgan bittasi xabar beradi.
    """
    if user is None or user.is_bot or (user.id in _known and not revive):
        return False
    parts = (user.full_name or "").split(" ", 1)
    row = {"id": user.id, "username": user.username, "first_name": parts[0],
           "last_name": parts[1] if len(parts) > 1 else ""}
    try:
        changed = None
        existed = bool(await db.select("staff", select="id", id=f"eq.{user.id}"))
        if existed and revive:      # qaytgan xodim: admin tahrirlagan ism-familiya saqlanadi
            changed = await db.update("staff", {"status": "Faol"}, returning=True, id=f"eq.{user.id}", status="neq.Faol")
        elif not existed:
            changed = await db.upsert("staff", row, on_conflict="id", ignore=True, returning=True)
        _known.add(user.id)
        if not existed:
            await staff_ids(force=True)
        if changed and bot:
            await notify_new(bot, user, back=existed)
        return not existed
    except DBError as e:
        logger.error("Xodim saqlanmadi (%s): %s", user.id, e)
        return False


async def active_staff() -> list[dict]:
    return await db.select_all("staff", status=f"neq.{LEFT}", order="joined_at.asc")


def name_of(s: dict) -> str:
    return f"{s.get('first_name') or ''} {s.get('last_name') or ''}".strip() or "Noma'lum"


def mention(uid, name: str) -> str:
    return f'<a href="tg://user?id={uid}">{html.escape(name or "Xodim")}</a>'


def is_birthday(s: dict, day: date | None = None) -> bool:
    bd, d = s.get("birthday"), day or now().date()
    return bool(bd) and bd[5:10] == d.strftime("%m-%d")


def has_plan(uid: int) -> bool:
    """Boshliq (BOSS_ID) uchun reja majburiy emas: "bajarmadi" yozilmaydi. Screenshot tashlasa — hisoblanadi."""
    return uid != settings.kassa_boss_id


def target(s: dict) -> int:
    return BIRTHDAY_TARGET if is_birthday(s) else DAILY_TARGET


def bar(count: int, goal: int, width: int = 10) -> str:
    ratio = min(count / goal, 1.0) if goal else 0
    fill = round(ratio * width)
    return ("🟩" if ratio >= 1 else "🟨" if ratio >= 0.5 else "🟥") * fill + "⬜" * (width - fill)


def clip(text: str, limit: int = 4000) -> str:
    """Bitta xabarga sig'diradi: qator o'rtasidan kesilsa HTML teg ochiq qolib, Telegram xabarni rad etardi."""
    return text if len(text) <= limit else text[:max(text.rfind("\n", 0, limit), 0)] + "\n…"


async def send_long(bot: Bot, chat_id: int, text: str) -> None:
    while text:
        cut = len(text) if len(text) <= 3800 else (text.rfind("\n", 0, 3800) if text.rfind("\n", 0, 3800) > 0 else 3800)
        await bot.send_message(chat_id, text[:cut], disable_web_page_preview=True)
        text = text[cut:].lstrip("\n")


async def report(bot: Bot, text: str, chat_id: int = 0) -> None:
    """Guruhga (yoki chat_id ga) hisobot yuboradi; xato bo'lsa faqat jurnalga yozadi."""
    chat_id = chat_id or settings.group_id
    try:
        await send_long(bot, chat_id, text)
    except Exception as e:  # noqa: BLE001
        logger.error("Hisobot yuborilmadi (%s): %s", chat_id, e)


@router.chat_member(ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
async def on_join(event: ChatMemberUpdated, bot: Bot):
    if event.chat.id == settings.group_id:
        await register(event.new_chat_member.user, revive=True, bot=bot)


@router.chat_member(ChatMemberUpdatedFilter(IS_MEMBER >> IS_NOT_MEMBER))
async def on_leave(event: ChatMemberUpdated):
    u = event.new_chat_member.user
    if event.chat.id == settings.group_id and not u.is_bot:
        with contextlib.suppress(DBError):
            await db.update("staff", {"status": LEFT}, id=f"eq.{u.id}")
            await staff_ids(force=True)


# ── Screenshot hisoblash ──────────────────────────────────────────────────
_last_reply: dict[int, tuple[int, int, str]] = {}      # xodim -> (xabar ID, yozilgan son, ism)
_recheck_tasks: dict[int, asyncio.Task] = {}
_drops: set[asyncio.Task] = set()                      # tugashi shart bo'lgan ayirishlar
LINKED = "ad_link:"                                    # bot_kv: havolasi uchun botning o'zi o'chirgan screenshotlar
FLOOD_WAIT = 60                                        # Telegram cheklovi shundan qisqa bo'lsa — kutiladi (soniya)
_pending: dict[int, tuple[asyncio.Task, Message]] = {}      # xodim -> (kutayotgan javob, oxirgi rasm)
_reply_locks: dict[int, asyncio.Lock] = {}
REPLY_AFTER = 2.5                                      # albom rasmlari yig'ilguncha kutish (soniya)
RECHECK_AFTER = (60, 540)                              # oxirgi rasmdan 1 va 10 daqiqa keyin
DONE_MSGS = ["✦ Tizim qayd etdi: kunlik vazifa bajarildi. Faoliyat hisobga olindi.",
             "✦ Nazorat tizimi: reja yopildi. Xodim faoliyati — normada.",
             "✦ Tizim hisobi: bugungi majburiyat bajarildi. Natija bazaga yozildi."]
OVER_MSGS = ["✦ Tizim qayd etdi: reja oshib ketdi. Qo'shimcha faoliyat hisobga olindi.",
             "✦ Monitoring: rejadan ortiq natija. Siz bugun tizimda lider holatdasiz.",
             "✦ Tizim: kunlik norma oshib ketdi. Bunday xodimlar alohida e'tiborga olinadi."]
LOW_MSGS = ["⚡ Tizim ogohlantiradi: vazifa bajarilmagan. Holat — qizil.",
            "⚡ Diqqat: bajarilmagan vazifalar oy reytingida avtomatik hisoblanadi.",
            "⚡ Nazorat tizimi: faolsizlik aniqlandi. Keyingi tekshiruvda holat qayta baholanadi."]


def is_image(m: Message) -> bool:
    return bool(m.photo) or bool(m.document and (m.document.mime_type or "").startswith("image/"))


async def progress_text(uid: int, name: str, count: int) -> str:
    rows = await db.select("staff", select="birthday", id=f"eq.{uid}")
    goal = target(rows[0]) if rows else DAILY_TARGET
    text = f"{'📸' if count == 1 else '✅' if count >= goal else '🔥'} <b>{html.escape(name)}</b>\n" \
           f"{bar(count, goal)} <b>{count}/{goal}</b>"
    if goal == BIRTHDAY_TARGET:
        text += "\n🎂 <i>Tug'ilgan kuningiz muborak! Bugungi reja — 3 ta.</i>"
    if count == goal:
        text += f"\n✅ <b>Kunlik reja bajarildi.</b>\n🤖 <i>{random.choice(DONE_MSGS)}</i>"
    elif count > goal:
        text += f"\n🏆 <b>{count}-screenshot — rejadan oshib ketdingiz.</b>\n🤖 <i>{random.choice(OVER_MSGS)}</i>"
    else:
        text += f"\n⏳ Yana <b>{goal - count} ta</b> kerak.\n🤖 <i>{random.choice(LOW_MSGS)}</i>\n📌 {CHANNEL_LINK}"
    return text


# ── O'chirilgan screenshotlar ─────────────────────────────────────────────
async def is_deleted(bot: Bot, chat_id: int, message_id: int) -> bool:
    """Birovning xabarini tahrirlab bo'lmaydi: u joyida bo'lsa "can't be edited", o'chirilgan bo'lsa
    "message to edit not found" xatosi keladi. Guruhda hech narsa o'zgarmaydi.
    Boshqa har qanday xato "o'chirilgan" deb hisoblanmaydi — xodimning soni bekorga kamaymasin."""
    for last in (False, True):
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id)
        except TelegramBadRequest as e:
            return "message to edit not found" in str(e).lower()
        except TelegramRetryAfter as e:
            if last or e.retry_after > FLOOD_WAIT:
                raise
            await asyncio.sleep(e.retry_after + 1)
            continue
        break
    return False


async def keep_linked(message_id: int) -> None:
    """Izohida havola bor screenshotni bot o'zi o'chiradi: u sanalgan, recheck "xodim o'chirgan" deb ayirmasin.
    Belgi bazada — ikkinchi bot ham ko'radi."""
    try:
        await kv_set(f"{LINKED}{message_id}", now().date().isoformat())
    except DBError as e:
        logger.error("Havolali screenshot belgilanmadi (%s): %s", message_id, e)


async def linked_ids() -> set[str]:
    return {r["key"].removeprefix(LINKED) for r in await db.select_all("bot_kv", select="key", order="key", key=f"like.{LINKED}*")}


def fixed_count(count: int, live: int, removed: int) -> int:
    """Rasmlar o'chirilgandan keyingi son. Panelda qo'lda qilingan tuzatish saqlanadi:
    allaqachon kamaytirilgan bo'lsa yana ayrilmaydi, qo'shib qo'yilgan bo'lsa qo'shimchasi qoladi."""
    return max(0, min(count, max(live, count - removed)))


async def recheck(bot: Bot, staff_id: int | None = None, day: date | None = None) -> None:
    """Shu kungi rasmlar guruhda turganini tekshiradi; o'chirilganini sondan ayirib, bot javobini to'g'rilaydi."""
    day = day or now().date()
    try:
        me = await bot.get_chat_member(settings.group_id, bot.id)
        if me.status not in ("administrator", "creator"):
            return          # admin bo'lmagan bot hamma xabarni ko'rmaydi — "topilmadi" javobiga ishonib bo'lmaydi
        who = {"staff_id": f"eq.{staff_id}"} if staff_id else {}
        events = await db.select_all("ad_events", select="message_id,staff_id,duplicate", order="message_id",
                                     chat_id=f"eq.{settings.group_id}", day=f"eq.{day}", **who)
        linked = await linked_ids() if events else set()
        for e in events:
            if str(e["message_id"]) in linked or not await is_deleted(bot, settings.group_id, e["message_id"]):
                continue
            # Yangi rasm kelib tekshiruv bekor qilinsa ham bu qadam oxirigacha boradi:
            # aks holda qator o'chib, son kamaymay qolardi
            task = asyncio.create_task(drop(e["message_id"], day))
            _drops.add(task)
            task.add_done_callback(_drops.discard)
            await asyncio.shield(task)
        if day == now().date():
            for uid in ([staff_id] if staff_id else list(_last_reply)):
                await fix_reply(bot, uid, day)
    except TelegramRetryAfter as e:
        logger.warning("Screenshot tekshiruvi to'xtadi (flood): %s", e)
    except Exception as e:  # noqa: BLE001 — tekshiruv xatosi hisobotni to'xtatmasin
        logger.error("Screenshot tekshiruvida xato: %s", e)


async def drop(message_id: int, day: date) -> None:
    """O'chirilgan rasmni ro'yxatdan oladi va darhol sondan ayiradi.
    Ikki bot bir vaqtda tekshirsa ham qatorni faqat bittasi o'chira oladi."""
    row = await db.request("DELETE", "ad_events", {"chat_id": f"eq.{settings.group_id}", "message_id": f"eq.{message_id}"},
                           prefer="return=representation")
    if row and not row[0]["duplicate"]:
        await subtract(row[0]["staff_id"], day, 1)


async def subtract(uid: int, day: date, removed: int) -> None:
    key = {"staff_id": f"eq.{uid}", "day": f"eq.{day}"}
    for _ in range(5):
        rows = await db.select("ad_counts", select="count", **key)
        if not rows:
            return
        old = rows[0]["count"]
        live = len(await db.select_all("ad_events", select="message_id", duplicate="eq.false", **key))
        new = fixed_count(old, live, removed)
        # Orada yangi rasm sanalgan bo'lsa (son o'zgargan) — qaytadan hisoblanadi
        if new == old or await db.update("ad_counts", {"count": new}, returning=True, count=f"eq.{old}", **key):
            logger.info("O'chirilgan screenshot: xodim %s, %s -> %s", uid, old, new)
            return
    logger.error("Screenshot soni to'g'rilanmadi: xodim %s", uid)


async def fix_reply(bot: Bot, uid: int, day: date) -> None:
    """Botning guruhdagi oxirgi javobidagi son bazadagidan farq qilsa — xabarni tahrirlaydi."""
    if not (last := _last_reply.get(uid)):
        return
    message_id, shown, name = last
    rows = await db.select("ad_counts", select="count", staff_id=f"eq.{uid}", day=f"eq.{day}")
    if not rows or (count := rows[0]["count"]) == shown:
        return
    if _last_reply.get(uid) != last:        # orada yangi rasm kelib, yangi javob yozilgan
        return
    with contextlib.suppress(TelegramBadRequest):
        if count:
            await bot.edit_message_text(await progress_text(uid, name, count), chat_id=settings.group_id,
                                        message_id=message_id, disable_web_page_preview=True)
        else:
            await bot.delete_message(settings.group_id, message_id)
    if count:
        _last_reply[uid] = (message_id, count, name)
    else:
        _last_reply.pop(uid, None)


def schedule_recheck(bot: Bot, uid: int, day: date) -> None:
    async def run():
        for pause in RECHECK_AFTER:
            await asyncio.sleep(pause)
            await recheck(bot, uid, day)          # 23:55 dagi rasm yarim tundan keyin ham o'z kunida tekshiriladi

    if old := _recheck_tasks.get(uid):
        old.cancel()
    task = _recheck_tasks[uid] = asyncio.create_task(run())
    task.add_done_callback(lambda t: _recheck_tasks.pop(uid, None) if _recheck_tasks.get(uid) is t else None)


@router.message(F.func(in_group), F.func(is_image))
async def on_screenshot(msg: Message, bot: Bot):
    u = msg.from_user
    if u is None or u.is_bot:
        return
    await register(u, bot=bot)
    file_uid = msg.photo[-1].file_unique_id if msg.photo else msg.document.file_unique_id
    try:
        count = await db.rpc("ad_register", {"p_staff": u.id, "p_day": msg.date.astimezone(TZ).date().isoformat(),
                                             "p_chat": msg.chat.id, "p_msg": msg.message_id, "p_file": file_uid})
    except DBError as e:
        return logger.error("Screenshot hisoblanmadi (%s): %s", u.id, e)
    if count == -2:          # boshqa bot allaqachon hisobladi
        return
    schedule_recheck(bot, u.id, msg.date.astimezone(TZ).date())
    if count == -1:
        with contextlib.suppress(Exception):
            await reply_to(msg, "⚠️ <b>Bu rasmni bugun allaqachon yuborgansiz!</b>\nYangi reklama screenshotini yuboring.")
        return
    schedule_reply(bot, msg, count)


def schedule_reply(bot: Bot, msg: Message, count: int) -> None:
    """Albom bir nechta alohida xabar bo'lib keladi: har biriga emas, oxirgisidan keyin bitta javob yoziladi."""
    uid = msg.from_user.id
    if old := _pending.pop(uid, None):
        old[0].cancel()
        msg = max(msg, old[1], key=lambda m: m.message_id)

    async def run():
        await asyncio.sleep(REPLY_AFTER)
        _pending.pop(uid, None)              # shu yerdan keyin bekor qilinmaydi — yarim yuborilgan javob qolmaydi
        try:
            await send_reply(bot, msg, count)
        except Exception as e:  # noqa: BLE001
            logger.error("Screenshot javobi yuborilmadi (%s): %s", uid, e)

    _pending[uid] = (asyncio.create_task(run()), msg)


async def reply_to(msg: Message, text: str) -> Message:
    """Rasmga javob; rasm o'chirilgan bo'lsa (izohida havola bor edi) — guruhga oddiy xabar."""
    try:
        return await msg.reply(text, disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "repl" not in str(e).lower():
            raise
        return await msg.answer(text, disable_web_page_preview=True)


async def send_reply(bot: Bot, msg: Message, count: int) -> None:
    """Bazadagi yakuniy sonni yozadi va shu xodimga berilgan oldingi javobni o'chiradi."""
    u = msg.from_user
    async with _reply_locks.setdefault(u.id, asyncio.Lock()):
        with contextlib.suppress(DBError):
            rows = await db.select("ad_counts", select="count", staff_id=f"eq.{u.id}",
                                   day=f"eq.{msg.date.astimezone(TZ).date()}")
            count = rows[0]["count"] if rows else count
        if not has_plan(u.id):
            await reply_to(msg, f"📸 <b>{html.escape(u.full_name)}</b>\n✅ Qabul qilindi. Bugun: <b>{count}</b> ta")
            return
        text = await progress_text(u.id, u.full_name, count)
        if old := _last_reply.pop(u.id, None):
            with contextlib.suppress(Exception):
                await bot.delete_message(msg.chat.id, old[0])
        sent = await reply_to(msg, text)
        _last_reply[u.id] = (sent.message_id, count, u.full_name)


@router.message(F.func(in_group), F.func(lambda m: not (m.text or "").startswith("/")))
async def on_group_message(msg: Message, bot: Bot):
    """Guruhga yozgan har kim xodimlar ro'yxatiga tushadi (buyruqlar chetlab o'tiladi)."""
    await register(msg.from_user, bot=bot)


# ── Sheets'dagidek jadval (panel va /download uchun) ──────────────────────
MONTHS_UZ = ["Yanvar", "Fevral", "Mart", "Aprel", "May", "Iyun",
             "Iyul", "Avgust", "Sentyabr", "Oktyabr", "Noyabr", "Dekabr"]


def month_label(ym: str) -> str:
    return f"{MONTHS_UZ[int(ym[5:7]) - 1]} {ym[:4]}"


async def sheet_grid(month: str | None = None) -> dict:
    """Xodimlar × (o'tgan oylar jami + tanlangan oy kunlari), Sheets'dagi "sub_adminlar" tartibida.

    Oy jami: shu oyda kunlik yozuv bo'lsa — kunlar yig'indisi (kunlar orqali tahrirlanadi),
    bo'lmasa — ad_monthly_archive (Sheets'dan ko'chirilgan "Mart 2026" kabi ustunlar).
    Arxiv oyning kunlik sonlari yo'q (eski bot oy tugagach o'chirgan): u kunlarga yoyilmaydi, "days" bo'sh qaytadi.
    """
    today = now().date()
    month = month or today.strftime("%Y-%m")
    first = date.fromisoformat(month + "-01")
    nxt = (first + timedelta(days=32)).replace(day=1)
    staff = await db.select_all("staff", order="joined_at.asc,id.asc")
    counts = await db.select_all("ad_counts")
    archive = await db.select_all("ad_monthly_archive")
    days_of: dict[int, dict[str, int]] = {}
    by_month: dict[tuple[int, str], int] = {}
    for c in counts:
        days_of.setdefault(c["staff_id"], {})[c["day"]] = c["count"]
        k = (c["staff_id"], c["day"][:7])
        by_month[k] = by_month.get(k, 0) + c["count"]
    arch = {(a["staff_id"], a["month"][:7]): a["total"] for a in archive}
    months = sorted({k[1] for k in by_month} | {k[1] for k in arch} | {month, today.strftime("%Y-%m")})
    last = min(nxt - timedelta(days=1), today) if first <= today else nxt - timedelta(days=1)
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    if any(k[1] == month for k in arch) and not any(k[1] == month for k in by_month):
        days = []
    rows = []
    for i, s in enumerate(staff, 1):
        sid = s["id"]
        totals_ = {m: by_month[(sid, m)] if (sid, m) in by_month else arch.get((sid, m), 0) for m in months}
        rows.append({"tr": i, "id": sid, "username": s.get("username") or "", "first_name": s.get("first_name") or "",
                     "last_name": s.get("last_name") or "", "phone": s.get("phone") or "",
                     "joined_at": s.get("joined_at"), "status": s["status"], "birthday": s.get("birthday"),
                     "plan": has_plan(sid), "months": totals_, "days": {d: v for d, v in days_of.get(sid, {}).items() if d[:7] == month},
                     "locked": sorted(m for (x, m) in by_month if x == sid)})
    return {"month": month, "months": months, "labels": {m: month_label(m) for m in months},
            "days": days, "rows": rows, "target": DAILY_TARGET, "bday_target": BIRTHDAY_TARGET}


async def set_month_total(staff_id: int, month: str, total: int) -> None:
    """O'tgan oy jamisini qo'lda to'g'rilash (kunlik yozuvi yo'q oylar uchun)."""
    first = date.fromisoformat(month + "-01")
    nxt = (first + timedelta(days=32)).replace(day=1)
    if await db.select("ad_counts", select="day", staff_id=f"eq.{staff_id}", day=f"gte.{first}",
                       **{"and": f"(day.lt.{nxt})"}, limit=1):
        raise ValueError("Bu oyda kunlik sonlar bor — kunlar orqali tahrirlang")
    await db.upsert("ad_monthly_archive", {"staff_id": staff_id, "month": first.isoformat(), "total": total},
                    on_conflict="staff_id,month")


async def set_day(staff_id: int, day: date, count: int) -> None:
    """Kunlik sonni qo'lda to'g'rilash. Arxiv oyda mumkin emas: bitta kun butun oy jamisining o'rnini bosib qo'yadi."""
    if await db.select("ad_monthly_archive", select="total", staff_id=f"eq.{staff_id}",
                       month=f"eq.{day.replace(day=1)}", total="gt.0", limit=1):
        raise ValueError("Bu oyning faqat jami soni saqlangan — oylik jami orqali tahrirlang")
    await db.upsert("ad_counts", {"staff_id": staff_id, "day": day.isoformat(), "count": count}, on_conflict="staff_id,day")


# ── Statistika ────────────────────────────────────────────────────────────
async def counts(d_from: date, d_to: date) -> dict[int, int]:
    rows = await db.rpc("ad_totals", {"p_from": d_from.isoformat(), "p_to": d_to.isoformat()}) or []
    return {r["staff_id"]: int(r["total"]) for r in rows}


async def boss_line(d_from: date, d_to: date) -> str:
    """Har bir hisobotga qo'shiladigan qator: boshliq belgilanadi (bildirishnoma boradi).
    Reytingda qatnashmaydi; screenshot tashlagan bo'lsa soni shu yerda ko'rinadi."""
    boss = settings.kassa_boss_id
    if not boss:
        return ""
    name, n = "Boshliq", 0
    with contextlib.suppress(DBError):
        rows = await db.select("staff", select="first_name,last_name", id=f"eq.{boss}")
        name = name_of(rows[0]) if rows else name
        n = (await counts(d_from, d_to)).get(boss, 0)
    return f"\n\n👔 <b>Boshliq:</b> {mention(boss, name)}" + (f" — <b>{n}</b> ta screenshot" if n else "")


async def totals(d_from: date, d_to: date) -> list[dict]:
    """Rejasi bor faol xodimlar va ularning [d_from, d_to] dagi jami screenshotlari, kamayish tartibida."""
    by_id = await counts(d_from, d_to)
    out = [{"id": s["id"], "name": name_of(s), "total": by_id.get(s["id"], 0), "s": s}
           for s in await active_staff() if has_plan(s["id"])]
    return sorted(out, key=lambda x: -x["total"])


async def today_rows() -> list[dict]:
    today = now().date()
    return [{**r, "count": r["total"], "goal": target(r["s"])} for r in await totals(today, today)]


def score(u: dict, ideal: int) -> str:
    return f"{bar(u['total'], ideal)} <b>{u['total']}/{ideal}</b> ({int(u['total'] / ideal * 100) if ideal else 0}%)"


def stat_text(stats: list[dict], label: str, d_from: date, d_to: date) -> str:
    if not stats:
        return f"📊 <b>{label} statistika</b>\n\nMa'lumot yo'q."
    days = (d_to - d_from).days + 1
    ideal = days * DAILY_TARGET
    total = sum(u["total"] for u in stats)
    pct = int(total / (ideal * len(stats)) * 100) if ideal else 0
    lines = [f"📊 <b>{label} statistika</b>", f"📅 {d_from:%d.%m.%Y} — {d_to:%d.%m.%Y}",
             f"👥 {len(stats)} xodim | 📸 Jami: {total} ta", f"{bar(pct, 100)} {pct}%", "➖" * 10]
    medals = ["🥇", "🥈", "🥉"]
    for i, u in enumerate(stats):
        lines.append(f"\n{medals[i] if i < 3 and u['total'] else f'{i + 1}.'} {mention(u['id'], u['name'])}\n   {score(u, ideal)}")
    return "\n".join(lines)


PERIODS = {"stat_daily": (0, "Kunlik"), "stat_weekly": (6, "Haftalik"), "stat_monthly": (29, "Oylik")}
STAT_KB = InlineKeyboardMarkup(inline_keyboard=[
    [Btn(text="📅 Kunlik", callback_data="stat_daily"), Btn(text="📆 Haftalik", callback_data="stat_weekly"),
     Btn(text="🗓 Oylik", callback_data="stat_monthly")],
    [Btn(text="🏆 Reyting", callback_data="stat_rating"), Btn(text="❌ Yopish", callback_data="stat_close")]])


async def period_text(key: str) -> str:
    back, label = PERIODS[key]
    d_to = now().date()
    d_from = d_to - timedelta(days=back)
    return stat_text(await totals(d_from, d_to), label, d_from, d_to) + await boss_line(d_from, d_to)


async def rating_text(d_from: date, d_to: date, title: str = "🏆 <b>REYTING</b>") -> str:
    stats = await totals(d_from, d_to)
    if not stats:
        return f"{title}\n\nMa'lumot yo'q."
    ideal = ((d_to - d_from).days + 1) * DAILY_TARGET
    medals = ["🥇", "🥈", "🥉"]
    lines = [title, f"📅 {d_from:%d.%m.%Y} — {d_to:%d.%m.%Y}",
             f"👥 {len(stats)} xodim | 📸 Jami: {sum(u['total'] for u in stats)} ta", "➖" * 10, "\n<b>🌟 TOP-3:</b>"]
    for i, u in enumerate(stats):
        head = f"{medals[i]} {'⭐' * (3 - i)}" if i < 3 and u["total"] else f"{i + 1}."
        if i == 3:
            lines.append("➖" * 10)
        lines.append(f"\n{head} {mention(u['id'], u['name'])}\n   {score(u, ideal)}")
    return "\n".join(lines) + await boss_line(d_from, d_to)


@router.message(Command("reklama_stat"), IsAdmin())
async def cmd_stat(msg: Message):
    await msg.answer("📊 <b>Reklama statistikasi</b>\n\nQaysi davr?", reply_markup=STAT_KB)
    with contextlib.suppress(Exception):
        await msg.delete()


@router.callback_query(F.data.in_(set(PERIODS) | {"stat_rating", "stat_close"}), IsAdmin())
async def cb_stat(call: CallbackQuery):
    if call.data == "stat_close":
        with contextlib.suppress(Exception):
            await call.message.delete()
        return
    await call.answer("⏳ Hisoblanmoqda...")
    try:
        d_to = now().date()
        text = (await rating_text(d_to - timedelta(days=29), d_to) if call.data == "stat_rating"
                else await period_text(call.data))
        await call.message.edit_text(clip(text), reply_markup=STAT_KB)
    except Exception as e:  # noqa: BLE001
        with contextlib.suppress(Exception):
            await call.message.edit_text(f"❌ Xato: {html.escape(str(e))[:300]}", reply_markup=STAT_KB)


def row_line(r: dict) -> str:
    cake = " 🎂" if r["goal"] == BIRTHDAY_TARGET else ""
    return f"{mention(r['id'], r['name'])}{cake}\n   {bar(r['count'], r['goal'])} {r['count']}/{r['goal']}"


def debt_note(r: dict) -> str:
    return f"yana {r['goal'] - r['count']} ta ⚠️" if r["count"] else "hali boshlamadi 🚫"


# ── Nazorat xabarlari (scheduler va qo'lda) ───────────────────────────────
async def check_screenshots(bot: Bot) -> None:
    if not settings.group_id:
        return
    await recheck(bot)
    rows = await today_rows()
    if not rows:
        with contextlib.suppress(Exception):
            await bot.send_message(settings.admin_id, "⚠️ Xodimlar ro'yxati bo'sh. Guruhda /start_register yuboring.")
        return
    done = [r for r in rows if r["count"] >= r["goal"]]
    debt = [r for r in rows if r["count"] < r["goal"]]
    pct = int(len(done) / len(rows) * 100)
    lines = [f"📊 <b>NAZORAT — {now():%H:%M}</b>", f"📅 {now():%d.%m.%Y}\n", f"{bar(pct, 100)} <b>{pct}%</b>",
             f"👥 Jami: {len(rows)}  ✅ {len(done)}  ❌ {len(debt)}"]
    if done:
        lines.append("\n✅ <b>Bajardilar:</b>")
        lines += [f"{mention(r['id'], r['name'])}{' 🎂' if r['goal'] == BIRTHDAY_TARGET else ''}\n"
                  f"   {bar(r['count'], r['goal'])} <b>{r['count']}/{r['goal']}</b>" for r in done]
    if debt:
        lines.append("\n❌ <b>Hali bajarmadi:</b>")
        lines += [f"{i}. {row_line(r)} — {debt_note(r)}" for i, r in enumerate(debt, 1)]
        lines += ["\n" + "➖" * 10, "❗ <b>Reklama tarqatib screenshot yuborsin!</b>", f"📌 {CHANNEL_LINK}"]
    boss = await boss_line(now().date(), now().date())
    await report(bot, "\n".join(lines) + boss)
    with contextlib.suppress(Exception):
        await bot.send_message(settings.admin_id, f"📊 <b>{now():%H:%M}</b>\n{bar(pct, 100)} {pct}%\n"
                                                  f"✅ {len(done)}  ❌ {len(debt)} / {len(rows)}{boss}")


async def birthday_greetings(bot: Bot) -> None:
    if not settings.group_id:
        return
    today = now().date()
    for s in await active_staff():
        if not is_birthday(s, today):
            continue
        age = today.year - int(s["birthday"][:4]) if int(s["birthday"][:4]) > 1900 else None
        with contextlib.suppress(Exception):
            await bot.send_message(settings.group_id,
                                   f"🎂 <b>TUG'ILGAN KUN MUBORAK!</b>\n\n🎉 {mention(s['id'], name_of(s))}"
                                   f"{f' — <b>{age}</b> yosh!' if age else '!'}\n\nJamoamiz nomidan sizni chin qalbdan "
                                   "tabriklaymiz! Sog'lik, baxt va katta yutuqlar tilaymiz. 🌟"
                                   + (f"\n\n{'➖' * 10}\n📸 Bugungi reja: <b>{BIRTHDAY_TARGET} ta</b> screenshot"
                                      if has_plan(s["id"]) else ""))
        await asyncio.sleep(0.5)


PRAISE = ["Barakalla! Mas'uliyat va intizom uchun rahmat. 👏", "Ajoyib natija! Jamoa sizlar bilan faxrlanadi. 🌟",
          "Zo'r ish! Ertaga ham shu sur'atda davom eting. 💪"]
REPRIMAND = "Bugungi vazifani bajarmaganlar, ertaga bunday holat takrorlanmasin!"


def closing(rows: list[dict]) -> str:
    """Kun yakunidagi xulosa — natijaga mos: umumiy maqtov FAQAT hamma bajarganda,
    aks holda holat ochiq aytiladi va faqat bajarganlarning o'ziga rahmat yoziladi."""
    done, n = [r for r in rows if r["count"] >= r["goal"]], len(rows)
    if len(done) == n:
        return f"🏆 <b>Barcha xodimlar rejani bajardi!</b>\n<i>{random.choice(PRAISE)}</i>"
    if not done:
        return "📉 <b>Bugun birorta xodim ham rejani bajarmadi.</b>"
    who = (", ".join(html.escape(r["name"]) for r in done) if len(done) <= 3 else f"{len(done)} nafar xodim")
    few = len(done) * 2 < n
    return (f"{'📉' if few else '📈'} <b>{n} xodimdan {'faqat ' if few else ''}{len(done)} nafari rejani bajardi.</b>\n"
            f"👏 Rejani bajargani uchun rahmat: <b>{who}</b>")


def day_text(rows: list[dict]) -> str:
    """Kun yakuni: kim qancha yuborgan, kim chala bajargan, kim umuman yubormagan."""
    done = [r for r in rows if r["count"] >= r["goal"]]
    part = [r for r in rows if 0 < r["count"] < r["goal"]]
    none = [r for r in rows if not r["count"]]
    pct = int(len(done) / len(rows) * 100)
    lines = [f"🏁 <b>KUN YAKUNI — {now():%d.%m.%Y}</b>\n", f"{bar(pct, 100)} <b>{pct}%</b>",
             f"👥 Xodimlar: {len(rows)}  |  📸 Jami: {sum(r['count'] for r in rows)} ta",
             f"✅ {len(done)}  ⚠️ {len(part)}  🚫 {len(none)}"]
    for title, group in (("🏆 <b>Rejani bajarganlar:</b>", done), ("⚠️ <b>Chala bajarganlar:</b>", part),
                         ("🚫 <b>Umuman yubormaganlar:</b>", none)):
        if group:
            lines.append(f"\n{title}")
            lines += [f"{i}. {mention(r['id'], r['name'])}{' 🎂' if r['goal'] == BIRTHDAY_TARGET else ''} — "
                      f"<b>{r['count']}/{r['goal']}</b>" for i, r in enumerate(group, 1)]
    return "\n".join(lines)


async def day_report(bot: Bot) -> None:
    """Kun yakuni guruhga (rahmat va ogohlantirish bilan) hamda bosh admin shaxsiy chatiga.
    Dam olish kunlari ogohlantirish yozilmaydi — faqat hisobot."""
    if not settings.group_id:
        return
    await recheck(bot)
    if not (rows := await today_rows()):
        return
    text, boss = day_text(rows), await boss_line(now().date(), now().date())
    group = f"{text}\n\n{'➖' * 10}\n{closing(rows)}"
    if now().weekday() < 5 and any(r["count"] < r["goal"] for r in rows):
        group += f"\n❗ <b>{REPRIMAND}</b>\n📌 {CHANNEL_LINK}"
    text += boss
    if no_phone := [r for r in rows if not (r["s"].get("phone") or "").strip()]:
        text += "\n\n📱 <b>Telefon raqami kiritilmagan xodimlar:</b>\n" + \
                ", ".join(mention(r["id"], r["name"]) for r in no_phone)
    await report(bot, group + boss)              # xato bo'lsa ham adminga boradi
    try:
        await send_long(bot, settings.admin_id, text)
    except Exception as e:  # noqa: BLE001
        logger.error("Kun yakuni adminga yuborilmadi: %s", e)


async def weekly_rating(bot: Bot) -> None:
    """Dushanba 08:30 — o'tgan hafta (dushanba–yakshanba) reytingi.
    Bugun ertalab tashlangan screenshotlar kirmaydi: ular keyingi hafta hisobotida chiqadi."""
    if not settings.group_id:
        return
    today = now().date()
    d_to = today - timedelta(days=today.weekday() + 1)         # oxirgi tugagan yakshanba
    text = await rating_text(d_to - timedelta(days=6), d_to, "🏆 <b>HAFTALIK REYTING</b>")
    await report(bot, text + f"\n\n💪 <b>Yangi haftada ham omad!</b>\n📌 {CHANNEL_LINK}")


async def monthly_rating(bot: Bot) -> None:
    """Oyning 1-sanasida — O'TGAN kalendar oy bo'yicha tantanali reyting."""
    today = now().date()
    if today.day != 1:
        return
    d_to = today - timedelta(days=1)
    text = await rating_text(d_to.replace(day=1), d_to, "🎉 <b>OY REYTINGI E'LON QILINMOQDA!</b>")
    text += f"\n\n👏 <b>Faol qatnashganlarga rahmat!</b>\nYangi oyda hamma rejani to'liq bajarsin! 💪\n📌 {CHANNEL_LINK}"
    await report(bot, text)


# main.py shu ro'yxatni SHARED_JOBS qulfi bilan rejalashtiradi (faqat bitta bot bajaradi)
JOBS = [
    (weekly_rating, {"day_of_week": "mon", "hour": 8, "minute": 30}),
    (birthday_greetings, {"hour": 9, "minute": 0}),
    (monthly_rating, {"hour": 9, "minute": 5}),
    (check_screenshots, {"day_of_week": "mon-fri", "hour": 10, "minute": 0}),
    (check_screenshots, {"day_of_week": "mon-fri", "hour": 16, "minute": 0}),
    (day_report, {"day_of_week": "mon-fri", "hour": 18, "minute": 10}),
    (day_report, {"day_of_week": "sat,sun", "hour": 18, "minute": 0}),     # dam olish kuni faqat hisobot
]


# ── Admin buyruqlari ──────────────────────────────────────────────────────
@router.message(Command("start_register"), F.func(in_group), IsHeadAdmin())
async def cmd_start_register(msg: Message):
    await msg.answer("📢 <b>DIQQAT!</b>\n\nBarcha xodimlar quyidagi tugmani bossin.\n\n👇 <b>Bosing:</b>",
                     reply_markup=InlineKeyboardMarkup(inline_keyboard=[[Btn(text="✅ RO'YXATDAN O'TISH",
                                                                             callback_data="ad_reg")]]))
    with contextlib.suppress(Exception):
        await msg.delete()


@router.callback_query(F.data == "ad_reg")
async def cb_register(call: CallbackQuery, bot: Bot):
    new = await register(call.from_user, revive=True, bot=bot)
    await call.answer("✅ Ro'yxatga olindingiz!" if new else "✅ Allaqachon bazadasiz.", show_alert=True)


@router.message(Command("reklama_tekshir"), IsHeadAdmin())
async def cmd_check(msg: Message, bot: Bot):
    await check_screenshots(bot)
    with contextlib.suppress(Exception):
        await msg.delete()


async def owner_of(bot: Bot, chat_id: int, message_id: int, day: date, name: str) -> int | None:
    """Bot javobi qaysi xodimga yozilgan. Javob rasmdan biroz keyin chiqadi, shuning uchun oraga boshqa
    xodimning rasmi tushishi mumkin: bir nechta nomzod bo'lsa, xabardagi ism bo'yicha tanlanadi."""
    if uid := next((u for u, v in _last_reply.items() if v[0] == message_id), None):
        return uid
    prev = await db.select("ad_events", select="staff_id", order="message_id.desc", limit=20,
                           chat_id=f"eq.{chat_id}", message_id=f"lt.{message_id}", day=f"eq.{day}")
    ids = list(dict.fromkeys(p["staff_id"] for p in prev))
    if len(ids) < 2:
        return ids[0] if ids else None
    for uid in ids:
        with contextlib.suppress(TelegramBadRequest):
            if (await bot.get_chat_member(chat_id, uid)).user.full_name.strip() == name.strip():
                return uid
    return None


@router.message(Command("reklama_tuzat"), F.func(in_group), IsHeadAdmin())
async def cmd_fix(msg: Message, bot: Bot):
    """Bot javobiga reply qilib yuboriladi: rasmlar qayta tekshiriladi va o'sha xabardagi son to'g'rilanadi."""
    old = msg.reply_to_message
    if not old or not old.from_user or not old.from_user.is_bot:
        return await msg.reply("Botning sonli javobiga (masalan «7/2») <b>reply</b> qilib /reklama_tuzat yuboring.")
    if old.from_user.id != bot.id:          # guruhda ikki bot bor — har biri faqat o'z xabarini tahrirlaydi
        return
    day = old.date.astimezone(TZ).date()
    first = (old.text or "").split("\n")[0].split(" ", 1)
    uid = await owner_of(bot, msg.chat.id, old.message_id, day, first[1]) if len(first) == 2 else None
    if not uid:
        return await msg.reply("❌ Bu xabar qaysi rasmga tegishli ekani topilmadi.")
    await recheck(bot, uid, day)
    rows = await db.select("ad_counts", select="count", staff_id=f"eq.{uid}", day=f"eq.{day}")
    count = rows[0]["count"] if rows else 0
    try:
        await bot.edit_message_text(await progress_text(uid, first[1], count), chat_id=msg.chat.id,
                                    message_id=old.message_id, disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            return await msg.reply(f"❌ Xabar tahrirlanmadi: {html.escape(str(e))}")
    if (last := _last_reply.get(uid)) and last[0] == old.message_id:
        _last_reply[uid] = (old.message_id, count, first[1])
    with contextlib.suppress(Exception):
        await msg.delete()


@router.message(Command("reklama_reyting"), IsHeadAdmin())
async def cmd_rating(msg: Message, bot: Bot):
    d_to = now().date()
    text = await rating_text(d_to - timedelta(days=29), d_to, "🏆 <b>OYLIK REYTING</b>")
    await report(bot, text, settings.group_id or msg.chat.id)
    with contextlib.suppress(Exception):
        await msg.delete()


@router.message(Command("reklama_users"), IsAdmin())
async def cmd_users(msg: Message):
    rows = await today_rows()
    if not rows:
        return await msg.answer("❌ Faol xodimlar yo'q")
    lines = ["👥 <b>Faol xodimlar bugun:</b>\n"] + [
        f"{'✅' if r['count'] >= r['goal'] else '⚠️' if r['count'] else '❌'} <b>{html.escape(r['name'])}</b>"
        f"{' 🎂' if r['goal'] == BIRTHDAY_TARGET else ''}\n   {bar(r['count'], r['goal'])} {r['count']}/{r['goal']}"
        for r in rows[:40]]
    sent = await msg.answer("\n".join(lines) + await boss_line(now().date(), now().date()))
    if in_group(msg):
        with contextlib.suppress(Exception):
            await msg.delete()
        await asyncio.sleep(60)
        with contextlib.suppress(Exception):
            await sent.delete()


@router.message(Command("sync_subadmin"), IsHeadAdmin())
async def cmd_sync(msg: Message):
    """Xodimning bo'sh maydonlarini (telefon, username, ism) bot foydalanuvchilari jadvalidan to'ldiradi."""
    staff = await db.select_all("staff")
    ids = ",".join(str(s["id"]) for s in staff)
    users = {u["id"]: u for u in (await db.select_all("bot_users", id=f"in.({ids})") if ids else [])}
    updated = 0
    for s in staff:
        u = users.get(s["id"])
        patch = {k: u[k] for k in ("username", "first_name", "last_name", "phone") if u and u.get(k) and not s.get(k)}
        if patch:
            await db.update("staff", patch, id=f"eq.{s['id']}")
            updated += 1
    await msg.answer(f"✅ Sinxronlash yakunlandi: {updated} ta xodim yangilandi.")


@router.message(Command("reklama_help"), IsAdmin())
async def cmd_help(msg: Message):
    sent = await msg.answer(
        "📋 <b>Reklama nazorati — yordam</b>\n\n<b>Xodimlar:</b>\n• Guruhga reklama screenshotini yuboring — bot hisoblaydi\n"
        f"• Har kuni kamida {DAILY_TARGET} ta, 🎂 tug'ilgan kunda {BIRTHDAY_TARGET} ta\n\n<b>Admin:</b>\n"
        "/start_register — ro'yxatdan o'tish tugmasi (guruhda)\n/reklama_tekshir — hozirgi holat\n"
        "/reklama_tuzat — bot javobiga reply: undagi sonni to'g'rilash\n"
        "/reklama_stat — statistika\n/reklama_reyting — oylik reyting\n/reklama_users — bugungi holat\n"
        "/sync_subadmin — xodim ma'lumotlarini to'ldirish\n\n<b>Avtomatik:</b>\n🎂 09:00 tabrik · ⏰ Du–Ju 10:00, 16:00 ogohlantirish\n"
        "🏁 Kun yakuni: Du–Ju 18:10, Sha–Ya 18:00 (guruh va bosh adminga)\n📆 Dushanba 08:30 — haftalik reyting · 🗓 Oyning 1-si — oylik reyting")
    if in_group(msg):
        with contextlib.suppress(Exception):
            await msg.delete()
        await asyncio.sleep(40)
        with contextlib.suppress(Exception):
            await sent.delete()
