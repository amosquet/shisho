"""
tools/_common.py - Shared helpers for AI tool handlers.
"""

from __future__ import annotations

import os
import re
from typing import Any

import discord

from utils.discord_helpers import is_user_authorized

_UNSAFE_FILENAME_RE = re.compile(r'[\\/*?:"<>| ]')


async def is_bot_owner(bot: Any, user_id: str) -> bool:
    """Return True if user_id belongs to the bot owner."""
    if not user_id:
        return False

    owner_id_env = os.getenv("OWNER_ID")
    if owner_id_env and str(user_id).strip() == owner_id_env.strip():
        return True

    try:
        uid_int = int(user_id)
        if hasattr(bot, "is_owner"):
            obj = discord.Object(id=uid_int)
            if await bot.is_owner(obj):
                return True
        if getattr(bot, "owner_id", None) == uid_int:
            return True
        if getattr(bot, "owner_ids", None) and uid_int in bot.owner_ids:
            return True
    except Exception:
        pass

    return False


async def is_vault_authorized(bot: Any, user_id: str) -> bool:
    """Return True if user_id is the bot owner or whitelisted for vault access."""
    if not user_id:
        return False

    if await is_bot_owner(bot, user_id):
        return True

    try:
        uid_int = int(user_id)
        if is_user_authorized(uid_int, "VAULT") or is_user_authorized(uid_int, "OBSIDIAN"):
            return True
    except Exception:
        pass

    return False


def safe_filename(name: str, fallback: str = "file") -> str:
    """Sanitize an arbitrary title/name for use as a filename stem."""
    return _UNSAFE_FILENAME_RE.sub("_", str(name or "")).strip("_") or fallback


def attach_out_file(
    context: dict | None,
    filename: str,
    data: bytes,
    content_type: str | None = None,
) -> bool:
    """
    Append an output file entry to context['out_files'] (initializing the list
    if absent). Returns True if attached, False when context is unavailable.
    """
    if context is None or not isinstance(context, dict):
        return False
    entry: dict[str, Any] = {
        "filename": filename,
        "bytes": data,
    }
    if content_type is not None:
        entry["content_type"] = content_type
    context.setdefault("out_files", []).append(entry)
    return True


def parse_bool(
    value: Any,
    default: bool = False,
    *,
    extra_true: tuple[str, ...] = (),
) -> bool:
    """Parse a boolean tool argument from bool/str/int values."""
    if value is None:
        return default
    if isinstance(value, str):
        truthy = ("true", "1", "yes", *extra_true)
        return value.strip().lower() in truthy
    return bool(value)


def get_context_guild(context: dict | None) -> Any:
    """Resolve the active Discord guild from a tool execution context."""
    if not context or not isinstance(context, dict):
        return None
    msg = context.get("message")
    if msg and getattr(msg, "guild", None):
        return msg.guild
    interaction = context.get("interaction")
    if interaction and getattr(interaction, "guild", None):
        return interaction.guild
    return context.get("guild")


def unpack_tool_args(args: Any, user_id: Any, kwargs: dict[str, Any]) -> tuple[dict, Any]:
    """Normalize tool handler (args, user_id) calling conventions."""
    if isinstance(args, str) and isinstance(user_id, dict):
        return user_id, args
    if user_id is None and "user_id" in kwargs:
        user_id = kwargs["user_id"]
    return args or {}, user_id


def get_cog(bot: Any, cog_name: str, label: str | None = None) -> tuple[Any, str | None]:
    """Look up a Discord cog on `bot`, returning (cog, None) or (None, error_message)."""
    if bot is None:
        return None, "Error: Bot instance is required."
    cog = bot.get_cog(cog_name)
    if not cog:
        return None, f"Error: {label or cog_name} cog is unavailable."
    return cog, None
