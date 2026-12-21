"""
utils/concierge.py - Shared base cog and helper utilities for AI concierge cogs.
Used by cogs/book_concierge.py and cogs/movie_concierge.py.
"""

import asyncio
import json
import re
from typing import Any, Awaitable, Callable

import discord
from discord.ext import commands
from google.genai import types

from utils.discord_helpers import is_user_authorized, split_message

ERROR_PREFIXES = (
    "Gemini API key is not configured",
    "API Error:",
    "An unexpected error occurred",
    "Gemini is currently experiencing high demand",
)

EMPTY_RESPONSE_MESSAGE = "Received empty response from the Concierge."
MISSING_KEY_PREFIX_MESSAGE = (
    "Gemini API key is not configured. Please set GEMINI_API_KEY in the environment."
)
MISSING_KEY_SLASH_MESSAGE = "Gemini API key is not configured."

_JSON_BLOCK_RE = re.compile(r"```json\s*(\[.*?\])\s*```", re.DOTALL | re.IGNORECASE)
_SUBTITLE_SPLIT_RE = re.compile(r"[:\-–—]")


def generate_thread_name(prompt: str, prefix: str, fallback: str) -> str:
    """Build a Discord thread name capped at 100 chars."""
    clean = " ".join((prompt or "").split())
    max_len = 100 - len(prefix)
    if clean:
        if len(clean) > max_len:
            return prefix + clean[: max_len - 3] + "..."
        return prefix + clean
    return fallback


def normalize_title(title: str, *, strip_year: bool = False) -> str:
    """Normalize a book/movie title for fuzzy deduplication matching."""
    t = (title or "").lower().strip()
    if strip_year:
        t = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", t).strip()
    t = re.sub(r"^(?:the|a|an)\s+", "", t)
    t = re.sub(r"[^\w\s]", "", t)
    return " ".join(t.split())


def is_title_on_list(
    candidate_title: str,
    existing_items: list[dict],
    *,
    strip_year: bool = False,
    candidate_type: str = "",
    normalize_type_fn: Callable[[str], str] | None = None,
    title_key: str = "title",
) -> bool:
    """Check whether a candidate title matches any entry (exact or subtitle-split)."""
    norm_cand = normalize_title(candidate_title, strip_year=strip_year)
    if not norm_cand:
        return False

    cand_main = _SUBTITLE_SPLIT_RE.split(candidate_title)[0]
    norm_cand_main = normalize_title(cand_main, strip_year=strip_year)
    norm_cand_type = (
        normalize_type_fn(candidate_type)
        if candidate_type and normalize_type_fn
        else ""
    )

    for entry in existing_items:
        if not isinstance(entry, dict):
            continue

        if norm_cand_type and normalize_type_fn:
            entry_type_raw = str(
                entry.get("mediaType") or entry.get("media_type") or ""
            ).strip().lower()
            if entry_type_raw and normalize_type_fn(entry_type_raw) != norm_cand_type:
                continue

        existing_title = str(entry.get(title_key) or "")
        norm_existing = normalize_title(existing_title, strip_year=strip_year)
        if not norm_existing:
            continue

        if norm_cand == norm_existing:
            return True

        existing_main = _SUBTITLE_SPLIT_RE.split(existing_title)[0]
        norm_existing_main = normalize_title(existing_main, strip_year=strip_year)

        if (
            norm_cand_main
            and norm_existing_main
            and norm_cand_main == norm_existing_main
        ):
            return True

        if norm_cand_main and norm_cand_main == norm_existing:
            return True

        if norm_existing_main and norm_existing_main == norm_cand:
            return True

    return False


def extract_trailing_json_list(text: str) -> tuple[str, list[Any] | None]:
    """Extract and strip the trailing ```json [...] ``` block from model output."""
    clean_text = text or ""
    matches = list(_JSON_BLOCK_RE.finditer(clean_text))
    if not matches:
        return clean_text, None

    match = matches[-1]
    try:
        parsed = json.loads(match.group(1))
    except json.JSONDecodeError:
        return clean_text, None

    clean_text = clean_text[: match.start()].strip()
    if isinstance(parsed, list):
        return clean_text, parsed
    return clean_text, []


def consolidate_turns(raw_turns: list[dict[str, str]]) -> list[types.Content]:
    """Merge consecutive same-role turns and trim so conversation starts/ends with user."""
    if not raw_turns:
        return []

    filtered = [t for t in raw_turns if t.get("text", "").strip()]
    if not filtered:
        return []

    merged: list[dict[str, str]] = []
    for turn in filtered:
        if merged and merged[-1]["role"] == turn["role"]:
            merged[-1]["text"] += "\n" + turn["text"]
        else:
            merged.append({"role": turn["role"], "text": turn["text"]})

    while merged and merged[0]["role"] != "user":
        merged.pop(0)

    while merged and merged[-1]["role"] != "user":
        merged.pop()

    if not merged:
        return []

    return [
        types.Content(
            role=t["role"], parts=[types.Part.from_text(text=t["text"])]
        )
        for t in merged
    ]


async def fetch_starter_message(thread: discord.Thread) -> discord.Message | None:
    """Return a thread's starter message, fetching it from the parent channel if needed."""
    starter_msg = thread.starter_message
    if not starter_msg and thread.parent and hasattr(thread.parent, "fetch_message"):
        try:
            starter_msg = await thread.parent.fetch_message(thread.id)
        except Exception:
            starter_msg = None
    return starter_msg


async def build_thread_contents(
    thread: discord.Thread,
    bot_user: Any,
    starter_re: re.Pattern[str],
    starter_label: str,
    default_prompt: str,
    strip_prefix_fn: Callable[[str], str],
    extract_fn: Callable[[str], tuple[str, Any]],
    additional_prompt: str | None = None,
) -> list[types.Content]:
    """Convert a concierge Discord thread's history into Gemini Content turns."""
    raw_turns: list[dict[str, str]] = []

    starter_msg = await fetch_starter_message(thread)
    if starter_msg:
        content = starter_msg.clean_content.strip()
        if content:
            if bot_user and starter_msg.author.id == bot_user.id:
                match = starter_re.search(content)
                if match:
                    raw_turns.append({"role": "user", "text": match.group(1).strip()})
                elif starter_label in content:
                    raw_turns.append({"role": "user", "text": default_prompt})
                else:
                    clean_text, _ = extract_fn(content)
                    raw_turns.append({"role": "model", "text": clean_text})
            else:
                clean = strip_prefix_fn(content)
                if clean:
                    raw_turns.append({"role": "user", "text": clean})

    try:
        recent_msgs = [m async for m in thread.history(limit=30)]
        recent_msgs.reverse()
        for msg in recent_msgs:
            content = msg.clean_content.strip()
            if not content:
                continue

            if msg.author.bot:
                if bot_user and msg.author.id == bot_user.id:
                    if content.startswith(ERROR_PREFIXES):
                        continue
                    clean_text, _ = extract_fn(content)
                    raw_turns.append({"role": "model", "text": clean_text})
            else:
                clean = strip_prefix_fn(content)
                if clean:
                    raw_turns.append({"role": "user", "text": clean})
    except Exception as e:
        print(f"Error reading thread history: {e}")

    if additional_prompt:
        clean_add = additional_prompt.strip()
        if clean_add:
            raw_turns.append({"role": "user", "text": clean_add})

    return consolidate_turns(raw_turns)


async def is_concierge_thread(
    thread: discord.Thread,
    name_prefixes: tuple[str, ...],
    starter_cmd_prefixes: tuple[str, ...],
    starter_markers: tuple[str, ...],
    active_threads: set[int],
) -> bool:
    """Return True if a thread belongs to this concierge cog (and cache its id)."""
    if thread.id in active_threads:
        return True

    if thread.name.startswith(name_prefixes):
        active_threads.add(thread.id)
        return True

    starter_msg = await fetch_starter_message(thread)
    if starter_msg:
        sc = starter_msg.clean_content
        if sc.lower().startswith(starter_cmd_prefixes) or any(
            marker in sc for marker in starter_markers
        ):
            active_threads.add(thread.id)
            return True

    return False


async def send_response_chunks(
    sender: Callable[..., Awaitable[Any]],
    clean_text: str,
    view: discord.ui.View | None = None,
) -> None:
    """Send long concierge output in Discord-safe chunks, attaching view to the last."""
    chunks = split_message(clean_text)
    for i, chunk in enumerate(chunks):
        if i == len(chunks) - 1 and view:
            await sender(chunk, view=view)
        else:
            await sender(chunk)


class BaseConciergeCog(commands.Cog):
    """Shared thread lifecycle, authorization, and command-flow base for concierge cogs."""

    COG_NAME: str = ""

    def __init__(self, bot, *, api_key: str | None = None, client: Any = None):
        self.bot = bot
        self.api_key = api_key
        self.client = client
        self.active_threads: set[int] = set()
        self._thread_locks: dict[int, asyncio.Lock] = {}

    def _get_thread_lock(self, thread_id: int) -> asyncio.Lock:
        if thread_id not in self._thread_locks:
            self._thread_locks[thread_id] = asyncio.Lock()
        return self._thread_locks[thread_id]

    def _evict_thread(self, thread_id: int) -> None:
        """Evict a closed or deleted thread from active tracking and idle lock map."""
        self.active_threads.discard(thread_id)
        lock = self._thread_locks.get(thread_id)
        if lock is not None and not lock.locked():
            self._thread_locks.pop(thread_id, None)

    @commands.Cog.listener("on_thread_update")
    async def _on_concierge_thread_update(
        self, before: discord.Thread, after: discord.Thread
    ) -> None:
        if getattr(after, "archived", False) or getattr(after, "locked", False):
            self._evict_thread(after.id)

    @commands.Cog.listener("on_thread_delete")
    async def _on_concierge_thread_delete(self, thread: discord.Thread) -> None:
        self._evict_thread(thread.id)

    def is_user_authorized(self, user_id: int) -> bool:
        return is_user_authorized(user_id, self.COG_NAME)

    def _consolidate_turns(
        self, raw_turns: list[dict[str, str]]
    ) -> list[types.Content]:
        return consolidate_turns(raw_turns)

    async def _run_prefix_flow(
        self,
        ctx: commands.Context,
        query: str,
        *,
        fetch_items_fn: Callable[[str], Awaitable[list[dict]]],
        build_query_fn: Callable[..., Awaitable[str]],
        build_thread_contents_fn: Callable[..., Awaitable[list[types.Content]]],
        generate_fn: Callable[..., Awaitable[tuple[str, Any]]],
        make_view_fn: Callable[[Any], discord.ui.View | None],
        thread_name_fn: Callable[[str], str],
        format_error_fn: Callable[[Exception], str],
        log_label: str,
        extra_kwargs_fn: Callable[[discord.Thread], dict[str, Any]] | None = None,
    ) -> None:
        if not self.is_user_authorized(ctx.author.id):
            return

        if not self.client:
            await ctx.send(MISSING_KEY_PREFIX_MESSAGE)
            return

        user_id_str = str(ctx.author.id)
        user_items = await fetch_items_fn(user_id_str)
        query_str = query.strip() if query else ""

        # Case 1: Inside an existing thread
        if isinstance(ctx.channel, discord.Thread):
            lock = self._get_thread_lock(ctx.channel.id)
            async with lock:
                self.active_threads.add(ctx.channel.id)
                async with ctx.typing():
                    try:
                        extra = extra_kwargs_fn(ctx.channel) if extra_kwargs_fn else {}
                        contents = await build_thread_contents_fn(
                            ctx.channel, additional_prompt=query_str or None
                        )
                        if not contents:
                            contents = query_str or await build_query_fn(
                                user_id_str, user_items, **extra
                            )
                        clean_text, results = await generate_fn(
                            contents, user_id_str, user_items, **extra
                        )
                        if not clean_text:
                            await ctx.send(EMPTY_RESPONSE_MESSAGE)
                            return
                        await send_response_chunks(
                            ctx.send, clean_text, make_view_fn(results)
                        )
                    except Exception as e:
                        await ctx.send(format_error_fn(e))
            return

        # Case 2: Direct Message (Threads not supported in DMs)
        if isinstance(ctx.channel, discord.DMChannel):
            async with ctx.typing():
                try:
                    contents = query_str or await build_query_fn(
                        user_id_str, user_items
                    )
                    clean_text, results = await generate_fn(
                        contents, user_id_str, user_items
                    )
                    if not clean_text:
                        await ctx.send(EMPTY_RESPONSE_MESSAGE)
                        return
                    await send_response_chunks(
                        ctx.send, clean_text, make_view_fn(results)
                    )
                except Exception as e:
                    await ctx.send(format_error_fn(e))
            return

        # Case 3: Guild Text Channel (Create a thread)
        async with ctx.typing():
            try:
                contents = query_str or await build_query_fn(user_id_str, user_items)
                clean_text, results = await generate_fn(
                    contents, user_id_str, user_items
                )
                if not clean_text:
                    await ctx.send(EMPTY_RESPONSE_MESSAGE)
                    return
            except Exception as e:
                await ctx.send(format_error_fn(e))
                return

            thread = None
            if hasattr(ctx.message, "create_thread"):
                try:
                    thread_name = thread_name_fn(query_str)
                    thread = await ctx.message.create_thread(
                        name=thread_name, auto_archive_duration=1440
                    )
                    self.active_threads.add(thread.id)
                except Exception as e:
                    print(f"Failed to create thread for {log_label} prefix command: {e}")
                    thread = None

            target = thread or ctx
            await send_response_chunks(target.send, clean_text, make_view_fn(results))

    async def _run_slash_flow(
        self,
        interaction: discord.Interaction,
        query: str | None,
        *,
        fetch_items_fn: Callable[[str], Awaitable[list[dict]]],
        build_query_fn: Callable[..., Awaitable[str]],
        build_thread_contents_fn: Callable[..., Awaitable[list[types.Content]]],
        generate_fn: Callable[..., Awaitable[tuple[str, Any]]],
        make_view_fn: Callable[[Any], discord.ui.View | None],
        thread_name_fn: Callable[[str], str],
        starter_content_fn: Callable[[str], str],
        format_error_fn: Callable[[Exception], str],
        log_label: str,
        extra_kwargs: dict[str, Any] | None = None,
    ) -> None:
        if not self.client:
            await interaction.response.send_message(
                MISSING_KEY_SLASH_MESSAGE, ephemeral=True
            )
            return

        extra = extra_kwargs or {}
        user_id_str = str(interaction.user.id)
        user_items = await fetch_items_fn(user_id_str)
        query_str = query.strip() if query else ""

        await interaction.response.defer()

        # Case 1: Inside an existing thread
        if isinstance(interaction.channel, discord.Thread):
            lock = self._get_thread_lock(interaction.channel.id)
            async with lock:
                self.active_threads.add(interaction.channel.id)
                try:
                    contents = await build_thread_contents_fn(
                        interaction.channel, additional_prompt=query_str or None
                    )
                    if not contents:
                        contents = query_str or await build_query_fn(
                            user_id_str, user_items, **extra
                        )
                    clean_text, results = await generate_fn(
                        contents, user_id_str, user_items, **extra
                    )
                    if not clean_text:
                        await interaction.followup.send(EMPTY_RESPONSE_MESSAGE)
                        return
                    await send_response_chunks(
                        interaction.followup.send, clean_text, make_view_fn(results)
                    )
                except Exception as e:
                    await interaction.followup.send(format_error_fn(e))
            return

        # Case 2: DM Channel (no threads)
        if isinstance(interaction.channel, discord.DMChannel):
            try:
                contents = query_str or await build_query_fn(
                    user_id_str, user_items, **extra
                )
                clean_text, results = await generate_fn(
                    contents, user_id_str, user_items, **extra
                )
                if not clean_text:
                    await interaction.followup.send(EMPTY_RESPONSE_MESSAGE)
                    return
                await send_response_chunks(
                    interaction.followup.send, clean_text, make_view_fn(results)
                )
            except Exception as e:
                await interaction.followup.send(format_error_fn(e))
            return

        # Case 3: Guild Text Channel (Create a thread)
        try:
            contents = query_str or await build_query_fn(
                user_id_str, user_items, **extra
            )
            clean_text, results = await generate_fn(
                contents, user_id_str, user_items, **extra
            )
            if not clean_text:
                await interaction.followup.send(EMPTY_RESPONSE_MESSAGE)
                return
        except Exception as e:
            await interaction.followup.send(format_error_fn(e))
            return

        thread = None
        try:
            starter_content = starter_content_fn(query_str)
            msg = await interaction.followup.send(starter_content, wait=True)
            if msg and hasattr(msg, "create_thread"):
                thread_name = thread_name_fn(query_str)
                thread = await msg.create_thread(
                    name=thread_name, auto_archive_duration=1440
                )
                self.active_threads.add(thread.id)
        except Exception as e:
            print(f"Failed to create thread for slash {log_label} command: {e}")
            thread = None

        sender = thread.send if thread else interaction.followup.send
        await send_response_chunks(sender, clean_text, make_view_fn(results))

    async def _run_thread_message_flow(
        self,
        message: discord.Message,
        *,
        is_concierge_thread_fn: Callable[[discord.Thread], Awaitable[bool]],
        fetch_items_fn: Callable[[str], Awaitable[list[dict]]],
        build_thread_contents_fn: Callable[..., Awaitable[list[types.Content]]],
        generate_fn: Callable[..., Awaitable[tuple[str, Any]]],
        make_view_fn: Callable[[Any], discord.ui.View | None],
        format_error_fn: Callable[[Exception], str],
        extra_kwargs_fn: Callable[[discord.Thread], dict[str, Any]] | None = None,
    ) -> None:
        if message.author.bot:
            return
        if not isinstance(message.channel, discord.Thread):
            return
        if message.content.startswith("!"):
            return
        if not await is_concierge_thread_fn(message.channel):
            return
        if not self.is_user_authorized(message.author.id):
            return
        if not self.client:
            return

        content = message.clean_content.strip()
        if not content:
            return

        user_id_str = str(message.author.id)
        user_items = await fetch_items_fn(user_id_str)

        lock = self._get_thread_lock(message.channel.id)
        async with lock:
            async with message.channel.typing():
                try:
                    extra = extra_kwargs_fn(message.channel) if extra_kwargs_fn else {}
                    contents = await build_thread_contents_fn(message.channel)
                    if not contents:
                        return
                    clean_text, results = await generate_fn(
                        contents, user_id_str, user_items, **extra
                    )
                    if not clean_text:
                        await message.channel.send(EMPTY_RESPONSE_MESSAGE)
                        return
                    await send_response_chunks(
                        message.channel.send, clean_text, make_view_fn(results)
                    )
                except Exception as e:
                    await message.channel.send(format_error_fn(e))
