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

    async def register(*a, **k):
        return False

    async def reply(text, **_):
        replies.append(text)
    monkeypatch.setattr(reklama.db, "rpc", rpc)
    monkeypatch.setattr(reklama, "register", register)
    msg = NS(from_user=NS(id=BOSS, is_bot=False, full_name="Boshliq"), photo=[NS(file_unique_id="x")],
             chat=NS(id=GROUP), message_id=5, reply=reply)
    asyncio.run(reklama.on_screenshot(msg, None))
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
