"""Music library browsing, search, crate, album/artist details, stats, and sonic analysis."""

import asyncio
from collections import defaultdict
import os
import time
import urllib.parse
from typing import Any


class PlexMusicLibraryMixin:
    """Mixin for Plex music library queries, details, stats, and sonic recommendations."""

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
