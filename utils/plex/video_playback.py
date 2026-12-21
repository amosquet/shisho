"""Movies and TV shows (video) playback session parsing, stream info, and cover art."""

import asyncio
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

_RESOLUTION_LABELS = {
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
_VIDEO_CODEC_LABELS = {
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
_AUDIO_CODEC_LABELS = {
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
_CHANNEL_LABELS = {
    8: "7.1",
    6: "5.1",
    3: "2.1",
    2: "2.0",
    1: "1.0",
}


class PlexVideoPlaybackMixin:
    """Mixin for Plex movie and TV show session parsing, formatting, and now-watching state."""

    @staticmethod
    def _safe_video_int(val: Any) -> int | None:
        if val is None or val == "":
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _safe_video_float(val: Any) -> float | None:
        if val is None or val == "":
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _extract_video_rating_key(raw: dict[str, Any]) -> str:
        rating_key = str(raw.get("ratingKey") or "").strip()
        if not rating_key:
            raw_key = str(raw.get("key") or "").strip()
            m_rk = re.search(r"/library/metadata/(\d+)", raw_key)
            rating_key = m_rk.group(1) if m_rk else raw_key
        return rating_key

    @staticmethod
    def _format_video_quality(
        resolution: str = "",
        video_codec: str = "",
        dynamic_range: str = "",
        audio_codec: str = "",
        audio_channels: int | None = None,
    ) -> str:
        res_clean = str(resolution or "").strip().lower()
        res_label = _RESOLUTION_LABELS.get(res_clean, res_clean.upper() if res_clean else "")
        dr_label = str(dynamic_range or "").strip()
        res_part = f"{res_label} {dr_label}".strip() if (res_label or dr_label) else ""

        v_clean = str(video_codec or "").strip().lower()
        v_label = _VIDEO_CODEC_LABELS.get(v_clean, v_clean.upper() if v_clean else "")

        a_clean = str(audio_codec or "").strip().lower()
        a_label = _AUDIO_CODEC_LABELS.get(a_clean, a_clean.upper() if a_clean else "")

        ch_label = ""
        if audio_channels is not None:
            try:
                ch_int = int(audio_channels)
                ch_label = _CHANNEL_LABELS.get(ch_int, f"{ch_int}ch" if ch_int > 0 else "")
            except (TypeError, ValueError):
                ch_label = ""
        audio_part = f"{a_label} {ch_label}".strip() if a_label else ch_label

        parts = [p for p in (res_part, v_label, audio_part) if p]
        return " • ".join(parts)

    @staticmethod
    def _detect_dynamic_range(dovi: Any, color_trc: str, display_title: str, existing: str) -> str:
        trc_low = str(color_trc or "").strip().lower()
        disp_low = str(display_title or "").strip().lower()
        if str(dovi).lower() in ("1", "true") or "dolby vision" in disp_low or "dovi" in disp_low:
            return "Dolby Vision"
        if not existing and (trc_low in ("smpte2084", "arib-std-b67") or "hdr" in disp_low):
            return "HDR"
        return existing

    def _build_video_stream_payload(
        self,
        *,
        resolution: str,
        video_codec: str,
        dynamic_range: str,
        audio_codec: str,
        audio_channels: int | None,
        bitrate_kbps: int | None,
        file_path: str | None,
        file_size: int | None,
    ) -> dict[str, Any]:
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
            audio_channels = self._safe_video_int(m0.get("audioChannels"))
            bitrate_kbps = self._safe_video_int(m0.get("bitrate"))

            parts = m0.get("Part")
            if isinstance(parts, dict):
                parts = [parts]
            if isinstance(parts, list) and parts:
                p0 = parts[0] if isinstance(parts[0], dict) else {}
                raw_file = p0.get("file") or m0.get("file")
                if raw_file:
                    file_path = str(raw_file).strip()
                file_size = self._safe_video_int(p0.get("size") or m0.get("size"))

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
                            dynamic_range = self._detect_dynamic_range(
                                st.get("DOVIPresent"),
                                st.get("colorTrc") or "",
                                st.get("displayTitle") or "",
                                dynamic_range,
                            )
                            if not resolution and st.get("height") is not None:
                                h = self._safe_video_int(st["height"])
                                if h is not None:
                                    if h >= 1800:
                                        resolution = "4k"
                                    elif h >= 900:
                                        resolution = "1080"
                                    elif h >= 600:
                                        resolution = "720"
                                    elif h > 0:
                                        resolution = "480"
                        elif st_type == "2":
                            if not audio_codec and st.get("codec"):
                                audio_codec = str(st["codec"]).strip()
                            if audio_channels is None:
                                audio_channels = self._safe_video_int(st.get("channels"))

        if not file_path:
            raw_f = raw.get("file") or raw.get("file_path")
            if raw_f:
                file_path = str(raw_f).strip()

        return self._build_video_stream_payload(
            resolution=resolution,
            video_codec=video_codec,
            dynamic_range=dynamic_range,
            audio_codec=audio_codec,
            audio_channels=audio_channels,
            bitrate_kbps=bitrate_kbps,
            file_path=file_path,
            file_size=file_size,
        )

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
            audio_channels = self._safe_video_int(media_elem.attrib.get("audioChannels"))
            bitrate_kbps = self._safe_video_int(media_elem.attrib.get("bitrate"))

            part_elem = media_elem.find("Part")
            if part_elem is not None:
                raw_file = part_elem.attrib.get("file") or media_elem.attrib.get("file")
                if raw_file:
                    file_path = raw_file.strip()
                file_size = self._safe_video_int(
                    part_elem.attrib.get("size") or media_elem.attrib.get("size")
                )

                for st_elem in part_elem.findall("Stream"):
                    st_type = st_elem.attrib.get("streamType", "")
                    if st_type == "1":
                        if not video_codec and st_elem.attrib.get("codec"):
                            video_codec = st_elem.attrib["codec"].strip()
                        dynamic_range = self._detect_dynamic_range(
                            st_elem.attrib.get("DOVIPresent", ""),
                            st_elem.attrib.get("colorTrc") or "",
                            st_elem.attrib.get("displayTitle") or "",
                            dynamic_range,
                        )
                    elif st_type == "2":
                        if not audio_codec and st_elem.attrib.get("codec"):
                            audio_codec = st_elem.attrib["codec"].strip()
                        if audio_channels is None:
                            audio_channels = self._safe_video_int(st_elem.attrib.get("channels"))

        return self._build_video_stream_payload(
            resolution=resolution,
            video_codec=video_codec,
            dynamic_range=dynamic_range,
            audio_codec=audio_codec,
            audio_channels=audio_channels,
            bitrate_kbps=bitrate_kbps,
            file_path=file_path,
            file_size=file_size,
        )

    def _extract_video_hierarchy(
        self, raw: dict[str, Any], media_type: str, title: str
    ) -> tuple[str, str, int | None, int | None, str]:
        if media_type == "episode":
            show_title = str(raw.get("grandparentTitle") or "").strip()
            season_title = str(raw.get("parentTitle") or "").strip()
            season_number = self._safe_video_int(raw.get("parentIndex"))
            episode_number = self._safe_video_int(raw.get("index"))
            if season_number is not None and episode_number is not None:
                episode_code = f"S{season_number:02d}E{episode_number:02d}"
            elif episode_number is not None:
                episode_code = f"E{episode_number:02d}"
            else:
                episode_code = ""
            return show_title, season_title, season_number, episode_number, episode_code
        if media_type == "season":
            show_title = str(raw.get("parentTitle") or "").strip()
            season_number = self._safe_video_int(raw.get("index"))
            episode_code = f"S{season_number:02d}" if season_number is not None else ""
            return show_title, title, season_number, None, episode_code
        if media_type == "show":
            return title, "", None, None, ""
        return "", "", None, None, ""

    def _extract_video_watch_metrics(
        self, raw: dict[str, Any], media_type: str
    ) -> dict[str, Any]:
        duration_ms = max(0, self._safe_video_int(raw.get("duration")) or 0)
        progress_ms = max(0, self._safe_video_int(raw.get("viewOffset")) or 0)
        if duration_ms > 0 and progress_ms > duration_ms:
            progress_ms = duration_ms
        progress_percent = (
            round((progress_ms / duration_ms) * 100, 2) if duration_ms > 0 else 0.0
        )

        view_count = self._safe_video_int(raw.get("viewCount")) or 0
        viewed_leaf_count = self._safe_video_int(raw.get("viewedLeafCount"))
        leaf_count = self._safe_video_int(raw.get("leafCount"))
        child_count = self._safe_video_int(raw.get("childCount"))
        last_watched_at = self._safe_video_int(raw.get("lastViewedAt") or raw.get("viewedAt"))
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

        return {
            "duration_ms": duration_ms,
            "progress_ms": progress_ms,
            "progress_percent": progress_percent,
            "view_count": view_count,
            "viewed_leaf_count": viewed_leaf_count,
            "leaf_count": leaf_count,
            "child_count": child_count,
            "watched": watched,
            "last_watched_at": last_watched_at,
        }

    def _extract_video_thumb(self, raw: dict[str, Any], rating_key: str) -> tuple[str, str]:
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
        return thumb_path, version_key

    def _extract_video_dict(
        self,
        raw: dict[str, Any],
        state: str = "stopped",
        player_name: str = "",
    ) -> dict[str, Any]:
        rating_key = self._extract_video_rating_key(raw)
        media_type = str(raw.get("type") or "movie").strip().lower()
        title = str(raw.get("title") or "Untitled").strip()

        show_title, season_title, season_number, episode_number, episode_code = (
            self._extract_video_hierarchy(raw, media_type, title)
        )
        watch_metrics = self._extract_video_watch_metrics(raw, media_type)

        raw_user_rating = self._safe_video_float(raw.get("userRating"))
        user_rating = (
            round(raw_user_rating / 2.0, 1)
            if raw_user_rating is not None and raw_user_rating > 0
            else None
        )

        thumb_path, version_key = self._extract_video_thumb(raw, rating_key)
        raw_file = str(raw.get("file_path") or raw.get("file") or "").strip() or None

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
            "year": self._safe_video_int(
                raw.get("year") or raw.get("parentYear") or raw.get("grandparentYear")
            ),
            "originally_available_at": str(raw.get("originallyAvailableAt") or "").strip(),
            "content_rating": str(raw.get("contentRating") or "").strip(),
            "studio": str(raw.get("studio") or "").strip(),
            "tagline": str(raw.get("tagline") or "").strip(),
            "summary": str(raw.get("summary") or "").strip(),
            "rating": self._safe_video_float(raw.get("rating")),
            "audience_rating": self._safe_video_float(raw.get("audienceRating")),
            "user_rating": user_rating,
            "genres": self._extract_tag_list(raw, "Genre"),
            "directors": self._extract_tag_list(raw, "Director"),
            "writers": self._extract_tag_list(raw, "Writer"),
            "cast": self._extract_tag_list(raw, "Role", limit=8),
            **watch_metrics,
            "added_at": self._safe_video_int(raw.get("addedAt")),
            "library_section": str(raw.get("librarySectionTitle") or "").strip(),
            "section_id": str(raw.get("librarySectionID") or "").strip(),
            "state": state,
            "player": player_name,
            "thumb_path": thumb_path,
            "cover_version": version_key,
            "file_path": raw_file,
            "file_name": os.path.basename(raw_file) if raw_file else None,
            "folder_path": os.path.dirname(raw_file) if raw_file else None,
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
