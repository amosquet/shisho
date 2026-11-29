"""
utils/tmdb.py - Movie & TV Show metadata lookup, caching, and half-star rating helpers.
Supports TMDB (v3 API key or v4 Read Access Token) with zero-config fallbacks to
TVMaze (TV shows) and iTunes Search (movies).
"""

import html
import json
import os
import re
from typing import Any

import aiohttp

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
TVMAZE_BASE_URL = "https://api.tvmaze.com"
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"

CACHE_FILE = os.path.join("data", "media_cache.json")
_cache: dict[str, dict] | None = None


def normalize_rating(value: Any) -> float:
    """
    Normalize a rating to [0.0, 5.0] in 0.5-star increments.
    Returns 0.0 for None, empty, or <= 0 values.
    """
    if value is None or value == "":
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num <= 0:
        return 0.0
    clamped = max(0.0, min(5.0, num))
    return round(clamped * 2) / 2


def format_rating(rating: Any) -> str:
    """
    Format a normalized half-star rating as stars + numeric score.
    Returns "" if unrated (<= 0).
    Examples:
        4.5 -> "★★★★½ (4.5/5)"
        5.0 -> "★★★★★ (5/5)"
        0.5 -> "½ (0.5/5)"
    """
    r = normalize_rating(rating)
    if r <= 0:
        return ""
    full_stars = int(r)
    has_half = (r - full_stars) >= 0.5
    stars = ("★" * full_stars) + ("½" if has_half else "")
    return f"{stars} ({r:g}/5)"


def _load_cache() -> dict[str, dict]:
    global _cache
    if _cache is not None:
        return _cache
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                _cache = data if isinstance(data, dict) else {}
                return _cache
        except Exception as e:
            print(f"Failed to load media cache: {e}")
            _cache = {}
            return _cache
    _cache = {}
    return _cache


def _save_cache() -> None:
    global _cache
    if _cache is None:
        return
    try:
        os.makedirs(os.path.dirname(CACHE_FILE) or ".", exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_cache, f, indent=4)
    except Exception as e:
        print(f"Failed to save media cache: {e}")


def _cache_key(query: str, media_type: str | None = None, year: int | str | None = None) -> str:
    m = (media_type or "multi").strip().lower()
    q = (query or "").strip().lower()
    y = str(year).strip() if year else ""
    return f"{m}::{q}::{y}"


def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"<[^>]+>", "", str(raw))
    return html.unescape(cleaned).strip()


def _tmdb_auth(api_key: str) -> tuple[dict[str, str], dict[str, str]]:
    """
    Build (headers, params) for TMDB requests.
    Supports both v4 Read Access Tokens (Bearer) and v3 API keys (query param).
    """
    token = (api_key or "").strip()
    if token.startswith("eyJ") or len(token) > 40:
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}, {}
    return {"Accept": "application/json"}, {"api_key": token}


async def download_image(url: str) -> tuple[str | None, bytes | None]:
    """Download a poster image from a URL and return ('poster.jpg', bytes)."""
    if not url:
        return None, None
    clean_url = url.replace("http://", "https://")
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(clean_url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    return "poster.jpg", data
    except Exception as e:
        print(f"Failed to download image from {clean_url}: {e}")
    return None, None


async def search_tmdb(
    query: str,
    media_type: str | None = None,
    year: int | str | None = None,
    api_key: str | None = None,
    limit: int = 5,
) -> list[dict]:
    """
    Search TMDB for movies and/or TV shows.
    Returns a list of normalized candidate summary dicts.
    """
    key = (api_key or os.getenv("TMDB_API_KEY", "")).strip()
    if not key or not query or not query.strip():
        return []

    norm_type = (media_type or "").strip().lower()
    if norm_type in ("show", "series"):
        norm_type = "tv"

    headers, auth_params = _tmdb_auth(key)
    params = dict(auth_params)
    params["query"] = query.strip()
    params["include_adult"] = "false"

    if norm_type == "movie":
        endpoint = f"{TMDB_BASE_URL}/search/movie"
        if year:
            params["year"] = str(year)
    elif norm_type == "tv":
        endpoint = f"{TMDB_BASE_URL}/search/tv"
        if year:
            params["first_air_date_year"] = str(year)
    else:
        endpoint = f"{TMDB_BASE_URL}/search/multi"

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(endpoint, params=params, headers=headers) as resp:
                if resp.status != 200:
                    return []
                data = await resp.json()
                raw_results = data.get("results") or []
    except Exception as e:
        print(f"TMDB search failed: {e}")
        return []

    candidates: list[dict] = []
    for item in raw_results:
        item_type = norm_type or item.get("media_type", "")
        if item_type not in ("movie", "tv"):
            continue
        title = item.get("title") if item_type == "movie" else item.get("name")
        release_date = (
            item.get("release_date") if item_type == "movie" else item.get("first_air_date")
        ) or ""
        poster_path = item.get("poster_path") or ""
        image_url = f"{TMDB_IMAGE_BASE}{poster_path}" if poster_path else ""
        candidates.append(
            {
                "tmdbId": str(item.get("id", "")),
                "mediaType": item_type,
                "title": title or "Unknown Title",
                "releaseDate": release_date,
                "description": (item.get("overview") or "").strip(),
                "imageUrl": image_url,
                "voteAverage": float(item.get("vote_average") or 0.0),
            }
        )

    if year and not norm_type:
        year_str = str(year).strip()
        year_matches = [c for c in candidates if c["releaseDate"].startswith(year_str)]
        others = [c for c in candidates if not c["releaseDate"].startswith(year_str)]
        candidates = year_matches + others

    return candidates[:limit]


async def fetch_tmdb_details(
    tmdb_id: str | int,
    media_type: str,
    api_key: str | None = None,
) -> dict | None:
    """
    Fetch full TMDB details (credits, external_ids, runtime/seasons) for a movie or TV show.
    """
    key = (api_key or os.getenv("TMDB_API_KEY", "")).strip()
    if not key or not tmdb_id:
        return None

    norm_type = "tv" if str(media_type).strip().lower() in ("tv", "show", "series") else "movie"
    headers, auth_params = _tmdb_auth(key)
    params = dict(auth_params)
    params["append_to_response"] = "credits,external_ids"
    endpoint = f"{TMDB_BASE_URL}/{norm_type}/{tmdb_id}"

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(endpoint, params=params, headers=headers) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
    except Exception as e:
        print(f"TMDB details fetch failed: {e}")
        return None

    external_ids = data.get("external_ids") or {}
    imdb_id = str(external_ids.get("imdb_id") or data.get("imdb_id") or "")
    poster_path = data.get("poster_path") or ""
    image_url = f"{TMDB_IMAGE_BASE}{poster_path}" if poster_path else ""
    genres = [g.get("name") for g in (data.get("genres") or []) if isinstance(g, dict) and g.get("name")]

    if norm_type == "movie":
        title = data.get("title") or data.get("original_title") or "Unknown Title"
        release_date = data.get("release_date") or ""
        runtime = int(data.get("runtime") or 0)
        total_seasons = 0
        total_episodes = 0
        crew = (data.get("credits") or {}).get("crew") or []
        directors = [c.get("name") for c in crew if c.get("job") == "Director" and c.get("name")]
        creator = ", ".join(directors)
    else:
        title = data.get("name") or data.get("original_name") or "Unknown Title"
        release_date = data.get("first_air_date") or ""
        ep_runtimes = data.get("episode_run_time") or []
        if ep_runtimes:
            runtime = int(ep_runtimes[0] or 0)
        else:
            last_ep = data.get("last_episode_to_air") or {}
            runtime = int(last_ep.get("runtime") or 0)
        total_seasons = int(data.get("number_of_seasons") or 0)
        total_episodes = int(data.get("number_of_episodes") or 0)
        created_by = [c.get("name") for c in (data.get("created_by") or []) if c.get("name")]
        if created_by:
            creator = ", ".join(created_by)
        else:
            networks = [n.get("name") for n in (data.get("networks") or []) if n.get("name")]
            creator = networks[0] if networks else ""

    return {
        "mediaType": norm_type,
        "tmdbId": str(data.get("id") or tmdb_id),
        "imdbId": imdb_id,
        "title": title,
        "creator": creator,
        "releaseDate": release_date,
        "runtime": max(0, runtime),
        "totalSeasons": max(0, total_seasons),
        "totalEpisodes": max(0, total_episodes),
        "description": (data.get("overview") or "").strip(),
        "imageUrl": image_url,
        "genres": genres,
        "voteAverage": float(data.get("vote_average") or 0.0),
        "source": "tmdb",
    }


async def fetch_tvmaze_data(query: str) -> dict | None:
    """
    Zero-config fallback for TV shows using the public TVMaze API.
    """
    if not query or not query.strip():
        return None
    url = f"{TVMAZE_BASE_URL}/singlesearch/shows"
    params = {"q": query.strip(), "embed": "episodes"}
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                if not isinstance(data, dict) or not data.get("name"):
                    return None
    except Exception as e:
        print(f"TVMaze lookup failed: {e}")
        return None

    episodes = (data.get("_embedded") or {}).get("episodes") or []
    seasons_set = {ep.get("season") for ep in episodes if ep.get("season") is not None}
    total_seasons = len(seasons_set)
    total_episodes = len(episodes)

    externals = data.get("externals") or {}
    imdb_id = str(externals.get("imdb") or "")
    network = data.get("network") or data.get("webChannel") or {}
    creator = str(network.get("name") or "") if isinstance(network, dict) else ""
    image = data.get("image") or {}
    image_url = str(image.get("original") or image.get("medium") or "") if isinstance(image, dict) else ""
    runtime = int(data.get("averageRuntime") or data.get("runtime") or 0)

    return {
        "mediaType": "tv",
        "tmdbId": "",
        "imdbId": imdb_id,
        "title": data.get("name") or "Unknown Title",
        "creator": creator,
        "releaseDate": str(data.get("premiered") or ""),
        "runtime": max(0, runtime),
        "totalSeasons": max(0, total_seasons),
        "totalEpisodes": max(0, total_episodes),
        "description": _strip_html(data.get("summary")),
        "imageUrl": image_url,
        "genres": list(data.get("genres") or []),
        "voteAverage": float((data.get("rating") or {}).get("average") or 0.0),
        "source": "tvmaze",
    }


async def fetch_itunes_movie_data(
    query: str,
    year: int | str | None = None,
) -> dict | None:
    """
    Zero-config fallback for movies using the public iTunes Search API.
    """
    if not query or not query.strip():
        return None
    params = {
        "term": query.strip(),
        "media": "movie",
        "entity": "movie",
        "limit": 5,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(ITUNES_SEARCH_URL, params=params) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                results = data.get("results") or []
                if not results:
                    return None
    except Exception as e:
        print(f"iTunes movie lookup failed: {e}")
        return None

    clean_q = query.strip().lower()
    year_str = str(year).strip() if year else ""

    def _score(item: dict) -> tuple[int, int]:
        title_match = 1 if str(item.get("trackName") or "").strip().lower() == clean_q else 0
        rel = str(item.get("releaseDate") or "")
        year_match = 1 if (year_str and rel.startswith(year_str)) else 0
        return (year_match, title_match)

    best = max(results, key=_score)
    art = str(best.get("artworkUrl100") or "")
    if art:
        art = art.replace("100x100bb", "600x600bb")
    rel_date = str(best.get("releaseDate") or "")[:10]
    time_ms = int(best.get("trackTimeMillis") or 0)
    runtime = time_ms // 60000 if time_ms > 0 else 0
    desc = str(best.get("longDescription") or best.get("shortDescription") or "").strip()
    genre = best.get("primaryGenreName")

    return {
        "mediaType": "movie",
        "tmdbId": "",
        "imdbId": "",
        "title": best.get("trackName") or "Unknown Title",
        "creator": str(best.get("artistName") or ""),
        "releaseDate": rel_date,
        "runtime": max(0, runtime),
        "totalSeasons": 0,
        "totalEpisodes": 0,
        "description": desc,
        "imageUrl": art,
        "genres": [genre] if genre else [],
        "voteAverage": 0.0,
        "source": "itunes",
    }


async def fetch_media_data(
    query: str,
    media_type: str | None = None,
    year: int | str | None = None,
    api_key: str | None = None,
) -> dict | None:
    """
    Fetch normalized movie or TV show metadata with local JSON caching.
    Uses TMDB when TMDB_API_KEY is configured, falling back to TVMaze / iTunes Search.
    """
    if not query or not query.strip():
        return None

    norm_type = (media_type or "").strip().lower() or None
    if norm_type in ("show", "series"):
        norm_type = "tv"
    elif norm_type not in ("movie", "tv"):
        norm_type = None

    cache = _load_cache()
    key_str = _cache_key(query, norm_type, year)
    if key_str in cache:
        return cache[key_str]

    result: dict | None = None
    tmdb_key = (api_key or os.getenv("TMDB_API_KEY", "")).strip()

    if tmdb_key:
        candidates = await search_tmdb(
            query=query,
            media_type=norm_type,
            year=year,
            api_key=tmdb_key,
            limit=5,
        )
        if candidates:
            top = candidates[0]
            result = await fetch_tmdb_details(
                tmdb_id=top["tmdbId"],
                media_type=top["mediaType"],
                api_key=tmdb_key,
            )

    if result is None:
        if norm_type == "tv":
            result = await fetch_tvmaze_data(query)
        elif norm_type == "movie":
            result = await fetch_itunes_movie_data(query, year=year)
        else:
            itunes_res = await fetch_itunes_movie_data(query, year=year)
            tvmaze_res = await fetch_tvmaze_data(query)
            if itunes_res and tvmaze_res:
                clean_q = query.strip().lower()
                year_str = str(year).strip() if year else ""
                itunes_exact = itunes_res["title"].strip().lower() == clean_q
                tvmaze_exact = tvmaze_res["title"].strip().lower() == clean_q
                itunes_year = bool(year_str and itunes_res["releaseDate"].startswith(year_str))
                tvmaze_year = bool(year_str and tvmaze_res["releaseDate"].startswith(year_str))
                if (tvmaze_year and not itunes_year) or (tvmaze_exact and not itunes_exact):
                    result = tvmaze_res
                else:
                    result = itunes_res
            else:
                result = itunes_res or tvmaze_res

    if result is not None:
        cache[key_str] = result
        _save_cache()

    return result
