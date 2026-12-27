from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

WEEKDAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


def get_next_daily_reset(
    now_utc: datetime | None = None,
    *,
    reset_hour: int = 1,
    reset_minute: int = 0,
) -> datetime:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    candidate = now.replace(hour=reset_hour, minute=reset_minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def get_next_weekly_reset(
    now_utc: datetime | None = None,
    *,
    reset_hour: int = 1,
    reset_minute: int = 0,
    weekly_weekday: int = 3,
) -> datetime:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    days_ahead = (weekly_weekday - now.weekday()) % 7
    candidate = (now + timedelta(days=days_ahead)).replace(
        hour=reset_hour,
        minute=reset_minute,
        second=0,
        microsecond=0,
    )
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def format_timedelta(delta: timedelta) -> str:
    total_seconds = max(0, int(delta.total_seconds()))
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


_REL_PART_RE = re.compile(r"(\d+)\s*([dhm])", re.IGNORECASE)


def parse_event_time_utc(raw: str, now_utc: datetime | None = None) -> datetime:
    """Parse an absolute UTC timestamp or relative duration (e.g. '3d 5h', '2026-12-31 01:00')."""
    text = raw.strip()
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    # Check relative duration format like "5d", "2d 4h 30m", "12h"
    rel_matches = _REL_PART_RE.findall(text)
    cleaned_rel = _REL_PART_RE.sub("", text).strip()
    if rel_matches and not cleaned_rel:
        days = hours = minutes = 0
        for value_str, unit in rel_matches:
            val = int(value_str)
            u = unit.lower()
            if u == "d":
                days += val
            elif u == "h":
                hours += val
            elif u == "m":
                minutes += val
        target = now + timedelta(days=days, hours=hours, minutes=minutes)
        if target <= now:
            raise ValueError("Duration must be greater than 0.")
        return target

    # Try absolute UTC formats
    cleaned = text.upper().removesuffix("UTC").strip()
    formats = [
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
            if fmt in ("%Y-%m-%d", "%d/%m/%Y"):
                dt = dt.replace(hour=1, minute=0)
            return dt
        except ValueError:
            continue

    raise ValueError(
        "Could not parse date/duration. Use formats like `2026-12-31 01:00` (UTC) or relative like `3d 5h`."
    )
