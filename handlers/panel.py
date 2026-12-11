"""/panel — bosh admin uchun web panelga bir martalik kirish havolasi.
/panel_yopish — barcha ochiq panel seanslarini darhol bekor qiladi.
Bu buyruqlar faqat ADMIN_ID ga ishlaydi va boshqalarning menyusida ko'rinmaydi.
"""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message, WebAppInfo

from core.auth import IsHeadAdmin
from web import panel

router = Router()
router.message.filter(IsHeadAdmin(), F.chat.type == "private")


async def send_link(bot: Bot, chat_id: int) -> None:
    base = panel.public_url()
    if not base:
        await bot.send_message(chat_id, "❗ Servis manzili aniqlanmadi. Render/Koyeb sozlamalarida "
                                        "<code>PUBLIC_URL</code> ni kiriting (masalan https://bot-nomi.onrender.com).")
        return
    link = await panel.login_link(base)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="📊 Telegram ichida ochish", web_app=WebAppInfo(url=link))],
        [Btn(text="🌐 Brauzerda ochish", url=link)],
    ])
    await bot.send_message(chat_id, "🔐 <b>Boshqaruv paneli</b>\n\nHavola <b>5 daqiqa</b> amal qiladi va faqat "
                                    "<b>bir marta</b> ochiladi. Kirgandan keyin seans 12 soat davom etadi.\n\n"
                                    "⚠️ Havolani hech kimga yubormang. Barcha seanslarni yopish: /panel_yopish",
                           reply_markup=kb, protect_content=True)


@router.message(Command("panel"))
async def cmd_panel(msg: Message, bot: Bot):
    await send_link(bot, msg.chat.id)


@router.callback_query(F.data == "adm:panel", IsHeadAdmin())
async def cb_panel(call: CallbackQuery, bot: Bot):
    await call.answer()
    await send_link(bot, call.from_user.id)


@router.message(Command("panel_yopish"))
async def cmd_panel_close(msg: Message):
    await panel.revoke_all()
    await msg.answer("🔒 Barcha panel seanslari yopildi. Qayta kirish: /panel")
