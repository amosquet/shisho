"""Plex HTTP API endpoints and static template serving."""

import os
from typing import Any

import aiohttp.web
import discord
import sentry_sdk

from .middleware import RateLimiter, _get_public_base_url, _get_query_param

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TEMPLATES_DIR = os.path.join(_BASE_DIR, "templates")


async def handle_plex_now_playing(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        base_url = _get_public_base_url(request)
        data = await plex_monitor.get_now_playing(base_url=base_url)
        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch Plex status"},
            status=500,
        )


async def handle_plex_now_watching(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        base_url = _get_public_base_url(request)
        data = await plex_monitor.get_now_watching(base_url=base_url)
        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch Plex watch status"},
            status=500,
        )


async def handle_plex_watch_history(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        raw_type = _get_query_param(request, "type", "all").lower()
        media_type = raw_type if raw_type in ("all", "movie", "show", "episode") else "all"

        raw_limit = _get_query_param(request, "limit", "15")
        try:
            limit = max(1, min(50, int(raw_limit)))
        except (ValueError, TypeError):
            limit = 15

        raw_on_deck = _get_query_param(request, "on_deck", "true").lower()
        include_on_deck = raw_on_deck not in ("false", "0", "no", "off")

        base_url = _get_public_base_url(request)
        data = await plex_monitor.get_watch_history(
            base_url=base_url,
            media_type=media_type,
            limit=limit,
            include_on_deck=include_on_deck,
        )
        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "public, max-age=30"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch Plex watch history"},
            status=500,
        )


async def handle_plex_video(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        rating_key = _get_query_param(request, "id", "")
        if not rating_key:
            return aiohttp.web.json_response(
                {"error": "Missing 'id' query parameter."}, status=400
            )

        raw_type = _get_query_param(request, "type", "").lower()
        if raw_type in ("all", "movie", "show", "season", "episode"):
            media_type = raw_type
        else:
            path = str(getattr(request, "path", "") or "").lower()
            if path.endswith("/movie"):
                media_type = "movie"
            elif path.endswith("/show"):
                media_type = "show"
            else:
                media_type = "all"

        base_url = _get_public_base_url(request)
        data = await plex_monitor.get_video_details(
            rating_key, media_type=media_type, base_url=base_url
        )
        if not data:
            return aiohttp.web.json_response(
                {"error": "Video item not found."}, status=404
            )

        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=1800"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch video details"},
            status=500,
        )


async def handle_plex_video_stats(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        base_url = _get_public_base_url(request)
        data = await plex_monitor.get_video_library_stats(base_url=base_url)
        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "public, max-age=300"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch Plex video stats"},
            status=500,
        )


async def handle_plex_cover(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        version_key = _get_query_param(request, "v", "")
        result = await plex_monitor.get_cover_image(version_key=version_key)
        if not result:
            return aiohttp.web.Response(status=404, text="Cover art not found")
        img_bytes, content_type = result
        return aiohttp.web.Response(
            body=img_bytes,
            content_type=content_type,
            headers={"Cache-Control": "public, max-age=3600"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.Response(status=500, text="Failed to fetch cover art")


async def handle_plex_crate(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        base_url = _get_public_base_url(request)
        data = await plex_monitor.get_crate_data(base_url=base_url)
        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "public, max-age=30"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch Plex crate data"},
            status=500,
        )


async def _handle_plex_detail(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
    fetch_attr: str,
    not_found_msg: str,
    error_msg: str,
) -> aiohttp.web.Response:
    try:
        item_id = _get_query_param(request, "id", "")
        if not item_id:
            return aiohttp.web.json_response(
                {"error": "Missing 'id' query parameter."}, status=400
            )

        base_url = _get_public_base_url(request)
        fetcher = getattr(plex_monitor, fetch_attr)
        data = await fetcher(item_id, base_url=base_url)
        if not data:
            return aiohttp.web.json_response({"error": not_found_msg}, status=404)

        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=1800"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response({"error": error_msg}, status=500)


async def handle_plex_album(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    return await _handle_plex_detail(
        request,
        plex_monitor=plex_monitor,
        fetch_attr="get_album_details",
        not_found_msg="Album not found.",
        error_msg="Failed to fetch album details",
    )


async def handle_plex_artist(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    return await _handle_plex_detail(
        request,
        plex_monitor=plex_monitor,
        fetch_attr="get_artist_details",
        not_found_msg="Artist not found.",
        error_msg="Failed to fetch artist details",
    )


async def handle_plex_get_suggestions(
    request: aiohttp.web.Request,
    *,
    plex_monitor: Any,
) -> aiohttp.web.Response:
    try:
        suggestions = await plex_monitor.get_music_suggestions()
        return aiohttp.web.json_response({"suggestions": suggestions})
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to fetch music suggestions"},
            status=500,
        )


async def _notify_owner_music_suggestion(bot: Any, entry: dict) -> None:
    raw_owner_id = os.getenv("OWNER_ID", "").strip()
    owner_id = int(raw_owner_id) if raw_owner_id.isdigit() else getattr(bot, "owner_id", None)
    if not owner_id:
        return

    try:
        owner = await bot.fetch_user(int(owner_id))
        if not owner:
            return
        kind_label = "Album" if entry["kind"] == "album" else "Song"
        embed = discord.Embed(
            title=f"🎵 New {kind_label} Recommendation!",
            description=f"**{entry['title']}** — *{entry['artist']}*",
            color=discord.Color.amber(),
        )
        embed.add_field(
            name="Suggested By",
            value=entry.get("submitter") or "Anonymous",
            inline=True,
        )
        embed.add_field(
            name="Type",
            value=kind_label,
            inline=True,
        )
        if entry.get("message"):
            embed.add_field(
                name="Why?",
                value=entry["message"][:1024],
                inline=False,
            )
        link_parts = []
        if entry.get("url"):
            link_parts.append(f"🔗 [Submitted Link]({entry['url']})")
        if entry.get("youtube_url"):
            link_parts.append(f"▶️ [Listen on YouTube]({entry['youtube_url']})")
        if entry.get("qobuz_url"):
            link_parts.append(f"💿 [Buy on Qobuz]({entry['qobuz_url']})")
        if link_parts:
            embed.add_field(
                name="Links",
                value=" • ".join(link_parts),
                inline=False,
            )
        if entry.get("cover_url"):
            embed.set_thumbnail(url=entry["cover_url"])
        await owner.send(embed=embed)
    except Exception:
        pass


async def handle_plex_suggest(
    request: aiohttp.web.Request,
    *,
    bot: Any,
    plex_monitor: Any,
    rate_limiter: RateLimiter,
) -> aiohttp.web.Response:
    if not rate_limiter.check(request, limit=15, window=300):
        return aiohttp.web.json_response(
            {"error": "Rate limit exceeded. Please try again later."},
            status=429,
        )

    try:
        data = await request.json()
    except Exception:
        return aiohttp.web.json_response({"error": "Invalid JSON body."}, status=400)

    try:
        validated = plex_monitor.validate_music_suggestion_payload(data)
    except ValueError as ve:
        return aiohttp.web.json_response({"error": str(ve)}, status=400)

    try:
        entry = await plex_monitor.add_music_suggestion(
            title=validated["title"],
            artist=validated["artist"],
            kind=validated["kind"],
            url=validated["url"],
            reason=validated["reason"],
            submitter=validated["submitter"],
            suggested_from="Web Form",
        )

        await _notify_owner_music_suggestion(bot, entry)

        display_name = f"{entry['title']} — {entry['artist']}"
        return aiohttp.web.json_response(
            {
                "success": True,
                "display_name": display_name,
                "suggestion": entry,
            }
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to save music suggestion. Please try again later."},
            status=500,
        )


def _serve_template(filename: str, not_found_text: str) -> aiohttp.web.StreamResponse:
    template_path = os.path.join(_TEMPLATES_DIR, filename)
    if os.path.exists(template_path):
        return aiohttp.web.FileResponse(template_path)
    return aiohttp.web.Response(text=not_found_text, status=404)


async def handle_serve_index(request: aiohttp.web.Request) -> aiohttp.web.StreamResponse:
    return _serve_template("index.html", "Index page not found")


async def handle_serve_suggestions(request: aiohttp.web.Request) -> aiohttp.web.StreamResponse:
    return _serve_template("suggestions.html", "Suggestions page not found")
