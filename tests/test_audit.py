"""Dekabr tekshiruvida tuzatilgan 7 band uchun sinovlar (tashqi tarmoqsiz)."""
import asyncio
import datetime as dt
import os
import socket
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from aiohttp import web
from yarl import URL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.update(BOSS_ID="", SUPABASE_SERVICE_KEY="")      # haqiqiy .env testlarga aralashmasin

import keep_alive  # noqa: E402
from core import backup, geo  # noqa: E402
from core.config import TZ  # noqa: E402
from handlers import download, reklama, scoring, valyuta  # noqa: E402


# ── 1. Valyuta ────────────────────────────────────────────────────────────
def test_rates_refresh_after_nine():
    def slot(*a):
        return valyuta._slot(dt.datetime(2026, 12, *a, tzinfo=TZ))
    assert slot(14, 7, 0) == slot(14, 8, 59) != slot(14, 9, 0) == slot(14, 23, 59) != slot(15, 0, 1)
    utc = dt.datetime(2026, 12, 14, 20, 0, tzinfo=dt.timezone.utc)                  # Toshkentda 15-dekabr 01:00
    assert valyuta._slot(utc.astimezone(TZ)) == (dt.date(2026, 12, 15), False)


# ── 2. Skoring: eski tugma ────────────────────────────────────────────────
@pytest.mark.parametrize("staff", [True, False])
def test_old_scoring_button(monkeypatch, staff):
    log = []

    def rec(name):
        async def f(*a, **k):
            log.append(name)
        return f

    async def is_staff(uid):
        return staff
    monkeypatch.setattr(scoring, "is_staff", is_staff)
    msg = SimpleNamespace(edit_reply_markup=rec("edit"), answer=rec("menu"))
    call = SimpleNamespace(from_user=SimpleNamespace(id=5), answer=rec("alert"), message=msg)
    asyncio.run(scoring.cb_restart(call, SimpleNamespace(clear=rec("clear"), set_state=rec("state"))))
    assert ("menu" in log and "state" in log) if staff else log == ["alert"]


# ── 3. Yangi xodim haqida xabar ───────────────────────────────────────────
@pytest.mark.parametrize("existed,revive,changed,title", [
    (False, False, True, "yangi odam"),       # guruhga birinchi marta yozdi
    (False, False, False, None),              # ikkinchi bot ulgurib yozib bo'lgan
    (True, True, True, "qaytdi"),             # chiqib ketgan xodim qaytib keldi
    (True, True, False, None),                # xodim allaqachon faol
    (True, False, False, None)])
def test_new_staff_notice(monkeypatch, existed, revive, changed, title):
    sent = []

    async def select(*a, **k):
        return [{"id": 7}] if existed else []

    async def write(*a, returning=False, **k):
        assert returning
        return [{"id": 7}] if changed else []

    async def ids(force=False):
        return frozenset()

    async def send(chat, text):
        sent.append((chat, text))
    monkeypatch.setattr(reklama, "settings", replace(reklama.settings, admin_id=1))
    monkeypatch.setattr(reklama, "_known", set())
    monkeypatch.setattr(reklama, "staff_ids", ids)
    for name, fn in (("select", select), ("upsert", write), ("update", write)):
        monkeypatch.setattr(reklama.db, name, fn)
    user = SimpleNamespace(id=7, is_bot=False, username="ali", full_name="Ali <b>")
    new = asyncio.run(reklama.register(user, revive=revive, bot=SimpleNamespace(send_message=send)))
    assert new is not existed
    assert [c for c, _ in sent] == ([1] if title else [])
    if title:
        assert title in sent[0][1] and "Ali &lt;b&gt;" in sent[0][1] and "@ali" in sent[0][1]


# ── 4. Excel va zaxira botni to'xtatmaydi ─────────────────────────────────
def test_heavy_files_built_in_thread(monkeypatch):
    where = {}

    def spy(name, result):
        def f(*a):
            where[name] = threading.current_thread() is threading.main_thread()
            return result
        return f

    async def sheet():
        return ["A"], [[1]]

    async def info(fn):
        return {"size": 1, "tables": []}
    monkeypatch.setattr(download, "to_xlsx", spy("xlsx", b"x"))
    monkeypatch.setattr(download, "SHEETS", {"t": ("📄 Test", sheet)})
    monkeypatch.setattr(backup, "pack", spy("zip", b"z"))
    monkeypatch.setattr(backup.db, "rpc", info)
    assert asyncio.run(download.build(["t"])) == b"x"
    assert asyncio.run(backup.make()) == (b"z", {"size": 1, "rows": {}})
    assert where == {"xlsx": False, "zip": False}


# ── 5. Xarita havolasi ────────────────────────────────────────────────────
@pytest.mark.parametrize("url,ok", [
    ("https://maps.app.goo.gl/abc", True), ("https://www.google.com/maps/place/x", True), ("https://maps.google.com/?cid=1", True),
    ("http://127.0.0.1:8000/panel", False), ("http://169.254.169.254/latest", False), ("https://google.com.evil.uz/maps", False),
    ("https://evilgoogle.com/", False), ("https://google.com@evil.uz/", False), ("https://www.google.com:8443/", False),
    ("ftp://google.com/", False)])
def test_only_google_maps(url, ok):
    assert geo.is_map_url(URL(url)) is ok


def test_redirect_checked(monkeypatch):
    """Google havolasi ichki manzilga yo'naltirsa, u ochilmaydi; koordinatali manzilga yo'naltirsa — topiladi."""
    asked, target = [], {}

    class Reply:
        status, charset = 302, "utf-8"

        def __init__(self):
            self.headers = {"Location": target["to"]}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    class Session(Reply):
        def __init__(self, **k):
            pass

        def get(self, url, **k):
            assert k["allow_redirects"] is False
            asked.append(url.host)
            return Reply()
    monkeypatch.setattr(geo.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(geo, "_cache", {})
    target["to"] = "http://127.0.0.1:8000/secret"
    assert asyncio.run(geo.resolve_coords("https://maps.app.goo.gl/a")) is None
    target["to"] = "https://www.google.com/maps/place/x/@40.02,67.58,17z"
    assert asyncio.run(geo.resolve_coords("https://maps.app.goo.gl/b")) == (40.02, 67.58)
    target["to"] = "https://maps.app.goo.gl/loop"
    assert asyncio.run(geo.resolve_coords("https://maps.app.goo.gl/c")) is None      # cheksiz aylanmaydi
    assert set(asked) == {"maps.app.goo.gl"} and len(asked) == 2 + geo._MAX_HOPS
    assert asyncio.run(geo.resolve_coords("http://127.0.0.1/x")) is None and len(asked) == 2 + geo._MAX_HOPS


# ── 6. Web server kuzatuvi ────────────────────────────────────────────────
def test_web_server_restarts_and_tells(monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setattr(keep_alive, "CHECK_EVERY", 0.05)
    monkeypatch.setattr(keep_alive, "RETRY_AFTER", 0.05)
    monkeypatch.setattr(keep_alive, "PING_AGAIN", 0.01)
    real, runners, texts = keep_alive.start_server, [], []

    async def start():
        if len(runners) == 1 and not texts[1:]:
            runners.append(None)
            raise OSError("port band")                       # birinchi qayta urinish ham muvaffaqiyatsiz
        out = await real()
        runners.append(out[0])
        return out

    async def notify(text):
        texts.append(text)
        raise RuntimeError("Telegram ishlamayapti")          # xabar ketmasa ham kuzatuv to'xtamaydi

    async def run():
        task = keep_alive.keep_alive(notify)

        async def until(cond):
            for _ in range(200):
                if cond():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(texts)
        await until(lambda: runners)
        assert await keep_alive.alive(port) and texts == []
        await runners[0].cleanup()                           # server "o'ldi"
        await until(lambda: len(texts) == 2)
        assert await keep_alive.alive(port) is True
        task.cancel()
        await runners[-1].cleanup()
    monkeypatch.setattr(keep_alive, "start_server", start)
    asyncio.run(run())
    assert "ishdan chiqdi" in texts[0] and "qayta ishga tushdi" in texts[1]
    assert isinstance(runners[0], web.AppRunner)
