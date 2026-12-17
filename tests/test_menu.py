"""Bosh menyu: pastki klaviatura tugmalari (tarmoqsiz)."""
import asyncio

import pytest
from aiogram.types import Chat, ReplyKeyboardMarkup

from core import menu
from handlers import filial, products, start
from tests.test_fixes import ADMIN, GROUP, USER, FakeBot, dispatcher, message, state_of, update  # noqa: F401
from tests.test_fixes import bot  # noqa: F401  (fixture)


@pytest.fixture
def dp(monkeypatch):
    async def promo():
        return "Promo"

    async def no_media(*a, **k):
        return False

    async def branches(*a, **k):
        return []

    monkeypatch.setattr(start.content, "promo_text", promo)
    monkeypatch.setattr(start.media, "send", no_media)
    monkeypatch.setattr(filial.content, "branches", branches)
    return dispatcher(start.menu_router, start.router, products.router, filial.router)


def sent(bot):
    return [c for c in bot.calls if type(c).__name__ in ("SendMessage", "SendPhoto")]


def test_menu_keyboard_layout():
    kb = menu.MENU_KB
    assert isinstance(kb, ReplyKeyboardMarkup) and kb.is_persistent and kb.resize_keyboard
    assert [[b.text for b in row] for row in kb.keyboard] == [[menu.CREDITS, menu.CONTACT], [menu.CALC, menu.BRANCHES]]


def test_promo_has_keyboard_only_in_private(bot, dp):
    async def run():
        await start.send_promo(bot, USER)
        await start.send_promo(bot, GROUP)
        a, b = sent(bot)
        assert a.reply_markup is menu.MENU_KB and b.reply_markup is None
    asyncio.run(run())


def test_menu_button_beats_open_calculator(bot, dp):
    """Kalkulyator summa kutayotganda "Filiallar" bosilsa — summa xatosi emas, filiallar ochiladi."""
    async def run():
        st = state_of(dp, bot, ADMIN)
        await st.set_state(products.FreeCalcFSM.amount)
        await dp.feed_update(bot, update(message=message(ADMIN, text=menu.BRANCHES)))
        assert await st.get_state() is None
        assert any("Filiallar" in t for t in bot.texts()) and not any("oralig'ida" in t for t in bot.texts())
    asyncio.run(run())


def test_each_button_opens_its_section(bot, dp, monkeypatch):
    opened = []

    async def credits(b, chat_id):
        opened.append(("credits", chat_id))

    async def contact(b, chat_id):
        opened.append(("contact", chat_id))

    monkeypatch.setattr(products, "send_menu", credits)
    monkeypatch.setattr(start, "send_contact", contact)

    async def run():
        for text in (menu.CREDITS, menu.CONTACT, menu.CALC):
            await dp.feed_update(bot, update(message=message(ADMIN, text=text)))
        assert opened == [("credits", ADMIN), ("contact", ADMIN)]
        assert await state_of(dp, bot, ADMIN).get_state() == products.FreeCalcFSM.amount.state
        assert any("Kredit summasini" in t for t in bot.texts())
    asyncio.run(run())


def test_menu_text_in_group_is_ignored(bot, dp):
    async def run():
        await dp.feed_update(bot, update(message=message(ADMIN, chat=Chat(id=GROUP, type="supergroup"),
                                                         text=menu.CREDITS)))
        assert sent(bot) == []
    asyncio.run(run())


def test_location_step_gives_menu_back(bot, dp):
    async def run():
        st = state_of(dp, bot, ADMIN)
        await st.set_state(filial.FilialFSM.location)
        await dp.feed_update(bot, update(message=message(ADMIN, text="❌ Bekor qilish")))
        assert sent(bot)[0].reply_markup is menu.MENU_KB
    asyncio.run(run())
