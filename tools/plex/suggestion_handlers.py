"""AI tool handlers for community music suggestions."""

from tools.plex.common import _monitor_session

async def handle_get_music_suggestions(bot, args: dict, user_id: str) -> str:
    """Handler for the get_music_suggestions AI tool."""
    async with _monitor_session(bot) as monitor:
        items = await monitor.get_music_suggestions(limit=25)

    if not items:
        return "No community music suggestions have been submitted yet."

    lines = [f"Found {len(items)} music suggestion(s):"]
    for s in items:
        kind = (s.get("kind") or "song").capitalize()
        title = s.get("title") or "Untitled"
        artist = s.get("artist") or "Unknown Artist"
        submitter = s.get("submitter") or "Anonymous"
        msg = f" — \"{s['message']}\"" if s.get("message") else ""
        links = []
        if s.get("url"):
            links.append(f"Original: {s['url']}")
        if s.get("youtube_url"):
            links.append(f"YouTube: {s['youtube_url']}")
        if s.get("qobuz_url"):
            links.append(f"Qobuz: {s['qobuz_url']}")
        links_str = f" ({' | '.join(links)})" if links else ""
        lines.append(f"- [{s.get('id')}] ({kind}) **{title}** by {artist} (from {submitter}){msg}{links_str}")
    return "\n".join(lines)


async def handle_add_music_suggestion(bot, args: dict, user_id: str) -> str:
    """Handler for the add_music_suggestion AI tool."""
    raw = args or {}
    title = str(raw.get("title", "")).strip()
    artist = str(raw.get("artist", "")).strip()
    kind = str(raw.get("kind", "song") or "song").strip().lower()
    if kind not in ("song", "album"):
        kind = "song"
    url = str(raw.get("url", "")).strip()

    if not url and (not title or not artist):
        return "Error: Please provide either a link (url), or both 'title' and 'artist'."
    message = str(raw.get("message", "") or raw.get("reason", "")).strip()
    submitter = str(raw.get("submitter", "")).strip()

    if not submitter and user_id and hasattr(bot, "get_user"):
        try:
            u = bot.get_user(int(user_id))
            if u:
                submitter = getattr(u, "display_name", "") or getattr(u, "name", "")
        except Exception:
            pass

    async with _monitor_session(bot) as monitor:
        entry = await monitor.add_music_suggestion(
            title=title,
            artist=artist,
            kind=kind,
            url=url,
            reason=message,
            submitter=submitter or "Discord User",
            suggested_from="Discord AI",
            is_public=True,
        )
        library_check = await monitor.check_in_library(
            title=entry.get("title", title),
            artist=entry.get("artist", artist),
            kind=entry.get("kind", kind),
        )

    extra_links = []
    if entry.get("youtube_url"):
        extra_links.append(f"YouTube: {entry['youtube_url']}")
    if entry.get("qobuz_url"):
        extra_links.append(f"Qobuz: {entry['qobuz_url']}")
    extra_str = f" [{' | '.join(extra_links)}]" if extra_links else ""

    library_str = ""
    if library_check.get("in_library"):
        matched = library_check.get("matched_item") or {}
        k = matched.get("rating_key") or ""
        library_str = f" (Note: Already owned in your Plex library! #{k})" if k else " (Note: Already owned in your Plex library!)"

    return (
        f"Added {entry.get('kind', kind)} recommendation: "
        f"\"{entry.get('title')}\" by {entry.get('artist')} (ID: {entry.get('id')}).{extra_str}{library_str}"
    )


async def handle_delete_music_suggestion(bot, args: dict, user_id: str) -> str:
    """Handler for the delete_music_suggestion AI tool."""
    query = str((args or {}).get("query", "")).strip()
    if not query:
        return "Error: 'query' parameter is required."

    async with _monitor_session(bot) as monitor:
        removed = await monitor.delete_music_suggestion(query)

    if not removed:
        return f"No music suggestion found matching '{query}'."
    return f"Deleted music suggestion: \"{removed.get('title')}\" by {removed.get('artist')} (ID: {removed.get('id')})."
