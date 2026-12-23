"""Reklama nazorati va telefon so'rash sinovlari (tarmoqsiz)."""
import asyncio
import os
import sys
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from apscheduler.triggers.cron import CronTrigger

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.update(BOSS_ID="", SUPABASE_SERVICE_KEY="")      # haqiqiy .env testlarga aralashmasin

from handlers import broadcast, reklama  # noqa: E402

BOSS, GROUP, ADMIN = 900, -100, 1


def staff(uid, name, phone="+998"):
    return {"id": uid, "first_name": name, "last_name": "", "phone": phone, "birthday": None, "status": "Faol"}


class FakeBot:
    def __init__(self, broken=()):
        self.sent, self.broken = [], broken

    async def send_message(self, chat_id, text, **_):
        if chat_id in self.broken:
            raise RuntimeError("chat not found")
        self.sent.append((chat_id, text))


@pytest.fixture
def ads(monkeypatch):
    people = [staff(BOSS, "Boshliq"), staff(2, "Aziz"), staff(3, "Bobur"), staff(4, "Vali", phone="")]

    totals = {2: 3, 3: 1}

    async def rpc(fn, args):
        return [{"staff_id": k, "total": v} for k, v in totals.items()]

    async def active():
        return people
    monkeypatch.setattr(reklama, "settings", replace(reklama.settings, kassa_boss_id=BOSS, group_id=GROUP, admin_id=ADMIN))
    monkeypatch.setattr(reklama.db, "rpc", rpc)
    monkeypatch.setattr(reklama, "active_staff", active)

    async def select(table, **_):
        return [people[0]]                                   # boshliqning ismi
    monkeypatch.setattr(reklama.db, "select", select)
    monkeypatch.setattr(reklama, "now", lambda: datetime(2026, 12, 14, 18, 10, tzinfo=reklama.TZ))    # dushanba
    return totals


def test_schedule():
    """Haqiqiy triggerlar: ish kuni 10:00, 16:00, 18:10; dam olish kuni faqat 18:00."""
    def plan(day):
        start = datetime(2026, 12, day, tzinfo=reklama.TZ)
        out = []
        for f, cron in reklama.JOBS:
            if f in (reklama.check_screenshots, reklama.day_report):
                t = CronTrigger(timezone=reklama.TZ, **cron).get_next_fire_time(None, start)
                if t.day == day:
                    out.append((f.__name__, t.strftime("%H:%M")))
        return out
    work = [("check_screenshots", "10:00"), ("check_screenshots", "16:00"), ("day_report", "18:10")]
    assert plan(11) == plan(14) == work                      # juma, dushanba
    assert plan(12) == plan(13) == [("day_report", "18:00")]  # shanba, yakshanba


def test_boss_has_no_plan(ads):
    assert [r["id"] for r in asyncio.run(reklama.today_rows())] == [2, 3, 4]


def test_boss_counted_if_he_posts(ads):
    """Boshliq tashlasa — alohida qatorda ko'rinadi, foiz va "bajarmadi"ga ta'sir qilmaydi."""
    ads[BOSS] = 1
    bot = FakeBot()
    asyncio.run(reklama.day_report(bot))
    text = bot.sent[0][1]
    assert "Xodimlar: 3" in text and "— <b>1</b> ta screenshot" in text
    assert text.index("Umuman") < text.index("Boshliq")
    assert "Boshliq" in asyncio.run(reklama.period_text("stat_daily"))


def test_boss_screenshot_reply(ads, monkeypatch):
    replies = []

    async def rpc(fn, args):
        assert args["p_staff"] == BOSS
        return 1

    async def select(table, **_):
        return [{"count": 1}]
    monkeypatch.setattr(reklama.db, "select", select)
    monkeypatch.setattr(reklama, "REPLY_AFTER", 0)

    async def register(*a, **k):
        return False

    async def reply(text, **_):
        replies.append(text)
    monkeypatch.setattr(reklama.db, "rpc", rpc)
    monkeypatch.setattr(reklama, "register", register)
    msg = NS(from_user=NS(id=BOSS, is_bot=False, full_name="Boshliq"), photo=[NS(file_unique_id="x")],
             chat=NS(id=GROUP), message_id=5, date=datetime.now(reklama.TZ), reply=reply)

    async def go():
        await reklama.on_screenshot(msg, None)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert len(replies) == 1 and "Qabul qilindi" in replies[0] and "kerak" not in replies[0]


def test_day_report_to_group_and_admin(ads):
    bot = FakeBot()
    asyncio.run(reklama.day_report(bot))
    (g, gt), (a, at) = bot.sent
    assert (g, a) == (GROUP, ADMIN)
    for text in (gt, at):
        assert text.index("Aziz") < text.index("Chala") < text.index("Bobur") < text.index("Umuman") < text.index("Vali")
        assert text.count("👔 <b>Boshliq:</b>") == 1 and text.count(f"id={BOSS}") == 1   # ro'yxatda yo'q
    assert "Tanbeh" not in gt and reklama.REPRIMAND in gt and reklama.REPRIMAND not in at
    assert not any(p in gt for p in reklama.PRAISE)               # 3 tadan 1 tasi bajardi — umumiy maqtov yo'q
    assert "3 xodimdan faqat 1 nafari" in gt and "rahmat: <b>Aziz</b>" in gt
    assert "Telefon raqami" in at and "Telefon raqami" not in gt


def test_weekend_report_without_reprimand(ads, monkeypatch):
    monkeypatch.setattr(reklama, "now", lambda: datetime(2026, 12, 13, 18, 0, tzinfo=reklama.TZ))     # yakshanba
    bot = FakeBot()
    asyncio.run(reklama.day_report(bot))
    assert [c for c, _ in bot.sent] == [GROUP, ADMIN]
    assert reklama.REPRIMAND not in bot.sent[0][1] and "Umuman" in bot.sent[0][1]


def test_admin_gets_report_when_group_fails(ads):
    bot = FakeBot(broken=(GROUP,))
    asyncio.run(reklama.day_report(bot))
    assert [c for c, _ in bot.sent] == [ADMIN]


def test_phone_targets_skip_recently_asked(monkeypatch):
    async def kv(key, default=None):
        return {"10": int(broadcast.time.time()) - 60, "11": 5}        # 10 — hozirgina, 11 — ancha oldin

    async def rows(*a, **k):
        return [{"id": 10}, {"id": 11}, {"id": 12}]

    async def active():
        return [10, 11, 13]                                            # 13 da raqam bor, 12 bloklagan
    monkeypatch.setattr(broadcast, "kv_get", kv)
    monkeypatch.setattr(broadcast.db, "select_all", rows)
    monkeypatch.setattr(broadcast.users, "active_ids", active)
    ids, asked = asyncio.run(broadcast.phone_targets())
    assert ids == [11] and list(asked) == ["10"]


def test_weekly_rating_last_full_week(ads, monkeypatch):
    """Dushanba 08:30: 7–13-dekabr olinadi, shu dushanba (14-dekabr) kirmaydi."""
    asked = []

    async def rpc(fn, args):
        asked.append((args["p_from"], args["p_to"]))
        return [{"staff_id": 2, "total": 14}]
    monkeypatch.setattr(reklama.db, "rpc", rpc)
    monkeypatch.setattr(reklama, "now", lambda: datetime(2026, 12, 14, 8, 30, tzinfo=reklama.TZ))
    bot = FakeBot()
    asyncio.run(reklama.weekly_rating(bot))
    assert set(asked) == {("2026-12-07", "2026-12-13")}
    assert bot.sent[0][0] == GROUP and "07.12.2026 — 13.12.2026" in bot.sent[0][1]
    cron = dict(reklama.JOBS)[reklama.weekly_rating]
    t = CronTrigger(timezone=reklama.TZ, **cron).get_next_fire_time(None, datetime(2026, 12, 13, tzinfo=reklama.TZ))
    assert t.strftime("%d %H:%M") == "14 08:30"


@pytest.mark.parametrize("job", [reklama.check_screenshots, reklama.day_report, reklama.weekly_rating,
                                 reklama.monthly_rating])
def test_boss_tagged_in_every_group_report(ads, monkeypatch, job):
    monkeypatch.setattr(reklama, "now", lambda: datetime(2027, 2, 1, 10, 0, tzinfo=reklama.TZ))   # oyning 1-si, dushanba
    bot = FakeBot()
    asyncio.run(job(bot))
    assert GROUP in [c for c, _ in bot.sent]
    for _, text in bot.sent:                                  # guruhga ham, adminga ham
        assert f'Boshliq:</b> <a href="tg://user?id={BOSS}">Boshliq</a>' in text


@pytest.mark.parametrize("posted", [0, 5])
def test_boss_never_ranked_in_stats(ads, posted):
    """/reklama_stat va reyting: boshliq o'rin egallamaydi, faqat o'z qatorida."""
    if posted:
        ads[BOSS] = posted
    for text in (asyncio.run(reklama.period_text("stat_weekly")),
                 asyncio.run(reklama.rating_text(datetime(2026, 12, 7).date(), datetime(2026, 12, 13).date()))):
        assert "3 xodim" in text and text.count(f"id={BOSS}") == 1
        assert ("ta screenshot" in text) == bool(posted)


@pytest.mark.parametrize("done, n, text, praise", [
    (0, 10, "birorta xodim ham rejani bajarmadi", False),
    (1, 10, "10 xodimdan faqat 1 nafari", False),
    (4, 10, "10 xodimdan faqat 4 nafari", False),
    (5, 10, "10 xodimdan 5 nafari", False),
    (9, 10, "rahmat: <b>9 nafar xodim</b>", False),
    (10, 10, "Barcha xodimlar rejani bajardi", True),
])
def test_closing_matches_result(done, n, text, praise):
    """Umumiy maqtov faqat hamma bajarganda chiqadi."""
    out = reklama.closing([{"name": f"X{i}", "count": 2 if i < done else 1, "goal": 2} for i in range(n)])
    assert text in out and any(p in out for p in reklama.PRAISE) == praise


def test_no_medal_for_zero(ads):
    ads.clear()
    for text in (asyncio.run(reklama.period_text("stat_weekly")),
                 asyncio.run(reklama.rating_text(datetime(2026, 12, 7).date(), datetime(2026, 12, 13).date()))):
        assert not any(m in text for m in "🥇🥈🥉")


def test_archived_month_grid(monkeypatch):
    """Faqat jami saqlangan oy kunlarga yoyilmaydi (0 va qizil bo'lib ko'rinmasin); kunlik soni bor oy — yoyiladi."""
    tables = {"staff": [{**staff(2, "Aziz"), "joined_at": "2026-01-01"}, {**staff(3, "Bobur"), "joined_at": "2026-01-02"}],
              "ad_counts": [{"staff_id": 2, "day": "2026-12-02", "count": 4}],
              "ad_monthly_archive": [{"staff_id": 2, "month": "2026-10-01", "total": 90}]}
    saved = []

    async def select_all(table, **_):
        return tables[table]

    async def select(table, month="", **_):
        return [r for r in tables[table] if f"eq.{r['month']}" == month]

    async def upsert(table, row, **_):
        saved.append((table, row["day"], row["count"]))
    monkeypatch.setattr(reklama.db, "select_all", select_all)
    monkeypatch.setattr(reklama.db, "select", select)
    monkeypatch.setattr(reklama.db, "upsert", upsert)
    monkeypatch.setattr(reklama, "now", lambda: datetime(2026, 12, 14, 9, tzinfo=reklama.TZ))

    async def go():
        old = await reklama.sheet_grid("2026-10")
        assert old["days"] == [] and old["rows"][0]["months"]["2026-10"] == 90
        cur = await reklama.sheet_grid("2026-12")
        assert len(cur["days"]) == 14 and cur["rows"][0]["days"] == {"2026-12-02": 4}
        assert len((await reklama.sheet_grid("2026-11"))["days"]) == 30      # hech narsa yozilmagan oy — odatdagidek
        with pytest.raises(ValueError):
            await reklama.set_day(2, datetime(2026, 10, 5).date(), 3)        # 90 o'rnini 3 bosib qo'ymasin
        await reklama.set_day(2, datetime(2026, 12, 5).date(), 3)
        assert saved == [("ad_counts", "2026-12-05", 3)]

        # oy almashganda kunlar yo'qolmaydi: yig'iq — jami, tanlansa — kim qaysi kuni nechta
        tables["ad_counts"] += [{"staff_id": 2, "day": "2026-12-31", "count": 3}, {"staff_id": 3, "day": "2026-12-12", "count": 2}]
        monkeypatch.setattr(reklama, "now", lambda: datetime(2027, 2, 20, 9, tzinfo=reklama.TZ))
        assert [r["months"]["2026-12"] for r in (await reklama.sheet_grid())["rows"]] == [7, 2]
        dec = await reklama.sheet_grid("2026-12")
        assert len(dec["days"]) == 31
        assert [r["days"] for r in dec["rows"]] == [{"2026-12-02": 4, "2026-12-31": 3}, {"2026-12-12": 2}]
    asyncio.run(go())


# ── O'chirilgan screenshotlar ─────────────────────────────────────────────
class Store:
    """ad_events va ad_counts uchun soxta PostgREST."""
    def __init__(self, ids, count, uid=2, dup=()):
        self.events = [{"message_id": i, "staff_id": uid, "duplicate": i in dup} for i in ids]
        self.count, self.uid, self.linked = count, uid, []

    async def select_all(self, table, **f):
        if table == "bot_kv":
            return [{"key": f"ad_link:{i}"} for i in self.linked]
        return [e for e in self.events if not (f.get("duplicate") == "eq.false" and e["duplicate"])]

    async def select(self, table, **f):
        if table == "staff":
            return [{"birthday": None}]
        if table == "ad_events":
            top = int(f["message_id"].split(".")[1])
            return sorted((e for e in self.events if e["message_id"] < top), key=lambda e: -e["message_id"])[:1]
        return [{"count": self.count}]

    async def request(self, method, path, params=None, body=None, prefer=None):
        assert method == "DELETE" and path == "ad_events"
        mid = int(params["message_id"].split(".")[1])
        row = [e for e in self.events if e["message_id"] == mid]
        self.events = [e for e in self.events if e["message_id"] != mid]
        return row

    async def update(self, table, values, returning=False, **f):
        assert table == "ad_counts" and f["count"] == f"eq.{self.count}"
        self.count = values["count"]
        return [values]


class GroupBot:
    id = 77

    def __init__(self, deleted=(), status="administrator", other="Bad Request: message can't be edited"):
        self.deleted, self.status, self.other, self.edits, self.removed = set(deleted), status, other, [], []

    async def get_chat_member(self, chat_id, user_id):
        return NS(status=self.status)

    async def edit_message_reply_markup(self, chat_id, message_id):
        gone = message_id in self.deleted
        raise reklama.TelegramBadRequest(method=None, message="Bad Request: message to edit not found" if gone else self.other)

    async def edit_message_text(self, text, chat_id, message_id, **_):
        self.edits.append((message_id, text))

    async def delete_message(self, chat_id, message_id):
        self.removed.append(message_id)


@pytest.fixture
def store(ads, monkeypatch):
    monkeypatch.setattr(reklama, "_last_reply", {})

    def make(*a, **k):
        st = Store(*a, **k)
        for name in ("select", "select_all", "request", "update"):
            monkeypatch.setattr(reklama.db, name, getattr(st, name))
        return st
    return make


def test_deleted_photo_subtracted_and_reply_fixed(store):
    """23.12.2026: 7 ta rasmli albomdan bittasi o'chirilgan, bot esa 7/2 deb turgan."""
    st, bot = store(range(3010, 3017), 7), GroupBot(deleted=[3013])
    reklama._last_reply[2] = (3020, 7, "Sevinch")
    asyncio.run(reklama.recheck(bot, 2))
    asyncio.run(reklama.recheck(bot, 2))                     # takror tekshiruv yana ayirmaydi
    assert st.count == 6 and len(bot.edits) == 1
    assert bot.edits[0][0] == 3020 and "6/2" in bot.edits[0][1] and "6-screenshot" in bot.edits[0][1]


def test_all_photos_deleted_removes_reply(store):
    st, bot = store([10, 11], 2), GroupBot(deleted=[10, 11])
    reklama._last_reply[2] = (12, 2, "Aziz")
    asyncio.run(reklama.recheck(bot, 2))
    assert st.count == 0 and bot.removed == [12] and not reklama._last_reply


def test_deleted_duplicate_not_subtracted(store):
    st = store([10, 11, 12], 2, dup=[12])
    asyncio.run(reklama.recheck(GroupBot(deleted=[12]), 2))
    assert st.count == 2


@pytest.mark.parametrize("kw", [{"status": "member"}, {"other": "Bad Request: chat not found"}])
def test_count_kept_when_unsure(store, kw):
    st = store([10, 11], 2)
    asyncio.run(reklama.recheck(GroupBot(deleted=[10] if "status" in kw else [], **kw), 2))
    assert st.count == 2 and len(st.events) == 2


@pytest.mark.parametrize("count,live,removed,expected", [
    (7, 6, 1, 6), (6, 6, 1, 6),      # ikkinchisi: admin panelda oldinroq 6 qilib qo'ygan
    (9, 6, 1, 8), (3, 6, 1, 3), (1, 0, 1, 0), (0, 0, 2, 0)])
def test_fixed_count_respects_manual_edit(count, live, removed, expected):
    assert reklama.fixed_count(count, live, removed) == expected


def test_fix_command_edits_old_reply(store):
    """Bot qayta ishga tushgan (_last_reply bo'sh), son panelda tuzatilgan — xabar buyruq bilan to'g'rilanadi."""
    st, bot, gone = store(range(3010, 3017), 6), GroupBot(deleted=[3013]), []

    async def delete():
        gone.append(1)
    at = datetime(2026, 12, 14, 6, 36, tzinfo=reklama.TZ)

    def msg(bot_id):
        return NS(chat=NS(id=GROUP), delete=delete, reply_to_message=NS(
            message_id=3020, date=at, from_user=NS(id=bot_id, is_bot=True), text="✅ Sevinch\n🟩 7/2\n🏆 7-screenshot"))
    asyncio.run(reklama.cmd_fix(msg(78), bot))               # ikkinchi botning xabari — tegilmaydi
    assert not bot.edits
    asyncio.run(reklama.cmd_fix(msg(77), bot))
    assert st.count == 6 and gone and bot.edits[0][0] == 3020
    assert "<b>Sevinch</b>" in bot.edits[0][1] and "6/2" in bot.edits[0][1]


# ── Albomga bitta javob ───────────────────────────────────────────────────
def test_album_gets_single_final_reply(store, monkeypatch):
    """23.12.2026: 3 ta rasmli albomga "3/2" va "2/2" degan ikkita javob qolgan edi."""
    monkeypatch.setattr(reklama, "REPLY_AFTER", 0.05)
    st, bot, replies = store([], 0), GroupBot(), []

    async def rpc(fn, args):
        await asyncio.sleep(0.01 * (4 - args["p_msg"] % 10))      # javoblar tartibsiz qaytadi
        st.count += 1
        return st.count

    async def register(*a, **k):
        return False
    monkeypatch.setattr(reklama.db, "rpc", rpc)
    monkeypatch.setattr(reklama, "register", register)

    def photo(mid):
        async def reply(text, **_):
            await asyncio.sleep(0.01)
            replies.append((mid, text))
            return NS(message_id=100 + mid)
        return NS(from_user=NS(id=2, is_bot=False, full_name="Aziz"), photo=[NS(file_unique_id=str(mid))],
                  chat=NS(id=GROUP), message_id=mid, date=datetime.now(reklama.TZ), reply=reply)

    async def go():
        await asyncio.gather(*(reklama.on_screenshot(photo(m), bot) for m in (1, 2, 3)))
        await asyncio.sleep(0.15)
        assert len(replies) == 1 and replies[0][0] == 3 and "3/2" in replies[0][1]
        await reklama.on_screenshot(photo(4), bot)                 # keyingi rasm — eski javob o'rniga yangisi
        await asyncio.sleep(0.15)
    asyncio.run(go())
    assert len(replies) == 2 and "4/2" in replies[1][1] and bot.removed == [103]


# ── 23.12.2026 tekshiruvida topilgan holatlar ─────────────────────────────
def test_recheck_cancelled_midway_still_subtracts(store):
    """Tekshiruv o'rtasida yangi rasm kelsa (task bekor qilinsa), qator o'chib, son kamaymay qolmasin."""
    st, bot = store([10, 11, 12], 3), GroupBot(deleted=[10])
    slow = st.request

    async def request(*a, **k):
        row = await slow(*a, **k)
        await asyncio.sleep(0.05)
        return row
    reklama.db.request = request                            # store fixture'dagi monkeypatch qaytaradi

    async def go():
        task = asyncio.create_task(reklama.recheck(bot, 2))
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert len(st.events) == 2 and st.count == 2


@pytest.mark.parametrize("wait,count", [(0, 1), (999, 2)])
def test_flood_does_not_lose_subtraction(store, wait, count):
    """Ikkinchi rasmda Telegram cheklovi: qisqa bo'lsa kutiladi, uzoq bo'lsa ham topilgani ayirilgan bo'ladi."""
    st, bot, hits = store([10, 11, 12], 3), GroupBot(deleted=[10, 11]), []
    plain = bot.edit_message_reply_markup

    async def edit(chat_id, message_id):
        if message_id == 11 and not hits:
            hits.append(1)
            raise reklama.TelegramRetryAfter(method=None, message="flood", retry_after=wait - 1 if not wait else wait)
        await plain(chat_id, message_id)
    bot.edit_message_reply_markup = edit
    asyncio.run(reklama.recheck(bot, 2))
    assert st.count == count == len(st.events)


def test_photo_removed_by_bot_for_link_stays_counted(store):
    st = store([10, 11], 2)
    st.linked = [10]                                        # izohida havola bor edi — botning o'zi o'chirgan
    asyncio.run(reklama.recheck(GroupBot(deleted=[10]), 2))
    assert st.count == 2 and len(st.events) == 2


@pytest.mark.parametrize("error,answered", [("Bad Request: message to be replied not found", True),
                                            ("Bad Request: chat not found", False)])
def test_reply_when_photo_already_gone(error, answered):
    out = []

    async def reply(text, **_):
        raise reklama.TelegramBadRequest(method=None, message=error)

    async def answer(text, **_):
        out.append(text)
    msg = NS(reply=reply, answer=answer)
    if answered:
        asyncio.run(reklama.reply_to(msg, "x"))
    else:
        with pytest.raises(reklama.TelegramBadRequest):
            asyncio.run(reklama.reply_to(msg, "x"))
    assert out == (["x"] if answered else [])


@pytest.mark.parametrize("name,uid", [("Aziz", 2), ("Bobur", 3), ("Notanish", None)])
def test_owner_found_by_name_when_photos_mix(monkeypatch, name, uid):
    """Javob 2,5 soniya kechikadi: eng yaqin rasm boshqa xodimniki bo'lishi mumkin."""
    async def select(table, **_):
        return [{"staff_id": 3}, {"staff_id": 2}, {"staff_id": 3}]

    async def member(chat_id, user_id):
        return NS(user=NS(full_name={2: "Aziz", 3: "Bobur"}[user_id]))
    monkeypatch.setattr(reklama, "_last_reply", {})
    monkeypatch.setattr(reklama.db, "select", select)
    day = datetime(2026, 12, 23).date()
    assert asyncio.run(reklama.owner_of(NS(get_chat_member=member), GROUP, 50, day, name)) == uid
    reklama._last_reply[7] = (50, 1, "X")
    assert asyncio.run(reklama.owner_of(NS(get_chat_member=member), GROUP, 50, day, name)) == 7


def test_clip_never_cuts_a_tag():
    text = "\n".join(f'<a href="tg://user?id={i}">Xodim {i}</a>' for i in range(300))
    short = reklama.clip(text)
    assert len(short) <= 4002 and short.count("<a ") == short.count("</a>") and reklama.clip("qisqa") == "qisqa"


def test_broadcast_flood_not_counted_as_sent(monkeypatch):
    async def copy(*a):
        raise broadcast.TelegramRetryAfter(method=None, message="flood", retry_after=-1)
    with pytest.raises(RuntimeError):
        asyncio.run(broadcast.send_items(NS(copy_message=copy), 5, [{"forward": False, "chat": 1, "id": 1}]))
