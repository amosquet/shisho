import os
import time

import aiohttp.web
import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.db import get_pb_client, validate_pb_token
from utils.plex import PlexMusicMonitor

from cogs.api_routes import (
    RateLimiter,
    _extract_bearer_token,
    _get_client_ip,
    _get_public_base_url,
    _get_query_param,
    _maybe_await,
    cors_middleware,
)
from cogs.api_routes import auth as auth_routes
from cogs.api_routes import books as book_routes
from cogs.api_routes import embeds as plex_embeds
from cogs.api_routes import plex as plex_routes
from cogs.api_routes import status as status_routes


def _get_api_port() -> int:
    raw_port = os.getenv("API_PORT", "8080").strip()
    try:
        port = int(raw_port)
        if 1 <= port <= 65535:
            return port
    except (ValueError, TypeError):
        pass
    return 8080


class API(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.app = aiohttp.web.Application(middlewares=[cors_middleware])

        self.app.add_routes([
            aiohttp.web.get('/api/health', self.handle_health),
            aiohttp.web.get('/api/status', self.handle_status),
            aiohttp.web.post('/api/auth/request-pin', self.handle_request_pin),
            aiohttp.web.post('/api/auth/link-discord', self.handle_link_discord),
            aiohttp.web.post('/api/auth/unlink-discord', self.handle_unlink_discord),
            aiohttp.web.get('/api/announcements', self.handle_get_announcements),
            aiohttp.web.post('/api/books/suggest', self.handle_book_suggest),
            aiohttp.web.get('/api/books/suggestions', self.handle_get_suggestions),
            aiohttp.web.get('/api/plex/now-playing', self.handle_plex_now_playing),
            aiohttp.web.get('/api/plex/now-watching', self.handle_plex_now_watching),
            aiohttp.web.get('/api/plex/watch-history', self.handle_plex_watch_history),
            aiohttp.web.get('/api/plex/watched', self.handle_plex_watch_history),
            aiohttp.web.get('/api/plex/video', self.handle_plex_video),
            aiohttp.web.get('/api/plex/movie', self.handle_plex_video),
            aiohttp.web.get('/api/plex/show', self.handle_plex_video),
            aiohttp.web.get('/api/plex/video-stats', self.handle_plex_video_stats),
            aiohttp.web.get('/api/plex/cover', self.handle_plex_cover),
            aiohttp.web.get('/api/plex/crate', self.handle_plex_crate),
            aiohttp.web.get('/api/plex/album', self.handle_plex_album),
            aiohttp.web.get('/api/plex/artist', self.handle_plex_artist),
            aiohttp.web.get('/api/plex/recent', self.handle_plex_crate),
            aiohttp.web.get('/api/plex/top', self.handle_plex_crate),
            aiohttp.web.post('/api/plex/suggest', self.handle_plex_suggest),
            aiohttp.web.get('/api/plex/suggestions', self.handle_plex_get_suggestions),
            aiohttp.web.get('/api/now-playing', self.handle_plex_now_playing),
            aiohttp.web.get('/api/now-playing/cover', self.handle_plex_cover),
            aiohttp.web.get('/api/now-watching', self.handle_plex_now_watching),
            aiohttp.web.get('/', self.handle_serve_index),
            aiohttp.web.get('/index.html', self.handle_serve_index),
            aiohttp.web.get('/suggestions', self.handle_serve_suggestions),
            aiohttp.web.get('/suggestions.html', self.handle_serve_suggestions),
        ])

        self.runner = None
        self.site = None
        self.pending_pins = {}
        self.rate_limiter = RateLimiter()
        self.rate_limits = self.rate_limiter.rate_limits
        self.plex_monitor = PlexMusicMonitor()
        self.status_monitor = status_routes.StatusMonitor()

        self.pb_url = os.getenv("POCKETBASE_URL")

    def _get_pb(self):
        return get_pb_client()

    def _validate_pb_token(self, token: str):
        return validate_pb_token(token)

    def _extract_bearer_token(self, request: aiohttp.web.Request) -> str | None:
        return _extract_bearer_token(request)

    async def cog_load(self):
        host = os.getenv("API_HOST", "0.0.0.0").strip() or "0.0.0.0"
        port = _get_api_port()
        self.runner = aiohttp.web.AppRunner(self.app)
        await self.runner.setup()
        self.site = aiohttp.web.TCPSite(self.runner, host, port)
        await self.site.start()
        self.cleanup_task.start()
        print(f"Shisho API server started on {host}:{port}")

    async def cog_unload(self):
        self.cleanup_task.cancel()
        await self.plex_monitor.close()
        await self.status_monitor.close()
        if self.runner:
            await self.runner.cleanup()

    def _get_client_ip(self, request: aiohttp.web.Request) -> str:
        return _get_client_ip(request)

    def _check_rate_limit(self, request: aiohttp.web.Request, limit: int = 5, window: int = 300) -> bool:
        return self.rate_limiter.check(request, limit=limit, window=window)

    async def handle_health(self, request: aiohttp.web.Request):
        return aiohttp.web.json_response({"status": "ok", "service": "shisho-api-v2"})

    async def handle_status(self, request: aiohttp.web.Request):
        return await status_routes.handle_status(
            request,
            status_monitor=self.status_monitor,
        )

    async def handle_request_pin(self, request: aiohttp.web.Request):
        return await auth_routes.handle_request_pin(
            request,
            bot=self.bot,
            pending_pins=self.pending_pins,
            rate_limiter=self.rate_limiter,
            validator=self._validate_pb_token,
        )

    async def handle_link_discord(self, request: aiohttp.web.Request):
        return await auth_routes.handle_link_discord(
            request,
            bot=self.bot,
            pending_pins=self.pending_pins,
            rate_limiter=self.rate_limiter,
            get_pb=self._get_pb,
            validator=self._validate_pb_token,
        )

    async def handle_unlink_discord(self, request: aiohttp.web.Request):
        return await auth_routes.handle_unlink_discord(
            request,
            bot=self.bot,
            rate_limiter=self.rate_limiter,
            get_pb=self._get_pb,
            validator=self._validate_pb_token,
        )

    async def handle_get_announcements(self, request: aiohttp.web.Request):
        return await book_routes.handle_get_announcements(request)

    @staticmethod
    def _validate_and_sanitize_suggestion_payload(data: dict) -> dict:
        return book_routes.validate_and_sanitize_suggestion_payload(data)

    async def handle_book_suggest(self, request: aiohttp.web.Request):
        return await book_routes.handle_book_suggest(
            request,
            bot=self.bot,
            rate_limiter=self.rate_limiter,
        )

    async def handle_get_suggestions(self, request: aiohttp.web.Request):
        return await book_routes.handle_get_suggestions(
            request,
            pb_url=self.pb_url,
            get_pb=self._get_pb,
        )

    def _get_public_base_url(self, request: aiohttp.web.Request) -> str:
        return _get_public_base_url(request)

    @staticmethod
    def _get_query_param(request: aiohttp.web.Request, key: str, default: str = "") -> str:
        return _get_query_param(request, key, default)

    async def handle_plex_now_playing(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_now_playing(request, plex_monitor=self.plex_monitor)

    async def handle_plex_now_watching(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_now_watching(request, plex_monitor=self.plex_monitor)

    async def handle_plex_watch_history(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_watch_history(request, plex_monitor=self.plex_monitor)

    async def handle_plex_video(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_video(request, plex_monitor=self.plex_monitor)

    async def handle_plex_video_stats(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_video_stats(request, plex_monitor=self.plex_monitor)

    async def handle_plex_cover(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_cover(request, plex_monitor=self.plex_monitor)

    async def handle_plex_crate(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_crate(request, plex_monitor=self.plex_monitor)

    async def handle_plex_album(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_album(request, plex_monitor=self.plex_monitor)

    async def handle_plex_artist(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_artist(request, plex_monitor=self.plex_monitor)

    async def handle_plex_get_suggestions(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_get_suggestions(request, plex_monitor=self.plex_monitor)

    async def handle_plex_suggest(self, request: aiohttp.web.Request):
        return await plex_routes.handle_plex_suggest(
            request,
            bot=self.bot,
            plex_monitor=self.plex_monitor,
            rate_limiter=self.rate_limiter,
        )

    async def handle_serve_index(self, request: aiohttp.web.Request):
        return await plex_routes.handle_serve_index(request)

    async def handle_serve_suggestions(self, request: aiohttp.web.Request):
        return await plex_routes.handle_serve_suggestions(request)

    @tasks.loop(minutes=5.0)
    async def cleanup_task(self):
        now = time.time()
        auth_routes.cleanup_pending_pins(self.pending_pins, now)
        self.rate_limiter.cleanup(now, window=300)

    @cleanup_task.before_loop
    async def before_cleanup_task(self):
        await self.bot.wait_until_ready()

    @staticmethod
    def _extract_cover_version_key(cover_url: str | None) -> str:
        return plex_embeds.extract_cover_version_key(cover_url)

    def _build_video_embed(self, status: dict) -> discord.Embed:
        return plex_embeds.build_video_embed(status)

    async def _send_video_embed(self, interaction: discord.Interaction, status: dict):
        await plex_embeds.send_video_embed(interaction, self.plex_monitor, status)

    @app_commands.command(name="nowwatching", description="Check the current Plex movie or TV show playback status.")
    async def nowwatching(self, interaction: discord.Interaction):
        await interaction.response.defer()
        status = await self.plex_monitor.get_now_watching()

        if not status.get("configured"):
            await interaction.followup.send(
                "Plex monitoring is not configured (`PLEX_URL` / `PLEX_TOKEN` missing).",
                ephemeral=True,
            )
            return

        if not status.get("item"):
            embed = discord.Embed(
                title="🎬 Plex Now Watching",
                description="Nothing is currently streaming and no recent watch history was found.",
                color=discord.Color.light_grey(),
            )
            await interaction.followup.send(embed=embed)
            return

        await self._send_video_embed(interaction, status)

    @app_commands.command(name="nowplaying", description="Check the current Plex music playback status.")
    async def nowplaying(self, interaction: discord.Interaction):
        await interaction.response.defer()
        status = await self.plex_monitor.get_now_playing()

        if not status.get("configured"):
            await interaction.followup.send(
                "Plex monitoring is not configured (`PLEX_URL` / `PLEX_TOKEN` missing).",
                ephemeral=True,
            )
            return

        track = status.get("track")
        state = status.get("state", "stopped")
        is_playing = bool(status.get("is_playing"))

        # If music is idle/stopped, check for active or recent movie/TV playback
        if not (track and (is_playing or state == "paused")):
            video_status = await _maybe_await(getattr(self.plex_monitor, "get_now_watching", None))
            if isinstance(video_status, dict):
                video_item = video_status.get("item")
                video_state = video_status.get("state", "stopped")
                video_active = bool(video_status.get("is_playing")) or video_state in (
                    "playing",
                    "buffering",
                    "paused",
                )
                if video_item and video_active:
                    await self._send_video_embed(interaction, video_status)
                    return
                if not track and video_item:
                    await self._send_video_embed(interaction, video_status)
                    return

        if not track:
            embed = discord.Embed(
                title="🎧 Plex Now Playing",
                description="Nothing is currently streaming on Plex.",
                color=discord.Color.light_grey(),
            )
            await interaction.followup.send(embed=embed)
            return

        await plex_embeds.send_music_embed(interaction, self.plex_monitor, status)


async def setup(bot):
    await bot.add_cog(API(bot))
