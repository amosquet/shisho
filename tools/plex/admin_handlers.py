"""AI tool handlers for Plex playlists, metadata updates, artwork upload, and Fix Match."""

from tools.plex.common import (
    _is_authorized_plex_admin,
    _monitor_session,
    format_duration_mmss,
)
from utils.plex.client import normalize_plex_key

_METADATA_EDIT_KEYS = (
    "title", "sort_title", "original_title", "artist", "album_artist", "album",
    "summary", "tagline", "year", "release_date", "originally_available_at",
    "studio", "track_number", "disc_number", "content_rating", "user_rating",
    "genres", "remove_genres", "styles", "remove_styles", "moods", "remove_moods",
    "collections", "remove_collections", "labels", "remove_labels",
    "countries", "remove_countries", "similar_artists", "remove_similar_artists",
    "directors", "remove_directors", "writers", "remove_writers",
    "producers", "remove_producers", "poster_url", "cover_url",
    "background_art_url", "art_url", "unlock_fields",
    "match_guid", "match_agent",
)


async def _resolve_playlist_track_keys(
    monitor, track_keys: list, track_queries: list
) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for k in track_keys:
        nk = normalize_plex_key(k)
        if nk.isdigit() and nk not in seen:
            seen.add(nk)
            keys.append(nk)
    for q in track_queries or []:
        clean_q = normalize_plex_key(q)
        if not clean_q:
            continue
        if clean_q.isdigit():
            if clean_q not in seen:
                seen.add(clean_q)
                keys.append(clean_q)
        else:
            sr = await monitor.search_library(clean_q, media_type="track", limit=1)
            if sr and sr[0].get("rating_key"):
                rk = str(sr[0]["rating_key"])
                if rk not in seen:
                    seen.add(rk)
                    keys.append(rk)
    return keys


async def _resolve_playlist_rating_key(monitor, playlist_id: str) -> str | None:
    if playlist_id.isdigit():
        return playlist_id
    pl_info = await monitor.get_playlist_details(playlist_id)
    return pl_info["rating_key"] if pl_info else None


def _format_playlist_list(playlists: list[dict]) -> str:
    lines = [f"Found {len(playlists)} Plex audio playlist(s):"]
    for p in playlists:
        dur = format_duration_mmss(p.get("duration_ms") or 0)
        smart = " [Smart]" if p.get("smart") else ""
        lines.append(
            f"- [#{p.get('rating_key')}] **{p.get('title')}** ({p.get('track_count', 0)} tracks, {dur}){smart}"
        )
    return "\n".join(lines)


def _format_playlist_details(pl: dict) -> str:
    total_dur = format_duration_mmss(pl.get("duration_ms") or 0)
    lines = [
        f"**{pl.get('title')}** (Key: #{pl.get('rating_key')})",
        f"Total Tracks: {pl.get('track_count', 0)} • Duration: {total_dur}",
    ]
    if pl.get("summary"):
        lines.append(f"Description: {pl['summary']}")
    tracks = pl.get("tracks") or []
    if tracks:
        lines.append("\nTracks:")
        for t in tracks:
            dur = format_duration_mmss(t.get("duration_ms") or 0)
            lines.append(
                f"{t.get('index', 0)}. \"{t.get('title')}\" by {t.get('artist')} ({dur}) [#{t.get('rating_key')}]"
            )
    return "\n".join(lines)


async def handle_manage_plex_playlist(bot, args: dict, user_id: str) -> str:
    """Handler for the manage_plex_playlist AI tool."""
    raw = args or {}
    action = str(raw.get("action", "list") or "list").strip().lower()
    playlist_id = normalize_plex_key(raw.get("playlist_id", ""))
    title = str(raw.get("title", "")).strip()
    summary = raw.get("summary")
    track_keys = raw.get("track_keys") or []
    track_queries = raw.get("track_queries") or []

    if action in ("create", "add", "edit", "update", "delete"):
        if not await _is_authorized_plex_admin(bot, user_id):
            return "Permission Denied: Only the bot owner or authorized users can create, modify, or delete Plex playlists."

    async with _monitor_session(bot) as monitor:
        if action == "list":
            playlists = await monitor.get_playlists()
            if not playlists:
                return "No audio playlists found on Plex."
            return _format_playlist_list(playlists)

        if action == "view":
            if not playlist_id:
                return "Error: 'playlist_id' (ratingKey or title) is required to view a playlist."
            pl = await monitor.get_playlist_details(playlist_id)
            if not pl:
                return f"Playlist '{playlist_id}' not found on Plex."
            return _format_playlist_details(pl)

        if action == "create":
            if not title:
                return "Error: 'title' is required to create a new playlist."
            resolved_keys = await _resolve_playlist_track_keys(monitor, track_keys, track_queries)
            created = await monitor.create_playlist(title=title, track_keys=resolved_keys)
            if not created:
                return f"Failed to create Plex playlist '{title}'."
            k = created.get("rating_key") or "N/A"
            cnt = created.get("track_count", len(resolved_keys))
            return f"Successfully created Plex audio playlist **{title}** [#{k}] with {cnt} track(s)."

        if action == "add":
            if not playlist_id:
                return "Error: 'playlist_id' is required to add tracks."
            resolved_keys = await _resolve_playlist_track_keys(monitor, track_keys, track_queries)
            if not resolved_keys:
                return "Error: Please provide at least one valid track_keys (ratingKey) or track_queries."
            target_pl_key = await _resolve_playlist_rating_key(monitor, playlist_id)
            if not target_pl_key:
                return f"Playlist '{playlist_id}' not found."
            ok = await monitor.add_to_playlist(target_pl_key, resolved_keys)
            if not ok:
                return f"Failed to add tracks to playlist [#{target_pl_key}]."
            return f"Successfully added {len(resolved_keys)} track(s) to playlist [#{target_pl_key}]."

        if action in ("edit", "update"):
            if not playlist_id:
                return "Error: 'playlist_id' is required to edit a playlist."
            if not title and summary is None:
                return "Error: Provide 'title' and/or 'summary' to update the playlist."
            res = await monitor.update_metadata(
                rating_key_or_query=playlist_id,
                media_type="playlist",
                title=title if title else None,
                summary=str(summary).strip() if summary is not None else None,
            )
            if not res.get("success"):
                return res.get("error") or f"Failed to update playlist '{playlist_id}'."
            return (
                f"Successfully updated playlist **{res.get('title')}** "
                f"[#{res.get('rating_key')}] (updated: {', '.join(res.get('updated_fields', []))})."
            )

        if action == "delete":
            if not playlist_id:
                return "Error: 'playlist_id' is required to delete a playlist."
            target_pl_key = await _resolve_playlist_rating_key(monitor, playlist_id)
            if not target_pl_key:
                return f"Playlist '{playlist_id}' not found."
            ok = await monitor.delete_playlist(target_pl_key)
            if not ok:
                return f"Failed to delete playlist [#{target_pl_key}]."
            return f"Successfully deleted playlist [#{target_pl_key}]."

        return f"Unknown playlist action '{action}'. Valid actions: 'list', 'view', 'create', 'add', 'edit', 'delete'."



def _extract_image_from_context(context: dict | None) -> tuple[str, bytes, str] | None:
    """
    Extract the first image attachment (filename, bytes, content_type) from current or reply
    Discord message attachments in the tool execution context.
    """
    if not context or not isinstance(context, dict):
        return None
    raw_atts = context.get("current_attachments") or context.get("reply_attachments")
    if raw_atts is None:
        raw_atts = context.get("attachments", [])
    image_exts = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
    for att in raw_atts:
        if isinstance(att, dict) and "bytes" in att:
            fname = str(att.get("filename") or "cover.jpg")
            ct = str(att.get("content_type") or "").lower()
            if ct.startswith("image/") or fname.lower().endswith(image_exts):
                if not ct.startswith("image/"):
                    ct = "image/png" if fname.lower().endswith(".png") else (
                        "image/webp" if fname.lower().endswith(".webp") else "image/jpeg"
                    )
                return fname, att["bytes"], ct
        elif isinstance(att, (tuple, list)) and len(att) >= 2:
            fname = str(att[0] or "cover.jpg")
            data_bytes = att[1]
            if fname.lower().endswith(image_exts) and isinstance(data_bytes, (bytes, bytearray)):
                ct = "image/png" if fname.lower().endswith(".png") else (
                    "image/webp" if fname.lower().endswith(".webp") else "image/jpeg"
                )
                return fname, bytes(data_bytes), ct
    return None


def _parse_opt_str(raw: dict, key: str) -> str | None:
    if key not in raw or raw[key] is None:
        return None
    return str(raw[key]).strip()


def _parse_opt_int(
    raw: dict, key: str, fallback_key: str | None = None, error_key: str | None = None
) -> tuple[int | None, str | None]:
    val = raw.get(key)
    if val is None and fallback_key is not None:
        val = raw.get(fallback_key)
    if val is None or val == "":
        return None, None
    try:
        return int(val), None
    except (ValueError, TypeError):
        return None, f"Error: '{error_key or key}' must be an integer."


def _parse_opt_float(raw: dict, key: str) -> tuple[float | None, str | None]:
    if key not in raw or raw[key] is None or raw[key] == "":
        return None, None
    try:
        return float(raw[key]), None
    except (ValueError, TypeError):
        return None, f"Error: '{key}' must be a number."


def _parse_opt_str_list(raw: dict, key: str) -> list[str] | None:
    if key not in raw or raw[key] is None:
        return None
    val = raw[key]
    if isinstance(val, str):
        return [s.strip() for s in val.split(",") if s.strip()]
    if isinstance(val, list):
        return [str(s).strip() for s in val if str(s).strip()]
    return None


def _has_non_attachment_metadata_edits(raw: dict) -> bool:
    return (
        any(raw.get(k) is not None for k in _METADATA_EDIT_KEYS)
        or bool(raw.get("refresh_metadata"))
        or bool(raw.get("auto_match"))
        or bool(raw.get("unmatch"))
    )


def _extract_attached_artwork(
    raw: dict, context: dict | None
) -> tuple[bytes | None, str, bytes | None, str, str | None]:
    use_attached_image = bool(raw.get("use_attached_image", False))
    artwork_target = str(raw.get("artwork_target") or "poster").strip().lower()
    attached_img = _extract_image_from_context(context)

    if use_attached_image or (attached_img is not None and not _has_non_attachment_metadata_edits(raw)):
        if not attached_img:
            return (
                None,
                "image/jpeg",
                None,
                "image/jpeg",
                "Error: 'use_attached_image' was set, but no image attachment was found in the message or reply.",
            )
        _, img_data, img_ct = attached_img
        if artwork_target in ("art", "backdrop", "background"):
            return None, "image/jpeg", img_data, img_ct, None
        return img_data, img_ct, None, "image/jpeg", None

    return None, "image/jpeg", None, "image/jpeg", None


def _format_update_metadata_result(res: dict) -> str:
    if not res.get("success"):
        return f"Error: {res.get('error') or 'Failed to update Plex metadata.'}"

    m_type = str(res.get("media_type") or "item").capitalize()
    rk = res.get("rating_key") or "N/A"
    item_title = res.get("title") or f"#{rk}"
    prev_title = res.get("previous_title") or ""
    updated = res.get("updated_fields") or []

    title_display = f"**{item_title}**"
    if prev_title and prev_title != item_title:
        title_display = f"**{item_title}** (was *{prev_title}*)"

    match_suffix = f" [Matched GUID: `{res['matched_guid']}`]" if res.get("matched_guid") else ""
    return (
        f"Successfully updated Plex {m_type} [#{rk}] {title_display} "
        f"(modified: {', '.join(updated)}).{match_suffix}"
    )


async def handle_update_plex_metadata(
    bot, args: dict, user_id: str, context: dict | None = None
) -> str:
    """Handler for the update_plex_metadata AI tool."""
    if not await _is_authorized_plex_admin(bot, user_id):
        return "Permission Denied: Only the bot owner or authorized users can modify metadata on the Plex Media Server."

    raw = args or {}
    year, err = _parse_opt_int(raw, "year")
    if err:
        return err
    track_number, err = _parse_opt_int(raw, "track_number")
    if err:
        return err
    disc_number, err = _parse_opt_int(raw, "disc_number")
    if err:
        return err
    user_rating, err = _parse_opt_float(raw, "user_rating")
    if err:
        return err
    match_year, err = _parse_opt_int(raw, "match_year")
    if err:
        return err

    poster_bytes, poster_ct, art_bytes, art_ct, img_err = _extract_attached_artwork(raw, context)
    if img_err:
        return img_err

    async with _monitor_session(bot) as monitor:
        res = await monitor.update_metadata(
            rating_key_or_query=str(raw.get("query_or_id") or "").strip(),
            media_type=str(raw.get("media_type") or "all").strip().lower(),
            artist_filter=str(raw.get("artist_filter") or "").strip(),
            album_filter=str(raw.get("album_filter") or "").strip(),
            title=_parse_opt_str(raw, "title"),
            sort_title=_parse_opt_str(raw, "sort_title"),
            original_title=_parse_opt_str(raw, "original_title"),
            artist=_parse_opt_str(raw, "artist"),
            album_artist=_parse_opt_str(raw, "album_artist"),
            album=_parse_opt_str(raw, "album"),
            summary=_parse_opt_str(raw, "summary"),
            tagline=_parse_opt_str(raw, "tagline"),
            year=year,
            originally_available_at=(
                _parse_opt_str(raw, "release_date") or _parse_opt_str(raw, "originally_available_at")
            ),
            studio=_parse_opt_str(raw, "studio"),
            track_number=track_number,
            disc_number=disc_number,
            content_rating=_parse_opt_str(raw, "content_rating"),
            user_rating=user_rating,
            genres=_parse_opt_str_list(raw, "genres"),
            remove_genres=_parse_opt_str_list(raw, "remove_genres"),
            styles=_parse_opt_str_list(raw, "styles"),
            remove_styles=_parse_opt_str_list(raw, "remove_styles"),
            moods=_parse_opt_str_list(raw, "moods"),
            remove_moods=_parse_opt_str_list(raw, "remove_moods"),
            collections=_parse_opt_str_list(raw, "collections"),
            remove_collections=_parse_opt_str_list(raw, "remove_collections"),
            labels=_parse_opt_str_list(raw, "labels"),
            remove_labels=_parse_opt_str_list(raw, "remove_labels"),
            countries=_parse_opt_str_list(raw, "countries"),
            remove_countries=_parse_opt_str_list(raw, "remove_countries"),
            similar_artists=_parse_opt_str_list(raw, "similar_artists"),
            remove_similar_artists=_parse_opt_str_list(raw, "remove_similar_artists"),
            directors=_parse_opt_str_list(raw, "directors"),
            remove_directors=_parse_opt_str_list(raw, "remove_directors"),
            writers=_parse_opt_str_list(raw, "writers"),
            remove_writers=_parse_opt_str_list(raw, "remove_writers"),
            producers=_parse_opt_str_list(raw, "producers"),
            remove_producers=_parse_opt_str_list(raw, "remove_producers"),
            replace_tags=bool(raw.get("replace_tags", False)),
            poster_url=_parse_opt_str(raw, "poster_url") or _parse_opt_str(raw, "cover_url"),
            poster_bytes=poster_bytes,
            poster_content_type=poster_ct,
            background_art_url=(
                _parse_opt_str(raw, "background_art_url") or _parse_opt_str(raw, "art_url")
            ),
            background_art_bytes=art_bytes,
            background_art_content_type=art_ct,
            lock_fields=True if raw.get("lock_fields") is None else bool(raw.get("lock_fields")),
            unlock_fields=_parse_opt_str_list(raw, "unlock_fields"),
            refresh_metadata=bool(raw.get("refresh_metadata", False)),
            match_guid=_parse_opt_str(raw, "match_guid"),
            match_name=_parse_opt_str(raw, "match_name"),
            match_year=match_year,
            match_agent=_parse_opt_str(raw, "match_agent"),
            match_language=_parse_opt_str(raw, "match_language"),
            auto_match=bool(raw.get("auto_match", False)),
            unmatch=bool(raw.get("unmatch", False)),
        )

    return _format_update_metadata_result(res)


def _format_match_candidates(res: dict) -> str:
    matches = res.get("matches") or []
    m_type = str(res.get("media_type") or "item").capitalize()
    rk = res.get("rating_key") or "N/A"
    item_title = res.get("title") or f"#{rk}"
    agent_str = f" (Agent: `{res['agent']}`)" if res.get("agent") else ""

    if not matches:
        return f"No metadata agent matches found for Plex {m_type} [#{rk}] **{item_title}**{agent_str}."

    lines = [
        f"Found {len(matches)} Fix Match candidate(s) for Plex {m_type} [#{rk}] **{item_title}**{agent_str}:"
    ]
    for m in matches[:15]:
        yr = f" ({m['year']})" if m.get("year") else ""
        sc = f" • Score: {m['score']}%" if m.get("score") is not None else ""
        summ = f" — {m['summary'][:120]}" if m.get("summary") else ""
        lines.append(
            f"{m.get('index', 0)}. **{m.get('name')}**{yr}{sc} • GUID: `{m.get('guid')}`{summ}"
        )
    return "\n".join(lines)


async def handle_match_plex_media(bot, args: dict, user_id: str) -> str:
    """Handler for the match_plex_media (Fix Match / Agent Association) AI tool."""
    raw = args or {}
    action = str(raw.get("action") or "search").strip().lower()
    query_or_id = str(raw.get("query_or_id") or "").strip()
    media_type = str(raw.get("media_type") or "all").strip().lower()
    artist_filter = str(raw.get("artist_filter") or "").strip()
    album_filter = str(raw.get("album_filter") or "").strip()
    guid = str(raw.get("guid") or "").strip() or None
    search_title = str(raw.get("search_title") or raw.get("title") or "").strip() or None
    agent = str(raw.get("agent") or "").strip() or None
    language = str(raw.get("language") or "").strip() or None

    search_year, err = _parse_opt_int(raw, "search_year", fallback_key="year", error_key="search_year")
    if err:
        return err
    raw_match_index, err = _parse_opt_int(raw, "match_index")
    if err:
        return err
    match_index = 0 if raw_match_index is None else raw_match_index

    if action in ("match", "apply", "auto", "unmatch"):
        if not await _is_authorized_plex_admin(bot, user_id):
            return "Permission Denied: Only the bot owner or authorized users can fix matches or unmatch content on Plex."

    async with _monitor_session(bot) as monitor:
        if action == "search":
            res = await monitor.search_metadata_matches(
                rating_key_or_query=query_or_id,
                media_type=media_type,
                title=search_title,
                year=search_year,
                agent=agent,
                language=language,
                artist_filter=artist_filter,
                album_filter=album_filter,
            )
            if not res.get("success"):
                return f"Error: {res.get('error') or 'Failed to search Plex metadata matches.'}"
            return _format_match_candidates(res)

        if action in ("match", "apply", "auto"):
            res = await monitor.fix_metadata_match(
                rating_key_or_query=query_or_id,
                media_type=media_type,
                guid=guid,
                name=search_title if guid else None,
                title=search_title,
                year=search_year,
                agent=agent,
                language=language,
                match_index=match_index,
                unmatch=False,
                artist_filter=artist_filter,
                album_filter=album_filter,
            )
            if not res.get("success"):
                return f"Error: {res.get('error') or 'Failed to apply Plex metadata match.'}"

            m_type = str(res.get("media_type") or "item").capitalize()
            rk = res.get("rating_key") or "N/A"
            matched_name = res.get("matched_name") or res.get("title") or f"#{rk}"
            yr_str = f" ({res['matched_year']})" if res.get("matched_year") else ""
            sc_str = f" [Score: {res['matched_score']}%]" if res.get("matched_score") is not None else ""
            return (
                f"Successfully matched Plex {m_type} [#{rk}] to **{matched_name}**{yr_str}{sc_str} "
                f"(GUID: `{res.get('matched_guid')}`)."
            )

        if action == "unmatch":
            res = await monitor.fix_metadata_match(
                rating_key_or_query=query_or_id,
                media_type=media_type,
                unmatch=True,
                artist_filter=artist_filter,
                album_filter=album_filter,
            )
            if not res.get("success"):
                return f"Error: {res.get('error') or 'Failed to unmatch Plex item.'}"

            m_type = str(res.get("media_type") or "item").capitalize()
            rk = res.get("rating_key") or "N/A"
            item_title = res.get("title") or f"#{rk}"
            return f"Successfully unmatched Plex {m_type} [#{rk}] **{item_title}** from its metadata agent."

        return f"Unknown match action '{action}'. Valid actions: 'search', 'match', 'unmatch'."
