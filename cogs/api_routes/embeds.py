"""Shared Discord embed builders for Plex music and video playback commands."""

import io
from typing import Any
from urllib.parse import parse_qs, urlparse

import discord

from tools.plex import format_duration_mmss

from .middleware import _maybe_await


def extract_cover_version_key(cover_url: str | None) -> str:
    if not cover_url or not isinstance(cover_url, str):
        return ""
    try:
        values = parse_qs(urlparse(cover_url).query).get("v")
        if values and values[0]:
            return str(values[0]).strip()
    except Exception:
        pass
    return ""


def playback_header_and_color(
    is_playing: bool,
    state: str,
    *,
    playing_label: str,
    stopped_label: str,
) -> tuple[str, discord.Color]:
    if is_playing:
        return playing_label, discord.Color.green()
    if state == "paused":
        return "⏸️ Paused on Plex", discord.Color.gold()
    return stopped_label, discord.Color.light_grey()


def build_progress_bar(progress_ms: int, duration_ms: int, pct: float, bar_len: int = 12) -> str:
    filled = min(bar_len, max(0, round((pct / 100.0) * bar_len)))
    bar = "━" * filled + "●" + "─" * max(0, bar_len - filled - 1)
    return f"`{bar}` `{format_duration_mmss(progress_ms)} / {format_duration_mmss(duration_ms)}`"


def build_playback_embed(
    *,
    title: str,
    description: str | None,
    header: str,
    color: discord.Color,
    progress_ms: int,
    duration_ms: int,
    pct: float,
    is_active: bool,
    player: str,
    quality_label: str = "",
) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color)
    embed.set_author(name=header)

    if duration_ms > 0 and is_active:
        embed.add_field(
            name="Progress",
            value=build_progress_bar(progress_ms, duration_ms, pct),
            inline=False,
        )
    elif duration_ms > 0:
        embed.add_field(
            name="Duration",
            value=f"`{format_duration_mmss(duration_ms)}`",
            inline=True,
        )

    footer_parts = [f"Player: {player}"]
    if quality_label:
        footer_parts.append(quality_label)
    embed.set_footer(text=" • ".join(footer_parts))
    return embed


async def send_embed_with_cover(
    interaction: discord.Interaction,
    embed: discord.Embed,
    cover_data: Any,
) -> None:
    if isinstance(cover_data, tuple) and len(cover_data) == 2:
        img_bytes, content_type = cover_data
        if isinstance(img_bytes, (bytes, bytearray)):
            ext = "png" if "png" in str(content_type).lower() else "jpg"
            filename = f"cover.{ext}"
            file = discord.File(io.BytesIO(img_bytes), filename=filename)
            embed.set_thumbnail(url=f"attachment://{filename}")
            await interaction.followup.send(embed=embed, file=file)
            return

    await interaction.followup.send(embed=embed)


def build_video_embed(status: dict) -> discord.Embed:
    item = status.get("item") or {}
    state = status.get("state", "stopped")
    is_playing = bool(status.get("is_playing")) or state in ("playing", "buffering")

    media_type = (item.get("media_type") or "").lower()
    title = item.get("title") or "Untitled"
    show_title = item.get("show_title") or ""
    season_title = item.get("season_title") or ""
    episode_code = item.get("episode_code") or ""
    year = item.get("year")
    tagline = (item.get("tagline") or "").strip()
    directors = item.get("directors") or []
    player = item.get("player") or "Plex"
    video_quality = item.get("video_quality") or ""
    progress_ms = int(item.get("progress_ms") or 0)
    duration_ms = int(item.get("duration_ms") or 0)
    pct = float(item.get("progress_percent") or 0.0)

    header, color = playback_header_and_color(
        is_playing,
        state,
        playing_label="🟢 Now Watching on Plex",
        stopped_label="⏹️ Last Watched on Plex",
    )

    if media_type == "episode":
        embed_title = show_title or title
        ep_line = f"**{episode_code} — {title}**" if episode_code else f"**{title}**"
        meta_parts = []
        if season_title:
            meta_parts.append(season_title)
        if year:
            meta_parts.append(str(year))
        description = ep_line
        if meta_parts:
            description += f"\n*{' • '.join(meta_parts)}*"
    elif media_type == "movie":
        embed_title = title
        desc_lines = []
        if year:
            desc_lines.append(f"({year})")
        if tagline:
            desc_lines.append(f"*{tagline}*")
        if isinstance(directors, list) and directors:
            dir_str = ", ".join(str(d) for d in directors[:3] if d)
            if dir_str:
                desc_lines.append(f"Directed by {dir_str}")
        description = "\n".join(desc_lines) if desc_lines else None
    else:
        embed_title = title or show_title or "Untitled"
        desc_lines = []
        if year:
            desc_lines.append(f"({year})")
        if tagline:
            desc_lines.append(f"*{tagline}*")
        description = "\n".join(desc_lines) if desc_lines else None

    return build_playback_embed(
        title=embed_title,
        description=description,
        header=header,
        color=color,
        progress_ms=progress_ms,
        duration_ms=duration_ms,
        pct=pct,
        is_active=is_playing or state == "paused",
        player=player,
        quality_label=video_quality,
    )


def build_music_embed(status: dict) -> discord.Embed:
    track = status.get("track") or {}
    state = status.get("state", "stopped")
    is_playing = bool(status.get("is_playing"))

    title = track.get("title") or "Untitled Track"
    artist = track.get("artist") or "Unknown Artist"
    album = track.get("album") or ""
    year = track.get("year")
    player = track.get("player") or "Plex"
    audio_quality = track.get("audio_quality") or ""
    progress_ms = int(track.get("progress_ms") or 0)
    duration_ms = int(track.get("duration_ms") or 0)
    pct = float(track.get("progress_percent") or 0.0)

    header, color = playback_header_and_color(
        is_playing,
        state,
        playing_label="🟢 Now Playing on Plex",
        stopped_label="⏹️ Last Played on Plex",
    )

    description = f"**{artist}**" + (
        f"\n*{album}{f' ({year})' if year else ''}*" if album else ""
    )

    return build_playback_embed(
        title=title,
        description=description,
        header=header,
        color=color,
        progress_ms=progress_ms,
        duration_ms=duration_ms,
        pct=pct,
        is_active=is_playing or state == "paused",
        player=player,
        quality_label=audio_quality,
    )


async def send_video_embed(
    interaction: discord.Interaction,
    plex_monitor: Any,
    status: dict,
) -> None:
    embed = build_video_embed(status)
    item = status.get("item") or {}
    cover_fn = getattr(plex_monitor, "get_video_cover_image", None)
    cover_data = None
    if callable(cover_fn):
        version_key = extract_cover_version_key(item.get("cover_url"))
        if version_key:
            cover_data = await _maybe_await(cover_fn, version_key=version_key)
        else:
            cover_data = await _maybe_await(cover_fn)

    await send_embed_with_cover(interaction, embed, cover_data)


async def send_music_embed(
    interaction: discord.Interaction,
    plex_monitor: Any,
    status: dict,
) -> None:
    embed = build_music_embed(status)
    cover_data = await plex_monitor.get_cover_image()
    await send_embed_with_cover(interaction, embed, cover_data)
