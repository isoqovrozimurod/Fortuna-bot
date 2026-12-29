"""Bosh adminning "Konveyerdagidek" skoringi: grafik qoidalari va suhbat (tarmoqsiz, shartli foizda)."""
import asyncio
import os
import sys
from datetime import date

import pytest
from aiogram.types import CallbackQuery, Chat

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_fixes import ADMIN, GROUP, RATE, USER, bot, dispatcher, message, state_of, update, user  # noqa: E402,F401
from core import konveyer, loan  # noqa: E402
from core.konveyer import Shart, grafik  # noqa: E402
from handlers import scoring  # noqa: E402

BOSH = date(2026, 12, 29)


def test_dates():
    k = Shart(BOSH, 5).kunlar(24)
    assert k[0] == date(2027, 1, 5) and k[5] == date(2027, 6, 7) and k[-1] == date(2028, 12, 29) and len(k) == 24     # 5-iyun shanba
    assert Shart(date(2026, 12, 3), 10).kunlar(18)[4] == date(2027, 5, 11)             # 9-may yakshanba: 10-may ham dam
    assert Shart(BOSH, 7).kunlar(24)[2] == date(2027, 3, 9)                             # 7-mart yakshanba, 8-mart bayram
    assert Shart(BOSH, 1, surish=False).kunlar(12)[0] == date(2027, 1, 1)               # pensiyada surilmaydi
    assert Shart(BOSH, 31, surish=False).kunlar(12)[1] == date(2027, 2, 28)


@pytest.mark.parametrize("jadval", ["diff", "ann"])
@pytest.mark.parametrize("imtiyoz", [0, 1, 6])
def test_schedule(jadval, imtiyoz):
    sh = Shart(BOSH, 5, imtiyoz)
    g = grafik(22_500_000, RATE, 24, jadval, sh)
    assert sum(t.asosiy for t in g) == 22_500_000_00 and g[-1].qoldiq == 0
    assert all(t.jami == t.asosiy + t.foiz for t in g) and all(t.asosiy == 0 for t in g[:imtiyoz])
    oddiy = [t for t in g[imtiyoz:-1] if t.sana.year != 2028 or t.sana.month != 1]      # yil almashgan oyda bir necha tiyin farq bo'ladi
    assert all(t.jami % 100_000 == 0 for t in oddiy)
    if jadval == "ann":
        assert len({t.jami for t in oddiy}) == 1
    # 5 yanvargacha 7 kun: 22 500 000 × 24% / 365 = 14 794,52 × 7
    assert g[0].foiz == 1479452 * 7
    assert konveyer.eng_baland(22_500_000, RATE, 24, jadval, sh) == max(t.jami for t in g) / 100


@pytest.mark.parametrize("turi,ish", [("pensiya", ""), ("ish_haqi", "budjet"), ("hamkor", "")])
@pytest.mark.parametrize("daromad", [800_000, 2_000_000, 5_000_000])
def test_max_sums(turi, ish, daromad):
    sh = Shart(BOSH, 5, 1, turi != "pensiya")

    def calc(summa, t, kind):
        return scoring.calculate_scoring(turi, summa, daromad, 100_000, ish, RATE, t, kind, sh)
    r = calc(3_000_000, 12, "diff")
    for t in scoring.TERMS[turi]:
        for kind in ("diff", "ann"):
            base, row = r["max_base"][t][kind], r["max_raised"][t][kind]
            if base:
                assert calc(base, t, kind)["status"] == "ok"
            if 0 < base < scoring.max_cap(turi, ish):
                assert calc(base + scoring.STEP, t, kind)["status"] != "ok"
            if row:
                again = calc(row[0], t, kind)
                assert row[0] <= scoring.raise_cap(turi, ish) and (again["status"], again["extra"]) == ("extra", row[1])
    qisqa = scoring.calculate_scoring("ish_haqi", 5_000_000, 5_000_000, 0, "budjet", RATE, 24, "diff", Shart(BOSH, 5, 14))
    assert 12 not in qisqa["max_base"] and 18 in qisqa["max_base"]


def test_file():
    data, photo = loan.konveyer_file(grafik(22_500_000, RATE, 24, "diff", Shart(BOSH, 5, 1)), "Sinov")
    assert photo and data[:4] == b"\x89PNG"
    data, photo = loan.konveyer_file(grafik(22_500_000, RATE, 60, "diff", Shart(BOSH, 5, 1)), "Sinov")
    assert not photo and data[:4] == b"%PDF"


@pytest.fixture
def chat(bot, monkeypatch):  # noqa: F811
    async def product(key):
        return {"rate": RATE}

    async def yes(uid):
        return True
    monkeypatch.setattr(scoring.content, "product", product)
    monkeypatch.setattr(scoring, "is_staff", yes)
    dp = dispatcher(scoring.router)

    class C:
        uid, room = ADMIN, None

        async def say(self, text):
            await dp.feed_update(bot, update(message=message(self.uid, chat=self.room, text=text)))

        async def tap(self, data):
            await dp.feed_update(bot, update(callback_query=CallbackQuery(
                id="1", from_user=user(self.uid), chat_instance="x", data=data, message=message(self.uid, chat=self.room, text="x"))))

        async def state(self):
            return await state_of(dp, bot, self.uid).get_state()

        def buttons(self):
            kb = [c for c in bot.calls if getattr(c, "reply_markup", None)][-1].reply_markup.inline_keyboard
            return {b.text: b.callback_data for row in kb for b in row}
    return C()


def test_admin_konveyer(bot, chat):  # noqa: F811
    async def run():
        await chat.say("/scoring")
        assert list(chat.buttons().values()) == ["sc_oddiy", "sc_konveyer", "sc_cancel"]
        await chat.tap("sc_konveyer")
        await chat.tap("sc_ish_haqi")
        await chat.tap("sc_budjet")
        await chat.say("22,5 mln")
        await chat.tap("sc_term_24")
        for bad in ("24", "-1", "a", "1,5"):
            await chat.say(bad)
            assert "0 dan 23" in bot.texts()[-1]
        assert chat.buttons() == {"Imtiyozsiz": "sc_son", "➕": "sc_imt_1", "✅ Davom etish": "sc_imtok_0", "❌ Bekor qilish": "sc_cancel"}
        await chat.tap("sc_imt_99")                                      # chegaradan tashqari son qabul qilinmaydi
        assert (await chat.state()).endswith("imtiyoz") and "➖" not in chat.buttons()
        await chat.tap("sc_imt_1")
        assert list(chat.buttons())[:3] == ["➖", "1 oy", "➕"]
        await chat.tap(chat.buttons()["✅ Davom etish"])
        assert list(chat.buttons())[:4] == ["➖", "5-kun", "➕", "➕5"]
        await chat.say("32")
        assert "1 dan 31" in bot.texts()[-1]
        await chat.tap("sc_kun_10")
        assert list(chat.buttons())[:5] == ["➖5", "➖", "10-kun", "➕", "➕5"]
        await chat.tap("sc_kunok_5")
        await chat.say("60 mln")
        await chat.say("0")
        text = bot.texts()[-1]
        assert "Konveyerdagidek: imtiyoz 1 oy, to'lov kuni 5" in text and "Differensial eng baland to'lov" in text and "24%" not in text
        assert await chat.state() is None
        b = chat.buttons()
        assert b["📅 To'lov grafigi"].startswith("scg:diff:b:22500000:24:60000000:0:1:5:") and b["📋 Annuitetda ko'rish"].startswith("sck:ann:")
        await chat.tap(b["📅 To'lov grafigi"])
        assert bot.names()[-1] == "SendPhoto" and "Differensial" in bot.calls[-1].caption
        await chat.tap(b["📋 Annuitetda ko'rish"])
        assert "annuitet bo'yicha" in bot.texts()[-1] and "Konveyerdagidek" in bot.texts()[-1]
        await chat.tap(chat.buttons()["📋 Differensialda ko'rish"])
        assert bot.texts()[-1] == text
        chat.uid, n = USER, len(bot.calls)                               # begona odam tugmani bossa
        await chat.tap(b["📅 To'lov grafigi"])
        assert len(bot.calls) == n + 1 and "bosh admin" in bot.texts()[-1]
    asyncio.run(run())


def test_admin_simple_is_unchanged(bot, chat):  # noqa: F811
    async def dialog(first):
        await chat.say("/scoring")
        for x in first:
            await chat.tap(x)
        await chat.tap("sc_pensiya")
        await chat.say("10 mln")
        await chat.tap("sc_term_24")
        await chat.say("2 mln")
        await chat.say("yo'q")
        return bot.texts()[-1], chat.buttons()

    async def run():
        admin = await dialog(["sc_oddiy"])
        chat.uid = USER
        assert await dialog([]) == admin and "Konveyer" not in admin[0] and list(admin[1].values())[0].startswith("scj:")
        assert not any("Konveyer" in t for t in bot.texts()[-6:])        # xodimga usul haqida so'z chiqmaydi
        chat.uid, chat.room = ADMIN, Chat(id=GROUP, type="supergroup")   # guruhda foizni bildirib qo'yadigan usul taklif qilinmaydi
        await chat.say("/scoring")
        assert "sc_konveyer" not in chat.buttons().values() and "sc_pensiya" in chat.buttons().values()
    asyncio.run(run())
