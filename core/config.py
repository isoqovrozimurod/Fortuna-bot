"""Barcha sozlamalar shu yerda — env o'zgaruvchilar faqat shu fayldan o'qiladi.

Bir xil kod ikki joyda ishlaydi:
  * @fortunakredit_bot — render.com
  * @gallaorol_fbbot   — koyeb.com
Farq faqat env o'zgaruvchilarida (BOT_TOKEN, FEATURES va h.k.).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TZ = ZoneInfo("Asia/Tashkent")


def _int(name: str, default: int = 0) -> int:
    try:
        return int(str(os.getenv(name, default)).strip() or default)
    except ValueError:
        return default


def _ids(name: str) -> frozenset[int]:
    out = set()
    for part in (os.getenv(name) or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return frozenset(out)


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")

    # ── Rollar ────────────────────────────────────────────────────────────
    admin_id: int = _int("ADMIN_ID")            # Bosh admin (hamma huquq)
    # Qo'shimcha adminlar (ixtiyoriy, vergul bilan): ADMINS=111,222
    extra_admins: frozenset[int] = field(default_factory=lambda: _ids("ADMINS"))
    job_id: int = _int("JOB_ID")                # Scoring huquqi bor xodim
    kassa_boss_id: int = _int("BOSS_ID") or _int("KASSA_BOSS_ID")  # Boshliq: kuzatadi, reklama rejasi yo'q
    group_id: int = _int("GROUP_ID")            # Reklama nazorati guruhi

    # ── Media ombori (yopiq Telegram kanal) ──────────────────────────────
    media_channel_id: int = _int("MEDIA_CHANNEL_ID")

    # ── Majburiy obuna — doimiy kanal ────────────────────────────────────
    permanent_channel: str = os.getenv("PERMANENT_CHANNEL", "@isoqovrozimurod_blog")
    ad_channel_link: str = os.getenv("AD_CHANNEL_LINK", "https://t.me/FORTUNABIZNES_GALLAOROL")

    # ── Supabase (asosiy baza) ───────────────────────────────────────────
    supabase_url: str = os.getenv("SUPABASE_URL") or os.getenv("VITE_SUPABASE_URL", "")
    supabase_key: str = os.getenv("SUPABASE_SERVICE_KEY", "")

    # ── #eski: Upstash Redis — ishlatilmaydi, qulf Supabase bot_locks jadvalida ──
    redis_url: str = os.getenv("UPSTASH_REDIS_REST_URL", "")
    redis_token: str = os.getenv("UPSTASH_REDIS_REST_TOKEN", "")

    port: int = _int("PORT", 8000)
    instance_id: str = (os.getenv("KOYEB_DEPLOYMENT_ID") or os.getenv("RENDER_INSTANCE_ID")
                        or str(os.getpid()))

    # Ikkala bot uchun UMUMIY rejali ishlar (reklama nazorati, tug'ilgan kun
    # tabrigi) — faqat bitta deploymentda ishlashi kerak. Bo'sh bo'lsa,
    # umumiy qulfni (bot_locks) birinchi olgan bot bajaradi.
    #   SHARED_JOBS=1 — shu deployment bajaradi, 0 — hech qachon bajarmaydi.
    shared_jobs: str = os.getenv("SHARED_JOBS", "").strip()

    @property
    def admins(self) -> frozenset[int]:
        return frozenset({self.admin_id} | self.extra_admins) - {0}


settings = Settings()
