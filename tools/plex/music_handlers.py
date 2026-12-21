"""AI tool handlers for Plex music search, details, stats, browsing, rating, and sonic analysis."""

from tools.plex.common import (
    _format_video_label,
    _is_authorized_plex_admin,
    _maybe_await,
    _monitor_session,
    format_duration_mmss,
)
from utils.plex.client import normalize_plex_key

async def handle_search_plex_music(bot, args: dict, user_id: str) -> str:
    """Handler for the search_plex_music AI tool."""
    raw = args or {}
    query = str(raw.get("query", "")).strip()
    media_type = str(raw.get("media_type", "all") or "all").strip().lower()
    try:
        limit = int(raw.get("limit") or 10)
    except (ValueError, TypeError):
        limit = 10

    if not query:
        return "Error: 'query' parameter is required for searching Plex music."

    async with _monitor_session(bot) as monitor:
        results = await monitor.search_library(query=query, media_type=media_type, limit=limit)

    if not results:
        return f"No results found in Plex music library for '{query}'."

    lines = [f"Found {len(results)} Plex music result(s) for '{query}':"]
    for item in results:
        m_type = item.get("media_type", "item")
        k = item.get("rating_key") or "N/A"
        if m_type == "track":
            title = item.get("title") or "Untitled Track"
            artist = item.get("artist") or "Unknown Artist"
            album = item.get("album") or ""
            dur = format_duration_mmss(item.get("duration_ms") or 0)
            quality = f" [{item['audio_quality']}]" if item.get("audio_quality") else ""
            plays = item.get("view_count", 0)
            alb_str = f" — *{album}*" if album else ""
            file_str = f" • `{item['file_path']}`" if item.get("file_path") else ""
            lines.append(f"- [Track #{k}] **{title}** by {artist}{alb_str} ({dur}){quality} • {plays} plays{file_str}")
        elif m_type == "album":
            title = item.get("title") or "Untitled Album"
            artist = item.get("artist") or "Unknown Artist"
            year = f" ({item['year']})" if item.get("year") else ""
            plays = item.get("view_count", 0)
            folder_str = f" • `{item['folder_path']}`" if item.get("folder_path") else ""
            lines.append(f"- [Album #{k}] **{title}** by {artist}{year} • {plays} plays{folder_str}")
        elif m_type == "artist":
            title = item.get("title") or "Unknown Artist"
            genres = f" ({', '.join(item['genres'][:3])})" if item.get("genres") else ""
            lines.append(f"- [Artist #{k}] **{title}**{genres}")
    return "\n".join(lines)


async def handle_get_plex_album_details(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_album_details AI tool."""
    raw = args or {}
    query_or_id = str(raw.get("query_or_id", "")).strip()
    if not query_or_id:
        return "Error: 'query_or_id' parameter is required."

    async with _monitor_session(bot) as monitor:
        album = await monitor.get_album_details(query_or_id)

    if not album:
        return f"Album not found in Plex for '{query_or_id}'."

    title = album.get("title") or "Untitled Album"
    artist = album.get("artist") or "Unknown Artist"
    year = f" ({album['year']})" if album.get("year") else ""
    quality = f" [{album['audio_quality']}]" if album.get("audio_quality") else ""
    plays = album.get("view_count", 0)
    total_dur = format_duration_mmss(album.get("total_duration_ms") or 0)
    tracks = album.get("tracks") or []

    lines = [
        f"**{title}** by {artist}{year}{quality}",
        f"Key: #{album.get('rating_key')} • Total Tracks: {len(tracks)} ({total_dur}) • Plays: {plays}",
    ]
    if album.get("folder_path"):
        lines.append(f"Folder: `{album['folder_path']}`")
    if album.get("studio"):
        lines.append(f"Studio: {album['studio']}")
    if album.get("genres"):
        lines.append(f"Genres: {', '.join(album['genres'])}")
    if album.get("summary"):
        lines.append(f"Summary: {album['summary'][:300]}...")

    external = []
    if album.get("youtube_music_url"):
        external.append(f"YouTube Music: {album['youtube_music_url']}")
    if album.get("qobuz_url"):
        external.append(f"Qobuz: {album['qobuz_url']}")
    if external:
        lines.append(f"Streaming Links: {' | '.join(external)}")

    lines.append("\nTracklist:")
    for t in tracks:
        dur = format_duration_mmss(t.get("duration_ms") or 0)
        t_quality = f" [{t['audio_quality']}]" if t.get("audio_quality") else ""
        t_plays = f" • {t['view_count']} plays" if t.get("view_count") else ""
        fn = f" • `{t['file_name']}`" if t.get("file_name") else ""
        lines.append(f"{t.get('index', 0)}. \"{t.get('title')}\" ({dur}){t_quality}{t_plays} [#{t.get('rating_key')}]{fn}")

    return "\n".join(lines)


async def handle_get_plex_artist_details(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_artist_details AI tool."""
    raw = args or {}
    query_or_id = str(raw.get("query_or_id", "")).strip()
    if not query_or_id:
        return "Error: 'query_or_id' parameter is required."

    async with _monitor_session(bot) as monitor:
        artist = await monitor.get_artist_details(query_or_id)

    if not artist:
        return f"Artist not found in Plex for '{query_or_id}'."

    name = artist.get("name") or "Unknown Artist"
    lines = [f"**{name}** (Plex Key: #{artist.get('rating_key')})"]
    if artist.get("genres"):
        lines.append(f"Genres: {', '.join(artist['genres'])}")
    if artist.get("countries"):
        lines.append(f"Origin: {', '.join(artist['countries'])}")

    folder_paths = artist.get("folder_paths") or []
    if folder_paths:
        lines.append(f"Storage Folders: {', '.join(f'`{fp}`' for fp in folder_paths[:3])}")

    total_albums = artist.get("total_albums", 0)
    total_tracks = artist.get("total_tracks", 0)
    total_plays = artist.get("total_plays", 0)
    lines.append(f"Library Stats: {total_albums} albums, {total_tracks} tracks, {total_plays} total plays")

    if artist.get("summary"):
        lines.append(f"Bio: {artist['summary'][:400]}...")

    external = []
    if artist.get("youtube_music_url"):
        external.append(f"YouTube Music: {artist['youtube_music_url']}")
    if artist.get("qobuz_url"):
        external.append(f"Qobuz: {artist['qobuz_url']}")
    if external:
        lines.append(f"Artist Links: {' | '.join(external)}")

    top_tracks = artist.get("top_tracks") or []
    if top_tracks:
        lines.append("\nTop Tracks in Library:")
        for t in top_tracks[:5]:
            dur = format_duration_mmss(t.get("duration_ms") or 0)
            lines.append(f"- \"{t.get('title')}\" from *{t.get('album')}* ({dur}) • {t.get('view_count', 0)} plays [#{t.get('rating_key')}]")

    albums = artist.get("albums") or []
    if albums:
        lines.append("\nAlbums in Library:")
        for a in albums:
            year = f" ({a['year']})" if a.get("year") else ""
            lines.append(f"- *{a.get('title')}*{year} • {a.get('track_count', 0)} tracks, {a.get('view_count', 0)} plays [#{a.get('rating_key')}]")

    return "\n".join(lines)


async def handle_get_plex_library_stats(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_library_stats AI tool."""
    raw = args or {}
    include_recent = raw.get("include_recent", True)

    async with _monitor_session(bot) as monitor:
        stats = await monitor.get_library_stats()

    if not stats.get("configured"):
        return "Plex monitoring is not configured."

    lib_name = stats.get("library_name")
    header = f"**Plex Music Library Overview ({lib_name})**" if lib_name else "**Plex Music Library Overview**"
    lines = [
        header,
        f"- Total Artists: {stats.get('total_artists', 0)}",
        f"- Total Albums: {stats.get('total_albums', 0)}",
        f"- Total Tracks: {stats.get('total_tracks', 0)}",
    ]
    if stats.get("locations"):
        lines.append(f"- Storage Locations: {', '.join(f'`{loc}`' for loc in stats['locations'])}")

    top_artists = stats.get("top_artists") or []
    if top_artists:
        top_str = ", ".join(f"{a['name']} ({a['view_count']} plays)" for a in top_artists[:5])
        lines.append(f"- Top Played Artists: {top_str}")

    top_genres = stats.get("top_genres") or []
    if top_genres:
        lines.append(f"- Top Genres: {', '.join(top_genres[:6])}")

    if include_recent:
        recent = stats.get("recently_added_albums") or []
        if recent:
            lines.append("\nRecently Added Albums:")
            for a in recent[:5]:
                year = f" ({a['year']})" if a.get("year") else ""
                lines.append(f"- *{a.get('title')}* by {a.get('artist')}{year} [#{a.get('rating_key')}]")

    return "\n".join(lines)


async def handle_browse_plex_directory(bot, args: dict, user_id: str) -> str:
    """Handler for the browse_plex_directory AI tool."""
    raw = args or {}
    folder_key = str(raw.get("folder_key") or "").strip() or None
    path_or_query = str(raw.get("path_or_query") or "").strip()
    try:
        limit = max(1, min(int(raw.get("limit") or 30), 60))
    except (ValueError, TypeError):
        limit = 30

    async with _monitor_session(bot) as monitor:
        # If user gave path_or_query and no folder_key, check if it's an album or artist
        if path_or_query and not folder_key:
            # Check if path_or_query is numeric (could be a folder key)
            if path_or_query.isdigit():
                folder_key = path_or_query
            else:
                album = await monitor.get_album_details(path_or_query)
                if album and album.get("folder_path"):
                    lines = [
                        f"📁 **Album Directory: {album.get('title')}** by {album.get('artist')}",
                        f"Path: `{album.get('folder_path')}`",
                        f"Tracks ({len(album.get('tracks', []))}):",
                    ]
                    for t in (album.get("tracks") or [])[:limit]:
                        dur = format_duration_mmss(t.get("duration_ms") or 0)
                        quality = f" [{t['audio_quality']}]" if t.get("audio_quality") else ""
                        fn = t.get("file_name") or t.get("title")
                        lines.append(f"- `{fn}` ({dur}){quality}")
                    return "\n".join(lines)

        result = await monitor.browse_folders(folder_key=folder_key, limit=limit)

    if not result.get("configured"):
        return "Plex is not configured yet (PLEX_URL and/or PLEX_TOKEN are missing from the environment)."

    if result.get("error"):
        return f"Error browsing Plex directory: {result['error']}"

    lines: list[str] = []
    locations = result.get("locations") or []
    if locations:
        loc_str = ", ".join(f"`{loc}`" for loc in locations)
        lines.append(f"Root Storage Locations: {loc_str}")

    curr_title = result.get("title2") or result.get("title1") or "Music Root"
    key_info = f" [Folder Key: #{folder_key}]" if folder_key else " [Root]"
    lines.append(f"Current Directory: **{curr_title}**{key_info}")

    dirs = result.get("directories") or []
    files = result.get("files") or []

    # Apply search filter if provided
    if path_or_query and not (path_or_query.isdigit() and path_or_query == folder_key):
        q_low = path_or_query.lower()
        dirs = [d for d in dirs if q_low in str(d.get("title", "")).lower()]
        files = [
            f for f in files
            if q_low in str(f.get("file_name", "")).lower()
            or q_low in str(f.get("title", "")).lower()
            or q_low in str(f.get("file_path", "")).lower()
        ]

    if not dirs and not files:
        if path_or_query:
            return f"No folders or files matching '{path_or_query}' found in {curr_title}."
        return f"Directory **{curr_title}** is empty (no subfolders or audio files found)."

    if dirs:
        lines.append(f"\nSubdirectories ({len(dirs)}):")
        for d in dirs[:limit]:
            lines.append(f"- 📁 **{d['title']}** (key: `{d['key']}`)")

    if files:
        lines.append(f"\nAudio Files ({len(files)}):")
        for f in files[:limit]:
            dur = format_duration_mmss(f.get("duration_ms") or 0)
            quality = f" [{f['audio_quality']}]" if f.get("audio_quality") else ""
            fn = f.get("file_name") or f.get("title") or "Unknown file"
            fp = f" (`{f['file_path']}`)" if f.get("file_path") else ""
            lines.append(f"- 🎵 {fn} ({dur}){quality}{fp}")

    if dirs:
        lines.append("\n*Tip: To browse into a subfolder, use `browse_plex_directory` with `folder_key='<key>'`.*")

    return "\n".join(lines)


async def handle_rate_plex_music(bot, args: dict, user_id: str) -> str:
    """Handler for the rate_plex_music AI tool."""
    if not await _is_authorized_plex_admin(bot, user_id):
        return "Permission Denied: Only the bot owner or authorized users can rate Plex media."

    raw = args or {}
    try:
        rating = float(raw.get("rating", 0.0))
    except (ValueError, TypeError):
        return "Error: 'rating' must be a numeric value (e.g. 5 for 5 stars, 0 to clear)."

    query_or_id = normalize_plex_key(raw.get("query_or_id", ""))

    async with _monitor_session(bot) as monitor:
        target_key = query_or_id
        target_name = ""

        if not target_key:
            # Rate currently playing track (or actively playing/paused video if no music is active)
            now = await monitor.get_now_playing()
            track = now.get("track") if isinstance(now, dict) else None
            music_active = (
                bool(now.get("is_playing")) or now.get("state") == "paused"
                if isinstance(now, dict)
                else False
            )

            video_item = None
            video_active = False
            if not music_active:
                vid_res = await _maybe_await(getattr(monitor, "get_now_watching", None))
                if isinstance(vid_res, dict):
                    video_item = vid_res.get("item")
                    video_active = bool(vid_res.get("is_playing")) or vid_res.get("state") in ("paused", "buffering")

            if video_item and video_item.get("rating_key") and (video_active or not (track and track.get("rating_key"))):
                target_key = str(video_item["rating_key"])
                target_name = _format_video_label(video_item)
            elif track and track.get("rating_key"):
                target_key = str(track["rating_key"])
                target_name = f"\"{track.get('title')}\" by {track.get('artist')}"
            else:
                return "Nothing is currently playing on Plex to rate. Please provide a title or ratingKey."

        elif not target_key.isdigit():
            # Search music library first, then fall back to video library
            results = await monitor.search_library(target_key, limit=1)
            if results and results[0].get("rating_key"):
                target_key = str(results[0]["rating_key"])
                target_name = f"\"{results[0].get('title')}\""
            else:
                v_results = await _maybe_await(
                    getattr(monitor, "search_video_library", None),
                    target_key,
                    limit=1,
                )
                if isinstance(v_results, list) and v_results and v_results[0].get("rating_key"):
                    target_key = str(v_results[0]["rating_key"])
                    target_name = _format_video_label(v_results[0])
                else:
                    return f"Could not find any music or video in Plex matching '{target_key}' to rate."

        ok = await monitor.rate_item(target_key, rating)
        if not ok:
            return f"Failed to set rating for Plex item [#{target_key}]."

        display_name = f" ({target_name})" if target_name else ""
        if rating <= 0:
            return f"Cleared rating for Plex item [#{target_key}]{display_name}."
        return f"Rated Plex item [#{target_key}]{display_name} with {rating:g} star(s)."


async def handle_get_plex_sonic_similar(bot, args: dict, user_id: str) -> str:
    """Handler for the get_plex_sonic_similar AI tool."""
    raw = args or {}
    query_or_id = normalize_plex_key(raw.get("query_or_id", ""))
    media_type = str(raw.get("media_type", "track") or "track").strip().lower()
    try:
        limit = int(raw.get("limit") or 10)
    except (ValueError, TypeError):
        limit = 10
    create_pl = bool(raw.get("create_playlist", False))
    pl_title = str(raw.get("playlist_title", "")).strip()

    async with _monitor_session(bot) as monitor:
        seed_label = ""
        seed_key = query_or_id

        if not seed_key:
            now = await monitor.get_now_playing()
            track = now.get("track")
            if not track or not track.get("rating_key"):
                return (
                    "Nothing is currently streaming on Plex. Please specify a track title, "
                    "album, or ratingKey to find sonically similar music."
                )
            seed_key = str(track["rating_key"])
            seed_label = f"\"{track.get('title')}\" by {track.get('artist')}"
        else:
            seed_label = f"'{query_or_id}'"

        similar = await monitor.get_sonically_similar(
            rating_key_or_name=seed_key,
            media_type=media_type,
            limit=limit,
        )

        if not similar:
            return (
                f"No sonically similar items found for {seed_label}. "
                "Note: Sonic Analysis must be enabled and completed on your Plex Media Server (Plex Pass)."
            )

        type_label = "album(s)" if media_type == "album" else "track(s)"
        lines = [f"Found {len(similar)} sonically similar {type_label} for {seed_label}:"]

        for item in similar:
            dist_str = f" [Distance: {item['distance']:.4f}]" if item.get("distance") is not None else ""
            k = item.get("rating_key") or "N/A"
            if media_type == "album":
                title = item.get("title") or "Untitled Album"
                artist = item.get("artist") or "Unknown Artist"
                year = f" ({item['year']})" if item.get("year") else ""
                lines.append(f"- [Album #{k}] **{title}** by {artist}{year}{dist_str}")
            else:
                title = item.get("title") or "Untitled Track"
                artist = item.get("artist") or "Unknown Artist"
                dur = format_duration_mmss(item.get("duration_ms") or 0)
                quality = f" [{item['audio_quality']}]" if item.get("audio_quality") else ""
                lines.append(f"- [Track #{k}] **{title}** by {artist} ({dur}){quality}{dist_str}")

        if create_pl:
            if not await _is_authorized_plex_admin(bot, user_id):
                lines.append("\nNote: Playlist creation skipped (requires bot owner authorization).")
            else:
                track_keys = [normalize_plex_key(t.get("rating_key", "")) for t in similar if normalize_plex_key(t.get("rating_key", "")).isdigit()]
                if track_keys:
                    final_title = pl_title or f"Sonic Mix: {query_or_id or 'Now Playing'}"
                    created = await monitor.create_playlist(title=final_title, track_keys=track_keys)
                    if created:
                        lines.append(f"\nCreated Plex playlist **{final_title}** [#{created.get('rating_key')}] with {len(track_keys)} track(s)!")
                    else:
                        lines.append(f"\nFailed to create playlist '{final_title}' on Plex.")

        return "\n".join(lines)
