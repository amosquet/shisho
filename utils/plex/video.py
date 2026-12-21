"""Movies and TV shows (video) session parsing, watch history, search, details, and stats."""

import asyncio
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any


class PlexVideoMixin:
    """Mixin for Plex movie and TV show monitoring, history, search, and library statistics."""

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
