"""Koordinatalar: Google Maps havolasidan olish, masofa hisoblash."""
from __future__ import annotations

import logging
import re
from math import atan2, cos, radians, sin, sqrt

import aiohttp
from yarl import URL

logger = logging.getLogger(__name__)

_PATTERNS = [re.compile(p) for p in (
    r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)",
    r"[?&](?:q|ll|query)=(-?\d+\.\d+)(?:,|%2C)\s*(-?\d+\.\d+)",
    r"@(-?\d+\.\d+),(-?\d+\.\d+)",
    r"^\s*(-?\d{1,2}\.\d+)\s*[,; ]\s*(-?\d{1,3}\.\d+)\s*$",      # "40.02, 67.58"
)]
_cache: dict[str, tuple[float, float] | None] = {}

# Server faqat Google Maps havolasini ochadi: boshqa (shu jumladan ichki) manzillarga so'rov ketmaydi
_HOSTS = ("goo.gl", "google.com", "google.ru", "google.co.uz")
_MAX_HOPS, _MAX_BYTES = 6, 3 * 1024 * 1024


def parse_coords(text: str | None) -> tuple[float, float] | None:
    for p in _PATTERNS:
        m = p.search(text or "")
        if m:
            lat, lng = float(m.group(1)), float(m.group(2))
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                return lat, lng
    return None


def is_map_url(url: URL) -> bool:
    host = (url.host or "").lower()
    return (url.scheme in ("http", "https") and url.port in (80, 443)
            and any(host == h or host.endswith("." + h) for h in _HOSTS))


async def _open(url: URL) -> tuple[float, float] | None:
    """Havolani qadam-baqadam ochadi: har bir yo'naltirish manzili ham tekshiriladi."""
    async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"},
                                     timeout=aiohttp.ClientTimeout(total=15)) as s:
        for _ in range(_MAX_HOPS):
            if coords := parse_coords(str(url)):
                return coords
            if not is_map_url(url):
                logger.warning("Google Maps havolasi emas, ochilmadi: %s", url.host)
                return None
            async with s.get(url, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                    url = url.join(URL(r.headers["Location"]))
                    continue
                body = bytearray()
                async for chunk in r.content.iter_chunked(64 * 1024):
                    body += chunk
                    if len(body) >= _MAX_BYTES:
                        break
                return parse_coords(body.decode(r.charset or "utf-8", "ignore"))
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
        coords = await _open(URL(text))
    except Exception as e:  # noqa: BLE001
        logger.warning("Koordinata olinmadi (%s): %s", text[:60], e)
    _cache[text] = coords
    return coords


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    d_lat, d_lng = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lng / 2) ** 2
    return 6371.0 * 2 * atan2(sqrt(a), sqrt(1 - a))
