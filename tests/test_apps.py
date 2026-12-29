"""Kompyuter dasturlari nazorati: ruxsat, muddat, bloklash, promo kod, parol, qoidalar (tarmoqsiz)."""
import asyncio
import base64
import hashlib
import json
import os
import sys
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from aiohttp import web as aioweb
from aiohttp.test_utils import TestClient, TestServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.dirname(os.path.abspath(__file__))]
os.environ.update(BOSS_ID="", SUPABASE_SERVICE_KEY="")

from fake_db import FakeDB  # noqa: E402

from core import apps, content, runtime, scoring_rules  # noqa: E402
from core.db import db  # noqa: E402
from handlers import apps as side, scoring  # noqa: E402
from web import apps as wapps, panel  # noqa: E402

HEAD = 1
HW, HW2 = "a" * 64, "b" * 64
RATE = 47.125
PASSWORD = "sinov-paroli"
# Faqat sinov uchun kichik kalit (haqiqiysi bazada)
P, Q = 2 ** 521 - 1, 2 ** 607 - 1
N, D = P * Q, pow(65537, -1, (P - 1) * (Q - 1))


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, reply_markup=None):
        self.sent.append((chat, text, [b.callback_data for row in reply_markup.inline_keyboard for b in row] if reply_markup else []))


async def staff(uid):
    return uid in (50, HEAD)


class World:
    def __init__(self, mp):
        self.db = FakeDB(products=[{"key": k, "title": k, "active": True, "rate": RATE} for k in scoring_rules.TYPES],
                         kv={"apps_key": {"n": f"{N:x}", "d": f"{D:x}"},
                             "apps_admin": {"sha256": hashlib.sha256(PASSWORD.encode()).hexdigest()}},
                         branches=[{"name": "G'allaorol"}, {"name": "Bulung'ur"}])
        self.bot = Bot()
        mp.setattr(db, "request", self.db.request)
        self.db.t["bot_users"] = [{"id": uid, "first_name": "Aziz", "last_name": "<b>", "username": None, "phone": "+998901112233"} for uid in (50, 51)]
        mp.setattr(runtime, "bot", self.bot)
        mp.setattr(runtime, "bot_username", "sinov_bot")
        mp.setattr(apps, "is_staff", staff)
        mp.setattr(apps, "is_head_admin", lambda uid: uid == HEAD)
        mp.setattr(side, "settings", NS(admin_id=HEAD))
        mp.setattr(panel, "settings", NS(admin_id=HEAD))
        panel._epoch.update(v=0, at=float("-inf"))
        apps._key.clear()
        wapps._hits.clear()
        content.invalidate()
        scoring_rules._cache.update(at=0.0, rules=scoring_rules.DEFAULT)
        scoring._apply(scoring_rules.DEFAULT)

    def run(self, fn):
        async def go():
            app = aioweb.Application()
            panel.setup(app)
            wapps.setup(app)
            async with TestClient(TestServer(app)) as c:
                return await fn(c)
        try:
            return asyncio.run(go())
        finally:
            scoring._apply(scoring_rules.DEFAULT)

    @property
    def device(self):
        return self.db.t["app_devices"][0]


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


async def post(c, name, status=200, hw=HW, **body):
    r = await c.post(f"/app/v1/{name}", json={"app": "scoring", "hw": hw, "nonce": "n1", "pc": "KASSA-1", **body},
                     headers={"X-Forwarded-For": "84.54.1.2, 10.0.0.1"})
    j = await r.json()
    assert r.status == status, j
    return opened(j) if "sig" in j else j


def opened(j):
    """Dastur qilgandek: imzoni ochiq kalit bilan tekshiradi."""
    data = base64.b64decode(j["data"])
    block = pow(int.from_bytes(base64.b64decode(j["sig"]), "big"), 65537, N).to_bytes((N.bit_length() + 7) // 8, "big")
    assert block.startswith(b"\x00\x01\xff") and block.endswith(b"\x00" + apps._PREFIX + hashlib.sha256(data).digest())
    return json.loads(data)


async def join(c, w, hw=HW, uid=50, **body):
    """Dastur ochildi va odam bot orqali ulandi."""
    lic = await post(c, "check", hw=hw, **body)
    assert lic["state"] == "link" and "rules" not in lic
    code = lic["link"].split("start=app_")[1]
    assert await apps.link(code, uid) and await apps.link(code, 51) is None      # havola bir martalik
    w.bot.sent.clear()


def past(days=1):
    return (apps.now() - timedelta(days=days)).isoformat()


def test_new_computer(w):
    async def go(c):
        lic = await post(c, "check", branch="G'allaorol")
        assert lic["state"] == "link" and "rules" not in lic and lic["link"].startswith("https://t.me/sinov_bot?start=app_")
        assert lic["link"] == (await post(c, "check"))["link"] and w.device["expires_at"] is None and not w.bot.sent
        code = lic["link"].split("app_")[1]
        await post(c, "request", 400)                              # ro'yxatdan o'tmasdan promo so'rab bo'lmaydi
        await post(c, "promo", 400, code=await apps.make_promo("scoring", 7))
        await side.cmd_link(NS(from_user=NS(id=50), text=f"/start app_{code}"), w.bot)
        assert w.bot.sent[0][0] == 50 and "KASSA-1" in w.bot.sent[0][1] and "84.54.1.2" in w.bot.sent[0][1]
        assert w.device["user_id"] is None                         # "Ha, meniki" bosilmaguncha ulanmaydi
        w.bot.sent.clear()
        await side.cb_link(NS(data=f"applink:{code}", from_user=NS(id=50), message=NS(edit_text=nothing), answer=nothing), w.bot)
        lic = await post(c, "check")
        assert lic["user"] == "Aziz <b>" and lic["state"] == "trial" and lic["nonce"] == "n1" and lic["hw"] == HW
        assert 6.9 < (lic["until"] - lic["now"]) / 86400 <= 7 and lic["offline"] - lic["now"] == 7 * 86400
        assert lic["rules"]["rates"]["pensiya"] == RATE and lic["rules"]["base"] == 0.5
        assert w.device["branch"] == "G'allaorol" and w.device["ip"]          # bo'sh maydon eskisini o'chirmaydi == "84.54.1.2"
        assert [r["ip"] for r in w.db.t["app_ips"]] == ["84.54.1.2"]
        assert len(w.bot.sent) == 1                               # yangi kompyuter haqida bitta xabar
        chat, text, btns = w.bot.sent[0]
        assert chat == HEAD and "KASSA-1" in text and "Aziz &lt;b&gt;" in text and "+998901112233" in text and "Xodim" in text and "84.54.1.2" in text
        assert {"app:full:1", "app:days:1:7", "app:days:1:30", "app:promo:1", "app:block:1"} <= set(btns)
        assert str(RATE) not in text
        assert (await post(c, "branches"))["rows"] == ["Bulung'ur", "G'allaorol"]
    w.run(go)


async def nothing(*a, **kw):
    return None


def test_bad_requests(w):
    async def go(c):
        await post(c, "check", 400, hw="xx")
        await post(c, "check", 404, app="yoq")
        assert (await c.post("/app/v1/check", data=b"{")).status == 400
        assert (await c.post("/app/v1/check", json=[1])).status == 400
        await post(c, "promo", 400, code="FB-AAAA-BBBB-CCCC")     # hali ro'yxatda yo'q
        assert (await c.get("/panel/api/apps")).status == 404      # panel ro'yxati begonaga yopiq
        assert (await c.post("/panel/api/apps", json={"id": 1, "action": "full"})).status == 404
        assert not w.db.t["app_devices"]
    w.run(go)


def test_expired_and_blocked_get_no_rules(w):
    async def go(c):
        await join(c, w)
        w.device["expires_at"] = past()
        lic = await post(c, "check")
        assert lic["state"] == "expired" and "rules" not in lic
        w.device.update(permanent=True)
        assert (await post(c, "check"))["state"] == "full"
        w.device.update(blocked=True)
        lic = await post(c, "check")
        assert lic["state"] == "blocked" and "rules" not in lic
        await post(c, "admin/login", 403, password=PASSWORD)
    w.run(go)


def test_promo_request_goes_to_admin_and_back(w):
    """So'rov: kim va qaysi IP dan -> tasdiq -> kod dasturning o'zida chiqadi."""
    async def go(c):
        await join(c, w)
        w.device["expires_at"] = past()
        lic = await post(c, "request")
        assert lic["ask"] == "wait" and lic["offer"] is None
        chat, text, btns = w.bot.sent[-1]
        assert chat == HEAD and "Promo kod so'rayapti" in text and all(x in text for x in ("Aziz", "+998901112233", "KASSA-1", "84.54.1.2"))
        assert {"app:code:1:7", "app:code:1:30", "app:code:1:0", "app:no:1"} <= set(btns)
        await post(c, "request", 403)                              # ketma-ket bosib bo'lmaydi
        msg = NS(edit_reply_markup=nothing, edit_text=nothing)
        await side.on_button(NS(data="app:no:1", message=msg, answer=nothing), w.bot)
        assert (await post(c, "check"))["ask"] == "no" and w.bot.sent[-1][0] == 50 and "rad etildi" in w.bot.sent[-1][1]
        await side.on_button(NS(data="app:code:1:15", message=msg, answer=nothing), w.bot)
        lic = await post(c, "check")
        assert lic["state"] == "expired" and lic["ask"] == "" and lic["offer"]["days"] == 15
        assert lic["offer"]["code"] in w.bot.sent[-1][1] and w.bot.sent[-1][0] == 50
        lic = await post(c, "promo", code=lic["offer"]["code"])
        assert lic["state"] == "trial" and lic["offer"] is None and lic["rules"]
    w.run(go)


def test_promo_off_and_extend(w):
    async def go(c):
        await join(c, w)
        w.device["expires_at"] = past()
        code = await apps.make_promo("scoring", apps.STANDARD, 1)
        assert apps.STANDARD == 30
        await apps.promo_act(code, "off")                          # kiritilmagan kod to'xtatildi
        assert (await post(c, "check"))["offer"] is None
        await post(c, "promo", 400, code=code)
        w.db.t["app_promos"][0]["expires_at"] = past()
        p = await apps.promo_act(code, "more")                     # muddati o'tgan bo'lsa ham bugundan 30 kun
        assert not p["off"] and 29.9 < (apps.when(p["expires_at"]) - apps.now()).total_seconds() / 86400 <= 30
        lic = await post(c, "promo", code=code)
        assert 29.9 < (lic["until"] - lic["now"]) / 86400 <= 30
        await apps.promo_act(code, "more")                         # ishlatilgan kod: kompyuterdagi ruxsat uzayadi
        lic = await post(c, "check")
        assert 59.9 < (lic["until"] - lic["now"]) / 86400 <= 60
        alerts = []

        async def alert(text, **kw):
            alerts.append(text)
        await side.on_code(NS(data=f"appcode:off:{code}", message=NS(edit_text=nothing), answer=alert))
        assert "ruxsat ham to'xtadi" in alerts[0] and (await post(c, "check"))["state"] == "expired"
        w.bot.sent.clear()
        await side.expire_job(w.bot)
        assert not w.bot.sent                                      # o'zi to'xtatgani haqida yana xabar kelmaydi
        await apps.act(1, "full")
        with pytest.raises(ValueError):
            await apps.promo_act(code, "more")                     # doimiy ruxsat muddatliga aylanib qolmasin
    w.run(go)


def test_one_account_many_computers(w):
    async def go(c):
        await join(c, w)
        await join(c, w, hw=HW2)
        assert [d["user_id"] for d in w.db.t["app_devices"]] == [50, 50]
        await apps.act(1, "block")                                 # biri yopilsa, ikkinchisi ishlayveradi
        assert (await post(c, "check"))["state"] == "blocked" and (await post(c, "check", hw=HW2))["state"] == "trial"
    w.run(go)


def test_outsider_works_until_admin_decides(w):
    """Xodim bo'lmagan odam: bosh admin belgilamaguncha sinov muddati ishlaydi, u belgilagan muddat esa bugundan hisoblanadi."""
    async def nothing(*a, **kw):
        pass

    async def go(c):
        said = []

        async def say(text, **kw):
            said.append(text)
        w.db.t["apps"][0]["trial_days"] = 30
        lic = await post(c, "check")
        code = lic["link"].split("start=app_")[1]
        await side.cb_link(NS(data=f"applink:{code}", from_user=NS(id=51), message=NS(edit_text=say), answer=nothing), w.bot)
        chat, text, buttons = w.bot.sent[-1]
        assert chat == HEAD and "Xodim bo'lmagan" in text and "30 kun ishlaydi" in text and "bugundan boshlab" in text
        assert {"app:days:1:7", "app:full:1", "app:block:1", "app:promo:1"} <= set(buttons) and "30 kun ishlaydi" in said[-1]

        def left(x):
            return round((x["until"] - x["now"]) / 86400)
        lic = await post(c, "check")
        assert lic["state"] == "trial" and left(lic) == 30 and lic["rules"] and not lic["guide"] and lic["ip"] == "84.54.1.2"
        await side.on_button(NS(data="app:days:1:7", message=NS(edit_text=nothing), answer=say), w.bot)
        assert "bugundan 7 kun" in said[-1] and left(await post(c, "check")) == 7      # 37 emas
        await side.on_button(NS(data="app:days:1:7", message=NS(edit_text=nothing), answer=say), w.bot)
        assert "7 kun qo'shildi" in said[-1] and left(await post(c, "check")) == 14
        w.device["expires_at"] = past()                             # tugagach to'xtaydi
        lic = await post(c, "check")
        assert lic["state"] == "expired" and "rules" not in lic
    w.run(go)


@pytest.mark.parametrize("text,want", [
    ("84.54.1.2", ("84.54.1.2", None, None)), ("84.54.1.2 45", ("84.54.1.2", None, 45)), ("Salom, IP: 84.54.1.2. 90 kun kerak", ("84.54.1.2", None, 90)),
    ("Scoring. Kompyuter №5, IP 84.54.1.2", ("84.54.1.2", 5, None)), ("№5", ("", 5, None)), ("#5 60 kun", ("", 5, 60)), ("2a02:4780::1", ("2a02:4780::1", None, None)),
    ("999.1.1.1", None), ("10 000 000", None), ("10.000.000", None), ("12:30:45", None), ("Salom", None), ("30 kun", None), ("84.54.1.2 99999", ("84.54.1.2", None, None))])
def test_parse_query(text, want):
    assert apps.parse_query(text) == want


def test_admin_finds_computer_by_ip(w):
    """Bosh admin IP ni botga tashlaydi: kompyuter topiladi va muddat shu yerdan beriladi."""
    async def go(c):
        out = []

        async def rec(text=None, reply_markup=None, **kw):
            out.append((text, [b.callback_data for r in reply_markup.inline_keyboard for b in r] if reply_markup else []))

        async def ask(text):
            await side.on_search(NS(text=text, answer=rec))
            return out[-1]
        await post(c, "check")                                      # hali ro'yxatdan o'tmagan
        text, btns = await ask("84.54.1.2 45")
        assert "Topildi" in text and "KASSA-1" in text and btns[0] == "app:days:1:45"
        await side.on_button(NS(data="app:days:1:45", message=NS(edit_text=rec), answer=rec), w.bot)
        assert "Telegram orqali kirgach" in out[-1][0] and (await post(c, "check"))["state"] == "link"
        code = (await post(c, "check"))["link"].split("start=app_")[1]
        d = await apps.link(code, 51)                               # xodim emas, lekin muddat oldindan berilgan
        lic = await post(c, "check")
        assert d["ask"] == "" and lic["state"] == "trial" and round((lic["until"] - lic["now"]) / 86400) == 45
        await post(c, "check", hw=HW2, pc="<b>PC</b>")
        text, btns = await ask("Mening IP manzilim 84.54.1.2")
        assert "2 ta kompyuter" in text and set(btns) == {"app:show:1", "app:show:2"} and "&lt;b&gt;" in text
        await side.on_button(NS(data="app:show:2", message=NS(edit_text=rec), answer=rec), w.bot)
        assert "№2" in out[-1][0] and "app:full:2" in out[-1][1]
        assert "№2" in (await ask("Kompyuter №2, IP 84.54.1.2"))[0]
        assert "hech qachon kirmagan" in (await ask("Kompyuter №2, IP 8.8.8.8"))[0]
        assert "topilmadi" in (await ask("8.8.8.8"))[0] and "ichki tarmoq" in (await ask("192.168.1.5"))[0]
    w.run(go)


def test_relink_gives_no_new_trial(w):
    async def go(c):
        await join(c, w)
        old = w.device["expires_at"] = past()
        w.device["user_id"] = None                                 # akkaunt bazadan o'chirilgan
        await join(c, w, uid=51)
        assert w.device["expires_at"] == old and apps.state(w.device) == "expired"
        w.device.update(user_id=None, link_code="eski", link_until=past())
        assert await apps.by_link("eski") is None and await apps.link("eski", 50) is None
    w.run(go)


def test_new_person_continues_after_phone(w):
    """Botga birinchi marta kirgan odam: telefon so'raladi, keyin ulash davom etadi."""
    async def go(c):
        code = (await post(c, "check"))["link"].split("app_")[1]
        side.remember(50, f"/start app_{code}")
        side.remember(51, "/start ref_5")
        assert await side.resume(w.bot, 50) and w.bot.sent[-1][2] == [f"applink:{code}", "applink:"]
        assert not await side.resume(w.bot, 50) and not await side.resume(w.bot, 51)
    w.run(go)


def test_expire_notice_once(w):
    async def go(c):
        await join(c, w)
        await side.expire_job(w.bot)
        assert not w.bot.sent
        w.device["expires_at"] = past()
        await side.expire_job(w.bot)
        await side.expire_job(w.bot)
        assert len(w.bot.sent) == 1 and "muddati tugadi" in w.bot.sent[0][1]
        await apps.act(1, "days", 10)                              # yana muddat berilsa, keyingi tugashda yana xabar
        assert w.device["told"] is False and apps.state(w.device) == "trial"
    w.run(go)


def test_promo_codes(w):
    async def go(c):
        await join(c, w)
        await join(c, w, hw=HW2)
        w.device["expires_at"] = past()
        code = await apps.make_promo("scoring", 10)
        lic = await post(c, "promo", code=code.lower().replace("-", " "))
        assert lic["state"] == "trial" and 9.9 < (lic["until"] - lic["now"]) / 86400 <= 10
        await post(c, "promo", 400, code=code)                     # bir martalik
        await post(c, "promo", 400, hw=HW2, code=code)
        own = await apps.make_promo("scoring", None, 1)
        assert "boshqa kompyuter" in (await post(c, "promo", 400, hw=HW2, code=own))["error"]
        w.device["blocked"] = True
        general = await apps.make_promo("scoring", 7)
        assert "bloklangan" in (await post(c, "promo", 400, code=general))["error"]
        assert (await post(c, "promo", code=own))["state"] == "full"      # aynan shu kompyuterga berilgan kod ochadi
        late = await apps.make_promo("scoring", 7)
        w.db.t["app_promos"][-1]["expires_at"] = past()
        await post(c, "promo", 400, hw=HW2, code=late)
        for _ in range(8):
            r = await c.post("/app/v1/promo", json={"app": "scoring", "hw": HW2, "code": "FB-2222-2222-2222"})
        assert r.status == 403                                     # terib topib bo'lmaydi
    w.run(go)


def test_promo_race(w):
    """Bitta kodni ikki kompyuter bir vaqtda kiritsa, faqat bittasiga ishlaydi."""
    async def go(c):
        await join(c, w)
        await join(c, w, hw=HW2)
        code = await apps.make_promo("scoring", None)
        a, b = w.db.t["app_devices"]
        res = await asyncio.gather(apps.use_promo(dict(a), code), apps.use_promo(dict(b), code), return_exceptions=True)
        assert sum(isinstance(r, ValueError) for r in res) == 1 and sum(d["permanent"] for d in (a, b)) == 1
    w.run(go)


def test_days_added_to_remaining(w):
    async def go(c):
        await join(c, w)
        d = await apps.act(1, "days", 30)
        assert 36.9 < (apps.when(d["expires_at"]) - apps.now()).total_seconds() / 86400 <= 37
        with pytest.raises(ValueError):
            await apps.act(1, "days", 5000)
    w.run(go)


def test_password(w):
    async def go(c):
        await join(c, w)
        assert "noto'g'ri" in (await post(c, "admin/login", 403, password="x"))["error"]
        ok = await post(c, "admin/login", password=PASSWORD)
        assert ok["rules"]["rates"]["hamkor"] == RATE and w.device["fails"] == 0
        for _ in range(5):
            await post(c, "admin/login", 403, password="x")
        assert "Parol 5 marta xato" in w.bot.sent[-1][1]
        assert "Ko'p marta" in (await post(c, "admin/login", 400, password=PASSWORD))["error"]    # to'g'risi ham kutadi
        w.device["locked_until"] = past()
        await post(c, "admin/login", password=PASSWORD)
        w.db.t["bot_kv"] = [r for r in w.db.t["bot_kv"] if r["key"] != "apps_admin"]
        assert "sozlanmagan" in (await post(c, "admin/login", 400, password=""))["error"]
    w.run(go)


def test_save_rules(w):
    async def go(c):
        w.db.t["bot_users"].append({"id": HEAD, "first_name": "Admin", "last_name": "", "username": None, "phone": "+998900000000"})
        await join(c, w, uid=HEAD)
        await join(c, w, hw=HW2)
        s = await post(c, "admin/login", password=PASSWORD)
        rules = {**s["rules"], "base": 0.55, "rates": {**s["rules"]["rates"], "hamkor": 50}}
        await post(c, "admin/save", 403, token="x.y", rules=rules)
        await post(c, "admin/save", 403, hw=HW2, token=s["token"], rules=rules)       # boshqa kompyuterda o'tmaydi
        for bad in ({"base": 5}, {"base": "50"}, {"rates": {}}, {"terms": {**rules["terms"], "hamkor": []}},
                    {"raise": {**rules["raise"], "hamkor": 10 ** 9}}, {"raised": 0.1}, {"min": True}):
            await post(c, "admin/save", 400, token=s["token"], rules={**rules, **bad})
        assert w.db.t["products"][2]["rate"] == RATE               # xato bo'lsa hech narsa yozilmaydi
        lic = await post(c, "admin/save", token=s["token"], rules=rules)
        assert lic["rules"]["base"] == 0.55 and lic["rules"]["rates"]["hamkor"] == 50
        assert [p["rate"] for p in w.db.t["products"]] == [RATE, RATE, 50]
        await scoring.refresh()                                    # bot ham shu qoidada hisoblaydi
        assert scoring.BASE_LIMIT == 0.55 and "55%" in scoring.limit_text("hamkor")
        panel._epoch.update(v=1, at=10 ** 12)                      # /panel_yopish bu kirishni ham yopadi
        await post(c, "admin/save", 403, token=s["token"], rules=rules)
    w.run(go)


def press_rule(w, data, log):
    async def rec(text=None, **kw):
        log.append((text, [b.callback_data for row in kw["reply_markup"].inline_keyboard for b in row] if kw.get("reply_markup") else []))
    return side.on_rules(NS(data=data, message=NS(edit_text=rec), answer=rec), w.bot)


def test_rules_need_approval_from_other_computer(w):
    """Parolni bilgan begona kompyuter: o'zgarish faqat o'zida, tasdiqlansa hamma joyda."""
    async def go(c):
        log = []
        await join(c, w)
        await join(c, w, hw=HW2)
        s = await post(c, "admin/login", password=PASSWORD)
        rules = {**s["rules"], "min": 1_500_000, "terms": {**s["rules"]["terms"], "hamkor": [12, 18]}, "rates": {**s["rules"]["rates"], "hamkor": 5}}

        async def ask(new=rules):
            lic = await post(c, "admin/save", token=s["token"], rules=new)
            assert lic["rules"] == new and lic["local"] and not lic["head"]
            return next(x for x in w.bot.sent[-1][2] if ":yes:" in x)

        async def mine():
            r = await post(c, "check")
            return r["rules"], r["local"]

        async def now():                                                     # boshqa kompyuterda
            return (await post(c, "check", hw=HW2))["rules"]
        yes = await ask()
        chat, text, kb = w.bot.sent[-1]
        assert chat == HEAD and "KASSA-1" in text and "app:block:1" in kb
        assert f"Yillik foiz (hamkor): {RATE:g}% → <b>5%</b>" in text and "Muddatlar (hamkor): 12 oy → <b>12, 18 oy</b>" in text
        assert "Eng kichik summa: 3 000 000 so'm → <b>1 500 000 so'm</b>" in text and text.count("•") == 3
        assert await now() == s["rules"]
        await press_rule(w, yes.replace("yes", "undo"), log)                 # yozilmaganini qaytarib bo'lmaydi
        assert "allaqachon" in log[-1][0] and await now() == s["rules"]
        await press_rule(w, yes.replace("yes", "no"), log)
        assert "Tasdiqlanmadi" in log[-1][0] and "faqat sizning" in w.bot.sent[-1][1] and w.bot.sent[-1][0] == 50
        await press_rule(w, yes, log)
        assert "allaqachon" in log[-1][0] and await now() == s["rules"] and await mine() == (rules, True)
        n = len(w.bot.sent)                                                  # rad etilgani qayta so'ralmaydi, yangisi so'raladi
        await post(c, "admin/save", token=s["token"], rules=rules)
        assert len(w.bot.sent) == n
        await post(c, "admin/save", token=s["token"], rules={**rules, "base": 0.55})
        assert w.bot.sent[-1][1].count("•") == 1 and (await mine())[0]["base"] == 0.55
        assert (await post(c, "admin/login", password=PASSWORD))["rules"]["base"] == 0.55
        await press_rule(w, next(x for x in w.bot.sent[-1][2] if ":yes:" in x).replace("yes", "no"), log)
        reset = log[-1][1][0]
        await press_rule(w, reset, log)                                      # shu o'zgarish bekor, oldingisi turadi
        assert reset.startswith("apprule:reset:") and await mine() == (rules, True) and "bekor qilindi" in w.bot.sent[-1][1]
        assert not (await post(c, "admin/save", token=s["token"], reset=True))["local"] and await mine() == (s["rules"], False)

        yes = await ask()
        await press_rule(w, yes, log)
        got = await now()
        assert await mine() == (rules, False) and got["min"] == 1_500_000 and got["rates"]["hamkor"] == 5 and got["terms"]["hamkor"] == [12, 18]
        undo = log[-1][1][0]
        assert undo == yes.replace("yes", "undo")
        await press_rule(w, undo, log)
        assert await now() == s["rules"] and await mine() == (s["rules"], False) and "eski holiga" in log[-1][0] and "apprule" not in str(log[-1][1])
        await press_rule(w, undo, log)
        assert "allaqachon" in log[-1][0]

        yes = await ask()                                                    # kutib turganda qoida boshqa joydan o'zgardi
        await apps.save_rules({**s["rules"], "min": 2_000_000})
        await press_rule(w, yes, log)
        assert "keyinroq" in log[-1][0] and (await now())["min"] == 2_000_000 and (await now())["rates"]["hamkor"] == RATE

        await post(c, "admin/save", token=s["token"], reset=True)
        w.bot.send_message = None                                            # xabar bormasa o'zida ham o'zgarmaydi
        assert "yuborib bo'lmadi" in (await post(c, "admin/save", 403, token=s["token"], rules=rules))["error"]
        assert (await now())["min"] == 2_000_000 and not (await mine())[1]
        await apps.set_local(1, {"cap.pensiya": 1})                          # umumiysiga to'g'ri kelmaydigan qoida: umumiysi olinadi
        assert (await mine())[0]["cap"]["pensiya"] == s["rules"]["cap"]["pensiya"]
        await press_rule(w, "apprule:yes:yoq", log)
        assert "topilmadi" in log[-1][0]
    w.run(go)


def test_guide_only_for_allowed(w):
    async def go(c):
        log = []
        w.db.t["products"].append({"key": "garov", "title": "Garov", "active": True, "rate": RATE, "new_car_rate": 7, "min_amount": 3_000_000, "max_amount": 30_000_000,
                                   "min_months": 12, "max_months": 24, "grace_days": 30, "conditions": "- Mashina <b>2000</b>-yildan", "documents": "Pasport\n<i>(Texpasport &amp; polis)</i>"})
        w.db.t["products"].append({"key": "yopiq", "title": "Yopiq", "active": False, "rate": 1})
        w.db.t["bot_kv"].append({"key": "s:guide_extra", "value": "Umumiy gap\n# Garov hujjatlari\n- Notarius"})
        assert "error" in await post(c, "guide", 400)                        # ro'yxatda yo'q
        await join(c, w)
        lic = await post(c, "check")
        assert not lic["guide"] and "ruxsati" in (await post(c, "guide", 403))["error"]

        async def rec(text=None, **kw):
            log.append(text)

        async def press():
            await side.on_button(NS(data="app:guide:1", message=NS(edit_text=rec), answer=rec), w.bot)
        await press()
        assert "Qo'llanma: ochiq" in log[-1] and (await post(c, "check"))["guide"]
        rows = {r["title"]: r for r in (await post(c, "guide"))["rows"]}
        assert "Yopiq" not in rows and rows["Qo'shimcha"]["blocks"][0]["items"] == ["Umumiy gap"]
        assert rows["Garov hujjatlari"]["blocks"][0]["items"] == ["Notarius"]
        text = str(rows["Garov"])
        assert "Mashina 2000-yildan" in text and "(Texpasport & polis)" in text and f"{RATE:g}%" in text and "7%" in text and "12 – 24 oy" in text and "<" not in text
        w.device["blocked"] = True
        await post(c, "guide", 403)
        w.device["blocked"] = False
        await press()
        assert "Qo'llanma: yopiq" in log[-1]
        await post(c, "guide", 403)
        h = {"Authorization": "Bearer " + panel._sign({"k": "s", "u": HEAD, "exp": 9 ** 11, "e": 0})}
        d = await (await c.post("/panel/api/apps", headers=h, json={"id": "1", "action": "guide_on"})).json()
        assert d["devices"][0]["guide"] and not d["devices"][0]["local"]
        await post(c, "guide")
        w.device.update(user_id=None, link_code="q", link_until=(apps.now() + timedelta(minutes=5)).isoformat())
        await apps.link("q", 50)                                             # boshqa odamga o'tsa, ruxsat o'tmaydi
        assert not (await post(c, "check"))["guide"]
    w.run(go)


def test_undo_keeps_later_changes(w):
    async def go(c):
        log = []
        await join(c, w, uid=HEAD)
        s = await post(c, "admin/login", password=PASSWORD)
        w.bot.sent.clear()
        await post(c, "admin/save", token=s["token"], rules=s["rules"])      # hech narsa o'zgarmagan: xabar ham yo'q
        assert not w.bot.sent
        one = {**s["rules"], "base": 0.55}
        await post(c, "admin/save", token=s["token"], rules=one)             # o'z kompyuteridan: darhol
        assert "50% → <b>55%</b>" in w.bot.sent[-1][1] and w.bot.sent[-1][2][0].startswith("apprule:undo:")
        first = w.bot.sent[-1][2][0]
        await post(c, "admin/save", token=s["token"], rules={**one, "cap": {**one["cap"], "pensiya": 60_000_000}})
        real = apps.save_rules

        async def broken(raw):
            raise apps.DBError("uzildi")
        apps.save_rules = broken
        try:
            with pytest.raises(apps.DBError):
                await press_rule(w, first, log)
        finally:
            apps.save_rules = real
        await press_rule(w, first, log)                                      # yozilmagan bo'lsa tugma yana ishlaydi
        got = await apps.full_rules()
        assert got["base"] == 0.5 and got["cap"]["pensiya"] == 60_000_000
        for r in w.db.t["bot_kv"]:
            if r["key"].startswith(apps.LOG):
                r["value"]["at"] = past(200)
        await post(c, "admin/save", token=s["token"], rules={**one, "cap": got["cap"]})
        assert sum(r["key"].startswith(apps.LOG) for r in w.db.t["bot_kv"]) == 1       # eskilari tozalanadi
    w.run(go)


def test_extend_with_password(w):
    """Parol bilan kirilganda muddat shu joyning o'zida kunlab cho'ziladi, muddati tugagan kompyuterda ham."""
    async def go(c):
        await join(c, w)
        w.device["expires_at"] = past()
        lic = await post(c, "check")
        s = await post(c, "admin/login", password=PASSWORD)
        w.bot.sent.clear()
        ask = {"token": s["token"], "was": lic["until"]}
        for bad in (0, 5000, "7", 1.5, True, None):
            await post(c, "admin/extend", 400, **ask, days=bad)
        await post(c, "admin/extend", 403, token="x.y", was=lic["until"], days=45)
        new = await post(c, "admin/extend", **ask, days=45)
        assert new["state"] == "trial" and 44.9 < (new["until"] - new["now"]) / 86400 <= 45 and new["rules"]
        assert (await post(c, "admin/extend", **ask, days=45))["until"] == new["until"]      # takroriy so'rov qo'shmaydi
        assert len(w.bot.sent) == 1 and "45 kunga" in w.bot.sent[0][1]
        await apps.act(1, "full")
        assert "doimiy" in (await post(c, "admin/extend", 400, **ask, days=45))["error"]
        w.device["blocked"] = True
        await post(c, "admin/extend", 403, **ask, days=45)
        await post(c, "request", 403)
    w.run(go)


def test_admin_token_lifetime(w, monkeypatch):
    async def go(c):
        await join(c, w)
        s, real = await post(c, "admin/login", password=PASSWORD), wapps.time.time
        lic = await post(c, "check")
        monkeypatch.setattr(wapps, "time", NS(time=lambda: real() + 3600, monotonic=wapps.time.monotonic))
        await post(c, "admin/save", 403, token=s["token"], rules=s["rules"])                 # qoidalar uchun 15 daqiqa
        await post(c, "admin/extend", token=s["token"], was=lic["until"], days=3)            # internet kech ulangan
    w.run(go)


def test_no_server_key(w):
    async def go(c):
        w.db.t["bot_kv"].clear()
        assert "kalit" not in (await post(c, "check", 503))["error"]
    w.run(go)


def test_panel_and_telegram_buttons(w):
    log = []

    async def rec(*a, **kw):
        log.append((a, kw))

    def press(data):
        msg = NS(edit_reply_markup=rec, edit_text=rec, answer=rec)
        return side.on_button(NS(data=data, message=msg, answer=rec), w.bot)

    async def go(c):
        await join(c, w)
        h = {"Authorization": "Bearer " + panel._sign({"k": "s", "u": HEAD, "exp": 9 ** 11, "e": 0})}
        d = (await (await c.get("/panel/api/apps", headers=h)).json())["devices"][0]
        assert d["online"] and d["state"] == "trial" and d["ips"][0]["ip"] == "84.54.1.2" and "hw" not in d
        r = await c.post("/panel/api/apps", headers=h, json={"id": "1", "action": "block"})
        assert (await r.json())["devices"][0]["state"] == "blocked"
        code = (await (await c.post("/panel/api/apps", headers=h, json={"action": "promo", "app": "scoring", "days": "7"})).json())["code"]
        assert apps.norm_code(code) == code
        await press("app:open:1")
        assert apps.state(w.device) == "trial"
        await press("app:code:1:0")
        assert w.db.t["app_promos"][-1]["device_id"] == 1 and w.db.t["app_promos"][-1]["days"] is None
        assert w.db.t["app_promos"][-1]["code"] in w.bot.sent[-1][1]
        await press("app:full:1")
        assert apps.state(w.device) == "full"
        await press("app:block:99")                                # yo'q kompyuter: xato emas, ogohlantirish
        assert "yo'q" in log[-1][0][0]
    w.run(go)


def test_only_head_admin_presses():
    f = side.router.callback_query._handler.filters
    assert any(type(x.callback).__name__ == "IsHeadAdmin" for x in f)


def test_rules_survive_db_error(w, monkeypatch):
    async def go():
        w.db.t["bot_kv"].append({"key": "scoring_rules", "value": {**scoring_rules.DEFAULT, "base": 0.6}})
        assert (await scoring_rules.load(True))["base"] == 0.6

        async def broken(*a, **kw):
            raise apps.DBError("yo'q")
        monkeypatch.setattr(db, "request", broken)
        assert (await scoring_rules.load(True))["base"] == 0.6
    asyncio.run(go())


def test_key_is_made_once_by_server(w, monkeypatch):
    """Kalit yo'q bo'lsa, server o'zi yaratadi; bor bo'lsa yoki boshqa server ulgursa, tegmaydi."""
    monkeypatch.setattr(apps, "KEY_BITS", 1024)
    kv = w.db.t["bot_kv"]
    asyncio.run(apps.ensure_key())
    assert apps._key["n"] == N                       # borini almashtirmadi
    kv[:] = [r for r in kv if r["key"] != "apps_key"]
    apps._key.clear()
    with pytest.raises(apps.DBError):
        asyncio.run(apps.signed({"a": 1}))
    asyncio.run(apps.ensure_key())
    row = next(r["value"] for r in kv if r["key"] == "apps_key")
    n, d = int(row["n"], 16), int(row["d"], 16)
    assert n != N and pow(pow(5, d, n), 65537, n) == 5 and apps._key == {"n": n, "d": d}
    asyncio.run(apps.signed({"a": 1}))
    apps._key.clear()                                # ikki server bir vaqtda yaratsa, birinchi yozilgani qoladi
    real = db.select
    calls = []

    async def late(*a, **kw):
        calls.append(1)
        return [] if len(calls) == 1 else await real(*a, **kw)
    monkeypatch.setattr(db, "select", late)
    asyncio.run(apps.ensure_key())
    assert apps._key["n"] == n and sum(r["key"] == "apps_key" for r in kv) == 1
    apps._key.clear()


def test_new_version(w, monkeypatch, tmp_path):
    """Yangi .exe: kodi imzolangan javobda, fayl o'zgarmasdan beriladi; fayl bo'lmasa yangilanish haqida gap yo'q."""
    monkeypatch.setattr(apps, "RELEASES", tmp_path)

    async def go(c):
        apps.releases.cache_clear()
        assert "update" not in await post(c, "check") and (await c.get("/app/v1/file/scoring")).status == 404
        for name, body in (("scoring-1.9.0.exe", b"eski"), ("scoring-1.10.0.exe", b"yangi"), ("scoring-2.exe", b"x"), ("boshqa-9.0.0.exe", b"y")):
            (tmp_path / name).write_bytes(body)
        apps.releases.cache_clear()
        lic, sha = await post(c, "check"), lambda b: hashlib.sha256(b).hexdigest()
        assert lic["update"] == {"version": "1.10.0", "sha256": sha(b"yangi")}
        assert lic["releases"] == [lic["update"], {"version": "1.9.0", "sha256": sha(b"eski")}]      # oldingisiga qaytish uchun
        assert await (await c.get("/app/v1/file/scoring?v=1.9.0")).read() == b"eski"
        assert (await c.get("/app/v1/file/scoring?v=1.0.0")).status == 404
        r = await c.get("/app/v1/file/scoring")
        assert r.status == 200 and await r.read() == b"yangi" and "scoring-1.10.0.exe" in r.headers["Content-Disposition"]
        for bad in ("..%2F..%2Fmain", "yoq", "SCORING"):
            assert (await c.get(f"/app/v1/file/{bad}")).status == 404
    try:
        w.run(go)
    finally:
        apps.releases.cache_clear()


def test_no_secrets_in_repo():
    """Repo ochiq: kalit va parol kodi faqat bazada."""
    for path in ("core/apps.py", "web/apps.py", "sql/bot_schema.sql"):
        text = open(os.path.join(ROOT, path), encoding="utf-8").read()
        import re
        assert not re.search(r"\b[0-9a-f]{64,}\b", text), path


def test_creator_links(w):
    assert apps.creator_links("Instagram - https://instagram.com/a\nhttps://t.me/b\nhavolasiz\nX http://x.com/a\nYomon javascript:alert(1)") == [
        ["Instagram", "https://instagram.com/a"], ["t.me", "https://t.me/b"]]

    async def go(c):
        assert "creator" not in await post(c, "check")
        w.db.t["bot_kv"].append({"key": "s:creator_links", "value": "Instagram https://instagram.com/a"})
        content.invalidate()
        assert (await post(c, "check"))["creator"] == [["Instagram", "https://instagram.com/a"]]
    w.run(go)
