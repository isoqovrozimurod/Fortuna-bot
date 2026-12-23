"""Qulflar: Supabase bot_locks ustida (tarmoqsiz)."""
import asyncio
import time

import pytest

from core import locks
from core.db import DBError


class MemStore:
    """lock_take / lock_release ning xotiradagi nusxasi (SQL bilan bir xil qoida)."""

    def __init__(self):
        self.rows, self.fail = {}, False

    async def take(self, key, owner, ttl):
        if self.fail:
            raise DBError("ulanish xatosi")
        cur = self.rows.get(key)
        if cur and cur[0] != owner and cur[1] > time.monotonic():
            return False
        self.rows[key] = (owner, time.monotonic() + ttl)
        return True

    async def release(self, key, owner):
        if self.rows.get(key, (None,))[0] == owner:
            del self.rows[key]


def test_one_owner_at_a_time_and_release():
    async def run():
        s = MemStore()
        a, b = locks.Lock(s, "k", "A", 60), locks.Lock(s, "k", "B", 60)
        assert await a.acquire() is True and a.held
        assert await b.acquire() is False and not b.held
        await a.release()
        assert "k" not in s.rows
        assert await b.acquire() is True
    asyncio.run(run())


def test_expired_lock_can_be_taken():
    async def run():
        s = MemStore()
        s.rows["k"] = ("A", time.monotonic() - 1)       # eski nusxa to'xtab qolgan
        assert await locks.Lock(s, "k", "B", 60).acquire() is True
    asyncio.run(run())


def test_db_error_means_no_lock_not_crash():
    async def run():
        s = MemStore()
        s.fail = True
        assert await locks.Lock(s, "k", "A", 60).acquire() is None
    asyncio.run(run())


def test_keep_reports_loss_when_taken_over(monkeypatch):
    async def run():
        s, lost = MemStore(), []
        lock = locks.Lock(s, "k", "A", 10)              # yangilash har 5 s
        assert await lock.acquire()
        real_sleep = asyncio.sleep
        monkeypatch.setattr(locks.asyncio, "sleep", lambda d: real_sleep(0))
        s.rows["k"] = ("B", time.monotonic() + 60)      # boshqa nusxa egallab oldi
        lock.keep(on_lost=lambda: lost.append(1))
        await asyncio.wait_for(lock.task, 2)
        assert lost == [1] and not lock.held
    asyncio.run(run())


def test_supabase_store_calls_rpc(monkeypatch):
    calls = []

    async def rpc(fn, args=None):
        calls.append((fn, args))
        return fn == "lock_take"

    monkeypatch.setattr(locks.db, "rpc", rpc)

    async def run():
        st = locks.SupabaseLocks()
        assert await st.take("fortuna:polling:lock:1", "x:1", 90) is True
        await st.release("fortuna:polling:lock:1", "x:1")
    asyncio.run(run())
    assert calls == [("lock_take", {"p_key": "fortuna:polling:lock:1", "p_owner": "x:1", "p_ttl": 90}),
                     ("lock_release", {"p_key": "fortuna:polling:lock:1", "p_owner": "x:1"})]


@pytest.mark.parametrize("enabled", [True, False])
def test_store_needs_supabase(monkeypatch, enabled):
    monkeypatch.setattr(type(locks.db), "enabled", property(lambda self: enabled))
    assert isinstance(locks.build_lock_store(), locks.SupabaseLocks) is enabled


@pytest.mark.parametrize("trouble", ["outage", "taken"])
def test_polling_lock_comes_back(monkeypatch, trouble):
    """on_lost berilmagan (polling) qulf: baza uzoq ishlamasa yoki boshqa nusxa olib qo'ysa ham kuzatuv to'xtamaydi."""
    async def run():
        s, real_sleep, clock = MemStore(), asyncio.sleep, [1000.0]

        async def sleep(d):
            clock[0] += d
            await real_sleep(0)
        monkeypatch.setattr(locks.asyncio, "sleep", sleep)
        monkeypatch.setattr(locks, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
        monkeypatch.setitem(globals(), "time", locks.time)
        lock = locks.Lock(s, "k", "A", 90)
        s.fail = trouble == "outage"
        if trouble == "taken":
            s.rows["k"] = ("B", clock[0] + 600)
        lock.keep()
        while clock[0] < 1500:
            await real_sleep(0)
        assert not lock.task.done()
        s.fail = False
        while clock[0] < 1900:
            await real_sleep(0)
        assert lock.held and s.rows["k"][0] == "A"
        await lock.release()
        assert "k" not in s.rows
    asyncio.run(asyncio.wait_for(run(), 10))
