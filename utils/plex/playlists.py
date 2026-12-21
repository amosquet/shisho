"""Plex audio playlist CRUD and item rating helpers."""

import asyncio
import urllib.parse
from typing import Any


class PlexPlaylistsMixin:
    """Mixin for Plex audio playlist management and media rating."""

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
