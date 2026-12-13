"""Haftalik tanlov: haqiqiy update'lar Dispatcher orqali o'tadi, tarmoq va baza o'rnida soxtalari."""
import asyncio
import itertools
import os
import sys
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.types import Chat, Message, Update

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(BOSS_ID="", SUPABASE_SERVICE_KEY="")      # haqiqiy .env testlarga aralashmasin

from core import runtime  # noqa: E402
from core.db import DBError  # noqa: E402
from handlers import reklama, tanlov  # noqa: E402

ADMIN, BOSS, AZIZ, BOBUR, VALI, STRANGER = 1, 900, 2, 3, 4, 77
CHAT = -1001234567890
PEOPLE = {ADMIN: "Admin", BOSS: "Boshliq", AZIZ: "Aziz", BOBUR: "Bobur", VALI: "Vali"}
dp = Dispatcher()
dp.include_router(tanlov.router)


class FakeDB:
    """PostgREST'ning tanlov ishlatadigan qismi: filtrlar, noyoblik, ball qulfi."""
    KEYS = {"contest_rounds": [("week", "test")], "contest_extensions": [("round_id", "staff_id")],
            "contest_certs": [("round_id", "staff_id", "direction")],
            "contest_entries": [("round_id", "staff_id"), ("file_uid",)]}
    NAMES = {("round_id", "staff_id"): "contest_one_per_week", ("file_uid",): "contest_file_once"}
    DEFAULTS = {"contest_rounds": dict(status="qabul", overdue=False, remind_key=None, nudge_key=None, ads=None, prize_1=None,
                                       prize_2=None, boss_at=None, admin_at=None),
                "contest_entries": dict(group_msg=None, score=None, scored_at=None), "contest_certs": dict(sent_at=None)}

    def __init__(self):
        self.ids = itertools.count(1)
        self.t = {k: [] for k in self.KEYS}
        self.t["tg_groups"] = []
        self.t["staff"] = [{"id": k, "first_name": v, "last_name": "", "status": "Faol"} for k, v in PEOPLE.items()]

    @staticmethod
    def match(row, filters):
        for k, cond in filters.items():
            op, _, v = cond.partition(".")
            x = row.get(k)
            sx = str(x).lower() if isinstance(x, bool) else "null" if x is None else str(x)
            if not {"eq": sx == v, "neq": sx != v, "is": sx == v, "lt": sx < v,
                    "in": sx in v.strip("()").split(",")}[op]:
                return False
        return True

    async def select(self, table, select="*", order=None, limit=None, **f):
        rows = [dict(r) for r in self.t[table] if self.match(r, f)]
        return sorted(rows, key=lambda r: r[order.split(".")[0]]) if order else rows

    async def insert(self, table, row, returning=False):
        for key in self.KEYS[table]:
            if any(all(r[k] == row[k] for k in key) for r in self.t[table]):
                raise DBError(f'409: 23505 "{self.NAMES.get(key)}"')
        new = {"id": next(self.ids), **self.DEFAULTS.get(table, {}), "created_at": tanlov.now().isoformat(), **row}
        self.t[table].append(new)
        return [dict(new)]

    async def upsert(self, table, rows, on_conflict, ignore=False, **_):
        for row in rows if isinstance(rows, list) else [rows]:
            old = next((r for r in self.t[table] if all(r[k] == row[k] for k in on_conflict.split(","))), None)
            if not old:
                await self.insert(table, row)
            elif not ignore:
                old.update(row)

    async def update(self, table, values, returning=False, **f):
        hit = [r for r in self.t[table] if self.match(r, f)]
        for r in hit:
            assert not (values.get("score") and r.get("score")), "ball o'zgartirildi!"
            r.update(values)
        return [dict(r) for r in hit]

    async def delete(self, table, **f):
        self.t[table] = [r for r in self.t[table] if not self.match(r, f)]


class Session(BaseSession):
    """Telegram o'rnida: yuborilgan hamma so'rovlarni yozib boradi."""
    def __init__(self):
        super().__init__()
        self.log, self.ids, self.blocked, self.members = [], itertools.count(5000), set(), 3

    async def close(self): ...

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name, chat = type(method).__name__, getattr(method, "chat_id", None)
        if chat in self.blocked:
            raise RuntimeError("bot was blocked")
        self.log.append((name, method))
        if name == "GetChatMemberCount":
            return self.members
        if name.startswith("Send") and name != "SendChatAction":
            return Message(message_id=next(self.ids), date=datetime.now(), chat=Chat(id=chat, type="private")).as_(bot)
        return True


class World:
    def __init__(self, mp):
        self.db, self.session, self.ids = FakeDB(), Session(), itertools.count(100)
        self.bot = Bot("1:x", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        self.cfg = {"mode": tanlov.ON, "chat": CHAT, "bot": "testbot"}
        self.at = datetime(2027, 1, 4, 12, 0, tzinfo=tanlov.TZ)          # dushanba
        self.shots = {ADMIN: 5, AZIZ: 9, BOBUR: 9, VALI: 0}
        self.ad_range = None
        conf = replace(tanlov.settings, kassa_boss_id=BOSS, admin_id=ADMIN, group_id=-5)
        for mod in (tanlov, reklama, sys.modules["core.auth"]):
            mp.setattr(mod, "settings", conf)
        mp.setattr(runtime, "bot_username", "testbot")
        mp.setattr(tanlov, "db", self.db)
        mp.setattr(tanlov, "now", lambda: self.at)

        async def get_cfg(_key):
            return dict(self.cfg)

        async def set_cfg(_key, v):
            self.cfg = v

        async def ids():
            return frozenset(PEOPLE)

        async def active():
            return await self.db.select("staff")

        async def totals(a, b):
            self.ad_range = (a, b)
            return [{"id": k, "name": PEOPLE[k], "total": v} for k, v in self.shots.items()]

        async def text(key):
            return {"tanlov_1": "60000", "tanlov_2": "40000"}.get(key, "SHARTLAR")
        for k, v in {"kv_get": get_cfg, "kv_set": set_cfg, "staff_ids": ids, "active_staff": active, "totals": totals}.items():
            mp.setattr(tanlov, k, v)
        mp.setattr(tanlov.content, "get", text)
        mp.setenv("PUBLIC_URL", "https://misol.uz")

        async def menu(_bot):
            pass
        mp.setattr("handlers.commands.set_bot_commands", menu)

    def go(self, day, hour, minute=0):
        self.at = datetime(2027, 1, day, hour, minute, tzinfo=tanlov.TZ)

    async def feed(self, **payload):
        self.session.log.clear()
        await dp.feed_update(self.bot, Update.model_validate({"update_id": next(self.ids), **payload}, context={"bot": self.bot}))
        return self.session.log

    def msg(self, uid, text=None, **extra):
        m = {"message_id": next(self.ids), "date": int(self.at.timestamp()), "chat": {"id": uid, "type": "private"},
             "from": {"id": uid, "is_bot": False, "first_name": PEOPLE.get(uid, "Begona")}, **extra}
        if text:
            m["text"] = text
        return m

    async def say(self, uid, text=None, **extra):
        return await self.feed(message=self.msg(uid, text, **extra))

    async def press(self, uid, data, reply=None):
        m = self.msg(uid, "tugma")
        m["from"] = {"id": 1, "is_bot": True, "first_name": "bot"}
        if reply:
            m["reply_to_message"] = reply
        return await self.feed(callback_query={"id": "1", "chat_instance": "1", "data": data, "message": m,
                                               "from": {"id": uid, "is_bot": False, "first_name": PEOPLE.get(uid, "Begona")}})

    async def submit(self, uid, file="f", kind="photo"):
        await self.say(uid, "/tanlov")
        body = {"file_id": f"{file}{uid}", "file_unique_id": f"u{file}{uid}", "width": 1, "height": 1}
        media = {"photo": [body]} if kind == "photo" else {"video": {**body, "duration": 5}}
        log = await self.say(uid, **media)
        assert log and log[-1][1].reply_markup.inline_keyboard[0][0].callback_data == "tn:send", "tasdiq so'ralmadi"
        return list(await self.press(uid, "tn:send", reply=self.msg(uid, **media)))

    async def tick(self, *at):
        if at:
            self.go(*at)
        self.session.log.clear()
        await tanlov.tick(self.bot)
        return list(self.session.log)

    async def score(self, e, n, uid=BOSS):
        return list(await self.press(uid, f"tn:S:{e}:{n}"))

    def entry(self, uid):
        return next(r["id"] for r in self.db.t["contest_entries"] if r["staff_id"] == uid)

    def round(self, i=0):
        return self.db.t["contest_rounds"][i]


def to(log, chat):
    """Shu chatga borgan matnlar."""
    return "\n---\n".join((getattr(m, "text", None) or getattr(m, "caption", None) or "")
                          for n, m in log if n.startswith("Send") and m.chat_id == chat)


def alert(log):
    return next(m.text or "" for n, m in log if n == "AnswerCallbackQuery")


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


def run(coro):
    return asyncio.run(coro)


def test_weeks():
    f = lambda *a: tanlov.next_friday(datetime(2027, 1, *a, tzinfo=tanlov.TZ)).day  # noqa: E731
    assert [f(4, 12), f(8, 7, 59), f(8, 8), f(9, 10), f(10, 23)] == [8, 8, 15, 15, 15]


def test_off_is_silent(w):
    async def go():
        w.cfg["mode"] = tanlov.OFF
        assert not await w.say(AZIZ, "/tanlov") and not await w.say(BOSS, "/tanlov") and not await w.tick()
        assert not w.db.t["contest_rounds"]
        w.cfg["mode"] = tanlov.ON
        assert not await w.say(STRANGER, "/tanlov")           # xodim bo'lmagan odam hech narsa ko'rmaydi
        assert "hakamsiz" in to(await w.say(BOSS, "/tanlov"), BOSS)
        w.cfg["bot"] = "boshqabot"
        assert "@boshqabot" in to(await w.say(AZIZ, "/tanlov"), AZIZ) and not await w.tick()
    run(go())


def test_full_week(w):
    async def go():
        log = await w.submit(AZIZ, kind="video")
        assert "Aziz" in to(log, CHAT) and "Aziz" in to(log, BOSS) and "qabul qilindi" in str(log)
        assert "yuborgansiz" in to(await w.say(AZIZ, "/tonlov"), AZIZ)          # haftasiga bitta
        await w.submit(BOBUR)
        await w.submit(ADMIN)
        e = {u: w.entry(u) for u in (AZIZ, BOBUR, ADMIN)}

        # Faqat boshliq baholaydi, ball o'zgarmaydi
        assert "Faqat boshliq" in alert(await w.score(e[AZIZ], 9, ADMIN))
        assert "Ruxsat yo'q" in alert(await w.score(e[AZIZ], 9, AZIZ))
        assert "9 ball qo'yildi" in alert(await w.score(e[AZIZ], 9))
        assert "Allaqachon baholangan: 9" in alert(await w.score(e[AZIZ], 3))

        log = await w.tick(8, 8)                                                  # juma 08:00
        assert w.round()["status"] == "baholash"
        assert "Baholanmagan: <b>2 ta" in to(log, BOSS)
        assert "Yubormaganlar (1)" in to(log, ADMIN) and "Vali" in to(log, ADMIN)
        assert len(w.db.t["contest_rounds"]) == 2                                  # yangi hafta ochildi
        assert not await w.tick(8, 8, 5)

        await w.score(e[BOBUR], 9)
        log = await w.score(e[ADMIN], 4)
        assert "HAMMA ISHLAR BAHOLANDI" in to(log, BOSS) and "11.01 soat 09:30" in to(log, ADMIN)
        assert not to(log, AZIZ)                                                  # xodim hali bilmaydi
        assert not await w.tick(10, 18) and not await w.tick(11, 9, 25)

        log = await w.tick(11, 9, 30)                                             # dushanba 09:30
        assert w.round()["status"] == "natija"
        assert [d.day for d in w.ad_range] == [4, 10]                             # dushanba–yakshanba
        for uid in (AZIZ, BOBUR):
            assert "9/10 ball" in to(log, uid) and "Creator yo'nalishi g'olibi" in to(log, uid) and "9 ta" in to(log, uid)
        assert "so'm" not in to(log, AZIZ) and "Bobur" not in to(log, AZIZ)       # summa va boshqalar aytilmaydi
        assert "4/10 ball" in to(log, ADMIN)
        assert not to(log, VALI)
        assert "so'm" not in to(log, CHAT) and to(log, CHAT).count("🥇") == 2 and "🥉" in to(log, CHAT)
        assert to(log, BOSS).count("<b>50 000 so'm</b> (Creator 30 000 + Screenshot 20 000)") == 2
        assert "t.me/c/1234567890/" in to(log, CHAT)

        assert not await w.tick(11, 9, 35)
        for at in ((11, 12, 30), (11, 15, 30), (11, 17), (12, 9, 30)):            # har 3 soatda, ish vaqtida
            assert "hali taqdirlanmadi" in to(await w.tick(*at), BOSS)
            assert not await w.tick(at[0], at[1], (at + (0,))[2] + 5)
        assert not await w.tick(12, 20)

        r = w.round()["id"]
        await w.press(BOSS, f"tn:p:{r}")
        assert "Ikkita son" in to(await w.say(BOSS, "ko'p"), BOSS)
        log = list(await w.say(BOSS, "100000 0"))
        assert "50 000" in to(log, BOSS) and "Boshliq summani" in to(log, ADMIN)
        await w.press(ADMIN, f"tn:p:{r}")                                         # bosh admin ham o'zgartira oladi
        log = list(await w.say(ADMIN, "70000 10000"))
        assert "35 000" in to(log, ADMIN) and "Bosh admin summani" in to(log, BOSS) and not to(log, CHAT)
        assert "Ruxsat yo'q" in alert(await w.press(AZIZ, f"tn:p:{r}"))
        assert "siz uchun emas" in alert(await w.press(ADMIN, f"tn:a:{r}"))
        log = await w.press(BOSS, f"tn:a:{r}")
        assert "haqiqatan taqdirlandimi" in to(log, ADMIN)
        assert "o'tgan" in alert(await w.press(BOSS, f"tn:a:{r}"))
        assert "siz uchun emas" in alert(await w.press(BOSS, f"tn:c:{r}"))
        log = await w.tick(12, 12, 30)
        assert "taqdirlandimi" in to(log, ADMIN) and not to(log, BOSS)
        assert "tasdiqlamadi" in to(await w.press(ADMIN, f"tn:b:{r}"), BOSS)      # ortga qaytarish
        assert "hali taqdirlanmadi" in to(await w.tick(12, 15, 30), BOSS)
        await w.press(BOSS, f"tn:a:{r}")
        assert "yakunlandi" in to(await w.press(ADMIN, f"tn:c:{r}"), BOSS)
        assert w.round()["status"] == "yopiq" and not await w.tick(12, 17)
        assert (w.round()["prize_1"], w.round()["prize_2"]) == (70000, 10000)
    run(go())


def test_overdue_and_extension(w):
    async def go():
        await w.submit(AZIZ)
        await w.tick(8, 8)
        r = w.round()["id"]
        assert "Vali" in str(await w.press(ADMIN, f"tn:x:{r}"))
        assert not await w.press(BOSS, f"tn:x:{r}")                               # muddatni faqat bosh admin cho'zadi
        until = tanlov.until_options(w.at)
        assert [f"{t:%d %H}" for t in until] == ["08 18", "09 18", "10 20"]
        log = await w.press(ADMIN, f"tn:x:{r}:{VALI}:{int(until[2].timestamp())}")
        assert "10.01 soat 20:00" in to(log, VALI) and "Vali" in to(log, BOSS) and not to(log, BOBUR)

        await w.score(w.entry(AZIZ), 7)
        w.go(10, 19)
        await w.submit(VALI)                                                      # qo'shimcha muddatda — eski haftaga
        await w.submit(BOBUR)                                                     # qolganlar — yangi haftaga
        by = {x["staff_id"]: x["round_id"] for x in w.db.t["contest_entries"]}
        assert by[VALI] == r != by[BOBUR]
        assert "Eslatma" in to(await w.tick(11, 9), BOSS)
        assert not await w.tick(11, 9, 30)                                        # baholanmagan ish bor — natija yo'q
        log = await w.tick(11, 10)
        assert "muddati tugadi" in to(log, BOSS) and "Vali" in to(log, ADMIN) and "Aziz" not in to(log, ADMIN)
        assert not await w.tick(11, 10, 5)
        assert "muddati tugadi" in to(await w.tick(11, 12, 30), BOSS)
        w.go(11, 23)
        await w.score(w.entry(VALI), 8)
        assert w.round()["status"] == "baholash"                                  # kechasi xabar yuborilmaydi
        assert "g'olibisiz" in to(await w.tick(12, 8), VALI) and w.round()["status"] == "natija"
    run(go())


def test_submission_guards(w):
    async def go():
        await w.submit(AZIZ, file="x")
        same = w.msg(BOBUR, photo=[{"file_id": "a", "file_unique_id": f"ux{AZIZ}", "width": 1, "height": 1}])
        assert "avval yuborilgan" in alert(await w.press(BOBUR, "tn:send", reply=same))      # birovning fayli
        assert "Yuborib bo'lmadi" in alert(await w.press(STRANGER, "tn:send", reply=same))
        assert "Yuborib bo'lmadi" in alert(await w.press(BOSS, "tn:send", reply=same))
        await w.say(BOBUR, "/tanlov")
        assert "Rasm yoki video yuboring" in to(await w.say(BOBUR, "salom"), BOBUR)
        assert "Albom" in to(await w.say(BOBUR, media_group_id="9", photo=same["photo"]), BOBUR)
        # Guruh vaqtincha ishlamasa ham ish yo'qolmaydi
        w.session.blocked.add(CHAT)
        assert "guruhiga joylanmadi" in to(await w.submit(BOBUR), ADMIN)
        w.session.blocked.clear()
        w.go(8, 8)
        assert "Bobur" in to(await w.tick(), CHAT)
        assert all(x["group_msg"] for x in w.db.t["contest_entries"])
    run(go())


def test_empty_week_closes(w):
    async def go():
        w.shots = {}
        await w.tick()
        await w.tick(8, 8)
        assert "yopildi" in to(await w.tick(11, 9, 30), ADMIN) and w.round()["status"] == "yopiq"
    run(go())


def test_trial_mode_never_reaches_staff(w):
    """Sinov: hamma xabar bosh adminga; bosqichlar "⏩" bilan o'tadi; yoqilganda sinov yozuvlari o'chadi."""
    async def go():
        w.cfg["mode"] = tanlov.OFF
        await w.press(ADMIN, f"tn:m:{tanlov.TEST}")
        assert w.cfg["mode"] == tanlov.TEST and not await w.say(AZIZ, "/tanlov")
        seen = set()

        def check(log):
            seen.update(m.chat_id for n, m in log if n.startswith("Send"))
        check(await w.submit(ADMIN))
        check(await w.press(ADMIN, "tn:fast"))
        check(await w.score(w.entry(ADMIN), 10, ADMIN))
        log = list(await w.press(ADMIN, "tn:fast"))
        check(log)
        assert "Boshliqqa boradigan" in to(log, ADMIN) and "Xodimga boradigan" in to(log, ADMIN)
        r = w.round()["id"]
        check(await w.press(ADMIN, f"tn:a:{r}"))
        check(await w.press(ADMIN, f"tn:c:{r}"))
        assert w.round()["status"] == "yopiq" and seen == {ADMIN, CHAT}
        w.session.blocked.add(BOSS)
        assert "boshliqqa yoza olmayapti" in alert(await w.press(ADMIN, f"tn:m:{tanlov.ON}"))
        w.session.blocked.clear()
        await w.press(ADMIN, f"tn:m:{tanlov.ON}")
        assert [x["test"] for x in w.db.t["contest_rounds"]] == [False]
    run(go())


def test_views(w):
    async def go():
        await w.submit(AZIZ)
        await w.submit(BOBUR, kind="video")
        assert not await w.say(AZIZ, "/baholash")                                  # ballar xodimga ko'rinmaydi
        assert "Baholanmagan" in to(await w.say(BOSS, "/baholash"), BOSS)
        log = await w.press(BOSS, f"tn:v:{w.entry(AZIZ)}")
        keys = [b for n, m in log if n == "SendPhoto" for row in m.reply_markup.inline_keyboard for b in row]
        assert len([b for b in keys if (b.callback_data or "").startswith("tn:s:")]) == 10
        assert any(b.url for b in keys) and any(b.text == "1/2" for b in keys)
        log = await w.press(ADMIN, f"tn:v:{w.entry(BOBUR)}")                       # bosh admin ko'radi, baholamaydi
        assert any(n == "SendVideo" for n, _ in log) and "tn:s:" not in str(log)
        ask = await w.press(BOSS, f"tn:s:{w.entry(AZIZ)}:10")
        assert f"tn:S:{w.entry(AZIZ)}:10" in str(ask) and not w.db.t["contest_entries"][0]["score"]
        assert tanlov.until_options(w.at)[0] - w.at > timedelta(minutes=30)
    run(go())


def test_daily_nudge(w):
    """Yubormaganlarga har kuni 11:00 va 17:30; yuborganga va boshliqqa — yo'q."""
    async def go():
        log = await w.tick(4, 11)
        assert all("Yangi tanlov haftasi" in to(log, u) for u in (ADMIN, AZIZ, BOBUR, VALI)) and not to(log, BOSS)
        assert "Qanday qatnashiladi" in to(log, AZIZ) and "/tanlov" in to(log, AZIZ)
        assert not await w.tick(4, 11, 5)
        await w.submit(AZIZ)
        w.session.blocked.add(VALI)
        log = await w.tick(4, 17, 30)
        assert "hali ish yubormadingiz" in to(log, BOBUR) and "3 kun qoldi" in to(log, BOBUR) and not to(log, AZIZ)
        assert "SHARTLAR" in to(await w.press(BOBUR, "tn:join"), BOBUR)
        assert to(await w.tick(7, 17, 30), BOBUR).count("14 soat") == 1
        await w.tick(8, 8)
        log = await w.tick(8, 11)                                                 # yangi hafta: yana hammaga
        assert "15.01 soat 08:00" in to(log, AZIZ) and "yetib bormadi" in to(log, ADMIN) and "Vali" in to(log, ADMIN)
        assert to(await w.tick(9, 11), AZIZ) and to(await w.tick(10, 17, 30), AZIZ)        # shanba, yakshanba
    run(go())


def test_winners_history(w):
    async def go():
        assert "hafta yo'q" in to(await w.say(BOSS, "/goliblar"), BOSS)
        assert not await w.say(AZIZ, "/goliblar")
        for i in range(6):                                                        # olti hafta: g'olib navbat bilan
            monday = datetime(2027, 1, 4, 12, tzinfo=tanlov.TZ) + timedelta(days=7 * i)
            w.at = monday
            win, lose = (AZIZ, BOBUR) if i % 2 else (BOBUR, AZIZ)
            await w.submit(win, file=f"w{i}", kind="video")
            await w.submit(lose, file=f"l{i}")
            e = {x["staff_id"]: x["id"] for x in w.db.t["contest_entries"][-2:]}
            await w.score(e[win], 10)
            await w.score(e[lose], 5)
            w.at = monday + timedelta(days=4, hours=-4)
            await w.tick()
            w.at = monday + timedelta(days=7, hours=-2)
            await w.tick()
        for viewer in (BOSS, ADMIN):
            log = await w.say(viewer, "/goliblar")
            text = to(log, viewer)
            assert text.count("10 ball") == 5 and "5 ball" not in text and "05.02 – 12.02.2027" in text
            assert "9 ta</b> reklama" in text and "Aziz: <b>" in text and "t.me/c/" in text
        btn = [b for row in log[0][1].reply_markup.inline_keyboard for b in row]
        assert len([b for b in btn if b.callback_data.startswith("tn:v:")]) == 5
        assert any(n == "SendVideo" for n, _ in await w.press(BOSS, btn[0].callback_data))
        w.cfg["mode"] = tanlov.OFF                                                # o'chiq bo'lsa ham ko'rinadi
        log = await w.press(BOSS, "tn:h:1")
        assert "01.01 – 08.01.2027" in to(log, BOSS) and "Bobur" in to(log, BOSS)
        assert "Ruxsat yo'q" in alert(await w.press(AZIZ, "tn:h:0"))
        assert "Ruxsat yo'q" in alert(await w.score(1, 5))                         # baholash esa yopiq
    run(go())


def test_money_never_leaves_private_chats(w):
    """Butun hafta davomida summa faqat boshliq va bosh admin shaxsiy chatiga boradi."""
    async def go():
        leaks = []
        original = w.session.make_request

        async def spy(bot, method, timeout=None):
            text = f"{getattr(method, 'text', '')}{getattr(method, 'caption', '')}"
            if ("so'm" in text or "💰" in text) and getattr(method, "chat_id", None) not in (ADMIN, BOSS):
                leaks.append(method)
            return await original(bot, method, timeout)
        w.session.make_request = spy
        await w.tick(4, 11)
        for u in (AZIZ, BOBUR, VALI):
            await w.submit(u)
            await w.score(w.entry(u), 6)
        await w.tick(8, 8)
        await w.tick(11, 9, 30)
        r = w.round()["id"]
        await w.press(BOSS, f"tn:p:{r}")
        await w.say(BOSS, "5000 5000")
        await w.press(BOSS, f"tn:a:{r}")
        await w.press(ADMIN, f"tn:c:{r}")
        assert w.round()["status"] == "yopiq" and not leaks
    run(go())


def test_shares_and_zero_money(w):
    """Summa natijaga qarab bo'linadi; 0 bo'lsa — xabarlarda pul haqida umuman yozilmaydi."""
    rows = [{"id": 1, "staff_id": AZIZ, "name": "Aziz", "score": 9}, {"id": 2, "staff_id": BOBUR, "name": "Bobur", "score": 9},
            {"id": 3, "staff_id": VALI, "name": "Vali", "score": 5}]
    ad = [{"id": AZIZ, "name": "Aziz", "total": 9}]

    def split(p1, p2, rows=rows, ads=ad):
        return {x["name"]: x["sum"] for x in run(tanlov.shares({"prize_1": p1, "prize_2": p2, "ads": ads}, rows))}
    assert split(60000, 40000) == {"Aziz": 70000, "Bobur": 30000}
    assert split(60000, 0) == {"Aziz": 30000, "Bobur": 30000}
    assert split(0, 40000) == {"Aziz": 40000}
    assert split(60000, 40000, rows=[]) == {"Aziz": 40000}
    assert split(60000, 40000, ads=[]) == {"Aziz": 30000, "Bobur": 30000}
    assert split(0, 0) == {} and run(tanlov.prize_text({"prize_1": 0, "prize_2": 0, "ads": ad}, rows)) == ""

    async def go():
        await w.submit(AZIZ)
        await w.score(w.entry(AZIZ), 8)
        await w.tick(8, 8)
        await w.tick(11, 9, 30)
        r = w.round()["id"]
        await w.press(BOSS, f"tn:p:{r}")
        assert "ajratilmadi" in to(await w.say(BOSS, "0 0"), BOSS)
        texts = [to(await w.tick(11, 12, 30), BOSS), to(await w.press(BOSS, f"tn:a:{r}"), ADMIN),
                 to(await w.say(ADMIN, "/baholash"), ADMIN), to(await w.say(ADMIN, "/goliblar"), ADMIN)]
        for t in texts:
            assert "Aziz" in t and "so'm" not in t and "💰" not in t and "umma" not in t, t
    run(go())


def test_group_binding_is_safe(w):
    """/tanlov_guruh adashib yuborilsa: hech narsa o'zgarmaydi, guruhga hech narsa yozilmaydi, javob faqat bosh adminga."""
    good, wrong = -1007, -1008
    names = lambda log: [n for n, _ in log]  # noqa: E731

    async def cmd(chat, uid=ADMIN, kind="supergroup"):
        return list(await w.say(uid, "/tanlov_guruh", chat={"id": chat, "type": kind, "title": f"G{chat}"}))

    async def go():
        w.db.t["tg_groups"] = [{"chat_id": c, "bot": "testbot", "status": "Faol"} for c in (good, wrong, -5)]
        w.cfg = {"mode": tanlov.OFF, "chat": None, "bot": None}
        w.session.log.clear()
        await tanlov.sync_menu(w.bot)                                     # ulanmagan: faqat bosh adminga ko'rinadi
        shown = [m for n, m in w.session.log if n == "SetMyCommands"]
        assert {(m.scope.chat_id, m.scope.user_id) for m in shown} == {(good, ADMIN), (wrong, ADMIN)}

        assert not await cmd(good, uid=AZIZ) and not await cmd(good, uid=BOSS)
        w.session.members = 40
        log = await cmd(wrong)                                            # katta guruh: ogohlantiradi, hali ulamaydi
        assert "40 a'zo bor" in to(log, ADMIN) and not to(log, wrong) and "DeleteMessage" in names(log)
        assert not w.cfg["chat"]
        for chat, kind in ((-5, "supergroup"), (good, "group")):          # reklama guruhi / tarixi yopiq guruh
            log = await cmd(chat, kind=kind)
            assert "⚠️" in to(log, ADMIN) and "tn:g:" not in str(log)

        w.session.members = 3
        assert "Diqqat" not in to(await cmd(good), ADMIN)
        assert "Ruxsat" in str(await w.press(AZIZ, f"tn:g:{good}")) or not w.cfg["chat"]
        log = list(await w.press(ADMIN, f"tn:g:{good}"))
        assert w.cfg["chat"] == good and "tanlov guruhi bo'ldi" in to(log, good)
        assert {m.scope.chat_id for n, m in log if n == "DeleteMyCommands"} == {good, wrong} and "SetMyCommands" not in names(log)

        log = await cmd(wrong)                                            # ulangach adashib yuborildi
        assert "Hech narsa o'zgarmadi" in to(log, ADMIN) and not to(log, wrong)
        await w.press(ADMIN, f"tn:g:{wrong}")                             # eski tugma ham ishlamaydi
        assert w.cfg["chat"] == good

        log = list(await w.press(ADMIN, "tn:unlock"))                     # atayin almashtirish
        assert "SetMyCommands" in names(log) and w.cfg["chat"] == good
        await w.press(ADMIN, f"tn:g:{wrong}")
        assert w.cfg["chat"] == wrong and not w.cfg["unlock"]
    run(go())


def test_panel_data(w):
    async def go():
        for u in (AZIZ, BOBUR):
            await w.submit(u)
        await w.score(w.entry(AZIZ), 9)
        live = await tanlov.panel_data()
        assert not any(r["sum"] or r["win_1"] or r["win_2"] for r in live["weeks"][0]["rows"])     # natijagacha g'olib yo'q
        await w.tick(8, 8)
        await w.score(w.entry(BOBUR), 7)
        await w.tick(11, 9, 30)
        old_chat, w.cfg["chat"] = w.cfg["chat"], -1009                    # guruh almashsa ham havola eskisiga boradi
        w.shots = {}                                                      # xodim ketsa yoki son o'zgarsa ham natija saqlangan
        d = await tanlov.panel_data()
        week = d["weeks"][-1]
        by = {r["name"]: r for r in week["rows"]}
        a, b, v = by["Aziz"], by["Bobur"], by["Vali"]
        assert (a["score"], a["place"], a["shots"], a["shots_place"], a["win_1"], a["win_2"], a["sum"]) == (9, 1, 9, 1, True, True, 80000)
        assert (b["score"], b["place"], b["win_1"], b["win_2"], b["sum"]) == (7, 2, False, True, 20000)
        assert (v["entry"], v["place"], v["sum"]) == (None, None, 0)
        assert f"/c/{str(old_chat)[4:]}/" in a["url"]
        assert d["people"][0]["name"] == "Aziz" and d["people"][0]["sum"] == 80000
    run(go())


def test_certificates(w, monkeypatch):
    """Hafta yakunlangach: har g'oliblikka bitta sertifikat, bazada saqlanadi, summa va ball yozilmaydi, qayta yuborsa ko'paymaydi."""
    drawn = []
    real = tanlov.cert.render
    monkeypatch.setattr(tanlov.cert, "render", lambda *a: drawn.append(a) or real(*a))

    def photos(log):
        return [(m.chat_id, m.caption) for n, m in log if n == "SendPhoto"]

    async def go():
        await w.submit(AZIZ)
        await w.score(w.entry(AZIZ), 9)
        await w.tick(8, 8)
        await w.tick(11, 9, 30)
        r = w.round()["id"]
        await w.press(BOSS, f"tn:a:{r}")
        assert not w.db.t["contest_certs"]                                    # tasdiqqacha berilmaydi
        w.session.blocked = {BOBUR}
        log = list(await w.press(ADMIN, f"tn:c:{r}"))
        got = {(c["staff_id"], c["direction"]): c for c in w.db.t["contest_certs"]}
        assert set(got) == {(AZIZ, 1), (AZIZ, 2), (BOBUR, 2)} and len(drawn) == 3
        assert [c for c, _ in photos(log)].count(AZIZ) == 2 and [c for c, _ in photos(log)].count(CHAT) == 3
        assert {c["period"] for c in got.values()} == {"01.01 – 08.01.2027"}        # ikkala yo'nalishda bir xil sana
        assert got[AZIZ, 1]["image"].startswith("\\xffd8") and drawn[0][1] == f"https://misol.uz/certs/{got[AZIZ, 1]['id']}"
        assert not any("so'm" in t or "ball" in t for _, t in photos(log))
        assert "Yetib bormadi" in to(log, ADMIN) and "Bobur" in to(log, ADMIN).split("Yetib bormadi")[1]
        assert got[AZIZ, 1]["sent_at"] and not got[BOBUR, 2]["sent_at"]

        w.session.blocked = set()
        assert not await w.press(BOBUR, f"tn:e:{r}")                          # tugma faqat bosh adminga
        log = list(await w.press(ADMIN, f"tn:e:{r}"))                         # qayta yuborish: faqat yetib bormagani
        assert [c for c, _ in photos(log)] == [BOBUR] and len(drawn) == 3 and len(w.db.t["contest_certs"]) == 3
        assert to(await w.say(ADMIN, "/goliblar"), ADMIN).count("🎓") == 3
        row = next(x for x in (await tanlov.panel_data())["weeks"][-1]["rows"] if x["name"] == "Aziz")
        assert row["cert_1"] == got[AZIZ, 1]["id"] and row["cert_2"] == got[AZIZ, 2]["id"]
    run(go())


def test_certificate_page(w, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from web import certs
    monkeypatch.setattr(certs, "db", w.db)
    _id = "0f3b1c52-7a1e-4c7e-9d54-2b8a61f0c9aa"
    w.db.t["contest_certs"] = [{"id": _id, "direction": 2, "name": "Aziz <b>", "period": "01.01 – 08.01.2027", "image": "\\xffd8ff",
                                "created_at": "2027-01-11T10:00:00+05:00"}]

    async def go():
        app = web.Application()
        certs.setup(app)
        async with TestClient(TestServer(app)) as c:
            page = await (await c.get(f"/certs/{_id}")).text()
            assert "AZIZ" in page and "<b>" not in page and "Screenshot" in page and "Haqiqiy" in page
            img = await c.get(f"/certs/{_id}.jpg")
            assert img.content_type == "image/jpeg" and await img.read() == b"\xff\xd8\xff"
            assert (await c.get(f"/certs/{_id.replace('0f', 'ff')}")).status == 404
            assert (await c.get("/certs/")).status == 404 and (await c.get("/certs/1")).status == 404
    run(go())
