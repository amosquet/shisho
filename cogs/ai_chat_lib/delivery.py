"""Response delivery, thread naming/creation, unified Thread/DM/Guild routing, and preference reset."""

import io
import re
from collections.abc import Awaitable, Callable

import discord

from utils.db import clear_user_instructions, get_discord_user_id, run_in_executor
from utils.discord_helpers import render_footer, split_message
from utils.llm import format_gemini_error

from .attachments import classify_message_attachments
from .prompts import MSG_EMPTY_RESPONSE, UserInstructionsCache, clean_discord_id


def should_create_thread(prompt: str, text: str, chunks: list[str]) -> bool:
    """Return True if a guild response should open a new Discord thread."""
    prompt_lower = (prompt or "").lower()
    if (
        re.search(
            r"\b(make|create|start|open|put|post|in)\s+(?:a\s+)?thread\b|\b(new\s+thread|to\s+a\s+thread)\b",
            prompt_lower,
        )
        or "thread" in prompt_lower
    ):
        return True
    if len(chunks) > 1 or len(text) > 400:
        return True
    return False


def generate_thread_name(prompt: str) -> str:
    """Generate a Discord-safe thread title prefixed with 'Ask: '."""
    clean = " ".join(prompt.split())
    clean = re.sub(
        r"^(?:please\s+)?(?:make|create|start|open|put|post)\s+(?:a\s+)?thread\s+(?:with|about|for|on|using)?\s*",
        "",
        clean,
        flags=re.IGNORECASE,
    ).strip()
    prefix = "Ask: "
    max_len = 100 - len(prefix)
    if len(clean) > max_len:
        return prefix + clean[: max_len - 3] + "..."
    if clean:
        return prefix + clean
    return "Ask: Gemini Chat"


def default_thread_title(
    prompt: str, attachments, *, mode: str = "memo"
) -> str:
    """Return the prompt text or an attachment-based default thread title."""
    clean = (prompt or "").strip()
    if clean:
        return clean
    flags = classify_message_attachments(attachments)
    if mode == "chat":
        if flags["has_excel"]:
            return "Spreadsheet Chat"
        if flags["has_image"]:
            return "Image Chat"
        if flags["has_document"]:
            return "Document Chat"
        return "AI Chat"
    if flags["has_excel"]:
        return "Spreadsheet Memo"
    if flags["has_image"]:
        return "Image Memo"
    if flags["has_document"]:
        return "Document Memo"
    return "Audio Memo"


def append_telemetry_footer(text: str, telemetry: dict | None) -> str:
    """Append formatted telemetry footer (duration, tokens, tool calls) when available."""
    full_text = text.rstrip()
    if telemetry:
        footer = render_footer(
            duration_s=telemetry.get("duration_s"),
            total_tokens=telemetry.get("total_tokens"),
            tool_calls=telemetry.get("tool_calls", 0),
        )
        if footer:
            return f"{full_text}\n\n{footer}"
    return full_text


def files_from_context(exec_context: dict) -> list[discord.File]:
    """Convert raw output file dicts from exec_context into discord.File objects."""
    return [
        discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
        for f in exec_context.get("out_files", [])
    ]


def build_exec_context(
    att_context: dict[str, list[dict]],
    *,
    channel,
    guild=None,
    message: discord.Message | None = None,
    interaction: discord.Interaction | None = None,
) -> dict:
    """Build the tool execution context dictionary shared across all entry points."""
    ctx = {
        "attachments": att_context["attachments"],
        "current_attachments": att_context["current_attachments"],
        "reply_attachments": att_context["reply_attachments"],
        "history_attachments": att_context["history_attachments"],
        "guild": guild,
        "channel": channel,
        "out_files": [],
    }
    if message is not None:
        ctx["message"] = message
    if interaction is not None:
        ctx["interaction"] = interaction
    return ctx


async def fetch_channel_history(channel, limit: int = 15) -> list[discord.Message] | None:
    """Safely fetch recent channel messages for caching across context/attachment gathering."""
    if not hasattr(channel, "history"):
        return None
    try:
        return [m async for m in channel.history(limit=limit)]
    except Exception:
        return None


async def send_ack_message(
    channel, *, reply_target=None, direct_send: bool = False
) -> discord.Message | None:
    """Send an immediate 'Working on it...' acknowledgment message."""
    if direct_send or reply_target is None:
        try:
            return await channel.send("Working on it...")
        except Exception:
            return None
    try:
        return await reply_target.reply("Working on it...")
    except Exception:
        try:
            return await channel.send("Working on it...")
        except Exception:
            return None


async def _delete_quietly(msg: discord.Message | None) -> None:
    if msg:
        try:
            await msg.delete()
        except Exception:
            pass


async def _send_chunks_with_files(send_fn, chunks: list[str], discord_files: list[discord.File]) -> None:
    for i, chunk in enumerate(chunks):
        if i == 0 and discord_files:
            await send_fn(chunk, files=discord_files)
        else:
            await send_fn(chunk)


async def deliver_response(
    channel: discord.abc.Messageable,
    text: str,
    *,
    ack_msg: discord.Message | None = None,
    discord_files: list[discord.File] | None = None,
    reply_to: discord.Message | None = None,
    telemetry: dict | None = None,
    out_files: list[dict] | None = None,
) -> list[discord.Message]:
    """
    Deliver an AI response to a Discord channel or thread.
    Edits ack_msg in-place for the first chunk when provided, sends overflow chunks,
    and deletes ack_msg when text is empty or '[NO_ACTION]'.
    """
    if not text or text.strip() == "[NO_ACTION]":
        await _delete_quietly(ack_msg)
        return []

    full_text = append_telemetry_footer(text, telemetry)
    chunks = split_message(full_text) or ["Done."]

    sent_messages: list[discord.Message] = []
    files_to_send = list(discord_files) if discord_files else []
    if out_files:
        for f in out_files:
            if isinstance(f, dict) and "bytes" in f and "filename" in f:
                if not any(
                    getattr(df, "filename", None) == f["filename"]
                    for df in files_to_send
                ):
                    files_to_send.append(
                        discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                    )
            elif isinstance(f, discord.File) and f not in files_to_send:
                files_to_send.append(f)

    async def _send_first():
        if reply_to and hasattr(reply_to, "reply"):
            if files_to_send:
                return await reply_to.reply(chunks[0], files=files_to_send)
            return await reply_to.reply(chunks[0])
        if files_to_send:
            return await channel.send(chunks[0], files=files_to_send)
        return await channel.send(chunks[0])

    if ack_msg:
        edit_succeeded = False
        try:
            if files_to_send:
                edited = await ack_msg.edit(content=chunks[0], attachments=files_to_send)
            else:
                edited = await ack_msg.edit(content=chunks[0])
            sent_messages.append(edited)
            files_to_send = []
            edit_succeeded = True
        except Exception:
            if files_to_send:
                try:
                    edited = await ack_msg.edit(content=chunks[0])
                    sent_messages.append(edited)
                    edit_succeeded = True
                except Exception:
                    pass

        if not edit_succeeded:
            try:
                sent_messages.append(await _send_first())
                files_to_send = []
            except Exception:
                pass
    else:
        try:
            sent_messages.append(await _send_first())
            files_to_send = []
        except Exception:
            pass

    for chunk in chunks[1:]:
        try:
            if files_to_send:
                sent_messages.append(await channel.send(chunk, files=files_to_send))
                files_to_send = []
            else:
                sent_messages.append(await channel.send(chunk))
        except Exception:
            pass

    if files_to_send:
        try:
            sent_messages.append(await channel.send(files=files_to_send))
        except Exception:
            pass

    return sent_messages


async def handle_generation_error(
    error: Exception,
    *,
    channel=None,
    ack_msg: discord.Message | None = None,
    followup=None,
    include_details: bool = False,
) -> None:
    """Format an exception (capturing Sentry once inside format_gemini_error) and report to user."""
    err_text = format_gemini_error(error, include_details=include_details)
    if followup is not None:
        await followup.send(err_text)
        return
    if ack_msg:
        try:
            await ack_msg.edit(content=err_text)
            return
        except Exception:
            pass
    if channel is not None:
        await channel.send(err_text)


async def route_and_deliver(
    *,
    channel,
    is_thread: bool,
    is_dm: bool,
    user_id_str: str,
    exec_context: dict,
    active_threads: set[int],
    get_thread_lock: Callable[[int], object],
    generate_response: Callable[..., Awaitable[str]],
    build_contents: Callable[[], Awaitable[list]],
    ack_msg: discord.Message | None = None,
    typing_ctx_factory: Callable[[], object] | None = None,
    followup=None,
    include_error_details: bool = False,
    empty_response_message: str | None = None,
    create_thread_fn: Callable[[str], Awaitable[discord.Thread | None]] | None = None,
    guild_reply_to: discord.Message | None = None,
) -> None:
    """Unified 3-way Thread/DM/Guild routing, generation, error handling, and delivery."""

    async def _run_generate():
        contents = await build_contents()
        if not contents:
            await _delete_quietly(ack_msg)
            return None
        return await generate_response(contents, user_id=user_id_str, context=exec_context)

    async def _deliver_direct(text: str | None) -> None:
        if text is None:
            return
        if followup is not None:
            if not text:
                await followup.send(empty_response_message or MSG_EMPTY_RESPONSE)
                return
            full_text = append_telemetry_footer(text, exec_context.get("telemetry"))
            discord_files = files_from_context(exec_context)
            await _send_chunks_with_files(followup.send, split_message(full_text), discord_files)
            return
        await deliver_response(
            channel=channel,
            text=text,
            ack_msg=ack_msg,
            discord_files=files_from_context(exec_context),
            reply_to=None,
            telemetry=exec_context.get("telemetry"),
        )

    async def _execute_with_optional_typing(fn):
        if typing_ctx_factory is not None:
            async with typing_ctx_factory():
                return await fn()
        return await fn()

    # Case 1: Existing thread
    if is_thread:
        async with get_thread_lock(channel.id):
            active_threads.add(channel.id)
            try:
                text = await _execute_with_optional_typing(_run_generate)
                await _deliver_direct(text)
            except Exception as e:
                await handle_generation_error(
                    e,
                    channel=channel,
                    ack_msg=ack_msg,
                    followup=followup,
                    include_details=include_error_details,
                )
        return

    # Case 2: Direct Message (threads unsupported)
    if is_dm:
        try:
            text = await _execute_with_optional_typing(_run_generate)
            await _deliver_direct(text)
        except Exception as e:
            await handle_generation_error(
                e,
                channel=channel,
                ack_msg=ack_msg,
                followup=followup,
                include_details=include_error_details,
            )
        return

    # Case 3: Guild text channel (optionally create thread)
    async def _guild_flow():
        try:
            text = await _run_generate()
        except Exception as e:
            await handle_generation_error(
                e,
                channel=channel,
                ack_msg=ack_msg,
                followup=followup,
                include_details=include_error_details,
            )
            return

        if text is None:
            return

        if not text or text.strip() == "[NO_ACTION]":
            if followup is not None:
                await followup.send(empty_response_message or MSG_EMPTY_RESPONSE)
            else:
                await _delete_quietly(ack_msg)
            return

        discord_files = files_from_context(exec_context)
        thread = await create_thread_fn(text) if create_thread_fn is not None else None

        if followup is not None:
            full_text = append_telemetry_footer(text, exec_context.get("telemetry"))
            chunks = split_message(full_text)
            target_send = thread.send if thread else followup.send
            await _send_chunks_with_files(target_send, chunks, discord_files)
            return

        if thread:
            await _delete_quietly(ack_msg)
            await deliver_response(
                channel=thread,
                text=text,
                ack_msg=None,
                discord_files=discord_files,
                telemetry=exec_context.get("telemetry"),
            )
        else:
            await deliver_response(
                channel=channel,
                text=text,
                ack_msg=ack_msg,
                discord_files=discord_files,
                reply_to=guild_reply_to,
                telemetry=exec_context.get("telemetry"),
            )

    await _execute_with_optional_typing(_guild_flow)


async def reset_preferences(
    user_id: str | int, instructions_cache: UserInstructionsCache
) -> str:
    """Clear persisted AI user preferences and local cache, returning a user-facing message."""
    clean_did = clean_discord_id(user_id)
    pb_user_id = await run_in_executor(get_discord_user_id, clean_did)
    if not pb_user_id:
        instructions_cache.set(clean_did, [])
        return "You don't have a linked Shisho account. No custom preferences were found to reset."

    success = await run_in_executor(clear_user_instructions, clean_did)
    instructions_cache.set(clean_did, [])

    if success:
        return "🧹 Your AI preferences and custom instructions have been completely reset."
    return "⚠️ An error occurred while resetting your preferences. Please try again later."
