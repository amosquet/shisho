"""Active music session parsing, now-playing status, and cover image fetching."""

import json
import os
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any


class PlexMusicPlaybackMixin:
    """Mixin for Plex music playback status, session parsing, and audio cover art."""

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
