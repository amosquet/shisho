import asyncio
from collections import OrderedDict, defaultdict
import hashlib
import json
import os
import re
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from typing import Any

import aiohttp

from utils.db import (
    get_pb_client,
    get_pb_url,
    prepare_file_upload_payload,
    run_in_executor,
)

MUSIC_RECOMMENDATIONS_COLLECTION = "shisho_music_recommendations"

PLEX_MEDIA_TYPE_IDS: dict[str, int] = {
    "movie": 1,
    "show": 2,
    "season": 3,
    "episode": 4,
    "trailer": 5,
    "comic": 6,
    "person": 7,
    "artist": 8,
    "album": 9,
    "track": 10,
    "photoalbum": 11,
    "photo": 13,
    "playlist": 15,
}

PLEX_TAG_CONFIG: dict[str, tuple[str, str]] = {
    "genres": ("genre", "Genre"),
    "styles": ("style", "Style"),
    "moods": ("mood", "Mood"),
    "collections": ("collection", "Collection"),
    "labels": ("label", "Label"),
    "countries": ("country", "Country"),
    "similar_artists": ("similar", "Similar"),
    "directors": ("director", "Director"),
    "writers": ("writer", "Writer"),
    "producers": ("producer", "Producer"),
}

PLEX_FIELD_LOCK_ALIASES: dict[str, str] = {
    "title": "title",
    "sort_title": "titleSort",
    "titlesort": "titleSort",
    "original_title": "originalTitle",
    "originaltitle": "originalTitle",
    "track_artist": "originalTitle",
    "artist": "originalTitle",
    "album_artist": "artist.title",
    "album": "album.title",
    "summary": "summary",
    "bio": "summary",
    "description": "summary",
    "tagline": "tagline",
    "year": "year",
    "release_date": "originallyAvailableAt",
    "originally_available_at": "originallyAvailableAt",
    "originallyavailableat": "originallyAvailableAt",
    "studio": "studio",
    "record_label": "studio",
    "track_number": "index",
    "index": "index",
    "disc_number": "parentIndex",
    "parent_index": "parentIndex",
    "parentindex": "parentIndex",
    "content_rating": "contentRating",
    "contentrating": "contentRating",
    "user_rating": "userRating",
    "userrating": "userRating",
    "rating": "userRating",
    "genre": "genre",
    "genres": "genre",
    "style": "style",
    "styles": "style",
    "mood": "mood",
    "moods": "mood",
    "collection": "collection",
    "collections": "collection",
    "label": "label",
    "labels": "label",
    "country": "country",
    "countries": "country",
    "similar": "similar",
    "similar_artists": "similar",
    "director": "director",
    "directors": "director",
    "writer": "writer",
    "writers": "writer",
    "producer": "producer",
    "producers": "producer",
    "poster": "thumb",
    "cover": "thumb",
    "thumb": "thumb",
    "art": "art",
    "backdrop": "art",
    "background_art": "art",
}

PLEX_AGENT_ALIASES: dict[str, str] = {
    "plex_music": "tv.plex.agents.music",
    "plex music": "tv.plex.agents.music",
    "music": "tv.plex.agents.music",
    "musicbrainz": "org.musicbrainz.agents.music",
    "lastfm": "com.plexapp.agents.lastfm",
    "last.fm": "com.plexapp.agents.lastfm",
    "plex_movie": "tv.plex.agents.movie",
    "plex movie": "tv.plex.agents.movie",
    "movie": "tv.plex.agents.movie",
    "plex_series": "tv.plex.agents.series",
    "plex series": "tv.plex.agents.series",
    "plex_tv": "tv.plex.agents.series",
    "series": "tv.plex.agents.series",
    "tv": "tv.plex.agents.series",
    "imdb": "com.plexapp.agents.imdb",
    "tmdb": "com.plexapp.agents.themoviedb",
    "themoviedb": "com.plexapp.agents.themoviedb",
    "tvdb": "com.plexapp.agents.thetvdb",
    "thetvdb": "com.plexapp.agents.thetvdb",
    "personal": "com.plexapp.agents.none",
    "none": "com.plexapp.agents.none",
    "local": "com.plexapp.agents.localmedia",
}


class PlexMusicMonitor:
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

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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

    @staticmethod
    def _parse_library_filters(raw: str | None) -> list[str]:
        if not raw:
            return []
        return [part.strip().lower() for part in str(raw).split(",") if part.strip()]

    @property
    def is_configured(self) -> bool:
        return bool(self.plex_url and self.plex_token)

    def _register_thumb(self, version_key: str, thumb_path: str) -> None:
        if not version_key or not thumb_path:
            return
        self._known_thumbs[version_key] = thumb_path
        self._known_thumbs.move_to_end(version_key)
        while len(self._known_thumbs) > 250:
            self._known_thumbs.popitem(last=False)

    def _load_last_played(self) -> None:
        try:
            if self.state_file and os.path.exists(self.state_file):
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("title"):
                    self._last_played = data
                    self._last_persisted_key = str(data.get("rating_key", ""))
                    thumb = str(data.get("thumb_path") or "")
                    ver = str(data.get("cover_version") or "")
                    if thumb:
                        self._current_thumb_path = thumb
                        if ver:
                            self._register_thumb(ver, thumb)
        except Exception:
            pass

    def _save_last_played(self, track_data: dict[str, Any]) -> None:
        try:
            if not self.state_file:
                return
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(track_data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _load_last_watched(self) -> None:
        try:
            if self.watch_state_file and os.path.exists(self.watch_state_file):
                with open(self.watch_state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("title"):
                    self._last_watched = data
                    self._last_watched_persisted_key = str(data.get("rating_key", ""))
                    thumb = str(data.get("thumb_path") or "")
                    ver = str(data.get("cover_version") or "")
                    if thumb:
                        self._current_video_thumb_path = thumb
                        if ver:
                            self._register_thumb(ver, thumb)
        except Exception:
            pass

    def _save_last_watched(self, item_data: dict[str, Any]) -> None:
        try:
            if not self.watch_state_file:
                return
            os.makedirs(os.path.dirname(self.watch_state_file), exist_ok=True)
            with open(self.watch_state_file, "w", encoding="utf-8") as f:
                json.dump(item_data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    async def _get_http_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=10.0)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    def _plex_headers(self) -> dict[str, str]:
        return {
            "X-Plex-Token": self.plex_token,
            "Accept": "application/json",
        }

    def _matches_user(self, user_title: str, user_id: str) -> bool:
        if not self.plex_user:
            return True
        target = self.plex_user.lower()
        return user_title.lower() == target or user_id.lower() == target

    def _matches_section(self, section_title: str = "", section_id: str = "") -> bool:
        """
        Check if a Plex item's section title or ID matches the configured music library.
        If no section metadata is provided (e.g. in test fixtures or atypical clients), returns True.
        """
        if not self.plex_music_library:
            return True
        sec_title = str(section_title or "").strip()
        sec_id = str(section_id or "").strip()
        if not sec_title and not sec_id:
            return True

        target = self.plex_music_library.lower()
        if sec_title and sec_title.lower() == target:
            return True
        if sec_id:
            if sec_id.lower() == target:
                return True
            if self._music_section_id and sec_id == str(self._music_section_id):
                return True
            if self._music_section_id and sec_id != str(self._music_section_id):
                return False
        if sec_title:
            return False
        return True

    @staticmethod
    def _state_priority(state: str) -> int:
        s = (state or "").lower()
        if s == "playing":
            return 3
        if s == "buffering":
            return 2
        if s == "paused":
            return 1
        return 0

    @staticmethod
    def _sanitize_thumb_path(path: str) -> str:
        p = (path or "").strip()
        if not p or not p.startswith("/"):
            return ""
        if p.startswith("//") or ".." in p:
            return ""
        return p

    @staticmethod
    def _cover_version_key(rating_key: str, thumb_path: str) -> str:
        raw = f"{rating_key}:{thumb_path}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]

    @staticmethod
    def _format_audio_quality(
        codec: str,
        bit_depth: int | None,
        sampling_rate: int | None,
        bitrate_kbps: int | None,
    ) -> str:
        clean_codec = (codec or "").strip().upper()
        if clean_codec == "DCA":
            clean_codec = "DTS"
        elif clean_codec == "MPEG4":
            clean_codec = "AAC"

        rate_str = ""
        if sampling_rate and sampling_rate > 0:
            khz = sampling_rate / 1000.0
            rate_str = f"{khz:g}kHz"

        lossless_codecs = {"FLAC", "ALAC", "WAV", "AIFF", "PCM", "DSD"}
        details: list[str] = []
        if bit_depth and bit_depth > 0 and rate_str:
            details.append(f"{bit_depth}-bit/{rate_str}")
        elif bit_depth and bit_depth > 0:
            details.append(f"{bit_depth}-bit")
        elif rate_str and clean_codec in lossless_codecs:
            details.append(rate_str)
        elif bitrate_kbps and bitrate_kbps > 0:
            details.append(f"{bitrate_kbps} kbps")
        elif rate_str:
            details.append(rate_str)

        if clean_codec and details:
            return f"{clean_codec} • {' '.join(details)}"
        if clean_codec:
            return clean_codec
        return " ".join(details)

    def _extract_audio_stream_info_json(self, raw: dict[str, Any]) -> dict[str, Any]:
        codec = ""
        bit_depth: int | None = None
        sampling_rate: int | None = None
        bitrate_kbps: int | None = None
        file_path: str | None = None
        file_size: int | None = None

        media_list = raw.get("Media")
        if isinstance(media_list, dict):
            media_list = [media_list]
        if isinstance(media_list, list) and media_list:
            m0 = media_list[0] if isinstance(media_list[0], dict) else {}
            codec = str(m0.get("audioCodec") or "").strip()
            raw_br = m0.get("bitrate")
            if raw_br is not None:
                try:
                    bitrate_kbps = int(raw_br)
                except (TypeError, ValueError):
                    pass

            parts = m0.get("Part")
            if isinstance(parts, dict):
                parts = [parts]
            if isinstance(parts, list) and parts:
                p0 = parts[0] if isinstance(parts[0], dict) else {}
                raw_file = p0.get("file") or m0.get("file")
                if raw_file:
                    file_path = str(raw_file).strip()
                raw_size = p0.get("size") or m0.get("size")
                if raw_size is not None:
                    try:
                        file_size = int(raw_size)
                    except (TypeError, ValueError):
                        pass

                streams = p0.get("Stream")
                if isinstance(streams, dict):
                    streams = [streams]
                if isinstance(streams, list):
                    for st in streams:
                        if not isinstance(st, dict):
                            continue
                        st_type = str(st.get("streamType", ""))
                        if st_type in ("2", "") or st.get("audioChannelLayout") or st.get("samplingRate"):
                            if not codec:
                                codec = str(st.get("codec") or "").strip()
                            if st.get("bitDepth") is not None:
                                try:
                                    bit_depth = int(st["bitDepth"])
                                except (TypeError, ValueError):
                                    pass
                            if st.get("samplingRate") is not None:
                                try:
                                    sampling_rate = int(st["samplingRate"])
                                except (TypeError, ValueError):
                                    pass
                            if bitrate_kbps is None and st.get("bitrate") is not None:
                                try:
                                    bitrate_kbps = int(st["bitrate"])
                                except (TypeError, ValueError):
                                    pass
                            break

        if not file_path:
            raw_f = raw.get("file") or raw.get("file_path")
            if raw_f:
                file_path = str(raw_f).strip()

        file_name = os.path.basename(file_path) if file_path else None
        folder_path = os.path.dirname(file_path) if file_path else None

        quality_label = self._format_audio_quality(codec, bit_depth, sampling_rate, bitrate_kbps)
        return {
            "audio_codec": codec.upper() if codec else None,
            "bit_depth": bit_depth,
            "sampling_rate": sampling_rate,
            "bitrate_kbps": bitrate_kbps,
            "audio_quality": quality_label or None,
            "file_path": file_path,
            "file_name": file_name,
            "folder_path": folder_path,
            "file_size": file_size,
        }

    def _extract_audio_stream_info_xml(self, elem: ET.Element) -> dict[str, Any]:
        codec = ""
        bit_depth: int | None = None
        sampling_rate: int | None = None
        bitrate_kbps: int | None = None
        file_path: str | None = None
        file_size: int | None = None

        media_elem = elem.find("Media")
        if media_elem is not None:
            codec = (media_elem.attrib.get("audioCodec") or "").strip()
            raw_br = media_elem.attrib.get("bitrate")
            if raw_br:
                try:
                    bitrate_kbps = int(raw_br)
                except (TypeError, ValueError):
                    pass

            part_elem = media_elem.find(".//Part")
            if part_elem is not None:
                raw_file = part_elem.attrib.get("file")
                if raw_file:
                    file_path = str(raw_file).strip()
                raw_size = part_elem.attrib.get("size")
                if raw_size:
                    try:
                        file_size = int(raw_size)
                    except (TypeError, ValueError):
                        pass

            if not file_path:
                raw_file = media_elem.attrib.get("file")
                if raw_file:
                    file_path = str(raw_file).strip()

            for st in media_elem.findall(".//Stream"):
                if st.attrib.get("streamType") in ("2", None) or st.attrib.get("samplingRate"):
                    if not codec:
                        codec = (st.attrib.get("codec") or "").strip()
                    if st.attrib.get("bitDepth"):
                        try:
                            bit_depth = int(st.attrib["bitDepth"])
                        except (TypeError, ValueError):
                            pass
                    if st.attrib.get("samplingRate"):
                        try:
                            sampling_rate = int(st.attrib["samplingRate"])
                        except (TypeError, ValueError):
                            pass
                    break

        if not file_path:
            raw_f = elem.attrib.get("file") or elem.attrib.get("file_path")
            if raw_f:
                file_path = str(raw_f).strip()

        file_name = os.path.basename(file_path) if file_path else None
        folder_path = os.path.dirname(file_path) if file_path else None

        quality_label = self._format_audio_quality(codec, bit_depth, sampling_rate, bitrate_kbps)
        return {
            "audio_codec": codec.upper() if codec else None,
            "bit_depth": bit_depth,
            "sampling_rate": sampling_rate,
            "bitrate_kbps": bitrate_kbps,
            "audio_quality": quality_label or None,
            "file_path": file_path,
            "file_name": file_name,
            "folder_path": folder_path,
            "file_size": file_size,
        }

    def _parse_json_sessions(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        container = payload.get("MediaContainer") or {}
        metadata = container.get("Metadata") or []
        if isinstance(metadata, dict):
            metadata = [metadata]
        tracks: list[dict[str, Any]] = []
        for item in metadata:
            if not isinstance(item, dict):
                continue
            media_type = str(item.get("type", "")).lower()
            if media_type != "track":
                continue

            sec_title = str(item.get("librarySectionTitle") or "")
            sec_id = str(item.get("librarySectionID") or "")
            if not self._matches_section(sec_title, sec_id):
                continue

            user_obj = item.get("User") or {}
            user_title = str(user_obj.get("title", "")) if isinstance(user_obj, dict) else ""
            user_id = str(user_obj.get("id", "")) if isinstance(user_obj, dict) else ""
            if not self._matches_user(user_title, user_id):
                continue

            player_obj = item.get("Player") or {}
            state = (
                str(player_obj.get("state", "playing")).lower()
                if isinstance(player_obj, dict)
                else "playing"
            )
            player_name = (
                str(player_obj.get("product") or player_obj.get("title") or "")
                if isinstance(player_obj, dict)
                else ""
            )

            audio_info = self._extract_audio_stream_info_json(item)
            track = self._extract_track_dict(item, state=state, player_name=player_name)
            track.update(audio_info)
            tracks.append(track)
        return tracks

    def _parse_xml_sessions(self, xml_text: str) -> list[dict[str, Any]]:
        tracks: list[dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return tracks

        for elem in root:
            tag_lower = elem.tag.lower()
            item_type = (elem.attrib.get("type") or "").lower()
            if tag_lower != "track" and item_type != "track":
                continue

            sec_title = str(elem.attrib.get("librarySectionTitle") or "")
            sec_id = str(elem.attrib.get("librarySectionID") or "")
            if not self._matches_section(sec_title, sec_id):
                continue

            user_elem = elem.find("User")
            user_title = user_elem.attrib.get("title", "") if user_elem is not None else ""
            user_id = user_elem.attrib.get("id", "") if user_elem is not None else ""
            if not self._matches_user(user_title, user_id):
                continue

            player_elem = elem.find("Player")
            state = (
                player_elem.attrib.get("state", "playing").lower()
                if player_elem is not None
                else "playing"
            )
            player_name = (
                (player_elem.attrib.get("product") or player_elem.attrib.get("title") or "")
                if player_elem is not None
                else ""
            )

            audio_info = self._extract_audio_stream_info_xml(elem)
            track = self._extract_track_dict(elem.attrib, state=state, player_name=player_name)
            track.update(audio_info)
            tracks.append(track)
        return tracks

    def _extract_track_dict(
        self,
        raw: dict[str, Any],
        state: str = "playing",
        player_name: str = "",
    ) -> dict[str, Any]:
        rating_key = str(raw.get("ratingKey") or raw.get("key") or "")
        title = str(raw.get("title") or "Untitled Track").strip()
        album_artist = str(raw.get("grandparentTitle") or "").strip()
        track_artist = str(raw.get("originalTitle") or "").strip()
        artist = track_artist or album_artist or "Unknown Artist"
        album = str(raw.get("parentTitle") or "").strip()

        raw_year = raw.get("parentYear") or raw.get("year")
        year: int | None = None
        if raw_year is not None:
            try:
                year = int(raw_year)
            except (TypeError, ValueError):
                year = None

        try:
            duration_ms = max(0, int(raw.get("duration") or 0))
        except (TypeError, ValueError):
            duration_ms = 0

        try:
            progress_ms = max(0, int(raw.get("viewOffset") or 0))
        except (TypeError, ValueError):
            progress_ms = 0

        if duration_ms > 0 and progress_ms > duration_ms:
            progress_ms = duration_ms

        progress_percent = (
            round((progress_ms / duration_ms) * 100, 2) if duration_ms > 0 else 0.0
        )

        thumb_raw = (
            raw.get("thumb")
            or raw.get("parentThumb")
            or raw.get("grandparentThumb")
            or ""
        )
        parent_rating_key = str(raw.get("parentRatingKey") or "")
        grandparent_rating_key = str(raw.get("grandparentRatingKey") or "")
        thumb_path = self._sanitize_thumb_path(str(thumb_raw))
        version_key = self._cover_version_key(rating_key, thumb_path) if thumb_path else ""
        if version_key and thumb_path:
            self._register_thumb(version_key, thumb_path)

        view_count = 0
        if raw.get("viewCount") is not None:
            try:
                view_count = int(raw["viewCount"])
            except (TypeError, ValueError):
                view_count = 0

        last_viewed_at: int | None = None
        if raw.get("lastViewedAt") is not None:
            try:
                last_viewed_at = int(raw["lastViewedAt"])
            except (TypeError, ValueError):
                last_viewed_at = None

        raw_file = str(raw.get("file_path") or raw.get("file") or "").strip() or None
        file_name = os.path.basename(raw_file) if raw_file else None
        folder_path = os.path.dirname(raw_file) if raw_file else None

        return {
            "rating_key": rating_key,
            "parent_rating_key": parent_rating_key,
            "grandparent_rating_key": grandparent_rating_key,
            "artist_rating_key": grandparent_rating_key,
            "title": title,
            "artist": artist,
            "album_artist": album_artist or artist,
            "album": album,
            "year": year,
            "duration_ms": duration_ms,
            "progress_ms": progress_ms,
            "progress_percent": progress_percent,
            "view_count": view_count,
            "last_played_at": last_viewed_at,
            "state": state,
            "player": player_name,
            "thumb_path": thumb_path,
            "cover_version": version_key,
            "file_path": raw_file,
            "file_name": file_name,
            "folder_path": folder_path,
            "updated_at": time.time(),
        }

    def _extract_album_dict(self, raw: dict[str, Any]) -> dict[str, Any]:
        rating_key = str(raw.get("ratingKey") or raw.get("key") or "")
        title = str(raw.get("title") or "Untitled Album").strip()
        artist = str(raw.get("parentTitle") or raw.get("originalTitle") or "Unknown Artist").strip()
        parent_rating_key = str(raw.get("parentRatingKey") or "")

        raw_year = raw.get("year") or raw.get("parentYear")
        year: int | None = None
        if raw_year is not None:
            try:
                year = int(raw_year)
            except (TypeError, ValueError):
                year = None

        raw_folder = str(raw.get("folder_path") or raw.get("folder") or "").strip() or None

        view_count = 0
        if raw.get("viewCount") is not None:
            try:
                view_count = int(raw["viewCount"])
            except (TypeError, ValueError):
                view_count = 0

        last_viewed_at: int | None = None
        if raw.get("lastViewedAt") is not None:
            try:
                last_viewed_at = int(raw["lastViewedAt"])
            except (TypeError, ValueError):
                last_viewed_at = None

        thumb_raw = raw.get("thumb") or raw.get("parentThumb") or ""
        thumb_path = self._sanitize_thumb_path(str(thumb_raw))
        version_key = self._cover_version_key(rating_key, thumb_path) if thumb_path else ""
        if version_key and thumb_path:
            self._register_thumb(version_key, thumb_path)

        return {
            "rating_key": rating_key,
            "parent_rating_key": parent_rating_key,
            "artist_rating_key": parent_rating_key,
            "title": title,
            "artist": artist,
            "year": year,
            "folder_path": raw_folder,
            "view_count": view_count,
            "last_played_at": last_viewed_at,
            "thumb_path": thumb_path,
            "cover_version": version_key,
        }

    @staticmethod
    def _normalize_key(val: Any) -> str:
        """Strip leading '#' from ratingKeys when the rest is numeric (e.g. '#101' -> '101')."""
        s = str(val or "").strip()
        if s.startswith("#"):
            stripped = s.lstrip("#").strip()
            if stripped.isdigit():
                return stripped
        return s

    async def _fetch_plex_container(self, query_path: str) -> dict[str, Any]:
        if not self.is_configured:
            return {}
        session = await self._get_http_session()
        url = f"{self.plex_url}{query_path}"
        try:
            async with session.get(url, headers=self._plex_headers()) as resp:
                if resp.status != 200:
                    return {}
                content_type = resp.headers.get("Content-Type", "").lower()
                if "json" in content_type:
                    data = await resp.json()
                    return data.get("MediaContainer") or {}
                else:
                    text = await resp.text()
                    try:
                        data = json.loads(text)
                        return data.get("MediaContainer") or {}
                    except Exception:
                        root = ET.fromstring(text)
                        res: dict[str, Any] = dict(root.attrib)
                        children: list[dict[str, Any]] = []
                        dirs: list[dict[str, Any]] = []
                        hubs: list[dict[str, Any]] = []
                        accounts: list[dict[str, Any]] = []
                        for elem in root:
                            tag_low = elem.tag.lower()
                            if tag_low == "hub":
                                hub_dict = dict(elem.attrib)
                                hub_dict["Metadata"] = [dict(sub.attrib) for sub in elem]
                                hubs.append(hub_dict)
                            elif tag_low == "account":
                                accounts.append(dict(elem.attrib))
                            elif tag_low == "directory":
                                d_dict = dict(elem.attrib)
                                locs = [dict(loc.attrib) for loc in elem.findall("Location")]
                                if locs:
                                    d_dict["Location"] = locs
                                dirs.append(d_dict)
                                children.append(d_dict)
                            else:
                                item_dict = dict(elem.attrib)
                                media_elems = elem.findall("Media")
                                if media_elems:
                                    media_list = []
                                    for m_el in media_elems:
                                        m_dict = dict(m_el.attrib)
                                        part_elems = m_el.findall("Part")
                                        if part_elems:
                                            part_list = []
                                            for p_el in part_elems:
                                                p_dict = dict(p_el.attrib)
                                                stream_elems = p_el.findall("Stream")
                                                if stream_elems:
                                                    p_dict["Stream"] = [dict(s_el.attrib) for s_el in stream_elems]
                                                part_list.append(p_dict)
                                            m_dict["Part"] = part_list
                                        media_list.append(m_dict)
                                    item_dict["Media"] = media_list
                                for tag_key in ("Genre", "Director", "Writer", "Producer", "Role"):
                                    tag_elems = elem.findall(tag_key)
                                    if tag_elems:
                                        item_dict[tag_key] = [dict(t_el.attrib) for t_el in tag_elems]
                                children.append(item_dict)
                        res["Metadata"] = children
                        if dirs:
                            res["Directory"] = dirs
                        if hubs:
                            res["Hub"] = hubs
                        if accounts:
                            res["Account"] = accounts
                        return res
        except Exception:
            return {}
        return {}

    async def _fetch_plex_items(self, query_path: str) -> list[dict[str, Any]]:
        container = await self._fetch_plex_container(query_path)
        metadata = container.get("Metadata") or container.get("Video") or []
        if isinstance(metadata, dict):
            return [metadata]
        if isinstance(metadata, list):
            return [m for m in metadata if isinstance(m, dict)]
        return []

    async def get_user_account_id(self, force_refresh: bool = False) -> str | None:
        """Resolve and cache the numeric Plex accountID matching PLEX_USER via /accounts."""
        if not self.is_configured or not self.plex_user:
            return None
        if self.plex_user.isdigit():
            return self.plex_user

        now = time.time()
        if not force_refresh and self._user_account_id is not None:
            if (now - self._user_account_cached_at) < self.section_cache_ttl:
                return self._user_account_id

        async with self._account_lock:
            now = time.time()
            if not force_refresh and self._user_account_id is not None:
                if (now - self._user_account_cached_at) < self.section_cache_ttl:
                    return self._user_account_id

            container = await self._fetch_plex_container("/accounts")
            accounts = container.get("Account") or container.get("Metadata") or []
            if isinstance(accounts, dict):
                accounts = [accounts]
            elif not isinstance(accounts, list):
                accounts = []

            target = self.plex_user.lower()
            for acc in accounts:
                if not isinstance(acc, dict):
                    continue
                acc_id = str(acc.get("id") or "").strip()
                acc_name = str(acc.get("name") or "").strip().lower()
                if acc_id and (acc_name == target or acc_id.lower() == target):
                    self._user_account_id = acc_id
                    self._user_account_cached_at = time.time()
                    return self._user_account_id

            return None

    async def get_music_section_id(self, force_refresh: bool = False) -> str | None:
        """
        Resolve and cache the Plex library section ID for the configured music library
        (defaults to "Music"). If the library is not found or not configured, returns None.
        """
        if not self.is_configured or not self.plex_music_library:
            return None

        now = time.time()
        if not force_refresh and self._music_section_id is not None:
            if (now - self._music_section_cached_at) < self.section_cache_ttl:
                return self._music_section_id

        async with self._section_lock:
            now = time.time()
            if not force_refresh and self._music_section_id is not None:
                if (now - self._music_section_cached_at) < self.section_cache_ttl:
                    return self._music_section_id

            container = await self._fetch_plex_container("/library/sections")
            dirs = container.get("Directory") or container.get("Metadata") or []
            if isinstance(dirs, dict):
                dirs = [dirs]
            elif not isinstance(dirs, list):
                dirs = []

            target = self.plex_music_library.lower()
            matched_key: str | None = None
            fallback_artist_key: str | None = None

            for d in dirs:
                if not isinstance(d, dict):
                    continue
                title = str(d.get("title") or "").strip().lower()
                key = str(d.get("key") or "").strip()
                sec_type = str(d.get("type") or "").strip().lower()

                if title == target or key == target:
                    matched_key = key
                    break

                if fallback_artist_key is None and sec_type == "artist":
                    fallback_artist_key = key

            resolved_key = matched_key or (fallback_artist_key if target == "music" else None)
            if resolved_key:
                self._music_section_id = resolved_key
                self._music_section_cached_at = time.time()
                return self._music_section_id

            return None

    async def get_music_section_locations(self) -> list[str]:
        """Return the root storage paths (Location) configured for the Plex music library."""
        if not self.is_configured:
            return []
        sec_id = await self.get_music_section_id()
        container = await self._fetch_plex_container("/library/sections")
        dirs = container.get("Directory") or container.get("Metadata") or []
        if isinstance(dirs, dict):
            dirs = [dirs]
        elif not isinstance(dirs, list):
            dirs = []

        locations: list[str] = []
        for d in dirs:
            if not isinstance(d, dict):
                continue
            k = str(d.get("key") or "").strip()
            title = str(d.get("title") or "").strip().lower()
            if (sec_id and k == str(sec_id)) or (self.plex_music_library and title == self.plex_music_library.lower()):
                raw_locs = d.get("Location") or []
                if isinstance(raw_locs, dict):
                    raw_locs = [raw_locs]
                for loc in raw_locs:
                    if isinstance(loc, dict) and loc.get("path"):
                        locations.append(str(loc["path"]))
                    elif isinstance(loc, str) and loc:
                        locations.append(loc)
        return locations

    async def browse_folders(
        self,
        folder_key: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """
        Browse the folder structure of the music library via Plex's /library/sections/{id}/folder endpoint.
        Returns root locations, current folder title, subdirectories, and media files.
        """
        if not self.is_configured:
            return {
                "configured": False,
                "error": "Plex is not configured.",
                "locations": [],
                "directories": [],
                "files": [],
            }

        sec_id = await self.get_music_section_id()
        if not sec_id:
            return {
                "configured": True,
                "error": f"Music library section '{self.plex_music_library}' not found.",
                "locations": [],
                "directories": [],
                "files": [],
            }

        locations = await self.get_music_section_locations()

        query_path = f"/library/sections/{sec_id}/folder"
        if folder_key:
            fk_str = str(folder_key).strip()
            if "parent=" in fk_str:
                parsed_qs = urllib.parse.parse_qs(urllib.parse.urlparse(fk_str).query)
                fk_clean = parsed_qs.get("parent", [fk_str])[0]
            else:
                fk_clean = fk_str
            clean_key = urllib.parse.quote(fk_clean)
            query_path = f"{query_path}?parent={clean_key}"

        container = await self._fetch_plex_container(query_path)
        title1 = container.get("title1") or "Music"
        title2 = container.get("title2") or ""

        # Extract subdirectories
        raw_dirs = container.get("Directory") or []
        if isinstance(raw_dirs, dict):
            raw_dirs = [raw_dirs]
        elif not isinstance(raw_dirs, list):
            raw_dirs = []

        directories: list[dict[str, Any]] = []
        for d in raw_dirs:
            if not isinstance(d, dict):
                continue
            raw_k = str(d.get("key") or "")
            if "parent=" in raw_k:
                parsed_qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_k).query)
                k_val = parsed_qs.get("parent", [raw_k])[0]
            else:
                k_val = raw_k
            title = str(d.get("title") or "Untitled Folder")
            fast_key = str(d.get("fastKey") or "")
            directories.append({
                "key": k_val,
                "title": title,
                "fast_key": fast_key or None,
            })

        # Extract files/tracks in this directory
        raw_meta = container.get("Metadata") or []
        if isinstance(raw_meta, dict):
            raw_meta = [raw_meta]
        elif not isinstance(raw_meta, list):
            raw_meta = []

        files: list[dict[str, Any]] = []
        for m in raw_meta:
            if not isinstance(m, dict):
                continue
            audio_info = self._extract_audio_stream_info_json(m)
            track_dict = self._extract_track_dict(m, state="stopped")
            track_dict.update(audio_info)
            files.append({
                "rating_key": track_dict.get("rating_key"),
                "title": track_dict.get("title"),
                "artist": track_dict.get("artist"),
                "album": track_dict.get("album"),
                "duration_ms": track_dict.get("duration_ms"),
                "audio_quality": track_dict.get("audio_quality"),
                "file_path": track_dict.get("file_path"),
                "file_name": track_dict.get("file_name"),
                "file_size": track_dict.get("file_size"),
            })

        return {
            "configured": True,
            "section_id": sec_id,
            "title1": title1,
            "title2": title2,
            "folder_key": folder_key,
            "locations": locations,
            "directories": directories[:limit],
            "total_directories": len(directories),
            "files": files[:limit],
            "total_files": len(files),
        }

    async def _fetch_recent_track_from_plex(self) -> dict[str, Any] | None:
        """Fallback to fetch the most recently played track from Plex if no session is active."""
        sec_id = await self.get_music_section_id()
        base_path = f"/library/sections/{sec_id}/all" if sec_id else "/library/all"
        items = await self._fetch_plex_items(
            f"{base_path}?type=10&sort=lastViewedAt:desc&lastViewedAt>>=0"
            "&X-Plex-Container-Start=0&X-Plex-Container-Size=5"
        )
        for item in items:
            sec_title = str(item.get("librarySectionTitle") or "")
            item_sec_id = str(item.get("librarySectionID") or "")
            if not self._matches_section(sec_title, item_sec_id):
                continue
            track = self._extract_track_dict(item, state="stopped")
            track.update(self._extract_audio_stream_info_json(item))
            return track
        return None

    def _format_public_track(self, raw_track: dict[str, Any], base_url: str = "", elapsed_sec: float = 0.0, state: str = "stopped") -> dict[str, Any]:
        track = dict(raw_track)
        thumb_path = track.pop("thumb_path", "")
        cover_version = track.pop("cover_version", "")
        if cover_version and thumb_path:
            self._register_thumb(cover_version, thumb_path)

        duration_ms = int(track.get("duration_ms", 0) or 0)
        progress_ms = int(track.get("progress_ms", 0) or 0)
        if state == "playing" and elapsed_sec > 0:
            progress_ms = progress_ms + int(elapsed_sec * 1000)
            if duration_ms > 0:
                progress_ms = min(duration_ms, progress_ms)
            track["progress_ms"] = progress_ms
            track["progress_percent"] = (
                round((progress_ms / duration_ms) * 100, 2) if duration_ms > 0 else 0.0
            )

        if thumb_path and cover_version:
            prefix = base_url.rstrip("/") if base_url else ""
            track["cover_url"] = f"{prefix}/api/plex/cover?v={cover_version}"
        else:
            track["cover_url"] = None

        return track

    def _format_public_response(
        self,
        internal_state: dict[str, Any],
        base_url: str = "",
        elapsed_sec: float = 0.0,
    ) -> dict[str, Any]:
        is_playing = bool(internal_state.get("is_playing", False))
        state = str(internal_state.get("state", "stopped"))
        raw_track = internal_state.get("track")

        if not raw_track:
            return {
                "configured": self.is_configured,
                "is_playing": False,
                "state": "stopped",
                "track": None,
            }

        track = self._format_public_track(
            raw_track,
            base_url=base_url,
            elapsed_sec=elapsed_sec,
            state=state,
        )

        return {
            "configured": self.is_configured,
            "is_playing": is_playing,
            "state": state,
            "track": track,
        }

    async def get_now_playing(self, base_url: str = "") -> dict[str, Any]:
        if not self.is_configured:
            return {
                "configured": False,
                "is_playing": False,
                "state": "stopped",
                "track": None,
            }

        now = time.time()
        if self._cached_payload is not None and (now - self._cached_at) < self.cache_ttl:
            return self._format_public_response(
                self._cached_payload,
                base_url=base_url,
                elapsed_sec=max(0.0, now - self._cached_at),
            )

        async with self._lock:
            now = time.time()
            if self._cached_payload is not None and (now - self._cached_at) < self.cache_ttl:
                return self._format_public_response(
                    self._cached_payload,
                    base_url=base_url,
                    elapsed_sec=max(0.0, now - self._cached_at),
                )

            # Ensure music section ID is resolved for session filtering
            await self.get_music_section_id()

            active_tracks: list[dict[str, Any]] = []
            session = await self._get_http_session()
            sessions_url = f"{self.plex_url}/status/sessions"

            try:
                async with session.get(sessions_url, headers=self._plex_headers()) as resp:
                    if resp.status == 200:
                        content_type = resp.headers.get("Content-Type", "").lower()
                        if "json" in content_type:
                            data = await resp.json()
                            active_tracks = self._parse_json_sessions(data)
                        else:
                            text = await resp.text()
                            try:
                                data = json.loads(text)
                                active_tracks = self._parse_json_sessions(data)
                            except Exception:
                                active_tracks = self._parse_xml_sessions(text)
            except Exception:
                active_tracks = []

            if active_tracks:
                active_tracks.sort(
                    key=lambda t: self._state_priority(t.get("state", "")),
                    reverse=True,
                )
                chosen = active_tracks[0]
                state = chosen.get("state", "playing")
                is_playing = state in ("playing", "buffering")

                if chosen.get("thumb_path"):
                    self._current_thumb_path = chosen["thumb_path"]

                last_snapshot = dict(chosen)
                last_snapshot["last_played_at"] = int(time.time())
                self._last_played = last_snapshot
                if chosen.get("rating_key") and chosen["rating_key"] != self._last_persisted_key:
                    self._last_persisted_key = chosen["rating_key"]
                    self._save_last_played(last_snapshot)

                self._cached_payload = {
                    "is_playing": is_playing,
                    "state": state,
                    "track": chosen,
                }
            else:
                if self._last_played is None and not self._history_checked:
                    self._history_checked = True
                    recent = await self._fetch_recent_track_from_plex()
                    if recent:
                        self._last_played = recent
                        if recent.get("thumb_path"):
                            self._current_thumb_path = recent["thumb_path"]
                        self._save_last_played(recent)

                idle_track = None
                if self._last_played:
                    idle_track = dict(self._last_played)
                    idle_track["state"] = "stopped"
                    idle_track["progress_ms"] = 0
                    idle_track["progress_percent"] = 0.0
                    if idle_track.get("thumb_path"):
                        self._current_thumb_path = idle_track["thumb_path"]

                self._cached_payload = {
                    "is_playing": False,
                    "state": "stopped",
                    "track": idle_track,
                }

            self._cached_at = time.time()
            return self._format_public_response(self._cached_payload, base_url=base_url)

    async def get_crate_data(self, base_url: str = "") -> dict[str, Any]:
        """Fetch Recently Played tracks and Top Rotation albums/tracks from Plex."""
        if not self.is_configured:
            return {
                "configured": False,
                "recent_tracks": [],
                "top_albums": [],
            }

        now = time.time()
        if self._cached_crate is None or (now - self._cached_crate_at) >= self.crate_cache_ttl:
            async with self._crate_lock:
                now = time.time()
                if self._cached_crate is None or (now - self._cached_crate_at) >= self.crate_cache_ttl:
                    sec_id = await self.get_music_section_id()
                    base_path = f"/library/sections/{sec_id}/all" if sec_id else "/library/all"
                    recent_raw, top_albums_raw = await asyncio.gather(
                        self._fetch_plex_items(
                            f"{base_path}?type=10&sort=lastViewedAt:desc&lastViewedAt>>=0"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=12"
                        ),
                        self._fetch_plex_items(
                            f"{base_path}?type=9&sort=viewCount:desc,lastViewedAt:desc&viewCount>>=0"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=8"
                        ),
                    )

                    recent_tracks: list[dict[str, Any]] = []
                    for item in recent_raw:
                        sec_title = str(item.get("librarySectionTitle") or "")
                        item_sec_id = str(item.get("librarySectionID") or "")
                        if not self._matches_section(sec_title, item_sec_id):
                            continue
                        t = self._extract_track_dict(item, state="stopped")
                        t.update(self._extract_audio_stream_info_json(item))
                        recent_tracks.append(t)

                    top_albums: list[dict[str, Any]] = []
                    for item in top_albums_raw:
                        sec_title = str(item.get("librarySectionTitle") or "")
                        item_sec_id = str(item.get("librarySectionID") or "")
                        if not self._matches_section(sec_title, item_sec_id):
                            continue
                        top_albums.append(self._extract_album_dict(item))

                    # Fallback: if Plex has no album-level viewCounts, derive top rotation from top tracks
                    if not top_albums:
                        top_tracks_raw = await self._fetch_plex_items(
                            f"{base_path}?type=10&sort=viewCount:desc,lastViewedAt:desc&viewCount>>=0"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=24"
                        )
                        seen_albums: set[str] = set()
                        for item in top_tracks_raw:
                            sec_title = str(item.get("librarySectionTitle") or "")
                            item_sec_id = str(item.get("librarySectionID") or "")
                            if not self._matches_section(sec_title, item_sec_id):
                                continue
                            t = self._extract_track_dict(item, state="stopped")
                            album_key = f"{t.get('album') or t.get('title')}:{t.get('album_artist')}"
                            if album_key in seen_albums:
                                continue
                            seen_albums.add(album_key)
                            top_albums.append({
                                "rating_key": t.get("rating_key", ""),
                                "title": t.get("album") or t.get("title", "Untitled"),
                                "artist": t.get("album_artist") or t.get("artist", "Unknown Artist"),
                                "year": t.get("year"),
                                "view_count": t.get("view_count", 0),
                                "last_played_at": t.get("last_played_at"),
                                "thumb_path": t.get("thumb_path", ""),
                                "cover_version": t.get("cover_version", ""),
                            })
                            if len(top_albums) >= 8:
                                break

                    self._cached_crate = {
                        "recent_tracks": recent_tracks,
                        "top_albums": top_albums,
                    }
                    self._cached_crate_at = time.time()

        prefix = base_url.rstrip("/") if base_url else ""
        formatted_recent = [
            self._format_public_track(t, base_url=base_url, state="stopped")
            for t in (self._cached_crate or {}).get("recent_tracks", [])
        ]

        formatted_top = []
        for alb in (self._cached_crate or {}).get("top_albums", []):
            a_copy = dict(alb)
            thumb_path = a_copy.pop("thumb_path", "")
            cover_version = a_copy.pop("cover_version", "")
            if cover_version and thumb_path:
                self._register_thumb(cover_version, thumb_path)
                a_copy["cover_url"] = f"{prefix}/api/plex/cover?v={cover_version}"
            else:
                a_copy["cover_url"] = None
            formatted_top.append(a_copy)

        return {
            "configured": True,
            "recent_tracks": formatted_recent,
            "top_albums": formatted_top,
        }

    async def get_album_details(self, rating_key: str, base_url: str = "") -> dict[str, Any] | None:
        """Fetch album metadata and its tracklist from Plex."""
        clean_key = self._normalize_key(rating_key)
        if not clean_key or not self.is_configured:
            return None

        if not clean_key.isdigit():
            found = await self.search_library(clean_key, media_type="album", limit=1)
            if found and found[0].get("rating_key"):
                clean_key = str(found[0]["rating_key"])
            else:
                return None

        now = time.time()
        if clean_key in self._album_cache:
            cached_at, cached_data = self._album_cache[clean_key]
            if (now - cached_at) < self.album_cache_ttl:
                self._album_cache.move_to_end(clean_key)
                data_copy = dict(cached_data)
                cover_ver = data_copy.get("_cover_version")
                if cover_ver:
                    prefix = base_url.rstrip("/") if base_url else ""
                    data_copy["cover_url"] = f"{prefix}/api/plex/cover?v={cover_ver}"
                return data_copy

        album_items, track_items = await asyncio.gather(
            self._fetch_plex_items(f"/library/metadata/{clean_key}"),
            self._fetch_plex_items(f"/library/metadata/{clean_key}/children"),
        )

        if not album_items and not track_items:
            return None

        album_raw = album_items[0] if album_items else {}
        sec_title = str(album_raw.get("librarySectionTitle") or "")
        item_sec_id = str(album_raw.get("librarySectionID") or "")
        if not self._matches_section(sec_title, item_sec_id):
            return None
        item_type = str(album_raw.get("type") or "").lower()
        if item_type == "track":
            parent_key = str(album_raw.get("parentRatingKey") or "").strip()
            if parent_key and parent_key != clean_key:
                return await self.get_album_details(parent_key, base_url=base_url)

        title = album_raw.get("title") or "Untitled Album"
        artist = (
            album_raw.get("parentTitle")
            or album_raw.get("grandparentTitle")
            or album_raw.get("originalTitle")
            or "Unknown Artist"
        )
        year = album_raw.get("year")
        summary = album_raw.get("summary") or ""
        view_count = int(album_raw.get("viewCount") or 0)
        last_played_at = album_raw.get("lastViewedAt")
        studio = album_raw.get("studio") or ""

        genres: list[str] = []
        raw_genres = album_raw.get("Genre") or []
        if isinstance(raw_genres, list):
            for g in raw_genres:
                if isinstance(g, dict) and g.get("tag"):
                    genres.append(str(g["tag"]))
                elif isinstance(g, str):
                    genres.append(g)

        thumb_path = self._sanitize_thumb_path(str(album_raw.get("thumb") or ""))
        cover_version = self._cover_version_key(clean_key, thumb_path) if thumb_path else ""
        if cover_version and thumb_path:
            self._register_thumb(cover_version, thumb_path)

        prefix = base_url.rstrip("/") if base_url else ""
        cover_url = f"{prefix}/api/plex/cover?v={cover_version}" if cover_version else None

        tracks: list[dict[str, Any]] = []
        total_duration_ms = 0
        formats_set: set[str] = set()

        for idx, t_raw in enumerate(track_items, start=1):
            t_num = int(t_raw.get("index") or t_raw.get("trackNumber") or idx)
            t_title = t_raw.get("title") or f"Track {t_num}"
            t_artist = (
                t_raw.get("originalTitle")
                or t_raw.get("grandparentTitle")
                or t_raw.get("parentTitle")
                or artist
            )
            dur = int(t_raw.get("duration") or 0)
            total_duration_ms += dur
            t_plays = int(t_raw.get("viewCount") or 0)

            audio_info = self._extract_audio_stream_info_json(t_raw)
            if audio_info.get("audio_quality"):
                formats_set.add(audio_info["audio_quality"])

            t_file = audio_info.get("file_path") or str(t_raw.get("file") or "").strip() or None

            tracks.append({
                "rating_key": str(t_raw.get("ratingKey") or ""),
                "index": t_num,
                "title": t_title,
                "artist": t_artist,
                "duration_ms": dur,
                "view_count": t_plays,
                "audio_codec": audio_info.get("audio_codec"),
                "audio_quality": audio_info.get("audio_quality"),
                "file_path": t_file,
                "file_name": os.path.basename(t_file) if t_file else None,
                "folder_path": os.path.dirname(t_file) if t_file else None,
                "file_size": audio_info.get("file_size"),
            })

        tracks.sort(key=lambda t: t.get("index", 0))

        album_folder = None
        for t in tracks:
            if t.get("file_path"):
                album_folder = os.path.dirname(t["file_path"])
                break

        # Best overall audio format label
        best_quality = ""
        if formats_set:
            sorted_formats = sorted(
                list(formats_set),
                key=lambda f: (1 if "FLAC" in f else 0, 1 if "24-bit" in f else 0),
                reverse=True,
            )
            best_quality = sorted_formats[0]

        # Resolve YouTube Music and Qobuz links for the album
        youtube_music_url, qobuz_url = await asyncio.gather(
            self._lookup_youtube_music_url(title, artist, kind="album"),
            self._lookup_qobuz_url(title, artist, kind="album"),
        )

        artist_rating_key = str(
            album_raw.get("parentRatingKey")
            or (track_items[0].get("grandparentRatingKey") if track_items else "")
            or ""
        )

        result = {
            "rating_key": clean_key,
            "artist_rating_key": artist_rating_key,
            "title": title,
            "artist": artist,
            "year": year,
            "summary": summary,
            "genres": genres,
            "studio": studio,
            "folder_path": album_folder,
            "view_count": view_count,
            "last_played_at": last_played_at,
            "cover_url": cover_url,
            "_cover_version": cover_version,
            "track_count": len(tracks),
            "total_duration_ms": total_duration_ms,
            "audio_quality": best_quality,
            "youtube_url": youtube_music_url,
            "youtube_music_url": youtube_music_url,
            "qobuz_url": qobuz_url,
            "tracks": tracks,
        }

        self._album_cache[clean_key] = (time.time(), result)
        self._album_cache.move_to_end(clean_key)
        while len(self._album_cache) > 500:
            self._album_cache.popitem(last=False)

        return result

    async def get_artist_details(self, rating_key: str, base_url: str = "") -> dict[str, Any] | None:
        """Fetch artist profile, albums (discography), and top tracks from Plex."""
        clean_key = self._normalize_key(rating_key)
        if not clean_key or not self.is_configured:
            return None

        if not clean_key.isdigit():
            found = await self.search_library(clean_key, media_type="artist", limit=1)
            if found and found[0].get("rating_key"):
                clean_key = str(found[0]["rating_key"])
            else:
                return None

        now = time.time()
        if clean_key in self._artist_cache:
            cached_at, cached_data = self._artist_cache[clean_key]
            if (now - cached_at) < self.artist_cache_ttl:
                self._artist_cache.move_to_end(clean_key)
                data_copy = dict(cached_data)
                prefix = base_url.rstrip("/") if base_url else ""
                avatar_ver = data_copy.get("_avatar_version")
                backdrop_ver = data_copy.get("_backdrop_version")
                if avatar_ver:
                    data_copy["avatar_url"] = f"{prefix}/api/plex/cover?v={avatar_ver}"
                if backdrop_ver:
                    data_copy["backdrop_url"] = f"{prefix}/api/plex/cover?v={backdrop_ver}"
                if "albums" in data_copy:
                    formatted_albums = []
                    for a in data_copy["albums"]:
                        ac = dict(a)
                        aver = ac.get("_cover_version")
                        if aver:
                            ac["cover_url"] = f"{prefix}/api/plex/cover?v={aver}"
                        formatted_albums.append(ac)
                    data_copy["albums"] = formatted_albums
                if "singles" in data_copy:
                    formatted_singles = []
                    for s in data_copy["singles"]:
                        sc = dict(s)
                        sver = sc.get("_cover_version")
                        if sver:
                            sc["cover_url"] = f"{prefix}/api/plex/cover?v={sver}"
                        formatted_singles.append(sc)
                    data_copy["singles"] = formatted_singles
                return data_copy

        sec_id = await self.get_music_section_id()

        gather_coros = [
            self._fetch_plex_items(f"/library/metadata/{clean_key}"),
            self._fetch_plex_items(f"/library/metadata/{clean_key}/children"),
            self._fetch_plex_items(f"/library/metadata/{clean_key}/allLeaves"),
            self._fetch_plex_container(f"/library/metadata/{clean_key}/hubs"),
        ]
        if sec_id:
            gather_coros.append(
                self._fetch_plex_items(f"/library/sections/{sec_id}/all?type=9&artist.id={clean_key}")
            )

        gathered = await asyncio.gather(*gather_coros)
        artist_items = gathered[0]
        album_items = gathered[1]
        track_items = gathered[2]
        hubs_container = gathered[3] if len(gathered) > 3 and isinstance(gathered[3], dict) else {}
        section_album_items = gathered[4] if len(gathered) > 4 and isinstance(gathered[4], list) else []

        if not artist_items and not album_items and not track_items and not section_album_items:
            return None

        artist_raw = artist_items[0] if artist_items else {}
        sec_title = str(artist_raw.get("librarySectionTitle") or "")
        item_sec_id = str(artist_raw.get("librarySectionID") or "")
        if not self._matches_section(sec_title, item_sec_id):
            return None
        item_type = str(artist_raw.get("type") or "").lower()
        if item_type == "album":
            parent_key = str(artist_raw.get("parentRatingKey") or "").strip()
            if parent_key and parent_key != clean_key:
                return await self.get_artist_details(parent_key, base_url=base_url)
        elif item_type == "track":
            grandparent_key = str(artist_raw.get("grandparentRatingKey") or "").strip()
            if grandparent_key and grandparent_key != clean_key:
                return await self.get_artist_details(grandparent_key, base_url=base_url)

        name = artist_raw.get("title") or "Unknown Artist"
        summary = artist_raw.get("summary") or ""

        genres: list[str] = []
        raw_genres = artist_raw.get("Genre") or []
        if isinstance(raw_genres, list):
            for g in raw_genres:
                if isinstance(g, dict) and g.get("tag"):
                    genres.append(str(g["tag"]))
                elif isinstance(g, str):
                    genres.append(g)

        countries: list[str] = []
        raw_countries = artist_raw.get("Country") or []
        if isinstance(raw_countries, list):
            for c in raw_countries:
                if isinstance(c, dict) and c.get("tag"):
                    countries.append(str(c["tag"]))
                elif isinstance(c, str):
                    countries.append(c)

        prefix = base_url.rstrip("/") if base_url else ""

        # Artist avatar
        avatar_thumb = self._sanitize_thumb_path(str(artist_raw.get("thumb") or ""))
        avatar_version = self._cover_version_key(clean_key, avatar_thumb) if avatar_thumb else ""
        if avatar_version and avatar_thumb:
            self._register_thumb(avatar_version, avatar_thumb)
        avatar_url = f"{prefix}/api/plex/cover?v={avatar_version}" if avatar_version else None

        # Artist backdrop art
        art_path = self._sanitize_thumb_path(str(artist_raw.get("art") or ""))
        art_version = self._cover_version_key(f"art_{clean_key}", art_path) if art_path else ""
        if art_version and art_path:
            self._register_thumb(art_version, art_path)
        backdrop_url = f"{prefix}/api/plex/cover?v={art_version}" if art_version else None

        # Tracks & Statistics
        all_tracks: list[dict[str, Any]] = []
        track_count_by_album: dict[str, int] = defaultdict(int)
        plays_by_album: dict[str, int] = defaultdict(int)
        album_meta_from_tracks: dict[str, dict[str, Any]] = {}
        total_plays = 0
        total_duration_ms = 0

        for t_raw in track_items:
            t_key = str(t_raw.get("ratingKey") or "")
            t_title = t_raw.get("title") or "Untitled Track"
            t_album = t_raw.get("parentTitle") or ""
            t_album_key = str(t_raw.get("parentRatingKey") or "")
            dur = int(t_raw.get("duration") or 0)
            total_duration_ms += dur
            t_plays = int(t_raw.get("viewCount") or 0)
            total_plays += t_plays

            if t_album_key:
                track_count_by_album[t_album_key] += 1
                plays_by_album[t_album_key] += t_plays
                if t_album_key not in album_meta_from_tracks:
                    album_meta_from_tracks[t_album_key] = {
                        "ratingKey": t_album_key,
                        "title": t_album or "Untitled Release",
                        "year": t_raw.get("parentYear") or t_raw.get("year"),
                        "thumb": t_raw.get("parentThumb"),
                    }

            audio_info = self._extract_audio_stream_info_json(t_raw)
            t_file = audio_info.get("file_path") or str(t_raw.get("file") or "").strip() or None
            all_tracks.append({
                "rating_key": t_key,
                "title": t_title,
                "album": t_album,
                "album_rating_key": t_album_key,
                "duration_ms": dur,
                "view_count": t_plays,
                "audio_codec": audio_info.get("audio_codec"),
                "audio_quality": audio_info.get("audio_quality"),
                "file_path": t_file,
                "file_name": os.path.basename(t_file) if t_file else None,
                "folder_path": os.path.dirname(t_file) if t_file else None,
            })

        # Top Tracks sorted by plays descending
        all_tracks.sort(key=lambda t: t.get("view_count", 0), reverse=True)
        top_tracks = all_tracks[:10]

        artist_folders = set()
        for t in all_tracks:
            fp = t.get("file_path")
            if fp:
                alb_dir = os.path.dirname(fp)
                art_dir = os.path.dirname(alb_dir)
                if art_dir:
                    artist_folders.add(art_dir)

        # Parse Hubs if available
        hub_albums: list[dict[str, Any]] = []
        hub_singles: list[dict[str, Any]] = []
        hubs = hubs_container.get("Hub") or []
        if isinstance(hubs, dict):
            hubs = [hubs]
        for hub in hubs:
            if not isinstance(hub, dict):
                continue
            h_id = str(hub.get("hubIdentifier") or hub.get("context") or "").lower()
            h_title = str(hub.get("title") or "").lower()
            meta = hub.get("Metadata") or []
            if isinstance(meta, dict):
                meta = [meta]
            if not isinstance(meta, list):
                continue
            valid_items = [m for m in meta if isinstance(m, dict)]
            if any(term in h_id or term in h_title for term in ("single", "ep")):
                hub_singles.extend(valid_items)
            elif any(term in h_id or term in h_title for term in ("album", "discography")):
                hub_albums.extend(valid_items)

        def _is_single_or_ep(t_title: str) -> bool:
            low = t_title.lower().strip()
            return (
                low.endswith(" - ep")
                or low.endswith(" (ep)")
                or low.endswith(" [ep]")
                or low.endswith(" ep")
                or low == "ep"
                or low.endswith(" - single")
                or low.endswith(" (single)")
                or low.endswith(" [single]")
                or low.endswith(" single")
                or low == "single"
                or " - ep - " in low
                or " - single - " in low
                or " [single]" in low
                or " (single)" in low
            )

        # Separate items into Albums vs Singles & EPs
        seen_album_keys: set[str] = set()
        seen_single_keys: set[str] = set()
        resolved_albums: list[dict[str, Any]] = []
        resolved_singles: list[dict[str, Any]] = []

        # 1. Process hub singles first (authoritative from Plex)
        for s in hub_singles:
            k = str(s.get("ratingKey") or "")
            if k and k not in seen_single_keys:
                seen_single_keys.add(k)
                resolved_singles.append(s)

        # 2. Process album_items (from /children) & hub_albums
        for alb in (hub_albums + album_items):
            k = str(alb.get("ratingKey") or "")
            if not k or k in seen_album_keys or k in seen_single_keys:
                continue
            title = str(alb.get("title") or "")
            if _is_single_or_ep(title):
                seen_single_keys.add(k)
                resolved_singles.append(alb)
            else:
                seen_album_keys.add(k)
                resolved_albums.append(alb)

        # 3. Process section_album_items and album_meta_from_tracks
        additional_candidates: list[dict[str, Any]] = []
        cand_keys: set[str] = set()
        for cand in section_album_items + list(album_meta_from_tracks.values()):
            k = str(cand.get("ratingKey") or "")
            if k and k not in cand_keys and k not in seen_album_keys and k not in seen_single_keys:
                cand_keys.add(k)
                additional_candidates.append(cand)

        had_studio_albums = bool(resolved_albums)
        for cand in additional_candidates:
            k = str(cand.get("ratingKey") or "")
            title = str(cand.get("title") or "")
            t_count = int(cand.get("leafCount") or 0) or track_count_by_album.get(k, 0)
            if _is_single_or_ep(title):
                seen_single_keys.add(k)
                resolved_singles.append(cand)
            elif had_studio_albums:
                # Plex /children only returns studio albums; missing ones are Singles/EPs
                seen_single_keys.add(k)
                resolved_singles.append(cand)
            else:
                # If no studio albums were returned by /children, releases with 6+ tracks may be albums
                if t_count >= 6:
                    seen_album_keys.add(k)
                    resolved_albums.append(cand)
                else:
                    seen_single_keys.add(k)
                    resolved_singles.append(cand)

        # Albums formatting
        albums: list[dict[str, Any]] = []
        for alb in resolved_albums:
            a_key = str(alb.get("ratingKey") or "")
            a_thumb = self._sanitize_thumb_path(str(alb.get("thumb") or ""))
            a_ver = self._cover_version_key(a_key, a_thumb) if a_thumb else ""
            if a_ver and a_thumb:
                self._register_thumb(a_ver, a_thumb)
            a_cover = f"{prefix}/api/plex/cover?v={a_ver}" if a_ver else None

            a_track_count = int(alb.get("leafCount") or 0) or track_count_by_album.get(a_key, 0)
            a_plays = max(int(alb.get("viewCount") or 0), plays_by_album.get(a_key, 0))

            albums.append({
                "rating_key": a_key,
                "title": alb.get("title") or "Untitled Album",
                "year": alb.get("year"),
                "view_count": a_plays,
                "track_count": a_track_count,
                "cover_url": a_cover,
                "_cover_version": a_ver,
            })

        albums.sort(key=lambda a: (a.get("year") or 0, a.get("view_count") or 0), reverse=True)

        # Singles & EPs formatting
        singles: list[dict[str, Any]] = []
        for s in resolved_singles:
            s_key = str(s.get("ratingKey") or "")
            s_thumb = self._sanitize_thumb_path(str(s.get("thumb") or ""))
            s_ver = self._cover_version_key(s_key, s_thumb) if s_thumb else ""
            if s_ver and s_thumb:
                self._register_thumb(s_ver, s_thumb)
            s_cover = f"{prefix}/api/plex/cover?v={s_ver}" if s_ver else None

            s_track_count = int(s.get("leafCount") or 0) or track_count_by_album.get(s_key, 0)
            s_plays = max(int(s.get("viewCount") or 0), plays_by_album.get(s_key, 0))

            singles.append({
                "rating_key": s_key,
                "title": s.get("title") or "Untitled Single",
                "year": s.get("year"),
                "view_count": s_plays,
                "track_count": s_track_count,
                "cover_url": s_cover,
                "_cover_version": s_ver,
            })

        singles.sort(key=lambda s: (s.get("year") or 0, s.get("view_count") or 0), reverse=True)

        # External Links
        youtube_music_url, qobuz_url = await asyncio.gather(
            self._lookup_youtube_music_artist_url(name),
            self._lookup_qobuz_url(name, name, kind="artist"),
        )

        result = {
            "rating_key": clean_key,
            "name": name,
            "summary": summary,
            "genres": genres,
            "countries": countries,
            "folder_paths": sorted(list(artist_folders)),
            "avatar_url": avatar_url,
            "backdrop_url": backdrop_url,
            "_avatar_version": avatar_version,
            "_backdrop_version": art_version,
            "total_albums": len(albums),
            "total_singles": len(singles),
            "total_tracks": len(all_tracks),
            "total_duration_ms": total_duration_ms,
            "total_plays": total_plays,
            "youtube_music_url": youtube_music_url,
            "qobuz_url": qobuz_url,
            "top_tracks": top_tracks,
            "albums": albums,
            "singles": singles,
        }

        self._artist_cache[clean_key] = (time.time(), result)
        self._artist_cache.move_to_end(clean_key)
        while len(self._artist_cache) > 300:
            self._artist_cache.popitem(last=False)

        return result

    async def get_cover_image(self, version_key: str = "") -> tuple[bytes, str] | None:
        """Fetch and cache the cover art bytes for a known version_key or the current track."""
        if not self.is_configured:
            return None

        target_thumb = ""
        clean_key = (version_key or "").strip()

        if clean_key and clean_key in self._cover_cache_map:
            cached_thumb, cached_bytes, cached_ct = self._cover_cache_map[clean_key]
            self._cover_cache_map.move_to_end(clean_key)
            return cached_bytes, cached_ct

        if clean_key and clean_key in self._known_thumbs:
            target_thumb = self._known_thumbs[clean_key]
        else:
            if not self._current_thumb_path:
                await self.get_now_playing()
            target_thumb = self._current_thumb_path

        thumb_path = self._sanitize_thumb_path(target_thumb)
        if not thumb_path:
            return None

        if not clean_key and self._cover_cache and self._cover_cache[0] == thumb_path:
            return self._cover_cache[1], self._cover_cache[2]

        for cached_k, (c_thumb, c_bytes, c_ct) in self._cover_cache_map.items():
            if c_thumb == thumb_path:
                self._cover_cache_map.move_to_end(cached_k)
                return c_bytes, c_ct

        session = await self._get_http_session()
        encoded_thumb = urllib.parse.quote(thumb_path, safe="/")
        transcode_url = (
            f"{self.plex_url}/photo/:/transcode"
            f"?width=300&height=300&minSize=1&upscale=1&url={encoded_thumb}"
        )
        direct_url = f"{self.plex_url}{thumb_path}"

        for target_url in (transcode_url, direct_url):
            try:
                async with session.get(
                    target_url,
                    headers={"X-Plex-Token": self.plex_token, "Accept": "image/*"},
                ) as resp:
                    if resp.status == 200:
                        content_type = resp.headers.get("Content-Type", "image/jpeg")
                        if not content_type.startswith("image/"):
                            content_type = "image/jpeg"
                        body = await resp.read()
                        if body:
                            cache_k = clean_key or self._cover_version_key("", thumb_path)
                            self._cover_cache = (thumb_path, body, content_type)
                            self._cover_cache_map[cache_k] = (thumb_path, body, content_type)
                            self._cover_cache_map.move_to_end(cache_k)
                            while len(self._cover_cache_map) > 60:
                                self._cover_cache_map.popitem(last=False)
                            return body, content_type
            except Exception:
                continue

        return None

    async def get_server_machine_identifier(self) -> str:
        """Fetch and cache the unique machine identifier of the Plex Media Server."""
        if self._machine_identifier:
            return self._machine_identifier
        if not self.is_configured:
            return ""

        for path in ("/identity", "/"):
            container = await self._fetch_plex_container(path)
            mid = container.get("machineIdentifier")
            if mid:
                self._machine_identifier = str(mid).strip()
                return self._machine_identifier
        return ""

    def _format_search_item(self, item: dict[str, Any], base_url: str = "") -> dict[str, Any] | None:
        raw_type = str(item.get("type", "")).lower()
        prefix = base_url.rstrip("/") if base_url else ""
        if raw_type == "track":
            t = self._extract_track_dict(item, state="stopped")
            t.update(self._extract_audio_stream_info_json(item))
            res = self._format_public_track(t, base_url=base_url, state="stopped")
            res["media_type"] = "track"
            if item.get("distance") is not None:
                try:
                    res["distance"] = round(float(item["distance"]), 4)
                except (ValueError, TypeError):
                    pass
            return res
        elif raw_type == "album":
            a = self._extract_album_dict(item)
            c_ver = a.pop("cover_version", "")
            a["cover_url"] = f"{prefix}/api/plex/cover?v={c_ver}" if c_ver else None
            a["media_type"] = "album"
            if item.get("distance") is not None:
                try:
                    a["distance"] = round(float(item["distance"]), 4)
                except (ValueError, TypeError):
                    pass
            return a
        elif raw_type == "artist":
            rating_key = str(item.get("ratingKey") or item.get("key") or "")
            title = str(item.get("title") or "Unknown Artist").strip()
            summary = str(item.get("summary") or "").strip()
            thumb_raw = item.get("thumb") or ""
            thumb_path = self._sanitize_thumb_path(str(thumb_raw))
            version_key = self._cover_version_key(rating_key, thumb_path) if thumb_path else ""
            if version_key and thumb_path:
                self._register_thumb(version_key, thumb_path)
            genres: list[str] = []
            raw_g = item.get("Genre") or []
            if isinstance(raw_g, list):
                for g in raw_g:
                    tag = g.get("tag") if isinstance(g, dict) else str(g)
                    if tag:
                        genres.append(tag)
            return {
                "rating_key": rating_key,
                "title": title,
                "summary": summary,
                "genres": genres,
                "cover_url": f"{prefix}/api/plex/cover?v={version_key}" if version_key else None,
                "media_type": "artist",
            }
        return None

    async def search_library(
        self,
        query: str,
        media_type: str = "all",
        limit: int = 15,
        base_url: str = "",
    ) -> list[dict[str, Any]]:
        """
        Search the Plex music library across tracks, albums, and artists.
        media_type can be 'all', 'track', 'album', or 'artist'.
        """
        clean_q = (query or "").strip()
        if not clean_q or not self.is_configured:
            return []

        clean_type = (media_type or "all").lower().strip()
        if clean_type not in ("all", "track", "album", "artist"):
            clean_type = "all"

        safe_limit = max(1, min(limit or 15, 50))
        encoded_q = urllib.parse.quote(clean_q)

        results: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        sec_id = await self.get_music_section_id()

        # 1. Try Hub search first
        hub_url = f"/hubs/search?query={encoded_q}&limit={safe_limit}"
        if sec_id:
            hub_url = f"{hub_url}&sectionId={sec_id}"
        hubs_container = await self._fetch_plex_container(hub_url)
        hubs = hubs_container.get("Hub") or []
        if isinstance(hubs, dict):
            hubs = [hubs]

        for hub in hubs:
            if not isinstance(hub, dict):
                continue
            hub_type = str(hub.get("type", "")).lower()
            if clean_type != "all" and hub_type != clean_type:
                continue
            if clean_type == "all" and hub_type not in ("track", "album", "artist"):
                continue
            hub_meta = hub.get("Metadata") or []
            if isinstance(hub_meta, dict):
                hub_meta = [hub_meta]
            for item in hub_meta:
                if not isinstance(item, dict):
                    continue
                sec_title = str(item.get("librarySectionTitle") or "")
                item_sec_id = str(item.get("librarySectionID") or "")
                if not self._matches_section(sec_title, item_sec_id):
                    continue
                k = str(item.get("ratingKey") or item.get("key") or "")
                if not k or k in seen_keys:
                    continue
                seen_keys.add(k)
                formatted = self._format_search_item(item, base_url=base_url)
                if formatted:
                    results.append(formatted)

        # 2. Supplementary direct library queries if Hubs returned fewer than requested
        if len(results) < safe_limit:
            base_path = f"/library/sections/{sec_id}/all" if sec_id else "/library/all"
            type_queries: list[tuple[str, str]] = []
            if clean_type in ("track", "all"):
                type_queries.append(("track", f"{base_path}?type=10&title={encoded_q}&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}"))
            if clean_type in ("album", "all"):
                type_queries.append(("album", f"{base_path}?type=9&title={encoded_q}&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}"))
            if clean_type in ("artist", "all"):
                type_queries.append(("artist", f"{base_path}?type=8&title={encoded_q}&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}"))

            if type_queries:
                fetched_batches = await asyncio.gather(
                    *(self._fetch_plex_items(path) for _, path in type_queries)
                )
                typed_lists: list[list[dict[str, Any]]] = []
                for (m_type, _), items in zip(type_queries, fetched_batches):
                    batch: list[dict[str, Any]] = []
                    for item in items:
                        sec_title = str(item.get("librarySectionTitle") or "")
                        item_sec_id = str(item.get("librarySectionID") or "")
                        if not self._matches_section(sec_title, item_sec_id):
                            continue
                        item_with_type = dict(item)
                        if "type" not in item_with_type:
                            item_with_type["type"] = m_type
                        batch.append(item_with_type)
                    typed_lists.append(batch)

                max_len = max((len(b) for b in typed_lists), default=0)
                for idx in range(max_len):
                    for batch in typed_lists:
                        if idx >= len(batch):
                            continue
                        item_with_type = batch[idx]
                        k = str(item_with_type.get("ratingKey") or item_with_type.get("key") or "")
                        if not k or k in seen_keys:
                            continue
                        seen_keys.add(k)
                        formatted = self._format_search_item(item_with_type, base_url=base_url)
                        if formatted:
                            results.append(formatted)
                        if len(results) >= safe_limit:
                            break
                    if len(results) >= safe_limit:
                        break

        return results[:safe_limit]

    def _format_library_stats(self, cached: dict[str, Any], base_url: str = "") -> dict[str, Any]:
        prefix = base_url.rstrip("/") if base_url else ""
        res_copy = dict(cached)
        formatted_recent = []
        for alb in cached.get("recently_added_albums", []):
            a_copy = dict(alb)
            ver = a_copy.pop("_cover_version", "")
            a_copy["cover_url"] = f"{prefix}/api/plex/cover?v={ver}" if ver else a_copy.get("cover_url")
            formatted_recent.append(a_copy)
        res_copy["recently_added_albums"] = formatted_recent
        return res_copy

    async def get_library_stats(self, base_url: str = "") -> dict[str, Any]:
        """
        Fetch aggregate stats for the music library: total artists, albums, tracks,
        recently added albums, top played artists, and top genres.
        Cached for 10 minutes.
        """
        if not self.is_configured:
            return {
                "configured": False,
                "library_name": self.plex_music_library,
                "section_id": None,
                "locations": [],
                "total_artists": 0,
                "total_albums": 0,
                "total_tracks": 0,
                "top_artists": [],
                "top_genres": [],
                "recently_added_albums": [],
            }

        now = time.time()
        if self._cached_library_stats is not None and (now - self._cached_library_stats_at) < self.stats_cache_ttl:
            return self._format_library_stats(self._cached_library_stats, base_url=base_url)

        async with self._stats_lock:
            now = time.time()
            if self._cached_library_stats is not None and (now - self._cached_library_stats_at) < self.stats_cache_ttl:
                return self._format_library_stats(self._cached_library_stats, base_url=base_url)

            sec_id = await self.get_music_section_id()
            base_path = f"/library/sections/{sec_id}/all" if sec_id else "/library/all"

            c_artists, c_albums, c_tracks, recent_albums_raw, top_artists_raw = await asyncio.gather(
                self._fetch_plex_container(f"{base_path}?type=8&X-Plex-Container-Start=0&X-Plex-Container-Size=0"),
                self._fetch_plex_container(f"{base_path}?type=9&X-Plex-Container-Start=0&X-Plex-Container-Size=0"),
                self._fetch_plex_container(f"{base_path}?type=10&X-Plex-Container-Start=0&X-Plex-Container-Size=0"),
                self._fetch_plex_items(f"{base_path}?type=9&sort=addedAt:desc&X-Plex-Container-Start=0&X-Plex-Container-Size=6"),
                self._fetch_plex_items(f"{base_path}?type=8&sort=viewCount:desc&viewCount>>=0&X-Plex-Container-Start=0&X-Plex-Container-Size=6"),
            )

            def _get_size(c: dict[str, Any]) -> int:
                val = c.get("totalSize") or c.get("size")
                try:
                    return int(val) if val is not None else 0
                except (ValueError, TypeError):
                    return 0

            total_artists = _get_size(c_artists)
            total_albums = _get_size(c_albums)
            total_tracks = _get_size(c_tracks)

            formatted_recent: list[dict[str, Any]] = []
            for item in recent_albums_raw:
                sec_title = str(item.get("librarySectionTitle") or "")
                item_sec_id = str(item.get("librarySectionID") or "")
                if not self._matches_section(sec_title, item_sec_id):
                    continue
                alb = self._extract_album_dict(item)
                ver = alb.pop("cover_version", "")
                alb["_cover_version"] = ver
                alb["cover_url"] = None
                formatted_recent.append(alb)

            top_artists: list[dict[str, Any]] = []
            genre_counts: dict[str, int] = {}
            for art in top_artists_raw:
                sec_title = str(art.get("librarySectionTitle") or "")
                item_sec_id = str(art.get("librarySectionID") or "")
                if not self._matches_section(sec_title, item_sec_id):
                    continue
                name = art.get("title") or "Unknown Artist"
                plays = int(art.get("viewCount") or 0)
                top_artists.append({
                    "rating_key": str(art.get("ratingKey") or ""),
                    "name": name,
                    "view_count": plays,
                })
                raw_g = art.get("Genre") or []
                if isinstance(raw_g, list):
                    for g in raw_g:
                        tag = g.get("tag") if isinstance(g, dict) else str(g)
                        if tag:
                            genre_counts[tag] = genre_counts.get(tag, 0) + 1

            top_genres = sorted(genre_counts.keys(), key=lambda g: genre_counts[g], reverse=True)[:8]

            locations = await self.get_music_section_locations()

            res = {
                "configured": True,
                "library_name": self.plex_music_library,
                "section_id": sec_id,
                "locations": locations,
                "total_artists": total_artists,
                "total_albums": total_albums,
                "total_tracks": total_tracks,
                "top_artists": top_artists,
                "top_genres": top_genres,
                "recently_added_albums": formatted_recent,
            }
            self._cached_library_stats = res
            self._cached_library_stats_at = time.time()
            return self._format_library_stats(res, base_url=base_url)

    async def get_playlists(self) -> list[dict[str, Any]]:
        """List all audio playlists on Plex."""
        if not self.is_configured:
            return []
        items = await self._fetch_plex_items("/playlists?playlistType=audio")
        playlists = []
        for p in items:
            playlists.append({
                "rating_key": str(p.get("ratingKey") or ""),
                "title": str(p.get("title") or "Untitled Playlist").strip(),
                "summary": str(p.get("summary") or "").strip(),
                "track_count": int(p.get("leafCount") or 0),
                "duration_ms": int(p.get("duration") or 0),
                "smart": bool(p.get("smart", False)),
            })
        return playlists

    async def get_playlist_details(self, rating_key: str) -> dict[str, Any] | None:
        """Fetch details and tracklist for a specific Plex audio playlist by ID or title."""
        clean_key = self._normalize_key(rating_key)
        if not clean_key or not self.is_configured:
            return None

        if not clean_key.isdigit():
            all_pl = await self.get_playlists()
            target = clean_key.lower()
            matched = next((p for p in all_pl if p["title"].lower() == target or target in p["title"].lower()), None)
            if matched:
                clean_key = matched["rating_key"]
            else:
                return None

        info_items, track_items = await asyncio.gather(
            self._fetch_plex_items(f"/playlists/{clean_key}"),
            self._fetch_plex_items(f"/playlists/{clean_key}/items"),
        )
        if not info_items and not track_items:
            return None

        p_info = info_items[0] if info_items else {}
        tracks = []
        total_dur = 0
        for idx, t_raw in enumerate(track_items, start=1):
            dur = int(t_raw.get("duration") or 0)
            total_dur += dur
            tracks.append({
                "rating_key": str(t_raw.get("ratingKey") or ""),
                "index": idx,
                "title": str(t_raw.get("title") or "Untitled Track"),
                "artist": str(t_raw.get("grandparentTitle") or t_raw.get("originalTitle") or "Unknown Artist"),
                "album": str(t_raw.get("parentTitle") or ""),
                "duration_ms": dur,
            })

        return {
            "rating_key": clean_key,
            "title": str(p_info.get("title") or "Untitled Playlist"),
            "summary": str(p_info.get("summary") or ""),
            "track_count": len(tracks),
            "duration_ms": total_dur,
            "tracks": tracks,
        }

    async def create_playlist(self, title: str, track_keys: list[str]) -> dict[str, Any] | None:
        """Create a new audio playlist on Plex."""
        clean_title = (title or "").strip()
        if not clean_title or not self.is_configured:
            return None

        valid_keys = [self._normalize_key(k) for k in track_keys if self._normalize_key(k).isdigit()]
        mid = await self.get_server_machine_identifier()
        session = await self._get_http_session()

        params = {
            "type": "audio",
            "title": clean_title,
            "smart": "0",
        }
        if valid_keys:
            keys_str = ",".join(valid_keys)
            if mid:
                params["uri"] = f"server://{mid}/com.plexapp.plugins.library/library/metadata/{keys_str}"
            else:
                params["uri"] = f"library:///directory/library/metadata/{keys_str}"

        encoded_params = urllib.parse.urlencode(params)
        url = f"{self.plex_url}/playlists?{encoded_params}"
        try:
            async with session.post(url, headers=self._plex_headers()) as resp:
                if resp.status in (200, 201):
                    content_type = resp.headers.get("Content-Type", "").lower()
                    if "json" in content_type:
                        data = await resp.json()
                        container = data.get("MediaContainer") or {}
                        meta = container.get("Metadata") or []
                        if isinstance(meta, list) and meta:
                            m0 = meta[0]
                            return {
                                "rating_key": str(m0.get("ratingKey") or ""),
                                "title": str(m0.get("title") or clean_title),
                                "track_count": int(m0.get("leafCount") or len(valid_keys)),
                            }
                    return {"title": clean_title, "track_count": len(valid_keys)}
        except Exception:
            pass
        return None

    async def add_to_playlist(self, playlist_id: str, track_keys: list[str]) -> bool:
        """Append track rating keys to an existing audio playlist."""
        clean_id = self._normalize_key(playlist_id)
        if not clean_id or not clean_id.isdigit() or not self.is_configured:
            return False
        valid_keys = [self._normalize_key(k) for k in track_keys if self._normalize_key(k).isdigit()]
        if not valid_keys:
            return False

        mid = await self.get_server_machine_identifier()
        session = await self._get_http_session()
        keys_str = ",".join(valid_keys)
        uri = (
            f"server://{mid}/com.plexapp.plugins.library/library/metadata/{keys_str}"
            if mid
            else f"library:///directory/library/metadata/{keys_str}"
        )
        encoded = urllib.parse.urlencode({"uri": uri})
        url = f"{self.plex_url}/playlists/{clean_id}/items?{encoded}"
        try:
            async with session.put(url, headers=self._plex_headers()) as resp:
                return resp.status in (200, 201, 204)
        except Exception:
            return False

    async def delete_playlist(self, playlist_id: str) -> bool:
        """Delete an audio playlist from Plex."""
        clean_id = self._normalize_key(playlist_id)
        if not clean_id or not clean_id.isdigit() or not self.is_configured:
            return False
        session = await self._get_http_session()
        url = f"{self.plex_url}/playlists/{clean_id}"
        try:
            async with session.delete(url, headers=self._plex_headers()) as resp:
                return resp.status in (200, 204)
        except Exception:
            return False

    async def rate_item(self, rating_key: str, rating: float) -> bool:
        """
        Rate an item on Plex. rating is 0 to 5 stars (or 0 to 10 scale).
        If rating <= 5, maps to Plex 2-10 (e.g. 5 stars -> 10).
        0 or negative clears the rating.
        """
        clean_id = self._normalize_key(rating_key)
        if not clean_id or not clean_id.isdigit() or not self.is_configured:
            return False

        if rating <= 0:
            plex_rating = -1
        elif rating <= 5:
            plex_rating = int(round(rating * 2))
        else:
            plex_rating = int(min(10, max(0, round(rating))))

        session = await self._get_http_session()
        params = {
            "key": clean_id,
            "identifier": "com.plexapp.plugins.library",
            "rating": str(plex_rating),
        }
        encoded = urllib.parse.urlencode(params)
        url = f"{self.plex_url}/:/rate?{encoded}"
        try:
            async with session.put(url, headers=self._plex_headers()) as resp:
                if resp.status in (200, 204):
                    self.invalidate_metadata_cache(clean_id)
                    return True
                return False
        except Exception:
            return False

    def invalidate_metadata_cache(self, rating_key: str | None = None) -> None:
        """Invalidate in-memory metadata, session, crate, stats, and artwork caches after edits."""
        self._cached_payload = None
        self._cached_at = 0.0
        self._cached_crate = None
        self._cached_crate_at = 0.0
        self._cached_library_stats = None
        self._cached_library_stats_at = 0.0
        self._album_cache.clear()
        self._artist_cache.clear()
        self._cover_cache = None
        self._cover_cache_map.clear()
        self._cached_watch_payload = None
        self._cached_watch_at = 0.0
        self._cached_watch_history = None
        self._cached_watch_history_at = 0.0
        self._cached_video_stats = None
        self._cached_video_stats_at = 0.0
        self._video_detail_cache.clear()

    async def _search_any_plex_library(
        self,
        query: str,
        media_type: str = "all",
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Search across all Plex library sections (including movies, shows, episodes, and music)."""
        clean_q = (query or "").strip()
        if not clean_q or not self.is_configured:
            return []

        clean_type = (media_type or "all").lower().strip()
        safe_limit = max(1, min(limit or 15, 50))
        encoded_q = urllib.parse.quote(clean_q)

        hubs_container = await self._fetch_plex_container(f"/hubs/search?query={encoded_q}&limit={safe_limit}")
        hubs = hubs_container.get("Hub") or []
        if isinstance(hubs, dict):
            hubs = [hubs]

        results: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for hub in hubs:
            if not isinstance(hub, dict):
                continue
            hub_type = str(hub.get("type", "")).lower()
            if clean_type != "all" and hub_type != clean_type:
                continue
            hub_meta = hub.get("Metadata") or []
            if isinstance(hub_meta, dict):
                hub_meta = [hub_meta]
            for item in hub_meta:
                if not isinstance(item, dict):
                    continue
                k = str(item.get("ratingKey") or item.get("key") or "")
                if not k or k in seen_keys:
                    continue
                seen_keys.add(k)
                item_type = str(item.get("type") or hub_type or "track").lower()
                results.append({
                    "rating_key": k,
                    "media_type": item_type,
                    "title": str(item.get("title") or "").strip(),
                    "artist": str(
                        item.get("originalTitle")
                        or item.get("grandparentTitle")
                        or item.get("parentTitle")
                        or ""
                    ).strip(),
                    "album": str(item.get("parentTitle") or "").strip(),
                    "section_id": str(item.get("librarySectionID") or item.get("sectionID") or "").strip(),
                    "raw": item,
                })
        return results[:safe_limit]

    async def check_video_in_library(
        self, title: str, media_type: str = "movie", year: str = ""
    ) -> bool:
        """Return True if a matching movie or TV show exists in any Plex library."""
        clean_title = (title or "").strip()
        if not self.is_configured or not clean_title:
            return False

        clean_type = (media_type or "").strip().lower()
        plex_type = "show" if clean_type in ("tv", "show", "series") else "movie"

        def _norm(val: str) -> str:
            t = (val or "").lower().strip()
            t = re.sub(r"^(?:the|a|an)\s+", "", t)
            t = re.sub(r"[^\w\s]", "", t)
            return " ".join(t.split())

        norm_target = _norm(clean_title)
        if not norm_target:
            return False

        year_match = re.search(r"([0-9]{4})", str(year or ""))
        target_year = year_match.group(1) if year_match else ""

        try:
            results = await self._search_any_plex_library(
                clean_title, media_type=plex_type, limit=10
            )
            for item in results:
                if not isinstance(item, dict):
                    continue
                if _norm(str(item.get("title") or "")) != norm_target:
                    continue

                raw = item.get("raw")
                raw_year = raw.get("year") if isinstance(raw, dict) else None
                item_year = str(raw_year).strip() if raw_year is not None else ""
                if (
                    target_year
                    and re.fullmatch(r"[0-9]{4}", item_year)
                    and abs(int(target_year) - int(item_year)) > 1
                ):
                    continue

                return True
        except Exception:
            return False

        return False

    async def _resolve_metadata_item(
        self,
        query_or_id: str = "",
        media_type: str = "all",
        artist_filter: str = "",
        album_filter: str = "",
    ) -> dict[str, Any] | None:
        """
        Resolve a target Plex item by ratingKey, search query, or currently playing status.
        Returns a normalized raw Plex item dict containing at least 'ratingKey' and 'type'.
        """
        if not self.is_configured:
            return None

        clean_q = self._normalize_key(query_or_id)
        clean_type = str(media_type or "all").strip().lower()
        if clean_type not in PLEX_MEDIA_TYPE_IDS and clean_type != "all":
            clean_type = "all"

        target_key = ""
        resolved_hint: dict[str, Any] | None = None

        if not clean_q or clean_q.lower() in ("now_playing", "now playing", "current", "playing"):
            now = await self.get_now_playing()
            track = now.get("track")
            if not track:
                return None

            if clean_type == "album":
                parent_key = self._normalize_key(track.get("parent_rating_key", ""))
                if parent_key and parent_key.isdigit():
                    target_key = parent_key
                    resolved_hint = {
                        "ratingKey": target_key,
                        "type": "album",
                        "title": str(track.get("album") or ""),
                        "parentTitle": str(track.get("artist") or ""),
                    }
                elif track.get("album"):
                    clean_q = str(track["album"])
                    if not artist_filter and track.get("artist"):
                        artist_filter = str(track["artist"])
                elif track.get("rating_key"):
                    target_key = self._normalize_key(track["rating_key"])
                    resolved_hint = {
                        "ratingKey": target_key,
                        "type": "track",
                        "title": str(track.get("title") or ""),
                    }
            elif clean_type == "artist":
                gp_key = self._normalize_key(
                    track.get("grandparent_rating_key") or track.get("artist_rating_key") or ""
                )
                if gp_key and gp_key.isdigit():
                    target_key = gp_key
                    resolved_hint = {
                        "ratingKey": target_key,
                        "type": "artist",
                        "title": str(track.get("artist") or ""),
                    }
                elif track.get("artist"):
                    clean_q = str(track["artist"])
                elif track.get("rating_key"):
                    target_key = self._normalize_key(track["rating_key"])
                    resolved_hint = {
                        "ratingKey": target_key,
                        "type": "track",
                        "title": str(track.get("title") or ""),
                    }
            else:
                rk = self._normalize_key(track.get("rating_key", ""))
                if not rk:
                    return None
                target_key = rk
                resolved_hint = {
                    "ratingKey": target_key,
                    "type": "track",
                    "title": str(track.get("title") or ""),
                    "originalTitle": str(track.get("artist") or ""),
                    "parentTitle": str(track.get("album") or ""),
                }

        if not target_key:
            if clean_q.isdigit():
                target_key = clean_q
            elif clean_type == "playlist":
                playlists = await self.get_playlists()
                q_lower = clean_q.lower()
                matched_pl = None
                for p in playlists:
                    p_title = str(p.get("title") or "").strip()
                    if p_title.lower() == q_lower:
                        matched_pl = p
                        break
                    if matched_pl is None and q_lower in p_title.lower():
                        matched_pl = p
                if not matched_pl or not matched_pl.get("rating_key"):
                    return None
                target_key = self._normalize_key(matched_pl["rating_key"])
                resolved_hint = {
                    "ratingKey": target_key,
                    "type": "playlist",
                    "title": str(matched_pl.get("title") or ""),
                    "summary": str(matched_pl.get("summary") or ""),
                }
            else:
                candidates: list[dict[str, Any]] = []
                if clean_type in ("all", "track", "album", "artist"):
                    candidates = await self.search_library(
                        clean_q,
                        media_type=clean_type,
                        limit=15,
                    )
                if not candidates:
                    candidates = await self._search_any_plex_library(
                        clean_q,
                        media_type=clean_type,
                        limit=15,
                    )
                if not candidates:
                    return None

                q_lower = clean_q.lower()
                art_lower = (artist_filter or "").strip().lower()
                alb_lower = (album_filter or "").strip().lower()

                def _score_candidate(c: dict[str, Any]) -> tuple[int, int, int, int]:
                    c_title = str(c.get("title") or c.get("name") or "").strip().lower()
                    c_artist = str(c.get("artist") or c.get("album_artist") or "").strip().lower()
                    c_album = str(c.get("album") or "").strip().lower()
                    c_type = str(c.get("media_type") or "").strip().lower()

                    type_match = 1 if (clean_type == "all" or c_type == clean_type) else 0
                    art_match = (
                        2 if (art_lower and c_artist == art_lower)
                        else (1 if (art_lower and art_lower in c_artist) else 0)
                    )
                    alb_match = (
                        2 if (alb_lower and c_album == alb_lower)
                        else (1 if (alb_lower and alb_lower in c_album) else 0)
                    )
                    title_match = 2 if c_title == q_lower else (1 if q_lower in c_title else 0)
                    return (type_match, art_match, alb_match, title_match)

                best = max(candidates, key=_score_candidate)
                rk = self._normalize_key(best.get("rating_key", ""))
                if not rk:
                    return None
                target_key = rk
                raw_from_candidate = best.get("raw") if isinstance(best.get("raw"), dict) else {}
                resolved_hint = {
                    **raw_from_candidate,
                    "ratingKey": target_key,
                    "type": str(best.get("media_type") or (clean_type if clean_type != "all" else "track")),
                    "title": str(best.get("title") or best.get("name") or ""),
                }
                if best.get("section_id"):
                    resolved_hint["librarySectionID"] = str(best["section_id"])

        if not target_key:
            return None

        if clean_type == "playlist":
            try:
                pl_items = await self._fetch_plex_items(f"/playlists/{target_key}")
                if pl_items and isinstance(pl_items[0], dict):
                    item_raw = dict(pl_items[0])
                    item_raw["ratingKey"] = str(item_raw.get("ratingKey") or target_key)
                    item_raw["type"] = "playlist"
                    return item_raw
            except Exception:
                pass
            return resolved_hint or {"ratingKey": target_key, "type": "playlist", "title": ""}

        try:
            fetched = await self._fetch_plex_items(f"/library/metadata/{target_key}")
        except Exception:
            fetched = []

        if fetched and isinstance(fetched[0], dict):
            item_raw = dict(fetched[0])
            actual_type = str(item_raw.get("type") or "").strip().lower()

            # Follow hierarchy if caller asked for album/artist but provided a child track/album key
            if clean_type == "album" and actual_type == "track":
                parent_key = self._normalize_key(item_raw.get("parentRatingKey", ""))
                if parent_key and parent_key.isdigit() and parent_key != target_key:
                    parent_fetched = await self._fetch_plex_items(f"/library/metadata/{parent_key}")
                    if parent_fetched and isinstance(parent_fetched[0], dict):
                        item_raw = dict(parent_fetched[0])
                        target_key = parent_key
                        actual_type = str(item_raw.get("type") or "album").strip().lower()
            elif clean_type == "artist" and actual_type in ("track", "album"):
                anc_key = self._normalize_key(
                    item_raw.get("grandparentRatingKey")
                    if actual_type == "track"
                    else item_raw.get("parentRatingKey")
                )
                if anc_key and anc_key.isdigit() and anc_key != target_key:
                    anc_fetched = await self._fetch_plex_items(f"/library/metadata/{anc_key}")
                    if anc_fetched and isinstance(anc_fetched[0], dict):
                        item_raw = dict(anc_fetched[0])
                        target_key = anc_key
                        actual_type = str(item_raw.get("type") or "artist").strip().lower()

            item_raw["ratingKey"] = str(item_raw.get("ratingKey") or target_key)
            if not actual_type:
                item_raw["type"] = (
                    resolved_hint.get("type")
                    if resolved_hint and resolved_hint.get("type")
                    else (clean_type if clean_type != "all" else "track")
                )
            return item_raw

        if resolved_hint:
            return resolved_hint
        if target_key.isdigit():
            return {
                "ratingKey": target_key,
                "type": clean_type if clean_type != "all" else "track",
                "title": "",
            }
        return None

    async def update_item_artwork(
        self,
        rating_key: str,
        *,
        image_url: str | None = None,
        image_bytes: bytes | None = None,
        content_type: str = "image/jpeg",
        artwork_type: str = "poster",
    ) -> bool:
        """
        Update an item's poster/cover art ('poster'/'thumb') or background art ('art'/'backdrop')
        on Plex Media Server from either a remote URL or raw image bytes.
        """
        clean_id = self._normalize_key(rating_key)
        if not clean_id or not clean_id.isdigit() or not self.is_configured:
            return False

        endpoint_kind = (
            "arts"
            if str(artwork_type or "poster").strip().lower() in ("art", "arts", "backdrop", "background")
            else "posters"
        )
        session = await self._get_http_session()

        if image_url:
            clean_url = image_url.strip()
            parsed = urllib.parse.urlparse(clean_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return False
            encoded = urllib.parse.urlencode({"url": clean_url})
            url = f"{self.plex_url}/library/metadata/{clean_id}/{endpoint_kind}?{encoded}"
            try:
                async with session.post(url, headers=self._plex_headers()) as resp:
                    if resp.status in (200, 201, 204):
                        self.invalidate_metadata_cache(clean_id)
                        return True
            except Exception:
                return False
            return False

        if image_bytes:
            url = f"{self.plex_url}/library/metadata/{clean_id}/{endpoint_kind}"
            headers = {
                **self._plex_headers(),
                "Content-Type": (content_type or "application/octet-stream").strip(),
            }
            try:
                async with session.post(url, data=image_bytes, headers=headers) as resp:
                    if resp.status in (200, 201, 204):
                        self.invalidate_metadata_cache(clean_id)
                        return True
            except Exception:
                return False
            return False

        return False

    async def refresh_item_metadata(self, rating_key: str) -> bool:
        """Trigger a metadata refresh on Plex Media Server for a specific ratingKey."""
        clean_id = self._normalize_key(rating_key)
        if not clean_id or not clean_id.isdigit() or not self.is_configured:
            return False

        session = await self._get_http_session()
        url = f"{self.plex_url}/library/metadata/{clean_id}/refresh"
        try:
            async with session.put(url, headers=self._plex_headers()) as resp:
                if resp.status in (200, 201, 204):
                    self.invalidate_metadata_cache(clean_id)
                    return True
                return False
        except Exception:
            return False

    @staticmethod
    def resolve_agent_identifier(agent: str | None) -> str:
        """Resolve a shorthand agent alias (e.g. 'musicbrainz', 'tmdb', 'plex_music') or pass through raw agent ID."""
        if not agent:
            return ""
        clean = str(agent).strip()
        if not clean:
            return ""
        return PLEX_AGENT_ALIASES.get(clean.lower(), clean)

    async def search_metadata_matches(
        self,
        rating_key_or_query: str = "",
        media_type: str = "all",
        *,
        title: str | None = None,
        year: int | None = None,
        agent: str | None = None,
        language: str | None = None,
        manual: bool = True,
        artist_filter: str = "",
        album_filter: str = "",
    ) -> dict[str, Any]:
        """
        Query Plex Media Server's Fix Match endpoint (/library/metadata/{id}/matches)
        for potential metadata agent matches for a library item.
        """
        if not self.is_configured:
            return {"success": False, "error": "Plex Media Server is not configured.", "matches": []}

        item_raw = await self._resolve_metadata_item(
            query_or_id=rating_key_or_query,
            media_type=media_type,
            artist_filter=artist_filter,
            album_filter=album_filter,
        )
        if not item_raw or not item_raw.get("ratingKey"):
            target_desc = rating_key_or_query or "currently playing item"
            return {
                "success": False,
                "error": f"Could not find any Plex item matching '{target_desc}'.",
                "matches": [],
            }

        target_key = self._normalize_key(item_raw["ratingKey"])
        resolved_type = str(item_raw.get("type") or (media_type if media_type != "all" else "track")).strip().lower()
        current_title = str(item_raw.get("title") or "").strip()

        params: dict[str, str] = {"manual": "1" if manual else "0"}
        if title is not None and str(title).strip():
            params["title"] = str(title).strip()
        if year is not None:
            params["year"] = str(int(year))
        resolved_agent = self.resolve_agent_identifier(agent)
        if resolved_agent:
            params["agent"] = resolved_agent
        if language is not None and str(language).strip():
            params["language"] = str(language).strip()

        encoded = urllib.parse.urlencode(params)
        container = await self._fetch_plex_container(f"/library/metadata/{target_key}/matches?{encoded}")

        raw_results = (
            container.get("SearchResult")
            or container.get("Metadata")
            or container.get("Directory")
            or []
        )
        if isinstance(raw_results, dict):
            raw_results = [raw_results]
        elif not isinstance(raw_results, list):
            raw_results = []

        matches: list[dict[str, Any]] = []
        for idx, m in enumerate(raw_results):
            if not isinstance(m, dict):
                continue
            guid = str(m.get("guid") or "").strip()
            name = str(m.get("name") or m.get("title") or "").strip()
            if not guid and not name:
                continue
            m_year: int | None = None
            if m.get("year") is not None:
                try:
                    m_year = int(m["year"])
                except (ValueError, TypeError):
                    m_year = None
            m_score: int | None = None
            if m.get("score") is not None:
                try:
                    m_score = int(m["score"])
                except (ValueError, TypeError):
                    m_score = None

            matches.append({
                "index": idx,
                "guid": guid,
                "name": name,
                "year": m_year,
                "score": m_score,
                "summary": str(m.get("summary") or "").strip(),
                "thumb": str(m.get("thumb") or "").strip(),
            })

        return {
            "success": True,
            "rating_key": target_key,
            "media_type": resolved_type,
            "title": current_title or f"Item #{target_key}",
            "agent": resolved_agent or None,
            "matches": matches,
        }

    async def apply_metadata_match(
        self,
        rating_key: str,
        guid: str,
        name: str = "",
        year: int | None = None,
    ) -> bool:
        """
        Bind/associate a Plex item with a metadata agent match GUID via
        PUT /library/metadata/{rating_key}/match.
        """
        clean_id = self._normalize_key(rating_key)
        clean_guid = (guid or "").strip()
        if not clean_id or not clean_id.isdigit() or not clean_guid or not self.is_configured:
            return False

        params: dict[str, str] = {"guid": clean_guid}
        if name and name.strip():
            params["name"] = name.strip()
        if year is not None:
            params["year"] = str(int(year))

        encoded = urllib.parse.urlencode(params)
        session = await self._get_http_session()
        url = f"{self.plex_url}/library/metadata/{clean_id}/match?{encoded}"
        try:
            async with session.put(url, headers=self._plex_headers()) as resp:
                if resp.status in (200, 201, 204):
                    self.invalidate_metadata_cache(clean_id)
                    return True
                return False
        except Exception:
            return False

    async def unmatch_item_metadata(self, rating_key: str) -> bool:
        """
        Remove the metadata agent match from a Plex item via
        PUT /library/metadata/{rating_key}/unmatch.
        """
        clean_id = self._normalize_key(rating_key)
        if not clean_id or not clean_id.isdigit() or not self.is_configured:
            return False

        session = await self._get_http_session()
        url = f"{self.plex_url}/library/metadata/{clean_id}/unmatch"
        try:
            async with session.put(url, headers=self._plex_headers()) as resp:
                if resp.status in (200, 201, 204):
                    self.invalidate_metadata_cache(clean_id)
                    return True
                return False
        except Exception:
            return False

    async def fix_metadata_match(
        self,
        rating_key_or_query: str = "",
        media_type: str = "all",
        *,
        guid: str | None = None,
        name: str | None = None,
        title: str | None = None,
        year: int | None = None,
        agent: str | None = None,
        language: str | None = None,
        match_index: int = 0,
        unmatch: bool = False,
        artist_filter: str = "",
        album_filter: str = "",
    ) -> dict[str, Any]:
        """
        Perform Plex 'Fix Match' / Agent Association on an item:
        - If `unmatch=True`, strips the current agent match (`/unmatch`).
        - If `guid` is provided, directly associates the item with that `guid` (and `name`/`year`).
        - Otherwise, searches `/matches` using `title`, `year`, `agent`, `language`, picks the candidate
          at `match_index` (default 0 = top match), and binds the item to that candidate.
        """
        if not self.is_configured:
            return {"success": False, "error": "Plex Media Server is not configured."}

        item_raw = await self._resolve_metadata_item(
            query_or_id=rating_key_or_query,
            media_type=media_type,
            artist_filter=artist_filter,
            album_filter=album_filter,
        )
        if not item_raw or not item_raw.get("ratingKey"):
            target_desc = rating_key_or_query or "currently playing item"
            return {
                "success": False,
                "error": f"Could not find any Plex item matching '{target_desc}'.",
            }

        target_key = self._normalize_key(item_raw["ratingKey"])
        resolved_type = str(item_raw.get("type") or (media_type if media_type != "all" else "track")).strip().lower()
        current_title = str(item_raw.get("title") or "").strip()

        if unmatch:
            ok = await self.unmatch_item_metadata(target_key)
            if not ok:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Failed to unmatch Plex item [#{target_key}].",
                }
            return {
                "success": True,
                "action": "unmatch",
                "rating_key": target_key,
                "media_type": resolved_type,
                "title": current_title or f"Item #{target_key}",
            }

        chosen_guid = (guid or "").strip()
        chosen_name = (name or "").strip()
        chosen_year = year
        chosen_score: int | None = None

        if not chosen_guid:
            search_res = await self.search_metadata_matches(
                rating_key_or_query=target_key,
                media_type=resolved_type,
                title=title,
                year=year,
                agent=agent,
                language=language,
            )
            candidates = search_res.get("matches") or []
            if not candidates:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"No metadata agent matches found for '{title or current_title or target_key}'.",
                }
            idx = max(0, int(match_index or 0))
            if idx >= len(candidates):
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Match index {idx} is out of range (found {len(candidates)} match candidate(s)).",
                }
            picked = candidates[idx]
            chosen_guid = str(picked.get("guid") or "").strip()
            if not chosen_name:
                chosen_name = str(picked.get("name") or "").strip()
            if chosen_year is None and picked.get("year") is not None:
                chosen_year = picked["year"]
            chosen_score = picked.get("score")

        ok = await self.apply_metadata_match(
            target_key,
            guid=chosen_guid,
            name=chosen_name,
            year=chosen_year,
        )
        if not ok:
            return {
                "success": False,
                "rating_key": target_key,
                "media_type": resolved_type,
                "error": f"Failed to apply metadata match ({chosen_guid}) to Plex item [#{target_key}].",
            }

        return {
            "success": True,
            "action": "match",
            "rating_key": target_key,
            "media_type": resolved_type,
            "title": chosen_name or current_title or f"Item #{target_key}",
            "previous_title": current_title,
            "matched_guid": chosen_guid,
            "matched_name": chosen_name,
            "matched_year": chosen_year,
            "matched_score": chosen_score,
            "agent": self.resolve_agent_identifier(agent) or None,
        }

    async def update_metadata(
        self,
        rating_key_or_query: str = "",
        media_type: str = "all",
        *,
        artist_filter: str = "",
        album_filter: str = "",
        title: str | None = None,
        sort_title: str | None = None,
        original_title: str | None = None,
        artist: str | None = None,
        album_artist: str | None = None,
        album: str | None = None,
        summary: str | None = None,
        tagline: str | None = None,
        year: int | None = None,
        originally_available_at: str | None = None,
        studio: str | None = None,
        track_number: int | None = None,
        disc_number: int | None = None,
        content_rating: str | None = None,
        user_rating: float | None = None,
        genres: list[str] | None = None,
        remove_genres: list[str] | None = None,
        styles: list[str] | None = None,
        remove_styles: list[str] | None = None,
        moods: list[str] | None = None,
        remove_moods: list[str] | None = None,
        collections: list[str] | None = None,
        remove_collections: list[str] | None = None,
        labels: list[str] | None = None,
        remove_labels: list[str] | None = None,
        countries: list[str] | None = None,
        remove_countries: list[str] | None = None,
        similar_artists: list[str] | None = None,
        remove_similar_artists: list[str] | None = None,
        directors: list[str] | None = None,
        remove_directors: list[str] | None = None,
        writers: list[str] | None = None,
        remove_writers: list[str] | None = None,
        producers: list[str] | None = None,
        remove_producers: list[str] | None = None,
        replace_tags: bool = False,
        poster_url: str | None = None,
        poster_bytes: bytes | None = None,
        poster_content_type: str = "image/jpeg",
        background_art_url: str | None = None,
        background_art_bytes: bytes | None = None,
        background_art_content_type: str = "image/jpeg",
        lock_fields: bool = True,
        unlock_fields: list[str] | None = None,
        refresh_metadata: bool = False,
        match_guid: str | None = None,
        match_name: str | None = None,
        match_year: int | None = None,
        match_agent: str | None = None,
        match_language: str | None = None,
        auto_match: bool = False,
        unmatch: bool = False,
    ) -> dict[str, Any]:
        """
        Modify metadata fields, tags, ratings, field locks, and artwork for content
        (tracks, albums, artists, playlists, movies, shows, episodes) on Plex Media Server.
        """
        if not self.is_configured:
            return {"success": False, "error": "Plex Media Server is not configured."}

        item_raw = await self._resolve_metadata_item(
            query_or_id=rating_key_or_query,
            media_type=media_type,
            artist_filter=artist_filter,
            album_filter=album_filter,
        )
        if not item_raw or not item_raw.get("ratingKey"):
            target_desc = rating_key_or_query or "currently playing item"
            return {
                "success": False,
                "error": f"Could not find any Plex item matching '{target_desc}'.",
            }

        target_key = self._normalize_key(item_raw["ratingKey"])
        resolved_type = str(item_raw.get("type") or (media_type if media_type != "all" else "track")).strip().lower()
        if resolved_type not in PLEX_MEDIA_TYPE_IDS:
            resolved_type = "track"

        current_title = str(item_raw.get("title") or "").strip()
        lock_flag = "1" if lock_fields else "0"

        params: dict[str, str] = {}
        updated_fields: list[str] = []

        def _set_scalar(plex_field: str, val: Any, label: str) -> None:
            params[f"{plex_field}.value"] = str(val)
            params[f"{plex_field}.locked"] = lock_flag
            if label not in updated_fields:
                updated_fields.append(label)

        # 1. Handle playlist edits separately if the target is a playlist
        if resolved_type == "playlist":
            pl_params: dict[str, str] = {}
            if title is not None:
                pl_params["title"] = str(title).strip()
                updated_fields.append("title")
            if summary is not None:
                pl_params["summary"] = str(summary).strip()
                updated_fields.append("summary")

            if pl_params:
                session = await self._get_http_session()
                encoded_pl = urllib.parse.urlencode(pl_params)
                pl_url = f"{self.plex_url}/playlists/{target_key}?{encoded_pl}"
                try:
                    async with session.put(pl_url, headers=self._plex_headers()) as resp:
                        if resp.status not in (200, 201, 204):
                            return {
                                "success": False,
                                "rating_key": target_key,
                                "media_type": resolved_type,
                                "error": f"Plex returned HTTP {resp.status} while updating playlist [#{target_key}].",
                            }
                except Exception as exc:
                    return {
                        "success": False,
                        "rating_key": target_key,
                        "media_type": resolved_type,
                        "error": f"Failed to update playlist [#{target_key}]: {exc}",
                    }
        else:
            # 2. Scalar fields for library items
            effective_title = title
            if effective_title is None and resolved_type == "artist" and (artist is not None or album_artist is not None):
                effective_title = artist if artist is not None else album_artist
            elif effective_title is None and resolved_type == "album" and album is not None:
                effective_title = album

            if effective_title is not None:
                _set_scalar("title", str(effective_title).strip(), "title")

            if sort_title is not None:
                _set_scalar("titleSort", str(sort_title).strip(), "sort_title")

            if original_title is not None:
                _set_scalar("originalTitle", str(original_title).strip(), "original_title")
            elif artist is not None and resolved_type != "artist":
                if resolved_type == "album":
                    _set_scalar("artist.title", str(artist).strip(), "artist")
                else:
                    _set_scalar("originalTitle", str(artist).strip(), "artist")

            if album_artist is not None and resolved_type != "artist":
                _set_scalar("artist.title", str(album_artist).strip(), "album_artist")

            if album is not None and resolved_type == "track":
                _set_scalar("album.title", str(album).strip(), "album")

            if summary is not None:
                _set_scalar("summary", str(summary).strip(), "summary")

            if tagline is not None:
                _set_scalar("tagline", str(tagline).strip(), "tagline")

            if originally_available_at is not None:
                clean_date = str(originally_available_at).strip()
                _set_scalar("originallyAvailableAt", clean_date, "release_date")
                if year is None and len(clean_date) >= 4 and clean_date[:4].isdigit():
                    _set_scalar("year", int(clean_date[:4]), "year")

            if year is not None:
                _set_scalar("year", int(year), "year")

            if studio is not None:
                _set_scalar("studio", str(studio).strip(), "studio")

            if track_number is not None:
                _set_scalar("index", int(track_number), "track_number")

            if disc_number is not None:
                _set_scalar("parentIndex", int(disc_number), "disc_number")

            if content_rating is not None:
                _set_scalar("contentRating", str(content_rating).strip(), "content_rating")

            # 3. Tag / multi-value array fields
            tag_inputs: list[tuple[str, list[str] | None, list[str] | None]] = [
                ("genres", genres, remove_genres),
                ("styles", styles, remove_styles),
                ("moods", moods, remove_moods),
                ("collections", collections, remove_collections),
                ("labels", labels, remove_labels),
                ("countries", countries, remove_countries),
                ("similar_artists", similar_artists, remove_similar_artists),
                ("directors", directors, remove_directors),
                ("writers", writers, remove_writers),
                ("producers", producers, remove_producers),
            ]

            for prop_name, add_list, rem_list in tag_inputs:
                if add_list is None and not rem_list:
                    continue
                plex_tag, json_key = PLEX_TAG_CONFIG[prop_name]
                clean_add = [str(x).strip() for x in (add_list or []) if str(x).strip()]
                clean_rem = [str(x).strip() for x in (rem_list or []) if str(x).strip()]

                if replace_tags and add_list is not None:
                    existing_raw = item_raw.get(json_key) or []
                    existing_tags: list[str] = []
                    if isinstance(existing_raw, list):
                        for entry in existing_raw:
                            if isinstance(entry, dict) and entry.get("tag"):
                                existing_tags.append(str(entry["tag"]).strip())
                            elif isinstance(entry, str) and entry.strip():
                                existing_tags.append(entry.strip())
                    add_lower = {t.lower() for t in clean_add}
                    for old_tag in existing_tags:
                        if old_tag.lower() not in add_lower and old_tag not in clean_rem:
                            clean_rem.append(old_tag)

                for idx, val in enumerate(clean_add):
                    params[f"{plex_tag}[{idx}].tag.tag"] = val

                if clean_rem:
                    params[f"{plex_tag}[].tag.tag-"] = ",".join(clean_rem)

                if clean_add or clean_rem or (replace_tags and add_list is not None):
                    params[f"{plex_tag}.locked"] = lock_flag
                    if prop_name not in updated_fields:
                        updated_fields.append(prop_name)

            # 4. Explicit field unlocking
            if unlock_fields:
                for raw_f in unlock_fields:
                    clean_f = str(raw_f or "").strip().lower()
                    if not clean_f:
                        continue
                    plex_f = PLEX_FIELD_LOCK_ALIASES.get(clean_f, str(raw_f).strip())
                    params[f"{plex_f}.locked"] = "0"
                if "unlocked_fields" not in updated_fields:
                    updated_fields.append("unlocked_fields")

            # Execute PUT to Plex if we have field/tag/lock updates
            if params:
                type_id = PLEX_MEDIA_TYPE_IDS.get(resolved_type, 10)
                section_id = str(
                    item_raw.get("librarySectionID")
                    or item_raw.get("sectionID")
                    or ""
                ).strip()
                if not section_id and resolved_type in ("track", "album", "artist"):
                    sec = await self.get_music_section_id()
                    if sec:
                        section_id = str(sec)

                session = await self._get_http_session()
                put_ok = False
                last_status = 0

                if section_id:
                    sec_params = {
                        "type": str(type_id),
                        "id": target_key,
                        "includeExternalMedia": "1",
                        **params,
                    }
                    encoded_sec = urllib.parse.urlencode(sec_params)
                    sec_url = f"{self.plex_url}/library/sections/{section_id}/all?{encoded_sec}"
                    try:
                        async with session.put(sec_url, headers=self._plex_headers()) as resp:
                            last_status = resp.status
                            if resp.status in (200, 201, 204):
                                put_ok = True
                    except Exception:
                        pass

                if not put_ok:
                    meta_params = {
                        "type": str(type_id),
                        "id": target_key,
                        **params,
                    }
                    encoded_meta = urllib.parse.urlencode(meta_params)
                    meta_url = f"{self.plex_url}/library/metadata/{target_key}?{encoded_meta}"
                    try:
                        async with session.put(meta_url, headers=self._plex_headers()) as resp:
                            last_status = resp.status
                            if resp.status in (200, 201, 204):
                                put_ok = True
                    except Exception as exc:
                        return {
                            "success": False,
                            "rating_key": target_key,
                            "media_type": resolved_type,
                            "error": f"Failed to update metadata on Plex item [#{target_key}]: {exc}",
                        }

                if not put_ok:
                    return {
                        "success": False,
                        "rating_key": target_key,
                        "media_type": resolved_type,
                        "error": f"Plex returned HTTP {last_status} when updating metadata for [#{target_key}].",
                    }

        # 5. User rating update
        if user_rating is not None:
            rated = await self.rate_item(target_key, float(user_rating))
            if not rated:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Failed to update user rating for Plex item [#{target_key}].",
                }
            if "user_rating" not in updated_fields:
                updated_fields.append("user_rating")

        # 6. Poster / Cover Art update
        if poster_url or poster_bytes:
            poster_ok = await self.update_item_artwork(
                target_key,
                image_url=poster_url,
                image_bytes=poster_bytes,
                content_type=poster_content_type,
                artwork_type="poster",
            )
            if not poster_ok:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Failed to update poster/cover artwork for Plex item [#{target_key}].",
                }
            if "poster" not in updated_fields:
                updated_fields.append("poster")

        # 7. Background Art / Backdrop update
        if background_art_url or background_art_bytes:
            art_ok = await self.update_item_artwork(
                target_key,
                image_url=background_art_url,
                image_bytes=background_art_bytes,
                content_type=background_art_content_type,
                artwork_type="art",
            )
            if not art_ok:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Failed to update background artwork for Plex item [#{target_key}].",
                }
            if "background_art" not in updated_fields:
                updated_fields.append("background_art")

        # 8. Optional Fix Match / Agent Association or Unmatch
        matched_info: dict[str, Any] = {}
        if unmatch:
            unmatch_ok = await self.unmatch_item_metadata(target_key)
            if not unmatch_ok:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Failed to unmatch Plex item [#{target_key}].",
                }
            if "unmatch" not in updated_fields:
                updated_fields.append("unmatch")
        elif match_guid or auto_match or match_agent:
            fix_res = await self.fix_metadata_match(
                rating_key_or_query=target_key,
                media_type=resolved_type,
                guid=match_guid,
                name=match_name,
                title=match_name or title or current_title,
                year=match_year if match_year is not None else year,
                agent=match_agent,
                language=match_language,
            )
            if not fix_res.get("success"):
                return fix_res
            matched_info = {
                "matched_guid": fix_res.get("matched_guid"),
                "matched_name": fix_res.get("matched_name"),
                "matched_year": fix_res.get("matched_year"),
            }
            if "agent_match" not in updated_fields:
                updated_fields.append("agent_match")

        # 9. Optional metadata refresh
        if refresh_metadata:
            ref_ok = await self.refresh_item_metadata(target_key)
            if not ref_ok:
                return {
                    "success": False,
                    "rating_key": target_key,
                    "media_type": resolved_type,
                    "error": f"Failed to trigger metadata refresh for Plex item [#{target_key}].",
                }
            if "refresh_metadata" not in updated_fields:
                updated_fields.append("refresh_metadata")

        if not updated_fields:
            return {
                "success": False,
                "rating_key": target_key,
                "media_type": resolved_type,
                "error": "No metadata fields, tags, artwork, or actions were specified to update.",
            }

        self.invalidate_metadata_cache(target_key)
        final_title = (
            str(title).strip()
            if title is not None
            else (
                str(artist).strip()
                if (resolved_type == "artist" and artist is not None)
                else (
                    str(album).strip()
                    if (resolved_type == "album" and album is not None)
                    else (matched_info.get("matched_name") or current_title)
                )
            )
        )

        result_payload: dict[str, Any] = {
            "success": True,
            "rating_key": target_key,
            "media_type": resolved_type,
            "title": final_title or current_title or f"Item #{target_key}",
            "previous_title": current_title,
            "updated_fields": updated_fields,
        }
        if matched_info:
            result_payload.update(matched_info)
        return result_payload

    async def check_in_library(self, title: str, artist: str = "", kind: str = "song") -> dict[str, Any]:
        """Check if a track or album exists in the local Plex library."""
        if not self.is_configured or not title:
            return {"in_library": False, "matched_item": None}

        media_type = "album" if kind == "album" else "track"
        results = await self.search_library(query=title, media_type=media_type, limit=5)
        clean_artist = artist.strip().lower()
        clean_title = title.strip().lower()

        for item in results:
            item_title = str(item.get("title") or "").strip().lower()
            item_artist = str(item.get("artist") or item.get("album_artist") or "").strip().lower()
            if clean_title in item_title or item_title in clean_title:
                if not clean_artist or clean_artist in item_artist or item_artist in clean_artist:
                    return {
                        "in_library": True,
                        "matched_item": item,
                    }
        return {"in_library": False, "matched_item": None}

    async def get_sonically_similar(
        self,
        rating_key_or_name: str,
        media_type: str = "track",
        limit: int = 15,
        max_distance: float | None = None,
        base_url: str = "",
    ) -> list[dict[str, Any]]:
        """
        Query Plex Sonic Analysis to find sonically similar tracks or albums
        relative to a seed track or album ratingKey (or title).
        Requires Sonic Analysis generated on the music library (Plex Pass).
        """
        if not self.is_configured:
            return []

        clean_target = self._normalize_key(rating_key_or_name)
        if not clean_target:
            return []

        clean_type = "album" if str(media_type).lower().strip() == "album" else "track"
        type_id = 9 if clean_type == "album" else 10

        target_key = clean_target
        if not target_key.isdigit():
            found = await self.search_library(clean_target, media_type=clean_type, limit=1)
            if found and found[0].get("rating_key"):
                target_key = str(found[0]["rating_key"])
            else:
                return []

        safe_limit = max(1, min(limit or 15, 50))
        params: dict[str, str] = {
            "limit": str(safe_limit),
            "type": str(type_id),
        }
        if max_distance is not None:
            params["maxDistance"] = str(max_distance)

        encoded_params = urllib.parse.urlencode(params)
        items = await self._fetch_plex_items(f"/library/metadata/{target_key}/nearest?{encoded_params}")

        results: list[dict[str, Any]] = []
        for item in items:
            sec_title = str(item.get("librarySectionTitle") or "")
            item_sec_id = str(item.get("librarySectionID") or "")
            if not self._matches_section(sec_title, item_sec_id):
                continue
            item_with_type = dict(item)
            if "type" not in item_with_type:
                item_with_type["type"] = clean_type
            formatted = self._format_search_item(item_with_type, base_url=base_url)
            if formatted:
                results.append(formatted)

        return results

    async def create_sonic_playlist(
        self,
        title: str,
        seed_rating_key_or_name: str,
        limit: int = 20,
    ) -> dict[str, Any] | None:
        """
        Generate an automatic playlist of sonically matched tracks seeded by a track.
        """
        similar_tracks = await self.get_sonically_similar(
            seed_rating_key_or_name,
            media_type="track",
            limit=limit,
        )
        if not similar_tracks:
            return None

        track_keys = [self._normalize_key(t.get("rating_key", "")) for t in similar_tracks if self._normalize_key(t.get("rating_key", "")).isdigit()]
        if not track_keys:
            return None

        return await self.create_playlist(title=title, track_keys=track_keys)

    # -------------------------------------------------------------------------
    # Community Music Suggestions (PocketBase `shisho_music_recommendations` + local fallback)
    # -------------------------------------------------------------------------
    def _read_suggestions_sync(self) -> list[dict[str, Any]]:
        try:
            if self.suggestions_file and os.path.exists(self.suggestions_file):
                with open(self.suggestions_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def _write_suggestions_sync(self, items: list[dict[str, Any]]) -> None:
        if not self.suggestions_file:
            return
        os.makedirs(os.path.dirname(self.suggestions_file), exist_ok=True)
        with open(self.suggestions_file, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    async def _lookup_itunes_cover(self, title: str, artist: str, kind: str = "song") -> str:
        """Fetch public album art URL from iTunes Search API for community music recommendations."""
        query = f"{title} {artist}".strip()
        if not query:
            return ""
        entity = "album" if kind == "album" else "song"
        encoded = urllib.parse.quote(query)
        url = f"https://itunes.apple.com/search?term={encoded}&media=music&entity={entity}&limit=1"
        session = await self._get_http_session()
        try:
            async with session.get(url) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    data = json.loads(text)
                    results = data.get("results") or []
                    if results and isinstance(results[0], dict):
                        art = str(results[0].get("artworkUrl100") or "")
                        if art:
                            return art.replace("100x100bb", "300x300bb")
        except Exception:
            pass
        return ""

    async def _lookup_youtube_url(
        self, title: str, artist: str, kind: str = "song", original_url: str = ""
    ) -> str:
        """Resolve a direct YouTube video link (or search fallback) for a recommended song/album."""
        lower_orig = (original_url or "").lower()
        if "youtube.com/" in lower_orig or "youtu.be/" in lower_orig:
            return original_url

        query = f"{title} {artist}".strip()
        if not query:
            return ""
        if kind == "album" and "album" not in query.lower():
            search_term = f"{query} full album"
        else:
            search_term = query

        encoded = urllib.parse.quote(search_term)
        search_url = f"https://www.youtube.com/results?search_query={encoded}"
        session = await self._get_http_session()
        try:
            async with session.get(
                search_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; ShishoBot/1.0)"},
            ) as resp:
                if resp.status == 200:
                    html = await resp.text()
                    match = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
                    if match:
                        return f"https://www.youtube.com/watch?v={match.group(1)}"
        except Exception:
            pass
        return search_url

    def _get_cached_url(self, key: str) -> str | None:
        if key in self._external_url_cache:
            self._external_url_cache.move_to_end(key)
            return self._external_url_cache[key]
        return None

    def _set_cached_url(self, key: str, url: str) -> str:
        if key and url:
            self._external_url_cache[key] = url
            self._external_url_cache.move_to_end(key)
            while len(self._external_url_cache) > 2000:
                self._external_url_cache.popitem(last=False)
        return url

    async def _lookup_youtube_music_url(
        self, title: str, artist: str, kind: str = "album", original_url: str = ""
    ) -> str:
        """Resolve an official YouTube Music album playlist link (or search fallback)."""
        lower_orig = (original_url or "").lower()
        if "music.youtube.com/" in lower_orig:
            return original_url
        if ("youtube.com/playlist?list=" in lower_orig or "youtu.be/" in lower_orig) and "list=" in lower_orig:
            match = re.search(r"list=([a-zA-Z0-9_-]+)", original_url)
            if match:
                return f"https://music.youtube.com/playlist?list={match.group(1)}"

        clean_title = (title or "").strip()
        clean_artist = (artist or "").strip()
        query = f"{clean_title} {clean_artist}".strip()
        if not query:
            return ""

        cache_key = f"ytm:{kind}:{clean_title.lower()}:{clean_artist.lower()}"
        cached = self._get_cached_url(cache_key)
        if cached:
            return cached

        encoded_music_query = urllib.parse.quote(query)
        music_search_fallback = f"https://music.youtube.com/search?q={encoded_music_query}"

        session = await self._get_http_session()

        # 1. Primary: Direct YouTube Music InnerTube Search filtered to official albums
        innertube_url = "https://music.youtube.com/youtubei/v1/search?prettyPrint=false"
        payload = {
            "context": {
                "client": {
                    "clientName": "WEB_REMIX",
                    "clientVersion": "1.20240101.01.00",
                    "hl": "en",
                    "gl": "US",
                }
            },
            "query": query,
            # 'EgWKAQIYAWoMEAMQBBAJEA4QChAF' filters YouTube Music search directly to Albums
            "params": "EgWKAQIYAWoMEAMQBBAJEA4QChAF",
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Content-Type": "application/json",
            "Referer": "https://music.youtube.com/",
        }

        try:
            async with session.post(innertube_url, json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    dump = json.dumps(data)
                    # Official album releases on YouTube Music are identified by OLAK5uy_...
                    match = re.search(r'"(OLAK5uy_[a-zA-Z0-9_-]+)"', dump)
                    if match:
                        return self._set_cached_url(cache_key, f"https://music.youtube.com/playlist?list={match.group(1)}")
                    browse_match = re.search(r'"browseId":"(MPREb_[a-zA-Z0-9_-]+)"', dump)
                    if browse_match:
                        return self._set_cached_url(cache_key, f"https://music.youtube.com/browse/{browse_match.group(1)}")
        except Exception:
            pass

        # 2. Fallback: Search YouTube for official OLAK5uy_ album playlist
        try:
            search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query + ' album')}&sp=EgIQAw%3D%3D"
            async with session.get(
                search_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; ShishoBot/1.0)"},
            ) as resp:
                if resp.status == 200:
                    html = await resp.text()
                    match = re.search(r'"playlistId":"(OLAK5uy_[a-zA-Z0-9_-]+)"', html)
                    if match:
                        return self._set_cached_url(cache_key, f"https://music.youtube.com/playlist?list={match.group(1)}")
        except Exception:
            pass

        return self._set_cached_url(cache_key, music_search_fallback)

    async def _lookup_youtube_music_artist_url(self, artist: str) -> str:
        """Resolve an official YouTube Music artist channel link (or search fallback)."""
        clean_artist = (artist or "").strip()
        if not clean_artist:
            return ""

        cache_key = f"ytm:artist:{clean_artist.lower()}"
        cached = self._get_cached_url(cache_key)
        if cached:
            return cached

        encoded = urllib.parse.quote(clean_artist)
        fallback = f"https://music.youtube.com/search?q={encoded}"

        session = await self._get_http_session()
        innertube_url = "https://music.youtube.com/youtubei/v1/search?prettyPrint=false"
        payload = {
            "context": {
                "client": {
                    "clientName": "WEB_REMIX",
                    "clientVersion": "1.20240101.01.00",
                    "hl": "en",
                    "gl": "US",
                }
            },
            "query": clean_artist,
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Content-Type": "application/json",
            "Referer": "https://music.youtube.com/",
        }

        try:
            async with session.post(innertube_url, json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    tabs = data.get("contents", {}).get("tabbedSearchResultsRenderer", {}).get("tabs", [])
                    if tabs:
                        sections = tabs[0].get("tabRenderer", {}).get("content", {}).get("sectionListRenderer", {}).get("contents", [])
                        for s in sections:
                            card = s.get("musicCardShelfRenderer")
                            if card:
                                runs = card.get("title", {}).get("runs", [])
                                if runs and isinstance(runs[0], dict):
                                    ep = runs[0].get("navigationEndpoint", {}).get("browseEndpoint", {})
                                    cid = ep.get("browseId", "")
                                    if cid.startswith("UC"):
                                        return self._set_cached_url(cache_key, f"https://music.youtube.com/channel/{cid}")
        except Exception:
            pass

        return self._set_cached_url(cache_key, fallback)

    async def _lookup_qobuz_url(
        self, title: str, artist: str, kind: str = "song", original_url: str = ""
    ) -> str:
        """Resolve a direct Qobuz store album/release link (or search fallback) for a recommendation."""
        lower_orig = (original_url or "").lower()
        if "qobuz.com/" in lower_orig:
            return original_url

        query = f"{title} {artist}".strip()
        if not query:
            return ""

        cache_key = f"qobuz:{kind}:{title.strip().lower()}:{artist.strip().lower()}"
        cached = self._get_cached_url(cache_key)
        if cached:
            return cached

        encoded = urllib.parse.quote(query)
        search_url = f"https://www.qobuz.com/us-en/search?q={encoded}"
        session = await self._get_http_session()
        try:
            async with session.get(
                search_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; ShishoBot/1.0)"},
            ) as resp:
                if resp.status == 200:
                    html = await resp.text()
                    match = re.search(r'href="(/us-en/album/[^"#?]+)"', html)
                    if match:
                        return self._set_cached_url(cache_key, f"https://www.qobuz.com{match.group(1)}")
        except Exception:
            pass
        return self._set_cached_url(cache_key, search_url)

    async def _download_cover_image(self, image_url: str) -> tuple[str, bytes] | None:
        """Download cover image bytes from a remote URL for PocketBase file upload."""
        if not image_url:
            return None
        session = await self._get_http_session()
        try:
            async with session.get(image_url) as resp:
                if resp.status == 200:
                    body = await resp.read()
                    if body and len(body) <= 5 * 1024 * 1024:
                        ct = (resp.headers.get("Content-Type") or "").lower()
                        ext = "png" if "png" in ct else ("webp" if "webp" in ct else "jpg")
                        return (f"cover.{ext}", body)
        except Exception:
            pass
        return None

    @staticmethod
    def _record_field(record: Any, key: str, default: Any = "") -> Any:
        val = getattr(record, key, None)
        if val is None and hasattr(record, "get"):
            try:
                val = record.get(key)
            except Exception:
                val = None
        return default if val is None else val

    @classmethod
    def _record_to_suggestion_dict(cls, record: Any, pb_url: str = "") -> dict[str, Any]:
        rec_id = str(cls._record_field(record, "id", "") or "")
        coll_id = str(
            cls._record_field(record, "collection_id", "")
            or cls._record_field(record, "collectionId", "")
            or MUSIC_RECOMMENDATIONS_COLLECTION
        )
        raw_cover = cls._record_field(record, "cover", "")
        if isinstance(raw_cover, list):
            cover_name = str(raw_cover[0]) if raw_cover else ""
        else:
            cover_name = str(raw_cover or "")

        cover_url = str(cls._record_field(record, "cover_url", "") or "")
        if cover_name and pb_url and rec_id:
            cover_url = f"{pb_url.rstrip('/')}/api/files/{coll_id}/{rec_id}/{cover_name}"

        title = str(cls._record_field(record, "title", "") or "")
        artist = str(cls._record_field(record, "artist", "") or "")
        kind = str(cls._record_field(record, "kind", "song") or "song").lower()
        if kind not in ("song", "album"):
            kind = "song"
        url = str(cls._record_field(record, "url", "") or "")
        youtube_url = str(cls._record_field(record, "youtube_url", "") or "")
        qobuz_url = str(cls._record_field(record, "qobuz_url", "") or "")
        message = str(cls._record_field(record, "message", "") or "")
        submitter = str(cls._record_field(record, "submitter", "") or "Anonymous")
        suggested_from = str(cls._record_field(record, "suggested_from", "Web Form") or "Web Form")
        created = str(cls._record_field(record, "created", "") or "")
        updated = str(cls._record_field(record, "updated", "") or "")
        raw_public = cls._record_field(record, "is_public", True)
        is_public = bool(raw_public) if raw_public is not None else True

        return {
            "id": rec_id,
            "title": title,
            "artist": artist,
            "kind": kind,
            "url": url,
            "youtube_url": youtube_url,
            "qobuz_url": qobuz_url,
            "message": message,
            "submitter": submitter,
            "suggested_from": suggested_from,
            "created": created,
            "updated": updated,
            "date_suggested": created[:10] if created else "",
            "cover_url": cover_url,
            "is_public": is_public,
        }

    async def _resolve_metadata_from_url(self, url: str) -> tuple[str, str, str, str]:
        """
        Extract (title, artist, kind, thumbnail_url) from a streaming music URL
        using oEmbed and OpenGraph metadata.
        """
        title = ""
        artist = ""
        kind = "song"
        thumb = ""
        lower = (url or "").lower()
        if not lower:
            return title, artist, kind, thumb

        session = await self._get_http_session()

        # 1. YouTube / YouTube Music oEmbed
        if "youtube.com/" in lower or "youtu.be/" in lower:
            try:
                oe_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(url)}&format=json"
                async with session.get(oe_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        raw_title = str(data.get("title") or "").strip()
                        raw_author = re.sub(
                            r"\s*-\s*Topic$",
                            "",
                            str(data.get("author_name") or "").strip(),
                            flags=re.I,
                        ).strip()
                        thumb = str(data.get("thumbnail_url") or "")
                        if " - " in raw_title:
                            parts = raw_title.split(" - ", 1)
                            artist = parts[0].strip()
                            title = parts[1].strip()
                        else:
                            title = raw_title
                            artist = raw_author
                        if "album" in raw_title.lower() or "full album" in raw_title.lower():
                            kind = "album"
                        return title, artist, kind, thumb
            except Exception:
                pass

        # 2. Spotify oEmbed & OpenGraph
        if "open.spotify.com/" in lower:
            if "/album/" in lower:
                kind = "album"
            try:
                oe_url = f"https://open.spotify.com/oembed?url={urllib.parse.quote(url)}"
                async with session.get(oe_url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        title = str(data.get("title") or "").strip()
                        thumb = str(data.get("thumbnail_url") or "")
            except Exception:
                pass

        # 3. Generic OpenGraph Scraping
        try:
            headers = {"User-Agent": "Mozilla/5.0 (compatible; ShishoBot/1.0; +https://shisho.amcloud.dev)"}
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    html = await resp.text()

                    og_title_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_title_m:
                        og_title_m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']', html, re.I)
                    og_title = og_title_m.group(1).strip() if og_title_m else ""

                    og_desc_m = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_desc_m:
                        og_desc_m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:description["\']', html, re.I)
                    og_desc = og_desc_m.group(1).strip() if og_desc_m else ""

                    og_img_m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if not og_img_m:
                        og_img_m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', html, re.I)
                    if og_img_m and not thumb:
                        thumb = og_img_m.group(1).strip()

                    og_type_m = re.search(r'<meta[^>]+property=["\']og:type["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                    if og_type_m and "album" in og_type_m.group(1).lower():
                        kind = "album"

                    if "spotify.com" in lower and og_desc:
                        parts = [p.strip() for p in og_desc.split("·")]
                        if parts and not artist:
                            artist = parts[0]
                        if not title and og_title:
                            title = og_title
                    elif "music.apple.com" in lower and og_title:
                        clean = re.sub(r"\s+on Apple\s+Music.*$", "", og_title, flags=re.I).strip()
                        if " by " in clean:
                            t_part, a_part = clean.split(" by ", 1)
                            if not title:
                                title = t_part.strip()
                            if not artist:
                                artist = a_part.strip()
                    elif "qobuz.com" in lower and og_title:
                        clean = re.sub(r"\s*-\s*Qobuz.*$", "", og_title, flags=re.I).strip()
                        if ", " in clean:
                            t_part, a_part = clean.split(", ", 1)
                            if not title:
                                title = t_part.strip()
                            if not artist:
                                artist = a_part.strip()
                    elif "bandcamp.com" in lower and og_title:
                        if ", by " in og_title:
                            t_part, a_part = og_title.split(", by ", 1)
                            if not title:
                                title = t_part.strip()
                            if not artist:
                                artist = a_part.strip()

                    if not title and og_title:
                        if " - " in og_title:
                            parts = og_title.split(" - ", 1)
                            artist = artist or parts[0].strip()
                            title = parts[1].strip()
                        elif " by " in og_title:
                            parts = og_title.split(" by ", 1)
                            title = parts[0].strip()
                            artist = artist or parts[1].strip()
                        else:
                            title = og_title

                    if not artist and og_desc and "by " in og_desc:
                        m_by = re.search(r"by\s+([^,.\n]+)", og_desc, re.I)
                        if m_by:
                            artist = m_by.group(1).strip()
        except Exception:
            pass

        return title, artist, kind, thumb

    @staticmethod
    def validate_music_suggestion_payload(data: dict[str, Any]) -> dict[str, str]:
        if not isinstance(data, dict):
            raise ValueError("Payload must be a JSON object.")

        def clean_str(val: Any, max_len: int, allow_newlines: bool = False) -> str:
            s = str(val or "")
            if allow_newlines:
                s = "".join(ch for ch in s if ch in "\r\n\t" or not (0 <= ord(ch) < 32 or ord(ch) == 127))
            else:
                s = "".join(ch for ch in s if not (0 <= ord(ch) < 32 or ord(ch) == 127))
            return s.strip()[:max_len].strip()

        title = clean_str(data.get("title", ""), max_len=200)
        artist = clean_str(data.get("artist", ""), max_len=150)
        kind = clean_str(data.get("kind", "song"), max_len=20).lower()
        if kind not in ("song", "album"):
            kind = "song"
        url = clean_str(data.get("url", ""), max_len=400)
        reason = clean_str(data.get("reason", ""), max_len=1000, allow_newlines=True)
        submitter = clean_str(data.get("submitter", ""), max_len=100) or "Anonymous"

        if url:
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("Please provide a valid http:// or https:// link.")

        if not url and (not title or not artist):
            raise ValueError("Please provide either a music link, or both a Song/Album Title and an Artist.")

        return {
            "title": title,
            "artist": artist,
            "kind": kind,
            "url": url,
            "reason": reason,
            "submitter": submitter,
        }

    async def add_music_suggestion(
        self,
        title: str = "",
        artist: str = "",
        kind: str = "song",
        url: str = "",
        reason: str = "",
        submitter: str = "Anonymous",
        suggested_from: str = "Web Form",
        is_public: bool = True,
    ) -> dict[str, Any]:
        clean_kind = kind if kind in ("song", "album") else "song"
        resolved_thumb = ""

        # Auto-extract title and artist from URL if either was omitted
        if url and (not title or not artist):
            res_t, res_a, res_k, res_thumb = await self._resolve_metadata_from_url(url)
            if not title and res_t:
                title = res_t
            if not artist and res_a:
                artist = res_a
            if clean_kind == "song" and res_k == "album":
                clean_kind = "album"
            if res_thumb:
                resolved_thumb = res_thumb

        # Fallback defaults if URL scraping couldn't resolve title/artist
        if not title:
            parsed = urllib.parse.urlparse(url) if url else None
            domain = parsed.netloc.replace("www.", "") if parsed and parsed.netloc else "Music Link"
            title = f"Shared on {domain}" if url else "Untitled Track"
        if not artist:
            artist = "Unknown Artist"

        cover_url, youtube_url, qobuz_url = await asyncio.gather(
            self._lookup_itunes_cover(title, artist, kind=clean_kind),
            self._lookup_youtube_url(title, artist, kind=clean_kind, original_url=url),
            self._lookup_qobuz_url(title, artist, kind=clean_kind, original_url=url),
        )
        if not cover_url and resolved_thumb:
            cover_url = resolved_thumb

        cover_file = await self._download_cover_image(cover_url) if cover_url else None

        def _add_to_pb() -> dict[str, Any]:
            pb = get_pb_client()
            pb_url = get_pb_url()

            pb_entry: dict[str, Any] = {
                "title": title,
                "artist": artist,
                "kind": clean_kind,
                "url": url,
                "youtube_url": youtube_url,
                "qobuz_url": qobuz_url,
                "message": reason,
                "submitter": submitter or "Anonymous",
                "suggested_from": suggested_from,
                "cover_url": cover_url,
                "is_public": bool(is_public),
            }

            files = {"cover": cover_file} if cover_file else None
            if files:
                try:
                    final_payload = prepare_file_upload_payload(pb_entry, files)
                    rec = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).create(final_payload)
                except Exception:
                    rec = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).create(pb_entry)
            else:
                rec = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).create(pb_entry)

            formatted = self._record_to_suggestion_dict(rec, pb_url=pb_url)
            if not formatted.get("cover_url") and cover_url:
                formatted["cover_url"] = cover_url
            if not formatted.get("youtube_url") and youtube_url:
                formatted["youtube_url"] = youtube_url
            if not formatted.get("qobuz_url") and qobuz_url:
                formatted["qobuz_url"] = qobuz_url
            return formatted

        try:
            return await run_in_executor(_add_to_pb)
        except Exception:
            # Fallback to local JSON file if PocketBase is not configured or unreachable
            now_iso = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            entry = {
                "id": uuid.uuid4().hex[:10],
                "title": title,
                "artist": artist,
                "kind": clean_kind,
                "url": url,
                "youtube_url": youtube_url,
                "qobuz_url": qobuz_url,
                "message": reason,
                "submitter": submitter or "Anonymous",
                "suggested_from": suggested_from,
                "created": now_iso,
                "updated": now_iso,
                "date_suggested": now_iso[:10],
                "cover_url": cover_url,
                "is_public": bool(is_public),
            }
            async with self._suggestions_lock:
                items = self._read_suggestions_sync()
                items.insert(0, entry)
                self._write_suggestions_sync(items[:200])
            return entry

    async def get_music_suggestions(self, limit: int = 50) -> list[dict[str, Any]]:
        def _fetch_from_pb() -> list[dict[str, Any]]:
            pb = get_pb_client()
            pb_url = get_pb_url()

            records = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).get_list(
                1,
                limit,
                query_params={
                    "sort": "-created",
                    "filter": "is_public = true",
                },
            )

            items = getattr(records, "items", None) or []
            return [self._record_to_suggestion_dict(r, pb_url=pb_url) for r in items]

        try:
            return await run_in_executor(_fetch_from_pb)
        except Exception:
            async with self._suggestions_lock:
                items = self._read_suggestions_sync()
            public_items = [i for i in items if i.get("is_public", True)]
            return public_items[:limit]

    async def delete_music_suggestion(self, query: str) -> dict[str, Any] | None:
        clean_target = (query or "").strip()
        if not clean_target:
            return None

        def _delete_from_pb() -> dict[str, Any] | None:
            pb = get_pb_client()
            pb_url = get_pb_url()

            # 1. Try exact record ID
            try:
                rec = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).get_one(clean_target)
                if rec:
                    dto = self._record_to_suggestion_dict(rec, pb_url=pb_url)
                    pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).delete(rec.id)
                    return dto
            except Exception:
                pass

            # 2. Search by title or artist
            safe_q = clean_target.replace("\\", "\\\\").replace("'", "\\'")
            try:
                records = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).get_full_list(
                    query_params={"filter": f"title ~ '{safe_q}' || artist ~ '{safe_q}'"}
                )
            except Exception:
                records = pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).get_full_list()

            matched_list = [
                r for r in (records or [])
                if (
                    clean_target.lower() in str(self._record_field(r, "title", "")).lower()
                    or clean_target.lower() in str(self._record_field(r, "artist", "")).lower()
                    or clean_target.lower() == str(self._record_field(r, "id", "")).lower()
                )
            ]
            if not matched_list:
                return None

            matched = matched_list[0]
            for r in matched_list:
                if str(self._record_field(r, "title", "")).lower() == clean_target.lower():
                    matched = r
                    break

            dto = self._record_to_suggestion_dict(matched, pb_url=pb_url)
            pb.collection(MUSIC_RECOMMENDATIONS_COLLECTION).delete(matched.id)
            return dto

        try:
            return await run_in_executor(_delete_from_pb)
        except Exception:
            q = clean_target.lower()
            async with self._suggestions_lock:
                items = self._read_suggestions_sync()
                removed = None
                remaining = []
                for item in items:
                    if removed is None and (
                        str(item.get("id", "")).lower() == q
                        or str(item.get("title", "")).lower() == q
                        or q in str(item.get("title", "")).lower()
                    ):
                        removed = item
                    else:
                        remaining.append(item)
                if removed is not None:
                    self._write_suggestions_sync(remaining)
                return removed

    # =========================================================================
    # Movies & TV Shows (Video) Support
    # =========================================================================

    @staticmethod
    def _normalize_video_type(media_type: str) -> str:
        clean = (media_type or "all").strip().lower()
        if clean in ("tv", "show", "shows", "series"):
            return "show"
        if clean in ("movie", "movies", "film", "films"):
            return "movie"
        if clean in ("season", "seasons"):
            return "season"
        if clean in ("episode", "episodes", "ep"):
            return "episode"
        return "all"

    @staticmethod
    def _extract_tag_list(raw: dict[str, Any], key: str, limit: int | None = None) -> list[str]:
        val = raw.get(key)
        if not val:
            return []
        if isinstance(val, dict):
            val = [val]
        if not isinstance(val, list):
            return []
        tags: list[str] = []
        seen: set[str] = set()
        for entry in val:
            tag = entry.get("tag") if isinstance(entry, dict) else str(entry)
            tag_str = str(tag or "").strip()
            if not tag_str:
                continue
            low = tag_str.lower()
            if low in seen:
                continue
            seen.add(low)
            tags.append(tag_str)
            if limit and len(tags) >= limit:
                break
        return tags

    async def get_video_sections(self, force_refresh: bool = False) -> dict[str, list[dict[str, Any]]]:
        """
        Discover and cache Plex movie and TV show library sections.
        Applies optional comma-separated PLEX_MOVIE_LIBRARY / PLEX_TV_LIBRARY filters.
        Returns {"movies": [...], "shows": [...]}.
        """
        if not self.is_configured:
            return {"movies": [], "shows": []}

        now = time.time()
        if not force_refresh and self._video_sections is not None:
            if (now - self._video_sections_cached_at) < self.section_cache_ttl:
                return {
                    "movies": list(self._video_sections.get("movies", [])),
                    "shows": list(self._video_sections.get("shows", [])),
                }

        async with self._video_section_lock:
            now = time.time()
            if not force_refresh and self._video_sections is not None:
                if (now - self._video_sections_cached_at) < self.section_cache_ttl:
                    return {
                        "movies": list(self._video_sections.get("movies", [])),
                        "shows": list(self._video_sections.get("shows", [])),
                    }

            container = await self._fetch_plex_container("/library/sections")
            dirs = container.get("Directory") or container.get("Metadata") or []
            if isinstance(dirs, dict):
                dirs = [dirs]
            elif not isinstance(dirs, list):
                dirs = []

            movies: list[dict[str, Any]] = []
            shows: list[dict[str, Any]] = []

            for d in dirs:
                if not isinstance(d, dict):
                    continue
                sec_type = str(d.get("type") or "").strip().lower()
                if sec_type not in ("movie", "show"):
                    continue
                key = str(d.get("key") or "").strip()
                title = str(d.get("title") or "").strip()
                if not key:
                    continue

                raw_locs = d.get("Location") or []
                if isinstance(raw_locs, dict):
                    raw_locs = [raw_locs]
                locations: list[str] = []
                for loc in raw_locs:
                    if isinstance(loc, dict) and loc.get("path"):
                        locations.append(str(loc["path"]))
                    elif isinstance(loc, str) and loc:
                        locations.append(loc)

                entry = {
                    "key": key,
                    "title": title,
                    "type": sec_type,
                    "locations": locations,
                }

                if sec_type == "movie":
                    if self._movie_library_filters:
                        if title.lower() not in self._movie_library_filters and key.lower() not in self._movie_library_filters:
                            continue
                    movies.append(entry)
                elif sec_type == "show":
                    if self._tv_library_filters:
                        if title.lower() not in self._tv_library_filters and key.lower() not in self._tv_library_filters:
                            continue
                    shows.append(entry)

            self._video_sections = {"movies": movies, "shows": shows}
            self._video_sections_cached_at = time.time()
            return {"movies": list(movies), "shows": list(shows)}

    def _matches_video_section(
        self,
        media_type: str,
        section_title: str = "",
        section_id: str = "",
    ) -> bool:
        """
        Check if a Plex video item's section matches configured PLEX_MOVIE_LIBRARY / PLEX_TV_LIBRARY filters.
        If no filter is configured for that media type, or no section metadata is provided, returns True.
        """
        norm_type = (media_type or "").strip().lower()
        if norm_type in ("movie", "movies", "film", "films"):
            filters = self._movie_library_filters
            bucket = "movies"
        elif norm_type in ("show", "shows", "season", "seasons", "episode", "episodes", "tv", "series"):
            filters = self._tv_library_filters
            bucket = "shows"
        else:
            return True

        if not filters:
            return True

        sec_title = str(section_title or "").strip()
        sec_id = str(section_id or "").strip()
        if not sec_title and not sec_id:
            return True

        if sec_title and sec_title.lower() in filters:
            return True
        if sec_id:
            if sec_id.lower() in filters:
                return True
            if self._video_sections is not None:
                valid_ids = {str(s.get("key") or "") for s in self._video_sections.get(bucket, [])}
                if sec_id in valid_ids:
                    return True
                return False
        if sec_title:
            return False
        return True

    @staticmethod
    def _format_video_quality(
        resolution: str = "",
        video_codec: str = "",
        dynamic_range: str = "",
        audio_codec: str = "",
        audio_channels: int | None = None,
    ) -> str:
        res_clean = str(resolution or "").strip().lower()
        res_map = {
            "4k": "4K",
            "2160": "4K",
            "2160p": "4K",
            "1080": "1080p",
            "1080p": "1080p",
            "720": "720p",
            "720p": "720p",
            "576": "576p",
            "480": "480p",
            "480p": "480p",
            "sd": "SD",
        }
        res_label = res_map.get(res_clean, res_clean.upper() if res_clean else "")
        dr_label = str(dynamic_range or "").strip()
        res_part = f"{res_label} {dr_label}".strip() if (res_label or dr_label) else ""

        v_clean = str(video_codec or "").strip().lower()
        v_map = {
            "hevc": "HEVC",
            "h265": "HEVC",
            "x265": "HEVC",
            "h264": "H.264",
            "avc": "H.264",
            "x264": "H.264",
            "av1": "AV1",
            "vp9": "VP9",
            "mpeg2video": "MPEG-2",
            "vc1": "VC-1",
        }
        v_label = v_map.get(v_clean, v_clean.upper() if v_clean else "")

        a_clean = str(audio_codec or "").strip().lower()
        a_map = {
            "dca": "DTS",
            "dts": "DTS",
            "dts-hd": "DTS-HD",
            "eac3": "EAC3",
            "ac3": "AC3",
            "truehd": "TrueHD",
            "aac": "AAC",
            "mpeg4": "AAC",
            "flac": "FLAC",
            "opus": "Opus",
            "mp3": "MP3",
            "pcm": "PCM",
        }
        a_label = a_map.get(a_clean, a_clean.upper() if a_clean else "")

        ch_map = {
            8: "7.1",
            6: "5.1",
            3: "2.1",
            2: "2.0",
            1: "1.0",
        }
        ch_label = ""
        if audio_channels is not None:
            try:
                ch_int = int(audio_channels)
                ch_label = ch_map.get(ch_int, f"{ch_int}ch" if ch_int > 0 else "")
            except (TypeError, ValueError):
                ch_label = ""
        audio_part = f"{a_label} {ch_label}".strip() if a_label else ch_label

        parts = [p for p in (res_part, v_label, audio_part) if p]
        return " • ".join(parts)

    def _extract_video_stream_info_json(self, raw: dict[str, Any]) -> dict[str, Any]:
        resolution = ""
        video_codec = ""
        dynamic_range = ""
        audio_codec = ""
        audio_channels: int | None = None
        bitrate_kbps: int | None = None
        file_path: str | None = None
        file_size: int | None = None

        media_list = raw.get("Media")
        if isinstance(media_list, dict):
            media_list = [media_list]
        if isinstance(media_list, list) and media_list:
            m0 = media_list[0] if isinstance(media_list[0], dict) else {}
            resolution = str(m0.get("videoResolution") or "").strip()
            video_codec = str(m0.get("videoCodec") or "").strip()
            audio_codec = str(m0.get("audioCodec") or "").strip()
            if m0.get("audioChannels") is not None:
                try:
                    audio_channels = int(m0["audioChannels"])
                except (TypeError, ValueError):
                    pass
            if m0.get("bitrate") is not None:
                try:
                    bitrate_kbps = int(m0["bitrate"])
                except (TypeError, ValueError):
                    pass

            parts = m0.get("Part")
            if isinstance(parts, dict):
                parts = [parts]
            if isinstance(parts, list) and parts:
                p0 = parts[0] if isinstance(parts[0], dict) else {}
                raw_file = p0.get("file") or m0.get("file")
                if raw_file:
                    file_path = str(raw_file).strip()
                raw_size = p0.get("size") or m0.get("size")
                if raw_size is not None:
                    try:
                        file_size = int(raw_size)
                    except (TypeError, ValueError):
                        pass

                streams = p0.get("Stream")
                if isinstance(streams, dict):
                    streams = [streams]
                if isinstance(streams, list):
                    for st in streams:
                        if not isinstance(st, dict):
                            continue
                        st_type = str(st.get("streamType", ""))
                        if st_type == "1":
                            if not video_codec and st.get("codec"):
                                video_codec = str(st["codec"]).strip()
                            dovi = st.get("DOVIPresent")
                            color_trc = str(st.get("colorTrc") or "").strip().lower()
                            disp = str(st.get("displayTitle") or "").strip().lower()
                            if str(dovi).lower() in ("1", "true") or "dolby vision" in disp or "dovi" in disp:
                                dynamic_range = "Dolby Vision"
                            elif not dynamic_range and (
                                color_trc in ("smpte2084", "arib-std-b67")
                                or "hdr" in disp
                            ):
                                dynamic_range = "HDR"
                            if not resolution and st.get("height") is not None:
                                try:
                                    h = int(st["height"])
                                    if h >= 1800:
                                        resolution = "4k"
                                    elif h >= 900:
                                        resolution = "1080"
                                    elif h >= 600:
                                        resolution = "720"
                                    elif h > 0:
                                        resolution = "480"
                                except (TypeError, ValueError):
                                    pass
                        elif st_type == "2":
                            if not audio_codec and st.get("codec"):
                                audio_codec = str(st["codec"]).strip()
                            if audio_channels is None and st.get("channels") is not None:
                                try:
                                    audio_channels = int(st["channels"])
                                except (TypeError, ValueError):
                                    pass

        if not file_path:
            raw_f = raw.get("file") or raw.get("file_path")
            if raw_f:
                file_path = str(raw_f).strip()

        file_name = os.path.basename(file_path) if file_path else None
        folder_path = os.path.dirname(file_path) if file_path else None
        quality_label = self._format_video_quality(
            resolution=resolution,
            video_codec=video_codec,
            dynamic_range=dynamic_range,
            audio_codec=audio_codec,
            audio_channels=audio_channels,
        )
        return {
            "video_resolution": resolution or None,
            "video_codec": video_codec or None,
            "video_dynamic_range": dynamic_range or None,
            "audio_codec": audio_codec.upper() if audio_codec else None,
            "audio_channels": audio_channels,
            "bitrate_kbps": bitrate_kbps,
            "video_quality": quality_label or None,
            "file_path": file_path,
            "file_name": file_name,
            "folder_path": folder_path,
            "file_size": file_size,
        }

    def _extract_video_stream_info_xml(self, elem: ET.Element) -> dict[str, Any]:
        resolution = ""
        video_codec = ""
        dynamic_range = ""
        audio_codec = ""
        audio_channels: int | None = None
        bitrate_kbps: int | None = None
        file_path: str | None = None
        file_size: int | None = None

        media_elem = elem.find("Media")
        if media_elem is not None:
            resolution = (media_elem.attrib.get("videoResolution") or "").strip()
            video_codec = (media_elem.attrib.get("videoCodec") or "").strip()
            audio_codec = (media_elem.attrib.get("audioCodec") or "").strip()
            raw_ch = media_elem.attrib.get("audioChannels")
            if raw_ch is not None:
                try:
                    audio_channels = int(raw_ch)
                except (TypeError, ValueError):
                    pass
            raw_br = media_elem.attrib.get("bitrate")
            if raw_br is not None:
                try:
                    bitrate_kbps = int(raw_br)
                except (TypeError, ValueError):
                    pass

            part_elem = media_elem.find("Part")
            if part_elem is not None:
                raw_file = part_elem.attrib.get("file") or media_elem.attrib.get("file")
                if raw_file:
                    file_path = raw_file.strip()
                raw_size = part_elem.attrib.get("size") or media_elem.attrib.get("size")
                if raw_size is not None:
                    try:
                        file_size = int(raw_size)
                    except (TypeError, ValueError):
                        pass

                for st_elem in part_elem.findall("Stream"):
                    st_type = st_elem.attrib.get("streamType", "")
                    if st_type == "1":
                        if not video_codec and st_elem.attrib.get("codec"):
                            video_codec = st_elem.attrib["codec"].strip()
                        dovi = st_elem.attrib.get("DOVIPresent", "")
                        color_trc = (st_elem.attrib.get("colorTrc") or "").strip().lower()
                        disp = (st_elem.attrib.get("displayTitle") or "").strip().lower()
                        if str(dovi).lower() in ("1", "true") or "dolby vision" in disp or "dovi" in disp:
                            dynamic_range = "Dolby Vision"
                        elif not dynamic_range and (
                            color_trc in ("smpte2084", "arib-std-b67") or "hdr" in disp
                        ):
                            dynamic_range = "HDR"
                    elif st_type == "2":
                        if not audio_codec and st_elem.attrib.get("codec"):
                            audio_codec = st_elem.attrib["codec"].strip()
                        if audio_channels is None and st_elem.attrib.get("channels"):
                            try:
                                audio_channels = int(st_elem.attrib["channels"])
                            except (TypeError, ValueError):
                                pass

        file_name = os.path.basename(file_path) if file_path else None
        folder_path = os.path.dirname(file_path) if file_path else None
        quality_label = self._format_video_quality(
            resolution=resolution,
            video_codec=video_codec,
            dynamic_range=dynamic_range,
            audio_codec=audio_codec,
            audio_channels=audio_channels,
        )
        return {
            "video_resolution": resolution or None,
            "video_codec": video_codec or None,
            "video_dynamic_range": dynamic_range or None,
            "audio_codec": audio_codec.upper() if audio_codec else None,
            "audio_channels": audio_channels,
            "bitrate_kbps": bitrate_kbps,
            "video_quality": quality_label or None,
            "file_path": file_path,
            "file_name": file_name,
            "folder_path": folder_path,
            "file_size": file_size,
        }

    def _extract_video_dict(
        self,
        raw: dict[str, Any],
        state: str = "stopped",
        player_name: str = "",
    ) -> dict[str, Any]:
        rating_key = str(raw.get("ratingKey") or "").strip()
        if not rating_key:
            raw_key = str(raw.get("key") or "").strip()
            m_rk = re.search(r"/library/metadata/(\d+)", raw_key)
            rating_key = m_rk.group(1) if m_rk else raw_key
        media_type = str(raw.get("type") or "movie").strip().lower()
        title = str(raw.get("title") or "Untitled").strip()

        if media_type == "episode":
            show_title = str(raw.get("grandparentTitle") or "").strip()
            season_title = str(raw.get("parentTitle") or "").strip()
        elif media_type == "season":
            show_title = str(raw.get("parentTitle") or "").strip()
            season_title = title
        elif media_type == "show":
            show_title = title
            season_title = ""
        else:
            show_title = ""
            season_title = ""

        def _safe_int(val: Any) -> int | None:
            if val is None or val == "":
                return None
            try:
                return int(val)
            except (TypeError, ValueError):
                return None

        def _safe_float(val: Any) -> float | None:
            if val is None or val == "":
                return None
            try:
                return float(val)
            except (TypeError, ValueError):
                return None

        season_number: int | None = None
        episode_number: int | None = None
        episode_code = ""
        if media_type == "episode":
            season_number = _safe_int(raw.get("parentIndex"))
            episode_number = _safe_int(raw.get("index"))
            if season_number is not None and episode_number is not None:
                episode_code = f"S{season_number:02d}E{episode_number:02d}"
            elif episode_number is not None:
                episode_code = f"E{episode_number:02d}"
        elif media_type == "season":
            season_number = _safe_int(raw.get("index"))
            if season_number is not None:
                episode_code = f"S{season_number:02d}"

        year = _safe_int(raw.get("year") or raw.get("parentYear") or raw.get("grandparentYear"))
        duration_ms = max(0, _safe_int(raw.get("duration")) or 0)
        progress_ms = max(0, _safe_int(raw.get("viewOffset")) or 0)
        if duration_ms > 0 and progress_ms > duration_ms:
            progress_ms = duration_ms
        progress_percent = (
            round((progress_ms / duration_ms) * 100, 2) if duration_ms > 0 else 0.0
        )

        view_count = _safe_int(raw.get("viewCount")) or 0
        viewed_leaf_count = _safe_int(raw.get("viewedLeafCount"))
        leaf_count = _safe_int(raw.get("leafCount"))
        child_count = _safe_int(raw.get("childCount"))
        last_watched_at = _safe_int(raw.get("lastViewedAt") or raw.get("viewedAt"))
        if media_type in ("show", "season"):
            watched = bool(
                leaf_count is not None
                and leaf_count > 0
                and viewed_leaf_count is not None
                and viewed_leaf_count >= leaf_count
            )
        else:
            if view_count == 0 and raw.get("viewedAt") is not None:
                view_count = 1
            watched = view_count > 0

        raw_user_rating = _safe_float(raw.get("userRating"))
        user_rating = round(raw_user_rating / 2.0, 1) if raw_user_rating is not None and raw_user_rating > 0 else None

        thumb_raw = (
            raw.get("thumb")
            or raw.get("parentThumb")
            or raw.get("grandparentThumb")
            or ""
        )
        thumb_path = self._sanitize_thumb_path(str(thumb_raw))
        version_key = self._cover_version_key(rating_key, thumb_path) if thumb_path else ""
        if version_key and thumb_path:
            self._register_thumb(version_key, thumb_path)

        raw_file = str(raw.get("file_path") or raw.get("file") or "").strip() or None
        file_name = os.path.basename(raw_file) if raw_file else None
        folder_path = os.path.dirname(raw_file) if raw_file else None

        return {
            "rating_key": rating_key,
            "parent_rating_key": str(raw.get("parentRatingKey") or ""),
            "grandparent_rating_key": str(raw.get("grandparentRatingKey") or ""),
            "media_type": media_type,
            "title": title,
            "show_title": show_title,
            "season_title": season_title,
            "season_number": season_number,
            "episode_number": episode_number,
            "episode_code": episode_code,
            "year": year,
            "originally_available_at": str(raw.get("originallyAvailableAt") or "").strip(),
            "content_rating": str(raw.get("contentRating") or "").strip(),
            "studio": str(raw.get("studio") or "").strip(),
            "tagline": str(raw.get("tagline") or "").strip(),
            "summary": str(raw.get("summary") or "").strip(),
            "rating": _safe_float(raw.get("rating")),
            "audience_rating": _safe_float(raw.get("audienceRating")),
            "user_rating": user_rating,
            "genres": self._extract_tag_list(raw, "Genre"),
            "directors": self._extract_tag_list(raw, "Director"),
            "writers": self._extract_tag_list(raw, "Writer"),
            "cast": self._extract_tag_list(raw, "Role", limit=8),
            "duration_ms": duration_ms,
            "progress_ms": progress_ms,
            "progress_percent": progress_percent,
            "view_count": view_count,
            "viewed_leaf_count": viewed_leaf_count,
            "leaf_count": leaf_count,
            "child_count": child_count,
            "watched": watched,
            "last_watched_at": last_watched_at,
            "added_at": _safe_int(raw.get("addedAt")),
            "library_section": str(raw.get("librarySectionTitle") or "").strip(),
            "section_id": str(raw.get("librarySectionID") or "").strip(),
            "state": state,
            "player": player_name,
            "thumb_path": thumb_path,
            "cover_version": version_key,
            "file_path": raw_file,
            "file_name": file_name,
            "folder_path": folder_path,
            "updated_at": time.time(),
        }

    def _format_public_video(
        self,
        raw_item: dict[str, Any],
        base_url: str = "",
        elapsed_sec: float = 0.0,
        state: str = "stopped",
    ) -> dict[str, Any]:
        item = dict(raw_item)
        thumb_path = item.pop("thumb_path", "")
        cover_version = item.pop("cover_version", "")
        if cover_version and thumb_path:
            self._register_thumb(cover_version, thumb_path)

        duration_ms = int(item.get("duration_ms", 0) or 0)
        progress_ms = int(item.get("progress_ms", 0) or 0)
        if state == "playing" and elapsed_sec > 0:
            progress_ms = progress_ms + int(elapsed_sec * 1000)
            if duration_ms > 0:
                progress_ms = min(duration_ms, progress_ms)
            item["progress_ms"] = progress_ms
            item["progress_percent"] = (
                round((progress_ms / duration_ms) * 100, 2) if duration_ms > 0 else 0.0
            )

        if thumb_path and cover_version:
            prefix = base_url.rstrip("/") if base_url else ""
            item["cover_url"] = f"{prefix}/api/plex/cover?v={cover_version}"
        else:
            item["cover_url"] = None

        return item

    def _format_watch_response(
        self,
        internal_state: dict[str, Any],
        base_url: str = "",
        elapsed_sec: float = 0.0,
    ) -> dict[str, Any]:
        is_playing = bool(internal_state.get("is_playing", False))
        state = str(internal_state.get("state", "stopped"))
        raw_item = internal_state.get("item")
        raw_sessions = internal_state.get("sessions") or []

        formatted_sessions = [
            self._format_public_video(
                s,
                base_url=base_url,
                elapsed_sec=elapsed_sec if str(s.get("state", "")) == "playing" else 0.0,
                state=str(s.get("state", "stopped")),
            )
            for s in raw_sessions
        ]

        if not raw_item:
            return {
                "configured": self.is_configured,
                "is_playing": False,
                "state": "stopped",
                "item": None,
                "sessions": formatted_sessions,
            }

        item = self._format_public_video(
            raw_item,
            base_url=base_url,
            elapsed_sec=elapsed_sec,
            state=state,
        )
        return {
            "configured": self.is_configured,
            "is_playing": is_playing,
            "state": state,
            "item": item,
            "sessions": formatted_sessions,
        }

    async def get_video_cover_image(self, version_key: str = "") -> tuple[bytes, str] | None:
        """Fetch and cache poster/cover art bytes for a known version_key or current watched video."""
        if not self.is_configured:
            return None

        clean_key = (version_key or "").strip()
        if clean_key:
            return await self.get_cover_image(version_key=clean_key)

        if not self._current_video_thumb_path:
            await self.get_now_watching()

        thumb_path = self._sanitize_thumb_path(self._current_video_thumb_path)
        if not thumb_path:
            return None

        ver = self._cover_version_key("video", thumb_path)
        self._register_thumb(ver, thumb_path)
        return await self.get_cover_image(version_key=ver)

    def _parse_json_video_sessions(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        container = payload.get("MediaContainer") or {}
        metadata = container.get("Metadata") or []
        if isinstance(metadata, dict):
            metadata = [metadata]
        items: list[dict[str, Any]] = []
        for entry in metadata:
            if not isinstance(entry, dict):
                continue
            media_type = str(entry.get("type", "")).lower()
            if media_type not in ("movie", "episode"):
                continue

            sec_title = str(entry.get("librarySectionTitle") or "")
            sec_id = str(entry.get("librarySectionID") or "")
            if not self._matches_video_section(media_type, sec_title, sec_id):
                continue

            user_obj = entry.get("User") or {}
            user_title = str(user_obj.get("title", "")) if isinstance(user_obj, dict) else ""
            user_id = str(user_obj.get("id", "")) if isinstance(user_obj, dict) else ""
            if not self._matches_user(user_title, user_id):
                continue

            player_obj = entry.get("Player") or {}
            state = (
                str(player_obj.get("state", "playing")).lower()
                if isinstance(player_obj, dict)
                else "playing"
            )
            player_name = (
                str(player_obj.get("product") or player_obj.get("title") or "")
                if isinstance(player_obj, dict)
                else ""
            )

            video_info = self._extract_video_stream_info_json(entry)
            item = self._extract_video_dict(entry, state=state, player_name=player_name)
            item.update(video_info)
            items.append(item)
        return items

    def _parse_xml_video_sessions(self, xml_text: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return items

        for elem in root:
            tag_lower = elem.tag.lower()
            item_type = (elem.attrib.get("type") or "").lower()
            if tag_lower != "video" and item_type not in ("movie", "episode"):
                continue
            if item_type and item_type not in ("movie", "episode"):
                continue

            effective_type = item_type or "movie"
            sec_title = str(elem.attrib.get("librarySectionTitle") or "")
            sec_id = str(elem.attrib.get("librarySectionID") or "")
            if not self._matches_video_section(effective_type, sec_title, sec_id):
                continue

            user_elem = elem.find("User")
            user_title = user_elem.attrib.get("title", "") if user_elem is not None else ""
            user_id = user_elem.attrib.get("id", "") if user_elem is not None else ""
            if not self._matches_user(user_title, user_id):
                continue

            player_elem = elem.find("Player")
            state = (
                player_elem.attrib.get("state", "playing").lower()
                if player_elem is not None
                else "playing"
            )
            player_name = (
                (player_elem.attrib.get("product") or player_elem.attrib.get("title") or "")
                if player_elem is not None
                else ""
            )

            video_info = self._extract_video_stream_info_xml(elem)
            raw_attrib = dict(elem.attrib)
            if "type" not in raw_attrib:
                raw_attrib["type"] = effective_type
            item = self._extract_video_dict(raw_attrib, state=state, player_name=player_name)
            item.update(video_info)
            items.append(item)
        return items

    async def _fetch_recent_video_from_plex(self) -> dict[str, Any] | None:
        """Fallback to fetch the most recently watched movie or episode from Plex."""
        sections = await self.get_video_sections()
        account_id = await self.get_user_account_id() if self.plex_user else None
        acc_param = f"&accountID={urllib.parse.quote(account_id)}" if account_id else ""
        queries: list[tuple[str, str]] = []

        movie_sections = sections.get("movies") or []
        if movie_sections:
            for sec in movie_sections:
                queries.append((
                    "movie",
                    f"/library/sections/{sec['key']}/all?type=1&unwatched=0&sort=lastViewedAt:desc"
                    "&X-Plex-Container-Start=0&X-Plex-Container-Size=2",
                ))
                queries.append((
                    "history",
                    f"/status/sessions/history/all?sort=viewedAt:desc&librarySectionID={sec['key']}{acc_param}"
                    "&X-Plex-Container-Start=0&X-Plex-Container-Size=5",
                ))
        elif not self._movie_library_filters:
            queries.append((
                "movie",
                "/library/all?type=1&unwatched=0&sort=lastViewedAt:desc"
                "&X-Plex-Container-Start=0&X-Plex-Container-Size=2",
            ))

        show_sections = sections.get("shows") or []
        if show_sections:
            for sec in show_sections:
                queries.append((
                    "episode",
                    f"/library/sections/{sec['key']}/all?type=4&unwatched=0&sort=lastViewedAt:desc"
                    "&X-Plex-Container-Start=0&X-Plex-Container-Size=2",
                ))
                queries.append((
                    "history",
                    f"/status/sessions/history/all?sort=viewedAt:desc&librarySectionID={sec['key']}{acc_param}"
                    "&X-Plex-Container-Start=0&X-Plex-Container-Size=5",
                ))
        elif not self._tv_library_filters:
            queries.append((
                "episode",
                "/library/all?type=4&unwatched=0&sort=lastViewedAt:desc"
                "&X-Plex-Container-Start=0&X-Plex-Container-Size=2",
            ))

        if not movie_sections and not show_sections and not self._movie_library_filters and not self._tv_library_filters:
            queries.append((
                "history",
                f"/status/sessions/history/all?sort=viewedAt:desc{acc_param}"
                "&X-Plex-Container-Start=0&X-Plex-Container-Size=10",
            ))

        if not queries:
            return None

        batches = await asyncio.gather(*(self._fetch_plex_items(path) for _, path in queries))
        candidates: list[dict[str, Any]] = []
        for (expected_type, _), raw_items in zip(queries, batches):
            for raw in raw_items:
                if not isinstance(raw, dict):
                    continue
                if expected_type == "history":
                    raw_acc = raw.get("accountID")
                    if account_id and raw_acc is not None and str(raw_acc).strip() != str(account_id):
                        continue
                    item_type = str(raw.get("type") or "").lower()
                    if item_type not in ("movie", "episode"):
                        continue
                else:
                    item_type = str(raw.get("type") or expected_type).lower()
                sec_title = str(raw.get("librarySectionTitle") or "")
                sec_id = str(raw.get("librarySectionID") or "")
                if not self._matches_video_section(item_type, sec_title, sec_id):
                    continue
                raw_copy = dict(raw)
                if expected_type != "history":
                    raw_copy.setdefault("type", expected_type)
                item = self._extract_video_dict(raw_copy, state="stopped")
                item.update(self._extract_video_stream_info_json(raw_copy))
                candidates.append(item)

        if not candidates:
            return None
        candidates.sort(key=lambda x: int(x.get("last_watched_at") or 0), reverse=True)
        return candidates[0]

    async def get_now_watching(self, base_url: str = "") -> dict[str, Any]:
        """Fetch active Plex movie/TV playback sessions, or the most recently watched item when idle."""
        if not self.is_configured:
            return {
                "configured": False,
                "is_playing": False,
                "state": "stopped",
                "item": None,
                "sessions": [],
            }

        now = time.time()
        if self._cached_watch_payload is not None and (now - self._cached_watch_at) < self.cache_ttl:
            return self._format_watch_response(
                self._cached_watch_payload,
                base_url=base_url,
                elapsed_sec=max(0.0, now - self._cached_watch_at),
            )

        async with self._watch_lock:
            now = time.time()
            if self._cached_watch_payload is not None and (now - self._cached_watch_at) < self.cache_ttl:
                return self._format_watch_response(
                    self._cached_watch_payload,
                    base_url=base_url,
                    elapsed_sec=max(0.0, now - self._cached_watch_at),
                )

            await self.get_video_sections()

            active_sessions: list[dict[str, Any]] = []
            session = await self._get_http_session()
            sessions_url = f"{self.plex_url}/status/sessions"

            try:
                async with session.get(sessions_url, headers=self._plex_headers()) as resp:
                    if resp.status == 200:
                        content_type = resp.headers.get("Content-Type", "").lower()
                        if "json" in content_type:
                            data = await resp.json()
                            active_sessions = self._parse_json_video_sessions(data)
                        else:
                            text = await resp.text()
                            try:
                                data = json.loads(text)
                                active_sessions = self._parse_json_video_sessions(data)
                            except Exception:
                                active_sessions = self._parse_xml_video_sessions(text)
            except Exception:
                active_sessions = []

            if active_sessions:
                active_sessions.sort(
                    key=lambda v: self._state_priority(v.get("state", "")),
                    reverse=True,
                )
                chosen = active_sessions[0]
                state = chosen.get("state", "playing")
                is_playing = state in ("playing", "buffering")

                if chosen.get("thumb_path"):
                    self._current_video_thumb_path = chosen["thumb_path"]

                last_snapshot = dict(chosen)
                last_snapshot["last_watched_at"] = int(time.time())
                self._last_watched = last_snapshot
                if chosen.get("rating_key") and chosen["rating_key"] != self._last_watched_persisted_key:
                    self._last_watched_persisted_key = chosen["rating_key"]
                    self._save_last_watched(last_snapshot)

                self._cached_watch_payload = {
                    "is_playing": is_playing,
                    "state": state,
                    "item": chosen,
                    "sessions": active_sessions,
                }
            else:
                if self._last_watched is None and not self._watch_history_checked:
                    self._watch_history_checked = True
                    recent = await self._fetch_recent_video_from_plex()
                    if recent:
                        self._last_watched = recent
                        if recent.get("thumb_path"):
                            self._current_video_thumb_path = recent["thumb_path"]
                        self._save_last_watched(recent)

                idle_item = None
                if self._last_watched:
                    idle_item = dict(self._last_watched)
                    idle_item["state"] = "stopped"
                    idle_item["progress_ms"] = 0
                    idle_item["progress_percent"] = 0.0
                    if idle_item.get("thumb_path"):
                        self._current_video_thumb_path = idle_item["thumb_path"]

                self._cached_watch_payload = {
                    "is_playing": False,
                    "state": "stopped",
                    "item": idle_item,
                    "sessions": [],
                }

            self._cached_watch_at = time.time()
            return self._format_watch_response(self._cached_watch_payload, base_url=base_url)

    async def get_watch_history(
        self,
        base_url: str = "",
        media_type: str = "all",
        limit: int = 15,
        include_on_deck: bool = True,
    ) -> dict[str, Any]:
        """Fetch recently watched movies, TV episodes, shows, and On Deck / Continue Watching from Plex."""
        if not self.is_configured:
            return {
                "configured": False,
                "recently_watched": [],
                "recent_movies": [],
                "recent_episodes": [],
                "recent_shows": [],
                "on_deck": [],
            }

        clean_type = self._normalize_video_type(media_type)
        if clean_type not in ("all", "movie", "show", "episode"):
            clean_type = "all"
        safe_limit = max(1, min(int(limit or 15), 50))

        now = time.time()
        if self._cached_watch_history is None or (now - self._cached_watch_history_at) >= self.watch_history_cache_ttl:
            async with self._watch_history_lock:
                now = time.time()
                if self._cached_watch_history is None or (now - self._cached_watch_history_at) >= self.watch_history_cache_ttl:
                    sections = await self.get_video_sections()
                    account_id = await self.get_user_account_id() if self.plex_user else None
                    acc_param = f"&accountID={urllib.parse.quote(account_id)}" if account_id else ""
                    movie_sections = sections.get("movies") or []
                    show_sections = sections.get("shows") or []

                    movie_paths: list[str] = []
                    history_paths: list[str] = []
                    if movie_sections:
                        movie_paths = [
                            f"/library/sections/{s['key']}/all?type=1&unwatched=0&sort=lastViewedAt:desc"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=25"
                            for s in movie_sections
                        ]
                        history_paths.extend(
                            f"/status/sessions/history/all?sort=viewedAt:desc&librarySectionID={s['key']}{acc_param}"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=25"
                            for s in movie_sections
                        )
                    elif not self._movie_library_filters:
                        movie_paths = [
                            "/library/all?type=1&unwatched=0&sort=lastViewedAt:desc"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=25"
                        ]

                    episode_paths: list[str] = []
                    show_paths: list[str] = []
                    if show_sections:
                        episode_paths = [
                            f"/library/sections/{s['key']}/all?type=4&unwatched=0&sort=lastViewedAt:desc"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=25"
                            for s in show_sections
                        ]
                        show_paths = [
                            f"/library/sections/{s['key']}/all?type=2&sort=lastViewedAt:desc"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=15"
                            for s in show_sections
                        ]
                        history_paths.extend(
                            f"/status/sessions/history/all?sort=viewedAt:desc&librarySectionID={s['key']}{acc_param}"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=25"
                            for s in show_sections
                        )
                    elif not self._tv_library_filters:
                        episode_paths = [
                            "/library/all?type=4&unwatched=0&sort=lastViewedAt:desc"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=25"
                        ]
                        show_paths = [
                            "/library/all?type=2&sort=lastViewedAt:desc"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=15"
                        ]

                    if not movie_sections and not show_sections and not self._movie_library_filters and not self._tv_library_filters:
                        history_paths.append(
                            f"/status/sessions/history/all?sort=viewedAt:desc{acc_param}"
                            "&X-Plex-Container-Start=0&X-Plex-Container-Size=50"
                        )

                    tasks: list[tuple[str, Any]] = []
                    for p in movie_paths:
                        tasks.append(("movie", self._fetch_plex_items(p)))
                    for p in episode_paths:
                        tasks.append(("episode", self._fetch_plex_items(p)))
                    for p in show_paths:
                        tasks.append(("show", self._fetch_plex_items(p)))
                    for p in history_paths:
                        tasks.append(("history", self._fetch_plex_items(p)))
                    tasks.append(("on_deck", self._fetch_plex_items("/hubs/continueWatching/items?X-Plex-Container-Start=0&X-Plex-Container-Size=15")))
                    tasks.append(("on_deck", self._fetch_plex_items("/library/onDeck?X-Plex-Container-Start=0&X-Plex-Container-Size=15")))

                    results = await asyncio.gather(*(coro for _, coro in tasks))

                    movies_by_key: dict[str, dict[str, Any]] = {}
                    episodes_by_key: dict[str, dict[str, Any]] = {}
                    shows_by_key: dict[str, dict[str, Any]] = {}
                    on_deck: list[dict[str, Any]] = []
                    seen_deck: set[str] = set()

                    def _merge_video(target: dict[str, dict[str, Any]], key: str, item: dict[str, Any]) -> None:
                        existing = target.get(key)
                        if existing is None:
                            target[key] = item
                            return
                        new_ts = int(item.get("last_watched_at") or 0)
                        old_ts = int(existing.get("last_watched_at") or 0)
                        if new_ts > old_ts:
                            existing["last_watched_at"] = new_ts
                        if not existing.get("watched") and item.get("watched"):
                            existing["watched"] = True
                        if int(item.get("view_count") or 0) > int(existing.get("view_count") or 0):
                            existing["view_count"] = item["view_count"]

                    for (kind, _), raw_items in zip(tasks, results):
                        for raw in raw_items:
                            if not isinstance(raw, dict):
                                continue
                            rk = str(raw.get("ratingKey") or "").strip()
                            if not rk:
                                raw_key = str(raw.get("key") or "").strip()
                                m_rk = re.search(r"/library/metadata/(\d+)", raw_key)
                                rk = m_rk.group(1) if m_rk else raw_key
                            if not rk:
                                continue

                            if kind == "on_deck":
                                item_type = str(raw.get("type") or "").lower()
                                if item_type not in ("movie", "episode"):
                                    continue
                                sec_title = str(raw.get("librarySectionTitle") or "")
                                sec_id = str(raw.get("librarySectionID") or "")
                                if not self._matches_video_section(item_type, sec_title, sec_id):
                                    continue
                                if rk in seen_deck:
                                    continue
                                seen_deck.add(rk)
                                v = self._extract_video_dict(raw, state="stopped")
                                v.update(self._extract_video_stream_info_json(raw))
                                on_deck.append(v)
                            elif kind == "history":
                                raw_acc = raw.get("accountID")
                                if account_id and raw_acc is not None and str(raw_acc).strip() != str(account_id):
                                    continue
                                item_type = str(raw.get("type") or "").lower()
                                if item_type not in ("movie", "episode"):
                                    continue
                                sec_title = str(raw.get("librarySectionTitle") or "")
                                sec_id = str(raw.get("librarySectionID") or "")
                                if not self._matches_video_section(item_type, sec_title, sec_id):
                                    continue
                                v = self._extract_video_dict(raw, state="stopped")
                                v.update(self._extract_video_stream_info_json(raw))
                                if item_type == "movie":
                                    _merge_video(movies_by_key, rk, v)
                                else:
                                    _merge_video(episodes_by_key, rk, v)
                            else:
                                raw_copy = dict(raw)
                                raw_copy.setdefault("type", kind)
                                item_type = str(raw_copy.get("type") or kind).lower()
                                sec_title = str(raw_copy.get("librarySectionTitle") or "")
                                sec_id = str(raw_copy.get("librarySectionID") or "")
                                if not self._matches_video_section(item_type, sec_title, sec_id):
                                    continue
                                if kind == "show":
                                    has_watch = (
                                        raw_copy.get("lastViewedAt") is not None
                                        or int(raw_copy.get("viewedLeafCount") or 0) > 0
                                        or int(raw_copy.get("viewCount") or 0) > 0
                                    )
                                    if not has_watch:
                                        continue
                                v = self._extract_video_dict(raw_copy, state="stopped")
                                if kind in ("movie", "episode"):
                                    v.update(self._extract_video_stream_info_json(raw_copy))
                                if kind == "movie":
                                    _merge_video(movies_by_key, rk, v)
                                elif kind == "episode":
                                    _merge_video(episodes_by_key, rk, v)
                                elif kind == "show":
                                    _merge_video(shows_by_key, rk, v)

                    recent_movies = sorted(
                        movies_by_key.values(),
                        key=lambda x: int(x.get("last_watched_at") or 0),
                        reverse=True,
                    )
                    recent_episodes = sorted(
                        episodes_by_key.values(),
                        key=lambda x: int(x.get("last_watched_at") or 0),
                        reverse=True,
                    )
                    recent_shows = sorted(
                        shows_by_key.values(),
                        key=lambda x: int(x.get("last_watched_at") or 0),
                        reverse=True,
                    )

                    # Synthesize recent_shows from recent_episodes when show-level library query is empty
                    if not recent_shows and recent_episodes:
                        synth_shows: dict[str, dict[str, Any]] = {}
                        for ep in recent_episodes:
                            s_key = str(ep.get("grandparent_rating_key") or ep.get("show_title") or "").strip()
                            if not s_key:
                                continue
                            ep_ts = int(ep.get("last_watched_at") or 0)
                            if s_key not in synth_shows:
                                synth_shows[s_key] = {
                                    "rating_key": str(ep.get("grandparent_rating_key") or ""),
                                    "media_type": "show",
                                    "title": ep.get("show_title") or ep.get("title") or "Untitled",
                                    "show_title": ep.get("show_title") or "",
                                    "year": ep.get("year"),
                                    "last_watched_at": ep_ts,
                                    "view_count": int(ep.get("view_count") or 1),
                                    "watched": False,
                                    "thumb_path": ep.get("thumb_path", ""),
                                    "cover_version": ep.get("cover_version", ""),
                                }
                            elif ep_ts > int(synth_shows[s_key].get("last_watched_at") or 0):
                                synth_shows[s_key]["last_watched_at"] = ep_ts
                        recent_shows = sorted(
                            synth_shows.values(),
                            key=lambda x: int(x.get("last_watched_at") or 0),
                            reverse=True,
                        )

                    recently_watched = sorted(
                        recent_movies + recent_episodes,
                        key=lambda x: int(x.get("last_watched_at") or 0),
                        reverse=True,
                    )

                    if recently_watched or recent_shows or on_deck:
                        self._cached_watch_history = {
                            "recently_watched": recently_watched,
                            "recent_movies": recent_movies,
                            "recent_episodes": recent_episodes,
                            "recent_shows": recent_shows,
                            "on_deck": on_deck,
                        }
                        self._cached_watch_history_at = time.time()
                    else:
                        self._cached_watch_history = None
                        self._cached_watch_history_at = 0.0
                        cached_empty = {
                            "recently_watched": [],
                            "recent_movies": [],
                            "recent_episodes": [],
                            "recent_shows": [],
                            "on_deck": [],
                        }
                        return {
                            "configured": True,
                            **cached_empty,
                        }

        cached = self._cached_watch_history or {}
        fmt = lambda lst: [self._format_public_video(x, base_url=base_url, state="stopped") for x in lst]

        all_recent_movies = cached.get("recent_movies", [])
        all_recent_episodes = cached.get("recent_episodes", [])
        all_recent_shows = cached.get("recent_shows", [])
        all_recently_watched = cached.get("recently_watched", [])
        all_on_deck = cached.get("on_deck", []) if include_on_deck else []

        if clean_type == "movie":
            filtered_recent = all_recent_movies
            filtered_deck = [x for x in all_on_deck if x.get("media_type") == "movie"]
        elif clean_type == "episode":
            filtered_recent = all_recent_episodes
            filtered_deck = [x for x in all_on_deck if x.get("media_type") == "episode"]
        elif clean_type == "show":
            filtered_recent = all_recent_shows
            filtered_deck = [x for x in all_on_deck if x.get("media_type") == "episode"]
        else:
            filtered_recent = all_recently_watched
            filtered_deck = all_on_deck

        return {
            "configured": True,
            "recently_watched": fmt(filtered_recent[:safe_limit]),
            "recent_movies": fmt(all_recent_movies[:safe_limit]),
            "recent_episodes": fmt(all_recent_episodes[:safe_limit]),
            "recent_shows": fmt(all_recent_shows[:safe_limit]),
            "on_deck": fmt(filtered_deck[:safe_limit]),
        }

    async def search_video_library(
        self,
        query: str,
        media_type: str = "all",
        limit: int = 15,
        base_url: str = "",
    ) -> list[dict[str, Any]]:
        """Search Plex movie & TV libraries across movies, shows, seasons, and episodes."""
        clean_q = (query or "").strip()
        if not clean_q or not self.is_configured:
            return []

        clean_type = self._normalize_video_type(media_type)
        safe_limit = max(1, min(int(limit or 15), 50))
        encoded_q = urllib.parse.quote(clean_q)
        allowed_types = {"movie", "show", "season", "episode"} if clean_type == "all" else {clean_type}

        await self.get_video_sections()

        results: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        # 1. Hub search
        hubs_container = await self._fetch_plex_container(f"/hubs/search?query={encoded_q}&limit={safe_limit}")
        hubs = hubs_container.get("Hub") or []
        if isinstance(hubs, dict):
            hubs = [hubs]

        for hub in hubs:
            if not isinstance(hub, dict):
                continue
            hub_type = str(hub.get("type", "")).lower()
            if hub_type and hub_type not in allowed_types:
                continue
            hub_meta = hub.get("Metadata") or []
            if isinstance(hub_meta, dict):
                hub_meta = [hub_meta]
            for raw in hub_meta:
                if not isinstance(raw, dict):
                    continue
                item_type = str(raw.get("type") or hub_type).lower()
                if item_type not in allowed_types:
                    continue
                sec_title = str(raw.get("librarySectionTitle") or "")
                sec_id = str(raw.get("librarySectionID") or "")
                if not self._matches_video_section(item_type, sec_title, sec_id):
                    continue
                rk = str(raw.get("ratingKey") or raw.get("key") or "")
                if not rk or rk in seen_keys:
                    continue
                seen_keys.add(rk)
                raw_copy = dict(raw)
                raw_copy.setdefault("type", item_type)
                v = self._extract_video_dict(raw_copy, state="stopped")
                if item_type in ("movie", "episode"):
                    v.update(self._extract_video_stream_info_json(raw_copy))
                results.append(self._format_public_video(v, base_url=base_url, state="stopped"))

        # 2. Supplementary direct section queries if fewer results than requested
        if len(results) < safe_limit:
            sections = await self.get_video_sections()
            type_queries: list[tuple[str, str]] = []

            if "movie" in allowed_types:
                movie_secs = sections.get("movies") or []
                if movie_secs:
                    for s in movie_secs:
                        type_queries.append((
                            "movie",
                            f"/library/sections/{s['key']}/all?type=1&title={encoded_q}"
                            f"&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}",
                        ))
                elif not self._movie_library_filters:
                    type_queries.append((
                        "movie",
                        f"/library/all?type=1&title={encoded_q}"
                        f"&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}",
                    ))

            show_secs = sections.get("shows") or []
            for t_name, t_id in (("show", 2), ("season", 3), ("episode", 4)):
                if t_name not in allowed_types:
                    continue
                if show_secs:
                    for s in show_secs:
                        type_queries.append((
                            t_name,
                            f"/library/sections/{s['key']}/all?type={t_id}&title={encoded_q}"
                            f"&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}",
                        ))
                elif not self._tv_library_filters:
                    type_queries.append((
                        t_name,
                        f"/library/all?type={t_id}&title={encoded_q}"
                        f"&X-Plex-Container-Start=0&X-Plex-Container-Size={safe_limit}",
                    ))

            if type_queries:
                fetched_batches = await asyncio.gather(
                    *(self._fetch_plex_items(path) for _, path in type_queries)
                )
                for (expected_type, _), items in zip(type_queries, fetched_batches):
                    for raw in items:
                        if not isinstance(raw, dict):
                            continue
                        raw_copy = dict(raw)
                        raw_copy.setdefault("type", expected_type)
                        item_type = str(raw_copy.get("type") or expected_type).lower()
                        if item_type not in allowed_types:
                            continue
                        sec_title = str(raw_copy.get("librarySectionTitle") or "")
                        sec_id = str(raw_copy.get("librarySectionID") or "")
                        if not self._matches_video_section(item_type, sec_title, sec_id):
                            continue
                        rk = str(raw_copy.get("ratingKey") or raw_copy.get("key") or "")
                        if not rk or rk in seen_keys:
                            continue
                        seen_keys.add(rk)
                        v = self._extract_video_dict(raw_copy, state="stopped")
                        if item_type in ("movie", "episode"):
                            v.update(self._extract_video_stream_info_json(raw_copy))
                        results.append(self._format_public_video(v, base_url=base_url, state="stopped"))
                        if len(results) >= safe_limit:
                            break
                    if len(results) >= safe_limit:
                        break

        return results[:safe_limit]

    async def get_video_details(
        self,
        rating_key: str,
        media_type: str = "all",
        base_url: str = "",
    ) -> dict[str, Any] | None:
        """Fetch detailed metadata for a Plex movie, TV show, season, or episode."""
        clean_key = self._normalize_key(rating_key)
        if not clean_key or not self.is_configured:
            return None

        if not clean_key.isdigit():
            found = await self.search_video_library(clean_key, media_type=media_type, limit=1)
            if found and found[0].get("rating_key"):
                clean_key = str(found[0]["rating_key"])
            else:
                return None

        now = time.time()
        cached_raw: dict[str, Any] | None = None
        async with self._video_detail_lock:
            entry = self._video_detail_cache.get(clean_key)
            if entry and (now - entry[0]) < self.video_detail_cache_ttl:
                self._video_detail_cache.move_to_end(clean_key)
                cached_raw = entry[1]

        if cached_raw is None:
            items = await self._fetch_plex_items(f"/library/metadata/{clean_key}")
            if not items:
                return None
            raw = items[0]
            detail = self._extract_video_dict(raw, state="stopped")
            if detail["media_type"] in ("movie", "episode"):
                detail.update(self._extract_video_stream_info_json(raw))

            if detail["media_type"] == "show":
                children = await self._fetch_plex_items(f"/library/metadata/{clean_key}/children")
                seasons: list[dict[str, Any]] = []
                for ch in children:
                    if not isinstance(ch, dict):
                        continue
                    ch_type = str(ch.get("type") or "season").lower()
                    if ch_type != "season":
                        continue
                    s_num = ch.get("index")
                    try:
                        s_num_int = int(s_num) if s_num is not None else None
                    except (TypeError, ValueError):
                        s_num_int = None
                    try:
                        ep_count = int(ch.get("leafCount") or 0)
                    except (TypeError, ValueError):
                        ep_count = 0
                    try:
                        watched_ep_count = int(ch.get("viewedLeafCount") or 0)
                    except (TypeError, ValueError):
                        watched_ep_count = 0
                    seasons.append({
                        "rating_key": str(ch.get("ratingKey") or ch.get("key") or ""),
                        "season_number": s_num_int,
                        "title": str(ch.get("title") or (f"Season {s_num_int}" if s_num_int is not None else "Season")).strip(),
                        "episode_count": ep_count,
                        "watched_episode_count": watched_ep_count,
                        "watched": ep_count > 0 and watched_ep_count >= ep_count,
                    })
                detail["seasons"] = seasons
            elif detail["media_type"] == "season":
                children = await self._fetch_plex_items(f"/library/metadata/{clean_key}/children")
                episodes: list[dict[str, Any]] = []
                for ch in children:
                    if not isinstance(ch, dict):
                        continue
                    ch_copy = dict(ch)
                    ch_copy.setdefault("type", "episode")
                    ep = self._extract_video_dict(ch_copy, state="stopped")
                    episodes.append({
                        "rating_key": ep["rating_key"],
                        "season_number": ep["season_number"],
                        "episode_number": ep["episode_number"],
                        "episode_code": ep["episode_code"],
                        "title": ep["title"],
                        "duration_ms": ep["duration_ms"],
                        "watched": ep["watched"],
                        "view_count": ep["view_count"],
                        "last_watched_at": ep["last_watched_at"],
                    })
                detail["episodes"] = episodes

            cached_raw = detail
            async with self._video_detail_lock:
                self._video_detail_cache[clean_key] = (time.time(), cached_raw)
                self._video_detail_cache.move_to_end(clean_key)
                while len(self._video_detail_cache) > 300:
                    self._video_detail_cache.popitem(last=False)

        return self._format_public_video(cached_raw, base_url=base_url, state="stopped")

    def _format_video_library_stats(self, cached: dict[str, Any], base_url: str = "") -> dict[str, Any]:
        res = dict(cached)
        fmt = lambda lst: [self._format_public_video(x, base_url=base_url, state="stopped") for x in lst]
        res["recently_added_movies"] = fmt(cached.get("recently_added_movies", []))
        res["recently_added_shows"] = fmt(cached.get("recently_added_shows", []))
        res["recently_added_episodes"] = fmt(cached.get("recently_added_episodes", []))
        res["most_watched_movies"] = fmt(cached.get("most_watched_movies", []))
        res["most_watched_shows"] = fmt(cached.get("most_watched_shows", []))
        return res

    async def get_video_library_stats(self, base_url: str = "") -> dict[str, Any]:
        """Fetch aggregate stats across configured Plex movie and TV show libraries."""
        if not self.is_configured:
            return {
                "configured": False,
                "movie_libraries": [],
                "tv_libraries": [],
                "locations": [],
                "total_movies": 0,
                "watched_movies": 0,
                "total_shows": 0,
                "total_episodes": 0,
                "watched_episodes": 0,
                "top_genres": [],
                "recently_added_movies": [],
                "recently_added_shows": [],
                "recently_added_episodes": [],
                "most_watched_movies": [],
                "most_watched_shows": [],
            }

        now = time.time()
        if self._cached_video_stats is not None and (now - self._cached_video_stats_at) < self.stats_cache_ttl:
            return self._format_video_library_stats(self._cached_video_stats, base_url=base_url)

        async with self._video_stats_lock:
            now = time.time()
            if self._cached_video_stats is not None and (now - self._cached_video_stats_at) < self.stats_cache_ttl:
                return self._format_video_library_stats(self._cached_video_stats, base_url=base_url)

            sections = await self.get_video_sections()
            movie_secs = sections.get("movies") or []
            show_secs = sections.get("shows") or []

            def _get_size(c: dict[str, Any]) -> int:
                val = c.get("totalSize") or c.get("size")
                try:
                    return int(val) if val is not None else 0
                except (ValueError, TypeError):
                    return 0

            tasks: list[tuple[str, Any]] = []
            for sec in movie_secs:
                bp = f"/library/sections/{sec['key']}/all"
                tasks.extend([
                    ("m_total", self._fetch_plex_container(f"{bp}?type=1&X-Plex-Container-Start=0&X-Plex-Container-Size=0")),
                    ("m_watched", self._fetch_plex_container(f"{bp}?type=1&unwatched=0&X-Plex-Container-Start=0&X-Plex-Container-Size=0")),
                    ("m_recent", self._fetch_plex_items(f"{bp}?type=1&sort=addedAt:desc&X-Plex-Container-Start=0&X-Plex-Container-Size=6")),
                    ("m_top", self._fetch_plex_items(f"{bp}?type=1&sort=viewCount:desc&viewCount>>=0&X-Plex-Container-Start=0&X-Plex-Container-Size=6")),
                ])
            for sec in show_secs:
                bp = f"/library/sections/{sec['key']}/all"
                tasks.extend([
                    ("s_total", self._fetch_plex_container(f"{bp}?type=2&X-Plex-Container-Start=0&X-Plex-Container-Size=0")),
                    ("e_total", self._fetch_plex_container(f"{bp}?type=4&X-Plex-Container-Start=0&X-Plex-Container-Size=0")),
                    ("e_watched", self._fetch_plex_container(f"{bp}?type=4&unwatched=0&X-Plex-Container-Start=0&X-Plex-Container-Size=0")),
                    ("s_recent", self._fetch_plex_items(f"{bp}?type=2&sort=addedAt:desc&X-Plex-Container-Start=0&X-Plex-Container-Size=6")),
                    ("e_recent", self._fetch_plex_items(f"{bp}?type=4&sort=addedAt:desc&X-Plex-Container-Start=0&X-Plex-Container-Size=6")),
                    ("s_top", self._fetch_plex_items(f"{bp}?type=2&sort=viewCount:desc&viewCount>>=0&X-Plex-Container-Start=0&X-Plex-Container-Size=6")),
                ])

            results = await asyncio.gather(*(coro for _, coro in tasks)) if tasks else []

            total_movies = 0
            watched_movies = 0
            total_shows = 0
            total_episodes = 0
            watched_episodes = 0
            m_recent: list[dict[str, Any]] = []
            m_top: list[dict[str, Any]] = []
            s_recent: list[dict[str, Any]] = []
            e_recent: list[dict[str, Any]] = []
            s_top: list[dict[str, Any]] = []
            genre_counts: dict[str, int] = {}

            def _tally_genres(item: dict[str, Any]) -> None:
                for g in item.get("genres") or []:
                    genre_counts[g] = genre_counts.get(g, 0) + 1

            for (kind, _), payload in zip(tasks, results):
                if kind == "m_total":
                    total_movies += _get_size(payload)
                elif kind == "m_watched":
                    watched_movies += _get_size(payload)
                elif kind == "s_total":
                    total_shows += _get_size(payload)
                elif kind == "e_total":
                    total_episodes += _get_size(payload)
                elif kind == "e_watched":
                    watched_episodes += _get_size(payload)
                elif kind == "m_recent":
                    for raw in payload:
                        rc = dict(raw)
                        rc.setdefault("type", "movie")
                        v = self._extract_video_dict(rc, state="stopped")
                        _tally_genres(v)
                        m_recent.append(v)
                elif kind == "m_top":
                    for raw in payload:
                        rc = dict(raw)
                        rc.setdefault("type", "movie")
                        v = self._extract_video_dict(rc, state="stopped")
                        _tally_genres(v)
                        m_top.append(v)
                elif kind == "s_recent":
                    for raw in payload:
                        rc = dict(raw)
                        rc.setdefault("type", "show")
                        v = self._extract_video_dict(rc, state="stopped")
                        _tally_genres(v)
                        s_recent.append(v)
                elif kind == "e_recent":
                    for raw in payload:
                        rc = dict(raw)
                        rc.setdefault("type", "episode")
                        e_recent.append(self._extract_video_dict(rc, state="stopped"))
                elif kind == "s_top":
                    for raw in payload:
                        rc = dict(raw)
                        rc.setdefault("type", "show")
                        v = self._extract_video_dict(rc, state="stopped")
                        _tally_genres(v)
                        s_top.append(v)

            m_recent.sort(key=lambda x: int(x.get("added_at") or 0), reverse=True)
            s_recent.sort(key=lambda x: int(x.get("added_at") or 0), reverse=True)
            e_recent.sort(key=lambda x: int(x.get("added_at") or 0), reverse=True)
            m_top.sort(key=lambda x: int(x.get("view_count") or 0), reverse=True)
            s_top.sort(key=lambda x: int(x.get("view_count") or 0), reverse=True)

            top_genres = sorted(genre_counts.keys(), key=lambda g: genre_counts[g], reverse=True)[:10]
            locations: list[str] = []
            for sec in movie_secs + show_secs:
                for loc in sec.get("locations") or []:
                    if loc not in locations:
                        locations.append(loc)

            res = {
                "configured": True,
                "movie_libraries": [s.get("title") or s.get("key") for s in movie_secs],
                "tv_libraries": [s.get("title") or s.get("key") for s in show_secs],
                "locations": locations,
                "total_movies": total_movies,
                "watched_movies": watched_movies,
                "total_shows": total_shows,
                "total_episodes": total_episodes,
                "watched_episodes": watched_episodes,
                "top_genres": top_genres,
                "recently_added_movies": m_recent[:6],
                "recently_added_shows": s_recent[:6],
                "recently_added_episodes": e_recent[:6],
                "most_watched_movies": m_top[:6],
                "most_watched_shows": s_top[:6],
            }
            self._cached_video_stats = res
            self._cached_video_stats_at = time.time()
            return self._format_video_library_stats(res, base_url=base_url)

