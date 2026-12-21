"""AI tool handlers for Plex status, watch history, and video library queries."""

from tools.plex.common import (
    _format_timestamp,
    _format_video_label,
    _format_video_watch_status,
    _maybe_await,
    _monitor_session,
    format_duration_mmss,
)

async def handle_get_plex_status(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_status AI tool."""
    raw = args or {}
    include_history = bool(raw.get("include_history", False))
    media_type = str(raw.get("media_type", "all") or "all").strip().lower()
    if media_type not in ("all", "music", "video"):
        media_type = "all"

    status: dict | None = None
    crate: dict | None = None
    video_status: dict | None = None
    watch_history: dict | None = None

    async with _monitor_session(bot) as monitor:
        if media_type in ("all", "music"):
            status = await monitor.get_now_playing()
            if include_history and status.get("configured"):
                crate = await monitor.get_crate_data()
        if media_type in ("all", "video"):
            vs_res = await _maybe_await(getattr(monitor, "get_now_watching", None))
            video_status = vs_res if isinstance(vs_res, dict) else None
            if include_history and video_status and video_status.get("configured"):
                wh_res = await _maybe_await(getattr(monitor, "get_watch_history", None), limit=5)
                watch_history = wh_res if isinstance(wh_res, dict) else None

    unconfigured_msg = (
        "Plex monitoring is not configured yet (PLEX_URL and/or PLEX_TOKEN "
        "are missing from the environment)."
    )

    if media_type == "video":
        if not video_status or not video_status.get("configured"):
            return unconfigured_msg
    elif media_type == "music":
        if not status or not status.get("configured"):
            return unconfigured_msg
    else:
        music_ok = bool(status and status.get("configured"))
        video_ok = bool(video_status and video_status.get("configured"))
        if not music_ok and not video_ok:
            return unconfigured_msg

    lines: list[str] = []

    if status and status.get("configured"):
        state = status.get("state", "stopped")
        is_playing = bool(status.get("is_playing"))
        track = status.get("track")

        if not track:
            lines.append("Plex is configured and reachable, but nothing is currently playing and no recent track was found.")
        else:
            title = track.get("title") or "Untitled Track"
            artist = track.get("artist") or "Unknown Artist"
            album = track.get("album") or ""
            year = track.get("year")
            player = track.get("player") or "Plex"
            audio_quality = track.get("audio_quality") or ""
            progress_ms = int(track.get("progress_ms") or 0)
            duration_ms = int(track.get("duration_ms") or 0)
            pct = float(track.get("progress_percent") or 0.0)

            album_str = f" — Album: {album}" + (f" ({year})" if year else "") if album else ""
            quality_str = f" [{audio_quality}]" if audio_quality else ""
            prog_str = (
                f"{format_duration_mmss(progress_ms)} / {format_duration_mmss(duration_ms)} ({pct:.1f}%)"
                if duration_ms > 0
                else "Unknown duration"
            )

            if is_playing or state == "paused":
                state_label = "Playing" if state == "playing" else state.capitalize()
                lines.append(f"Plex Status: {state_label} on {player}{quality_str}")
                lines.append(f"Track: \"{title}\" by {artist}{album_str}")
                lines.append(f"Progress: {prog_str}")
                if track.get("file_path"):
                    lines.append(f"File: `{track['file_path']}`")
            else:
                lines.append("Plex Status: Idle (nothing actively streaming right now)")
                lines.append(f"Last Played Track: \"{title}\" by {artist}{album_str}{quality_str}")
                if track.get("file_path"):
                    lines.append(f"File: `{track['file_path']}`")

        if crate:
            top_albums = crate.get("top_albums") or []
            recent_tracks = crate.get("recent_tracks") or []
            if top_albums:
                top_summary = ", ".join(
                    f"\"{a.get('title')}\" by {a.get('artist')} ({a.get('view_count', 0)} plays)"
                    for a in top_albums[:5]
                )
                lines.append(f"Top Rotation: {top_summary}")
            if recent_tracks:
                recent_summary = ", ".join(
                    f"\"{t.get('title')}\" by {t.get('artist')}"
                    for t in recent_tracks[:5]
                )
                lines.append(f"Recently Played: {recent_summary}")

    if video_status and video_status.get("configured"):
        v_state = video_status.get("state", "stopped")
        v_is_playing = bool(video_status.get("is_playing"))
        v_active = v_is_playing or v_state in ("paused", "buffering")
        v_item = video_status.get("item")
        on_deck = (watch_history or {}).get("on_deck") or []
        recently_watched = (watch_history or {}).get("recently_watched") or []

        should_show_video = (
            media_type == "video"
            or v_active
            or bool(v_item)
            or (include_history and bool(on_deck or recently_watched))
        )
        if should_show_video:
            if lines:
                lines.append("")
            if not v_item:
                if media_type == "video":
                    lines.append("Plex is configured and reachable, but nothing is currently being watched and no recent video was found.")
            else:
                v_label = _format_video_label(v_item)
                v_player = v_item.get("player") or "Plex"
                v_quality = f" [{v_item['video_quality']}]" if v_item.get("video_quality") else ""
                v_prog_ms = int(v_item.get("progress_ms") or 0)
                v_dur_ms = int(v_item.get("duration_ms") or 0)
                v_pct = float(v_item.get("progress_percent") or 0.0)
                v_prog_str = (
                    f"{format_duration_mmss(v_prog_ms)} / {format_duration_mmss(v_dur_ms)} ({v_pct:.1f}%)"
                    if v_dur_ms > 0
                    else "Unknown duration"
                )
                if v_active:
                    v_state_label = "Playing" if v_state == "playing" else v_state.capitalize()
                    lines.append(f"Plex Video Status: {v_state_label} on {v_player}{v_quality}")
                    lines.append(f"Watching: {v_label}")
                    lines.append(f"Progress: {v_prog_str}")
                    if v_item.get("file_path"):
                        lines.append(f"File: `{v_item['file_path']}`")
                else:
                    last_ts = _format_timestamp(v_item.get("last_watched_at"))
                    ts_str = f" (last watched {last_ts})" if last_ts else ""
                    if media_type == "video":
                        lines.append("Plex Video Status: Idle (nothing actively watching right now)")
                    lines.append(f"Last Watched: {v_label}{v_quality}{ts_str}")
                    if v_item.get("file_path"):
                        lines.append(f"File: `{v_item['file_path']}`")

            if watch_history:
                if on_deck:
                    od_parts = []
                    for item in on_deck[:5]:
                        lbl = _format_video_label(item)
                        pct = float(item.get("progress_percent") or 0.0)
                        if pct > 0:
                            od_parts.append(f"{lbl} ({pct:.0f}%)")
                        else:
                            od_parts.append(lbl)
                    lines.append(f"On Deck / Continue Watching: {', '.join(od_parts)}")
                if recently_watched:
                    rw_parts = [_format_video_label(item) for item in recently_watched[:5]]
                    lines.append(f"Recently Watched: {', '.join(rw_parts)}")

    return "\n".join(lines)


async def handle_get_plex_watch_history(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_watch_history AI tool."""
    raw = args or {}
    media_type = str(raw.get("media_type", "all") or "all").strip().lower()
    if media_type not in ("all", "movie", "show", "episode"):
        media_type = "all"
    try:
        limit = max(1, min(int(raw.get("limit") or 15), 50))
    except (ValueError, TypeError):
        limit = 15
    include_on_deck = True if raw.get("include_on_deck") is None else bool(raw.get("include_on_deck"))

    async with _monitor_session(bot) as monitor:
        watching_res = await _maybe_await(getattr(monitor, "get_now_watching", None))
        history_res = await _maybe_await(
            getattr(monitor, "get_watch_history", None),
            media_type=media_type,
            limit=limit,
            include_on_deck=include_on_deck,
        )

    watching = watching_res if isinstance(watching_res, dict) else {}
    history = history_res if isinstance(history_res, dict) else {}
    if not history.get("configured"):
        return (
            "Plex monitoring is not configured yet (PLEX_URL and/or PLEX_TOKEN "
            "are missing from the environment)."
        )

    lines: list[str] = []

    v_state = watching.get("state", "stopped")
    v_item = watching.get("item")
    if v_item and (bool(watching.get("is_playing")) or v_state in ("paused", "buffering")):
        v_label = _format_video_label(v_item)
        v_player = v_item.get("player") or "Plex"
        v_quality = f" [{v_item['video_quality']}]" if v_item.get("video_quality") else ""
        v_prog_ms = int(v_item.get("progress_ms") or 0)
        v_dur_ms = int(v_item.get("duration_ms") or 0)
        v_pct = float(v_item.get("progress_percent") or 0.0)
        prog_str = (
            f" — {format_duration_mmss(v_prog_ms)} / {format_duration_mmss(v_dur_ms)} ({v_pct:.1f}%)"
            if v_dur_ms > 0
            else ""
        )
        state_label = "Playing" if v_state == "playing" else v_state.capitalize()
        lines.append(f"**Now Watching ({state_label} on {v_player}):** {v_label}{v_quality}{prog_str}")

    on_deck = history.get("on_deck") or []
    if include_on_deck and on_deck:
        lines.append("\n**On Deck / Continue Watching:**")
        for item in on_deck:
            k = item.get("rating_key") or "N/A"
            m_label = str(item.get("media_type") or "video").capitalize()
            lbl = _format_video_label(item)
            pct = float(item.get("progress_percent") or 0.0)
            prog_ms = int(item.get("progress_ms") or 0)
            dur_ms = int(item.get("duration_ms") or 0)
            if pct > 0 and dur_ms > 0:
                status_info = f" • {format_duration_mmss(prog_ms)}/{format_duration_mmss(dur_ms)} ({pct:.1f}%)"
            elif pct > 0:
                status_info = f" • {pct:.1f}%"
            else:
                status_info = " • Up next"
            quality = f" [{item['video_quality']}]" if item.get("video_quality") else ""
            lines.append(f"- [{m_label} #{k}] {lbl}{quality}{status_info}")

    if media_type == "movie":
        recent = history.get("recent_movies") or history.get("recently_watched") or []
    elif media_type == "show":
        recent = history.get("recent_shows") or history.get("recently_watched") or []
    elif media_type == "episode":
        recent = history.get("recent_episodes") or history.get("recently_watched") or []
    else:
        recent = history.get("recently_watched") or []

    if recent:
        lines.append(f"\n**Recently Watched ({len(recent)}):**")
        for item in recent:
            k = item.get("rating_key") or "N/A"
            m_label = str(item.get("media_type") or "video").capitalize()
            lbl = _format_video_label(item)
            quality = f" [{item['video_quality']}]" if item.get("video_quality") else ""
            plays = int(item.get("view_count") or 0)
            plays_str = f" • {plays} play{'s' if plays != 1 else ''}" if plays > 0 else ""
            ts = _format_timestamp(item.get("last_watched_at"))
            ts_str = f" • {ts}" if ts else ""
            lines.append(f"- [{m_label} #{k}] {lbl}{quality}{plays_str}{ts_str}")
    elif not lines:
        return "No watch history or On Deck items found on Plex."

    return "\n".join(lines).lstrip()


async def handle_search_plex_video(bot, args: dict, user_id: str) -> str:
    """Handler for the search_plex_video AI tool."""
    raw = args or {}
    query = str(raw.get("query", "")).strip()
    media_type = str(raw.get("media_type", "all") or "all").strip().lower()
    if media_type not in ("all", "movie", "show", "season", "episode"):
        media_type = "all"
    try:
        limit = max(1, min(int(raw.get("limit") or 10), 25))
    except (ValueError, TypeError):
        limit = 10

    if not query:
        return "Error: 'query' parameter is required for searching Plex movies and TV shows."

    async with _monitor_session(bot) as monitor:
        results_raw = await _maybe_await(
            getattr(monitor, "search_video_library", None),
            query=query,
            media_type=media_type,
            limit=limit,
        )

    results = results_raw if isinstance(results_raw, list) else []
    if not results:
        return f"No results found in Plex movie/TV library for '{query}'."

    lines = [f"Found {len(results)} Plex video result(s) for '{query}':"]
    for item in results:
        m_type = str(item.get("media_type") or "video").strip().lower()
        tag = m_type.capitalize()
        k = item.get("rating_key") or "N/A"
        lbl = _format_video_label(item)
        watch_str = _format_video_watch_status(item)
        quality = f" [{item['video_quality']}]" if item.get("video_quality") else ""
        file_str = f" • `{item['file_path']}`" if item.get("file_path") else ""
        lines.append(f"- [{tag} #{k}] {lbl}{quality} • {watch_str}{file_str}")
    return "\n".join(lines)


async def handle_get_plex_video_details(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_video_details AI tool."""
    raw = args or {}
    query_or_id = str(raw.get("query_or_id", "")).strip()
    media_type = str(raw.get("media_type", "all") or "all").strip().lower()
    if media_type not in ("all", "movie", "show", "season", "episode"):
        media_type = "all"

    if not query_or_id:
        return "Error: 'query_or_id' parameter is required."

    async with _monitor_session(bot) as monitor:
        details_raw = await _maybe_await(
            getattr(monitor, "get_video_details", None),
            rating_key=query_or_id,
            media_type=media_type,
        )

    if not isinstance(details_raw, dict) or not details_raw:
        return f"Movie, show, season, or episode not found in Plex for '{query_or_id}'."

    item = details_raw
    m_type = str(item.get("media_type") or "video").strip().lower()
    lbl = _format_video_label(item)
    quality = f" [{item['video_quality']}]" if item.get("video_quality") else ""
    lines = [f"**{lbl}**{quality}"]

    meta_bits = [f"Type: {m_type.capitalize()}", f"Key: #{item.get('rating_key') or 'N/A'}"]
    if item.get("content_rating"):
        meta_bits.append(f"Rated: {item['content_rating']}")
    if item.get("duration_ms"):
        meta_bits.append(f"Runtime: {format_duration_mmss(item['duration_ms'])}")
    lines.append(" • ".join(meta_bits))

    if item.get("originally_available_at"):
        lines.append(f"Release Date: {item['originally_available_at']}")
    if item.get("studio"):
        lines.append(f"Studio: {item['studio']}")
    if item.get("library_section"):
        lines.append(f"Library: {item['library_section']}")

    ratings = []
    if item.get("rating") is not None:
        ratings.append(f"Critic/Plex: {item['rating']}")
    if item.get("audience_rating") is not None:
        ratings.append(f"Audience: {item['audience_rating']}")
    if item.get("user_rating") is not None:
        ratings.append(f"User: {item['user_rating']:g}/5 stars")
    if ratings:
        lines.append(f"Ratings: {' | '.join(ratings)}")

    watch_parts = [_format_video_watch_status(item)]
    last_ts = _format_timestamp(item.get("last_watched_at"))
    if last_ts:
        watch_parts.append(f"Last Watched: {last_ts}")
    lines.append(f"Status: {' • '.join(watch_parts)}")

    if item.get("genres"):
        lines.append(f"Genres: {', '.join(item['genres'])}")
    if item.get("directors"):
        lines.append(f"Directors: {', '.join(item['directors'])}")
    if item.get("writers"):
        lines.append(f"Writers: {', '.join(item['writers'])}")
    if item.get("cast"):
        lines.append(f"Cast: {', '.join(item['cast'][:10])}")
    if item.get("file_path"):
        lines.append(f"File: `{item['file_path']}`")
    if item.get("tagline"):
        lines.append(f"Tagline: *{item['tagline']}*")
    if item.get("summary"):
        lines.append(f"Summary: {item['summary']}")

    seasons = item.get("seasons") or []
    if seasons:
        lines.append(f"\nSeasons ({len(seasons)}):")
        for s in seasons:
            s_title = s.get("title") or (f"Season {s['season_number']}" if s.get("season_number") is not None else "Season")
            ep_cnt = int(s.get("episode_count") or 0)
            w_cnt = int(s.get("watched_episode_count") or 0)
            s_status = "Watched" if s.get("watched") else f"{w_cnt}/{ep_cnt} eps watched"
            lines.append(f"- [Season #{s.get('rating_key') or 'N/A'}] **{s_title}** • {s_status}")

    episodes = item.get("episodes") or []
    if episodes:
        lines.append(f"\nEpisodes ({len(episodes)}):")
        for ep in episodes:
            code = ep.get("episode_code") or f"E{int(ep.get('episode_number') or 0):02d}"
            dur = format_duration_mmss(ep.get("duration_ms") or 0)
            w_flag = "Watched" if ep.get("watched") else "Unwatched"
            plays = int(ep.get("view_count") or 0)
            if plays > 1:
                w_flag = f"Watched ({plays}x)"
            ts = _format_timestamp(ep.get("last_watched_at"))
            ts_str = f" • {ts}" if ts else ""
            lines.append(f"- [Episode #{ep.get('rating_key') or 'N/A'}] {code} — \"{ep.get('title') or 'Untitled'}\" ({dur}) • {w_flag}{ts_str}")

    return "\n".join(lines)


async def handle_get_plex_video_library_stats(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_video_library_stats AI tool."""
    raw = args or {}
    include_recent = True if raw.get("include_recent") is None else bool(raw.get("include_recent"))

    async with _monitor_session(bot) as monitor:
        stats_raw = await _maybe_await(getattr(monitor, "get_video_library_stats", None))

    stats = stats_raw if isinstance(stats_raw, dict) else {}
    if not stats.get("configured"):
        return "Plex monitoring is not configured."

    movie_libs = stats.get("movie_libraries") or []
    tv_libs = stats.get("tv_libraries") or []
    lines = ["**Plex Movie & TV Library Overview**"]
    if movie_libs:
        lines.append(f"- Movie Libraries: {', '.join(str(x) for x in movie_libs)}")
    if tv_libs:
        lines.append(f"- TV Libraries: {', '.join(str(x) for x in tv_libs)}")
    lines.append(
        f"- Movies: {stats.get('total_movies', 0)} total ({stats.get('watched_movies', 0)} watched)"
    )
    lines.append(
        f"- TV Shows: {stats.get('total_shows', 0)} total • Episodes: {stats.get('total_episodes', 0)} total ({stats.get('watched_episodes', 0)} watched)"
    )
    if stats.get("locations"):
        lines.append(f"- Storage Locations: {', '.join(f'`{loc}`' for loc in stats['locations'])}")

    top_genres = stats.get("top_genres") or []
    if top_genres:
        lines.append(f"- Top Genres: {', '.join(top_genres[:8])}")

    most_movies = stats.get("most_watched_movies") or []
    if most_movies:
        m_str = ", ".join(
            f"{_format_video_label(m)} ({m.get('view_count', 0)} plays)"
            for m in most_movies[:5]
        )
        lines.append(f"- Most Watched Movies: {m_str}")

    most_shows = stats.get("most_watched_shows") or []
    if most_shows:
        s_str = ", ".join(
            f"{_format_video_label(s)} ({s.get('view_count', 0)} plays)"
            for s in most_shows[:5]
        )
        lines.append(f"- Most Watched Shows: {s_str}")

    if include_recent:
        rec_movies = stats.get("recently_added_movies") or []
        if rec_movies:
            lines.append("\nRecently Added Movies:")
            for m in rec_movies[:5]:
                lines.append(f"- {_format_video_label(m)} [#{m.get('rating_key') or 'N/A'}]")
        rec_shows = stats.get("recently_added_shows") or []
        if rec_shows:
            lines.append("\nRecently Added Shows:")
            for s in rec_shows[:5]:
                lines.append(f"- {_format_video_label(s)} [#{s.get('rating_key') or 'N/A'}]")
        rec_eps = stats.get("recently_added_episodes") or []
        if rec_eps:
            lines.append("\nRecently Added Episodes:")
            for ep in rec_eps[:5]:
                lines.append(f"- {_format_video_label(ep)} [#{ep.get('rating_key') or 'N/A'}]")

    return "\n".join(lines)
