"""Scoring qoidalari (chegara, eng katta summa, muddat): bazada, bot_kv "scoring_rules".

Bot, /web va kompyuterdagi Scoring dasturi shu yerdan o'qiydi, shuning uchun hisob hamma joyda bir xil.
Foiz bu yerda emas: u kredit turlari jadvalida (products). Kod ochiq — foiz yozilmasin.
"""
from __future__ import annotations

import copy
import logging
import time

from .db import DBError, db

logger = logging.getLogger(__name__)
KEY = "scoring_rules"
TYPES = ("pensiya", "ish_haqi", "hamkor")
JOBS = ("pensiya", "budjet", "xususiy", "hamkor")          # ish haqi ikkiga bo'linadi
DEFAULT: dict = {
    "base": 0.50,             # qarz yuki chegarasi: o'z daromadi bilan
    "raised": 0.75,           # qo'shimcha daromad bilan (asosiy daromadga nisbatan)
    "coef": 0.88,             # yillik daromad × 88% ÷ 12
    "step": 100_000,          # maksimal summa shu qadamgacha pastga yaxlitlanadi
    "min": 3_000_000,         # eng kichik kredit summasi
    "terms": {"pensiya": [12, 18, 24, 30, 36], "ish_haqi": [12, 18, 24, 30, 36], "hamkor": [12]},
    "cap": {"pensiya": 50_000_000, "budjet": 40_000_000, "xususiy": 20_000_000, "hamkor": 20_000_000},
    "raise": {"pensiya": 50_000_000, "budjet": 20_000_000, "xususiy": 10_000_000, "hamkor": 0},   # shu summagacha 75%
}
TTL = 60
_cache: dict = {"at": 0.0, "rules": copy.deepcopy(DEFAULT)}


def _num(v, name: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError(f"{name}: {lo:g} – {hi:g} oralig'ida bo'lsin")
    return v


def clean(raw: dict) -> dict:
    """Kiritilgan qoidalarni tekshiradi; xato bo'lsa ValueError (tushunarli matn bilan)."""
    try:
        terms = {t: sorted({int(m) for m in raw["terms"][t]}) for t in TYPES}
        out = {"base": round(float(_num(raw["base"], "Asosiy chegara", 0.05, 1)), 4),
               "raised": round(float(_num(raw["raised"], "Oshirilgan chegara", 0.05, 1.5)), 4),
               "coef": round(float(_num(raw["coef"], "Daromad ulushi", 0.05, 1)), 4),
               "step": int(_num(raw["step"], "Yaxlitlash qadami", 1_000, 10_000_000)),
               "min": int(_num(raw["min"], "Eng kichik summa", 100_000, 1_000_000_000)),
               "terms": terms,
               "cap": {j: int(_num(raw["cap"][j], f"Eng katta summa ({j})", 100_000, 10_000_000_000)) for j in JOBS},
               "raise": {j: int(_num(raw["raise"][j], f"Oshirish summasi ({j})", 0, 10_000_000_000)) for j in JOBS}}
    except (KeyError, TypeError):
        raise ValueError("Qoidalar to'liq emas") from None
    for t, ms in terms.items():
        if not ms or len(ms) > 24 or not 1 <= ms[0] <= ms[-1] <= 360:
            raise ValueError(f"Muddatlar ({t}): 1 – 360 oy oralig'ida, kamida bitta bo'lsin")
    if out["raised"] < out["base"]:
        raise ValueError("Oshirilgan chegara asosiysidan kichik bo'lmasin")
    for j in JOBS:
        if out["cap"][j] < out["min"]:
            raise ValueError(f"Eng katta summa ({j}) eng kichik summadan kam bo'lmasin")
        if out["raise"][j] > out["cap"][j]:
            raise ValueError(f"Oshirish summasi ({j}) eng katta summadan oshmasin")
    return out


async def load(force: bool = False) -> dict:
    """Amaldagi qoidalar. Baza ochilmasa oxirgi o'qilgani qoladi."""
    if not force and _cache["at"] and time.monotonic() - _cache["at"] < TTL:
        return _cache["rules"]
    try:
        rows = await db.select("bot_kv", select="value", key=f"eq.{KEY}")
        _cache.update(rules=clean(rows[0]["value"]) if rows else copy.deepcopy(DEFAULT), at=time.monotonic())
    except (DBError, ValueError) as e:
        logger.error("Scoring qoidalari o'qilmadi (oxirgisi ishlatiladi): %s", e)
        _cache["at"] = time.monotonic() - TTL + 10
    return _cache["rules"]


async def save(raw: dict) -> dict:
    rules = clean(raw)
    await db.upsert("bot_kv", {"key": KEY, "value": rules}, on_conflict="key")
    _cache.update(rules=rules, at=time.monotonic())
    return rules
