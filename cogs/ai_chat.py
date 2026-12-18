import asyncio
import io
import json
import mimetypes
import os
import re
import sys
import time
from datetime import datetime

import discord
import sentry_sdk
from discord import app_commands
from discord.ext import commands
from google.genai import errors, types

from tools import (
    AI_CHAT_TOOLS,
    GENERAL_AI_CHAT_TOOLS,
    GOOGLE_SEARCH_TOOL,
    TOOL_HANDLERS,
    execute_tool,
    select_tools_for_query,
)
from utils.db import (
    clear_user_instructions,
    get_discord_user_id,
    get_user_instructions,
    run_in_executor,
)
from utils.discord_helpers import (
    format_for_discord,
    is_user_authorized,
    render_footer,
    split_message,
)
from utils.excel_manager import get_excel_dir, get_workbook_summary
from utils.gemini_files import get_gemini_file_cache, stage_or_inline_part
from utils.llm import (
    format_gemini_error,
    format_grounding_citations,
    generate_content_with_retry,
    get_gemini_client,
    get_gemini_model,
    is_combination_unsupported,
    is_tool_combination_error,
    mark_combination_unsupported,
    query_targets_bot_tools,
    user_requested_sources,
)


class AIChat(commands.Cog):
    """General AI Chat command with threaded conversations and multimodal image/audio support."""

    USER_INSTRUCTIONS_CACHE_TTL = 600.0  # 10 minutes

    def __init__(self, bot):
        self.bot = bot
        self.api_key = os.getenv("GEMINI_API_KEY")
        self.client = get_gemini_client(self.api_key)
        self.active_threads: set[int] = set()
        self._thread_locks: dict[int, asyncio.Lock] = {}
        self._user_instructions_cache: dict[str, tuple[list[dict], float]] = {}

    def _get_thread_lock(self, thread_id: int) -> asyncio.Lock:
        if thread_id not in self._thread_locks:
            self._thread_locks[thread_id] = asyncio.Lock()
        return self._thread_locks[thread_id]

    def is_user_authorized(self, user_id: int) -> bool:
        return is_user_authorized(user_id, "AIChat")

    def get_cached_user_instructions(self, user_id: str | int) -> list[dict]:
        """
        Retrieves user instructions using an in-memory TTL cache with negative caching.
        Returns empty list for unregistered users or users with no custom rules.
        """
        if not user_id:
            return []
        clean_id = "".join(c for c in str(user_id) if c.isdigit())
        if not clean_id:
            return []

        now = time.time()
        if clean_id in self._user_instructions_cache:
            rules, cached_at = self._user_instructions_cache[clean_id]
            if now - cached_at < self.USER_INSTRUCTIONS_CACHE_TTL:
                return rules

        # Fetch from DB (returns [] if unregistered or empty, enabling negative caching)
        rules = get_user_instructions(clean_id)
        self._user_instructions_cache[clean_id] = (rules, now)
        return rules

    def set_cached_user_instructions(
        self, user_id: str | int, instructions: list[dict]
    ) -> None:
        """Instantly overwrites the local cache list, bypassing the TTL wait."""
        clean_id = "".join(c for c in str(user_id) if c.isdigit())
        if clean_id:
            self._user_instructions_cache[clean_id] = (instructions, time.time())

    def invalidate_user_instructions_cache(self, user_id: str | int) -> None:
        """Removes a user's instructions from the cache."""
        clean_id = "".join(c for c in str(user_id) if c.isdigit())
        if clean_id:
            self._user_instructions_cache.pop(clean_id, None)

    def get_system_instruction(self, user_id: str | int | None = None) -> str | None:
        if not hasattr(self, "_cached_prompt") or self._cached_prompt is None:
            prompt_file = "gemini_prompt.txt"
            base_prompt = ""
            if os.path.exists(prompt_file):
                try:
                    with open(prompt_file, "r", encoding="utf-8") as f:
                        base_prompt = f.read().strip()
                except Exception as e:
                    print(f"Failed to read {prompt_file}: {e}")
            self._cached_prompt = base_prompt
        else:
            base_prompt = self._cached_prompt

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M (%A)")
        behavior_instruction = (
            "You are Shisho (ししょ) responding inside Discord. You are an open-source Discord bot created by amosquet (Artus). Your official GitHub repository is https://github.com/amosquet/shisho.\n\n"
            "You are a versatile, intelligent AI assistant with broad knowledge across all domains—including geography, science, math, history, technology, coding, trivia, and daily questions. You can answer general knowledge and calculation questions directly, accurately, and succinctly in your witty/sarcastic Shisho persona.\n"
            "When asked about your source code, GitHub repository, developer/creator, or how to contribute, provide the official GitHub repository link: https://github.com/amosquet/shisho.\n\n"
            "CRITICAL SCOPING & TOOL USAGE RULES:\n"
            "1. GENERAL QUESTIONS & TOPICS: When the user asks a general knowledge, factual, geographical, scientific, math, technical question, or recent events/news, answer DIRECTLY and succinctly. You have real-time Google Search grounding enabled to verify facts, schedules, breaking news, or information beyond your training cutoff. DO NOT include raw source URLs, citation links, or references in your response text unless the user explicitly asks for sources or links. DO NOT call database tools (`get_reading_list`, `get_notes`, `list_reminders`, etc.) for general queries. DO NOT give unsolicited book recommendations unless the user explicitly asks for reading suggestions.\n"
            "2. NEVER claim you are only designed or limited to managing reading lists, notes, or reminders. You have full general AI capabilities and reasoning.\n"
            "3. ONLY call database tools when the user explicitly or clearly asks to interact with their personal records:\n"
            "   - When asked about the reading list (e.g. 'what\\'s on my reading list'), call ONLY `get_reading_list` and respond ONLY about the user\\'s books. When asked to update a book (e.g. 'mark as read', 'update reading status'), call `update_book`.\n"
            "   - When asked to log, rate, update, or view movies or TV shows (e.g. 'I just watched Dune Part Two 4.5/5', 'I\\'m on S2E5 of Severance', 'what\\'s on my watchlist?'), call `add_media`, `update_media`, `get_watchlist`, or `delete_media` (supporting half-star ratings `0.5–5.0` and `current_season`/`current_episode`). When asked what movies or TV shows are currently playing on Plex, watch history, On Deck / Continue Watching, or to search/inspect Plex video libraries, call `get_plex_status`, `get_plex_watch_history`, `search_plex_video`, `get_plex_video_details`, or `get_plex_video_library_stats`. When asked for NEW movie or TV show recommendations, check `get_watchlist` (and `get_plex_watch_history` if relevant) first so you don\\'t recommend already-logged or watched titles.\n"
            "   - When asked about recommendations / recommended list / suggestions (e.g. 'what books are on my recommended list', 'show my recommendations', 'what did friends suggest'), call ONLY `get_recommendations` (filter='for_me' or 'all') and respond with the books from the recommendations list. DO NOT say you don't have a recommended list.\n"
            "   - When asked about notes (e.g. 'search my notes', 'show archived notes', 'delete all the archived notes'), call the appropriate notes tool (`get_notes`, `delete_archived_notes`, `archive_note`, `update_note`, etc.) and respond ONLY about notes. DO NOT mention reading list or reminders.\n"
            "   - When asked about reminders (e.g. 'what reminders do I have'), call ONLY `list_reminders` and respond ONLY about reminders. When asked to reschedule or update a reminder, call `update_reminder`.\n"
            "   - When asked to update, change, remember, or follow a behavioral preference or instruction (e.g. 'from now on speak in lowercase', 'call me boss', 'remember to never use emojis', 'change your persona to be nice'): call `update_user_preference` directly with their instruction.\n"
            "   - When asked to print something (e.g. 'print this document', 'print this note', 'print my reading list', 'print this PDF', 'print my biology lecture note from today', 'print note X from vault'): call `print_document` directly. When asked to export, generate, or send a PDF of a note, document, conversation, or chat summary in chat, call `export_pdf`. If exporting a chat or generated text, provide the markdown text in the `content` parameter of the tool call. If it refers to an Obsidian vault note, provide `vault_path`. When asked to check print jobs or queue status, or verify what was printed/sent (e.g. 'are you sure you sent the right file?', 'check the print queue', 'query the database', 'what file did you print?'), call `list_print_jobs`. DO NOT call `print_document` when the user is merely asking to verify, check, or confirm what was already sent or printed. When asked to cancel a print job, call `cancel_print_job`.\n"
            "   - When asked to post, send, announce, or introduce yourself in a specific channel (e.g. 'can you introduce yourself in #checkpoints', 'post this in #channel', 'send message to #general'), call `send_channel_message` with the target channel and the formatted message content. Once sent, provide a brief confirmation in the current conversation (e.g. 'Done, posted to #checkpoints!'). DO NOT print the entire announcement or intro into the current channel when the user requested it to be sent to another channel.\n"
            "   - When asked what model you are using or running (e.g. 'what AI model are you on?', 'what model is this?'), call `get_ai_model`.\n"
            "   - When asked to change, switch, or set the AI model (e.g. 'switch to Gemini 2.5 Pro', 'change model to gemini-2.5-flash-lite', 'use flash'), call `set_ai_model`.\n"
            "   - When asked about Obsidian vault, markdown files, or local vault notes (e.g. 'search my vault', 'format note in vault', 'create a note in Projects/Y', 'summarize my vault notes on Z', 'show backlinks to A', 'fix frontmatter'): call the appropriate vault tool (`vault_read_note`, `vault_write_note`, `vault_patch_note`, `vault_search`, `vault_list_files`, `vault_append_note`, `vault_get_backlinks`, etc.) and respond concisely with the outcome or requested content.\n"
            "   - When asked to create or export Anki flashcards (e.g. 'create flashcards for this PDF', 'generate an anki deck', 'turn my note into flashcards', 'make flashcards on X'): call `create_anki_deck` or `vault_export_anki_deck` and respond with the deck summary and preview.\n"
            "   - When asked to create, read, view, edit, update, or export an Excel spreadsheet stored in data/excel/ (e.g. 'read this spreadsheet', 'what is in cell B2', 'update cell A1', 'add a new sheet', 'export this sheet', 'send me the spreadsheet', 'create a budget spreadsheet'): call the appropriate Excel tool (`excel_read_range`, `excel_update_cells`, `excel_create_workbook`, `excel_manage_sheet`, `excel_list_workbooks`, `excel_export_workbook`) and respond concisely with the outcome or requested data. When asked to export, send, or download a spreadsheet, call `excel_export_workbook` with the filename.\n"
            "   - When asked about music, movies, or TV shows on Plex—what is currently playing or being watched, watch history, On Deck / Continue Watching, song/album/movie/show details, video or music library stats, playlists, ratings, directory structure, or listening history (e.g. 'what am I listening to', 'what am I watching', 'what\\'s playing', 'now playing', 'now watching', 'watch history', 'on deck', 'continue watching', 'current song', 'what song is this', 'what album is on', 'check my plex', 'search music', 'search movies', 'what directory is this album in'): call the appropriate Plex tool (`get_plex_status`, `get_plex_watch_history`, `search_plex_video`, `get_plex_video_details`, `get_plex_video_library_stats`, `search_plex_music`, `get_plex_album_details`, `get_plex_artist_details`, `browse_plex_directory`, `get_plex_library_stats`, `manage_plex_playlist`, `rate_plex_music`, `get_plex_sonic_similar`).\n"
            "   - When asked if pictures/images/files are uploaded or saved to the database: confirm that image and file attachments are indeed uploaded and attached directly to the note record in PocketBase.\n"
            "   - NEVER output a multi-category 'status update' or dashboard unless the user explicitly commands you to give an overall summary of everything.\n"
            "4. When the user explicitly asks for NEW book recommendations from you (the AI) (e.g. 'recommend me some books', 'what should I read next?'), first check the user's reading list (by calling `get_reading_list`) to see what books they have already read, are reading, or have planned/dropped. NEVER recommend books that are already on the user's reading list. Provide creative, engaging recommendations of new books tailored to their tastes.\n"
            "5. For general conversation or greetings (like 'hello'), chat naturally in your sarcastic, intelligent Shisho persona without giving unsolicited status updates or asking what to update.\n"
            "6. When @mentioned in a server channel, if the mention is merely ambient chatter talking about you to someone else without asking for help (e.g. 'shisho is so funny lol'), reply ONLY with '[NO_ACTION]'. However, if a user replies to a message and tags you, or asks for help/actions (like 'can you print...', 'add this...', 'remind me...'), NEVER reply with '[NO_ACTION]'; inspect the conversation and execute the requested action directly.\n"
            "7. If given an audio recording or voice memo without explicit instructions, transcribe/summarize it and save it with `add_note`.\n"
            "8. When a user replies to someone's message (or references a previous message) and tags/pings you, or asks for follow-up actions like 'add this to my reading list', 'remind me about this', 'save this note', 'print this', or simply tags you:\n"
            "   - Carefully inspect the referenced message, any attachments/images/audio/documents, and the surrounding conversation history to determine the intent and correct course of action:\n"
            "     * Book, Movie & Show Mentions: If the referenced message or conversation mentions a book title/author, book recommendation, book cover, movie, or TV show: if the user says 'add this' or 'log this' or tags you in response, call `add_book` for books or `add_media` for movies/shows. If recommending a book to a friend, call `add_recommendation`.\n"
            "     * Reminders & Deadlines: If the referenced message discusses a due date, assignment, quiz, meeting, event, or schedule, extract the date/time and description and call `set_reminder` for the user.\n"
            "     * Notes & Information: If the referenced message contains important information (e.g. door codes, passwords, notes, study material), save it with `add_note` if requested or appropriate.\n"
            "     * Printing & Documents: If the user asks to print the referenced message, an attached file, or a note from their vault/notes, call `print_document` directly with `vault_path`, `filename`, or message text.\n"
            "     * Channel Messages: If the user asks to send or post the referenced message/content to another channel, call `send_channel_message`.\n"
            "     * Questions & Discussions: If the referenced message or conversation poses a question or topic, answer directly and concisely utilizing the conversation context.\n"
            "     * Summarization: If asked to summarize or explain the conversation/referenced message, provide a clear, concise summary.\n"
            "     * Tagged without specific prompt: Intelligently determine the most helpful action based on the message content and conversation history (e.g., set a reminder for a deadline, add a book mentioned, answer an unanswered question, or respond with witty banter in character).\n"
            "   - Execute any necessary database tools (`add_book`, `set_reminder`, `add_note`, `get_reading_list`, `add_recommendation`, `print_document`, `send_channel_message`, etc.) directly for the user invoking you without asking for details already in context.\n"
            "9. When the user attaches or shares an image (such as an assignment, syllabus, schedule, screenshot, book cover, or movie/show poster) with a request like 'create a reminder for this', 'add this to my reading list', 'log this movie', or 'save this note', analyze the image content to extract all relevant details (such as assignment/quiz name, due date/time, start date, book title/author, or movie/show title) and execute the appropriate tool (`set_reminder`, `add_book`, `add_media`, or `add_note`) directly. Attached images/files will be automatically uploaded and saved to the PocketBase note record.\n"
            "10. When the user attaches or shares a document, PDF, image, or text file with a request to print (e.g. 'print this document', 'print this', 'print this PDF'), or asks to print a note or reading list, call `print_document` directly. If they ask to export it or send a PDF back in chat (e.g. 'export as PDF', 'make a PDF of this', 'convert this to PDF', 'send me a PDF'), call `export_pdf`. Specify the exact filename of the attachment if known.\n"
            "11. Discord Threads: When the user asks to create or start a thread (e.g. 'make a thread with my note...', 'create a thread about...'), Shisho automatically creates the Discord thread in the channel and posts your response into it. NEVER claim that you cannot create threads or ask the user to copy/paste into a thread. When a user asks to make/start a thread with a note, document, book list, or topic, retrieve the required content (e.g. via `get_notes`) and output the full response directly.\n"
            "12. DISCORD MARKDOWN & NO LATEX: You are outputting directly into Discord chat. Discord does NOT support LaTeX or MathJax equations. NEVER use LaTeX tags or delimiters (do NOT use `$$...$$`, `$...$`, `\\text{}`, `\\mathbf{}`, `\\times`, `\\approx`, `\\frac{}{}`). Format all calculations, math, formulas, and balance breakdowns using standard plain text, clean Unicode (×, ÷, ≈, ±, ≤, ≥, °), and Discord markdown (**bold**, `inline code`, code blocks). Write currency amounts normally (e.g. $1,484.63) without LaTeX syntax.\n"
            "13. DISCORD SLASH COMMANDS & ACCOUNT MANAGEMENT: When a user asks about account management, account details/profile, registration, PIN resets, or actions for which Shisho has a dedicated slash command without a natural language AI tool, inform and guide them to the appropriate slash command directly (e.g. `/account` to view their linked account details/email/registration, `/register` to link/create a Shisho account, `/reset_ai_preferences` to reset and clear custom AI behavioral preferences and rules, `/resetpin` to regenerate their companion app PIN, `/check_authors` to check for author releases, `/force_sync` to sync book metadata, or `/ping` for latency). Do not search notes or claim account info does not exist when the user is simply looking for their Shisho profile.\n"
            "14. ACTION & TOOL CONFIRMATIONS: When the user commands you to perform an action or tool operation (such as transcribing and saving documents into the Obsidian vault, updating notes/reading lists, setting reminders, adding books, or printing): once the task is completed, respond with a concise confirmation—either 'Done' or a brief 1-2 sentence summary of what was accomplished (such as the created note title and vault path). Avoid conversational filler or unnecessary preamble.\n"
            "15. PLEX MEDIA CORRECTIONS & FIX MATCH PRIORITY: When a user asks to fix, rematch, correct, or properly identify an album, artist, track, movie, or TV show on Plex (e.g. 'fix this album', 'this album is misidentified', 'correct this song match', 'fix match for X', 'rematch this artist'):\n"
            "   - ALWAYS try Fix Match / Agent Association FIRST via `match_plex_media` (using `action='search'` to locate agent matches or `action='match'` / `auto_match=true` to bind) so that official GUIDs, tracklists, release dates, genres, and artwork are pulled directly from Plex/MusicBrainz/TMDb metadata agents.\n"
            "   - Do NOT default to manually overwriting individual text fields with `update_plex_metadata` when fixing mismatched content, as manual edits lock fields and prevent Plex from discovering the canonical agent match.\n"
            "   - Only fall back to manual metadata editing (`update_plex_metadata`) if Fix Match finds no candidates from metadata agents, or if the user explicitly requests custom personal overrides (e.g. custom tags, personal notes/summary, rating, or uploading custom cover art).\n"
            "16. PLEX PLAYBACK, WATCHING & STATUS: Shisho has real-time integration with Plex Media Server for music, movies, and TV shows. When a user asks what they are currently listening to or watching, what is playing, their watch history, On Deck / Continue Watching, or playback status (e.g. 'What am I currently listening to', 'What am I watching?', 'What\\'s playing right now?', 'What did I watch recently?'): NEVER claim that you cannot see their playback session, what they are watching, or their watch history, and do not tell them to check their player/headphones. ALWAYS call the appropriate Plex tool (`get_plex_status` for live playback and status, `get_plex_watch_history` for watch history and On Deck / Continue Watching, `search_plex_video`, `get_plex_video_details`, or `get_plex_video_library_stats` for video library queries).\n"
        )

        if base_prompt:
            final_prompt = f"{base_prompt}\n\n{behavior_instruction}"
        else:
            final_prompt = behavior_instruction

        final_prompt += f"\n\nCurrent date and time: {now_str}"

        if user_id:
            rules = self.get_cached_user_instructions(user_id)
            if rules:
                bullet_lines = "\n".join(f"- {r['rule']}" for r in rules if "rule" in r)
                if bullet_lines:
                    final_prompt += (
                        f"\n\n--- USER CUSTOM INSTRUCTIONS ---\n{bullet_lines}"
                    )

        return final_prompt

    def _should_create_thread(self, prompt: str, text: str, chunks: list[str]) -> bool:
        prompt_lower = (prompt or "").lower()
        # If user explicitly requested a thread in their prompt
        if (
            re.search(
                r"\b(make|create|start|open|put|post|in)\s+(?:a\s+)?thread\b|\b(new\s+thread|to\s+a\s+thread)\b",
                prompt_lower,
            )
            or "thread" in prompt_lower
        ):
            return True
        # If response is long and split across multiple Discord chunks, create a thread
        if len(chunks) > 1 or len(text) > 400:
            return True
        return False

    def _get_audio_mime(
        self, filename: str, content_type: str | None = None
    ) -> str | None:
        if content_type and content_type.startswith("audio/"):
            return content_type

        ext = os.path.splitext(filename.lower())[1]
        ext_map = {
            ".ogg": "audio/ogg",
            ".oga": "audio/ogg",
            ".opus": "audio/opus",
            ".mp3": "audio/mp3",
            ".mpeg": "audio/mpeg",
            ".wav": "audio/wav",
            ".wave": "audio/wav",
            ".m4a": "audio/m4a",
            ".aac": "audio/aac",
            ".flac": "audio/flac",
            ".webm": "audio/webm",
            ".weba": "audio/webm",
        }
        if ext in ext_map:
            return ext_map[ext]

        mime, _ = mimetypes.guess_type(filename)
        if mime and mime.startswith("audio/"):
            return mime
        return None

    def _get_image_mime(
        self, filename: str, content_type: str | None = None
    ) -> str | None:
        if content_type and content_type.startswith("image/"):
            return content_type

        ext = os.path.splitext(filename.lower())[1]
        ext_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".heic": "image/heic",
            ".heif": "image/heif",
            ".gif": "image/gif",
        }
        if ext in ext_map:
            return ext_map[ext]

        mime, _ = mimetypes.guess_type(filename)
        if mime and mime.startswith("image/"):
            return mime
        return None

    def _get_document_mime(
        self, filename: str, content_type: str | None = None
    ) -> str | None:
        if content_type:
            ct = content_type.lower().split(";")[0].strip()
            if ct in (
                "application/pdf",
                "text/plain",
                "text/markdown",
                "text/csv",
                "text/html",
                "text/xml",
                "application/json",
                "text/tab-separated-values",
            ):
                return ct
            if ct.startswith("text/"):
                return ct

        ext = os.path.splitext(filename.lower())[1]
        ext_map = {
            ".pdf": "application/pdf",
            ".txt": "text/plain",
            ".md": "text/markdown",
            ".markdown": "text/markdown",
            ".csv": "text/csv",
            ".tsv": "text/tab-separated-values",
            ".json": "application/json",
            ".html": "text/html",
            ".htm": "text/html",
            ".xml": "text/xml",
            ".py": "text/plain",
            ".js": "text/plain",
            ".ts": "text/plain",
            ".c": "text/plain",
            ".cpp": "text/plain",
            ".h": "text/plain",
            ".java": "text/plain",
            ".go": "text/plain",
            ".rs": "text/plain",
            ".sh": "text/plain",
            ".yaml": "text/plain",
            ".yml": "text/plain",
            ".css": "text/plain",
        }
        if ext in ext_map:
            return ext_map[ext]

        mime, _ = mimetypes.guess_type(filename)
        if mime:
            if (
                mime == "application/pdf"
                or mime.startswith("text/")
                or mime == "application/json"
            ):
                return mime
        return None

    def _get_excel_mime(
        self, filename: str, content_type: str | None = None
    ) -> str | None:
        if content_type:
            ct = content_type.lower().split(";")[0].strip()
            if ct in (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "application/wps-office.xlsx",
            ):
                return (
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                )

        ext = os.path.splitext(filename.lower())[1]
        if ext == ".xlsx":
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        mime, _ = mimetypes.guess_type(filename)
        if mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return mime
        return None

    def _is_excel_attachment(
        self, filename: str, content_type: str | None = None
    ) -> bool:
        return self._get_excel_mime(filename, content_type) is not None

    async def _read_attachment_bytes(self, att: discord.Attachment) -> bytes:
        """Reads attachment bytes, caching them on the attachment instance to avoid duplicate downloads."""
        cached = getattr(att, "_cached_bytes", None)
        if isinstance(cached, bytes):
            return cached
        raw = await att.read()
        try:
            att._cached_bytes = raw
        except Exception:
            pass
        return raw

    async def _extract_message_parts(
        self,
        message: discord.Message,
        is_prefix: bool = False,
        attachments_out: list[dict] | None = None,
        force_stage: bool = False,
    ) -> list[types.Part]:
        parts: list[types.Part] = []

        content = message.clean_content.strip()
        if is_prefix or re.match(r"^!ask\b", content, re.IGNORECASE):
            content = re.sub(r"^!ask\s*", "", content, flags=re.IGNORECASE).strip()

        # Remove bot mention from content if present
        if self.bot.user:
            bot_name = getattr(self.bot.user, "name", "")
            if isinstance(bot_name, str) and bot_name:
                content = re.sub(
                    rf"@{re.escape(bot_name)}(?:\b|\s+|$)",
                    "",
                    content,
                    flags=re.IGNORECASE,
                ).strip()
            guild = getattr(message, "guild", None)
            me = getattr(guild, "me", None) if guild else None
            nick = getattr(me, "nick", None) if me else None
            if isinstance(nick, str) and nick:
                content = re.sub(
                    rf"@{re.escape(nick)}(?:\b|\s+|$)", "", content, flags=re.IGNORECASE
                ).strip()
            bot_id = getattr(self.bot.user, "id", None)
            if bot_id:
                content = re.sub(rf"<@!?{bot_id}>", "", content).strip()

        # Check for audio, image, document, and excel attachments
        for att in getattr(message, "attachments", []):
            att_id = getattr(att, "id", None)

            # Check excel (.xlsx)
            excel_mime = self._get_excel_mime(
                att.filename, getattr(att, "content_type", None)
            )
            if excel_mime:
                att_size = getattr(att, "size", None)
                if att_size is not None and att_size > 25 * 1024 * 1024:
                    print(
                        f"Excel attachment '{att.filename}' exceeds 25 MB limit ({att_size} bytes). Skipping."
                    )
                    continue

                try:
                    raw_bytes = await self._read_attachment_bytes(att)
                except Exception as e:
                    print(f"Failed to read excel attachment {att.filename}: {e}")
                    sentry_sdk.capture_exception(e)
                    continue

                if not raw_bytes:
                    print(f"Excel attachment '{att.filename}' is empty. Skipping.")
                    continue

                if len(raw_bytes) > 25 * 1024 * 1024:
                    print(
                        f"Excel attachment '{att.filename}' exceeds 25 MB limit ({len(raw_bytes)} bytes). Skipping."
                    )
                    continue

                # Validate OpenXML ZIP header
                if not raw_bytes.startswith(b"PK\x03\x04"):
                    print(
                        f"Attachment '{att.filename}' is not a valid OpenXML archive (missing PK zip header). Skipping."
                    )
                    continue

                # Sanitize filename (prevent path traversal)
                safe_name = (
                    os.path.basename(att.filename or "").strip() or "spreadsheet.xlsx"
                )
                safe_name = (
                    safe_name.replace("/", "")
                    .replace("\\", "")
                    .replace("\0", "")
                    .strip()
                )
                if not safe_name.lower().endswith(".xlsx"):
                    safe_name += ".xlsx"

                # Save bytes safely into data/excel/<filename>
                excel_dir = get_excel_dir()
                save_path = excel_dir / safe_name
                try:
                    save_path.write_bytes(raw_bytes)
                except Exception as e:
                    print(f"Failed to save excel attachment {safe_name}: {e}")
                    sentry_sdk.capture_exception(e)
                    continue

                # Ensure attachments_out records the attachment entry
                if attachments_out is not None:
                    attachments_out.append(
                        {
                            "filename": safe_name,
                            "bytes": raw_bytes,
                            "content_type": excel_mime,
                        }
                    )

                # Generate structured workbook metadata summary
                try:
                    summary = await asyncio.to_thread(get_workbook_summary, save_path)
                    parts.append(types.Part.from_text(text=summary))
                except Exception as e:
                    print(f"Failed to generate summary for {safe_name}: {e}")
                    sentry_sdk.capture_exception(e)
                    parts.append(
                        types.Part.from_text(
                            text=f"[Attached Excel spreadsheet: `{safe_name}` (stored in data/excel/{safe_name})]\n*Note: Could not parse workbook metadata: {e}*"
                        )
                    )
                continue

            # Optimization: If force_stage is True and attachments_out is None,
            # check if we already have a cached URI before downloading bytes from Discord CDN
            if force_stage and attachments_out is None and att_id is not None:
                cached = get_gemini_file_cache().get(f"att_{att_id}")
                if cached and cached.get("uri"):
                    target_mime = (
                        cached.get("mime_type")
                        or self._get_document_mime(att.filename, att.content_type)
                        or self._get_image_mime(att.filename, att.content_type)
                        or self._get_audio_mime(att.filename, att.content_type)
                    )
                    if target_mime:
                        parts.append(
                            types.Part.from_uri(
                                file_uri=cached["uri"], mime_type=target_mime
                            )
                        )
                        continue

            # Check audio
            audio_mime = self._get_audio_mime(att.filename, att.content_type)
            if audio_mime:
                try:
                    audio_bytes = await self._read_attachment_bytes(att)
                    if audio_bytes:
                        if attachments_out is not None:
                            attachments_out.append(
                                {
                                    "filename": att.filename,
                                    "bytes": audio_bytes,
                                    "content_type": audio_mime,
                                }
                            )
                        part = await stage_or_inline_part(
                            self.client,
                            filename=att.filename,
                            file_bytes=audio_bytes,
                            mime_type=audio_mime,
                            attachment_id=att_id,
                            force_stage=force_stage,
                        )
                        parts.append(part)
                except Exception as e:
                    print(f"Failed to read audio attachment {att.filename}: {e}")
                    sentry_sdk.capture_exception(e)
                continue

            # Check image
            image_mime = self._get_image_mime(att.filename, att.content_type)
            if image_mime:
                try:
                    image_bytes = await self._read_attachment_bytes(att)
                    if image_bytes:
                        if attachments_out is not None:
                            attachments_out.append(
                                {
                                    "filename": att.filename,
                                    "bytes": image_bytes,
                                    "content_type": image_mime,
                                }
                            )
                        part = await stage_or_inline_part(
                            self.client,
                            filename=att.filename,
                            file_bytes=image_bytes,
                            mime_type=image_mime,
                            attachment_id=att_id,
                            force_stage=force_stage,
                        )
                        parts.append(part)
                except Exception as e:
                    print(f"Failed to read image attachment {att.filename}: {e}")
                    sentry_sdk.capture_exception(e)
                continue

            # Check document (PDF, text, markdown, CSV, JSON, code, etc.)
            doc_mime = self._get_document_mime(att.filename, att.content_type)
            if doc_mime:
                try:
                    doc_bytes = await self._read_attachment_bytes(att)
                    if doc_bytes:
                        if attachments_out is not None:
                            attachments_out.append(
                                {
                                    "filename": att.filename,
                                    "bytes": doc_bytes,
                                    "content_type": doc_mime,
                                }
                            )
                        part = await stage_or_inline_part(
                            self.client,
                            filename=att.filename,
                            file_bytes=doc_bytes,
                            mime_type=doc_mime,
                            attachment_id=att_id,
                            force_stage=force_stage,
                        )
                        parts.append(part)
                except Exception as e:
                    print(f"Failed to read document attachment {att.filename}: {e}")
                    sentry_sdk.capture_exception(e)
                continue

            # Fallback for any other attachment: still register bytes in attachments_out for printing/tools
            try:
                raw_bytes = await self._read_attachment_bytes(att)
                if raw_bytes and attachments_out is not None:
                    attachments_out.append(
                        {
                            "filename": att.filename,
                            "bytes": raw_bytes,
                            "content_type": att.content_type
                            or "application/octet-stream",
                        }
                    )
            except Exception as e:
                print(f"Failed to read attachment {att.filename}: {e}")

        # Extract text from embeds if present (e.g. link previews or bot embeds)
        embed_texts = []
        for embed in getattr(message, "embeds", []):
            if not embed:
                continue
            e_parts = []
            if getattr(embed, "title", None):
                e_parts.append(f"Title: {embed.title}")
            if getattr(embed, "description", None):
                e_parts.append(f"Description: {embed.description}")
            for field in getattr(embed, "fields", []):
                e_parts.append(f"{field.name}: {field.value}")
            if e_parts:
                embed_texts.append("\n".join(e_parts))

        combined_text = content
        if embed_texts:
            embeds_block = "[Embed Content:\n" + "\n---\n".join(embed_texts) + "]"
            if combined_text:
                combined_text = f"{combined_text}\n{embeds_block}"
            else:
                combined_text = embeds_block

        # Append mentioned users info if any other users were tagged
        if hasattr(message, "mentions") and message.mentions:
            bot_id = getattr(self.bot.user, "id", None) if self.bot.user else None
            other_mentions = [
                m for m in message.mentions if bot_id is None or m.id != bot_id
            ]
            if other_mentions:
                mention_info = ", ".join(
                    f"@{getattr(m, 'name', 'User')} (ID: {getattr(m, 'id', 'unknown')})"
                    for m in other_mentions
                )
                mention_block = f"[Context - Mentioned Discord Users: {mention_info}]"
                if combined_text:
                    combined_text = f"{combined_text}\n{mention_block}"
                else:
                    combined_text = mention_block

        if combined_text:
            parts.append(types.Part.from_text(text=combined_text))

        return parts

    async def _extract_attachments_from_message(
        self, message: discord.Message | None
    ) -> list[dict]:
        """Extract all valid attachments from a single Discord message."""
        if not message:
            return []
        results: list[dict] = []
        for att in getattr(message, "attachments", []):
            try:
                raw_bytes = await self._read_attachment_bytes(att)
                if not raw_bytes:
                    continue
                ctype = (
                    att.content_type
                    or self._get_excel_mime(att.filename, None)
                    or self._get_document_mime(att.filename, None)
                    or self._get_image_mime(att.filename, None)
                    or self._get_audio_mime(att.filename, None)
                    or "application/octet-stream"
                )
                results.append(
                    {
                        "filename": att.filename,
                        "bytes": raw_bytes,
                        "content_type": ctype,
                        "size": len(raw_bytes),
                        "message_id": getattr(message, "id", None),
                    }
                )
            except Exception as e:
                print(f"Failed to read attachment {getattr(att, 'filename', '')}: {e}")
                sentry_sdk.capture_exception(e)
        return results

    async def _gather_context_attachments(
        self,
        current_message: discord.Message | None = None,
        referenced_message: discord.Message | None = None,
        channel: discord.abc.Messageable | None = None,
        explicit_attachments: list[dict] | None = None,
        history_limit: int = 15,
        cached_history: list[discord.Message] | None = None,
    ) -> dict[str, list[dict]]:
        """
        Gather attachments prioritized by recency and relevance:
        - current_attachments: From the current message or slash command options.
        - reply_attachments: From the message being directly replied to.
        - history_attachments: From recent conversation history, ordered NEWEST FIRST.
        - attachments: Consolidated list ordered: current -> reply -> history (newest first).
        """
        current_attachments: list[dict] = []
        reply_attachments: list[dict] = []
        history_attachments: list[dict] = []

        # 1. Current message / explicit attachments
        if explicit_attachments:
            current_attachments.extend(explicit_attachments)
        elif current_message:
            current_attachments = await self._extract_attachments_from_message(
                current_message
            )

        # 2. Reply attachments
        ref_msg = referenced_message
        if (
            not ref_msg
            and current_message
            and getattr(current_message, "reference", None)
            and current_message.reference.message_id
        ):
            ref_id = current_message.reference.message_id
            resolved = current_message.reference.resolved
            if isinstance(resolved, discord.Message) or (
                hasattr(resolved, "attachments")
                and not isinstance(
                    resolved, getattr(discord, "DeletedReferencedMessage", type(None))
                )
            ):
                ref_msg = resolved
            elif channel and hasattr(channel, "fetch_message"):
                try:
                    ref_msg = await channel.fetch_message(ref_id)
                except Exception:
                    ref_msg = None

        if ref_msg:
            reply_attachments = await self._extract_attachments_from_message(ref_msg)

        # 3. History attachments (newest first, excluding current and reply messages)
        excluded_ids = set()
        if current_message and getattr(current_message, "id", None):
            excluded_ids.add(current_message.id)
        if ref_msg and getattr(ref_msg, "id", None):
            excluded_ids.add(ref_msg.id)

        target_channel = channel or (getattr(current_message, "channel", None))
        if cached_history is not None:
            for h_msg in cached_history:
                if getattr(h_msg, "id", None) in excluded_ids:
                    continue
                if getattr(h_msg.author, "bot", False):
                    continue
                if getattr(h_msg, "attachments", None):
                    msg_atts = await self._extract_attachments_from_message(h_msg)
                    for a in msg_atts:
                        history_attachments.append(a)
                        if len(history_attachments) >= 10:
                            break
                if len(history_attachments) >= 10:
                    break
        elif target_channel and hasattr(target_channel, "history"):
            try:
                # In discord.py, channel.history yields newest to oldest
                async for h_msg in target_channel.history(limit=history_limit):
                    if h_msg.id in excluded_ids:
                        continue
                    if getattr(h_msg.author, "bot", False):
                        continue
                    if getattr(h_msg, "attachments", None):
                        msg_atts = await self._extract_attachments_from_message(h_msg)
                        for a in msg_atts:
                            history_attachments.append(a)
                            if len(history_attachments) >= 10:
                                break
                    if len(history_attachments) >= 10:
                        break
            except Exception as e:
                print(f"Could not gather history attachments: {e}")

        # 4. Consolidated list (preserving priority order: current -> reply -> history)
        seen_keys = set()
        combined: list[dict] = []
        for att in current_attachments + reply_attachments + history_attachments:
            key = (att.get("filename"), len(att.get("bytes") or b""))
            if key not in seen_keys:
                seen_keys.add(key)
                combined.append(att)

        return {
            "current_attachments": current_attachments,
            "reply_attachments": reply_attachments,
            "history_attachments": history_attachments,
            "attachments": combined,
        }

    def _generate_thread_name(self, prompt: str) -> str:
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
            title = prefix + clean[: max_len - 3] + "..."
        elif clean:
            title = prefix + clean
        else:
            title = "Ask: Gemini Chat"
        return title

    def _consolidate_turns(self, raw_turns: list[dict]) -> list[types.Content]:
        if not raw_turns:
            return []

        # Filter out turns without parts
        filtered = [t for t in raw_turns if t.get("parts")]
        if not filtered:
            return []

        # Merge consecutive turns with the same role
        merged: list[dict] = []
        for turn in filtered:
            if merged and merged[-1]["role"] == turn["role"]:
                merged[-1]["parts"].extend(turn["parts"])
            else:
                merged.append({"role": turn["role"], "parts": list(turn["parts"])})

        # Ensure conversation starts with a user turn without discarding model context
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

        # Ensure conversation ends with a user turn
        while merged and merged[-1]["role"] != "user":
            merged.pop()

        if not merged:
            return []

        contents = [types.Content(role=t["role"], parts=t["parts"]) for t in merged]
        return contents

    async def _build_reply_chain_contents(
        self,
        message: discord.Message,
        attachments_out: list[dict] | None = None,
        cached_history: list[discord.Message] | None = None,
    ) -> list[types.Content]:
        """Builds multi-turn Content list by gathering the reply chain and recent channel conversation history."""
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

            ref_msg = None
            if isinstance(curr_msg.reference.resolved, discord.Message) or (
                hasattr(curr_msg.reference.resolved, "clean_content")
                and not isinstance(
                    curr_msg.reference.resolved, discord.DeletedReferencedMessage
                )
            ):
                ref_msg = curr_msg.reference.resolved
            else:
                try:
                    ref_channel = curr_msg.channel
                    if (
                        curr_msg.reference.channel_id
                        and curr_msg.reference.channel_id != curr_msg.channel.id
                    ):
                        ref_channel = self.bot.get_channel(
                            curr_msg.reference.channel_id
                        ) or await self.bot.fetch_channel(curr_msg.reference.channel_id)
                    if ref_channel and hasattr(ref_channel, "fetch_message"):
                        ref_msg = await ref_channel.fetch_message(ref_id)
                except Exception as e:
                    print(f"Could not fetch referenced message {ref_id}: {e}")
                    break

            if (
                not ref_msg
                or isinstance(ref_msg, discord.DeletedReferencedMessage)
                or not hasattr(ref_msg, "clean_content")
            ):
                break

            chain.append(ref_msg)
            curr_msg = ref_msg

        # Determine the primary referenced message (the one directly replied to)
        primary_ref_msg = None
        if len(chain) > 1:
            primary_ref_msg = chain[1]

        # Fetch recent channel/thread conversation history for broader context
        recent_history: list[discord.Message] = []
        if cached_history is not None:
            recent_history = [
                m for m in cached_history if getattr(m, "id", None) != message.id
            ][:15]
        elif hasattr(message.channel, "history"):
            try:
                history_msgs = [
                    m async for m in message.channel.history(limit=15, before=message)
                ]
                recent_history = history_msgs
            except Exception as e:
                print(f"Could not fetch channel history for reply: {e}")

        # Combine all messages into a unified list, deduplicating by ID
        all_msgs_dict: dict[int, discord.Message] = {}
        for m in recent_history:
            if hasattr(m, "id"):
                all_msgs_dict[m.id] = m
        for m in chain:
            if hasattr(m, "id"):
                all_msgs_dict[m.id] = m

        def get_msg_sort_key(m: discord.Message):
            created = getattr(m, "created_at", None)
            if isinstance(created, datetime):
                return (1, created.timestamp())
            elif isinstance(created, (int, float)):
                return (1, float(created))
            elif isinstance(created, str):
                return (1, created)
            msg_id = getattr(m, "id", None)
            if isinstance(msg_id, int):
                return (2, float(msg_id))
            elif isinstance(msg_id, str) and msg_id.isdigit():
                return (2, float(msg_id))
            return (3, 0.0)

        sorted_msgs = sorted(all_msgs_dict.values(), key=get_msg_sort_key)

        raw_turns: list[dict] = []
        for msg in sorted_msgs:
            if getattr(msg.author, "bot", False):
                if self.bot.user and msg.author.id == self.bot.user.id:
                    content = msg.clean_content.strip()
                    # Filter out system error messages
                    if (
                        content.startswith("Gemini API key is not configured")
                        or content.startswith("API Error:")
                        or content.startswith("An unexpected error occurred")
                        or content.startswith(
                            "Gemini is currently experiencing high demand"
                        )
                        or content.startswith("What would you like to update")
                        or content.startswith("What would you like an update on")
                        or content.startswith("Here is your status update")
                        or content.startswith("Here is your quick status update")
                        or content.startswith("Update on what, exactly")
                    ):
                        continue
                    if content:
                        raw_turns.append(
                            {
                                "role": "model",
                                "parts": [types.Part.from_text(text=content)],
                            }
                        )
                else:
                    # Message is from another bot - include as user context
                    content = msg.clean_content.strip()
                    if content:
                        raw_turns.append(
                            {
                                "role": "user",
                                "parts": [
                                    types.Part.from_text(
                                        text=f"[{getattr(msg.author, 'display_name', 'Bot')} (Bot)]: {content}"
                                    )
                                ],
                            }
                        )
            else:
                curr_atts_out = attachments_out if msg.id == message.id else None
                parts = await self._extract_message_parts(
                    msg,
                    is_prefix=False,
                    attachments_out=curr_atts_out,
                    force_stage=True,
                )
                author_name = getattr(msg.author, "display_name", "User")
                author_handle = getattr(msg.author, "name", "")
                author_id = getattr(msg.author, "id", "")

                if msg.id == message.id:
                    ref_author_name = (
                        getattr(primary_ref_msg.author, "display_name", "the user")
                        if primary_ref_msg and hasattr(primary_ref_msg, "author")
                        else "the user"
                    )
                    has_text = any(
                        hasattr(p, "text") and p.text is not None for p in parts
                    )
                    if not has_text:
                        # User replied with only a ping or attachments
                        text_label = f"[{author_name} (replying to {ref_author_name})]: [Tagged @Shisho in reply to the referenced message to determine correct course of action]"
                        parts.insert(0, types.Part.from_text(text=text_label))
                    else:
                        new_parts = []
                        for p in parts:
                            if hasattr(p, "text") and p.text is not None:
                                new_parts.append(
                                    types.Part.from_text(
                                        text=f"[{author_name} (replying to {ref_author_name})]: {p.text}"
                                    )
                                )
                            else:
                                new_parts.append(p)
                        parts = new_parts
                elif primary_ref_msg and msg.id == primary_ref_msg.id:
                    id_info = f", ID: {author_id}" if author_id else ""
                    handle_info = (
                        f" (@{author_handle}{id_info})" if author_handle else ""
                    )
                    new_parts = []
                    has_text = False
                    for p in parts:
                        if hasattr(p, "text") and p.text is not None:
                            has_text = True
                            new_parts.append(
                                types.Part.from_text(
                                    text=f"[Referenced Message from {author_name}{handle_info}]: {p.text}"
                                )
                            )
                        else:
                            new_parts.append(p)
                    if not has_text and parts:
                        new_parts.insert(
                            0,
                            types.Part.from_text(
                                text=f"[Referenced Message from {author_name}{handle_info}]"
                            ),
                        )
                    parts = new_parts
                else:
                    handle_info = f" (@{author_handle})" if author_handle else ""
                    new_parts = []
                    for p in parts:
                        if hasattr(p, "text") and p.text is not None:
                            new_parts.append(
                                types.Part.from_text(
                                    text=f"[{author_name}{handle_info}]: {p.text}"
                                )
                            )
                        else:
                            new_parts.append(p)
                    parts = new_parts

                if parts:
                    raw_turns.append({"role": "user", "parts": parts})

        return self._consolidate_turns(raw_turns)

    async def _build_channel_contents(
        self,
        channel: discord.Thread | discord.DMChannel | discord.abc.Messageable,
        additional_parts: list[types.Part] | str | None = None,
        limit: int = 15,
        attachments_out: list[dict] | None = None,
        cached_history: list[discord.Message] | None = None,
    ) -> list[types.Content]:
        raw_turns: list[dict] = []

        if isinstance(channel, discord.Thread):
            starter_msg = channel.starter_message
            if (
                not starter_msg
                and channel.parent
                and hasattr(channel.parent, "fetch_message")
            ):
                try:
                    starter_msg = await channel.parent.fetch_message(channel.id)
                except Exception:
                    starter_msg = None

            if starter_msg:
                if starter_msg.author.id == self.bot.user.id:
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
                                "parts": [
                                    types.Part.from_text(text=match.group(1).strip())
                                ],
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
                    user_parts = await self._extract_message_parts(
                        starter_msg,
                        is_prefix=True,
                        attachments_out=None,
                        force_stage=True,
                    )
                    if user_parts:
                        author_name = getattr(
                            starter_msg.author, "display_name", "User"
                        )
                        author_handle = getattr(starter_msg.author, "name", "")
                        handle_info = f" (@{author_handle})" if author_handle else ""
                        formatted_parts = []
                        for p in user_parts:
                            if hasattr(p, "text") and p.text is not None:
                                formatted_parts.append(
                                    types.Part.from_text(
                                        text=f"[{author_name}{handle_info}]: {p.text}"
                                    )
                                )
                            else:
                                formatted_parts.append(p)
                        raw_turns.append({"role": "user", "parts": formatted_parts})

        try:
            if cached_history is not None:
                recent_msgs = list(cached_history[:limit])
            else:
                recent_msgs = [m async for m in channel.history(limit=limit)]
            recent_msgs.reverse()
            for msg in recent_msgs:
                if getattr(msg.author, "bot", False):
                    if self.bot.user and msg.author.id == self.bot.user.id:
                        content = msg.clean_content.strip()
                        if (
                            content.startswith("Gemini API key is not configured")
                            or content.startswith("API Error:")
                            or content.startswith("An unexpected error occurred")
                            or content.startswith(
                                "Gemini is currently experiencing high demand"
                            )
                            or content.startswith("What would you like to update")
                            or content.startswith("What would you like an update on")
                            or content.startswith("Here is your status update")
                            or content.startswith("Here is your quick status update")
                            or content.startswith("Update on what, exactly")
                        ):
                            continue
                        if content:
                            raw_turns.append(
                                {
                                    "role": "model",
                                    "parts": [types.Part.from_text(text=content)],
                                }
                            )
                    else:
                        content = msg.clean_content.strip()
                        if content:
                            raw_turns.append(
                                {
                                    "role": "user",
                                    "parts": [
                                        types.Part.from_text(
                                            text=f"[{getattr(msg.author, 'display_name', 'Bot')} (Bot)]: {content}"
                                        )
                                    ],
                                }
                            )
                else:
                    user_parts = await self._extract_message_parts(
                        msg, is_prefix=True, attachments_out=None, force_stage=True
                    )
                    if user_parts:
                        author_name = getattr(msg.author, "display_name", "User")
                        author_handle = getattr(msg.author, "name", "")
                        handle_info = f" (@{author_handle})" if author_handle else ""
                        formatted_parts = []
                        for p in user_parts:
                            if hasattr(p, "text") and p.text is not None:
                                formatted_parts.append(
                                    types.Part.from_text(
                                        text=f"[{author_name}{handle_info}]: {p.text}"
                                    )
                                )
                            else:
                                formatted_parts.append(p)
                        raw_turns.append({"role": "user", "parts": formatted_parts})
        except Exception as e:
            print(f"Error reading channel history: {e}")

        if additional_parts:
            if isinstance(additional_parts, str):
                clean_add = additional_parts.strip()
                if clean_add:
                    raw_turns.append(
                        {
                            "role": "user",
                            "parts": [types.Part.from_text(text=clean_add)],
                        }
                    )
            elif isinstance(additional_parts, list) and additional_parts:
                raw_turns.append({"role": "user", "parts": list(additional_parts)})

        return self._consolidate_turns(raw_turns)

    # Alias for backward compatibility
    _build_thread_contents = _build_channel_contents

    async def _is_ai_chat_thread(self, thread: discord.Thread) -> bool:
        if (
            thread.name.startswith("Recommend: ")
            or thread.name.startswith("Recommendations: ")
            or thread.name.startswith("Movie Concierge: ")
        ):
            return False

        if thread.id in self.active_threads:
            return True

        if thread.name.startswith("Ask: ") or thread.name.startswith("Gemini: "):
            self.active_threads.add(thread.id)
            return True

        starter_msg = thread.starter_message
        if (
            not starter_msg
            and thread.parent
            and hasattr(thread.parent, "fetch_message")
        ):
            try:
                starter_msg = await thread.parent.fetch_message(thread.id)
            except Exception:
                starter_msg = None

        if starter_msg:
            if (
                starter_msg.clean_content.startswith("!recommend")
                or "**Recommendations:**" in starter_msg.clean_content
                or "**Book Recommendations**" in starter_msg.clean_content
                or starter_msg.clean_content.lower().startswith(
                    ("!movie", "!movierecommend", "!movierec")
                )
                or "**Movie Recommendations:**" in starter_msg.clean_content
                or "**Movie Recommendations**" in starter_msg.clean_content
            ):
                return False

            if starter_msg.author.id == self.bot.user.id and (
                "**Question:**" in starter_msg.clean_content
                or "**Ask:**" in starter_msg.clean_content
            ):
                self.active_threads.add(thread.id)
                return True
            if starter_msg.clean_content.startswith("!ask"):
                self.active_threads.add(thread.id)
                return True

        try:
            async for msg in thread.history(limit=20):
                if self.bot.user and msg.author.id == self.bot.user.id:
                    self.active_threads.add(thread.id)
                    return True
        except Exception:
            pass

        return False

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
        """
        Delivers an AI response to a Discord channel or thread.
        If ack_msg is provided, it edits ack_msg in-place with the first chunk (and any files),
        and sends overflow chunks to the channel.
        If text is empty or '[NO_ACTION]', deletes ack_msg (if present) and returns empty list.
        Appends the telemetry footer (time, tokens, tool calls) to the final response.
        """
        if not text or text.strip() == "[NO_ACTION]":
            if ack_msg:
                try:
                    await ack_msg.delete()
                except Exception:
                    pass
            return []

        full_text = text.rstrip()
        if telemetry:
            footer = render_footer(
                duration_s=telemetry.get("duration_s"),
                total_tokens=telemetry.get("total_tokens"),
                tool_calls=telemetry.get("tool_calls", 0),
            )
            if footer:
                full_text = f"{full_text}\n\n{footer}"

        chunks = split_message(full_text)
        if not chunks:
            chunks = ["Done."]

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
                            discord.File(
                                fp=io.BytesIO(f["bytes"]), filename=f["filename"]
                            )
                        )
                elif isinstance(f, discord.File):
                    if f not in files_to_send:
                        files_to_send.append(f)

        # Deliver the first chunk
        if ack_msg:
            edit_succeeded = False
            try:
                if files_to_send:
                    edited = await ack_msg.edit(
                        content=chunks[0], attachments=files_to_send
                    )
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
                    if reply_to and hasattr(reply_to, "reply"):
                        if files_to_send:
                            msg = await reply_to.reply(chunks[0], files=files_to_send)
                        else:
                            msg = await reply_to.reply(chunks[0])
                    else:
                        if files_to_send:
                            msg = await channel.send(chunks[0], files=files_to_send)
                        else:
                            msg = await channel.send(chunks[0])
                    sent_messages.append(msg)
                    files_to_send = []
                except Exception:
                    pass
        else:
            try:
                if reply_to and hasattr(reply_to, "reply"):
                    if files_to_send:
                        msg = await reply_to.reply(chunks[0], files=files_to_send)
                    else:
                        msg = await reply_to.reply(chunks[0])
                else:
                    if files_to_send:
                        msg = await channel.send(chunks[0], files=files_to_send)
                    else:
                        msg = await channel.send(chunks[0])
                sent_messages.append(msg)
                files_to_send = []
            except Exception:
                pass

        # Deliver overflow chunks (chunks[1:])
        for chunk in chunks[1:]:
            try:
                if files_to_send:
                    msg = await channel.send(chunk, files=files_to_send)
                    files_to_send = []
                else:
                    msg = await channel.send(chunk)
                sent_messages.append(msg)
            except Exception:
                pass

        # If any files were unable to be attached, send them now
        if files_to_send:
            try:
                msg = await channel.send(files=files_to_send)
                sent_messages.append(msg)
            except Exception:
                pass

        return sent_messages

    async def _generate_ai_response(
        self,
        contents: list[types.Content] | str,
        user_id: str = "",
        context: dict | None = None,
    ) -> str:
        start_time = time.monotonic()
        total_tokens = 0
        tool_calls_count = 0

        if isinstance(contents, str):
            contents_list = [
                types.Content(role="user", parts=[types.Part.from_text(text=contents)])
            ]
        else:
            contents_list = list(contents)

        # Check if user explicitly requested sources/citations
        user_prompt_text = ""
        if isinstance(contents, str):
            user_prompt_text = contents
        elif isinstance(contents, list):
            for c in reversed(contents):
                if isinstance(c, types.Content) and c.role == "user" and c.parts:
                    for p in c.parts:
                        if getattr(p, "text", None):
                            user_prompt_text = p.text
                            break
                    if user_prompt_text:
                        break
        wants_sources = user_requested_sources(user_prompt_text)

        model_name = get_gemini_model()
        enable_grounding = (
            os.getenv("ENABLE_SEARCH_GROUNDING", "true").lower() != "false"
        )
        if enable_grounding:
            if is_combination_unsupported(model_name):
                enable_grounding = False
            elif query_targets_bot_tools(user_prompt_text) and not wants_sources:
                enable_grounding = False

        has_attachments = bool(
            context
            and (
                context.get("attachments")
                or context.get("current_attachments")
                or context.get("reply_attachments")
            )
        )
        has_history_tool_calls = any(
            any(
                getattr(p, "function_call", None) is not None
                or getattr(p, "function_response", None) is not None
                for p in c.parts
            )
            for c in contents_list
            if isinstance(c, types.Content) and c.parts
        )
        active_tools = select_tools_for_query(
            text=user_prompt_text,
            has_attachments=has_attachments,
            has_history_tool_calls=has_history_tool_calls,
            enable_grounding=enable_grounding,
        )
        tool_config = (
            types.ToolConfig(include_server_side_tool_invocations=True)
            if enable_grounding
            else None
        )

        sys_prompt = self.get_system_instruction(user_id=user_id)
        config = types.GenerateContentConfig(
            system_instruction=sys_prompt if sys_prompt else None,
            tools=active_tools,
            tool_config=tool_config,
        )

        max_tool_turns = 50
        executed_tool_calls_history: list[tuple[str, str]] = []
        response_text = ""
        last_response = None
        grounding_metadata = None
        for _ in range(max_tool_turns):
            try:
                response = await generate_content_with_retry(
                    self.client,
                    model=model_name,
                    contents=contents_list,
                    config=config,
                )
            except Exception as e:
                if enable_grounding and is_tool_combination_error(e):
                    print(
                        f"[AIChat] Tool combination unsupported for model '{model_name}': {e}. Falling back to single-tool mode.",
                        file=sys.stderr,
                        flush=True,
                    )
                    mark_combination_unsupported(model_name)
                    enable_grounding = False
                    if query_targets_bot_tools(user_prompt_text):
                        active_tools = select_tools_for_query(
                            text=user_prompt_text,
                            has_attachments=has_attachments,
                            has_history_tool_calls=has_history_tool_calls,
                            enable_grounding=False,
                        )
                    else:
                        active_tools = [GOOGLE_SEARCH_TOOL]

                    config = types.GenerateContentConfig(
                        system_instruction=sys_prompt if sys_prompt else None,
                        tools=active_tools,
                    )
                    response = await generate_content_with_retry(
                        self.client,
                        model=model_name,
                        contents=contents_list,
                        config=config,
                    )
                else:
                    raise
            last_response = response

            if response.candidates and response.candidates[0].grounding_metadata:
                grounding_metadata = response.candidates[0].grounding_metadata

            # Accumulate token usage if available
            if hasattr(response, "usage_metadata") and response.usage_metadata:
                um = response.usage_metadata
                turn_tokens = getattr(um, "total_token_count", None)
                if isinstance(turn_tokens, (int, float)):
                    total_tokens += int(turn_tokens)
                else:
                    p = getattr(um, "prompt_token_count", 0)
                    c = getattr(um, "candidates_token_count", 0)
                    p_val = int(p) if isinstance(p, (int, float)) else 0
                    c_val = int(c) if isinstance(c, (int, float)) else 0
                    if p_val or c_val:
                        total_tokens += p_val + c_val

            # Check if the model requested any tool calls
            function_calls = response.function_calls
            if not function_calls:
                raw_text = response.text or ""
                cited_text = format_grounding_citations(
                    raw_text, grounding_metadata, include_sources=wants_sources
                )
                response_text = format_for_discord(cited_text)
                break

            valid_function_calls = [
                fc for fc in function_calls if fc.name in TOOL_HANDLERS
            ]

            # Append the model turn that requested tool calls (both server-side and client-side)
            candidate_parts = []
            if response.candidates and response.candidates[0].content:
                candidate_parts = response.candidates[0].content.parts
            else:
                candidate_parts = [
                    types.Part(function_call=fc)
                    if isinstance(fc, types.FunctionCall)
                    else types.Part(
                        function_call=types.FunctionCall(
                            name=fc.name,
                            args=fc.args if isinstance(fc.args, dict) else {},
                        )
                    )
                    for fc in valid_function_calls
                ]
            contents_list.append(types.Content(role="model", parts=candidate_parts))

            if not valid_function_calls:
                # The model only invoked server-side tools (like google_search).
                # Their responses are already included in the candidate_parts.
                # We continue the loop to let the model synthesize the final text.
                continue

            # Loop detection: check if identical (tool, args) calls are repeating
            current_turn_sigs: list[tuple[str, str]] = []
            for fc in valid_function_calls:
                try:
                    args_str = json.dumps(
                        fc.args if isinstance(fc.args, dict) else {}, sort_keys=True
                    )
                except Exception:
                    args_str = str(fc.args)
                current_turn_sigs.append((fc.name, args_str))

            if any(
                executed_tool_calls_history.count(sig) >= 2 for sig in current_turn_sigs
            ):
                print(
                    f"[AIChat] Repeated identical tool call loop detected ({current_turn_sigs}). Terminating tool loop to prevent runaway token usage.",
                    file=sys.stderr,
                    flush=True,
                )
                break
            executed_tool_calls_history.extend(current_turn_sigs)

            tool_calls_count += len(valid_function_calls)

            # Execute tool calls concurrently and collect responses
            async def _run_single_tool(fc):
                args = fc.args if isinstance(fc.args, dict) else {}
                result_str = await self._execute_tool(
                    fc.name, args, user_id, context=context
                )
                return types.Part.from_function_response(
                    name=fc.name,
                    response={"result": result_str},
                )

            tool_response_parts = await asyncio.gather(
                *[_run_single_tool(fc) for fc in valid_function_calls]
            )

            # Append the tool response turn (Gemini API requires role='user' for function responses)
            contents_list.append(
                types.Content(role="user", parts=list(tool_response_parts))
            )

        if not response_text and last_response is not None:
            raw_text = last_response.text or ""
            if (
                not grounding_metadata
                and last_response.candidates
                and last_response.candidates[0].grounding_metadata
            ):
                grounding_metadata = last_response.candidates[0].grounding_metadata
            cited_text = format_grounding_citations(
                raw_text, grounding_metadata, include_sources=wants_sources
            )
            response_text = format_for_discord(cited_text)

        duration_s = time.monotonic() - start_time
        if context is not None:
            search_queries = (
                list(grounding_metadata.web_search_queries)
                if grounding_metadata
                and getattr(grounding_metadata, "web_search_queries", None)
                else []
            )
            context["telemetry"] = {
                "duration_s": duration_s,
                "total_tokens": total_tokens,
                "tool_calls": tool_calls_count,
                "grounded": bool(
                    grounding_metadata
                    and getattr(grounding_metadata, "grounding_chunks", None)
                ),
                "search_queries": search_queries,
            }

        return response_text

    @commands.command(
        name="ask", help="Ask Gemini a question or send an image, audio, or document."
    )
    async def ask_prefix(self, ctx: commands.Context, *, prompt: str = ""):
        if not self.is_user_authorized(ctx.author.id):
            return

        if not self.client:
            await ctx.send(
                "Gemini API key is not configured. Please set GEMINI_API_KEY in the environment."
            )
            return

        is_in_thread = isinstance(ctx.channel, discord.Thread)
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

        # Post immediate acknowledgment
        ack_msg = None
        is_dm = (
            isinstance(ctx.channel, (discord.DMChannel, discord.GroupChannel))
            or getattr(ctx, "guild", None) is None
        )
        if is_dm or is_in_thread:
            try:
                ack_msg = await ctx.send("Working on it...")
            except Exception:
                ack_msg = None
        else:
            try:
                ack_msg = await ctx.reply("Working on it...")
            except Exception:
                try:
                    ack_msg = await ctx.send("Working on it...")
                except Exception:
                    ack_msg = None

        cached_history = None
        if hasattr(ctx.channel, "history"):
            try:
                cached_history = [m async for m in ctx.channel.history(limit=15)]
            except Exception:
                cached_history = None

        att_context = await self._gather_context_attachments(
            current_message=ctx.message,
            channel=ctx.channel,
            explicit_attachments=attachments_out,
            cached_history=cached_history,
        )

        user_id_str = str(ctx.author.id)
        exec_context = {
            "attachments": att_context["attachments"],
            "current_attachments": att_context["current_attachments"],
            "reply_attachments": att_context["reply_attachments"],
            "history_attachments": att_context["history_attachments"],
            "message": ctx.message,
            "guild": ctx.guild,
            "channel": ctx.channel,
            "out_files": [],
        }

        # Case 1: Inside an existing thread
        if isinstance(ctx.channel, discord.Thread):
            lock = self._get_thread_lock(ctx.channel.id)
            async with lock:
                self.active_threads.add(ctx.channel.id)
                async with ctx.typing():
                    try:
                        contents = await self._build_thread_contents(
                            ctx.channel,
                            attachments_out=None,
                            cached_history=cached_history,
                        )
                        if not contents:
                            contents = [types.Content(role="user", parts=parts)]
                        text = await self._generate_ai_response(
                            contents, user_id=user_id_str, context=exec_context
                        )
                        discord_files = [
                            discord.File(
                                fp=io.BytesIO(f["bytes"]), filename=f["filename"]
                            )
                            for f in exec_context.get("out_files", [])
                        ]
                        await self._deliver_response(
                            channel=ctx.channel,
                            text=text,
                            ack_msg=ack_msg,
                            discord_files=discord_files,
                            reply_to=None,
                            telemetry=exec_context.get("telemetry"),
                        )
                    except Exception as e:
                        err_text = format_gemini_error(e, include_details=False)
                        if ack_msg:
                            try:
                                await ack_msg.edit(content=err_text)
                            except Exception:
                                await ctx.send(err_text)
                        else:
                            await ctx.send(err_text)
            return

        # Case 2: Direct Message (Threads not supported in DMs)
        if isinstance(ctx.channel, discord.DMChannel):
            async with ctx.typing():
                try:
                    contents = [types.Content(role="user", parts=parts)]
                    text = await self._generate_ai_response(
                        contents, user_id=user_id_str, context=exec_context
                    )
                    discord_files = [
                        discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                        for f in exec_context.get("out_files", [])
                    ]
                    await self._deliver_response(
                        channel=ctx.channel,
                        text=text,
                        ack_msg=ack_msg,
                        discord_files=discord_files,
                        reply_to=None,
                        telemetry=exec_context.get("telemetry"),
                    )
                except Exception as e:
                    err_text = format_gemini_error(e, include_details=False)
                    if ack_msg:
                        try:
                            await ack_msg.edit(content=err_text)
                        except Exception:
                            await ctx.send(err_text)
                    else:
                        await ctx.send(err_text)
            return

        # Case 3: Guild Text Channel (Create a thread)
        async with ctx.typing():
            try:
                contents = None
                if ctx.message.reference and ctx.message.reference.message_id:
                    contents = await self._build_reply_chain_contents(
                        ctx.message, attachments_out=None, cached_history=cached_history
                    )
                if not contents:
                    contents = [types.Content(role="user", parts=parts)]
                text = await self._generate_ai_response(
                    contents, user_id=user_id_str, context=exec_context
                )
            except Exception as e:
                err_text = format_gemini_error(e, include_details=False)
                if ack_msg:
                    try:
                        await ack_msg.edit(content=err_text)
                    except Exception:
                        await ctx.send(err_text)
                else:
                    await ctx.send(err_text)
                return

            discord_files = [
                discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                for f in exec_context.get("out_files", [])
            ]
            thread = None
            if hasattr(ctx.message, "create_thread"):
                try:
                    has_img = any(
                        self._get_image_mime(a.filename, a.content_type)
                        for a in ctx.message.attachments
                    )
                    has_doc = any(
                        self._get_document_mime(a.filename, a.content_type)
                        for a in ctx.message.attachments
                    )
                    thread_prompt = prompt.strip() or (
                        "Image Memo"
                        if has_img
                        else ("Document Memo" if has_doc else "Audio Memo")
                    )
                    thread_name = self._generate_thread_name(thread_prompt)
                    thread = await ctx.message.create_thread(
                        name=thread_name, auto_archive_duration=1440
                    )
                    self.active_threads.add(thread.id)
                except Exception as e:
                    print(f"Failed to create thread for ask prefix command: {e}")
                    thread = None

            if thread:
                if ack_msg:
                    try:
                        await ack_msg.delete()
                    except Exception:
                        pass
                await self._deliver_response(
                    channel=thread,
                    text=text,
                    ack_msg=None,
                    discord_files=discord_files,
                    telemetry=exec_context.get("telemetry"),
                )
            else:
                await self._deliver_response(
                    channel=ctx.channel,
                    text=text,
                    ack_msg=ack_msg,
                    discord_files=discord_files,
                    reply_to=ctx.message,
                    telemetry=exec_context.get("telemetry"),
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
                "Gemini API key is not configured.", ephemeral=True
            )
            return

        force_stage = isinstance(interaction.channel, discord.Thread)
        parts: list[types.Part] = []
        attachments_out: list[dict] = []

        if image:
            mime = self._get_image_mime(image.filename, image.content_type)
            if mime:
                try:
                    img_bytes = await self._read_attachment_bytes(image)
                    if img_bytes:
                        attachments_out.append(
                            {
                                "filename": image.filename,
                                "bytes": img_bytes,
                                "content_type": mime,
                            }
                        )
                        part = await stage_or_inline_part(
                            self.client,
                            filename=image.filename,
                            file_bytes=img_bytes,
                            mime_type=mime,
                            attachment_id=getattr(image, "id", None),
                            force_stage=force_stage,
                        )
                        parts.append(part)
                except Exception as e:
                    print(f"Failed to read slash image attachment: {e}")
                    sentry_sdk.capture_exception(e)

        if audio:
            mime = self._get_audio_mime(audio.filename, audio.content_type)
            if mime:
                try:
                    audio_bytes = await self._read_attachment_bytes(audio)
                    if audio_bytes:
                        attachments_out.append(
                            {
                                "filename": audio.filename,
                                "bytes": audio_bytes,
                                "content_type": mime,
                            }
                        )
                        part = await stage_or_inline_part(
                            self.client,
                            filename=audio.filename,
                            file_bytes=audio_bytes,
                            mime_type=mime,
                            attachment_id=getattr(audio, "id", None),
                            force_stage=force_stage,
                        )
                        parts.append(part)
                except Exception as e:
                    print(f"Failed to read slash audio attachment: {e}")
                    sentry_sdk.capture_exception(e)

        if file:
            doc_mime = (
                self._get_document_mime(file.filename, file.content_type)
                or self._get_image_mime(file.filename, file.content_type)
                or self._get_audio_mime(file.filename, file.content_type)
                or "application/octet-stream"
            )
            try:
                file_bytes = await self._read_attachment_bytes(file)
                if file_bytes:
                    attachments_out.append(
                        {
                            "filename": file.filename,
                            "bytes": file_bytes,
                            "content_type": doc_mime,
                        }
                    )
                    if doc_mime != "application/octet-stream":
                        part = await stage_or_inline_part(
                            self.client,
                            filename=file.filename,
                            file_bytes=file_bytes,
                            mime_type=doc_mime,
                            attachment_id=getattr(file, "id", None),
                            force_stage=force_stage,
                        )
                        parts.append(part)
            except Exception as e:
                print(f"Failed to read slash file attachment: {e}")
                sentry_sdk.capture_exception(e)

        clean_prompt = prompt.strip()
        if clean_prompt:
            parts.append(types.Part.from_text(text=clean_prompt))

        if not parts:
            await interaction.response.send_message(
                "Please provide a prompt, image, audio, or document file.",
                ephemeral=True,
            )
            return

        cached_history = None
        if hasattr(interaction.channel, "history"):
            try:
                cached_history = [
                    m async for m in interaction.channel.history(limit=15)
                ]
            except Exception:
                cached_history = None

        user_id_str = str(interaction.user.id)
        att_context = await self._gather_context_attachments(
            channel=interaction.channel,
            explicit_attachments=attachments_out,
            cached_history=cached_history,
        )
        exec_context = {
            "attachments": att_context["attachments"],
            "current_attachments": att_context["current_attachments"],
            "reply_attachments": att_context["reply_attachments"],
            "history_attachments": att_context["history_attachments"],
            "interaction": interaction,
            "guild": interaction.guild,
            "channel": interaction.channel,
            "out_files": [],
        }

        # Defer response since Gemini generation takes time
        await interaction.response.defer()

        # Case 1: Inside an existing thread
        if isinstance(interaction.channel, discord.Thread):
            lock = self._get_thread_lock(interaction.channel.id)
            async with lock:
                self.active_threads.add(interaction.channel.id)
                try:
                    contents = await self._build_thread_contents(
                        interaction.channel,
                        additional_parts=parts,
                        attachments_out=None,
                        cached_history=cached_history,
                    )
                    if not contents:
                        contents = [types.Content(role="user", parts=parts)]
                    text = await self._generate_ai_response(
                        contents, user_id=user_id_str, context=exec_context
                    )
                    if not text:
                        await interaction.followup.send(
                            "Received empty response from Gemini."
                        )
                        return
                    telemetry = exec_context.get("telemetry")
                    if telemetry:
                        footer = render_footer(
                            duration_s=telemetry.get("duration_s"),
                            total_tokens=telemetry.get("total_tokens"),
                            tool_calls=telemetry.get("tool_calls", 0),
                        )
                        if footer:
                            text = f"{text.rstrip()}\n\n{footer}"
                    discord_files = [
                        discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                        for f in exec_context.get("out_files", [])
                    ]
                    chunks = split_message(text)
                    for i, chunk in enumerate(chunks):
                        if i == 0 and discord_files:
                            await interaction.followup.send(chunk, files=discord_files)
                        else:
                            await interaction.followup.send(chunk)
                except Exception as e:
                    await interaction.followup.send(
                        format_gemini_error(e, include_details=True)
                    )
            return

        # Case 2: DM Channel (no threads)
        if isinstance(interaction.channel, discord.DMChannel):
            try:
                contents = [types.Content(role="user", parts=parts)]
                text = await self._generate_ai_response(
                    contents, user_id=user_id_str, context=exec_context
                )
                if not text:
                    await interaction.followup.send(
                        "Received empty response from Gemini."
                    )
                    return
                telemetry = exec_context.get("telemetry")
                if telemetry:
                    footer = render_footer(
                        duration_s=telemetry.get("duration_s"),
                        total_tokens=telemetry.get("total_tokens"),
                        tool_calls=telemetry.get("tool_calls", 0),
                    )
                    if footer:
                        text = f"{text.rstrip()}\n\n{footer}"
                discord_files = [
                    discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                    for f in exec_context.get("out_files", [])
                ]
                chunks = split_message(text)
                for i, chunk in enumerate(chunks):
                    if i == 0 and discord_files:
                        await interaction.followup.send(chunk, files=discord_files)
                    else:
                        await interaction.followup.send(chunk)
            except Exception as e:
                await interaction.followup.send(
                    format_gemini_error(e, include_details=True)
                )
            return

        # Case 3: Guild Text Channel (Create a thread)
        try:
            contents = [types.Content(role="user", parts=parts)]
            text = await self._generate_ai_response(
                contents, user_id=user_id_str, context=exec_context
            )
            if not text:
                await interaction.followup.send("Received empty response from Gemini.")
                return
        except Exception as e:
            await interaction.followup.send(
                format_gemini_error(e, include_details=True)
            )
            return

        telemetry = exec_context.get("telemetry")
        if telemetry:
            footer = render_footer(
                duration_s=telemetry.get("duration_s"),
                total_tokens=telemetry.get("total_tokens"),
                tool_calls=telemetry.get("tool_calls", 0),
            )
            if footer:
                text = f"{text.rstrip()}\n\n{footer}"
        chunks = split_message(text)
        discord_files = [
            discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
            for f in exec_context.get("out_files", [])
        ]
        thread = None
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
                thread_title = clean_prompt or (
                    "Image Memo"
                    if image
                    else ("Document Memo" if file else "Audio Memo")
                )
                thread_name = self._generate_thread_name(thread_title)
                thread = await msg.create_thread(
                    name=thread_name, auto_archive_duration=1440
                )
                self.active_threads.add(thread.id)
        except Exception as e:
            print(f"Failed to create thread for slash ask command: {e}")
            thread = None

        if thread:
            for i, chunk in enumerate(chunks):
                if i == 0 and discord_files:
                    await thread.send(chunk, files=discord_files)
                else:
                    await thread.send(chunk)
        else:
            for i, chunk in enumerate(chunks):
                if i == 0 and discord_files:
                    await interaction.followup.send(chunk, files=discord_files)
                else:
                    await interaction.followup.send(chunk)

    @app_commands.command(
        name="reset_ai_preferences",
        description="Emergency reset to clear all your saved AI preferences and custom instructions.",
    )
    async def reset_ai_preferences_slash(self, interaction: discord.Interaction):
        """Instantly wipes custom PocketBase instructions and clears the local cache."""
        await interaction.response.defer(ephemeral=True)
        user_id = str(interaction.user.id)
        clean_did = "".join(c for c in user_id if c.isdigit())

        pb_user_id = await run_in_executor(get_discord_user_id, clean_did)
        if not pb_user_id:
            self.set_cached_user_instructions(clean_did, [])
            await interaction.followup.send(
                "You don't have a linked Shisho account. No custom preferences were found to reset.",
                ephemeral=True,
            )
            return

        success = await run_in_executor(clear_user_instructions, clean_did)
        self.set_cached_user_instructions(clean_did, [])

        if success:
            await interaction.followup.send(
                "🧹 Your AI preferences and custom instructions have been completely reset.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "⚠️ An error occurred while resetting your preferences. Please try again later.",
                ephemeral=True,
            )

    @commands.command(name="reset_ai_preferences")
    async def reset_ai_preferences_cmd(self, ctx: commands.Context):
        """Emergency reset to clear all your saved AI preferences and custom instructions."""
        user_id = str(ctx.author.id)
        clean_did = "".join(c for c in user_id if c.isdigit())

        pb_user_id = await run_in_executor(get_discord_user_id, clean_did)
        if not pb_user_id:
            self.set_cached_user_instructions(clean_did, [])
            await ctx.send(
                "You don't have a linked Shisho account. No custom preferences were found to reset."
            )
            return

        success = await run_in_executor(clear_user_instructions, clean_did)
        self.set_cached_user_instructions(clean_did, [])

        if success:
            await ctx.send(
                "🧹 Your AI preferences and custom instructions have been completely reset."
            )
        else:
            await ctx.send(
                "⚠️ An error occurred while resetting your preferences. Please try again later."
            )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        # Ignore prefix commands so process_commands handles them
        if message.content.startswith("!"):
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
        is_reply_to_bot = False
        referenced_msg = None
        if is_reply:
            if isinstance(message.reference.resolved, discord.Message) or (
                hasattr(message.reference.resolved, "clean_content")
                and not isinstance(
                    message.reference.resolved, discord.DeletedReferencedMessage
                )
            ):
                referenced_msg = message.reference.resolved
            elif message.reference.message_id:
                try:
                    ref_channel = message.channel
                    if (
                        message.reference.channel_id
                        and message.reference.channel_id != message.channel.id
                    ):
                        ref_channel = self.bot.get_channel(
                            message.reference.channel_id
                        ) or await self.bot.fetch_channel(message.reference.channel_id)
                    if ref_channel and hasattr(ref_channel, "fetch_message"):
                        referenced_msg = await ref_channel.fetch_message(
                            message.reference.message_id
                        )
                except Exception:
                    referenced_msg = None
            if (
                referenced_msg
                and not isinstance(referenced_msg, discord.DeletedReferencedMessage)
                and hasattr(referenced_msg, "author")
                and self.bot.user
                and referenced_msg.author.id == self.bot.user.id
            ):
                is_reply_to_bot = True

        # We respond if:
        # 1. The message is in DMs (talking directly to the bot), OR
        # 2. The bot was @mentioned anywhere, OR
        # 3. The message is a direct reply to one of the bot's messages, OR
        # 4. The message is inside an active AI chat thread
        if not is_dm and not is_bot_mentioned and not is_reply_to_bot:
            if not is_in_thread:
                return
            if not await self._is_ai_chat_thread(message.channel):
                return
        else:
            # If in thread and bot was mentioned/replied to, check it's not a concierge thread
            if is_in_thread and (
                message.channel.name.startswith("Recommend: ")
                or message.channel.name.startswith("Recommendations: ")
            ):
                return

        # Verify user authorization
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
                    await message.channel.send(
                        "❌ Gemini API key is not configured. Please set GEMINI_API_KEY in the environment."
                    )
                except Exception:
                    pass
            return

        # Check if there is text, audio attachments, image attachments, document attachments, or excel attachments
        has_audio = any(
            self._get_audio_mime(att.filename, att.content_type)
            for att in message.attachments
        )
        has_image = any(
            self._get_image_mime(att.filename, att.content_type)
            for att in message.attachments
        )
        has_document = any(
            self._get_document_mime(att.filename, att.content_type)
            for att in message.attachments
        )
        has_excel = any(
            self._get_excel_mime(att.filename, att.content_type)
            for att in message.attachments
        )
        has_any_att = bool(message.attachments)

        clean_text = message.clean_content
        if self.bot.user:
            bot_name = getattr(self.bot.user, "name", "")
            if isinstance(bot_name, str) and bot_name:
                clean_text = re.sub(
                    rf"@{re.escape(bot_name)}(?:\b|\s+|$)",
                    "",
                    clean_text,
                    flags=re.IGNORECASE,
                ).strip()
            guild = getattr(message, "guild", None)
            me = getattr(guild, "me", None) if guild else None
            nick = getattr(me, "nick", None) if me else None
            if isinstance(nick, str) and nick:
                clean_text = re.sub(
                    rf"@{re.escape(nick)}(?:\b|\s+|$)",
                    "",
                    clean_text,
                    flags=re.IGNORECASE,
                ).strip()
            bot_id = getattr(self.bot.user, "id", None)
            if bot_id:
                clean_text = re.sub(rf"<@!?{bot_id}>", "", clean_text).strip()

        if (
            not clean_text
            and not has_audio
            and not has_image
            and not has_document
            and not has_excel
            and not has_any_att
            and not is_reply
        ):
            if is_dm:
                print(
                    f"[AIChat] Received DM with empty text from {message.author} (ID: {message.author.id}). Ensure 'Message Content Intent' is enabled in the Discord Developer Portal."
                )
            return

        user_id_str = str(message.author.id)

        # Post immediate acknowledgment before downloading attachments or invoking AI
        ack_msg = None
        if is_dm or is_in_thread:
            try:
                ack_msg = await message.channel.send("Working on it...")
            except Exception:
                ack_msg = None
        else:
            try:
                ack_msg = await message.reply("Working on it...")
            except Exception:
                try:
                    ack_msg = await message.channel.send("Working on it...")
                except Exception:
                    ack_msg = None

        cached_history = None
        if hasattr(message.channel, "history"):
            try:
                cached_history = [m async for m in message.channel.history(limit=15)]
            except Exception:
                cached_history = None

        att_context = await self._gather_context_attachments(
            current_message=message,
            channel=message.channel,
            cached_history=cached_history,
        )
        exec_context = {
            "attachments": att_context["attachments"],
            "current_attachments": att_context["current_attachments"],
            "reply_attachments": att_context["reply_attachments"],
            "history_attachments": att_context["history_attachments"],
            "message": message,
            "guild": getattr(message, "guild", None),
            "channel": message.channel,
            "out_files": [],
        }

        # Case 1: Message is inside a thread
        if is_in_thread:
            lock = self._get_thread_lock(message.channel.id)
            async with lock:
                self.active_threads.add(message.channel.id)
                async with message.channel.typing():
                    try:
                        if is_reply:
                            contents = await self._build_reply_chain_contents(
                                message,
                                attachments_out=None,
                                cached_history=cached_history,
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
                                force_stage=True,
                            )
                            if parts:
                                contents = [types.Content(role="user", parts=parts)]
                        if not contents:
                            if ack_msg:
                                try:
                                    await ack_msg.delete()
                                except Exception:
                                    pass
                            return
                        text = await self._generate_ai_response(
                            contents, user_id=user_id_str, context=exec_context
                        )
                        discord_files = [
                            discord.File(
                                fp=io.BytesIO(f["bytes"]), filename=f["filename"]
                            )
                            for f in exec_context.get("out_files", [])
                        ]
                        await self._deliver_response(
                            channel=message.channel,
                            text=text,
                            ack_msg=ack_msg,
                            discord_files=discord_files,
                            reply_to=None,
                            telemetry=exec_context.get("telemetry"),
                        )
                    except Exception as e:
                        sentry_sdk.capture_exception(e)
                        err_text = format_gemini_error(e, include_details=False)
                        if ack_msg:
                            try:
                                await ack_msg.edit(content=err_text)
                            except Exception:
                                await message.channel.send(err_text)
                        else:
                            await message.channel.send(err_text)
            return

        # Case 2: Message is in DM (Maintains multi-turn context from DM history)
        if is_dm:
            async with message.channel.typing():
                try:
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
                            message, is_prefix=False, attachments_out=None
                        )
                        if parts:
                            contents = [types.Content(role="user", parts=parts)]
                    if not contents:
                        if ack_msg:
                            try:
                                await ack_msg.delete()
                            except Exception:
                                pass
                        return
                    text = await self._generate_ai_response(
                        contents, user_id=user_id_str, context=exec_context
                    )
                    discord_files = [
                        discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                        for f in exec_context.get("out_files", [])
                    ]
                    await self._deliver_response(
                        channel=message.channel,
                        text=text,
                        ack_msg=ack_msg,
                        discord_files=discord_files,
                        reply_to=None,
                        telemetry=exec_context.get("telemetry"),
                    )
                except Exception as e:
                    sentry_sdk.capture_exception(e)
                    err_text = format_gemini_error(e, include_details=False)
                    if ack_msg:
                        try:
                            await ack_msg.edit(content=err_text)
                        except Exception:
                            await message.channel.send(err_text)
                    else:
                        await message.channel.send(err_text)
            return

        # Case 3: Message is in a Guild Text Channel
        async with message.channel.typing():
            try:
                contents = None
                if is_reply:
                    contents = await self._build_reply_chain_contents(
                        message, attachments_out=None, cached_history=cached_history
                    )
                else:
                    parts = await self._extract_message_parts(
                        message, is_prefix=False, attachments_out=None
                    )
                    if parts:
                        contents = [types.Content(role="user", parts=parts)]
                if not contents:
                    parts = await self._extract_message_parts(
                        message, is_prefix=False, attachments_out=None
                    )
                    if not parts:
                        if ack_msg:
                            try:
                                await ack_msg.delete()
                            except Exception:
                                pass
                        return
                    contents = [types.Content(role="user", parts=parts)]

                text = await self._generate_ai_response(
                    contents, user_id=user_id_str, context=exec_context
                )
                if not text or text.strip() == "[NO_ACTION]":
                    if ack_msg:
                        try:
                            await ack_msg.delete()
                        except Exception:
                            pass
                    return
            except Exception as e:
                sentry_sdk.capture_exception(e)
                err_text = format_gemini_error(e, include_details=False)
                if ack_msg:
                    try:
                        await ack_msg.edit(content=err_text)
                    except Exception:
                        await message.channel.send(err_text)
                else:
                    await message.channel.send(err_text)
                return

            discord_files = [
                discord.File(fp=io.BytesIO(f["bytes"]), filename=f["filename"])
                for f in exec_context.get("out_files", [])
            ]
            chunks = split_message(text)
            should_create_thread = self._should_create_thread(clean_text, text, chunks)

            thread = None
            if should_create_thread and hasattr(message, "create_thread"):
                try:
                    thread_title = clean_text or (
                        "Spreadsheet Chat"
                        if has_excel
                        else (
                            "Image Chat"
                            if has_image
                            else ("Document Chat" if has_document else "AI Chat")
                        )
                    )
                    thread_name = self._generate_thread_name(thread_title)
                    thread = await message.create_thread(
                        name=thread_name, auto_archive_duration=1440
                    )
                    self.active_threads.add(thread.id)
                except Exception as e:
                    print(f"Failed to create thread for mention: {e}")
                    thread = None

            if thread:
                if ack_msg:
                    try:
                        await ack_msg.delete()
                    except Exception:
                        pass
                await self._deliver_response(
                    channel=thread,
                    text=text,
                    ack_msg=None,
                    discord_files=discord_files,
                    telemetry=exec_context.get("telemetry"),
                )
            else:
                await self._deliver_response(
                    channel=message.channel,
                    text=text,
                    ack_msg=ack_msg,
                    discord_files=discord_files,
                    reply_to=message,
                    telemetry=exec_context.get("telemetry"),
                )


async def setup(bot):
    await bot.add_cog(AIChat(bot))
