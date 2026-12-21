"""External music link resolution (iTunes, YouTube Music, Qobuz) and cover download."""

import json
import re
import urllib.parse


class PlexExternalLinksMixin:
    """Mixin for external music metadata/link lookups and cover art downloads."""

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
