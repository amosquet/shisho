import asyncio
import os

import discord
from discord import app_commands
from discord.ext import commands
from google.genai import types

from tools import execute_tool
from utils.discord_helpers import is_user_authorized, split_message
from utils.llm import (
    MSG_EMPTY_RESPONSE,
    MSG_NO_API_KEY,
    MSG_NO_API_KEY_EPHEMERAL,
    get_gemini_client,
)

from cogs.ai_chat_lib.attachments import (
    classify_message_attachments,
    detect_media_mime,
    extract_attachments_from_message,
    extract_message_parts,
    gather_context_attachments,
    get_audio_mime,
    get_document_mime,
    get_excel_mime,
    get_image_mime,
    is_excel_attachment,
    read_attachment_bytes,
    stage_attachment_part,
)
from cogs.ai_chat_lib.context import (
    build_channel_contents,
    build_reply_chain_contents,
    consolidate_turns,
    is_ai_chat_thread,
    is_concierge_thread,
    resolve_referenced_message,
    strip_bot_mentions,
)
from cogs.ai_chat_lib.delivery import (
    build_exec_context,
    default_thread_title,
    deliver_response,
    fetch_channel_history,
    generate_thread_name,
    reset_preferences,
    route_and_deliver,
    send_ack_message,
    should_create_thread,
)
from cogs.ai_chat_lib.orchestrator import generate_ai_response
from cogs.ai_chat_lib.prompts import (
    USER_INSTRUCTIONS_CACHE_TTL,
    UserInstructionsCache,
    build_system_instruction,
    load_base_prompt,
)


class AIChat(commands.Cog):
    """General AI Chat command with threaded conversations and multimodal image/audio support."""

    USER_INSTRUCTIONS_CACHE_TTL = USER_INSTRUCTIONS_CACHE_TTL

    def __init__(self, bot):
        self.bot = bot
        self.api_key = os.getenv("GEMINI_API_KEY")
        self.client = get_gemini_client(self.api_key)
        self.active_threads: set[int] = set()
        self._thread_locks: dict[int, asyncio.Lock] = {}
        self._instructions_cache = UserInstructionsCache(
            ttl=self.USER_INSTRUCTIONS_CACHE_TTL
        )
        self._cached_prompt: str | None = None

    def _get_thread_lock(self, thread_id: int) -> asyncio.Lock:
        if thread_id not in self._thread_locks:
            self._thread_locks[thread_id] = asyncio.Lock()
        return self._thread_locks[thread_id]

    def is_user_authorized(self, user_id: int) -> bool:
        return is_user_authorized(user_id, "AIChat")

    def get_cached_user_instructions(self, user_id: str | int) -> list[dict]:
        return self._instructions_cache.get(user_id)

    def set_cached_user_instructions(
        self, user_id: str | int, instructions: list[dict]
    ) -> None:
        self._instructions_cache.set(user_id, instructions)

    def invalidate_user_instructions_cache(self, user_id: str | int) -> None:
        self._instructions_cache.invalidate(user_id)

    def get_system_instruction(self, user_id: str | int | None = None) -> str | None:
        if self._cached_prompt is None:
            self._cached_prompt = load_base_prompt()
        return build_system_instruction(
            self._cached_prompt,
            user_id=user_id,
            instructions_cache=self._instructions_cache,
        )

    # --- Thin delegating helpers kept for compatibility ---

    def _should_create_thread(self, prompt: str, text: str, chunks: list[str]) -> bool:
        return should_create_thread(prompt, text, chunks)

    def _generate_thread_name(self, prompt: str) -> str:
        return generate_thread_name(prompt)

    def _get_audio_mime(self, filename: str, content_type: str | None = None) -> str | None:
        return get_audio_mime(filename, content_type)

    def _get_image_mime(self, filename: str, content_type: str | None = None) -> str | None:
        return get_image_mime(filename, content_type)

    def _get_document_mime(
        self, filename: str, content_type: str | None = None
    ) -> str | None:
        return get_document_mime(filename, content_type)

    def _get_excel_mime(self, filename: str, content_type: str | None = None) -> str | None:
        return get_excel_mime(filename, content_type)

    def _is_excel_attachment(
        self, filename: str, content_type: str | None = None
    ) -> bool:
        return is_excel_attachment(filename, content_type)

    async def _read_attachment_bytes(self, att: discord.Attachment) -> bytes:
        return await read_attachment_bytes(att)

    async def _extract_message_parts(
        self,
        message: discord.Message,
        is_prefix: bool = False,
        attachments_out: list[dict] | None = None,
        force_stage: bool = False,
    ) -> list[types.Part]:
        return await extract_message_parts(
            self.client,
            self.bot.user,
            message,
            is_prefix=is_prefix,
            attachments_out=attachments_out,
            force_stage=force_stage,
            mention_stripper=strip_bot_mentions,
        )

    async def _extract_attachments_from_message(
        self, message: discord.Message | None
    ) -> list[dict]:
        return await extract_attachments_from_message(message)

    async def _gather_context_attachments(
        self,
        current_message: discord.Message | None = None,
        referenced_message: discord.Message | None = None,
        channel: discord.abc.Messageable | None = None,
        explicit_attachments: list[dict] | None = None,
        history_limit: int = 15,
        cached_history: list[discord.Message] | None = None,
    ) -> dict[str, list[dict]]:
        return await gather_context_attachments(
            bot=self.bot,
            current_message=current_message,
            referenced_message=referenced_message,
            channel=channel,
            explicit_attachments=explicit_attachments,
            history_limit=history_limit,
            cached_history=cached_history,
            resolve_ref=resolve_referenced_message,
        )

    def _consolidate_turns(self, raw_turns: list[dict]) -> list[types.Content]:
        return consolidate_turns(raw_turns)

    async def _build_reply_chain_contents(
        self,
        message: discord.Message,
        attachments_out: list[dict] | None = None,
        cached_history: list[discord.Message] | None = None,
    ) -> list[types.Content]:
        return await build_reply_chain_contents(
            self.bot,
            self.client,
            message,
            attachments_out=attachments_out,
            cached_history=cached_history,
        )

    async def _build_channel_contents(
        self,
        channel: discord.Thread | discord.DMChannel | discord.abc.Messageable,
        additional_parts: list[types.Part] | str | None = None,
        limit: int = 15,
        attachments_out: list[dict] | None = None,
        cached_history: list[discord.Message] | None = None,
    ) -> list[types.Content]:
        return await build_channel_contents(
            self.bot,
            self.client,
            channel,
            additional_parts=additional_parts,
            limit=limit,
            attachments_out=attachments_out,
            cached_history=cached_history,
        )

    _build_thread_contents = _build_channel_contents

    async def _is_ai_chat_thread(self, thread: discord.Thread) -> bool:
        return await is_ai_chat_thread(self.bot, thread, self.active_threads)

    async def _execute_tool(
        self, name: str, args: dict, user_id: str, context: dict | None = None
    ) -> str:
        return await execute_tool(self.bot, name, args, user_id, context=context)

    async def _deliver_response(
        self,
        channel: discord.abc.Messageable,
        text: str,
        ack_msg: discord.Message | None = None,
        discord_files: list[discord.File] | None = None,
        reply_to: discord.Message | None = None,
        telemetry: dict | None = None,
        out_files: list[dict] | None = None,
    ) -> list[discord.Message]:
        return await deliver_response(
            channel=channel,
            text=text,
            ack_msg=ack_msg,
            discord_files=discord_files,
            reply_to=reply_to,
            telemetry=telemetry,
            out_files=out_files,
        )

    async def _generate_ai_response(
        self,
        contents: list[types.Content] | str,
        user_id: str = "",
        context: dict | None = None,
    ) -> str:
        return await generate_ai_response(
            self.client,
            contents,
            get_system_instruction=self.get_system_instruction,
            execute_tool_fn=self._execute_tool,
            user_id=user_id,
            context=context,
        )

    # --- Commands & Listeners ---

    @commands.command(
        name="ask", help="Ask Gemini a question or send an image, audio, or document."
    )
    async def ask_prefix(self, ctx: commands.Context, *, prompt: str = ""):
        if not self.is_user_authorized(ctx.author.id):
            return

        if not self.client:
            await ctx.send(MSG_NO_API_KEY)
            return

        is_in_thread = isinstance(ctx.channel, discord.Thread)
        is_dm_channel = isinstance(ctx.channel, discord.DMChannel)
        is_dm_like = (
            isinstance(ctx.channel, (discord.DMChannel, discord.GroupChannel))
            or getattr(ctx, "guild", None) is None
        )

        attachments_out: list[dict] = []
        parts = await self._extract_message_parts(
            ctx.message,
            is_prefix=True,
            attachments_out=attachments_out,
            force_stage=is_in_thread,
        )
        if not parts:
            await ctx.send(
                "Please provide a question, prompt, image, audio, or file attachment."
            )
            return

        ack_msg = await send_ack_message(
            ctx.channel,
            reply_target=ctx,
            direct_send=is_dm_like or is_in_thread,
        )
        cached_history = await fetch_channel_history(ctx.channel)
        att_context = await self._gather_context_attachments(
            current_message=ctx.message,
            channel=ctx.channel,
            explicit_attachments=attachments_out,
            cached_history=cached_history,
        )
        exec_context = build_exec_context(
            att_context,
            channel=ctx.channel,
            guild=ctx.guild,
            message=ctx.message,
        )

        async def _build_contents():
            if is_in_thread:
                contents = await self._build_thread_contents(
                    ctx.channel, attachments_out=None, cached_history=cached_history
                )
            elif not is_dm_channel and ctx.message.reference and ctx.message.reference.message_id:
                contents = await self._build_reply_chain_contents(
                    ctx.message, attachments_out=None, cached_history=cached_history
                )
            else:
                contents = None
            return contents or [types.Content(role="user", parts=parts)]

        async def _create_thread(_text: str):
            if not hasattr(ctx.message, "create_thread"):
                return None
            try:
                thread_prompt = default_thread_title(
                    prompt, ctx.message.attachments, mode="memo"
                )
                thread_name = self._generate_thread_name(thread_prompt)
                thread = await ctx.message.create_thread(
                    name=thread_name, auto_archive_duration=1440
                )
                self.active_threads.add(thread.id)
                return thread
            except Exception as e:
                print(f"Failed to create thread for ask prefix command: {e}")
                return None

        await route_and_deliver(
            channel=ctx.channel,
            is_thread=is_in_thread,
            is_dm=is_dm_channel,
            user_id_str=str(ctx.author.id),
            exec_context=exec_context,
            active_threads=self.active_threads,
            get_thread_lock=self._get_thread_lock,
            generate_response=self._generate_ai_response,
            build_contents=_build_contents,
            ack_msg=ack_msg,
            typing_ctx_factory=ctx.typing,
            create_thread_fn=_create_thread,
            guild_reply_to=ctx.message,
        )

    @app_commands.command(
        name="ask",
        description="Send a prompt, image, audio, or document to the Gemini API",
    )
    @app_commands.describe(
        prompt="The prompt to send to Gemini",
        image="Optional image attachment",
        audio="Optional audio or voice recording",
        file="Optional document or file attachment (PDF, TXT, MD, etc.)",
    )
    async def ask_slash(
        self,
        interaction: discord.Interaction,
        prompt: str = "",
        image: discord.Attachment = None,
        audio: discord.Attachment = None,
        file: discord.Attachment = None,
    ):
        if not self.client:
            await interaction.response.send_message(
                MSG_NO_API_KEY_EPHEMERAL, ephemeral=True
            )
            return

        force_stage = isinstance(interaction.channel, discord.Thread)
        parts: list[types.Part] = []
        attachments_out: list[dict] = []

        slash_inputs = (
            (
                image,
                lambda a: self._get_image_mime(a.filename, a.content_type),
                "slash image attachment",
                False,
            ),
            (
                audio,
                lambda a: self._get_audio_mime(a.filename, a.content_type),
                "slash audio attachment",
                False,
            ),
            (
                file,
                lambda a: detect_media_mime(a.filename, a.content_type),
                "slash file attachment",
                True,
            ),
        )
        for att, mime_fn, label, record_octet in slash_inputs:
            if not att:
                continue
            part = await stage_attachment_part(
                self.client,
                att,
                mime_type=mime_fn(att),
                attachments_out=attachments_out,
                force_stage=force_stage,
                label=label,
                record_octet_stream=record_octet,
            )
            if part is not None:
                parts.append(part)

        clean_prompt = prompt.strip()
        if clean_prompt:
            parts.append(types.Part.from_text(text=clean_prompt))

        if not parts:
            await interaction.response.send_message(
                "Please provide a prompt, image, audio, or document file.",
                ephemeral=True,
            )
            return

        cached_history = await fetch_channel_history(interaction.channel)
        att_context = await self._gather_context_attachments(
            channel=interaction.channel,
            explicit_attachments=attachments_out,
            cached_history=cached_history,
        )
        exec_context = build_exec_context(
            att_context,
            channel=interaction.channel,
            guild=interaction.guild,
            interaction=interaction,
        )

        await interaction.response.defer()

        is_in_thread = isinstance(interaction.channel, discord.Thread)
        is_dm_channel = isinstance(interaction.channel, discord.DMChannel)

        async def _build_contents():
            if is_in_thread:
                contents = await self._build_thread_contents(
                    interaction.channel,
                    additional_parts=parts,
                    attachments_out=None,
                    cached_history=cached_history,
                )
                return contents or [types.Content(role="user", parts=parts)]
            return [types.Content(role="user", parts=parts)]

        async def _create_thread(_text: str):
            try:
                starter_label = (
                    f"💬 **Question:** {clean_prompt}"
                    if clean_prompt
                    else (
                        "🖼️ **Image Prompt**"
                        if image
                        else ("📄 **Document Prompt**" if file else "🎙️ **Audio Prompt**")
                    )
                )
                msg = await interaction.followup.send(starter_label, wait=True)
                if msg and hasattr(msg, "create_thread"):
                    slash_atts = [a for a in (image, audio, file) if a]
                    thread_title = default_thread_title(
                        clean_prompt, slash_atts, mode="memo"
                    )
                    thread_name = self._generate_thread_name(thread_title)
                    thread = await msg.create_thread(
                        name=thread_name, auto_archive_duration=1440
                    )
                    self.active_threads.add(thread.id)
                    return thread
            except Exception as e:
                print(f"Failed to create thread for slash ask command: {e}")
            return None

        await route_and_deliver(
            channel=interaction.channel,
            is_thread=is_in_thread,
            is_dm=is_dm_channel,
            user_id_str=str(interaction.user.id),
            exec_context=exec_context,
            active_threads=self.active_threads,
            get_thread_lock=self._get_thread_lock,
            generate_response=self._generate_ai_response,
            build_contents=_build_contents,
            followup=interaction.followup,
            include_error_details=True,
            empty_response_message=MSG_EMPTY_RESPONSE,
            create_thread_fn=_create_thread,
        )

    @app_commands.command(
        name="reset_ai_preferences",
        description="Emergency reset to clear all your saved AI preferences and custom instructions.",
    )
    async def reset_ai_preferences_slash(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        msg = await reset_preferences(interaction.user.id, self._instructions_cache)
        await interaction.followup.send(msg, ephemeral=True)

    @commands.command(name="reset_ai_preferences")
    async def reset_ai_preferences_cmd(self, ctx: commands.Context):
        msg = await reset_preferences(ctx.author.id, self._instructions_cache)
        await ctx.send(msg)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.content.startswith("!"):
            return

        is_bot_mentioned = bool(
            self.bot.user and any(m.id == self.bot.user.id for m in message.mentions)
        )
        is_in_thread = isinstance(message.channel, discord.Thread)
        is_dm = getattr(message, "guild", None) is None or isinstance(
            message.channel, (discord.DMChannel, discord.abc.PrivateChannel)
        )

        is_reply = (
            message.reference is not None and message.reference.message_id is not None
        )
        referenced_msg = (
            await resolve_referenced_message(
                self.bot, message, require_attr="clean_content"
            )
            if is_reply
            else None
        )
        is_reply_to_bot = bool(
            referenced_msg
            and hasattr(referenced_msg, "author")
            and self.bot.user
            and referenced_msg.author.id == self.bot.user.id
        )

        if not is_dm and not is_bot_mentioned and not is_reply_to_bot:
            if not is_in_thread or not await self._is_ai_chat_thread(message.channel):
                return
        elif is_in_thread and is_concierge_thread(message.channel):
            return

        if not self.is_user_authorized(message.author.id):
            if is_dm or is_bot_mentioned or is_reply_to_bot:
                print(
                    f"[AIChat] Unauthorized access attempt from user {message.author} (ID: {message.author.id})"
                )
                try:
                    await message.channel.send(
                        "❌ You are not authorized to use Shisho AI chat."
                    )
                except Exception:
                    pass
            return

        if not self.client:
            if is_dm or is_bot_mentioned or is_reply_to_bot:
                print("[AIChat] GEMINI_API_KEY is not configured.")
                try:
                    await message.channel.send(f"❌ {MSG_NO_API_KEY}")
                except Exception:
                    pass
            return

        att_flags = classify_message_attachments(message.attachments)
        clean_text = strip_bot_mentions(message.clean_content, message, self.bot.user)

        if not clean_text and not any(att_flags.values()) and not is_reply:
            if is_dm:
                print(
                    f"[AIChat] Received DM with empty text from {message.author} (ID: {message.author.id}). Ensure 'Message Content Intent' is enabled in the Discord Developer Portal."
                )
            return

        ack_msg = await send_ack_message(
            message.channel,
            reply_target=message,
            direct_send=is_dm or is_in_thread,
        )
        cached_history = await fetch_channel_history(message.channel)
        att_context = await self._gather_context_attachments(
            current_message=message,
            referenced_message=referenced_msg,
            channel=message.channel,
            cached_history=cached_history,
        )
        exec_context = build_exec_context(
            att_context,
            channel=message.channel,
            guild=getattr(message, "guild", None),
            message=message,
        )

        async def _build_contents():
            if is_in_thread or is_dm:
                if is_reply:
                    contents = await self._build_reply_chain_contents(
                        message, attachments_out=None, cached_history=cached_history
                    )
                else:
                    contents = await self._build_channel_contents(
                        message.channel,
                        attachments_out=None,
                        cached_history=cached_history,
                    )
                if not contents:
                    parts = await self._extract_message_parts(
                        message,
                        is_prefix=False,
                        attachments_out=None,
                        force_stage=is_in_thread,
                    )
                    if parts:
                        contents = [types.Content(role="user", parts=parts)]
                return contents

            if is_reply:
                contents = await self._build_reply_chain_contents(
                    message, attachments_out=None, cached_history=cached_history
                )
                if contents:
                    return contents
            parts = await self._extract_message_parts(
                message, is_prefix=False, attachments_out=None
            )
            return [types.Content(role="user", parts=parts)] if parts else None

        async def _create_thread(text: str):
            chunks = split_message(text)
            if not (
                self._should_create_thread(clean_text, text, chunks)
                and hasattr(message, "create_thread")
            ):
                return None
            try:
                thread_title = default_thread_title(
                    clean_text, message.attachments, mode="chat"
                )
                thread_name = self._generate_thread_name(thread_title)
                thread = await message.create_thread(
                    name=thread_name, auto_archive_duration=1440
                )
                self.active_threads.add(thread.id)
                return thread
            except Exception as e:
                print(f"Failed to create thread for mention: {e}")
                return None

        await route_and_deliver(
            channel=message.channel,
            is_thread=is_in_thread,
            is_dm=is_dm,
            user_id_str=str(message.author.id),
            exec_context=exec_context,
            active_threads=self.active_threads,
            get_thread_lock=self._get_thread_lock,
            generate_response=self._generate_ai_response,
            build_contents=_build_contents,
            ack_msg=ack_msg,
            typing_ctx_factory=message.channel.typing,
            create_thread_fn=_create_thread,
            guild_reply_to=message,
        )


async def setup(bot):
    await bot.add_cog(AIChat(bot))
