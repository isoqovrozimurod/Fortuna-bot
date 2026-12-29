"""Diagnozda topilgan xatolar qaytalanmasligi uchun sinovlar (tarmoqsiz)."""
import asyncio
import os
import re
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, Chat, ChatMemberMember, ChatMemberOwner, Contact, Message, MessageId, \
    PhotoSize, Update, User

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.update(BOSS_ID="", SUPABASE_SERVICE_KEY="")      # haqiqiy .env testlarga aralashmasin

from handlers import broadcast, download, editor, groups, personal_message as pm, products, reklama, scoring, start  # noqa: E402

ADMIN, USER, GROUP = 1, 5, -1001
_n = iter(range(1, 10 ** 6))


class FakeBot(Bot):
    role = "member"

    def __init__(self):
        super().__init__("111111111:" + "A" * 35, default=DefaultBotProperties(parse_mode="HTML"))
        self.calls = []

    def names(self):
        return [type(c).__name__ for c in self.calls]

    def texts(self):
        return [c.text for c in self.calls if getattr(c, "text", None)]

    async def __call__(self, method, request_timeout=None):
        self.calls.append(method)
        name = type(method).__name__
        if name == "GetChatMember":
            u = user(USER)
            return ChatMemberOwner(user=u, is_anonymous=False) if self.role == "admin" else ChatMemberMember(user=u)
        if name == "CopyMessage":
            await asyncio.sleep(0.01)
            return MessageId(message_id=1)
        return message(ADMIN, text="x") if name.startswith(("Send", "Edit")) else True


def user(uid):
    return User(id=uid, is_bot=False, first_name="Ali")


def message(uid, chat=None, date=None, **kw):
    return Message(message_id=next(_n), date=date or datetime.now(timezone.utc),
                   chat=chat or Chat(id=uid, type="private"), from_user=user(uid), **kw)


def update(**kw):
    return Update(update_id=next(_n), **kw)


def dispatcher(*routers):
    dp = Dispatcher()
    for r in routers:
        r._parent_router = None
        dp.include_router(r)
    return dp


def state_of(dp, bot, uid):
    return FSMContext(dp.storage, StorageKey(bot_id=bot.id, chat_id=uid, user_id=uid))


@pytest.fixture
def bot(monkeypatch):
    import core.auth as auth
    monkeypatch.setattr(auth, "settings", replace(auth.settings, admin_id=ADMIN))
    return FakeBot()


# ── Skoring ───────────────────────────────────────────────────────────────
RATE = 24.0                 # sinov uchun shartli son


def calc(turi, summa, daromad, mavjud=0, ish="", t=12, jadval="diff"):
    return scoring.calculate_scoring(turi, summa, daromad, mavjud, ish, RATE, t, jadval)


PAY = {"ann": scoring.ann_payment, "diff": scoring.diff_max_payment}


@pytest.mark.parametrize("turi,ish", [("pensiya", ""), ("ish_haqi", "budjet"), ("ish_haqi", "xususiy"), ("hamkor", "")])
@pytest.mark.parametrize("daromad", [800_000, 1_200_000, 2_000_000, 2_500_000, 9_000_000])
@pytest.mark.parametrize("mavjud", [0, 300_000])
def test_max_sums_follow_the_rule(turi, ish, daromad, mavjud):
    """Ko'rsatilgan har bir maksimal summa qayta kiritilsa, o'sha qaror chiqadi; qo'shimcha daromad yukni 50% ga tushiradi."""
    for t in scoring.TERMS[turi]:
        r = calc(turi, 3_000_000, daromad, mavjud, ish, t)
        for kind, pay in PAY.items():
            if base := r["max_base"][t][kind]:
                assert calc(turi, base, daromad, mavjud, ish, t, kind)["status"] == "ok"
                if base < scoring.max_cap(turi, ish):
                    assert calc(turi, base + scoring.STEP, daromad, mavjud, ish, t, kind)["status"] != "ok"
            if row := r["max_raised"][t][kind]:
                summa, extra = row
                total = pay(summa, RATE, t) + mavjud
                assert summa <= scoring.raise_cap(turi, ish) and total <= daromad * 0.75 + 1e-6
                assert total <= (daromad + extra) * 0.5 + 1e-6 and total > (daromad + extra - 1_000) * 0.5
                again = calc(turi, summa, daromad, mavjud, ish, t, kind)
                assert again["status"] == "extra" and again["extra"] == extra


@pytest.mark.parametrize("kind", PAY)
def test_status_and_tiers(kind):
    from functools import partial
    pay, calc = PAY[kind](10_000_000, RATE, 12), partial(globals()["calc"], jadval=kind)
    assert calc("pensiya", 10_000_000, pay / 0.49)["status"] == "ok"
    r = calc("pensiya", 10_000_000, pay / 0.75 + 1)
    assert r["status"] == "extra" and abs(r["extra"] - pay / 0.75 * 0.5) < 1_001     # yuk 75% → daromadning yarmi kerak
    assert calc("pensiya", 10_000_000, pay / 0.76)["status"] == "no"
    assert calc("hamkor", 10_000_000, pay / 0.6)["status"] == "no"                   # hamkorda oshirish yo'q
    assert calc("ish_haqi", 10_000_000, pay / 0.6, ish="xususiy")["status"] == "extra"
    assert calc("ish_haqi", 11_000_000, pay * 1.1 / 0.6, ish="xususiy")["status"] == "no"
    assert calc("ish_haqi", 11_000_000, pay * 1.1 / 0.6, ish="budjet")["status"] == "extra"


def test_result_text():
    data = {"kredit_turi": "pensiya", "kredit_summasi": 10_000_000, "muddat": 12, "oylik_daromad": 1_600_000,
            "mavjud_tolovlar": 0}
    text = scoring.result_text(data, RATE)
    assert "QO'SHIMCHA DAROMAD BILAN MUMKIN" in text and "&gt; 50%" in text and "oyiga kamida" in text
    assert "24%" not in text and len(text) < 4000                                  # foiz stavkasi ko'rinmaydi
    ok = scoring.result_text({**data, "oylik_daromad": 5_000_000}, RATE)
    assert "&lt; 50%" in ok and "kerak emas" in ok
    assert "MUMKIN EMAS" in scoring.result_text({**data, "oylik_daromad": 900_000}, RATE)
    # odatda differensial: 10 mln / 12 + 200 000 = 1 033 333; annuitetda 945 596
    assert "Qarz yuki (differensial bo'yicha): <b>64.6%" in text
    assert "Qarz yuki (annuitet bo'yicha): <b>59.1%" in scoring.result_text({**data, "jadval": "ann"}, RATE)


@pytest.mark.parametrize("text,value", [("2500000", 2_500_000), ("2 500 000", 2_500_000), ("2.500.000 so'm", 2_500_000),
                                        ("2,5 mln", 2_500_000), ("1 mln", 1_000_000), ("800 ming", 800_000),
                                        ("0", 0), ("2,5", None), ("salom", None), ("", None), (None, None)])
def test_parse_sum(text, value):
    assert scoring.parse_sum(text) == value


def test_no_rates_in_public_code():
    """Repo ochiq: haqiqiy foizlar kod va sxemada yozilmaydi."""
    sql = open(os.path.join(ROOT, "sql", "bot_schema.sql"), encoding="utf-8").read()
    rows = re.findall(r"(\S+), \d{7,9}, \d{7,9}, \d+, \d+, \d+, (?:true|false), (\S+),", sql)
    assert len(rows) == 9 and all(r == ("null", "null") for r in rows)
    assert not hasattr(scoring, "RATES")


def test_scoring_dialog(bot, monkeypatch):
    async def run():
        async def product(key):
            return {"rate": RATE}

        async def yes(uid):
            return True
        monkeypatch.setattr(scoring.content, "product", product)
        monkeypatch.setattr(scoring, "is_staff", yes)
        dp = dispatcher(scoring.router)

        async def tap(data):
            await dp.feed_update(bot, update(callback_query=CallbackQuery(
                id="1", from_user=user(USER), chat_instance="x", data=data, message=message(USER, text="x"))))

        async def say(text):
            await dp.feed_update(bot, update(message=message(USER, text=text)))
        await say("/scoring")
        await tap("sc_ish_haqi")
        await tap("sc_budjet")
        await say("10 mln")
        await tap("sc_term_12")
        await say("24 mln")             # yillik: 24 mln × 88% / 12 = 1 760 000
        await say("yo'q")
        assert "1 760 000" in bot.texts()[-1] and "QO'SHIMCHA DAROMAD BILAN MUMKIN" in bot.texts()[-1]
        assert await state_of(dp, bot, USER).get_state() is None

        def button():
            return [c for c in bot.calls if getattr(c, "reply_markup", None)][-1].reply_markup.inline_keyboard[0][0]
        first, there = bot.texts()[-1], button()
        assert "differensial bo'yicha" in first and there.text == "📋 Annuitetda ko'rish" and there.callback_data == "scj:ann:b:10000000:12:24000000:0"
        await tap(there.callback_data)                          # natija xabarining o'zi almashadi va qaytadi
        assert "annuitet bo'yicha" in bot.texts()[-1] and "1 760 000" in bot.texts()[-1] and button().text == "📋 Differensialda ko'rish"
        await tap(button().callback_data)
        assert bot.texts()[-1] == first
        for bad in ("scj:ann:b:10000000:13:24000000:0", "scj:ann:b:900000000:12:24000000:0", "scj:ann:b:10000000:12:0:0"):
            await tap(bad)
            assert "Qoidalar o'zgargan" in bot.texts()[-1]

        async def no(uid):
            return False
        monkeypatch.setattr(scoring, "is_staff", no)            # ishdan ketgan odam eski tugmani bosdi
        await tap(there.callback_data)
        assert "faqat xodimlar" in bot.texts()[-1]
    asyncio.run(run())


def test_result_button_fits():
    data = {"kredit_turi": "ish_haqi", "ish_joyi": "xususiy", "kredit_summasi": 20_000_000, "muddat": 36, "yillik_daromad": 10 ** 14, "mavjud_tolovlar": 10 ** 14}
    assert len(scoring.natija_kb(data).inline_keyboard) == 2
    assert len(scoring.natija_kb({**data, "yillik_daromad": 10 ** 40}).inline_keyboard) == 1      # Telegram 64 baytdan uzun tugmani olmaydi


# ── Telefon tekshiruvi ────────────────────────────────────────────────────
def test_failed_handler_runs_once(bot, monkeypatch):
    async def run():
        async def yes(uid):
            return True
        monkeypatch.setattr(start.users, "has_phone", yes)
        runs, router = [], Router()

        @router.message()
        async def broken(msg):
            runs.append(1)
            raise RuntimeError("x")
        dp = dispatcher(router)
        dp.message.middleware(start.PhoneGateMiddleware())
        with pytest.raises(RuntimeError):
            await dp.feed_update(bot, update(message=message(USER, text="salom")))
        assert runs == [1]
    monkeypatch.setattr(start, "_locks", {})
    asyncio.run(run())


@pytest.mark.parametrize("contact_id,accepted", [(None, False), (77, False), (USER, True)])
def test_only_own_contact(bot, monkeypatch, contact_id, accepted):
    async def run():
        saved = []

        async def touch(u, phone=""):
            saved.append(phone)

        async def nothing(*a, **k):
            return None
        monkeypatch.setattr(start.users, "touch", touch)
        monkeypatch.setattr(start.users, "mark_phone", lambda uid: None)
        monkeypatch.setattr(start.db, "update", nothing)
        monkeypatch.setattr(start.referral, "confirm", nothing)
        monkeypatch.setattr(start, "send_promo", nothing)
        msg = message(USER, contact=Contact(phone_number="998900000000", first_name="A", user_id=contact_id))
        await start.on_contact(msg.as_(bot), bot)
        assert saved == (["+998900000000"] if accepted else [])
    monkeypatch.setattr(start, "_locks", {})
    asyncio.run(run())


# ── Guruh: havolali screenshot ────────────────────────────────────────────
@pytest.mark.parametrize("role,caption,deleted", [("member", "https://t.me/kanal/5", True), ("admin", "t.me/kanal/5", False),
                                                  ("member", None, False)])
def test_screenshot_with_link_counted(bot, monkeypatch, role, caption, deleted):
    async def run():
        counted, marked = [], []

        async def rpc(fn, args):
            counted.append(args["p_day"])
            return 1

        async def nothing(*a, **k):
            return []
        for mod in (groups, reklama):
            monkeypatch.setattr(mod, "settings", replace(mod.settings, group_id=GROUP))
        monkeypatch.setattr(reklama.db, "rpc", rpc)
        monkeypatch.setattr(reklama.db, "select", nothing)
        monkeypatch.setattr(reklama, "register", nothing)
        bot.role = role

        async def kv_set(key, value):
            marked.append(key)
        monkeypatch.setattr(reklama, "kv_set", kv_set)
        sent = datetime(2026, 12, 13, 18, 59, tzinfo=timezone.utc)        # Toshkentda 13-dekabr 23:59
        await dispatcher(groups.router, reklama.router).feed_update(bot, update(message=message(
            USER, chat=Chat(id=GROUP, type="supergroup", title="R"), caption=caption, date=sent,
            photo=[PhotoSize(file_id="a", file_unique_id="b", width=1, height=1)])))
        own = [c for c in bot.calls if type(c).__name__ == "DeleteMessage"]
        assert counted == ["2026-12-13"] and bool(own) == deleted
        assert [m.startswith("ad_link:") for m in marked] == ([True] if deleted else [])   # bot o'chirgani ayrilmaydi
    monkeypatch.setattr(reklama, "_last_reply", {})
    asyncio.run(run())


# ── Buyruq forma javobi sifatida yozilmaydi; ikki marta bosish ─────────────
def test_commands_not_taken_as_form_input(bot, monkeypatch):
    async def run():
        saved = []

        async def save(*a, **k):
            saved.append(a)
        monkeypatch.setattr(editor, "save", save)
        dp = dispatcher(editor.router, products.router, broadcast.router, download.router)
        st = state_of(dp, bot, ADMIN)
        await st.set_state(editor.EditFSM.value)
        await st.update_data(ent="p", pk="pensiya", field="title", items=[])
        await dp.feed_update(bot, update(message=message(ADMIN, text="/nomalum")))
        assert saved == []
        await st.set_state(broadcast.BroadcastFSM.collecting)
        await dp.feed_update(bot, update(message=message(ADMIN, text="/nomalum")))
        assert (await st.get_data())["items"] == []
        await dp.feed_update(bot, update(message=message(
            ADMIN, photo=[PhotoSize(file_id="a", file_unique_id="b", width=1, height=1)])))
        assert len((await st.get_data())["items"]) == 1                    # rasm va matn avvalgidek yig'iladi
    asyncio.run(run())


def test_personal_message_double_tap(bot, monkeypatch):
    async def run():
        monkeypatch.setattr(pm, "_is_admin", lambda uid: True)
        dp = dispatcher(pm.router)
        st = state_of(dp, bot, ADMIN)
        await st.update_data(recipients=[{"id": 50}, {"id": 51}], draft_chat_id=ADMIN, draft_message_id=9)

        def tap():
            return dp.feed_update(bot, update(callback_query=CallbackQuery(
                id="1", from_user=user(ADMIN), chat_instance="x", data="pm_send", message=message(ADMIN, text="x"))))
        await asyncio.gather(tap(), tap())
        assert bot.names().count("CopyMessage") == 2
    asyncio.run(run())


# ── Panel: begona saytdan yozib bo'lmaydi ─────────────────────────────────
def test_panel_rejects_foreign_post(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from web import panel

    async def run():
        inserted = []

        async def epoch():
            return 0

        async def insert(table, values, **k):
            inserted.append(table)
            return [values]

        async def after(t):
            return None
        monkeypatch.setattr(panel, "settings", replace(panel.settings, admin_id=ADMIN, bot_token="t"))
        monkeypatch.setattr(panel, "epoch", epoch)
        monkeypatch.setattr(panel.db, "insert", insert)
        monkeypatch.setattr(panel, "_after", after)
        cookie = panel._sign({"k": "s", "u": ADMIN, "exp": int(time.time()) + 99, "e": 0})
        app = web.Application()
        panel.setup(app)
        body = '{"id":"777","first_name":"A","status":"Faol"}'
        async with TestClient(TestServer(app)) as c:
            for ctype, status, total in (("text/plain", 415, 0), ("application/json", 200, 1)):
                r = await c.post("/panel/api/rows/staff", data=body,
                                 headers={"Content-Type": ctype, "Cookie": f"{panel.COOKIE}={cookie}"})
                assert r.status == status and len(inserted) == total
    asyncio.run(run())


def test_pension_limits():
    """Pensiya: 50 mln va 36 oygacha (kredit turlari jadvalidagidek), 75% butun summaga amal qiladi."""
    assert scoring.TERMS["pensiya"][-1] == 36 and scoring.max_cap("pensiya") == scoring.raise_cap("pensiya") == 50_000_000
    pay = scoring.diff_max_payment(50_000_000, RATE, 36)
    assert calc("pensiya", 50_000_000, pay / 0.6, t=36)["status"] == "extra"
    assert calc("pensiya", 50_000_000, 10 ** 8, t=36)["max_base"][36]["ann"] == 50_000_000


# ── Guruh havola rejimi va tekshiruvi ─────────────────────────────────────
def test_link_mode_refreshes(monkeypatch):
    """Panelda o'zgartirilgan rejim bot qayta ishga tushmasdan kuchga kiradi; baza ishlamasa oxirgisi qoladi."""
    async def run():
        mode, at = ["ruxsat"], [0.0]

        async def select(*a, **k):
            if not mode:
                raise groups.DBError("x")
            return [{"link_mode": mode[0]}]
        monkeypatch.setattr(groups.db, "select", select)
        monkeypatch.setattr(groups.time, "monotonic", lambda: at[0])
        assert await groups.get_mode(-5) == "ruxsat"
        mode[0] = "jim_ochirish"
        assert await groups.get_mode(-5) == "ruxsat"
        at[0] = groups.MODE_TTL + 1
        assert await groups.get_mode(-5) == "jim_ochirish"
        mode.clear()
        at[0] *= 3
        assert await groups.get_mode(-5) == "jim_ochirish"
    monkeypatch.setattr(groups, "_mode_cache", {})
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        monkeypatch.undo()
        loop.close()


@pytest.mark.parametrize("error,written", [(reklama.TelegramBadRequest(method=None, message="chat not found"), ["Faol emas"]),
                                           (RuntimeError("tarmoq"), [])])
def test_network_error_does_not_mark_group_inactive(monkeypatch, error, written):
    saved = []

    async def rows(*a, **k):
        return [{"chat_id": -5}]

    async def save(table, values, **_):
        saved.append(values["status"])

    class B:
        id = 1

        async def get_chat_member(self, *a):
            raise error
    monkeypatch.setattr(groups.db, "select_all", rows)
    monkeypatch.setattr(groups.db, "update", save)
    asyncio.run(groups.recheck_groups(B()))
    assert saved == written


def test_panel_link_mode_applies_to_both_bots(monkeypatch):
    from types import SimpleNamespace

    from web import panel
    calls = []

    async def save(table, values, returning=False, **f):
        calls.append(f)
        return [values]

    async def body():
        return {"link_mode": "ruxsat"}
    monkeypatch.setattr(panel.db, "update", save)
    monkeypatch.setattr(groups, "_mode_cache", {-5: ("jim_ochirish", 0.0)})
    asyncio.run(panel.api_update(SimpleNamespace(match_info={"t": "tg_groups", "id": "-5|bot_a"}, json=body)))
    assert calls == [{"chat_id": "eq.-5", "bot": "eq.bot_a"}, {"chat_id": "eq.-5"}] and not groups._mode_cache


# ── Maxsus belgilar: &, <, "=" ────────────────────────────────────────────
def test_branch_fields_saved_as_plain_text(monkeypatch):
    from handlers import editor, filial

    async def coords(_):
        return None
    monkeypatch.setattr(editor, "resolve_coords", coords)
    url = "https://maps.google.com/?q=1&z=2"
    values, _ = asyncio.run(editor.parse_value(editor.BRANCH.field("map_url"), message(USER, text=url)))
    assert values == {"map_url": url}

    async def get(_):
        return "1200"
    monkeypatch.setattr(filial.content, "get", get)
    shown = asyncio.run(filial.branch_text({"name": "A & B", **values}))
    assert "q=1&amp;z=2" in shown and "&amp;amp;" not in shown and "A &amp; B" in shown
    values, _ = asyncio.run(editor.parse_value(editor.PRODUCT.field("conditions"), message(USER, text="a & b")))
    assert values == {"conditions": "a &amp; b"}                # HTML sifatida ko'rsatiladigan maydon o'zgarmagan


def test_report_survives_odd_names():
    import io

    from openpyxl import load_workbook

    from handlers import download
    data = download.to_xlsx([("Test", ["Ism", "Son"], [["=1+1", 5], ["A\x0bB", 1000]])])
    ws = load_workbook(io.BytesIO(data))["Test"]
    assert (ws["A2"].value, ws["A2"].data_type) == ("=1+1", "s") and ws["A3"].value == "AB" and ws["B3"].value == 1000


def test_broadcast_result_survives_deleted_status():
    from types import SimpleNamespace

    from handlers import broadcast

    async def edit(*a, **k):
        raise RuntimeError("message to edit not found")

    async def one(uid):
        pass
    assert asyncio.run(broadcast.deliver([1, 2], one, SimpleNamespace(edit_text=edit))) == [1, 2]


def test_personal_edit_keeps_special_chars(monkeypatch):
    from types import SimpleNamespace

    from handlers import personal_message as pm
    sent = []

    class B:
        async def edit_message_text(self, text, **_):
            sent.append(text)

    class St:
        async def get_data(self):
            return {"edit_campaign_id": "c"}

        async def clear(self):
            pass

    async def answer(*a, **k):
        pass
    monkeypatch.setitem(pm._campaigns, "c", {"recipients": {5: 1}})
    src = message(USER, text="5 < 7 & 8")
    asyncio.run(pm.pmc_edit_apply(SimpleNamespace(text=src.text, html_text=src.html_text, answer=answer), St(), B()))
    assert sent == ["5 &lt; 7 &amp; 8"]


@pytest.mark.parametrize("asked", [True, False])
def test_bot_status_race(monkeypatch, asked):
    """"A'zo" xabari "admin" xabari bilan birga kelib, bazaga keyinroq yetsa ham guruh "Faol" bo'lib qoladi."""
    from types import SimpleNamespace as NS

    from handlers import tanlov
    saved, waits = {}, iter((0.05, 0))                       # birinchi ("a'zo") yozuv sekinroq

    async def select(*_, **__):
        await asyncio.sleep(next(waits))
        return []

    async def upsert(_table, row, **__):
        saved.update(row)

    async def nothing(*_, **__):
        pass

    class B:
        id = 9

        async def get_chat_member(self, *_):
            if not asked:
                raise OSError("tarmoq")
            return NS(status="administrator")

    monkeypatch.setattr(groups.db, "select", select)
    monkeypatch.setattr(groups.db, "upsert", upsert)
    monkeypatch.setattr(tanlov, "sync_menu", nothing)
    monkeypatch.setattr(groups, "_status_lock", asyncio.Lock(), raising=False)

    async def go():
        bot = B()
        extra = (bot,) if groups.on_bot_status.__code__.co_argcount > 1 else ()
        await asyncio.gather(*(groups.on_bot_status(NS(chat=NS(id=GROUP, title="G", type="supergroup"), bot=bot,
                                                       new_chat_member=NS(status=s)), *extra)
                               for s in ("member", "administrator")))
    asyncio.run(go())
    assert saved["status"] == "Faol"


def test_caches_work_on_freshly_booted_server(monkeypatch):
    """Server endi yongan (monotonic kichik): bo'sh kesh "yangi" deb olinmasin, bazadan o'qilsin."""
    import asyncio

    from core import auth, content
    monkeypatch.setattr(content.time, "monotonic", lambda: 12.0)

    async def select(table, **kw):
        return {"bot_kv": [], "products": [{"key": "oson", "active": True}]}.get(table, [])
    monkeypatch.setattr(content.db, "select", select)
    monkeypatch.setattr(content.db, "select_all", select)
    content.invalidate()
    assert [p["key"] for p in asyncio.run(content.products())] == ["oson"]
    content._cache.update(at=float("-inf"), products=[], kv={})
    import importlib.util
    fresh = importlib.util.module_from_spec(spec := importlib.util.find_spec("core.auth"))
    spec.loader.exec_module(fresh)
    assert 12.0 - fresh._staff_cache["at"] > 300 and auth
