"""AI tool handlers for Plex playlists, metadata updates, artwork upload, and Fix Match."""

from tools.plex.common import (
    _is_authorized_plex_admin,
    _monitor_session,
    format_duration_mmss,
)
from utils.plex.client import normalize_plex_key

async def handle_manage_plex_playlist(bot, args: dict, user_id: str) -> str:
    """Handler for the manage_plex_playlist AI tool."""
    raw = args or {}
    action = str(raw.get("action", "list") or "list").strip().lower()
    playlist_id = normalize_plex_key(raw.get("playlist_id", ""))
    title = str(raw.get("title", "")).strip()
    summary = raw.get("summary")
    track_keys = raw.get("track_keys") or []
    track_queries = raw.get("track_queries") or []

    # Mutating actions check
    if action in ("create", "add", "edit", "update", "delete"):
        if not await _is_authorized_plex_admin(bot, user_id):
            return "Permission Denied: Only the bot owner or authorized users can create, modify, or delete Plex playlists."

    async with _monitor_session(bot) as monitor:
        async def _resolve_all_track_keys() -> list[str]:
            keys: list[str] = []
            seen: set[str] = set()
            for k in track_keys:
                nk = normalize_plex_key(k)
                if nk.isdigit() and nk not in seen:
                    seen.add(nk)
                    keys.append(nk)
            if track_queries:
                for q in track_queries:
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

        if action == "list":
            playlists = await monitor.get_playlists()
            if not playlists:
                return "No audio playlists found on Plex."
            lines = [f"Found {len(playlists)} Plex audio playlist(s):"]
            for p in playlists:
                dur = format_duration_mmss(p.get("duration_ms") or 0)
                smart = " [Smart]" if p.get("smart") else ""
                lines.append(f"- [#{p.get('rating_key')}] **{p.get('title')}** ({p.get('track_count', 0)} tracks, {dur}){smart}")
            return "\n".join(lines)

        elif action == "view":
            if not playlist_id:
                return "Error: 'playlist_id' (ratingKey or title) is required to view a playlist."
            pl = await monitor.get_playlist_details(playlist_id)
            if not pl:
                return f"Playlist '{playlist_id}' not found on Plex."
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
                    lines.append(f"{t.get('index', 0)}. \"{t.get('title')}\" by {t.get('artist')} ({dur}) [#{t.get('rating_key')}]")
            return "\n".join(lines)

        elif action == "create":
            if not title:
                return "Error: 'title' is required to create a new playlist."

            resolved_keys = await _resolve_all_track_keys()
            created = await monitor.create_playlist(title=title, track_keys=resolved_keys)
            if not created:
                return f"Failed to create Plex playlist '{title}'."
            k = created.get("rating_key") or "N/A"
            cnt = created.get("track_count", len(resolved_keys))
            return f"Successfully created Plex audio playlist **{title}** [#{k}] with {cnt} track(s)."

        elif action == "add":
            if not playlist_id:
                return "Error: 'playlist_id' is required to add tracks."
            resolved_keys = await _resolve_all_track_keys()

            if not resolved_keys:
                return "Error: Please provide at least one valid track_keys (ratingKey) or track_queries."

            # Resolve playlist rating key if name was passed
            target_pl_key = playlist_id
            if not target_pl_key.isdigit():
                pl_info = await monitor.get_playlist_details(target_pl_key)
                if pl_info:
                    target_pl_key = pl_info["rating_key"]
                else:
                    return f"Playlist '{playlist_id}' not found."

            ok = await monitor.add_to_playlist(target_pl_key, resolved_keys)
            if not ok:
                return f"Failed to add tracks to playlist [#{target_pl_key}]."
            return f"Successfully added {len(resolved_keys)} track(s) to playlist [#{target_pl_key}]."

        elif action in ("edit", "update"):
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

        elif action == "delete":
            if not playlist_id:
                return "Error: 'playlist_id' is required to delete a playlist."
            target_pl_key = playlist_id
            if not target_pl_key.isdigit():
                pl_info = await monitor.get_playlist_details(target_pl_key)
                if pl_info:
                    target_pl_key = pl_info["rating_key"]
                else:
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


async def handle_update_plex_metadata(
    bot, args: dict, user_id: str, context: dict | None = None
) -> str:
    """Handler for the update_plex_metadata AI tool."""
    if not await _is_authorized_plex_admin(bot, user_id):
        return "Permission Denied: Only the bot owner or authorized users can modify metadata on the Plex Media Server."

    raw = args or {}
    query_or_id = str(raw.get("query_or_id") or "").strip()
    media_type = str(raw.get("media_type") or "all").strip().lower()
    artist_filter = str(raw.get("artist_filter") or "").strip()
    album_filter = str(raw.get("album_filter") or "").strip()

    def _opt_str(key: str) -> str | None:
        if key not in raw or raw[key] is None:
            return None
        return str(raw[key]).strip()

    def _opt_int(key: str) -> tuple[int | None, str | None]:
        if key not in raw or raw[key] is None or raw[key] == "":
            return None, None
        try:
            return int(raw[key]), None
        except (ValueError, TypeError):
            return None, f"Error: '{key}' must be an integer."

    def _opt_float(key: str) -> tuple[float | None, str | None]:
        if key not in raw or raw[key] is None or raw[key] == "":
            return None, None
        try:
            return float(raw[key]), None
        except (ValueError, TypeError):
            return None, f"Error: '{key}' must be a number."

    def _opt_str_list(key: str) -> list[str] | None:
        if key not in raw or raw[key] is None:
            return None
        val = raw[key]
        if isinstance(val, str):
            return [s.strip() for s in val.split(",") if s.strip()]
        if isinstance(val, list):
            return [str(s).strip() for s in val if str(s).strip()]
        return None

    year, err = _opt_int("year")
    if err:
        return err
    track_number, err = _opt_int("track_number")
    if err:
        return err
    disc_number, err = _opt_int("disc_number")
    if err:
        return err
    user_rating, err = _opt_float("user_rating")
    if err:
        return err
    match_year, err = _opt_int("match_year")
    if err:
        return err

    poster_url = _opt_str("poster_url") or _opt_str("cover_url")
    background_art_url = _opt_str("background_art_url") or _opt_str("art_url")
    use_attached_image = bool(raw.get("use_attached_image", False))
    artwork_target = str(raw.get("artwork_target") or "poster").strip().lower()

    poster_bytes: bytes | None = None
    poster_ct = "image/jpeg"
    art_bytes: bytes | None = None
    art_ct = "image/jpeg"

    attached_img = _extract_image_from_context(context)
    has_other_edits = any(
        raw.get(k) is not None
        for k in (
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
    ) or bool(raw.get("refresh_metadata")) or bool(raw.get("auto_match")) or bool(raw.get("unmatch"))

    if use_attached_image or (attached_img is not None and not has_other_edits):
        if not attached_img:
            return "Error: 'use_attached_image' was set, but no image attachment was found in the message or reply."
        _, img_data, img_ct = attached_img
        if artwork_target in ("art", "backdrop", "background"):
            art_bytes = img_data
            art_ct = img_ct
        else:
            poster_bytes = img_data
            poster_ct = img_ct

    lock_fields = True if raw.get("lock_fields") is None else bool(raw.get("lock_fields"))
    replace_tags = bool(raw.get("replace_tags", False))
    refresh_metadata = bool(raw.get("refresh_metadata", False))
    auto_match = bool(raw.get("auto_match", False))
    unmatch = bool(raw.get("unmatch", False))

    async with _monitor_session(bot) as monitor:
        res = await monitor.update_metadata(
            rating_key_or_query=query_or_id,
            media_type=media_type,
            artist_filter=artist_filter,
            album_filter=album_filter,
            title=_opt_str("title"),
            sort_title=_opt_str("sort_title"),
            original_title=_opt_str("original_title"),
            artist=_opt_str("artist"),
            album_artist=_opt_str("album_artist"),
            album=_opt_str("album"),
            summary=_opt_str("summary"),
            tagline=_opt_str("tagline"),
            year=year,
            originally_available_at=_opt_str("release_date") or _opt_str("originally_available_at"),
            studio=_opt_str("studio"),
            track_number=track_number,
            disc_number=disc_number,
            content_rating=_opt_str("content_rating"),
            user_rating=user_rating,
            genres=_opt_str_list("genres"),
            remove_genres=_opt_str_list("remove_genres"),
            styles=_opt_str_list("styles"),
            remove_styles=_opt_str_list("remove_styles"),
            moods=_opt_str_list("moods"),
            remove_moods=_opt_str_list("remove_moods"),
            collections=_opt_str_list("collections"),
            remove_collections=_opt_str_list("remove_collections"),
            labels=_opt_str_list("labels"),
            remove_labels=_opt_str_list("remove_labels"),
            countries=_opt_str_list("countries"),
            remove_countries=_opt_str_list("remove_countries"),
            similar_artists=_opt_str_list("similar_artists"),
            remove_similar_artists=_opt_str_list("remove_similar_artists"),
            directors=_opt_str_list("directors"),
            remove_directors=_opt_str_list("remove_directors"),
            writers=_opt_str_list("writers"),
            remove_writers=_opt_str_list("remove_writers"),
            producers=_opt_str_list("producers"),
            remove_producers=_opt_str_list("remove_producers"),
            replace_tags=replace_tags,
            poster_url=poster_url,
            poster_bytes=poster_bytes,
            poster_content_type=poster_ct,
            background_art_url=background_art_url,
            background_art_bytes=art_bytes,
            background_art_content_type=art_ct,
            lock_fields=lock_fields,
            unlock_fields=_opt_str_list("unlock_fields"),
            refresh_metadata=refresh_metadata,
            match_guid=_opt_str("match_guid"),
            match_name=_opt_str("match_name"),
            match_year=match_year,
            match_agent=_opt_str("match_agent"),
            match_language=_opt_str("match_language"),
            auto_match=auto_match,
            unmatch=unmatch,
        )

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

    match_suffix = ""
    if res.get("matched_guid"):
        match_suffix = f" [Matched GUID: `{res['matched_guid']}`]"

    return (
        f"Successfully updated Plex {m_type} [#{rk}] {title_display} "
        f"(modified: {', '.join(updated)}).{match_suffix}"
    )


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

    search_year: int | None = None
    raw_year = raw.get("search_year") if raw.get("search_year") is not None else raw.get("year")
    if raw_year is not None and raw_year != "":
        try:
            search_year = int(raw_year)
        except (ValueError, TypeError):
            return "Error: 'search_year' must be an integer."

    match_index = 0
    if raw.get("match_index") is not None and raw.get("match_index") != "":
        try:
            match_index = int(raw["match_index"])
        except (ValueError, TypeError):
            return "Error: 'match_index' must be an integer."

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

        elif action in ("match", "apply", "auto"):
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

        elif action == "unmatch":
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
