"""
cogs/watchlist.py - Personal Movie & TV Show logging Cog for Shisho.
Stores per-user entries in the `shisho_media` PocketBase collection, supports half-star
ratings (0.5–5.0), TV season/episode progress, and TMDB / TVMaze / iTunes metadata lookup.
"""

from datetime import datetime
import os
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands
import sentry_sdk

from utils import tmdb as tmdb_utils
from utils.db import (
    get_discord_user_id,
    get_pb_client,
    prepare_file_upload_payload,
    run_in_executor,
)
from utils.discord_helpers import UNLINKED_ACCOUNT_MESSAGE, split_message

VALID_STATUSES = ("planned", "watching", "watched", "dropped")
VALID_MEDIA_TYPES = ("movie", "tv")

RATING_CHOICES = [
    app_commands.Choice(name="½ (0.5)", value=0.5),
    app_commands.Choice(name="★ (1.0)", value=1.0),
    app_commands.Choice(name="★½ (1.5)", value=1.5),
    app_commands.Choice(name="★★ (2.0)", value=2.0),
    app_commands.Choice(name="★★½ (2.5)", value=2.5),
    app_commands.Choice(name="★★★ (3.0)", value=3.0),
    app_commands.Choice(name="★★★½ (3.5)", value=3.5),
    app_commands.Choice(name="★★★★ (4.0)", value=4.0),
    app_commands.Choice(name="★★★★½ (4.5)", value=4.5),
    app_commands.Choice(name="★★★★★ (5.0)", value=5.0),
]

EDIT_RATING_CHOICES = [app_commands.Choice(name="Clear Rating (0)", value=0.0)] + RATING_CHOICES


def _g(obj: Any, attr: str, fallback: Any = "") -> Any:
    """Safely read a field from either a PocketBase Record or dict."""
    val = getattr(obj, attr, None)
    if val is None and isinstance(obj, dict):
        val = obj.get(attr)
    if val is None and hasattr(obj, "get"):
        val = obj.get(attr)
    return val if val is not None else fallback


def normalize_media_type(value: str | None) -> str:
    """Normalize media type variants to 'movie' or 'tv'."""
    clean = str(value or "").strip().lower()
    if clean in ("tv", "show", "shows", "series", "tv show"):
        return "tv"
    return "movie"


def _record_to_dict(r: Any) -> dict:
    return {
        "id": str(_g(r, "id", "")),
        "mediaType": normalize_media_type(_g(r, "mediaType", _g(r, "media_type", "movie"))),
        "title": str(_g(r, "title", "Unknown Title")),
        "creator": str(_g(r, "creator", "")),
        "status": str(_g(r, "status", "planned")),
        "releaseDate": str(_g(r, "releaseDate", _g(r, "release_date", ""))),
        "tmdbId": str(_g(r, "tmdbId", _g(r, "tmdb_id", ""))),
        "imdbId": str(_g(r, "imdbId", _g(r, "imdb_id", ""))),
        "rating": tmdb_utils.normalize_rating(_g(r, "rating", 0.0)),
        "startDate": str(_g(r, "startDate", _g(r, "start_date", ""))),
        "endDate": str(_g(r, "endDate", _g(r, "end_date", ""))),
        "runtime": int(_g(r, "runtime", 0) or 0),
        "currentSeason": int(_g(r, "currentSeason", _g(r, "current_season", 0)) or 0),
        "currentEpisode": int(_g(r, "currentEpisode", _g(r, "current_episode", 0)) or 0),
        "totalSeasons": int(_g(r, "totalSeasons", _g(r, "total_seasons", 0)) or 0),
        "totalEpisodes": int(_g(r, "totalEpisodes", _g(r, "total_episodes", 0)) or 0),
        "rewatchCount": int(_g(r, "rewatchCount", _g(r, "rewatch_count", 0)) or 0),
        "description": str(_g(r, "description", "")),
        "review": str(_g(r, "review", "")),
        "imageUrl": str(_g(r, "imageUrl", _g(r, "image_url", ""))),
        "cover": str(_g(r, "cover", "")),
    }


def _build_media_embed(entry: dict, action_label: str | None = None) -> discord.Embed:
    mtype = entry.get("mediaType", "movie")
    badge = "📺 TV Show" if mtype == "tv" else "🎬 Movie"
    title = entry.get("title", "Unknown Title")
    rel = str(entry.get("releaseDate") or "")
    year_str = f" ({rel[:4]})" if len(rel) >= 4 else ""

    embed_title = f"{badge}: {title}{year_str}"
    if action_label:
        embed_title = f"{action_label} — {title}{year_str}"

    color = discord.Color.teal() if mtype == "tv" else discord.Color.blurple()
    embed = discord.Embed(title=embed_title, color=color)

    if entry.get("imageUrl"):
        embed.set_thumbnail(url=entry["imageUrl"])

    if entry.get("creator"):
        label = "Creator / Network" if mtype == "tv" else "Director"
        embed.add_field(name=label, value=entry["creator"], inline=True)

    status = str(entry.get("status") or "").capitalize()
    if status:
        embed.add_field(name="Status", value=status, inline=True)

    rating_str = tmdb_utils.format_rating(entry.get("rating", 0.0))
    if rating_str:
        embed.add_field(name="Rating", value=rating_str, inline=True)

    if mtype == "tv":
        cs = int(entry.get("currentSeason") or 0)
        ce = int(entry.get("currentEpisode") or 0)
        ts = int(entry.get("totalSeasons") or 0)
        te = int(entry.get("totalEpisodes") or 0)
        prog_parts = []
        if cs > 0 or ce > 0:
            prog_parts.append(f"S{cs}E{ce}" if cs > 0 else f"Ep {ce}")
        if ts > 0 or te > 0:
            totals = []
            if ts > 0:
                totals.append(f"{ts} season{'s' if ts != 1 else ''}")
            if te > 0:
                totals.append(f"{te} ep{'s' if te != 1 else ''}")
            prog_parts.append(f"Total: {', '.join(totals)}")
        if prog_parts:
            embed.add_field(name="Progress", value=" · ".join(prog_parts), inline=True)
    elif int(entry.get("runtime") or 0) > 0:
        mins = int(entry["runtime"])
        h, m = divmod(mins, 60)
        rt_str = f"{h}h {m}m" if h > 0 else f"{m}m"
        embed.add_field(name="Runtime", value=rt_str, inline=True)

    rewatch = int(entry.get("rewatchCount") or 0)
    if rewatch > 0:
        embed.add_field(name="Rewatches", value=str(rewatch), inline=True)

    if entry.get("endDate"):
        embed.add_field(name="Finished", value=entry["endDate"], inline=True)
    elif entry.get("startDate"):
        embed.add_field(name="Started", value=entry["startDate"], inline=True)

    if entry.get("review"):
        rev = str(entry["review"])
        embed.add_field(
            name="Review",
            value=rev[:1000] + ("..." if len(rev) > 1000 else ""),
            inline=False,
        )
    elif entry.get("description"):
        desc = str(entry["description"])
        embed.description = desc[:350] + ("..." if len(desc) > 350 else "")

    return embed


class MediaQuickLogView(discord.ui.View):
    """Interactive buttons on `/watch info` for 1-click personal logging."""

    def __init__(self, cog: "Watchlist", media_data: dict):
        super().__init__(timeout=180)
        self.cog = cog
        self.media_data = media_data

    async def _quick_log(self, interaction: discord.Interaction, status_val: str):
        await interaction.response.defer(ephemeral=True)
        try:
            today = datetime.now().strftime("%Y-%m-%d")
            cover_filename = None
            cover_data = None
            if self.media_data.get("imageUrl"):
                cover_filename, cover_data = await tmdb_utils.download_image(
                    self.media_data["imageUrl"]
                )

            entry = await self.cog.add_media_to_pocketbase(
                discord_id=str(interaction.user.id),
                title=self.media_data.get("title", "Unknown Title"),
                media_type=self.media_data.get("mediaType", "movie"),
                status_val=status_val,
                creator=self.media_data.get("creator", ""),
                release_date=self.media_data.get("releaseDate", ""),
                tmdb_id=self.media_data.get("tmdbId", ""),
                imdb_id=self.media_data.get("imdbId", ""),
                start_date=today if status_val in ("watching", "watched") else "",
                end_date=today if status_val == "watched" else "",
                runtime=int(self.media_data.get("runtime") or 0),
                total_seasons=int(self.media_data.get("totalSeasons") or 0),
                total_episodes=int(self.media_data.get("totalEpisodes") or 0),
                description=self.media_data.get("description", ""),
                image_url=self.media_data.get("imageUrl", ""),
                cover_filename=cover_filename,
                cover_data=cover_data,
            )
            badge = "📺" if entry["mediaType"] == "tv" else "🎬"
            await interaction.followup.send(
                f"{badge} Logged **{entry['title']}** as **{status_val}**!",
                ephemeral=True,
            )
        except Exception as e:
            await interaction.followup.send(f"Could not log media: {e}", ephemeral=True)

    @discord.ui.button(label="✓ Log Watched", style=discord.ButtonStyle.success)
    async def log_watched_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._quick_log(interaction, "watched")

    @discord.ui.button(label="▶ Watching", style=discord.ButtonStyle.primary)
    async def log_watching_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._quick_log(interaction, "watching")

    @discord.ui.button(label="+ Plan to Watch", style=discord.ButtonStyle.secondary)
    async def log_planned_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._quick_log(interaction, "planned")


class Watchlist(commands.Cog):
    """Personal movie & TV show logger backed by PocketBase `shisho_media`."""

    def __init__(self, bot):
        self.bot = bot
        self.pb_url = os.getenv("POCKETBASE_URL")
        self.pb_user = os.getenv("POCKETBASE_USER")
        self.pb_password = os.getenv("POCKETBASE_PASSWORD")
        self.tmdb_api_key = os.getenv("TMDB_API_KEY")

    def get_pb_client(self):
        return get_pb_client()

    async def add_media_to_pocketbase(
        self,
        discord_id: str,
        title: str,
        media_type: str = "movie",
        status_val: str = "planned",
        creator: str = "",
        release_date: str = "",
        tmdb_id: str = "",
        imdb_id: str = "",
        rating: float = 0.0,
        start_date: str = "",
        end_date: str = "",
        runtime: int = 0,
        current_season: int = 0,
        current_episode: int = 0,
        total_seasons: int = 0,
        total_episodes: int = 0,
        rewatch_count: int = 0,
        description: str = "",
        review: str = "",
        image_url: str = "",
        cover_filename: str | None = None,
        cover_data: bytes | None = None,
        **kwargs,
    ) -> dict:
        norm_type = normalize_media_type(kwargs.get("mediaType", kwargs.get("media_type", media_type)))
        norm_status = str(kwargs.get("status", status_val)).strip().lower()
        if norm_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{norm_status}'. Must be one of: {', '.join(VALID_STATUSES)}")

        today = datetime.now().strftime("%Y-%m-%d")
        final_start = str(kwargs.get("startDate", kwargs.get("start_date", start_date)) or "").strip()
        final_end = str(kwargs.get("endDate", kwargs.get("end_date", end_date)) or "").strip()
        if not final_start and norm_status in ("watching", "watched"):
            final_start = today
        if not final_end and norm_status == "watched":
            final_end = today

        safe_runtime = max(0, int(kwargs.get("runtime", runtime) or 0))
        safe_cs = max(0, int(kwargs.get("currentSeason", kwargs.get("current_season", current_season)) or 0))
        safe_ce = max(0, int(kwargs.get("currentEpisode", kwargs.get("current_episode", current_episode)) or 0))
        safe_ts = max(0, int(kwargs.get("totalSeasons", kwargs.get("total_seasons", total_seasons)) or 0))
        safe_te = max(0, int(kwargs.get("totalEpisodes", kwargs.get("total_episodes", total_episodes)) or 0))
        safe_rewatch = max(0, int(kwargs.get("rewatchCount", kwargs.get("rewatch_count", rewatch_count)) or 0))
        safe_rating = tmdb_utils.normalize_rating(kwargs.get("rating", rating))

        if norm_type == "tv" and norm_status == "watched":
            if safe_ts > 0 and safe_cs == 0:
                safe_cs = safe_ts
            if safe_te > 0 and safe_ce == 0:
                safe_ce = safe_te

        def _add():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, discord_id)
            if not pb_user_id:
                raise Exception(UNLINKED_ACCOUNT_MESSAGE)

            payload = {
                "owner": str(pb_user_id),
                "mediaType": norm_type,
                "title": str(title).strip() or "Unknown Title",
                "creator": str(kwargs.get("creator", creator) or "").strip(),
                "status": norm_status,
                "releaseDate": str(kwargs.get("releaseDate", release_date) or "").strip(),
                "tmdbId": str(kwargs.get("tmdbId", tmdb_id) or "").strip(),
                "imdbId": str(kwargs.get("imdbId", imdb_id) or "").strip(),
                "rating": safe_rating,
                "startDate": final_start,
                "endDate": final_end,
                "runtime": safe_runtime,
                "currentSeason": safe_cs,
                "currentEpisode": safe_ce,
                "totalSeasons": safe_ts,
                "totalEpisodes": safe_te,
                "rewatchCount": safe_rewatch,
                "description": str(kwargs.get("description", description) or "").strip(),
                "review": str(kwargs.get("review", review) or "").strip(),
                "imageUrl": str(kwargs.get("imageUrl", kwargs.get("image_url", image_url)) or "").strip(),
            }
            files = {"cover": (cover_filename, cover_data)} if cover_filename and cover_data else None
            final_entry = prepare_file_upload_payload(payload, files)
            rec = pb.collection("shisho_media").create(final_entry)
            return _record_to_dict(rec)

        return await run_in_executor(_add)

    async def fetch_watchlist(self, discord_id: str) -> list[dict]:
        def _fetch():
            try:
                pb = self.get_pb_client()
                pb_user_id = get_discord_user_id(pb, discord_id)
                if not pb_user_id:
                    return []
                records = pb.collection("shisho_media").get_full_list(
                    query_params={"filter": f"owner='{pb_user_id}'"}
                )
                return [_record_to_dict(r) for r in records]
            except Exception as e:
                sentry_sdk.capture_exception(e)
                return []

        return await run_in_executor(_fetch)

    async def update_media_in_pocketbase(
        self,
        user_id: str,
        media_query: str,
        update_data: dict,
        cover_file: tuple[str, bytes] | None = None,
    ) -> dict:
        def _update():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, str(user_id))
            if not pb_user_id:
                raise Exception(UNLINKED_ACCOUNT_MESSAGE)

            clean_target = str(media_query).strip()
            if not clean_target:
                raise ValueError("Media query or ID is required.")

            matched = None
            try:
                rec = pb.collection("shisho_media").get_one(clean_target)
                if _g(rec, "owner") == pb_user_id:
                    matched = rec
            except Exception:
                matched = None

            if not matched:
                safe_q = clean_target.replace("'", "\\'")
                filter_str = (
                    f"owner = '{pb_user_id}' && "
                    f"(title ~ '{safe_q}' || creator ~ '{safe_q}' || tmdbId ~ '{safe_q}' || imdbId ~ '{safe_q}')"
                )
                records = pb.collection("shisho_media").get_full_list(
                    query_params={"filter": filter_str}
                )
                if not records:
                    raise ValueError(f"No movie or show found matching '{clean_target}' on your watchlist.")

                for r in records:
                    r_title = str(_g(r, "title")).strip().lower()
                    r_tmdb = str(_g(r, "tmdbId", _g(r, "tmdb_id"))).strip()
                    r_imdb = str(_g(r, "imdbId", _g(r, "imdb_id"))).strip()
                    if r_title == clean_target.lower() or clean_target in (r_tmdb, r_imdb):
                        matched = r
                        break
                if not matched:
                    matched = records[0]

            payload: dict[str, Any] = {}
            if "title" in update_data and update_data["title"] is not None:
                payload["title"] = str(update_data["title"]).strip()
            if "creator" in update_data and update_data["creator"] is not None:
                payload["creator"] = str(update_data["creator"]).strip()
            if "mediaType" in update_data and update_data["mediaType"] is not None:
                payload["mediaType"] = normalize_media_type(update_data["mediaType"])
            elif "media_type" in update_data and update_data["media_type"] is not None:
                payload["mediaType"] = normalize_media_type(update_data["media_type"])

            if "status" in update_data and update_data["status"] is not None:
                status_val = str(update_data["status"]).strip().lower()
                if status_val not in VALID_STATUSES:
                    raise ValueError(
                        f"Invalid status '{status_val}'. Must be one of: {', '.join(VALID_STATUSES)}"
                    )
                payload["status"] = status_val

            for camel, snake in (
                ("releaseDate", "release_date"),
                ("startDate", "start_date"),
                ("endDate", "end_date"),
                ("tmdbId", "tmdb_id"),
                ("imdbId", "imdb_id"),
                ("imageUrl", "image_url"),
            ):
                if camel in update_data and update_data[camel] is not None:
                    payload[camel] = str(update_data[camel]).strip()
                elif snake in update_data and update_data[snake] is not None:
                    payload[camel] = str(update_data[snake]).strip()

            for text_field in ("description", "review"):
                if text_field in update_data and update_data[text_field] is not None:
                    payload[text_field] = str(update_data[text_field]).strip()

            for camel, snake in (
                ("runtime", "runtime"),
                ("currentSeason", "current_season"),
                ("currentEpisode", "current_episode"),
                ("totalSeasons", "total_seasons"),
                ("totalEpisodes", "total_episodes"),
                ("rewatchCount", "rewatch_count"),
            ):
                if camel in update_data and update_data[camel] is not None:
                    payload[camel] = max(0, int(update_data[camel]))
                elif snake in update_data and update_data[snake] is not None:
                    payload[camel] = max(0, int(update_data[snake]))

            if "rating" in update_data and update_data["rating"] is not None:
                payload["rating"] = tmdb_utils.normalize_rating(update_data["rating"])

            # Smart status transitions
            new_status = payload.get("status")
            eff_type = payload.get(
                "mediaType",
                normalize_media_type(_g(matched, "mediaType", _g(matched, "media_type", "movie"))),
            )
            if new_status == "watching" and "startDate" not in payload and not _g(matched, "startDate", _g(matched, "start_date")):
                payload["startDate"] = datetime.now().strftime("%Y-%m-%d")
            elif new_status == "watched":
                if "endDate" not in payload and not _g(matched, "endDate", _g(matched, "end_date")):
                    payload["endDate"] = datetime.now().strftime("%Y-%m-%d")
                if eff_type == "tv":
                    eff_ts = payload.get("totalSeasons", int(_g(matched, "totalSeasons", _g(matched, "total_seasons", 0)) or 0))
                    eff_cs = payload.get("currentSeason", int(_g(matched, "currentSeason", _g(matched, "current_season", 0)) or 0))
                    eff_te = payload.get("totalEpisodes", int(_g(matched, "totalEpisodes", _g(matched, "total_episodes", 0)) or 0))
                    eff_ce = payload.get("currentEpisode", int(_g(matched, "currentEpisode", _g(matched, "current_episode", 0)) or 0))
                    if eff_ts > 0 and eff_cs == 0 and "currentSeason" not in payload:
                        payload["currentSeason"] = eff_ts
                    if eff_te > 0 and eff_ce == 0 and "currentEpisode" not in payload:
                        payload["currentEpisode"] = eff_te

            files = None
            if cover_file and isinstance(cover_file, tuple) and len(cover_file) == 2:
                cf_name, cf_bytes = cover_file
                if cf_name and cf_bytes:
                    files = {"cover": (cf_name, cf_bytes)}

            if not payload and not files:
                raise ValueError("No fields provided to update.")

            matched_id = str(_g(matched, "id"))
            if files:
                final_entry = prepare_file_upload_payload(payload, files)
                updated_rec = pb.collection("shisho_media").update(matched_id, final_entry)
            else:
                updated_rec = pb.collection("shisho_media").update(matched_id, payload)

            merged = _record_to_dict(matched)
            merged.update(_record_to_dict(updated_rec))
            return merged

        return await run_in_executor(_update)

    async def delete_media_from_pocketbase(self, discord_id: str, query_or_id: str) -> str:
        def _delete():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, discord_id)
            if not pb_user_id:
                return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

            clean_target = str(query_or_id or "").strip()
            if not clean_target:
                return "Error: Please specify a title, ID, or TMDB ID to delete."

            try:
                rec = pb.collection("shisho_media").get_one(clean_target)
                if _g(rec, "owner") == pb_user_id:
                    title = str(_g(rec, "title") or "Unknown Title")
                    pb.collection("shisho_media").delete(rec.id)
                    return f"Successfully removed **{title}** from your watchlist."
            except Exception:
                pass

            safe_q = clean_target.replace("'", "\\'")
            filter_str = (
                f"owner = '{pb_user_id}' && "
                f"(title ~ '{safe_q}' || creator ~ '{safe_q}' || tmdbId ~ '{safe_q}' || imdbId ~ '{safe_q}')"
            )
            records = pb.collection("shisho_media").get_full_list(
                query_params={"filter": filter_str}
            )
            if not records:
                return f"No movie or show found matching '{clean_target}' on your watchlist."

            matched = None
            for r in records:
                if str(_g(r, "title")).strip().lower() == clean_target.lower():
                    matched = r
                    break
            if not matched:
                matched = records[0]

            title = str(_g(matched, "title") or "Unknown Title")
            pb.collection("shisho_media").delete(matched.id)
            return f"Successfully removed **{title}** from your watchlist."

        try:
            return await run_in_executor(_delete)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to delete media: {e}"

    async def media_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            items = await self.fetch_watchlist(str(interaction.user.id))
            if not items:
                return []
            clean_cur = (current or "").lower().strip()
            choices: list[app_commands.Choice[str]] = []
            for item in items:
                title = item.get("title", "Unknown Title")
                rel = str(item.get("releaseDate") or "")
                year_str = f" ({rel[:4]})" if len(rel) >= 4 else ""
                icon = "📺" if item.get("mediaType") == "tv" else "🎬"
                display = f"{icon} {title}{year_str}"
                if clean_cur and clean_cur not in display.lower():
                    continue
                choices.append(app_commands.Choice(name=display[:100], value=item.get("id") or title))
            return choices[:25]
        except Exception:
            return []

    watch_group = app_commands.Group(
        name="watch",
        description="Log and manage movies and TV shows.",
    )

    @watch_group.command(name="log", description="Log a movie or TV show to your personal watchlist.")
    @app_commands.describe(
        title="Title of the movie or TV show",
        status="Watch status",
        media_type="Movie or TV Show (auto-detected if omitted)",
        year="Release year to help disambiguate (optional)",
        rating="Half-star rating (0.5 to 5.0)",
        season="Current season number (TV shows)",
        episode="Current episode number (TV shows)",
        review="Personal review or notes",
        watched_date="Date watched/finished (YYYY-MM-DD)",
        rewatch="Increment rewatch count if already logged",
        cover_image="Optional poster image upload",
    )
    @app_commands.choices(
        status=[
            app_commands.Choice(name="Watched", value="watched"),
            app_commands.Choice(name="Watching", value="watching"),
            app_commands.Choice(name="Planned", value="planned"),
            app_commands.Choice(name="Dropped", value="dropped"),
        ],
        media_type=[
            app_commands.Choice(name="Movie", value="movie"),
            app_commands.Choice(name="TV Show", value="tv"),
        ],
        rating=RATING_CHOICES,
    )
    async def log_cmd(
        self,
        interaction: discord.Interaction,
        title: str,
        status: app_commands.Choice[str],
        media_type: app_commands.Choice[str] | None = None,
        year: int | None = None,
        rating: app_commands.Choice[float] | None = None,
        season: int | None = None,
        episode: int | None = None,
        review: str | None = None,
        watched_date: str | None = None,
        rewatch: bool = False,
        cover_image: discord.Attachment | None = None,
    ):
        await interaction.response.defer()
        status_val = status.value
        req_type = media_type.value if media_type is not None else None
        rating_val = float(rating.value) if rating is not None else 0.0
        today = datetime.now().strftime("%Y-%m-%d")

        cover_filename = None
        cover_data = None
        if cover_image:
            cover_filename = cover_image.filename
            cover_data = await cover_image.read()

        # If rewatch=True, check for an existing entry first to increment rewatchCount
        if rewatch:
            existing_items = await self.fetch_watchlist(str(interaction.user.id))
            matched_existing = None
            for item in existing_items:
                if item.get("title", "").strip().lower() == title.strip().lower():
                    if req_type is None or item.get("mediaType") == req_type:
                        matched_existing = item
                        break
            if matched_existing:
                update_payload: dict[str, Any] = {
                    "status": status_val,
                    "rewatchCount": int(matched_existing.get("rewatchCount") or 0) + 1,
                    "endDate": watched_date or (today if status_val == "watched" else matched_existing.get("endDate", "")),
                }
                if rating is not None:
                    update_payload["rating"] = rating_val
                if review is not None:
                    update_payload["review"] = review
                if season is not None:
                    update_payload["currentSeason"] = season
                if episode is not None:
                    update_payload["currentEpisode"] = episode

                try:
                    cover_tuple = (cover_filename, cover_data) if cover_filename and cover_data else None
                    updated = await self.update_media_in_pocketbase(
                        user_id=str(interaction.user.id),
                        media_query=matched_existing["id"],
                        update_data=update_payload,
                        cover_file=cover_tuple,
                    )
                    embed = _build_media_embed(updated, action_label="Rewatch Logged")
                    await interaction.followup.send(embed=embed)
                    return
                except Exception as e:
                    sentry_sdk.capture_exception(e)
                    await interaction.followup.send(f"An error occurred: {e}")
                    return

        api_key = self.tmdb_api_key or os.getenv("TMDB_API_KEY")
        meta = await tmdb_utils.fetch_media_data(
            query=title,
            media_type=req_type,
            year=year,
            api_key=api_key,
        )

        final_title = (meta or {}).get("title") or title
        final_type = req_type or (meta or {}).get("mediaType") or ("tv" if (season is not None or episode is not None) else "movie")
        creator = (meta or {}).get("creator", "")
        release_date = (meta or {}).get("releaseDate", "") or (str(year) if year else "")
        tmdb_id = (meta or {}).get("tmdbId", "")
        imdb_id = (meta or {}).get("imdbId", "")
        runtime = int((meta or {}).get("runtime") or 0)
        total_seasons = int((meta or {}).get("totalSeasons") or 0)
        total_episodes = int((meta or {}).get("totalEpisodes") or 0)
        description = (meta or {}).get("description", "")
        image_url = (meta or {}).get("imageUrl", "")

        if not cover_data and image_url:
            cover_filename, cover_data = await tmdb_utils.download_image(image_url)

        final_end = watched_date if watched_date else (today if status_val == "watched" else "")
        final_start = today if status_val in ("watching", "watched") else ""

        try:
            entry = await self.add_media_to_pocketbase(
                discord_id=str(interaction.user.id),
                title=final_title,
                media_type=final_type,
                status_val=status_val,
                creator=creator,
                release_date=release_date,
                tmdb_id=tmdb_id,
                imdb_id=imdb_id,
                rating=rating_val,
                start_date=final_start,
                end_date=final_end,
                runtime=runtime,
                current_season=season or 0,
                current_episode=episode or 0,
                total_seasons=total_seasons,
                total_episodes=total_episodes,
                rewatch_count=1 if rewatch else 0,
                description=description,
                review=review or "",
                image_url=image_url,
                cover_filename=cover_filename,
                cover_data=cover_data,
            )
            embed = _build_media_embed(entry, action_label="Logged")
            await interaction.followup.send(embed=embed)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(f"An error occurred: {e}")

    @watch_group.command(name="edit", description="Edit an existing movie or TV show on your watchlist.")
    @app_commands.describe(
        media="Select from your logged movies/shows or type a title/ID",
        status="New watch status",
        rating="New half-star rating (0 to clear)",
        season="Current season number",
        episode="Current episode number",
        total_seasons="Total seasons",
        total_episodes="Total episodes",
        review="Personal review or notes",
        start_date="Start date (YYYY-MM-DD)",
        end_date="Finished date (YYYY-MM-DD)",
        rewatch_count="Rewatch count (>= 0)",
        cover_image="Optional poster image upload",
    )
    @app_commands.choices(
        status=[
            app_commands.Choice(name="Watched", value="watched"),
            app_commands.Choice(name="Watching", value="watching"),
            app_commands.Choice(name="Planned", value="planned"),
            app_commands.Choice(name="Dropped", value="dropped"),
        ],
        rating=EDIT_RATING_CHOICES,
    )
    async def edit_cmd(
        self,
        interaction: discord.Interaction,
        media: str,
        status: app_commands.Choice[str] | None = None,
        rating: app_commands.Choice[float] | None = None,
        season: int | None = None,
        episode: int | None = None,
        total_seasons: int | None = None,
        total_episodes: int | None = None,
        review: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        rewatch_count: int | None = None,
        cover_image: discord.Attachment | None = None,
    ):
        await interaction.response.defer(ephemeral=True)
        update_data: dict[str, Any] = {}
        if status is not None:
            update_data["status"] = status.value
        if rating is not None:
            update_data["rating"] = float(rating.value)
        if season is not None:
            update_data["currentSeason"] = season
        if episode is not None:
            update_data["currentEpisode"] = episode
        if total_seasons is not None:
            update_data["totalSeasons"] = total_seasons
        if total_episodes is not None:
            update_data["totalEpisodes"] = total_episodes
        if review is not None:
            update_data["review"] = review
        if start_date is not None:
            update_data["startDate"] = start_date
        if end_date is not None:
            update_data["endDate"] = end_date
        if rewatch_count is not None:
            update_data["rewatchCount"] = rewatch_count

        cover_file = None
        if cover_image:
            cover_file = (cover_image.filename, await cover_image.read())

        if not update_data and not cover_file:
            await interaction.followup.send("Please specify at least one field to update.", ephemeral=True)
            return

        try:
            updated = await self.update_media_in_pocketbase(
                user_id=str(interaction.user.id),
                media_query=media,
                update_data=update_data,
                cover_file=cover_file,
            )
            embed = _build_media_embed(updated, action_label="Updated")
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(f"Failed to update media: {e}", ephemeral=True)

    @edit_cmd.autocomplete("media")
    async def edit_media_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.media_autocomplete(interaction, current)

    @watch_group.command(name="list", description="View your personal movie and TV show watchlist.")
    @app_commands.describe(
        status="Filter by watch status",
        media_type="Filter by Movie or TV Show",
    )
    @app_commands.choices(
        status=[
            app_commands.Choice(name="All", value="all"),
            app_commands.Choice(name="Watching", value="watching"),
            app_commands.Choice(name="Watched", value="watched"),
            app_commands.Choice(name="Planned", value="planned"),
            app_commands.Choice(name="Dropped", value="dropped"),
        ],
        media_type=[
            app_commands.Choice(name="All", value="all"),
            app_commands.Choice(name="Movies", value="movie"),
            app_commands.Choice(name="TV Shows", value="tv"),
        ],
    )
    async def list_cmd(
        self,
        interaction: discord.Interaction,
        status: app_commands.Choice[str] | None = None,
        media_type: app_commands.Choice[str] | None = None,
    ):
        await interaction.response.defer(ephemeral=True)
        items = await self.fetch_watchlist(str(interaction.user.id))
        if not items:
            await interaction.followup.send(
                "Your watchlist is empty! Log something with `/watch log` or ask `@Shisho`.",
                ephemeral=True,
            )
            return

        status_val = status.value if status is not None else "all"
        type_val = media_type.value if media_type is not None else "all"

        movies_watched = sum(1 for i in items if i["mediaType"] == "movie" and i["status"] == "watched")
        shows_watching = sum(1 for i in items if i["mediaType"] == "tv" and i["status"] == "watching")
        shows_watched = sum(1 for i in items if i["mediaType"] == "tv" and i["status"] == "watched")
        rated_vals = [i["rating"] for i in items if i.get("rating", 0) > 0]
        avg_str = f" · Avg: {sum(rated_vals) / len(rated_vals):.1f}/5" if rated_vals else ""

        filtered = items
        if status_val != "all":
            filtered = [i for i in filtered if i["status"] == status_val]
        if type_val != "all":
            filtered = [i for i in filtered if i["mediaType"] == type_val]

        if not filtered:
            await interaction.followup.send("No entries match those filters.", ephemeral=True)
            return

        header = (
            f"**Watchlist** — 🎬 {movies_watched} movies watched · "
            f"📺 {shows_watching} watching / {shows_watched} watched{avg_str}\n"
        )
        lines = [header]
        for i in filtered:
            icon = "📺" if i["mediaType"] == "tv" else "🎬"
            rel = str(i.get("releaseDate") or "")
            yr = f" ({rel[:4]})" if len(rel) >= 4 else ""
            parts = [i["status"]]
            if i["mediaType"] == "tv" and (i["currentSeason"] > 0 or i["currentEpisode"] > 0):
                parts.append(f"S{i['currentSeason']}E{i['currentEpisode']}" if i["currentSeason"] > 0 else f"Ep {i['currentEpisode']}")
            r_str = tmdb_utils.format_rating(i.get("rating", 0.0))
            if r_str:
                parts.append(r_str)
            lines.append(f"- {icon} **{i['title']}**{yr} — {' · '.join(parts)}")

        full_text = "\n".join(lines)
        chunks = split_message(full_text, limit=1900)
        for chunk in chunks:
            await interaction.followup.send(chunk, ephemeral=True)

    @watch_group.command(name="delete", description="Remove a movie or TV show from your watchlist.")
    @app_commands.describe(media="Select from your logged movies/shows or type a title/ID")
    async def delete_cmd(self, interaction: discord.Interaction, media: str):
        await interaction.response.defer(ephemeral=True)
        res = await self.delete_media_from_pocketbase(str(interaction.user.id), media)
        await interaction.followup.send(res, ephemeral=True)

    @delete_cmd.autocomplete("media")
    async def delete_media_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.media_autocomplete(interaction, current)

    @watch_group.command(name="info", description="Look up movie or TV show details and quick-log it.")
    @app_commands.describe(
        query="Movie or TV show title",
        media_type="Movie or TV Show (optional)",
        year="Release year (optional)",
    )
    @app_commands.choices(
        media_type=[
            app_commands.Choice(name="Movie", value="movie"),
            app_commands.Choice(name="TV Show", value="tv"),
        ]
    )
    async def info_cmd(
        self,
        interaction: discord.Interaction,
        query: str,
        media_type: app_commands.Choice[str] | None = None,
        year: int | None = None,
    ):
        await interaction.response.defer()
        req_type = media_type.value if media_type is not None else None
        api_key = self.tmdb_api_key or os.getenv("TMDB_API_KEY")
        meta = await tmdb_utils.fetch_media_data(
            query=query,
            media_type=req_type,
            year=year,
            api_key=api_key,
        )
        if not meta:
            await interaction.followup.send(f"No movie or TV show found matching **{query}**.")
            return

        embed = _build_media_embed(meta)
        genres = meta.get("genres") or []
        if genres:
            embed.add_field(name="Genres", value=", ".join(genres[:4]), inline=True)
        if meta.get("voteAverage"):
            embed.set_footer(text=f"Source: {meta.get('source', 'tmdb').upper()} · Avg {meta['voteAverage']:.1f}/10")

        view = MediaQuickLogView(self, meta)
        await interaction.followup.send(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(Watchlist(bot))
