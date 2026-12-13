"""Baza zaxirasi: to'liqlik, tiklash tartibi, haftalik yuborish, hajm ogohlantirishi (tarmoqsiz)."""
import asyncio
import io
import json
import os
import re
import sys
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(BOSS_ID="", SUPABASE_SERVICE_KEY="")

from core import backup, cert  # noqa: E402
from handlers import download  # noqa: E402

ADMIN = 1
TABLES = [
    {"name": "ad_counts", "cols": ["staff_id", "day", "count"], "pk": ["staff_id", "day"], "serial": None, "refs": ["staff"]},
    {"name": "contest_certs", "cols": ["id", "name", "image"], "pk": ["id"], "serial": None, "refs": ["staff", "contest_rounds"]},
    {"name": "contest_rounds", "cols": ["id", "week"], "pk": ["id"], "serial": "id", "refs": []},
    {"name": "staff", "cols": ["id", "first_name"], "pk": ["id"], "serial": None, "refs": []},
    {"name": "users", "cols": ["id"], "pk": ["id"], "serial": None, "refs": []}]
ROWS = {"staff": [{"id": 5, "first_name": "G'ayrat $d$ \"x\" $"}], "ad_counts": [{"staff_id": 5, "day": "2026-12-12", "count": 3}],
        "contest_rounds": [{"id": 7, "week": "2027-01-08"}], "contest_certs": [{"id": "u", "name": "G'ayrat"}], "users": []}


class Bot:
    def __init__(self, broken=False):
        self.docs, self.texts, self.broken = [], [], broken

    async def send_document(self, chat, doc, caption):
        if self.broken:
            raise RuntimeError("fayl <katta>")
        self.docs.append((chat, doc.data, caption))

    async def send_message(self, chat, text, **_):
        self.texts.append((chat, text))


@pytest.fixture
def w(monkeypatch):
    state = NS(size=13_522_611, kv={}, asked={})

    async def rpc(fn, args=None):
        return {"size": state.size, "tables": TABLES}

    async def select_all(table, select, order):
        state.asked[table] = select
        return ROWS[table]

    async def kv_get(k, d=None):
        return state.kv.get(k, d)

    async def kv_set(k, v):
        state.kv[k] = v
    monkeypatch.setattr(backup.db, "rpc", rpc)
    monkeypatch.setattr(backup.db, "select_all", select_all)
    monkeypatch.setattr(download, "kv_get", kv_get)
    monkeypatch.setattr(download, "kv_set", kv_set)
    monkeypatch.setattr(download, "settings", replace(download.settings, admin_id=ADMIN))
    return state


def test_zip_is_complete_and_restorable(w):
    data, info = asyncio.run(backup.make())
    z = zipfile.ZipFile(io.BytesIO(data))
    assert set(z.namelist()) == {"OQING.txt", "1_bot_schema.sql", "2_kassa_schema.sql", "3_malumotlar.sql"}
    sql = z.read("3_malumotlar.sql").decode()
    at = [sql.index(f"-- {t}:") for t in ("staff", "contest_rounds", "ad_counts", "contest_certs")]
    assert max(at[:2]) < min(at[2:]) and "-- users" not in sql                        # tayanch jadvallar oldin
    assert sql.startswith("begin;") and sql.rstrip().endswith("commit;") and "setval" in sql
    assert "image" not in w.asked["contest_certs"] and '"image": "\\\\x"' in sql       # rasm nusxaga kirmaydi
    m = re.search(r"\$d+\$(\[\{\"id\": 5.*?\]) *(\$d+\$)", sql, re.S)
    assert json.loads(m.group(1)) == ROWS["staff"] and m.group(2) not in m.group(1)     # matndagi $d$ buzmaydi
    assert info["rows"] == {"staff": 1, "ad_counts": 1, "contest_rounds": 1, "contest_certs": 1}


def test_weekly_only_to_head_admin(w):
    async def go():
        bot = Bot()
        await download.weekly_backup(bot)
        assert [d[0] for d in bot.docs] == [ADMIN] and "12,9 / 500 MB (2%)" in bot.docs[0][2] and not bot.texts
        await download.weekly_backup(bot)
        assert len(bot.docs) == 1                                                       # shu hafta qayta yuborilmaydi
        w.kv["backup_last"] = (datetime.now(download.TZ).date() - timedelta(days=7)).isoformat()
        w.size = 410 * 1024 * 1024
        await download.weekly_backup(bot)
        assert len(bot.docs) == 2 and "to'lib boryapti" in bot.texts[0][1]

        w.kv.clear()
        bad = Bot(broken=True)
        await download.weekly_backup(bad)
        assert "&lt;katta&gt;" in bad.texts[0][1] and "backup_last" not in w.kv         # ertaga yana urinadi
    asyncio.run(go())


def test_button_is_head_admin_only(w, monkeypatch):
    monkeypatch.setattr(download, "is_head_admin", lambda uid: uid == ADMIN)
    said = []

    async def answer(text, **_):
        said.append(text)

    async def go():
        bot = Bot()
        await download.cb_download(NS(data="dl_backup", from_user=NS(id=2), answer=answer), bot)
        assert not bot.docs and "Faqat bosh admin" in said[0]
        await download.cb_download(NS(data="dl_backup", from_user=NS(id=ADMIN), answer=answer, message=None), bot)
        assert [d[0] for d in bot.docs] == [ADMIN]

        def has(kb):
            return any(b.callback_data == "dl_backup" for r in kb.inline_keyboard for b in r)
        assert has(await download.menu_kb(ADMIN)) and not has(await download.menu_kb(2))
    asyncio.run(go())


def test_restored_certificate_is_redrawn(monkeypatch):
    saved = []

    async def update(table, values, **f):
        saved.append((table, values, f))
    monkeypatch.setattr(cert.db, "update", update)
    c = {"id": "0f3b1c52-7a1e-4c7e-9d54-2b8a61f0c9aa", "name": "Aziz", "period": "01.01 – 08.01.2027", "direction": 1, "image": "\\x"}
    body = asyncio.run(cert.picture(c, "https://misol.uz", False))
    assert body[:2] == b"\xff\xd8" and saved[0][1]["image"] == "\\x" + body.hex() and saved[0][2] == {"id": f"eq.{c['id']}"}
    assert asyncio.run(cert.picture({**c, "image": "\\xffd8"}, "", False)) == b"\xff\xd8" and len(saved) == 1
