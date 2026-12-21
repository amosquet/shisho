"""Core Plex HTTP client, filtering, key normalization, and cache helpers."""

import hashlib
import json
import time
from typing import Any
import xml.etree.ElementTree as ET

import aiohttp


def normalize_plex_key(val: Any) -> str:
    """Strip leading '#' from ratingKeys when the rest is numeric (e.g. '#101' -> '101')."""
    s = str(val or "").strip()
    if s.startswith("#"):
        stripped = s.lstrip("#").strip()
        if stripped.isdigit():
            return stripped
    return s


class PlexClientMixin:
    """Mixin providing Plex server connectivity, header/filter helpers, and section/account caches."""

    _normalize_key = staticmethod(normalize_plex_key)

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
