"""Community music recommendation persistence (PocketBase with JSON fallback)."""

import asyncio
import json
import os
import time
import urllib.parse
import uuid
from typing import Any

from utils.db import prepare_file_upload_payload, run_in_executor
from utils.plex.constants import MUSIC_RECOMMENDATIONS_COLLECTION


class PlexSuggestionsMixin:
    """Mixin for validating, storing, listing, and deleting music suggestions."""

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
            import utils.plex as _plex_pkg
            pb = _plex_pkg.get_pb_client()
            pb_url = _plex_pkg.get_pb_url()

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
            import utils.plex as _plex_pkg
            pb = _plex_pkg.get_pb_client()
            pb_url = _plex_pkg.get_pb_url()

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
            import utils.plex as _plex_pkg
            pb = _plex_pkg.get_pb_client()
            pb_url = _plex_pkg.get_pb_url()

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
