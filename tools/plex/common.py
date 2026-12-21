"""Shared formatting, authorization, and monitor session helpers for Plex AI tools."""

from contextlib import asynccontextmanager
from datetime import datetime
import inspect
import os
from typing import AsyncIterator

import discord

from utils.discord_helpers import get_cog_whitelist
from utils.plex import PlexMusicMonitor

def format_duration_mmss(ms: int) -> str:
    total_sec = max(0, int((ms or 0) // 1000))
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


async def _maybe_await(fn, *args, **kwargs):
    """Call fn if callable and await the result only when it is awaitable."""
    if not callable(fn):
        return None
    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return None


def _format_timestamp(ts: int | None) -> str:
    """Format a Unix timestamp as YYYY-MM-DD HH:MM, or empty string if missing/invalid."""
    if ts is None or ts == "" or ts == 0:
        return ""
    try:
        val = int(ts)
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OSError, OverflowError):
        return ""


def _format_video_label(item: dict) -> str:
    """Build a concise human-readable label for a Plex movie, show, season, or episode."""
    if not isinstance(item, dict):
        return "Untitled"
    media_type = str(item.get("media_type") or "").strip().lower()
    title = str(item.get("title") or "").strip()
    show_title = str(item.get("show_title") or "").strip()
    episode_code = str(item.get("episode_code") or "").strip()
    year = item.get("year")
    year_str = f" ({year})" if year else ""

    if media_type == "episode":
        prefix = " ".join(p for p in (show_title, episode_code) if p)
        if prefix and title:
            return f"{prefix} — \"{title}\""
        if prefix:
            return prefix
        return f"\"{title}\"" if title else "Untitled Episode"
    if media_type == "season":
        if show_title and title:
            return f"{show_title} — {title}"
        return show_title or title or "Season"
    if media_type in ("movie", "show"):
        base = f"\"{title}\"" if title else ("Untitled Movie" if media_type == "movie" else "Untitled Show")
        return f"{base}{year_str}"
    return f"\"{title}\"{year_str}" if title else "Untitled"


def _format_video_watch_status(item: dict) -> str:
    """Format watched status string for movies, shows, seasons, and episodes."""
    media_type = str(item.get("media_type") or "").strip().lower()
    if media_type in ("show", "season"):
        leaf_count = int(item.get("leaf_count") or 0)
        viewed_count = int(item.get("viewed_leaf_count") or 0)
        if leaf_count > 0:
            return f"{viewed_count}/{leaf_count} eps watched"
        return "Watched" if item.get("watched") else "Unwatched"
    view_count = int(item.get("view_count") or 0)
    if item.get("watched") or view_count > 0:
        return f"Watched ({view_count}x)" if view_count > 1 else "Watched"
    return "Unwatched"


def _get_monitor(bot) -> tuple[PlexMusicMonitor, bool]:
    api_cog = bot.get_cog("API") if hasattr(bot, "get_cog") else None
    monitor = getattr(api_cog, "plex_monitor", None) if api_cog else None
    if monitor is not None:
        return monitor, False
    return PlexMusicMonitor(), True


@asynccontextmanager
async def _monitor_session(bot) -> AsyncIterator[PlexMusicMonitor]:
    """Yield the shared API cog monitor or a temporary one closed on exit."""
    monitor, owns_monitor = _get_monitor(bot)
    try:
        yield monitor
    finally:
        if owns_monitor:
            await monitor.close()


async def _is_authorized_plex_admin(bot, user_id: str) -> bool:
    """Checks if the user is authorized to perform mutating Plex actions."""
    if not user_id:
        return False
    owner_id_env = os.getenv("OWNER_ID", "").strip()
    if owner_id_env and str(user_id).strip() == owner_id_env:
        return True
    try:
        uid_int = int(user_id)
        bot_owner = getattr(bot, "owner_id", None)
        if bot_owner is not None and uid_int == bot_owner:
            return True
        if getattr(bot, "owner_ids", None) and uid_int in bot.owner_ids:
            return True
        if hasattr(bot, "is_owner"):
            obj = discord.Object(id=uid_int)
            if await bot.is_owner(obj):
                return True

        if uid_int in get_cog_whitelist("PLEX"):
            return True
    except Exception:
        pass
    return False
