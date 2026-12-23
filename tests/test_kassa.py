"""kassa/ paketi sinovlari. Ishga tushirish:  pytest -q tests/test_kassa.py"""
import io
import os
import sys
import asyncio
from datetime import date, datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(ADMIN_ID="111", MY_ID="111", KASSA_BOSS_ID="222")

import kassa  # noqa: E402
from kassa import config as kcfg, logic as klogic, db as kdb, render as krender, handlers as khandlers  # noqa: E402
from PIL import Image  # noqa: E402

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.fsm.storage.memory import MemoryStorage  # noqa: E402
from aiogram.methods import SendMessage, SendPhoto  # noqa: E402
from aiogram.types import Chat, Message, User, Update, CallbackQuery, Message as TgMessage  # noqa: E402


# ───────── sof funksiyalar ─────────

@pytest.mark.parametrize("text,exp", [
    ("90740600", 90740600), ("90 740 600", 90740600), ("90,740,600", 90740600),
    ("90.740.600", 90740600), ("0", 0), ("-", 0), ("  1 000  ", 1000),
    ("1,5", None), ("1.5", None), ("abc", None), ("-5", None), ("", None),
    ("12 34", 1234), ("9" * 14, None),
])
def test_parse_amount(text, exp):
    assert klogic.parse_amount(text) == exp


def test_parse_date():
    t = date(2026, 11, 16)
    assert klogic.parse_date("13.11.2026", t) == date(2026, 11, 13)
    assert klogic.parse_date("13.11", t) == date(2026, 11, 13)
    assert klogic.parse_date("kecha", t) == date(2026, 11, 15)
    assert klogic.parse_date("31.02.2026", t) is None
    assert klogic.parse_date("salom", t) is None


def test_compute_matches_excel_example():
    # Excel hisoboti (13.11.2026): boshiga 646 882 350, mijoz 90 740 600, kredit 164 000 000
    res = klogic.compute(646_882_350, {"mijoz_tushum": 90_740_600, "berilgan_kredit": 164_000_000})
    assert res == {"jami_tushum": 737_622_950, "jami_chiqim": 164_000_000, "qoldiq": 573_622_950}


def sample_row(**kw):
    vals = {"mijoz_tushum": 90_740_600, "berilgan_kredit": 164_000_000}
    vals.update(kw.pop("vals", {}))
    return make_row(date(2026, 11, 13), 646_882_350, vals, **kw)


def make_row(sana, boshi, vals, versiya=1, status="saqlangan"):
    row = {"sana": sana.isoformat(), "kun_boshiga": boshi, "versiya": versiya, "status": status,
           "yangilangan": "2026-11-13T09:00:00+05:00", "kun_boshiga_qolda": False}
    for k, _, _, _ in kcfg.FIELDS:
        row[k] = int(vals.get(k, 0))
    row.update(klogic.compute(boshi, vals))
    return row


def test_render_report_png(tmp_path):
    png = krender.render_report(sample_row())
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG" and img.width > 800 and img.height > 600
    (tmp_path / "r.png").write_bytes(png)
    if os.getenv("KASSA_SAVE_PNG"):
        open(os.getenv("KASSA_SAVE_PNG"), "wb").write(png)


# ───────── Soxta baza ─────────

class FakeDB:
    def __init__(self):
        self.rows = {}
        self.fail_send_unmark = 0
        self.banks = ["Xalq banki"]
        self.branches = ["Jizzax filiali", "Zomin filiali", "Do'stlik filiali"]

    async def get(self, sana):
        r = self.rows.get(sana.isoformat())
        return dict(r) if r else None

    async def prev(self, sana):
        ks = sorted(k for k in self.rows if k < sana.isoformat())
        return dict(self.rows[ks[-1]]) if ks else None

    async def next(self, sana):
        ks = sorted(k for k in self.rows if k > sana.isoformat())
        return dict(self.rows[ks[0]]) if ks else None

    async def month(self, y, m):
        return [dict(self.rows[k]) for k in sorted(self.rows) if k.startswith(f"{y}-{m:02d}")]

    async def recent_banks(self, limit=8):
        return list(self.banks)

    async def branch_names(self):
        return list(self.branches)

    async def save(self, sana, boshi, qolda, vals, kim, manba=None):
        old = self.rows.get(sana.isoformat())
        row = make_row(sana, boshi, vals, versiya=(old["versiya"] + 1) if old else 1)
        row["kun_boshiga_qolda"] = qolda
        row["manba"] = {k: v for k, v in (manba or {}).items() if vals.get(k)}
        self.rows[sana.isoformat()] = row
        return dict(row)

    async def mark_sent(self, sana, versiya):
        r = self.rows.get(sana.isoformat())
        if r and r["versiya"] == versiya and r["status"] == "saqlangan":
            r["status"] = "yuborilgan"
            return dict(r)
        return None

    async def unmark_sent(self, sana, versiya):
        r = self.rows[sana.isoformat()]
        r["status"] = "saqlangan"


# ───────── Soxta Telegram sessiyasi ─────────

class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self._mid = 100
        self.fail_for_chat = set()

    async def close(self): ...
    async def stream_content(self, *a, **k): ...

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, (SendMessage, SendPhoto)):
            if getattr(method, "chat_id", None) in self.fail_for_chat:
                from aiogram.exceptions import TelegramForbiddenError
                raise TelegramForbiddenError(method=method, message="bot was blocked by the user")
            self._mid += 1
            return Message(message_id=self._mid, date=datetime.now(),
                           chat=Chat(id=int(method.chat_id), type="private"),
                           from_user=User(id=1, is_bot=True, first_name="bot"))
        return True


def sent(session, cls):
    return [c for c in session.calls if isinstance(c, cls)]


class Harness:
    def __init__(self):
        self.session = FakeSession()
        self.bot = Bot("123456:TEST", session=self.session,
                       default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.dp = Dispatcher(storage=MemoryStorage())
        kassa.router._parent_router = None   # har sinovda yangi Dispatcher'ga ulash uchun
        self.dp.include_router(kassa.router)
        self.uid = 111
        self.upd = 0
        self.last_prompt_id = 100

    async def text(self, text, uid=None):
        self.upd += 1
        uid = uid or self.uid
        from aiogram.types import MessageEntity
        ents = None
        if text.startswith("/"):
            ents = [MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))]
        msg = Message(message_id=1000 + self.upd, date=datetime.now(),
                      chat=Chat(id=uid, type="private"), from_user=User(id=uid, is_bot=False, first_name="U"),
                      text=text, entities=ents)
        await self.dp.feed_update(self.bot, Update(update_id=self.upd, message=msg))

    async def press(self, data, uid=None):
        self.upd += 1
        uid = uid or self.uid
        # tugma bosilgan xabar = botning oxirgi xabari
        bot_msg = Message(message_id=self.session._mid, date=datetime.now(),
                          chat=Chat(id=uid, type="private"), from_user=User(id=1, is_bot=True, first_name="bot"),
                          text="x")
        cb = CallbackQuery(id=str(self.upd), from_user=User(id=uid, is_bot=False, first_name="U"),
                           chat_instance="ci", message=bot_msg, data=data)
        await self.dp.feed_update(self.bot, Update(update_id=self.upd, callback_query=cb))

    def last_text(self):
        for c in reversed(self.session.calls):
            if isinstance(c, SendMessage):
                return c.text
        return None


@pytest.fixture
def h(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(kdb, "_db", db)
    monkeypatch.setattr(khandlers, "today_tz", lambda: date(2026, 11, 16))
    hh = Harness()
    hh.db = db
    return hh


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


# ───────── Oqim sinovlari ─────────

def test_full_flow_asosiy_save_and_send(h):
    async def go():
        await h.text("/kassa")
        assert "16.11.2026" in h.last_text()
        await h.press("ks:mode:asosiy")
        assert "birinchi" in h.last_text().lower()          # kechagi hisobot yo'q
        await h.text("646 882 350")                         # kun boshiga
        assert "1/2" in h.last_text()
        await h.text("90740600")                            # mijoz
        await h.text("164000000")                           # kredit (bank asosiyda so'ralmaydi)
        assert "573 622 950" in h.last_text()               # tasdiqlash oynasi
        await h.press("ks:save")
        row = h.db.rows["2026-11-16"]
        assert row["qoldiq"] == 573_622_950 and row["status"] == "saqlangan"
        assert len(sent(h.session, SendPhoto)) == 1         # rasm adminga
        # ikki marta bosish himoyasi: "saqlash" qayta ishlamaydi
        await h.press("ks:save")
        assert h.db.rows["2026-11-16"]["versiya"] == 1
        # boshliqqa yuborish
        await h.press("ks:send:2026-11-16")
        photos = sent(h.session, SendPhoto)
        assert len(photos) == 2 and photos[1].chat_id == 222
        assert h.db.rows["2026-11-16"]["status"] == "yuborilgan"
        # ikkinchi bosish — qayta yuborilmaydi
        await h.press("ks:send:2026-11-16")
        assert len(sent(h.session, SendPhoto)) == 2
    run(go())


def test_prev_balance_suggested_and_manual_override_flagged(h):
    async def go():
        h.db.rows["2026-11-15"] = make_row(date(2026, 11, 15), 100, {"mijoz_tushum": 50})
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        assert "150" in h.last_text() and "To'g'rimi" in h.last_text()
        await h.press("ks:boshi:edit")
        await h.text("140")
        warn = [c.text for c in sent(h.session, SendMessage) if "mos emas" in c.text]
        assert len(warn) == 1 and "10 so'm kam" in warn[0] and "kiritilmagan" not in warn[0]   # darhol aytadi
        for v in ("10", "0"):
            await h.text(v)
        assert "mos emas" in h.last_text() and "10 so'm kam" in h.last_text()                  # tasdiqlashda ham
        await h.press("ks:save")
        assert h.db.rows["2026-11-16"]["kun_boshiga_qolda"] is True
    run(go())


def test_negative_balance_blocked(h):
    async def go():
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        await h.text("100")
        await h.text("0"); await h.text("500")
        assert "manfiy" in h.last_text()
        await h.press("ks:save")
        assert "2026-11-16" not in h.db.rows
    run(go())


def test_bad_input_keeps_state(h):
    async def go():
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        await h.text("100")
        await h.text("1,5")                                 # kasr — rad etiladi
        assert "Faqat raqam" in h.last_text()
        await h.text("abc")
        assert "Faqat raqam" in h.last_text()
        await h.text("20")
        assert "2/2" in h.last_text()
    run(go())


def test_stale_button_ignored(h):
    async def go():
        await h.text("/kassa")
        await h.press("ks:mode:hammasi")
        await h.text("100")                                  # boshi
        await h.text("5")                                    # 1-qator
        n_before = len(h.session.calls)
        await h.press("ks:zero:0")                           # eskirgan (idx=0, hozir idx=1)
        assert "2/8" in h.last_text()                        # oldinga o'tmadi
    run(go())


def test_strangers_are_ignored(h):
    async def go():
        await h.text("/kassa", uid=999)
        assert h.session.calls == []
        await h.press("ks:send:2026-11-16", uid=999)
        assert h.session.calls == []
    run(go())


def test_edit_after_send_marks_corrected(h):
    async def go():
        h.db.rows["2026-11-16"] = make_row(date(2026, 11, 16), 100, {"mijoz_tushum": 50}, status="yuborilgan")
        await h.text("/kassa")
        assert "YUBORILGAN" in h.last_text()                 # ogohlantirish
        await h.press("ks:mode:asosiy")
        await h.text("100")
        await h.text("60"); await h.text("0")
        await h.press("ks:save")
        assert h.db.rows["2026-11-16"]["versiya"] == 2 and h.db.rows["2026-11-16"]["status"] == "saqlangan"
        await h.press("ks:send:2026-11-16")
        boss_photo = sent(h.session, SendPhoto)[-1]
        assert boss_photo.chat_id == 222 and "Tuzatilgan" in boss_photo.caption
    run(go())


def test_boss_blocked_bot_reverts_status(h):
    async def go():
        h.db.rows["2026-11-16"] = make_row(date(2026, 11, 16), 100, {})
        h.session.fail_for_chat.add(222)
        await h.press("ks:send:2026-11-16")
        assert h.db.rows["2026-11-16"]["status"] == "saqlangan"   # qayta urinish mumkin
    run(go())


def test_hisobot_and_oy_commands(h):
    async def go():
        h.db.rows["2026-11-13"] = make_row(date(2026, 11, 13), 646_882_350,
                                           {"mijoz_tushum": 90_740_600, "berilgan_kredit": 164_000_000})
        await h.text("/hisobot 13.11.2026")
        assert len(sent(h.session, SendPhoto)) == 1
        await h.text("/hisobot 01.01.2026")
        assert "topilmadi" in h.last_text()
        await h.text("/oy 11.2026")
        t = h.last_text()
        assert "Noyabr 2026" in t and "573 622 950" in t and "Hisobot kiritilmagan kunlar" in t
    run(go())


# ───────── Pul qaysi bank/filialdan (manba) ─────────

def test_source_helpers():
    assert klogic.clean_source("  A'loqabank  ") == "A'loqabank"
    assert klogic.clean_source("Xalq   banki") == "Xalq banki"
    assert klogic.clean_source("a") is None and klogic.clean_source("x" * 41) is None
    assert klogic.clean_source("/kassa") is None
    assert klogic.short_branch("Jizzax filiali") == "Jizzax"
    assert klogic.short_branch("Zomin") == "Zomin"
    assert klogic.label_with_source("bank", {"bank": "A'loqabank"}) == "Bankdan olingan pul (A'loqabank)"
    assert klogic.label_with_source("bank", {}) == "Bankdan olingan pul"
    assert klogic.label_with_source("bank", None) == "Bankdan olingan pul"


def test_render_with_long_source_names():
    for manba in ({"bank": "A'loqabank"},
                  {"bank": "Xalq banki, Agrobank va Ipoteka", "boshqa_filialga": "Pastdarg'om",
                   "boshqa_filialdan": "Xo'jaobod"}):
        row = sample_row(vals={"bank": 5, "boshqa_filialdan": 1, "boshqa_filialga": 1})
        row["manba"] = manba
        img = Image.open(io.BytesIO(krender.render_report(row)))
        assert img.format == "PNG"
        if os.getenv("KASSA_SAVE_PNG"):
            img.save(os.getenv("KASSA_SAVE_PNG").replace(".png", f"_{len(manba)}.png"))
    lines, f = krender._fit_label("Bankdan olingan pul (Xalq banki, Agrobank va Ipoteka)", 516, 50, 38, 32)
    assert len(lines) == 2 and max(f.getlength(x) for x in lines) <= 516


def test_flow_asks_bank_and_branch_names(h):
    async def go():
        await h.text("/kassa")
        await h.press("ks:mode:hammasi")
        await h.text("1000")                                 # boshi
        await h.text("100")                                  # 1 mijoz
        await h.text("5000")                                 # 2 bank
        t = h.last_text()
        assert "Qaysi bankdan" in t and "2/8" not in t
        kb = [c for c in h.session.calls if isinstance(c, SendMessage)][-1].reply_markup
        assert kb.inline_keyboard[0][0].text == "Xalq banki"   # oldin yozilgan bank
        await h.text("A'loqabank")                           # yozib kiritildi
        assert "3/8" in h.last_text()
        await h.text("300")                                  # 3 boshqa filialdan
        assert "Qaysi filialdan" in h.last_text()
        names = [b.text for r in [c for c in h.session.calls if isinstance(c, SendMessage)][-1]
                 .reply_markup.inline_keyboard for b in r]
        assert "Jizzax" in names and "Zomin" in names        # "filiali" so'zisiz
        await h.press("ks:src:2:0")                          # Jizzax
        assert "4/8" in h.last_text()
        await h.press("ks:zero:3")                           # 4 qarz olindi
        await h.press("ks:zero:4")                           # 5 kredit
        await h.press("ks:zero:5")                           # 6 oziq-ovqat
        await h.text("200")                                  # 7 boshqa filialga
        assert "Qaysi filialga" in h.last_text()
        await h.press("ks:src:2:1")                          # eskirgan tugma (3-qatorniki)
        assert "Qaysi filialga" in h.last_text()
        await h.press("ks:src:6:1")                          # Zomin
        await h.press("ks:zero:7")                           # 8 qarz berildi
        t = h.last_text()
        assert "Bankdan olingan pul (A'loqabank): <b>5 000</b>" in t
        assert "Boshqa filialdan olindi (Jizzax)" in t and "Boshqa filialga jo'natildi (Zomin)" in t
        await h.press("ks:save")
        row = h.db.rows["2026-11-16"]
        assert row["manba"] == {"bank": "A'loqabank", "boshqa_filialdan": "Jizzax", "boshqa_filialga": "Zomin"}
        assert row["qoldiq"] == 1000 + 100 + 5000 + 300 - 200
    run(go())


def test_source_not_asked_for_zero_and_back_returns_to_amount(h):
    async def go():
        await h.text("/kassa")
        await h.press("ks:mode:hammasi")
        await h.text("1000")
        await h.text("100")
        await h.text("50")                                   # bank — xato summa
        assert "Qaysi bankdan" in h.last_text()
        await h.text("x")                                    # juda qisqa nom
        assert "2–40" in h.last_text()
        await h.press("ks:srcback:1")                        # summaga qaytish
        assert "2/8" in h.last_text()
        await h.press("ks:zero:1")                           # bank = 0 — nom so'ralmaydi
        assert "3/8" in h.last_text()
        for i in range(2, 8):
            await h.press(f"ks:zero:{i}")
        await h.press("ks:save")
        row = h.db.rows["2026-11-16"]
        assert row["bank"] == 0 and row["manba"] == {}
    run(go())


def test_db_save_keeps_source_only_for_filled_rows(monkeypatch):
    db = kdb.SupabaseDB("https://x.supabase.co", "sb_secret_x")
    calls = []

    async def fake_req(method, table, params=None, body=None, prefer=None):
        calls.append((method, table, params, body))
        if method == "GET":
            return []
        return [dict(body or {})]

    monkeypatch.setattr(db, "_req", fake_req)
    run(db.save(date(2026, 11, 16), 100, False, {"bank": 5, "boshqa_filialga": 0}, 1,
                {"bank": "A'loqabank", "boshqa_filialga": "Zomin", "oziq_ovqat": "x"}))
    body = [c for c in calls if c[0] == "POST" and c[1] == "kassa_hisobot"][0][3]
    assert body["manba"] == {"bank": "A'loqabank"}


def test_db_lists_banks_and_branches(monkeypatch):
    db = kdb.SupabaseDB("https://x.supabase.co", "sb_secret_x")

    async def fake_req(method, table, params=None, body=None, prefer=None):
        if table == "branches":
            return [{"name": "Jizzax filiali"}, {"name": "G'allaorol filiali"}, {"name": "G‘allaorol filiali"}]
        return [{"manba": {"bank": "Xalq banki"}}, {"manba": {}}, {"manba": None},
                {"manba": {"bank": "xalq banki"}}, {"manba": {"bank": "A'loqabank"}}]

    monkeypatch.setattr(db, "_req", fake_req)
    assert run(db.branch_names()) == ["Jizzax filiali"]
    assert run(db.recent_banks()) == ["Xalq banki", "A'loqabank"]


def test_quick_mode_has_two_fields():
    assert [k for k, _ in khandlers.active_fields("asosiy")] == ["mijoz_tushum", "berilgan_kredit"]
    assert len(khandlers.active_fields("hammasi")) == 8


# ───────── Kun boshi va oldingi qoldiq farqi ─────────

@pytest.mark.parametrize("prev,sana,text", [
    (None, date(2026, 12, 16), ""), ("2026-12-15", date(2026, 12, 16), ""),
    ("2026-12-19", date(2026, 12, 21), "20.12.2026"),
    ("2026-12-04", date(2026, 12, 16), "05.12.2026 – 15.12.2026 (11 kun)")])
def test_gap_text(prev, sana, text):
    assert klogic.gap_text(prev, sana) == text


def test_missing_days_mentioned_with_difference(h):
    """16.12.2026: 4-dekabrdan keyin 11 kun hisobot yo'q, kun boshi 226 789 950 so'mga kam."""
    async def go():
        h.db.rows["2026-11-12"] = make_row(date(2026, 11, 12), 251_209_650, {})
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        assert "13.11.2026 – 15.11.2026 (3 kun)" in h.last_text()
        await h.press("ks:boshi:edit")
        await h.text("24 419 700")
        warn = [c.text for c in sent(h.session, SendMessage) if "mos emas" in c.text][0]
        assert "226 789 950 so'm kam" in warn and "(3 kun)" in warn
    run(go())


def test_same_balance_gives_no_warning(h):
    async def go():
        h.db.rows["2026-11-15"] = make_row(date(2026, 11, 15), 100, {"mijoz_tushum": 50})
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        await h.press("ks:boshi:ok")
        await h.text("10"); await h.text("0")
        await h.press("ks:save")
        assert not [c for c in sent(h.session, SendMessage) if "⚠️" in c.text]
        assert "⚠️" not in sent(h.session, SendPhoto)[-1].caption
    run(go())


@pytest.mark.parametrize("tushum,mos", [("50", True), ("70", False)])
def test_fixing_old_day_warns_about_next_report(h, monkeypatch, tushum, mos):
    async def go():
        h.db.rows["2026-11-16"] = make_row(date(2026, 11, 16), 100, {"mijoz_tushum": 50})
        h.db.rows["2026-11-17"] = make_row(date(2026, 11, 17), 150, {})
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        await h.text("100"); await h.text(tushum); await h.text("0")
        await h.press("ks:save")
        caption = sent(h.session, SendPhoto)[-1].caption
        assert ("mos emas" not in caption) if mos else ("17.11.2026" in caption and "20 so'm kam" in caption)
        assert h.db.rows["2026-11-17"]["kun_boshiga"] == 150        # bot o'zi o'zgartirmaydi
    run(go())


def test_next_report_check_failure_does_not_break_save(h, monkeypatch):
    async def go():
        async def broken(sana):
            raise kdb.KassaDBError("x")
        h.db.next = broken
        await h.text("/kassa")
        await h.press("ks:mode:asosiy")
        await h.text("100"); await h.text("1"); await h.text("0")
        await h.press("ks:save")
        assert "Saqlandi" in sent(h.session, SendPhoto)[-1].caption
    run(go())
