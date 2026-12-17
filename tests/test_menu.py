"""Bosh menyu: pastki klaviatura tugmalari (tarmoqsiz)."""
import asyncio

import pytest
from aiogram.types import Chat, ReplyKeyboardMarkup, User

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


# ── Shaxsiy xabar: ismdagi < > & belgilari xabarni buzmasin ──────────────
BAD = "Ali <Boss> & Co"


def _added_text(bot):
    return next(t for t in bot.texts() if t.startswith("✅ Qo'shildi"))


def test_pm_names_are_escaped(bot):
    from aiogram.types import Contact, MessageOriginUser, SharedUser, UsersShared
    from datetime import datetime, timezone
    from handlers import personal_message as pm

    async def run():
        d = dispatcher()
        st = state_of(d, bot, ADMIN)
        await pm.pm_contact_received(message(ADMIN, contact=Contact(
            phone_number="998900000000", first_name="Ali <Boss>", last_name="& Co", user_id=77)).as_(bot), st)
        assert _added_text(bot) == "✅ Qo'shildi: Ali &lt;Boss&gt; &amp; Co"

        bot.calls.clear()
        origin = MessageOriginUser(date=datetime.now(timezone.utc),
                                   sender_user=User(id=78, is_bot=False, first_name=BAD))
        await pm.pm_forward_received(message(ADMIN, text="x", forward_origin=origin).as_(bot), st)
        assert "Ali &lt;Boss&gt; &amp; Co" in _added_text(bot)

        bot.calls.clear()
        shared = UsersShared(request_id=1, users=[SharedUser(user_id=79, first_name=BAD)])
        await pm.pm_users_shared(message(ADMIN, users_shared=shared).as_(bot), st)
        assert _added_text(bot) == "✅ Qo'shildi: Ali &lt;Boss&gt; &amp; Co"
        assert [r["label"] for r in (await st.get_data())["recipients"]] == ["Ali <Boss> & Co"] * 3
    asyncio.run(run())
