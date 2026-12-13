"""Kalkulyator limiti: har 10 ta taklif bonusi va panel hisobi (tarmoqsiz)."""
import asyncio
import os
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import referral  # noqa: E402

ADMIN = 1


@pytest.fixture(autouse=True)
def conf(monkeypatch):
    values = {"calc_free": "1", "calc_per_ref": "3", "calc_admin_ref": "5", "calc_per_10": "5"}

    async def get(key):
        return values[key]
    monkeypatch.setattr(referral.content, "get", get)
    monkeypatch.setattr(referral, "is_admin", lambda u: u == ADMIN)


def row(uid=7, count=0, fixed=0, null=None, used=0, bonus=0, staff=False):
    return {"user_id": uid, "is_staff": staff, "used": used, "bonus": bonus, "inv_count": count,
            "ref_fixed": fixed, "ref_null": count if null is None else null}


@pytest.mark.parametrize("r, limit, left", [
    (row(), 1, 1),
    (row(count=9), 28, 28),
    (row(count=10), 36, 36),                                   # 1 + 30 + 5
    (row(count=25, used=6), 86, 80),                           # 1 + 75 + 10
    (row(count=10, fixed=5, null=9, used=1), 38, 37),          # SQL sinovi bilan bir xil holat
    (row(used=4, bonus=2), 3, 0),
])
def test_limit(r, limit, left):
    out = asyncio.run(referral.quota_rows([r]))[0]
    assert (out["limit"], out["left"]) == (limit, left)


def test_roles():
    a, s, u = asyncio.run(referral.quota_rows([row(ADMIN), row(2, staff=True), row(3)]))
    assert a["limit"] == "♾ cheksiz" and [x["role"] for x in (a, s, u)] == ["Admin", "Xodim", "Foydalanuvchi"]


@pytest.mark.parametrize("count, congrats", [(9, False), (10, True), (11, False), (20, True)])
def test_message_on_every_tenth(monkeypatch, count, congrats):
    sent = []

    async def update(*a, **k):
        return [{"inviter_id": 7}]

    async def rpc(fn, args):
        assert args["p_per_10"] == 5
        return 12

    async def n(*a, **k):
        return count

    async def none():
        return frozenset()

    async def send(uid, text):
        sent.append((uid, text))
    monkeypatch.setattr(referral.db, "update", update)
    monkeypatch.setattr(referral.db, "rpc", rpc)
    monkeypatch.setattr(referral.db, "count", n)
    monkeypatch.setattr(referral, "staff_ids", none)
    asyncio.run(referral.confirm(NS(send_message=send), NS(id=50, full_name="Yangi")))
    assert sent[0][0] == 7 and ("+5</b> bonus" in sent[0][1]) == congrats
