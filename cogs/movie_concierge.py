"""
cogs/movie_concierge.py - AI Movie & TV Concierge Cog for Shisho.
Provides watchlist-aware recommendations with Plex availability annotations,
threaded follow-ups, and 1-click Planned watchlist adding.
"""

import asyncio
import json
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
from utils.discord_helpers import format_for_discord, is_user_authorized, split_message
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


class MovieConcierge(commands.Cog):
    """AI Movie & TV Concierge for watchlist-aware recommendations with threaded follow-ups."""

    def __init__(self, bot):
        self.bot = bot
        self.api_key = os.getenv("GEMINI_API_KEY")
        self.client = get_gemini_client(self.api_key)
        self.active_threads: set[int] = set()
        self._thread_locks: dict[int, asyncio.Lock] = {}

    def _get_thread_lock(self, thread_id: int) -> asyncio.Lock:
        if thread_id not in self._thread_locks:
            self._thread_locks[thread_id] = asyncio.Lock()
        return self._thread_locks[thread_id]

    def is_user_authorized(self, user_id: int) -> bool:
        return is_user_authorized(user_id, "MovieConcierge")

    def _generate_thread_name(self, prompt: str, media_type: str = "movie") -> str:
        clean = " ".join((prompt or "").split())
        prefix = "Movie Concierge: "
        max_len = 100 - len(prefix)
        if clean:
            if len(clean) > max_len:
                title = prefix + clean[: max_len - 3] + "..."
            else:
                title = prefix + clean
        else:
            scope = (media_type or "movie").strip().lower()
            if scope in ("tv", "show", "series"):
                title = "Movie Concierge: TV Recommendations"
            elif scope == "both":
                title = "Movie Concierge: Watch Recommendations"
            else:
                title = "Movie Concierge: Movie Recommendations"
        return title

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
        t = (title or "").lower().strip()
        t = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", t).strip()
        t = re.sub(r"^(?:the|a|an)\s+", "", t)
        t = re.sub(r"[^\w\s]", "", t)
        return " ".join(t.split())

    def extract_media_recommendations(
        self, text: str
    ) -> tuple[str, list[dict[str, Any]]]:
        """Extract the trailing JSON block of movie/TV recommendations if present."""
        candidates: list[dict[str, Any]] = []
        clean_text = text or ""

        matches = list(
            re.finditer(
                r"```json\s*(\[.*?\])\s*```", clean_text, re.DOTALL | re.IGNORECASE
            )
        )
        if matches:
            match = matches[-1]
            json_str = match.group(1)
            try:
                parsed = json.loads(json_str)
                if isinstance(parsed, list):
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
                                item.get("media_type")
                                or item.get("mediaType")
                                or "movie"
                            )
                        elif isinstance(item, str):
                            s = item.strip()
                            ym = re.match(
                                r"^(.*?)\s*\(((?:19|20)\d{2})\)\s*$", s
                            )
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

                clean_text = clean_text[: match.start()].strip()
            except json.JSONDecodeError:
                pass

        return clean_text, candidates

    def _is_media_on_list(
        self, candidate: dict[str, Any], user_media: list[dict]
    ) -> bool:
        cand_title = str(candidate.get("title") or "")
        norm_cand = self._normalize_title(cand_title)
        if not norm_cand:
            return False

        cand_main = re.split(r"[:\-–—]", cand_title)[0]
        norm_cand_main = self._normalize_title(cand_main)
        cand_type_raw = str(candidate.get("media_type") or "").strip().lower()
        cand_type = normalize_media_type(cand_type_raw) if cand_type_raw else ""

        for entry in user_media:
            if not isinstance(entry, dict):
                continue

            entry_type_raw = str(
                entry.get("mediaType") or entry.get("media_type") or ""
            ).strip().lower()
            if cand_type and entry_type_raw:
                entry_type = normalize_media_type(entry_type_raw)
                if cand_type != entry_type:
                    continue

            existing_title = str(entry.get("title") or "")
            norm_existing = self._normalize_title(existing_title)
            if not norm_existing:
                continue

            if norm_cand == norm_existing:
                return True

            existing_main = re.split(r"[:\-–—]", existing_title)[0]
            norm_existing_main = self._normalize_title(existing_main)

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

    def _consolidate_turns(
        self, raw_turns: list[dict[str, str]]
    ) -> list[types.Content]:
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

    @staticmethod
    def _strip_movie_prefix(text: str) -> str:
        return re.sub(
            r"^!(?:movierecommend|movierec|movie)\b\s*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()

    async def _build_thread_contents(
        self, thread: discord.Thread, additional_prompt: str | None = None
    ) -> list[types.Content]:
        raw_turns: list[dict[str, str]] = []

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
            content = starter_msg.clean_content.strip()
            if content:
                if self.bot.user and starter_msg.author.id == self.bot.user.id:
                    match = re.search(
                        r"\*\*(?:Movie Recommendations?):\*\*\s*(.+)",
                        content,
                        re.DOTALL | re.IGNORECASE,
                    )
                    if match:
                        raw_turns.append(
                            {"role": "user", "text": match.group(1).strip()}
                        )
                    elif "Movie Recommendations" in content:
                        raw_turns.append(
                            {
                                "role": "user",
                                "text": "Please recommend some good movies or TV shows based on my watchlist.",
                            }
                        )
                    else:
                        clean_text, _ = self.extract_media_recommendations(content)
                        raw_turns.append({"role": "model", "text": clean_text})
                else:
                    clean = self._strip_movie_prefix(content)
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
                    if self.bot.user and msg.author.id == self.bot.user.id:
                        if (
                            content.startswith("Gemini API key is not configured")
                            or content.startswith("API Error:")
                            or content.startswith("An unexpected error occurred")
                            or content.startswith(
                                "Gemini is currently experiencing high demand"
                            )
                        ):
                            continue
                        clean_text, _ = self.extract_media_recommendations(content)
                        raw_turns.append({"role": "model", "text": clean_text})
                    else:
                        continue
                else:
                    clean = self._strip_movie_prefix(content)
                    if clean:
                        raw_turns.append({"role": "user", "text": clean})
        except Exception as e:
            print(f"Error reading thread history: {e}")

        if additional_prompt:
            clean_add = additional_prompt.strip()
            if clean_add:
                raw_turns.append({"role": "user", "text": clean_add})

        return self._consolidate_turns(raw_turns)

    async def _is_concierge_thread(self, thread: discord.Thread) -> bool:
        if thread.id in self.active_threads:
            return True

        if thread.name.startswith("Movie Concierge: "):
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
            sc = starter_msg.clean_content
            if (
                sc.lower().startswith(("!movie", "!movierecommend", "!movierec"))
                or "**Movie Recommendations:**" in sc
                or "**Movie Recommendations**" in sc
            ):
                self.active_threads.add(thread.id)
                return True

        return False

    async def _send_response_chunks(
        self,
        sender,
        clean_text: str,
        candidates: list[dict[str, Any]],
    ) -> None:
        view = MovieConciergeView(candidates) if candidates else None
        chunks = split_message(clean_text)
        for i, chunk in enumerate(chunks):
            if i == len(chunks) - 1 and view:
                await sender(chunk, view=view)
            else:
                await sender(chunk)

    async def process_query(
        self, query: str, user_id: str, media_type: str = "movie"
    ) -> tuple[str, list[dict[str, Any]]]:
        if not self.client:
            return (
                "Gemini API key is not configured. Please set GEMINI_API_KEY in the environment.",
                [],
            )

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
        if not self.is_user_authorized(ctx.author.id):
            return

        if not self.client:
            await ctx.send(
                "Gemini API key is not configured. Please set GEMINI_API_KEY in the environment."
            )
            return

        user_id_str = str(ctx.author.id)
        user_media = await self._fetch_user_watchlist(user_id_str)
        query_str = query.strip() if query else ""

        # Case 1: Inside an existing thread
        if isinstance(ctx.channel, discord.Thread):
            lock = self._get_thread_lock(ctx.channel.id)
            async with lock:
                self.active_threads.add(ctx.channel.id)
                async with ctx.typing():
                    try:
                        media_type = self._infer_thread_media_type(ctx.channel)
                        contents = await self._build_thread_contents(
                            ctx.channel, additional_prompt=query_str or None
                        )
                        if not contents:
                            contents = query_str or await self.build_personalized_query(
                                user_id_str,
                                user_media=user_media,
                                media_type=media_type,
                            )
                        clean_text, candidates = await self._generate_ai_response(
                            contents,
                            user_id=user_id_str,
                            user_media=user_media,
                            media_type=media_type,
                        )
                        if not clean_text:
                            await ctx.send(
                                "Received empty response from the Concierge."
                            )
                            return
                        await self._send_response_chunks(
                            ctx.send, clean_text, candidates
                        )
                    except Exception as e:
                        await ctx.send(format_gemini_error(e, include_details=False))
            return

        # Case 2: Direct Message (Threads not supported in DMs)
        if isinstance(ctx.channel, discord.DMChannel):
            async with ctx.typing():
                try:
                    contents = query_str or await self.build_personalized_query(
                        user_id_str, user_media=user_media
                    )
                    clean_text, candidates = await self._generate_ai_response(
                        contents, user_id=user_id_str, user_media=user_media
                    )
                    if not clean_text:
                        await ctx.send("Received empty response from the Concierge.")
                        return
                    await self._send_response_chunks(ctx.send, clean_text, candidates)
                except Exception as e:
                    await ctx.send(format_gemini_error(e, include_details=False))
            return

        # Case 3: Guild Text Channel (Create a thread)
        async with ctx.typing():
            try:
                contents = query_str or await self.build_personalized_query(
                    user_id_str, user_media=user_media
                )
                clean_text, candidates = await self._generate_ai_response(
                    contents, user_id=user_id_str, user_media=user_media
                )
                if not clean_text:
                    await ctx.send("Received empty response from the Concierge.")
                    return
            except Exception as e:
                await ctx.send(format_gemini_error(e, include_details=False))
                return

            thread = None
            if hasattr(ctx.message, "create_thread"):
                try:
                    thread_name = self._generate_thread_name(query_str)
                    thread = await ctx.message.create_thread(
                        name=thread_name, auto_archive_duration=1440
                    )
                    self.active_threads.add(thread.id)
                except Exception as e:
                    print(f"Failed to create thread for movie prefix command: {e}")
                    thread = None

            target = thread or ctx
            await self._send_response_chunks(target.send, clean_text, candidates)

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
        if not self.client:
            await interaction.response.send_message(
                "Gemini API key is not configured.", ephemeral=True
            )
            return

        user_id_str = str(interaction.user.id)
        user_media = await self._fetch_user_watchlist(user_id_str)
        query_str = query.strip() if query else ""

        await interaction.response.defer()

        # Case 1: Inside an existing thread
        if isinstance(interaction.channel, discord.Thread):
            lock = self._get_thread_lock(interaction.channel.id)
            async with lock:
                self.active_threads.add(interaction.channel.id)
                try:
                    contents = await self._build_thread_contents(
                        interaction.channel, additional_prompt=query_str or None
                    )
                    if not contents:
                        contents = query_str or await self.build_personalized_query(
                            user_id_str, user_media=user_media, media_type=media_type
                        )
                    clean_text, candidates = await self._generate_ai_response(
                        contents,
                        user_id=user_id_str,
                        user_media=user_media,
                        media_type=media_type,
                    )
                    if not clean_text:
                        await interaction.followup.send(
                            "Received empty response from the Concierge."
                        )
                        return
                    await self._send_response_chunks(
                        interaction.followup.send, clean_text, candidates
                    )
                except Exception as e:
                    await interaction.followup.send(
                        format_gemini_error(e, include_details=True)
                    )
            return

        # Case 2: DM Channel (no threads)
        if isinstance(interaction.channel, discord.DMChannel):
            try:
                contents = query_str or await self.build_personalized_query(
                    user_id_str, user_media=user_media, media_type=media_type
                )
                clean_text, candidates = await self._generate_ai_response(
                    contents,
                    user_id=user_id_str,
                    user_media=user_media,
                    media_type=media_type,
                )
                if not clean_text:
                    await interaction.followup.send(
                        "Received empty response from the Concierge."
                    )
                    return
                await self._send_response_chunks(
                    interaction.followup.send, clean_text, candidates
                )
            except Exception as e:
                await interaction.followup.send(
                    format_gemini_error(e, include_details=True)
                )
            return

        # Case 3: Guild Text Channel (Create a thread)
        try:
            contents = query_str or await self.build_personalized_query(
                user_id_str, user_media=user_media, media_type=media_type
            )
            clean_text, candidates = await self._generate_ai_response(
                contents,
                user_id=user_id_str,
                user_media=user_media,
                media_type=media_type,
            )
            if not clean_text:
                await interaction.followup.send(
                    "Received empty response from the Concierge."
                )
                return
        except Exception as e:
            await interaction.followup.send(
                format_gemini_error(e, include_details=True)
            )
            return

        thread = None
        try:
            badge = "📺" if media_type == "tv" else "🎬"
            starter_content = (
                f"{badge} **Movie Recommendations:** {query_str}"
                if query_str
                else f"{badge} **Movie Recommendations**"
            )
            msg = await interaction.followup.send(starter_content, wait=True)
            if msg and hasattr(msg, "create_thread"):
                thread_name = self._generate_thread_name(
                    query_str, media_type=media_type
                )
                thread = await msg.create_thread(
                    name=thread_name, auto_archive_duration=1440
                )
                self.active_threads.add(thread.id)
        except Exception as e:
            print(f"Failed to create thread for slash movie command: {e}")
            thread = None

        sender = thread.send if thread else interaction.followup.send
        await self._send_response_chunks(sender, clean_text, candidates)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        if not isinstance(message.channel, discord.Thread):
            return

        if message.content.startswith("!"):
            return

        if not await self._is_concierge_thread(message.channel):
            return

        if not self.is_user_authorized(message.author.id):
            return

        if not self.client:
            return

        content = message.clean_content.strip()
        if not content:
            return

        user_id_str = str(message.author.id)
        user_media = await self._fetch_user_watchlist(user_id_str)

        lock = self._get_thread_lock(message.channel.id)
        async with lock:
            async with message.channel.typing():
                try:
                    media_type = self._infer_thread_media_type(message.channel)
                    contents = await self._build_thread_contents(message.channel)
                    if not contents:
                        return
                    clean_text, candidates = await self._generate_ai_response(
                        contents,
                        user_id=user_id_str,
                        user_media=user_media,
                        media_type=media_type,
                    )
                    if not clean_text:
                        await message.channel.send(
                            "Received empty response from the Concierge."
                        )
                        return
                    await self._send_response_chunks(
                        message.channel.send, clean_text, candidates
                    )
                except Exception as e:
                    await message.channel.send(
                        format_gemini_error(e, include_details=False)
                    )


async def setup(bot):
    await bot.add_cog(MovieConcierge(bot))
