"""
tools/watchlist.py - AI Tool definitions and handlers for the Movie & TV Show Watchlist domain.
"""

from datetime import datetime
import os
from google.genai import types

from utils import tmdb as tmdb_utils


ADD_MEDIA_TOOL = types.FunctionDeclaration(
    name="add_media",
    description="Logs or adds a movie or TV show to the user's personal watchlist on PocketBase (`shisho_media`).",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "title": types.Schema(
                type=types.Type.STRING,
                description="The title of the movie or TV show",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Whether this is a 'movie' or 'tv' show (auto-detected if omitted)",
                enum=["movie", "tv"],
            ),
            "status": types.Schema(
                type=types.Type.STRING,
                description="Watch status",
                enum=["planned", "watching", "watched", "dropped"],
            ),
            "year": types.Schema(
                type=types.Type.INTEGER,
                description="Release year to disambiguate titles (optional)",
            ),
            "creator": types.Schema(
                type=types.Type.STRING,
                description="Director (movie) or creator/network (TV) (optional)",
            ),
            "rating": types.Schema(
                type=types.Type.NUMBER,
                description="Half-star rating from 0.5 to 5.0 in 0.5 increments (0 to clear).",
            ),
            "current_season": types.Schema(
                type=types.Type.INTEGER,
                description="Current season number for TV shows (>= 0).",
            ),
            "current_episode": types.Schema(
                type=types.Type.INTEGER,
                description="Current episode number for TV shows (>= 0).",
            ),
            "total_seasons": types.Schema(
                type=types.Type.INTEGER,
                description="Total seasons for TV shows (>= 0, auto-filled if omitted).",
            ),
            "total_episodes": types.Schema(
                type=types.Type.INTEGER,
                description="Total episodes for TV shows (>= 0, auto-filled if omitted).",
            ),
            "runtime": types.Schema(
                type=types.Type.INTEGER,
                description="Runtime in minutes (>= 0, auto-filled if omitted).",
            ),
            "start_date": types.Schema(
                type=types.Type.STRING,
                description="Start date (YYYY-MM-DD) (optional)",
            ),
            "end_date": types.Schema(
                type=types.Type.STRING,
                description="Finished/watched date (YYYY-MM-DD) (optional)",
            ),
            "review": types.Schema(
                type=types.Type.STRING,
                description="User's personal review or notes (optional)",
            ),
            "description": types.Schema(
                type=types.Type.STRING,
                description="Synopsis/overview (optional, auto-filled if omitted)",
            ),
            "rewatch_count": types.Schema(
                type=types.Type.INTEGER,
                description="Number of rewatches (>= 0).",
            ),
            "tmdb_id": types.Schema(
                type=types.Type.STRING,
                description="TMDB ID (optional)",
            ),
            "imdb_id": types.Schema(
                type=types.Type.STRING,
                description="IMDb ID (optional)",
            ),
        },
        required=["title"],
    ),
)

GET_WATCHLIST_TOOL = types.FunctionDeclaration(
    name="get_watchlist",
    description="Retrieves the user's personal movie and TV show watchlist from PocketBase (`shisho_media`), including titles, types, statuses, half-star ratings, season/episode progress, dates, and reviews.",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "status": types.Schema(
                type=types.Type.STRING,
                description="Optional filter by status: 'planned', 'watching', 'watched', 'dropped', or 'all'",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Optional filter by type: 'movie', 'tv', or 'all'",
            ),
        },
    ),
)

UPDATE_MEDIA_TOOL = types.FunctionDeclaration(
    name="update_media",
    description="Updates an existing movie or TV show on the user's watchlist by title, creator, TMDB/IMDb ID, or record ID (e.g. status, half-star rating 0.5-5.0, TV season/episode progress, dates, review, rewatch count).",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="The title, creator, TMDB/IMDb ID, or record ID of the movie/show to update",
            ),
            "title": types.Schema(type=types.Type.STRING, description="New title (optional)"),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Media type ('movie' or 'tv')",
                enum=["movie", "tv"],
            ),
            "status": types.Schema(
                type=types.Type.STRING,
                description="New watch status",
                enum=["planned", "watching", "watched", "dropped"],
            ),
            "rating": types.Schema(
                type=types.Type.NUMBER,
                description="Half-star rating from 0.5 to 5.0 in 0.5 increments (0 to clear).",
            ),
            "current_season": types.Schema(type=types.Type.INTEGER, description="Current season (>= 0)."),
            "current_episode": types.Schema(type=types.Type.INTEGER, description="Current episode (>= 0)."),
            "total_seasons": types.Schema(type=types.Type.INTEGER, description="Total seasons (>= 0)."),
            "total_episodes": types.Schema(type=types.Type.INTEGER, description="Total episodes (>= 0)."),
            "start_date": types.Schema(type=types.Type.STRING, description="Start date (YYYY-MM-DD)"),
            "end_date": types.Schema(type=types.Type.STRING, description="Finished date (YYYY-MM-DD)"),
            "review": types.Schema(type=types.Type.STRING, description="Personal review or notes"),
            "description": types.Schema(type=types.Type.STRING, description="Synopsis"),
            "rewatch_count": types.Schema(type=types.Type.INTEGER, description="Rewatch count (>= 0)."),
            "creator": types.Schema(type=types.Type.STRING, description="Director or creator"),
            "release_date": types.Schema(type=types.Type.STRING, description="Release date (YYYY-MM-DD or YYYY)"),
        },
        required=["query"],
    ),
)

DELETE_MEDIA_TOOL = types.FunctionDeclaration(
    name="delete_media",
    description="Removes a movie or TV show from the user's personal watchlist by title, ID, or TMDB/IMDb ID.",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="The title, ID, or TMDB/IMDb ID of the movie or show to remove",
            ),
        },
        required=["query"],
    ),
)


def _unpack_args(args, user_id, kwargs):
    if isinstance(args, str) and isinstance(user_id, dict):
        return user_id, args
    if user_id is None and "user_id" in kwargs:
        user_id = kwargs["user_id"]
    return args or {}, user_id


async def handle_add_media(bot, args: dict, user_id: str = None, context: dict | None = None, **kwargs) -> str:
    """Handler for the add_media AI tool."""
    args, user_id = _unpack_args(args, user_id, kwargs)
    watchlist_cog = bot.get_cog("Watchlist")
    if not watchlist_cog:
        return "Error: Watchlist cog is unavailable."

    title = str(args.get("title", "")).strip()
    if not title:
        return "Error: Title is required."

    req_type = args.get("media_type", args.get("mediaType"))
    req_type = str(req_type).strip().lower() if req_type else None
    if req_type in ("show", "series"):
        req_type = "tv"

    status = str(args.get("status", "planned")).strip().lower()
    if status not in ("planned", "watching", "watched", "dropped"):
        status = "planned"

    year = args.get("year")
    creator = str(args.get("creator", "")).strip()
    release_date = str(args.get("release_date", args.get("releaseDate", ""))).strip()
    tmdb_id = str(args.get("tmdb_id", args.get("tmdbId", ""))).strip()
    imdb_id = str(args.get("imdb_id", args.get("imdbId", ""))).strip()
    start_date = str(args.get("start_date", args.get("startDate", ""))).strip()
    end_date = str(args.get("end_date", args.get("endDate", ""))).strip()
    review = str(args.get("review", "")).strip()
    description = str(args.get("description", "")).strip()
    raw_rating = args.get("rating")
    raw_cs = args.get("current_season", args.get("currentSeason"))
    raw_ce = args.get("current_episode", args.get("currentEpisode"))
    raw_ts = args.get("total_seasons", args.get("totalSeasons"))
    raw_te = args.get("total_episodes", args.get("totalEpisodes"))
    raw_rt = args.get("runtime")
    raw_rw = args.get("rewatch_count", args.get("rewatchCount"))

    api_key = getattr(watchlist_cog, "tmdb_api_key", None) or os.getenv("TMDB_API_KEY")
    meta = await tmdb_utils.fetch_media_data(
        query=title,
        media_type=req_type,
        year=year,
        api_key=api_key,
    )

    final_title = (meta or {}).get("title") or title
    final_type = req_type or (meta or {}).get("mediaType") or (
        "tv" if (raw_cs is not None or raw_ce is not None) else "movie"
    )
    creator = creator or (meta or {}).get("creator", "")
    release_date = release_date or (meta or {}).get("releaseDate", "") or (str(year) if year else "")
    tmdb_id = tmdb_id or (meta or {}).get("tmdbId", "")
    imdb_id = imdb_id or (meta or {}).get("imdbId", "")
    description = description or (meta or {}).get("description", "")
    image_url = (meta or {}).get("imageUrl", "")
    final_rt = int(raw_rt if raw_rt is not None else ((meta or {}).get("runtime") or 0))
    final_ts = int(raw_ts if raw_ts is not None else ((meta or {}).get("totalSeasons") or 0))
    final_te = int(raw_te if raw_te is not None else ((meta or {}).get("totalEpisodes") or 0))

    cover_filename = None
    cover_data = None
    if image_url:
        cover_filename, cover_data = await tmdb_utils.download_image(image_url)

    today = datetime.now().strftime("%Y-%m-%d")
    final_start = start_date if start_date else (today if status in ("watching", "watched") else "")
    final_end = end_date if end_date else (today if status == "watched" else "")
    final_rating = tmdb_utils.normalize_rating(raw_rating)

    entry = await watchlist_cog.add_media_to_pocketbase(
        discord_id=user_id,
        title=final_title,
        media_type=final_type,
        status_val=status,
        creator=creator,
        release_date=release_date,
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        rating=final_rating,
        start_date=final_start,
        end_date=final_end,
        runtime=final_rt,
        current_season=int(raw_cs or 0),
        current_episode=int(raw_ce or 0),
        total_seasons=final_ts,
        total_episodes=final_te,
        rewatch_count=int(raw_rw or 0),
        description=description,
        review=review,
        image_url=image_url,
        cover_filename=cover_filename,
        cover_data=cover_data,
    )

    extras = [f"type: {entry['mediaType']}", f"status: {entry['status']}"]
    if entry["mediaType"] == "tv" and (entry["currentSeason"] > 0 or entry["currentEpisode"] > 0):
        extras.append(f"progress: S{entry['currentSeason']}E{entry['currentEpisode']}")
    r_str = tmdb_utils.format_rating(entry.get("rating", 0.0))
    if r_str:
        extras.append(f"rating: {r_str}")
    return f"Successfully logged '{entry['title']}' ({', '.join(extras)}) to your watchlist."


async def handle_get_watchlist(bot, args: dict, user_id: str = None, context: dict | None = None, **kwargs) -> str:
    """Handler for the get_watchlist AI tool."""
    args, user_id = _unpack_args(args, user_id, kwargs)
    watchlist_cog = bot.get_cog("Watchlist")
    if not watchlist_cog:
        return "Error: Watchlist cog is unavailable."

    status_filter = str(args.get("status", "")).strip().lower()
    type_filter = str(args.get("media_type", args.get("mediaType", ""))).strip().lower()
    if type_filter in ("show", "series"):
        type_filter = "tv"

    all_items = await watchlist_cog.fetch_watchlist(user_id)
    if not all_items:
        return "No movies or TV shows found on your watchlist."

    movies_watched = sum(1 for i in all_items if i.get("mediaType") == "movie" and i.get("status") == "watched")
    shows_watching = sum(1 for i in all_items if i.get("mediaType") == "tv" and i.get("status") == "watching")
    shows_watched = sum(1 for i in all_items if i.get("mediaType") == "tv" and i.get("status") == "watched")
    rated = [i["rating"] for i in all_items if i.get("rating", 0) > 0]
    avg_part = f", avg rating {sum(rated) / len(rated):.1f}/5" if rated else ""
    stats_header = (
        f"Stats: {movies_watched} movies watched, {shows_watching} shows watching, "
        f"{shows_watched} shows watched{avg_part}"
    )

    items = all_items
    if status_filter and status_filter != "all":
        items = [i for i in items if i.get("status", "").lower() == status_filter]
    if type_filter and type_filter != "all":
        items = [i for i in items if i.get("mediaType", "").lower() == type_filter]

    if not items:
        return f"No entries found matching filters (status='{status_filter or 'all'}', type='{type_filter or 'all'}')."

    lines = [stats_header]
    for i in items:
        icon = "📺" if i.get("mediaType") == "tv" else "🎬"
        rel = str(i.get("releaseDate") or "")
        yr = f" ({rel[:4]})" if len(rel) >= 4 else ""
        extras = []
        if i.get("creator"):
            extras.append(f"By: {i['creator']}")
        if i.get("mediaType") == "tv" and (i.get("currentSeason", 0) > 0 or i.get("currentEpisode", 0) > 0):
            prog = f"S{i['currentSeason']}E{i['currentEpisode']}"
            if i.get("totalSeasons", 0) > 0:
                prog += f" / {i['totalSeasons']}S"
            extras.append(f"Progress: {prog}")
        r_str = tmdb_utils.format_rating(i.get("rating", 0.0))
        if r_str:
            extras.append(f"Rating: {r_str}")
        if i.get("rewatchCount", 0) > 0:
            extras.append(f"Rewatches: {i['rewatchCount']}")
        if i.get("endDate"):
            extras.append(f"Watched: {i['endDate']}")
        elif i.get("startDate"):
            extras.append(f"Started: {i['startDate']}")
        if i.get("review"):
            rev = i["review"]
            extras.append(f"Review: {rev[:100] + '...' if len(rev) > 100 else rev}")
        extra_str = f" [{', '.join(extras)}]" if extras else ""
        lines.append(f"- {icon} **{i.get('title', 'Unknown')}**{yr} (Status: {i.get('status', 'unknown')}){extra_str}")

    return "\n".join(lines)


async def handle_update_media(bot, args: dict, user_id: str = None, context: dict | None = None, **kwargs) -> str:
    """Handler for the update_media AI tool."""
    args, user_id = _unpack_args(args, user_id, kwargs)
    watchlist_cog = bot.get_cog("Watchlist")
    if not watchlist_cog:
        return "Error: Watchlist cog is unavailable."

    query = str(args.get("query", args.get("title", ""))).strip()
    if not query:
        return "Error: Media query (title, ID, or TMDB ID) is required."

    update_data: dict = {}
    field_map = (
        ("title", "title"),
        ("creator", "creator"),
        ("status", "status"),
        ("rating", "rating"),
        ("review", "review"),
        ("description", "description"),
        ("media_type", "mediaType"),
        ("mediaType", "mediaType"),
        ("current_season", "currentSeason"),
        ("currentSeason", "currentSeason"),
        ("current_episode", "currentEpisode"),
        ("currentEpisode", "currentEpisode"),
        ("total_seasons", "totalSeasons"),
        ("totalSeasons", "totalSeasons"),
        ("total_episodes", "totalEpisodes"),
        ("totalEpisodes", "totalEpisodes"),
        ("start_date", "startDate"),
        ("startDate", "startDate"),
        ("end_date", "endDate"),
        ("endDate", "endDate"),
        ("release_date", "releaseDate"),
        ("releaseDate", "releaseDate"),
        ("rewatch_count", "rewatchCount"),
        ("rewatchCount", "rewatchCount"),
    )
    for src, dst in field_map:
        if src in args and args[src] is not None:
            update_data[dst] = args[src]

    if not update_data:
        return "Error: No update parameters provided."

    try:
        updated = await watchlist_cog.update_media_in_pocketbase(
            user_id=user_id,
            media_query=query,
            update_data=update_data,
        )
        details = [f"Status: {updated.get('status', 'unknown')}"]
        if updated.get("mediaType") == "tv" and (updated.get("currentSeason", 0) > 0 or updated.get("currentEpisode", 0) > 0):
            details.append(f"Progress: S{updated['currentSeason']}E{updated['currentEpisode']}")
        r_str = tmdb_utils.format_rating(updated.get("rating", 0.0))
        if r_str:
            details.append(f"Rating: {r_str}")
        return f"Successfully updated '{updated.get('title', query)}' ({', '.join(details)})."
    except Exception as e:
        return f"Error updating media: {e}"


async def handle_delete_media(bot, args: dict, user_id: str = None, context: dict | None = None, **kwargs) -> str:
    """Handler for the delete_media AI tool."""
    args, user_id = _unpack_args(args, user_id, kwargs)
    watchlist_cog = bot.get_cog("Watchlist")
    if not watchlist_cog:
        return "Error: Watchlist cog is unavailable."

    query = str(args.get("query", args.get("title", ""))).strip()
    if not query:
        return "Error: Movie/show title or ID is required."
    return await watchlist_cog.delete_media_from_pocketbase(user_id, query)
