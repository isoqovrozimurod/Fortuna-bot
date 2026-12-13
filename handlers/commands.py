"""Telegram buyruqlar menyusi (har kimga o'ziga tegishlisi), /admin paneli va /chatid.

Bosh admin buyruqlari (/panel, /tahrir, /broadcast ...) faqat ADMIN_ID ning menyusida
ko'rinadi — boshqa foydalanuvchilar ularni ko'rmaydi va ishlatolmaydi.
"""
from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (BotCommand as C, BotCommandScopeAllGroupChats, BotCommandScopeChat,
                           BotCommandScopeDefault, CallbackQuery, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup, Message)

from core.auth import IsAdmin, IsHeadAdmin, staff_ids
from core.config import settings

logger = logging.getLogger(__name__)
router = Router()

PUBLIC = [C(command="start", description="Botni ishga tushurish"),
          C(command="kredit_turlari", description="Kredit turlari"),
          C(command="kredit", description="Kredit kalkulyatori (to'lov jadvali)"),
          C(command="taklif", description="Do'stlarni taklif qilish (+ kalkulyator)"),
          C(command="manzil", description="Bizning manzilimiz"),
          C(command="filiallar", description="Filiallar"),
          C(command="valyuta", description="Valyuta kursi"),
          C(command="vakansiya", description="Vakansiyalar"),
          C(command="konvertatsiya", description="Konvertatsiya (rasm → PDF)")]
STAFF = [C(command="scoring", description="Scoring — qarz yuki hisoblash")]
ADMIN = [C(command="admin", description="Admin paneli"),
         C(command="download", description="Excel hisobotlar"),
         C(command="reklama_stat", description="Reklama statistikasi"),
         C(command="reklama_users", description="Reklama: xodimlar"),
         C(command="guruhlar", description="Bot admin bo'lgan guruhlar"),
         C(command="guruhlar_tekshir", description="Guruhlarni tekshirish")]
HEAD = [C(command="panel", description="🌐 Web panel (kuzatish va tahrirlash)"),
        C(command="tahrir", description="Kredit turlari, filiallar, matnlar, rasmlar"),
        C(command="broadcast", description="Ommaviy xabar"),
        C(command="telefon", description="Raqami yo'qlardan telefon so'rash"),
        C(command="xabar", description="Shaxsiy xabar"),
        C(command="xabarlarim", description="Yuborilgan shaxsiy xabarlar"),
        C(command="chanel", description="Majburiy obuna kanallari"),
        C(command="job", description="Vakansiyalar"),
        C(command="reklama_reyting", description="Oylik reyting"),
        C(command="reklama_tekshir", description="Reklamani qo'lda tekshirish"),
        C(command="tanlov_sozlama", description="🎯 Haftalik tanlov: yoqish va sozlash"),
        C(command="sync_subadmin", description="Xodimlar ma'lumotini to'ldirish"),
        C(command="kassa", description="Kassa hisoboti kiritish"),
        C(command="hisobot", description="Kassa hisoboti"),
        C(command="oy", description="Kassa: oylik natija"),
        C(command="panel_yopish", description="Web panel seanslarini yopish")]
CONTEST = C(command="tanlov", description="🎯 Haftalik tanlov: ish yuborish")
JUDGE = [C(command="baholash", description="⭐ Tanlov ishlari va ballar"),
         C(command="goliblar", description="🏆 Tanlov g'oliblari tarixi")]
GROUP = [C(command="reklama_stat", description="Statistika"),
         C(command="reklama_users", description="Xodimlar"),
         C(command="reklama_reyting", description="Oylik reyting 🏆"),
         C(command="reklama_help", description="Yordam"),
         C(command="start_register", description="Ro'yxatdan o'tkazish"),
         C(command="chatid", description="Chat ID")]
ALL_GROUPS = [C(command="link_sozlama", description="Havola nazorati sozlamasi")]


async def _set(bot: Bot, commands: list[C], chat_id: int | None = None) -> bool:
    try:
        scope = BotCommandScopeChat(chat_id=chat_id) if chat_id else BotCommandScopeDefault()
        await bot.set_my_commands(commands, scope=scope)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Buyruqlar o'rnatilmadi (%s): %s", chat_id or "default", e)
        return False


async def set_bot_commands(bot: Bot) -> None:
    await _set(bot, PUBLIC)
    from handlers import tanlov
    cfg = await tanlov.config()
    live = tanlov.here(cfg) and cfg["mode"] == tanlov.ON       # tanlov o'chiq bo'lsa, xodimlar menyusida ko'rinmaydi
    with_staff = PUBLIC + STAFF + ([CONTEST] if live else [])
    if settings.admin_id:
        head = [CONTEST, *JUDGE] if tanlov.here(cfg) else []
        await _set(bot, PUBLIC + STAFF + head + ADMIN + HEAD, settings.admin_id)
    for uid in settings.extra_admins:
        await _set(bot, with_staff + ADMIN, uid)
    if settings.kassa_boss_id and settings.kassa_boss_id not in settings.admins:
        await _set(bot, PUBLIC + [C(command="hisobot", description="Kassa hisoboti"),
                                  C(command="oy", description="Kassa: oylik natija")]
                   + (JUDGE if live else []), settings.kassa_boss_id)
    done = set(settings.admins) | {settings.kassa_boss_id}
    for uid in ({settings.job_id} | set(await staff_ids(force=True))) - done:
        if uid:
            await _set(bot, with_staff, uid)
    if settings.group_id:
        await _set(bot, GROUP, settings.group_id)
    try:
        await bot.set_my_commands(ALL_GROUPS, scope=BotCommandScopeAllGroupChats())
    except Exception as e:  # noqa: BLE001
        logger.warning("Guruh buyruqlari o'rnatilmadi: %s", e)
    await tanlov.sync_menu(bot)
    logger.info("Buyruqlar menyusi o'rnatildi")


# ── /admin ────────────────────────────────────────────────────────────────
@router.message(Command("admin"), IsAdmin())
async def cmd_admin(msg: Message):
    rows = [[Btn(text="📥 Excel hisobotlar", callback_data="adm:dl"),
             Btn(text="📊 Reklama statistikasi", callback_data="adm:stat")]]
    if msg.from_user.id == settings.admin_id:
        rows = [[Btn(text="🌐 Web panel", callback_data="adm:panel"),
                 Btn(text="✏️ Tahrirlash", callback_data="ed:home")]] + rows + \
               [[Btn(text="📢 Ommaviy xabar", callback_data="adm:bc"),
                 Btn(text="📡 Majburiy obuna", callback_data="adm:ch")]]
    await msg.answer("🛠 <b>Admin paneli</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("adm:"), F.data != "adm:panel", IsAdmin())
async def cb_admin(call: CallbackQuery):
    hints = {"dl": "/download", "stat": "/reklama_stat", "bc": "/broadcast", "ch": "/chanel"}
    cmd = hints.get(call.data[4:], "/admin")
    if cmd in ("/broadcast", "/chanel") and call.from_user.id != settings.admin_id:
        return await call.answer("⛔ Faqat bosh admin uchun", show_alert=True)
    await call.answer()
    await call.message.answer(f"👉 Buyruqni yuboring: {cmd}")


@router.message(Command("chatid"), IsAdmin())
async def cmd_chatid(msg: Message):
    ok = "✅ MOS KELADI" if msg.chat.id == settings.group_id else "❌ MOS KELMAYDI"
    await msg.answer(f"🆔 Haqiqiy chat_id: <code>{msg.chat.id}</code>\nTuri: <code>{msg.chat.type}</code>\n"
                     f"GROUP_ID: <code>{settings.group_id}</code>\n\n{ok}")


@router.message(Command("buyruqlar_yangila"), IsHeadAdmin())
async def cmd_refresh(msg: Message, bot: Bot):
    await set_bot_commands(bot)
    await msg.answer("✅ Buyruqlar menyusi yangilandi.")


# ── Media ombori kanali: "#kalit" bilan joylangan rasm/video avtomatik ro'yxatga olinadi ──
@router.channel_post(F.chat.id == settings.media_channel_id)
async def on_media_post(post: Message):
    from core import media
    await media.on_channel_post(post)
