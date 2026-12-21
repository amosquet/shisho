"""
cogs/movie_concierge.py - AI Movie & TV Concierge Cog for Shisho.
Provides watchlist-aware recommendations with Plex availability annotations,
threaded follow-ups, and 1-click Planned watchlist adding.
"""

import asyncio
import os
import re
from typing import Any

import discord
import sentry_sdk
from discord import app_commands
from discord.ext import commands
from google.genai import types

from cogs.watchlist import normalize_media_type
from utils import tmdb as tmdb_utils
from utils.concierge import (
    MISSING_KEY_PREFIX_MESSAGE,
    BaseConciergeCog,
    build_thread_contents,
    extract_trailing_json_list,
    generate_thread_name,
    is_concierge_thread,
    is_title_on_list,
    normalize_title,
    send_response_chunks,
)
from utils.discord_helpers import format_for_discord
from utils.llm import (
    format_gemini_error,
    generate_content_with_retry,
    get_gemini_client,
    get_gemini_model,
)

MOVIE_CONCIERGE_PROMPT = """You are an expert Movie Concierge. You provide sharp, thoughtful, and tailored movie and TV show recommendations based on the user's queries.
You can answer film and TV questions, suggest watch orders, discuss directors or showrunners, and curate double features.

Keep your responses extremely concise. Do not use conversational filler, pleasantries, or introductory/concluding remarks. Get straight to the point and only provide the requested information or recommendations.

CRITICAL RULES:
1. EXCLUSION RULE: You MUST NEVER recommend any movie or TV show that is already on the user's watchlist, regardless of status (watched, watching, planned, dropped). Every recommended title MUST be a new title not found on the watchlist.
2. TASTE SIGNALS: Favor styles, directors, showrunners, genres, and tones matching highly rated (4–5/5) or rewatched titles; avoid patterns similar to low-rated (<= 2/5) or dropped titles.
3. STRUCTURED JSON BLOCK: Whenever your response includes specific movie or TV show recommendations that the user might want to add to their watchlist, you MUST append a JSON code block at the very end formatted EXACTLY like this:
```json
[
  {"title": "Prisoners", "year": "2013", "media_type": "movie"},
  {"title": "Zodiac", "year": "2007", "media_type": "movie"}
]
```
Set `"media_type"` to `"movie"` or `"tv"`, and `"year"` to a 4-digit string (or `""` if unknown).
If you are NOT recommending specific titles (e.g., just answering a general question), omit the JSON block entirely.
"""

_MOVIE_STARTER_RE = re.compile(
    r"\*\*(?:Movie Recommendations?):\*\*\s*(.+)", re.DOTALL | re.IGNORECASE
)
_MOVIE_PREFIX_RE = re.compile(
    r"^!(?:movierecommend|movierec|movie)\b\s*", re.IGNORECASE
)
_MOVIE_THREAD_PREFIXES = ("Movie Concierge: ",)
_MOVIE_STARTER_CMD_PREFIXES = ("!movie", "!movierecommend", "!movierec")
_MOVIE_STARTER_MARKERS = (
    "**Movie Recommendations:**",
    "**Movie Recommendations**",
)
_MOVIE_DEFAULT_PROMPT = (
    "Please recommend some good movies or TV shows based on my watchlist."
)


class MovieSelect(discord.ui.Select):
    def __init__(self, candidates: list[dict[str, Any]]):
        self._candidates_by_key: dict[str, dict[str, Any]] = {}
        options: list[discord.SelectOption] = []

        for cand in candidates[:25]:
            if not isinstance(cand, dict):
                continue
            title = str(cand.get("title") or "").strip()
            if not title:
                continue
            year = str(cand.get("year") or "").strip()
            media_type = normalize_media_type(
                cand.get("media_type") or cand.get("mediaType")
            )
            in_plex = bool(cand.get("in_plex", False))

            key = str(len(options))
            self._candidates_by_key[key] = {
                "title": title,
                "year": year,
                "media_type": media_type,
                "in_plex": in_plex,
            }

            label = (f"{title} ({year})" if year else title)[:100]
            emoji = "📺" if media_type == "tv" else "🎬"
            desc = (
                "On Plex · Add to Planned Watchlist"
                if in_plex
                else "Add to Planned Watchlist"
            )[:100]

            options.append(
                discord.SelectOption(
                    label=label,
                    value=key,
                    emoji=emoji,
                    description=desc,
                )
            )

        super().__init__(
            placeholder="Select a title to instantly add it to your Planned watchlist...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        watchlist_cog = interaction.client.get_cog("Watchlist")
        if not watchlist_cog:
            await interaction.followup.send(
                "Required system (Watchlist) is currently offline.",
                ephemeral=True,
            )
            return

        candidate = self._candidates_by_key.get(self.values[0])
        if not candidate:
            await interaction.followup.send(
                "❌ Could not resolve the selected title.",
                ephemeral=True,
            )
            return

        cand_title = candidate["title"]
        cand_year = str(candidate.get("year") or "").strip()
        cand_type = normalize_media_type(candidate.get("media_type"))

        await interaction.followup.send(
            f"Looking up details for **{cand_title}**...",
            ephemeral=True,
        )

        try:
            media_data = await tmdb_utils.fetch_media_data(
                cand_title,
                media_type=cand_type,
                year=cand_year or None,
                api_key=os.getenv("TMDB_API_KEY"),
            )

            if isinstance(media_data, dict):
                title = str(media_data.get("title") or cand_title).strip()
                media_type = normalize_media_type(
                    media_data.get("mediaType") or cand_type
                )
                creator = str(media_data.get("creator") or "").strip()
                release_date = str(
                    media_data.get("releaseDate") or cand_year or ""
                ).strip()
                tmdb_id = str(media_data.get("tmdbId") or "").strip()
                imdb_id = str(media_data.get("imdbId") or "").strip()
                runtime = int(media_data.get("runtime") or 0)
                total_seasons = int(media_data.get("totalSeasons") or 0)
                total_episodes = int(media_data.get("totalEpisodes") or 0)
                description = str(media_data.get("description") or "").strip()
                image_url = str(media_data.get("imageUrl") or "").strip()
            else:
                title = cand_title
                media_type = cand_type
                creator = ""
                release_date = cand_year
                tmdb_id = ""
                imdb_id = ""
                runtime = 0
                total_seasons = 0
                total_episodes = 0
                description = ""
                image_url = ""

            cover_filename = None
            cover_data = None
            if image_url:
                cover_filename, cover_data = await tmdb_utils.download_image(image_url)

            entry = await watchlist_cog.add_media_to_pocketbase(
                discord_id=str(interaction.user.id),
                title=title,
                media_type=media_type,
                status_val="planned",
                creator=creator,
                release_date=release_date,
                tmdb_id=tmdb_id,
                imdb_id=imdb_id,
                runtime=runtime,
                total_seasons=total_seasons,
                total_episodes=total_episodes,
                description=description,
                image_url=image_url,
                cover_filename=cover_filename,
                cover_data=cover_data,
            )

            if isinstance(entry, dict):
                entry_title = str(entry.get("title") or title)
                entry_type = normalize_media_type(
                    entry.get("mediaType") or media_type
                )
                entry_rel = str(entry.get("releaseDate") or release_date or "")
                entry_creator = str(
                    entry.get("creator") or creator or ""
                ).strip()
            else:
                entry_title = title
                entry_type = media_type
                entry_rel = str(release_date or "")
                entry_creator = str(creator or "").strip()

            badge = "📺" if entry_type == "tv" else "🎬"
            year_str = entry_rel[:4] if len(entry_rel) >= 4 else ""
            year_part = f" ({year_str})" if year_str else ""
            creator_part = f" by {entry_creator}" if entry_creator else ""

            await interaction.followup.send(
                f"{badge} Successfully added **{entry_title}**{year_part}{creator_part} to your Planned watchlist!",
                ephemeral=True,
            )
        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(
                f"❌ An error occurred while adding the title: {e}",
                ephemeral=True,
            )


class MovieConciergeView(discord.ui.View):
    def __init__(self, candidates: list[dict[str, Any]]):
        super().__init__(timeout=3600)
        self.add_item(MovieSelect(candidates))


class MovieConcierge(BaseConciergeCog):
    """AI Movie & TV Concierge for watchlist-aware recommendations with threaded follow-ups."""

    COG_NAME = "MovieConcierge"

    def __init__(self, bot):
        api_key = os.getenv("GEMINI_API_KEY")
        super().__init__(bot, api_key=api_key, client=get_gemini_client(api_key))

    def _generate_thread_name(self, prompt: str, media_type: str = "movie") -> str:
        scope = (media_type or "movie").strip().lower()
        if scope in ("tv", "show", "series"):
            fallback = "Movie Concierge: TV Recommendations"
        elif scope == "both":
            fallback = "Movie Concierge: Watch Recommendations"
        else:
            fallback = "Movie Concierge: Movie Recommendations"
        return generate_thread_name(
            prompt, prefix="Movie Concierge: ", fallback=fallback
        )

    @staticmethod
    def _infer_thread_media_type(thread: discord.Thread) -> str:
        name = getattr(thread, "name", "") or ""
        if name == "Movie Concierge: TV Recommendations":
            return "tv"
        if name == "Movie Concierge: Watch Recommendations":
            return "both"
        return "movie"

    @staticmethod
    def _normalize_title(title: str) -> str:
        return normalize_title(title, strip_year=True)

    def extract_media_recommendations(
        self, text: str
    ) -> tuple[str, list[dict[str, Any]]]:
        """Extract the trailing JSON block of movie/TV recommendations if present."""
        clean_text, parsed = extract_trailing_json_list(text)
        if not parsed:
            return clean_text, []

        candidates: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in parsed:
            raw_title = ""
            year = ""
            raw_type: str | None = "movie"

            if isinstance(item, dict):
                raw_title = str(item.get("title") or "").strip()
                raw_year = str(item.get("year") or "").strip()
                ym = re.search(r"([0-9]{4})", raw_year)
                year = ym.group(1) if ym else ""
                raw_type = (
                    item.get("media_type") or item.get("mediaType") or "movie"
                )
            elif isinstance(item, str):
                s = item.strip()
                ym = re.match(r"^(.*?)\s*\(((?:19|20)\d{2})\)\s*$", s)
                if ym:
                    raw_title = ym.group(1).strip()
                    year = ym.group(2)
                else:
                    raw_title = s
                raw_type = "movie"
            else:
                continue

            if not raw_title:
                continue

            media_type = normalize_media_type(raw_type)
            norm_title = self._normalize_title(raw_title)
            if not norm_title:
                continue

            dedupe_key = (norm_title, media_type)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            candidates.append(
                {
                    "title": raw_title,
                    "year": year,
                    "media_type": media_type,
                }
            )

        return clean_text, candidates

    def _is_media_on_list(
        self, candidate: dict[str, Any], user_media: list[dict]
    ) -> bool:
        return is_title_on_list(
            str(candidate.get("title") or ""),
            user_media,
            strip_year=True,
            candidate_type=str(candidate.get("media_type") or "").strip().lower(),
            normalize_type_fn=normalize_media_type,
        )

    def _filter_out_existing_media(
        self, candidates: list[dict[str, Any]], user_media: list[dict]
    ) -> list[dict[str, Any]]:
        return [c for c in candidates if not self._is_media_on_list(c, user_media)]

    async def _fetch_user_watchlist(self, user_id: str) -> list[dict]:
        if not user_id:
            return []
        watchlist_cog = self.bot.get_cog("Watchlist")
        if not watchlist_cog:
            return []
        try:
            return await watchlist_cog.fetch_watchlist(user_id)
        except Exception as e:
            print(f"Failed to fetch watchlist for user {user_id}: {e}")
            return []

    def _format_watchlist_entry(self, item: dict) -> str:
        title = item.get("title", "Unknown Title")
        rel = str(item.get("releaseDate") or "").strip()
        year_part = f" ({rel[:4]})" if len(rel) >= 4 else ""
        mtype = item.get("mediaType", "movie")
        creator = str(item.get("creator") or "").strip()
        creator_part = f" by {creator}" if creator else ""
        status = item.get("status", "unknown")

        details = [f"Status: {status}"]
        rating = float(item.get("rating") or 0)
        if rating > 0:
            details.append(f"Rating: {rating:g}/5")
        rewatches = int(item.get("rewatchCount") or 0)
        if rewatches > 0:
            details.append(f"Rewatches: {rewatches}")
        review = " ".join(str(item.get("review") or "").split())
        if review:
            snippet = review[:77] + "..." if len(review) > 80 else review
            details.append(f'Review: "{snippet}"')

        return (
            f"- {title}{year_part} [{mtype}]{creator_part} ({', '.join(details)})"
        )

    def _format_watchlist_context(self, media_items: list[dict]) -> str:
        if not media_items:
            return ""
        return "\n".join(self._format_watchlist_entry(item) for item in media_items)

    def _get_system_instruction(
        self, user_media: list[dict] | None = None, media_type: str = "movie"
    ) -> str:
        prompt = MOVIE_CONCIERGE_PROMPT
        scope = (media_type or "movie").strip().lower()
        if scope in ("tv", "show", "series"):
            prompt += (
                "\nSCOPE: Focus on TV show / series recommendations unless the user "
                'explicitly asks about movies. Set `media_type` to "tv" for TV shows.\n'
            )
        elif scope == "both":
            prompt += (
                "\nSCOPE: The user is interested in both movies and TV shows. "
                'Label each item accurately with `media_type` set to "movie" or "tv".\n'
            )
        else:
            prompt += (
                "\nSCOPE: Focus primarily on movie recommendations unless the user "
                'explicitly asks about TV shows. Set `media_type` to "movie" for movies.\n'
            )

        if user_media:
            formatted_list = self._format_watchlist_context(user_media)
            if formatted_list:
                prompt += (
                    "\nUSER'S CURRENT WATCHLIST (DO NOT RECOMMEND ANY OF THESE TITLES):\n"
                    f"{formatted_list}\n"
                )
        return prompt

    async def build_personalized_query(
        self,
        user_id: str,
        user_media: list[dict] | None = None,
        media_type: str = "movie",
    ) -> str:
        if user_media is None:
            user_media = await self._fetch_user_watchlist(user_id)

        scope = (media_type or "movie").strip().lower()
        if scope in ("tv", "show", "series"):
            scope_label = "TV shows"
        elif scope == "both":
            scope_label = "movies and TV shows"
        else:
            scope_label = "movies"

        if user_media:
            negatives: list[dict] = []
            positives: list[dict] = []
            for item in user_media:
                status = str(item.get("status") or "").strip().lower()
                rating = float(item.get("rating") or 0)
                if status == "dropped" or (0 < rating <= 2.0):
                    negatives.append(item)
                elif status in ("watched", "watching", "planned"):
                    positives.append(item)

            recent_positives = list(reversed(positives))

            def _positive_priority(entry: dict) -> int:
                r = float(entry.get("rating") or 0)
                rw = int(entry.get("rewatchCount") or 0)
                if r >= 3.5 and rw > 0:
                    return 0
                if r >= 3.5 or rw > 0:
                    return 1
                return 2

            recent_positives.sort(key=_positive_priority)
            top_positives = recent_positives[:30]
            top_negatives = list(reversed(negatives))[:10]

            if top_positives or top_negatives:
                sections: list[str] = [
                    f"I am looking for {scope_label} recommendations tailored to my tastes."
                ]
                if top_positives:
                    pos_lines = "\n".join(
                        self._format_watchlist_entry(item) for item in top_positives
                    )
                    sections.append(
                        "Here are titles from my watchlist (favorites, rewatches, and recent entries):\n"
                        f"{pos_lines}"
                    )
                if top_negatives:
                    neg_lines = "\n".join(
                        self._format_watchlist_entry(item) for item in top_negatives
                    )
                    sections.append(
                        "Here are titles I rated poorly or dropped (avoid similar patterns):\n"
                        f"{neg_lines}"
                    )
                sections.append(
                    f"Please recommend some new {scope_label} I might enjoy based on this history, "
                    "and do NOT recommend any title that is already on my watchlist!"
                )
                return "\n\n".join(sections)

        return (
            f"Please recommend some great {scope_label} for me! "
            "(Do not recommend any titles that are already on my watchlist.)"
        )

    async def _annotate_plex_availability(
        self, candidates: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not candidates:
            return []

        api_cog = self.bot.get_cog("API")
        plex_monitor = getattr(api_cog, "plex_monitor", None) if api_cog else None
        if not plex_monitor or not getattr(plex_monitor, "is_configured", False):
            return [{**cand, "in_plex": False} for cand in candidates]

        async def _check_one(cand: dict[str, Any]) -> bool:
            try:
                return bool(
                    await plex_monitor.check_video_in_library(
                        title=str(cand.get("title") or ""),
                        media_type=str(cand.get("media_type") or "movie"),
                        year=str(cand.get("year") or ""),
                    )
                )
            except Exception:
                return False

        tasks = [asyncio.wait_for(_check_one(c), timeout=3.0) for c in candidates]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        annotated: list[dict[str, Any]] = []
        for cand, res in zip(candidates, results):
            in_plex = bool(res) if not isinstance(res, BaseException) else False
            annotated.append({**cand, "in_plex": in_plex})
        return annotated

    async def _generate_ai_response(
        self,
        contents: list[types.Content] | str,
        user_id: str = "",
        user_media: list[dict] | None = None,
        media_type: str = "movie",
    ) -> tuple[str, list[dict[str, Any]]]:
        if user_media is None and user_id:
            user_media = await self._fetch_user_watchlist(user_id)

        sys_prompt = self._get_system_instruction(user_media, media_type=media_type)
        config = types.GenerateContentConfig(
            system_instruction=sys_prompt,
            tools=[{"google_search": {}}],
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

        clean_text, candidates = self.extract_media_recommendations(text)
        clean_text = format_for_discord(clean_text)
        if user_media and candidates:
            candidates = self._filter_out_existing_media(candidates, user_media)
        if candidates:
            candidates = await self._annotate_plex_availability(candidates)
        return clean_text, candidates

    @staticmethod
    def _strip_movie_prefix(text: str) -> str:
        return _MOVIE_PREFIX_RE.sub("", text).strip()

    async def _build_thread_contents(
        self, thread: discord.Thread, additional_prompt: str | None = None
    ) -> list[types.Content]:
        return await build_thread_contents(
            thread=thread,
            bot_user=self.bot.user,
            starter_re=_MOVIE_STARTER_RE,
            starter_label="Movie Recommendations",
            default_prompt=_MOVIE_DEFAULT_PROMPT,
            strip_prefix_fn=self._strip_movie_prefix,
            extract_fn=self.extract_media_recommendations,
            additional_prompt=additional_prompt,
        )

    async def _is_concierge_thread(self, thread: discord.Thread) -> bool:
        return await is_concierge_thread(
            thread=thread,
            name_prefixes=_MOVIE_THREAD_PREFIXES,
            starter_cmd_prefixes=_MOVIE_STARTER_CMD_PREFIXES,
            starter_markers=_MOVIE_STARTER_MARKERS,
            active_threads=self.active_threads,
        )

    @staticmethod
    def _make_view(candidates: list[dict[str, Any]]) -> discord.ui.View | None:
        return MovieConciergeView(candidates) if candidates else None

    async def _send_response_chunks(
        self,
        sender,
        clean_text: str,
        candidates: list[dict[str, Any]],
    ) -> None:
        await send_response_chunks(sender, clean_text, self._make_view(candidates))

    async def process_query(
        self, query: str, user_id: str, media_type: str = "movie"
    ) -> tuple[str, list[dict[str, Any]]]:
        if not self.client:
            return MISSING_KEY_PREFIX_MESSAGE, []

        user_media = await self._fetch_user_watchlist(user_id)
        actual_query = query.strip() if query else ""
        if not actual_query:
            actual_query = await self.build_personalized_query(
                user_id, user_media=user_media, media_type=media_type
            )

        try:
            return await self._generate_ai_response(
                actual_query,
                user_id=user_id,
                user_media=user_media,
                media_type=media_type,
            )
        except Exception as e:
            return format_gemini_error(e, include_details=True), []

    @commands.command(
        name="movie",
        aliases=["movierecommend", "movierec"],
        help="Ask the AI Movie Concierge for movie & TV recommendations.",
    )
    async def movie_prefix(self, ctx: commands.Context, *, query: str = ""):
        await self._run_prefix_flow(
            ctx,
            query,
            fetch_items_fn=self._fetch_user_watchlist,
            build_query_fn=lambda uid, items, media_type="movie": self.build_personalized_query(
                uid, user_media=items, media_type=media_type
            ),
            build_thread_contents_fn=self._build_thread_contents,
            generate_fn=lambda contents, uid, items, media_type="movie": self._generate_ai_response(
                contents, user_id=uid, user_media=items, media_type=media_type
            ),
            make_view_fn=self._make_view,
            thread_name_fn=self._generate_thread_name,
            format_error_fn=lambda e: format_gemini_error(e, include_details=False),
            log_label="movie",
            extra_kwargs_fn=lambda ch: {
                "media_type": self._infer_thread_media_type(ch)
            },
        )

    @app_commands.command(
        name="movie",
        description="Ask the AI Movie Concierge for movie & TV recommendations",
    )
    @app_commands.describe(
        query="Your query (leave blank for personalized recommendations)",
        media_type="Focus on movies, TV shows, or both",
    )
    @app_commands.choices(
        media_type=[
            app_commands.Choice(name="Movies", value="movie"),
            app_commands.Choice(name="TV Shows", value="tv"),
            app_commands.Choice(name="Movies & TV", value="both"),
        ]
    )
    async def movie_slash(
        self,
        interaction: discord.Interaction,
        query: str | None = None,
        media_type: str = "movie",
    ):
        await self._handle_slash_command(interaction, query, media_type)

    async def _handle_slash_command(
        self,
        interaction: discord.Interaction,
        query: str | None,
        media_type: str = "movie",
    ):
        badge = "📺" if media_type == "tv" else "🎬"
        await self._run_slash_flow(
            interaction,
            query,
            fetch_items_fn=self._fetch_user_watchlist,
            build_query_fn=lambda uid, items, media_type="movie": self.build_personalized_query(
                uid, user_media=items, media_type=media_type
            ),
            build_thread_contents_fn=self._build_thread_contents,
            generate_fn=lambda contents, uid, items, media_type="movie": self._generate_ai_response(
                contents, user_id=uid, user_media=items, media_type=media_type
            ),
            make_view_fn=self._make_view,
            thread_name_fn=lambda q: self._generate_thread_name(
                q, media_type=media_type
            ),
            starter_content_fn=lambda q: (
                f"{badge} **Movie Recommendations:** {q}"
                if q
                else f"{badge} **Movie Recommendations**"
            ),
            format_error_fn=lambda e: format_gemini_error(e, include_details=True),
            log_label="movie",
            extra_kwargs={"media_type": media_type},
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self._run_thread_message_flow(
            message,
            is_concierge_thread_fn=self._is_concierge_thread,
            fetch_items_fn=self._fetch_user_watchlist,
            build_thread_contents_fn=self._build_thread_contents,
            generate_fn=lambda contents, uid, items, media_type="movie": self._generate_ai_response(
                contents, user_id=uid, user_media=items, media_type=media_type
            ),
            make_view_fn=self._make_view,
            format_error_fn=lambda e: format_gemini_error(e, include_details=False),
            extra_kwargs_fn=lambda ch: {
                "media_type": self._infer_thread_media_type(ch)
            },
        )


async def setup(bot):
    await bot.add_cog(MovieConcierge(bot))
