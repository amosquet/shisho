"""PlexMusicMonitor composed from focused domain mixins."""

import asyncio
from collections import OrderedDict
import os
from typing import Any

import aiohttp

from utils.plex.client import PlexClientMixin
from utils.plex.external_links import PlexExternalLinksMixin
from utils.plex.metadata import PlexMetadataMixin
from utils.plex.music_library import PlexMusicLibraryMixin
from utils.plex.music_playback import PlexMusicPlaybackMixin
from utils.plex.playlists import PlexPlaylistsMixin
from utils.plex.state import PlexStateMixin
from utils.plex.suggestions import PlexSuggestionsMixin
from utils.plex.video_library import PlexVideoLibraryMixin
from utils.plex.video_playback import PlexVideoPlaybackMixin


class PlexMusicMonitor(
    PlexClientMixin,
    PlexStateMixin,
    PlexMusicPlaybackMixin,
    PlexMusicLibraryMixin,
    PlexPlaylistsMixin,
    PlexMetadataMixin,
    PlexExternalLinksMixin,
    PlexSuggestionsMixin,
    PlexVideoPlaybackMixin,
    PlexVideoLibraryMixin,
):
    """Monitors a Plex Media Server for active music sessions, history, top rotation, and cover art."""

    def __init__(
        self,
        plex_url: str | None = None,
        plex_token: str | None = None,
        plex_user: str | None = None,
        plex_music_library: str | None = None,
        plex_movie_library: str | None = None,
        plex_tv_library: str | None = None,
        cache_ttl: float | None = None,
        state_file: str | None = None,
        watch_state_file: str | None = None,
        suggestions_file: str | None = None,
    ):
        self.plex_url = (plex_url if plex_url is not None else os.getenv("PLEX_URL", "")).strip().rstrip("/")
        self.plex_token = (plex_token if plex_token is not None else os.getenv("PLEX_TOKEN", "")).strip()
        self.plex_user = (plex_user if plex_user is not None else os.getenv("PLEX_USER", "")).strip()

        raw_music_lib = (
            plex_music_library
            if plex_music_library is not None
            else os.getenv("PLEX_MUSIC_LIBRARY", "Music")
        )
        self.plex_music_library = (raw_music_lib or "").strip()

        raw_movie_lib = (
            plex_movie_library
            if plex_movie_library is not None
            else os.getenv("PLEX_MOVIE_LIBRARY", "")
        )
        self.plex_movie_library = (raw_movie_lib or "").strip()
        self._movie_library_filters: list[str] = self._parse_library_filters(self.plex_movie_library)

        raw_tv_lib = (
            plex_tv_library
            if plex_tv_library is not None
            else os.getenv("PLEX_TV_LIBRARY", "")
        )
        self.plex_tv_library = (raw_tv_lib or "").strip()
        self._tv_library_filters: list[str] = self._parse_library_filters(self.plex_tv_library)

        raw_ttl = cache_ttl if cache_ttl is not None else os.getenv("PLEX_CACHE_TTL", "5")
        try:
            self.cache_ttl = max(1.0, float(raw_ttl))
        except (TypeError, ValueError):
            self.cache_ttl = 5.0

        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        default_state_file = os.path.join(base_dir, "data", "plex_last_played.json")
        default_suggestions_file = os.path.join(base_dir, "data", "music_suggestions.json")
        self.state_file = state_file or default_state_file
        if watch_state_file:
            self.watch_state_file = watch_state_file
        elif state_file:
            self.watch_state_file = os.path.join(os.path.dirname(state_file), "plex_last_watched.json")
        else:
            self.watch_state_file = os.path.join(base_dir, "data", "plex_last_watched.json")
        self.suggestions_file = suggestions_file or default_suggestions_file

        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()
        self._crate_lock = asyncio.Lock()
        self._suggestions_lock = asyncio.Lock()

        # Cached session snapshot
        self._cached_payload: dict[str, Any] | None = None
        self._cached_at: float = 0.0
        self._current_thumb_path: str = ""

        # Cached crate data (recent tracks + top rotation)
        self._cached_crate: dict[str, Any] | None = None
        self._cached_crate_at: float = 0.0
        self.crate_cache_ttl: float = 60.0

        # Allowlist mapping version_key -> thumb_path (bounded LRU)
        self._known_thumbs: OrderedDict[str, str] = OrderedDict()
        # Cover image bytes LRU cache: version_key -> (thumb_path, bytes, content_type)
        self._cover_cache_map: OrderedDict[str, tuple[str, bytes, str]] = OrderedDict()
        # Keep legacy single tuple attribute for backwards compatibility
        self._cover_cache: tuple[str, bytes, str] | None = None

        # Album & Artist details in-memory LRU caches
        self._album_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._artist_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._external_url_cache: OrderedDict[str, str] = OrderedDict()
        self.album_cache_ttl: float = 1800.0  # 30 minutes
        self.artist_cache_ttl: float = 1800.0  # 30 minutes
        self._album_lock = asyncio.Lock()
        self._artist_lock = asyncio.Lock()

        # Library stats cache
        self._machine_identifier: str = ""
        self._cached_library_stats: dict[str, Any] | None = None
        self._cached_library_stats_at: float = 0.0
        self.stats_cache_ttl: float = 600.0  # 10 minutes
        self._stats_lock = asyncio.Lock()
        self._playlist_lock = asyncio.Lock()

        # Scoped music library section cache
        self._music_section_id: str | None = None
        self._music_section_cached_at: float = 0.0
        self.section_cache_ttl: float = 600.0  # 10 minutes
        self._section_lock = asyncio.Lock()

        # Video (Movies & TV Shows) caches & locks
        self._watch_lock = asyncio.Lock()
        self._cached_watch_payload: dict[str, Any] | None = None
        self._cached_watch_at: float = 0.0
        self._current_video_thumb_path: str = ""

        self._watch_history_lock = asyncio.Lock()
        self._cached_watch_history: dict[str, Any] | None = None
        self._cached_watch_history_at: float = 0.0
        self.watch_history_cache_ttl: float = 60.0

        self._video_detail_lock = asyncio.Lock()
        self._video_detail_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self.video_detail_cache_ttl: float = 1800.0  # 30 minutes

        self._video_stats_lock = asyncio.Lock()
        self._cached_video_stats: dict[str, Any] | None = None
        self._cached_video_stats_at: float = 0.0

        self._video_section_lock = asyncio.Lock()
        self._video_sections: dict[str, list[dict[str, Any]]] | None = None
        self._video_sections_cached_at: float = 0.0

        # Resolved Plex account ID cache (for PLEX_USER history filtering)
        self._user_account_id: str | None = None
        self._user_account_cached_at: float = 0.0
        self._account_lock = asyncio.Lock()

        # Last played track persisted across restarts
        self._last_played: dict[str, Any] | None = None
        self._last_persisted_key: str = ""
        self._history_checked: bool = False
        self._load_last_played()

        # Last watched movie/episode persisted across restarts
        self._last_watched: dict[str, Any] | None = None
        self._last_watched_persisted_key: str = ""
        self._watch_history_checked: bool = False
        self._load_last_watched()
