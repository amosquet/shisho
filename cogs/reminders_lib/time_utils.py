"""Timezone, parsing, and formatting utilities for Shisho reminders."""

from datetime import datetime, timezone
from typing import Any

import dateparser

DEFAULT_TZ = "US/Eastern"
PB_DATETIME_FMT = "%Y-%m-%d %H:%M:%S.%fZ"

TZ_MAP: dict[str, str] = {
    "jp": "Asia/Tokyo",
    "fr": "Europe/Paris",
    "uk": "Europe/London",
    "de": "Europe/Berlin",
    "us": "US/Eastern",
    "est": "US/Eastern",
    "edt": "US/Eastern",
    "california": "US/Pacific",
    "ca": "US/Pacific",
    "pt": "US/Pacific",
    "pst": "US/Pacific",
    "pdt": "US/Pacific",
    "chicago": "US/Central",
    "il": "US/Central",
    "ct": "US/Central",
    "cst": "US/Central",
    "cdt": "US/Central",
}


def resolve_tz(user_tz: str | None) -> str:
    """Resolve shorthand timezone aliases to IANA/dateparser timezone names."""
    if not user_tz:
        return DEFAULT_TZ
    return TZ_MAP.get(user_tz.lower(), user_tz)


def parse_remind_at(remind_at_val: Any) -> datetime | None:
    """Parse various datetime representations into a UTC-aware datetime."""
    if not remind_at_val:
        return None
    if isinstance(remind_at_val, datetime):
        if remind_at_val.tzinfo is None:
            return remind_at_val.replace(tzinfo=timezone.utc)
        return remind_at_val.astimezone(timezone.utc)
    if isinstance(remind_at_val, str):
        cleaned = remind_at_val.replace("Z", "+00:00").replace(" ", "T")
        try:
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            try:
                return dateparser.parse(
                    remind_at_val,
                    settings={"TO_TIMEZONE": "UTC", "RETURN_AS_TIMEZONE_AWARE": True},
                )
            except Exception:
                return None
    return None


def parse_natural_time(when: str, user_tz: str | None = None) -> datetime | None:
    """Parse a natural-language time expression into a future-preferring UTC datetime."""
    settings = {
        "PREFER_DATES_FROM": "future",
        "TO_TIMEZONE": "UTC",
        "RETURN_AS_TIMEZONE_AWARE": True,
        "TIMEZONE": resolve_tz(user_tz),
    }
    return dateparser.parse(when, settings=settings)


def format_pb_datetime(dt: datetime) -> str:
    """Format a datetime for storage in PocketBase."""
    return dt.strftime(PB_DATETIME_FMT)


def format_reminder_time(
    dt: datetime | None,
    for_discord: bool = True,
    fallback: str = "",
) -> str:
    """Format a UTC datetime for Discord timestamps or plain markdown."""
    if not dt:
        return f"`{fallback}`"
    if for_discord:
        ts = int(dt.timestamp())
        return f"<t:{ts}:F> (<t:{ts}:R>)"
    return f"`{dt.strftime('%Y-%m-%d %H:%M UTC')}`"
