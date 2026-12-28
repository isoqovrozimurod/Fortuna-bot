"""Foydalanuvchi sahifasi (/web), panel havolalari va kelgan-ketganlar xabari (tarmoqsiz)."""
import asyncio
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from aiohttp import web as aioweb
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import content, users  # noqa: E402
from core.db import DBError  # noqa: E402
from handlers import commands, members, scoring, valyuta  # noqa: E402
from handlers import panel as hpanel  # noqa: E402
from web import cabinet, panel  # noqa: E402

HEAD, STAFF, USER = 1, 7, 50
RATE, NEW_RATE = 47.125, 41.375                 # javoblarda qidiriladi: tasodifan uchramaydigan sonlar
PRODUCTS = [
    {"key": "pensiya", "title": "Pensiya", "heading": "Pensiya", "emoji": "✅", "audience": "", "active": True, "rate": RATE,
     "min_amount": 3_000_000, "max_amount": 50_000_000, "min_months": 12, "max_months": 36, "conditions": "Shart <b>bir</b>",
     "documents": "Pasport", "car_year": False, "new_car_rate": None, "grace_days": 0},
    {"key": "garov", "title": "Garov", "heading": "Garov", "emoji": "🚗", "audience": "", "active": True, "rate": RATE,
     "min_amount": 3_000_000, "max_amount": 300_000_000, "min_months": 12, "max_months": 36, "conditions": "", "documents": "",
     "car_year": True, "new_car_rate": NEW_RATE, "grace_days": 0},
    {"key": "yopiq", "title": "Yopiq", "active": False, "rate": RATE, "max_amount": 10, "max_months": 12}]
BRANCHES = [{"id": 1, "region": "Jizzax", "name": "G'allaorol", "reception": "72 432 15 00", "manager": "Maxfiy Odam",
             "manager_phone": "90 111 22 33", "office_phone": "1", "responsible": "Maxfiy", "map_url": "https://maps.app.goo.gl/x",
             "lat": 40.02, "lng": 67.58}, {"id": 2, "region": "Buxoro", "name": "Jondor", "map_url": "javascript:alert(1)"}]


class World:
    def __init__(self, mp):
        self.epoch, self.staff, self.left = 0, {STAFF}, 1
        mp.setattr(panel, "settings", NS(admin_id=HEAD))

        async def epoch():
            return self.epoch

        async def staff_ids(force=False):
            return self.staff

        async def is_staff(uid):
            return uid == HEAD or uid in self.staff

        async def consume(uid):
            self.left -= 1
            return self.left

        async def products():
            return [p for p in PRODUCTS if p["active"]]

        async def product(key):
            return next((p for p in PRODUCTS if p["key"] == key), None)

        async def branches():
            return BRANCHES

        async def select(table, **kw):
            return [{"first_name": "Aziz"}] if table == "bot_users" else []

        async def get(key):
            return content.SETTINGS[key][1]

        async def number(*a):
            return 3
        for mod in (panel, cabinet):
            mp.setattr(mod, "epoch", epoch)
        mp.setattr(cabinet, "staff_ids", staff_ids)
        mp.setattr(cabinet, "is_staff", is_staff)
        mp.setattr(cabinet, "is_admin", lambda u: u == HEAD)
        mp.setattr(cabinet.db, "select", select)
        for k, v in (("products", products), ("product", product), ("branches", branches), ("get", get)):
            mp.setattr(content, k, v)
        mp.setattr(cabinet.referral, "consume", consume)
        for k in ("remaining", "invited_count", "admin_bonus", "step_bonus"):
            mp.setattr(cabinet.referral, k, number)
        panel._used.clear()
        cabinet._used.clear()

    def run(self, fn):
        async def go():
            app = aioweb.Application()
            panel.setup(app)
            cabinet.setup(app)
            async with TestClient(TestServer(app)) as c:
                return await fn(c)
        return asyncio.run(go())

    async def enter(self, c, uid):
        """Havolani ochadi va seans sarlavhasini qaytaradi (cookie Secure: http sinovda o'zimiz qo'yamiz)."""
        r = await c.get((await cabinet.login_link("", uid)), allow_redirects=False)
        assert r.status == 303 and r.headers["Location"] == "/web"
        ck = r.cookies[cabinet.COOKIE]
        assert ck["httponly"] and ck["secure"] and ck["path"] == "/web" and ck["samesite"] == "Lax"
        return {"Cookie": f"{cabinet.COOKIE}={ck.value}"}


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


GETS = ("me", "products", "invite", "branches", "contact", "vacancies")


def test_no_session(w):
    async def go(c):
        for url in ("/web", "/web?t=soxta.token", "/web?t="):
            assert (await c.get(url)).status == 404
        for name in (*GETS, "rates", "scoring"):
            assert (await c.get(f"/web/api/{name}")).status == 401
        for name in ("calc", "free", "scoring"):
            assert (await c.post(f"/web/api/{name}", json={})).status == 401
    w.run(go)


def test_link_once_and_personal(w):
    async def go(c):
        link = await cabinet.login_link("", USER)
        r = await c.get(link, allow_redirects=False)
        mine = {"Cookie": f"{cabinet.COOKIE}={r.cookies[cabinet.COOKIE].value}"}
        assert (await c.get(link, allow_redirects=False)).status == 403                      # begona brauzer
        assert (await c.get(link, headers=mine, allow_redirects=False)).status == 303        # o'sha brauzer
        page = await c.get("/web", headers=mine)
        assert page.status == 200 and "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        w.epoch += 1                                                                         # /panel_yopish
        assert (await c.get("/web/api/me", headers=mine)).status == 401
        r = await c.get("/web", headers=mine)
        assert r.status == 403 and "/web" in await r.text()
    w.run(go)


def test_expired_link(w, monkeypatch):
    async def go(c):
        monkeypatch.setattr(cabinet, "LOGIN_TTL", -1)
        assert (await c.get(await cabinet.login_link("", USER), allow_redirects=False)).status == 403
    w.run(go)


def test_never_opens_panel(w):
    """/web havolasi ham, seansi ham panelni ochmaydi — hatto bosh adminning ID si bilan; aksi ham shunday."""
    async def go(c):
        for uid in (USER, STAFF, HEAD):
            tok = (await cabinet.login_link("", uid)).split("t=")[1]
            assert (await c.get(f"/panel?t={tok}")).status == 403
            ses = (await w.enter(c, uid))["Cookie"].split("=", 1)[1]
            for h in ({"Authorization": f"Bearer {ses}"}, {"Cookie": f"{panel.COOKIE}={ses}"}):
                assert (await c.get("/panel/api/meta", headers=h)).status == 404
                assert (await c.get("/panel", headers=h)).status == 404
        tok = (await panel.login_link("")).split("t=")[1]
        assert (await c.get(f"/web?t={tok}", allow_redirects=False)).status == 403
    w.run(go)


def test_roles(w):
    async def go(c):
        user, staff = await w.enter(c, USER), await w.enter(c, STAFF)
        good = {"type": "pensiya", "amount": "10 000 000", "months": "24", "income": "2,5 mln", "payments": "0"}
        assert (await (await c.get("/web/api/me", headers=user)).json())["staff"] is False
        assert (await c.get("/web/api/scoring", headers=user)).status == 403
        assert (await c.post("/web/api/scoring", headers=user, json=good)).status == 403
        r = await c.post("/web/api/scoring", headers=staff, json=good)
        assert r.status == 200 and (await r.json())["status"] in ("ok", "extra", "no")
        w.staff = set()                                                                      # ishdan ketdi: seans ochiq bo'lsa ham
        assert (await c.post("/web/api/scoring", headers=staff, json=good)).status == 403
    w.run(go)


def test_scoring_same_as_bot(w):
    async def go(c):
        h = await w.enter(c, STAFF)
        r = await (await c.post("/web/api/scoring", headers=h, json={"type": "pensiya", "amount": "10000000", "months": "24",
                                                                     "income": "2500000", "payments": ""})).json()
        bot = scoring.calculate_scoring("pensiya", 10_000_000, 2_500_000, 0, "", RATE, 24)
        assert r["status"] == bot["status"] and r["ann"] == round(bot["ann_payment_requested"])
        assert [b["ann"] for b in r["base"]] == [v["ann"] for v in bot["max_base"].values()]
        for bad in ({"amount": "1"}, {"income": "0"}, {"income": "abc"}, {"months": "13"}, {"type": "x"}, {"payments": "abc"}):
            body = {"type": "pensiya", "amount": "10000000", "months": "24", "income": "2500000", "payments": "0", **bad}
            assert (await c.post("/web/api/scoring", headers=h, json=body)).status == 400, bad
    w.run(go)


def test_rate_never_leaves(w):
    """Kredit foizi hech bir javobda yo'q (sahifa matnida ham)."""
    async def go(c):
        out = []
        for uid in (USER, STAFF):
            h = await w.enter(c, uid)
            for name in (*GETS, *(("scoring",) if uid == STAFF else ())):
                r = await c.get(f"/web/api/{name}", headers=h)
                assert r.status == 200, name
                out.append(await r.text())
            for name, body in (("calc", {"key": "pensiya", "amount": "10000000", "months": "12"}),
                               ("calc", {"key": "garov", "amount": "10000000", "months": "12", "year": str(datetime.now().year)}),
                               ("calc", {"key": "garov", "amount": "1", "months": "12", "year": "1990"})):
                out.append(await (await c.post(f"/web/api/{name}", headers=h, json=body)).text())
            if uid == STAFF:
                out.append(await (await c.post("/web/api/scoring", headers=h, json={
                    "type": "pensiya", "amount": "10000000", "months": "12", "income": "3000000", "payments": "0"})).text())
        text = "\n".join(out)
        assert "rate" not in text and str(RATE) not in text and str(NEW_RATE) not in text and "47.1" not in text and "47,1" not in text
    w.run(go)


def test_calc_rules(w):
    async def go(c):
        h, now = await w.enter(c, USER), datetime.now().year

        async def calc(**b):
            r = await c.post("/web/api/calc", headers=h, json=b)
            return r.status, await r.json()
        assert (await calc(key="pensiya", amount="10 000 000", months="12"))[0] == 200
        for bad in ({"key": "yopiq"}, {"key": "yo'q"}, {"amount": "2999999"}, {"amount": "50000001"}, {"months": "11"}, {"months": "37"}, {"amount": ""}):
            assert (await calc(**{"key": "pensiya", "amount": "10000000", "months": "12", **bad}))[0] == 400, bad
        old, new = [(await calc(key="garov", amount="10000000", months="12", year=str(y)))[1] for y in (now - 6, now - 5)]
        assert old["ann"][1][3] != new["ann"][1][3]                                          # yangi avto — boshqa foiz
        assert (await calc(key="garov", amount="10000000", months="12"))[0] == 400
    w.run(go)


def test_free_quota(w):
    async def go(c):
        h, body = await w.enter(c, USER), {"amount": "10000000", "months": "12", "rate": "20"}
        assert (await c.post("/web/api/free", headers=h, json={**body, "rate": "0"})).status == 400 and w.left == 1      # xato: sarflanmadi
        assert (await c.post("/web/api/free", headers=h, json=body)).status == 200 and w.left == 0
        r = await c.post("/web/api/free", headers=h, json=body)
        assert r.status == 400 and "tugadi" in (await r.json())["error"]
    w.run(go)


def test_other_site_cannot_post(w):
    async def go(c):
        h = await w.enter(c, USER)
        r = await c.post("/web/api/free", headers={**h, "Content-Type": "text/plain"}, data=json.dumps({"amount": "10000000", "months": "12", "rate": "20"}))
        assert r.status == 415 and w.left == 1
        for raw in ("[]", "buzuq"):
            assert (await c.post("/web/api/free", headers={**h, "Content-Type": "application/json"}, data=raw)).status == 400
    w.run(go)


def test_branches_private_fields(w):
    async def go(c):
        for uid, full in ((USER, False), (STAFF, False), (HEAD, True)):
            text = await (await c.get("/web/api/branches", headers=await w.enter(c, uid))).text()
            assert ("Maxfiy" in text) is full and ("90 111 22 33" in text) is full
            assert "javascript:" not in text
        rows = json.loads(text)["rows"]
        assert rows[0]["lat"] == 40.02 and "lat" not in rows[1]
        for ext in ("js", "css"):
            assert (await c.get(f"/web/leaflet.{ext}")).status == 200
        assert (await c.get("/web/logo.png")).content_type == "image/png"
    w.run(go)


def test_db_down(w, monkeypatch):
    async def go(c):
        h = await w.enter(c, USER)

        async def fail(*a, **k):
            raise DBError("sir: ulanish")
        monkeypatch.setattr(cabinet.db, "select", fail)
        r = await c.get("/web/api/vacancies", headers=h)
        assert r.status == 503 and "sir" not in await r.text()
    w.run(go)


# ── Bot buyruqlari ────────────────────────────────────────────────────────
def buttons(kb):
    return [b.web_app.url if b.web_app else b.url for row in kb.inline_keyboard for b in row]


def test_command_by_role(w, monkeypatch):
    monkeypatch.setattr(panel, "public_url", lambda: "https://x.uz")
    monkeypatch.setattr(hpanel, "is_head_admin", lambda u: u == HEAD)
    sent = []

    async def answer(text, **kw):
        sent.append(buttons(kw["reply_markup"]))
    for uid in (USER, STAFF, HEAD):
        asyncio.run(hpanel.cmd_web(NS(from_user=NS(id=uid), answer=answer)))
    assert [len(s) for s in sent] == [1, 1, 1]
    assert [s[0].split("?")[0] for s in sent] == ["https://x.uz/web", "https://x.uz/web", "https://x.uz/panel"]
    assert [cabinet._decode(s[0].split("t=")[1])["u"] for s in sent] == [USER, STAFF, HEAD]


def test_panel_buttons_have_own_links(w, monkeypatch):
    monkeypatch.setattr(panel, "public_url", lambda: "https://x.uz")
    got = []

    class Bot:
        async def send_message(self, chat, text, **kw):
            got.extend(buttons(kw["reply_markup"]))

    async def go(c):
        await hpanel.send_link(Bot(), HEAD)
        assert len(set(got)) == 2
        for url in got:
            assert (await c.get(url.removeprefix("https://x.uz"))).status == 200
    w.run(go)


def test_not_in_any_menu():
    names = {c.command for v in vars(commands).values() if isinstance(v, list) for c in v if hasattr(c, "command")}
    assert "panel" in names and "web" not in names


# ── Kurs keshi ────────────────────────────────────────────────────────────
def test_rates_cached_together(monkeypatch):
    monkeypatch.setattr(valyuta, "_banks", {"slot": valyuta._slot(datetime.now(valyuta.TZ)), "rows": [("Bank", 1, 2)]})
    assert asyncio.run(valyuta.load_banks()) == [("Bank", 1, 2)]


# ── Kelgan-ketganlar ──────────────────────────────────────────────────────
TZ5 = timezone(timedelta(hours=5))


def setup_members(monkeypatch, links, people, refs=()):
    asked = []

    async def select_all(table, **kw):
        asked.append((table, kw))
        if table == "bot_user_bots":
            key = "left_at" if "left_at" in kw["and"] else "first_seen"
            lo, hi = datetime(2026, 12, 27, tzinfo=TZ5), datetime(2026, 12, 28, tzinfo=TZ5)
            return [r for r in links if r.get(key) and lo <= datetime.fromisoformat(r[key]) < hi
                    and (key == "first_seen" or r["status"] == "Bloklagan")]
        if table == "bot_users":
            ids = kw["id"][4:-1].split(",")
            return [p for p in people if str(p["id"]) in ids]
        return list(refs)

    async def staff():
        return {STAFF}
    monkeypatch.setattr(members.db, "select_all", select_all)
    monkeypatch.setattr(members, "staff_ids", staff)
    return asked


def test_day_text(monkeypatch):
    links = [{"user_id": 50, "bot": "a_bot", "status": "Faol", "first_seen": "2026-12-26T19:05:00+00:00"},          # 27-dek 00:05 Toshkent
             {"user_id": 50, "bot": "b_bot", "status": "Faol", "first_seen": "2026-12-27T10:00:00+00:00"},
             {"user_id": 60, "bot": "a_bot", "status": "Faol", "first_seen": "2026-12-27T19:05:00+00:00"},          # ertangi kun
             {"user_id": 7, "bot": "a_bot", "status": "Bloklagan", "first_seen": "2026-05-01T10:00:00+00:00", "left_at": "2026-12-27T09:30:00+00:00"},
             {"user_id": 80, "bot": "a_bot", "status": "Faol", "first_seen": "2026-05-01T10:00:00+00:00", "left_at": "2026-12-27T09:30:00+00:00"}]
    people = [{"id": 50, "first_name": "Aziz <b>", "last_name": "Karimov", "username": "aziz", "phone": "+998901", "created_at": "2026-12-26T19:05:00+00:00"},
              {"id": 7, "first_name": "Dilnoza", "phone": None, "created_at": "2026-05-01T10:00:00+00:00"},
              {"id": 9, "first_name": "Taklifchi"}]
    asked = setup_members(monkeypatch, links, people, [{"invited_id": 50, "inviter_id": 9}])
    text = asyncio.run(members.day_text(date(2026, 12, 27)))
    assert "Qo'shildi: 1 ta" in text and "Chiqib ketdi: 1 ta" in text                       # ikki botda ham bitta odam; qaytgani sanalmaydi
    assert '<a href="tg://user?id=50">Aziz &lt;b&gt; Karimov</a> · @aziz' in text and "+998901" in text
    assert "00:05 · @a_bot" in text and "15:00 · @b_bot" in text
    assert '<a href="tg://user?id=9">Taklifchi</a>' in text
    assert "14:30 · @a_bot" in text and "raqami kiritilmagan" in text and "xodim" in text and "01.05.2026 15:00" in text
    assert "2026-12-27T00:00:00+05:00" in asked[0][1]["and"] and "2026-12-28T00:00:00+05:00" in asked[0][1]["and"]


def test_empty_day(monkeypatch):
    setup_members(monkeypatch, [], [])
    text = asyncio.run(members.day_text(date(2026, 12, 27)))
    assert "Qo'shildi: 0 ta" in text and "Chiqib ketdi: 0 ta" in text


@pytest.mark.parametrize("status, want", [("kicked", "Bloklagan"), ("member", "Faol")])
def test_left_and_back(monkeypatch, status, want):
    got = []

    async def update(table, values, **kw):
        got.append((table, values, kw))
    monkeypatch.setattr(users.db, "update", update)
    monkeypatch.setattr(users.runtime, "bot_username", "a_bot")
    asyncio.run(members.on_private_status(NS(chat=NS(id=50), new_chat_member=NS(status=status))))
    (table, values, kw), = got
    assert table == "bot_user_bots" and values["status"] == want and bool(values["left_at"]) is (status == "kicked")
    assert kw == {"bot": "eq.a_bot", "user_id": "in.(50)"}


@pytest.mark.parametrize("on", [True, False])
def test_daily_only_to_head_admin(monkeypatch, on):
    sent = []

    async def kv(*a):
        return on

    async def text(day):
        assert day == datetime.now(members.TZ).date() - timedelta(days=1)
        return "matn"

    class Bot:
        async def send_message(self, chat, t, **kw):
            sent.append(chat)
    monkeypatch.setattr(members, "kv_get", kv)
    monkeypatch.setattr(members, "day_text", text)
    monkeypatch.setattr(members, "settings", NS(admin_id=HEAD))
    asyncio.run(members.daily_members(Bot()))
    assert sent == ([HEAD] if on else [])
