"""Bosh menyu — pastda doim turadigan klaviatura tugmalari (faqat shaxsiy chatda).

Tugma bosilganda bot shu matnni oladi; handlers/start.py dagi menu_router uni
eng birinchi ushlaydi (boshqa bosqichdagi so'rov ham bekor bo'ladi).
"""
from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

CREDITS = "📊 Kredit turlari"
CONTACT = "📞 Bog'lanish"
CALC = "🧮 Kredit kalkulyatori"
BRANCHES = "📍 Filiallar"
BUTTONS = (CREDITS, CONTACT, CALC, BRANCHES)

MENU_KB = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=CREDITS), KeyboardButton(text=CONTACT)],
              [KeyboardButton(text=CALC), KeyboardButton(text=BRANCHES)]],
    resize_keyboard=True, is_persistent=True, input_field_placeholder="Bo'limni tanlang 👇",
)
