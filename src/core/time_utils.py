"""Timezone-aware datetime helpers (UTC & WIB / UTC+7, Python 3.10 compatible)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7), name="WIB")

_COMPACT_TZ_RE = re.compile(r"([+-]\d{2})(\d{2})$")


def now_utc() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def now_wib() -> datetime:
    """Return current timezone-aware WIB (UTC+7) datetime."""
    return datetime.now(WIB)


def format_wib_iso(dt: datetime) -> str:
    """Format a datetime as ISO-8601 WIB string (`YYYY-MM-DDTHH:MM:SS+07:00`)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=WIB)
    return dt.astimezone(WIB).replace(microsecond=0).isoformat()


def parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO-8601 datetime string into a timezone-aware datetime.

    Compatible with Python 3.10: handles trailing 'Z' and compact '+0000'/'-0700'
    offsets returned by Meta/Threads Graph APIs. Naive timestamps default to WIB.
    """
    text = (value or "").strip()
    if not text:
        raise ValueError("Datetime string is empty.")

    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    else:
        text = _COMPACT_TZ_RE.sub(r"\1:\2", text)

    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=WIB)
    return parsed


def extract_iso_week_wib(published_at: str) -> str:
    """Convert an ISO timestamp to a WIB ISO week label (e.g. `2026-W50`)."""
    text = (published_at or "").strip()
    if not text:
        return ""
    try:
        dt = parse_iso_datetime(text).astimezone(WIB)
    except ValueError:
        return ""
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"
