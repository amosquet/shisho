import os
import re

import discord
import sentry_sdk
from discord import app_commands
from discord.ext import commands
from google.genai import types

from utils.concierge import (
    MISSING_KEY_PREFIX_MESSAGE,
    BaseConciergeCog,
    build_thread_contents,
    extract_trailing_json_list,
    generate_thread_name,
    is_concierge_thread,
    is_title_on_list,
    normalize_title,
)
from utils.discord_helpers import format_for_discord
from utils.llm import (
    format_gemini_error,
    generate_content_with_retry,
    get_gemini_client,
    get_gemini_model,
)

CONCIERGE_PROMPT = """You are an expert Book Concierge. You provide highly specific and thoughtful book recommendations based on the user's queries.
You can answer questions about books, summarize plots, and suggest reading orders.

Keep your responses extremely concise. Do not use conversational filler, pleasantries, or introductory/concluding remarks. Get straight to the point and only provide the requested information or recommendations.

CRITICAL RULES:
1. EXCLUSION RULE: You MUST NEVER recommend any book that is already on the user's reading list, regardless of status (read, reading, planned, dropped). Every recommended book MUST be a new title not found on the reading list.
2. If your response includes book recommendations or mentions specific books that the user might want to read, you MUST append a JSON block at the very end of your response containing a list of those book titles.

The JSON block must be formatted EXACTLY like this:
```json
[
  "Book Title 1",
  "Book Title 2"
]
```
Ensure it is a valid JSON array of strings. Do not include authors or any other information in this JSON array, just the plain titles.
If you are NOT recommending any books (e.g., just answering a general question), do NOT include the JSON block.
"""

_BOOK_STARTER_RE = re.compile(
    r"\*\*(?:Recommendations?):\*\*\s*(.+)", re.DOTALL | re.IGNORECASE
)
_BOOK_PREFIX_RE = re.compile(r"^!recommend\s*", re.IGNORECASE)
_BOOK_THREAD_PREFIXES = ("Recommend: ", "Recommendations: ")
_BOOK_STARTER_CMD_PREFIXES = ("!recommend",)
_BOOK_STARTER_MARKERS = ("**Recommendations:**", "**Book Recommendations**")
_BOOK_DEFAULT_PROMPT = (
    "Please recommend some good books based on my reading list."
)


class BookSelect(discord.ui.Select):
    def __init__(self, book_titles: list[str]):
        # Options must be limited to 25 items and labels max 100 chars
        options = [
            discord.SelectOption(label=title[:100], description="Add to Reading List")
            for title in book_titles[:25]
        ]

        super().__init__(
            placeholder="Select a book to instantly add it to your Planned list...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        selected_title = self.values[0]

        readinglist_cog = interaction.client.get_cog("ReadingList")
        if not readinglist_cog:
            await interaction.followup.send(
                "Required system (ReadingList) is currently offline.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"Looking up details for **{selected_title}**...", ephemeral=True
        )

        try:
            from utils import google_books

            api_key = os.getenv("GOOGLE_BOOKS_API_KEY")
            book_data = None
            if api_key:
                book_data = await google_books.fetch_book_data(selected_title, api_key)

            if isinstance(book_data, dict):
                title = book_data.get("title", selected_title)
                authors = book_data.get("authors", ["Unknown Author"])
                author = (
                    ", ".join(authors) if isinstance(authors, list) else str(authors)
                )
                publish_date = book_data.get("publishedDate", "")
                isbn = book_data.get("isbn", "")
                image_url = book_data.get("thumbnail", "")
                desc = book_data.get("description", "")
                description = desc if desc != "No description available." else ""
            else:
                title = selected_title
                author = "Unknown Author"
                publish_date = ""
                isbn = ""
                image_url = ""
                description = ""

            cover_filename = None
            cover_data = None
            if image_url:
                cover_filename, cover_data = await google_books.download_image(
                    image_url
                )

            await readinglist_cog.add_book_to_pocketbase(
                discord_id=str(interaction.user.id),
                title=title,
                author=author,
                status_val="planned",
                publish_date=publish_date if publish_date != "Unknown" else "",
                isbn=isbn,
                final_start_date="",
                final_end_date="",
                image_url=image_url,
                description=description,
                cover_filename=cover_filename,
                cover_data=cover_data,
            )

            await interaction.followup.send(
                f"✅ Successfully added **{title}** by {author} to your Planned reading list!",
                ephemeral=True,
            )

        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(
                f"❌ An error occurred while adding the book: {e}", ephemeral=True
            )


class ConciergeView(discord.ui.View):
    def __init__(self, book_titles: list[str]):
        super().__init__(timeout=3600)  # 1 hour timeout
        self.add_item(BookSelect(book_titles))


class BookConcierge(BaseConciergeCog):
    """AI Book Concierge for recommendations with threaded conversations."""

    COG_NAME = "BookConcierge"

    def __init__(self, bot):
        api_key = os.getenv("GEMINI_API_KEY")
        super().__init__(bot, api_key=api_key, client=get_gemini_client(api_key))

    def _generate_thread_name(self, prompt: str) -> str:
        return generate_thread_name(
            prompt,
            prefix="Recommend: ",
            fallback="Recommend: Book Recommendations",
        )

    def extract_book_titles(self, text: str) -> tuple[str, list[str]]:
        """Extracts the JSON block of book titles from the response if present."""
        clean_text, parsed = extract_trailing_json_list(text)
        if not parsed:
            return clean_text, []
        titles = [str(item) for item in parsed if isinstance(item, str)]
        return clean_text, titles

    @staticmethod
    def _strip_book_prefix(text: str) -> str:
        return _BOOK_PREFIX_RE.sub("", text).strip()

    async def _build_thread_contents(
        self, thread: discord.Thread, additional_prompt: str | None = None
    ) -> list[types.Content]:
        return await build_thread_contents(
            thread=thread,
            bot_user=self.bot.user,
            starter_re=_BOOK_STARTER_RE,
            starter_label="Book Recommendations",
            default_prompt=_BOOK_DEFAULT_PROMPT,
            strip_prefix_fn=self._strip_book_prefix,
            extract_fn=self.extract_book_titles,
            additional_prompt=additional_prompt,
        )

    async def _is_concierge_thread(self, thread: discord.Thread) -> bool:
        return await is_concierge_thread(
            thread=thread,
            name_prefixes=_BOOK_THREAD_PREFIXES,
            starter_cmd_prefixes=_BOOK_STARTER_CMD_PREFIXES,
            starter_markers=_BOOK_STARTER_MARKERS,
            active_threads=self.active_threads,
        )

    @staticmethod
    def _normalize_title(title: str) -> str:
        return normalize_title(title, strip_year=False)

    def _is_book_on_list(self, candidate_title: str, user_books: list[dict]) -> bool:
        return is_title_on_list(candidate_title, user_books, strip_year=False)

    def _filter_out_existing_books(
        self, titles: list[str], user_books: list[dict]
    ) -> list[str]:
        return [t for t in titles if not self._is_book_on_list(t, user_books)]

    async def _fetch_user_reading_list(self, user_id: str) -> list[dict]:
        if not user_id:
            return []
        reading_list_cog = self.bot.get_cog("ReadingList")
        if not reading_list_cog:
            return []
        try:
            return await reading_list_cog.fetch_reading_list(user_id)
        except Exception as e:
            print(f"Failed to fetch reading list for user {user_id}: {e}")
            return []

    def _format_reading_list_context(self, books: list[dict]) -> str:
        if not books:
            return ""
        lines = []
        for b in books:
            title = b.get("title", "Unknown Title")
            author = b.get("author", "Unknown Author")
            status = b.get("status", "unknown")
            lines.append(f"- {title} by {author} (Status: {status})")
        return "\n".join(lines)

    def _get_system_instruction(self, user_books: list[dict] | None = None) -> str:
        prompt = CONCIERGE_PROMPT
        if user_books:
            formatted_list = self._format_reading_list_context(user_books)
            if formatted_list:
                prompt += (
                    "\nUSER'S CURRENT READING LIST (DO NOT RECOMMEND ANY OF THESE TITLES):\n"
                    f"{formatted_list}\n"
                )
        return prompt

    async def _generate_ai_response(
        self,
        contents: list[types.Content] | str,
        user_id: str = "",
        user_books: list[dict] | None = None,
    ) -> tuple[str, list[str]]:
        if user_books is None and user_id:
            user_books = await self._fetch_user_reading_list(user_id)

        sys_prompt = self._get_system_instruction(user_books)
        config = types.GenerateContentConfig(
            system_instruction=sys_prompt, tools=[{"google_search": {}}]
        )

        model_name = get_gemini_model()
        response = await generate_content_with_retry(
            self.client,
            model=model_name,
            contents=contents,
            config=config,
        )

        text = response.text or ""
        if not text:
            return "", []

        clean_text, titles = self.extract_book_titles(text)
        clean_text = format_for_discord(clean_text)
        if user_books and titles:
            titles = self._filter_out_existing_books(titles, user_books)
        return clean_text, titles

    async def build_personalized_query(
        self, user_id: str, user_books: list[dict] | None = None
    ) -> str:
        if user_books is None:
            user_books = await self._fetch_user_reading_list(user_id)

        if user_books:
            past_books = [
                f"- {b['title']} by {b['author']} (Status: {b['status']})"
                for b in user_books
                if b.get("status") in ["read", "reading", "planned"]
            ]
            if past_books:
                books_str = "\n".join(past_books[::-1][:30])
                return (
                    "I am looking for book recommendations tailored to my tastes. "
                    "Here are some books from my reading list for reference:\n"
                    f"{books_str}\n\n"
                    "Please recommend some new books for me that I might like based on this list, "
                    "but do NOT recommend any book that is already on my reading list!"
                )
        return (
            "Please recommend some good books for me! "
            "(Do not recommend any books that are already on my reading list.)"
        )

    async def process_query(self, query: str, user_id: str) -> tuple[str, list[str]]:
        if not self.client:
            return MISSING_KEY_PREFIX_MESSAGE, []

        user_books = await self._fetch_user_reading_list(user_id)
        actual_query = query.strip() if query else ""
        if not actual_query:
            actual_query = await self.build_personalized_query(
                user_id, user_books=user_books
            )

        try:
            return await self._generate_ai_response(
                actual_query, user_id=user_id, user_books=user_books
            )
        except Exception as e:
            return format_gemini_error(e, include_details=True), []

    @staticmethod
    def _make_view(titles: list[str]) -> discord.ui.View | None:
        return ConciergeView(titles) if titles else None

    @commands.command(
        name="recommend",
        help="Ask the AI Book Concierge for book recommendations.",
    )
    async def recommend_prefix(self, ctx: commands.Context, *, query: str = ""):
        await self._run_prefix_flow(
            ctx,
            query,
            fetch_items_fn=self._fetch_user_reading_list,
            build_query_fn=lambda uid, items: self.build_personalized_query(
                uid, user_books=items
            ),
            build_thread_contents_fn=self._build_thread_contents,
            generate_fn=lambda contents, uid, items: self._generate_ai_response(
                contents, user_id=uid, user_books=items
            ),
            make_view_fn=self._make_view,
            thread_name_fn=self._generate_thread_name,
            format_error_fn=lambda e: format_gemini_error(e, include_details=False),
            log_label="recommend",
        )

    @app_commands.command(
        name="recommend", description="Ask the AI Book Concierge for recommendations"
    )
    @app_commands.describe(
        query="Your query (leave blank for personalized recommendations)"
    )
    async def recommend_slash(
        self, interaction: discord.Interaction, query: str | None = None
    ):
        await self._handle_slash_command(interaction, query)

    async def _handle_slash_command(
        self, interaction: discord.Interaction, query: str | None
    ):
        await self._run_slash_flow(
            interaction,
            query,
            fetch_items_fn=self._fetch_user_reading_list,
            build_query_fn=lambda uid, items: self.build_personalized_query(
                uid, user_books=items
            ),
            build_thread_contents_fn=self._build_thread_contents,
            generate_fn=lambda contents, uid, items: self._generate_ai_response(
                contents, user_id=uid, user_books=items
            ),
            make_view_fn=self._make_view,
            thread_name_fn=self._generate_thread_name,
            starter_content_fn=lambda q: (
                f"📚 **Recommendations:** {q}" if q else "📚 **Book Recommendations**"
            ),
            format_error_fn=lambda e: format_gemini_error(e, include_details=True),
            log_label="recommend",
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self._run_thread_message_flow(
            message,
            is_concierge_thread_fn=self._is_concierge_thread,
            fetch_items_fn=self._fetch_user_reading_list,
            build_thread_contents_fn=self._build_thread_contents,
            generate_fn=lambda contents, uid, items: self._generate_ai_response(
                contents, user_id=uid, user_books=items
            ),
            make_view_fn=self._make_view,
            format_error_fn=lambda e: format_gemini_error(e, include_details=False),
        )


async def setup(bot):
    await bot.add_cog(BookConcierge(bot))
