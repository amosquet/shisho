"""Conversation context builders: mentions, references, turns, history, and thread detection."""

import re
from datetime import datetime

import discord
from google.genai import types

from .attachments import extract_message_parts
from .prompts import IGNORED_BOT_MESSAGE_PREFIXES

CONCIERGE_THREAD_PREFIXES = (
    "Recommend: ",
    "Recommendations: ",
    "Movie Concierge: ",
)

CONCIERGE_STARTER_PREFIXES = (
    "!movie",
    "!movierecommend",
    "!movierec",
)

CONCIERGE_STARTER_MARKERS = (
    "**Recommendations:**",
    "**Book Recommendations**",
    "**Movie Recommendations:**",
    "**Movie Recommendations**",
)


def is_concierge_thread(thread: discord.Thread) -> bool:
    """Return True if a thread belongs to book or movie concierge features."""
    name = getattr(thread, "name", "") or ""
    return name.startswith(CONCIERGE_THREAD_PREFIXES)


def strip_bot_mentions(text: str, message: discord.Message, bot_user) -> str:
    """Remove bot @name, server @nickname, and raw <@id> mentions from text."""
    result = (text or "").strip()
    if not bot_user:
        return result

    bot_name = getattr(bot_user, "name", "")
    if isinstance(bot_name, str) and bot_name:
        result = re.sub(
            rf"@{re.escape(bot_name)}(?:\b|\s+|$)",
            "",
            result,
            flags=re.IGNORECASE,
        ).strip()

    guild = getattr(message, "guild", None)
    me = getattr(guild, "me", None) if guild else None
    nick = getattr(me, "nick", None) if me else None
    if isinstance(nick, str) and nick:
        result = re.sub(
            rf"@{re.escape(nick)}(?:\b|\s+|$)",
            "",
            result,
            flags=re.IGNORECASE,
        ).strip()

    bot_id = getattr(bot_user, "id", None)
    if bot_id:
        result = re.sub(rf"<@!?{bot_id}>", "", result).strip()

    return result


async def resolve_referenced_message(
    bot,
    message: discord.Message,
    *,
    channel: discord.abc.Messageable | None = None,
    require_attr: str = "clean_content",
    log_errors: bool = False,
) -> discord.Message | None:
    """Resolve a message's reference, including cross-channel lookups."""
    reference = getattr(message, "reference", None)
    ref_id = getattr(reference, "message_id", None) if reference else None
    if not ref_id:
        return None

    deleted_type = getattr(discord, "DeletedReferencedMessage", type(None))
    resolved = getattr(reference, "resolved", None)
    if isinstance(resolved, discord.Message) or (
        resolved is not None
        and hasattr(resolved, require_attr)
        and not isinstance(resolved, deleted_type)
    ):
        return resolved

    try:
        ref_channel = channel or getattr(message, "channel", None)
        ref_channel_id = getattr(reference, "channel_id", None)
        if (
            bot is not None
            and ref_channel_id
            and ref_channel_id != getattr(ref_channel, "id", None)
        ):
            ref_channel = bot.get_channel(ref_channel_id) or await bot.fetch_channel(
                ref_channel_id
            )
        if ref_channel and hasattr(ref_channel, "fetch_message"):
            ref_msg = await ref_channel.fetch_message(ref_id)
        else:
            ref_msg = None
    except Exception as e:
        if log_errors:
            print(f"Could not fetch referenced message {ref_id}: {e}")
        return None

    if (
        not ref_msg
        or isinstance(ref_msg, deleted_type)
        or not hasattr(ref_msg, require_attr)
    ):
        return None
    return ref_msg


def _prefix_text_parts(
    parts: list[types.Part],
    prefix: str,
    *,
    empty_text_fallback: str | None = None,
    insert_if_no_text_and_parts: bool = False,
) -> list[types.Part]:
    """Prefix every text part with a speaker/context label."""
    new_parts: list[types.Part] = []
    has_text = False
    for p in parts:
        if hasattr(p, "text") and p.text is not None:
            has_text = True
            new_parts.append(types.Part.from_text(text=f"{prefix}: {p.text}"))
        else:
            new_parts.append(p)

    if not has_text:
        if empty_text_fallback is not None:
            new_parts.insert(0, types.Part.from_text(text=empty_text_fallback))
        elif insert_if_no_text_and_parts and parts:
            new_parts.insert(0, types.Part.from_text(text=prefix))
    return new_parts


def _author_label(author, *, include_id: bool = False) -> str:
    author_name = getattr(author, "display_name", "User")
    author_handle = getattr(author, "name", "")
    author_id = getattr(author, "id", "")
    if include_id:
        id_info = f", ID: {author_id}" if author_id else ""
        handle_info = f" (@{author_handle}{id_info})" if author_handle else ""
    else:
        handle_info = f" (@{author_handle})" if author_handle else ""
    return f"{author_name}{handle_info}"


def _bot_message_to_turn(msg: discord.Message, bot_user) -> dict | None:
    """Convert a bot message into a model/user turn, filtering known error/status noise."""
    content = msg.clean_content.strip()
    if not content:
        return None
    if bot_user and msg.author.id == bot_user.id:
        if content.startswith(IGNORED_BOT_MESSAGE_PREFIXES):
            return None
        return {"role": "model", "parts": [types.Part.from_text(text=content)]}

    display_name = getattr(msg.author, "display_name", "Bot")
    return {
        "role": "user",
        "parts": [types.Part.from_text(text=f"[{display_name} (Bot)]: {content}")],
    }


def consolidate_turns(raw_turns: list[dict]) -> list[types.Content]:
    """Merge consecutive same-role turns and ensure conversation starts and ends with user."""
    if not raw_turns:
        return []

    filtered = [t for t in raw_turns if t.get("parts")]
    if not filtered:
        return []

    merged: list[dict] = []
    for turn in filtered:
        if merged and merged[-1]["role"] == turn["role"]:
            merged[-1]["parts"].extend(turn["parts"])
        else:
            merged.append({"role": turn["role"], "parts": list(turn["parts"])})

    if merged and merged[0]["role"] == "model":
        merged.insert(
            0,
            {
                "role": "user",
                "parts": [
                    types.Part.from_text(text="[Continuing previous conversation]")
                ],
            },
        )

    while merged and merged[0]["role"] != "user":
        merged.pop(0)

    while merged and merged[-1]["role"] != "user":
        merged.pop()

    if not merged:
        return []

    return [types.Content(role=t["role"], parts=t["parts"]) for t in merged]


def _message_sort_key(msg: discord.Message):
    created = getattr(msg, "created_at", None)
    if isinstance(created, datetime):
        return (1, created.timestamp())
    if isinstance(created, (int, float)):
        return (1, float(created))
    if isinstance(created, str):
        return (1, created)
    msg_id = getattr(msg, "id", None)
    if isinstance(msg_id, int):
        return (2, float(msg_id))
    if isinstance(msg_id, str) and msg_id.isdigit():
        return (2, float(msg_id))
    return (3, 0.0)


async def build_reply_chain_contents(
    bot,
    client,
    message: discord.Message,
    *,
    attachments_out: list[dict] | None = None,
    cached_history: list[discord.Message] | None = None,
) -> list[types.Content]:
    """Build multi-turn Content list from the reply chain and recent channel history."""
    chain: list[discord.Message] = [message]
    visited_ids: set[int] = {message.id}
    curr_msg = message
    max_depth = 15

    while (
        curr_msg.reference
        and curr_msg.reference.message_id
        and len(chain) <= max_depth
    ):
        ref_id = curr_msg.reference.message_id
        if ref_id in visited_ids:
            break
        visited_ids.add(ref_id)

        ref_msg = await resolve_referenced_message(
            bot, curr_msg, require_attr="clean_content", log_errors=True
        )
        if not ref_msg:
            break

        chain.append(ref_msg)
        curr_msg = ref_msg

    primary_ref_msg = chain[1] if len(chain) > 1 else None

    recent_history: list[discord.Message] = []
    if cached_history is not None:
        recent_history = [
            m for m in cached_history if getattr(m, "id", None) != message.id
        ][:15]
    elif hasattr(message.channel, "history"):
        try:
            recent_history = [
                m async for m in message.channel.history(limit=15, before=message)
            ]
        except Exception as e:
            print(f"Could not fetch channel history for reply: {e}")

    all_msgs_dict: dict[int, discord.Message] = {}
    for m in recent_history:
        if hasattr(m, "id"):
            all_msgs_dict[m.id] = m
    for m in chain:
        if hasattr(m, "id"):
            all_msgs_dict[m.id] = m

    sorted_msgs = sorted(all_msgs_dict.values(), key=_message_sort_key)

    raw_turns: list[dict] = []
    for msg in sorted_msgs:
        if getattr(msg.author, "bot", False):
            turn = _bot_message_to_turn(msg, bot.user)
            if turn:
                raw_turns.append(turn)
            continue

        curr_atts_out = attachments_out if msg.id == message.id else None
        parts = await extract_message_parts(
            client,
            bot.user,
            msg,
            is_prefix=False,
            attachments_out=curr_atts_out,
            force_stage=True,
            mention_stripper=strip_bot_mentions,
        )

        if msg.id == message.id:
            author_name = getattr(msg.author, "display_name", "User")
            ref_author_name = (
                getattr(primary_ref_msg.author, "display_name", "the user")
                if primary_ref_msg and hasattr(primary_ref_msg, "author")
                else "the user"
            )
            prefix = f"[{author_name} (replying to {ref_author_name})]"
            parts = _prefix_text_parts(
                parts,
                prefix,
                empty_text_fallback=(
                    f"{prefix}: [Tagged @Shisho in reply to the referenced message "
                    "to determine correct course of action]"
                ),
            )
        elif primary_ref_msg and msg.id == primary_ref_msg.id:
            prefix = f"[Referenced Message from {_author_label(msg.author, include_id=True)}]"
            parts = _prefix_text_parts(
                parts, prefix, insert_if_no_text_and_parts=True
            )
        else:
            prefix = f"[{_author_label(msg.author)}]"
            parts = _prefix_text_parts(parts, prefix)

        if parts:
            raw_turns.append({"role": "user", "parts": parts})

    return consolidate_turns(raw_turns)


async def fetch_thread_starter(thread: discord.Thread) -> discord.Message | None:
    """Return a thread's starter message, fetching from its parent channel if uncached."""
    starter_msg = thread.starter_message
    if not starter_msg and thread.parent and hasattr(thread.parent, "fetch_message"):
        try:
            starter_msg = await thread.parent.fetch_message(thread.id)
        except Exception:
            starter_msg = None
    return starter_msg


async def build_channel_contents(
    bot,
    client,
    channel: discord.Thread | discord.DMChannel | discord.abc.Messageable,
    *,
    additional_parts: list[types.Part] | str | None = None,
    limit: int = 15,
    attachments_out: list[dict] | None = None,
    cached_history: list[discord.Message] | None = None,
) -> list[types.Content]:
    """Build multi-turn Content list from a thread/DM/channel's recent history."""
    raw_turns: list[dict] = []

    if isinstance(channel, discord.Thread):
        starter_msg = await fetch_thread_starter(channel)
        if starter_msg:
            if starter_msg.author.id == bot.user.id:
                content = starter_msg.clean_content.strip()
                match = re.search(
                    r"\*\*(?:Question|Ask):\*\*\s*(.+)",
                    content,
                    re.DOTALL | re.IGNORECASE,
                )
                if match:
                    raw_turns.append(
                        {
                            "role": "user",
                            "parts": [types.Part.from_text(text=match.group(1).strip())],
                        }
                    )
                elif content:
                    raw_turns.append(
                        {
                            "role": "model",
                            "parts": [types.Part.from_text(text=content)],
                        }
                    )
            else:
                user_parts = await extract_message_parts(
                    client,
                    bot.user,
                    starter_msg,
                    is_prefix=True,
                    attachments_out=None,
                    force_stage=True,
                    mention_stripper=strip_bot_mentions,
                )
                if user_parts:
                    prefix = f"[{_author_label(starter_msg.author)}]"
                    raw_turns.append(
                        {"role": "user", "parts": _prefix_text_parts(user_parts, prefix)}
                    )

    try:
        if cached_history is not None:
            recent_msgs = list(cached_history[:limit])
        else:
            recent_msgs = [m async for m in channel.history(limit=limit)]
        recent_msgs.reverse()

        for msg in recent_msgs:
            if getattr(msg.author, "bot", False):
                turn = _bot_message_to_turn(msg, bot.user)
                if turn:
                    raw_turns.append(turn)
            else:
                user_parts = await extract_message_parts(
                    client,
                    bot.user,
                    msg,
                    is_prefix=True,
                    attachments_out=None,
                    force_stage=True,
                    mention_stripper=strip_bot_mentions,
                )
                if user_parts:
                    prefix = f"[{_author_label(msg.author)}]"
                    raw_turns.append(
                        {"role": "user", "parts": _prefix_text_parts(user_parts, prefix)}
                    )
    except Exception as e:
        print(f"Error reading channel history: {e}")

    if additional_parts:
        if isinstance(additional_parts, str):
            clean_add = additional_parts.strip()
            if clean_add:
                raw_turns.append(
                    {"role": "user", "parts": [types.Part.from_text(text=clean_add)]}
                )
        elif isinstance(additional_parts, list) and additional_parts:
            raw_turns.append({"role": "user", "parts": list(additional_parts)})

    return consolidate_turns(raw_turns)


async def is_ai_chat_thread(
    bot, thread: discord.Thread, active_threads: set[int]
) -> bool:
    """Return True if a thread is an active AI chat thread (excluding concierge threads)."""
    if is_concierge_thread(thread):
        return False

    if thread.id in active_threads:
        return True

    if thread.name.startswith("Ask: ") or thread.name.startswith("Gemini: "):
        active_threads.add(thread.id)
        return True

    starter_msg = await fetch_thread_starter(thread)
    if starter_msg:
        clean_starter = starter_msg.clean_content
        if (
            clean_starter.startswith("!recommend")
            or clean_starter.lower().startswith(CONCIERGE_STARTER_PREFIXES)
            or any(marker in clean_starter for marker in CONCIERGE_STARTER_MARKERS)
        ):
            return False

        if starter_msg.author.id == bot.user.id and (
            "**Question:**" in clean_starter or "**Ask:**" in clean_starter
        ):
            active_threads.add(thread.id)
            return True
        if clean_starter.startswith("!ask"):
            active_threads.add(thread.id)
            return True

    try:
        async for msg in thread.history(limit=20):
            if bot.user and msg.author.id == bot.user.id:
                active_threads.add(thread.id)
                return True
    except Exception:
        pass

    return False
