"""Koordinatalar: Google Maps havolasidan olish, masofa hisoblash."""
from __future__ import annotations

import logging
import re
from math import atan2, cos, radians, sin, sqrt

import aiohttp

logger = logging.getLogger(__name__)

_PATTERNS = [re.compile(p) for p in (
    r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)",
    r"[?&](?:q|ll|query)=(-?\d+\.\d+)(?:,|%2C)\s*(-?\d+\.\d+)",
    r"@(-?\d+\.\d+),(-?\d+\.\d+)",
    r"^\s*(-?\d{1,2}\.\d+)\s*[,; ]\s*(-?\d{1,3}\.\d+)\s*$",      # "40.02, 67.58"
)]
_cache: dict[str, tuple[float, float] | None] = {}


def parse_coords(text: str | None) -> tuple[float, float] | None:
    for p in _PATTERNS:
        m = p.search(text or "")
        if m:
            lat, lng = float(m.group(1)), float(m.group(2))
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                return lat, lng
    return None


async def resolve_coords(text: str | None) -> tuple[float, float] | None:
    """Matn yoki havoladan koordinata. Qisqa havola (maps.app.goo.gl) ochib ko'riladi."""
    text = (text or "").strip()
    if not text:
        return None
    coords = parse_coords(text)
    if coords or not text.startswith("http"):
        return coords
    if text in _cache:
        return _cache[text]
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as s:
            async with s.get(text, allow_redirects=True,
                             timeout=aiohttp.ClientTimeout(total=15)) as r:
                coords = parse_coords(str(r.url)) or parse_coords(await r.text(errors="ignore"))
    except Exception as e:  # noqa: BLE001
        logger.warning("Koordinata olinmadi (%s): %s", text[:60], e)
    _cache[text] = coords
    return coords


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    d_lat, d_lng = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lng / 2) ** 2
    return 6371.0 * 2 * atan2(sqrt(a), sqrt(1 - a))
