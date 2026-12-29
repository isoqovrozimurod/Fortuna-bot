"""Xotiradagi kichik PostgREST: dasturlar nazorati testlari uchun (tarmoqsiz)."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

STAMP = lambda: datetime.now(timezone.utc).isoformat()  # noqa: E731
DEVICE = {"pc": "", "win_user": "", "branch": "", "user_id": None, "link_code": None, "link_until": None, "ask": "", "os": "", "version": "", "ip": "", "expires_at": None,
          "permanent": False, "blocked": False, "told": False, "fails": 0, "locked_until": None}


def _match(row: dict, k: str, cond: str) -> bool:
    op, _, val = cond.partition(".")
    col, _, sub = k.partition("->>")
    v = (row.get(col) or {}).get(sub) if sub else row.get(k)
    if op == "is":
        return v is {"null": None, "true": True, "false": False}[val]
    if op == "not":
        return v is not None
    if op == "in":
        return str(v) in val.strip("()").split(",")
    if op == "eq":
        return str(v) == val
    if op == "like":
        return str(v).startswith(val.rstrip("*"))
    if op in ("lt", "gt"):
        if v is None:
            return False
        a, b = datetime.fromisoformat(v), datetime.fromisoformat(val)
        return a < b if op == "lt" else a > b
    raise AssertionError(cond)


class FakeDB:
    def __init__(self, products: list[dict] = (), kv: dict | None = None, branches: list[dict] = ()):
        self.t = {"apps": [{"key": "scoring", "title": "Scoring", "trial_days": 7, "offline_days": 7, "servers": []}],
                  "app_devices": [], "app_ips": [], "app_promos": [], "bot_users": [], "products": [dict(p) for p in products],
                  "branches": [{"active": True, **b} for b in branches], "bot_kv": [{"key": k, "value": v} for k, v in (kv or {}).items()]}

    async def request(self, method, path, params=None, body=None, prefer=None):
        p = dict(params or {})
        rows, conflict = self.t[path], p.pop("on_conflict", None)
        order, limit, offset = p.pop("order", None), p.pop("limit", None), int(p.pop("offset", 0))
        p.pop("select", None)
        hit = [r for r in rows if all(_match(r, k, v) for k, v in p.items())]
        if method == "GET":
            for part in reversed((order or "").split(",") if order else []):
                col, _, way = part.partition(".")
                hit = sorted(hit, key=lambda r: (r.get(col) is not None, r.get(col)), reverse=way.startswith("desc"))
            return copy.deepcopy(hit[offset:offset + int(limit or 10 ** 6)])
        if method == "PATCH":
            for r in hit:
                r.update(body)
            return copy.deepcopy(hit) if "representation" in prefer else None
        if method == "DELETE":
            rows[:] = [r for r in rows if r not in hit]
            return None
        assert method == "POST", method
        old = next((r for r in rows if conflict and all(r.get(c) == body.get(c) for c in conflict.split(","))), None)
        if old:
            if "ignore" in prefer:
                return []
            old.update(body)
            return copy.deepcopy([old])
        base = {"app_devices": {**DEVICE, "id": len(rows) + 1, "first_seen": STAMP()}, "app_ips": {"first_seen": STAMP()},
                "app_promos": {"used_at": None, "off": False, "used_by": None, "created_at": STAMP()}}.get(path, {})
        rows.append({**base, **body})
        return copy.deepcopy([rows[-1]])
