"""/panel — bosh admin uchun web panelga bir martalik kirish havolasi.
/panel_yopish — barcha ochiq panel seanslarini darhol bekor qiladi.
Bu buyruqlar faqat ADMIN_ID ga ishlaydi va boshqalarning menyusida ko'rinmaydi.
/web — hamma uchun: bosh adminga shu panel va ikki xil ko'rish rejimi, boshqalarga o'z sahifasi (web/cabinet.py). Menyuda ataylab ko'rsatilmaydi.
"""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message, WebAppInfo

from core.auth import IsHeadAdmin, is_head_admin
from web import cabinet, panel

router = Router()
router.message.filter(IsHeadAdmin(), F.chat.type == "private")
web_router = Router()


async def send_link(bot: Bot, chat_id: int) -> None:
    base = panel.public_url()
    if not base:
        await bot.send_message(chat_id, "❗ Servis manzili aniqlanmadi. Render/Koyeb sozlamalarida "
                                        "<code>PUBLIC_URL</code> ni kiriting (masalan https://bot-nomi.onrender.com).")
        return
    # Havola bir martalik: har tugmaga alohida, aks holda biri ochilsa ikkinchisi ishlamay qoladi
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="📊 Telegram ichida ochish", web_app=WebAppInfo(url=await panel.login_link(base)))],
        [Btn(text="🌐 Brauzerda ochish", url=await panel.login_link(base))],
    ])
    await bot.send_message(chat_id, "🔐 <b>Boshqaruv paneli</b>\n\nHavola <b>5 daqiqa</b> amal qiladi va faqat "
                                    "<b>bir marta</b> ochiladi. Kirgandan keyin seans 12 soat davom etadi.\n\n"
                                    "⚠️ Havolani hech kimga yubormang. Barcha seanslarni yopish: /panel_yopish",
                           reply_markup=kb, protect_content=True)


@web_router.message(Command("web"), F.chat.type == "private")
async def cmd_web(msg: Message):
    """Kim bosganiga qarab: bosh admin — boshqaruv paneli, qolganlar — o'z sahifasi. Telefon va obuna botda tekshirilgan."""
    base, uid = panel.public_url(), msg.from_user.id
    if not base:
        return await msg.answer("❗ Web sahifa hozircha ishlamayapti. Birozdan keyin qayta urinib ko'ring.")
    head = is_head_admin(uid)
    if head:            # har tugmaga alohida bir martalik havola
        rows = [("🔐 Boshqaruv paneli", await panel.login_link(base)),
                ("👤 Oddiy odam ko'rinishi", await cabinet.login_link(base, uid, "odam")),
                ("🛡 Xodim ko'rinishi", await cabinet.login_link(base, uid, "xodim"))]
    else:
        rows = [("🌐 Brauzerda ochish", await cabinet.login_link(base, uid))]
    await msg.answer("🌐 <b>Fortuna Biznes web sahifasi</b>"
                     + ("\n\n👤 va 🛡 — odamlar va xodimlar nimani ko'rishini tekshirish uchun: hisoblashlar soni sarflanmaydi." if head else "")
                     + f"\n\n{'Har bir tugma' if head else 'Tugma'} <b>5 daqiqa</b> ishlaydi va <b>bir marta</b> ochiladi. Kirgandan keyin sahifa 12 soat ochiq turadi.\n"
                       "Havola faqat siz uchun, uni boshqalarga yubormang.",
                     reply_markup=InlineKeyboardMarkup(inline_keyboard=[[Btn(text=t, url=u)] for t, u in rows]),
                     protect_content=True)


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
