"""Supabase (PostgREST) mijozi — botning asosiy bazasi.

Google Sheets o'rniga ishlatiladi: Drive xotirasiga bog'liq emas, tez,
ikkala bot bir vaqtda yozganda ham to'qnashmaydi.
Jadvallar: sql/bot_schema.sql

Foydalanish:
    from core.db import db
    rows = await db.select("bot_users", id="eq.123")
    await db.upsert("bot_users", {...}, on_conflict="id")
    n = await db.rpc("ad_register", {...})
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp

from .config import settings

logger = logging.getLogger(__name__)


class DBError(Exception):
    pass


class Supabase:
    def __init__(self, url: str, key: str):
        self.base = url.rstrip("/") + "/rest/v1" if url else ""
        self.headers = {"apikey": key, "Content-Type": "application/json"}
        # Eski service_role kaliti (JWT) Bearer sifatida ham yuboriladi;
        # yangi "sb_secret_..." kaliti esa faqat apikey sifatida.
        if key and not key.startswith("sb_"):
            self.headers["Authorization"] = f"Bearer {key}"
        self._session: aiohttp.ClientSession | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.base and self.headers.get("apikey"))

    def _sess(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def request(self, method: str, path: str, params: Any = None,
                      body: Any = None, prefer: str | None = None) -> Any:
        if not self.enabled:
            raise DBError("Baza sozlanmagan: SUPABASE_URL va SUPABASE_SERVICE_KEY kerak")
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        for attempt in range(3):
            try:
                async with self._sess().request(method, f"{self.base}/{path}", params=params,
                                                json=body, headers=headers) as r:
                    text = await r.text()
                    if r.status >= 500 and attempt < 2:
                        await asyncio.sleep(1 + attempt)
                        continue
                    if r.status >= 400:
                        raise DBError(f"{r.status}: {text[:300]}")
                    return json.loads(text) if text else None
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                if attempt == 2:
                    raise DBError(f"ulanish xatosi: {e!r}") from e
                await asyncio.sleep(1 + attempt)

    # ── Qisqa yordamchilar ────────────────────────────────────────────────
    async def select(self, table: str, select: str = "*", order: str | None = None,
                     limit: int | None = None, **filters: str) -> list[dict]:
        """filters: PostgREST shartlari, masalan id="eq.5", day="gte.2026-01-01"."""
        params: dict[str, str] = {"select": select, **filters}
        if order:
            params["order"] = order
        if limit:
            params["limit"] = str(limit)
        return await self.request("GET", table, params) or []

    async def select_all(self, table: str, select: str = "*", order: str | None = None,
                         page: int = 1000, **filters: str) -> list[dict]:
        """Katta jadvallarni sahifalab o'qiydi (PostgREST 1000 qator cheklovi)."""
        out: list[dict] = []
        while True:
            params = {"select": select, "limit": str(page), "offset": str(len(out)), **filters}
            if order:
                params["order"] = order
            chunk = await self.request("GET", table, params) or []
            out.extend(chunk)
            if len(chunk) < page:
                return out

    async def insert(self, table: str, rows: dict | list[dict], returning: bool = False) -> Any:
        return await self.request("POST", table, None, rows,
                                  prefer="return=representation" if returning else "return=minimal")

    async def upsert(self, table: str, rows: dict | list[dict], on_conflict: str,
                     returning: bool = False, ignore: bool = False) -> Any:
        res = "ignore-duplicates" if ignore else "merge-duplicates"
        ret = "return=representation" if returning else "return=minimal"
        return await self.request("POST", table, {"on_conflict": on_conflict}, rows,
                                  prefer=f"resolution={res},{ret}")

    async def update(self, table: str, values: dict, returning: bool = False, **filters: str) -> Any:
        if not filters:
            raise DBError("update filtrsiz chaqirilmaydi")
        return await self.request("PATCH", table, filters, values,
                                  prefer="return=representation" if returning else "return=minimal")

    async def delete(self, table: str, **filters: str) -> None:
        if not filters:
            raise DBError("delete filtrsiz chaqirilmaydi")
        await self.request("DELETE", table, filters)

    async def rpc(self, fn: str, args: dict | None = None) -> Any:
        return await self.request("POST", f"rpc/{fn}", None, args or {})

    async def count(self, table: str, **filters: str) -> int:
        """Qatorlar soni (Content-Range sarlavhasidan, ma'lumot yuklamasdan)."""
        if not self.enabled:
            raise DBError("Baza sozlanmagan")
        headers = {**self.headers, "Prefer": "count=exact", "Range": "0-0"}
        try:
            async with self._sess().get(f"{self.base}/{table}", headers=headers,
                                        params={"select": "*", **filters}) as r:
                if r.status >= 400:
                    raise DBError(f"{r.status}: {(await r.text())[:200]}")
                total = r.headers.get("Content-Range", "*/0").split("/")[-1]
                return int(total) if total.isdigit() else 0
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise DBError(f"ulanish xatosi: {e!r}") from e


db = Supabase(settings.supabase_url, settings.supabase_key)


# ── Kichik kalit-qiymat ombori (bot_kv jadvali) ───────────────────────────
async def kv_get(key: str, default: Any = None) -> Any:
    try:
        rows = await db.select("bot_kv", select="value", key=f"eq.{key}")
        return rows[0]["value"] if rows else default
    except DBError as e:
        logger.warning("kv_get(%s): %s", key, e)
        return default


async def kv_set(key: str, value: Any) -> None:
    await db.upsert("bot_kv", {"key": key, "value": value}, on_conflict="key")
