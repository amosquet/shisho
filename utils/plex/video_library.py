"""Movies and TV shows (video) section discovery, watch history, search, details, and stats."""

import asyncio
import time
import urllib.parse
from typing import Any


class PlexVideoLibraryMixin:
    """Mixin for Plex movie and TV show sections, watch history, search, details, and stats."""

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
    def _merge_history_video(
        target: dict[str, dict[str, Any]], key: str, item: dict[str, Any]
    ) -> None:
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

    def _build_watch_history_tasks(
        self, sections: dict[str, list[dict[str, Any]]], account_id: str | None
    ) -> list[tuple[str, Any]]:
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
        return tasks

    @staticmethod
    def _synthesize_recent_shows(recent_episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
        return sorted(
            synth_shows.values(),
            key=lambda x: int(x.get("last_watched_at") or 0),
            reverse=True,
        )

    def _collect_watch_history_results(
        self,
        tasks: list[tuple[str, Any]],
        results: list[Any],
        account_id: str | None,
    ) -> dict[str, list[dict[str, Any]]]:
        movies_by_key: dict[str, dict[str, Any]] = {}
        episodes_by_key: dict[str, dict[str, Any]] = {}
        shows_by_key: dict[str, dict[str, Any]] = {}
        on_deck: list[dict[str, Any]] = []
        seen_deck: set[str] = set()

        for (kind, _), raw_items in zip(tasks, results):
            for raw in raw_items:
                if not isinstance(raw, dict):
                    continue
                rk = self._extract_video_rating_key(raw)
                if not rk:
                    continue

                if kind == "on_deck":
                    item_type = str(raw.get("type") or "").lower()
                    if item_type not in ("movie", "episode"):
                        continue
                    sec_title = str(raw.get("librarySectionTitle") or "")
                    sec_id = str(raw.get("librarySectionID") or "")
                    if not self._matches_video_section(item_type, sec_title, sec_id) or rk in seen_deck:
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
                    target = movies_by_key if item_type == "movie" else episodes_by_key
                    self._merge_history_video(target, rk, v)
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
                        self._merge_history_video(movies_by_key, rk, v)
                    elif kind == "episode":
                        self._merge_history_video(episodes_by_key, rk, v)
                    elif kind == "show":
                        self._merge_history_video(shows_by_key, rk, v)

        recent_movies = sorted(
            movies_by_key.values(), key=lambda x: int(x.get("last_watched_at") or 0), reverse=True
        )
        recent_episodes = sorted(
            episodes_by_key.values(), key=lambda x: int(x.get("last_watched_at") or 0), reverse=True
        )
        recent_shows = sorted(
            shows_by_key.values(), key=lambda x: int(x.get("last_watched_at") or 0), reverse=True
        )
        if not recent_shows and recent_episodes:
            recent_shows = self._synthesize_recent_shows(recent_episodes)

        recently_watched = sorted(
            recent_movies + recent_episodes,
            key=lambda x: int(x.get("last_watched_at") or 0),
            reverse=True,
        )
        return {
            "recently_watched": recently_watched,
            "recent_movies": recent_movies,
            "recent_episodes": recent_episodes,
            "recent_shows": recent_shows,
            "on_deck": on_deck,
        }

    def _filter_watch_history_view(
        self,
        cached: dict[str, Any],
        clean_type: str,
        safe_limit: int,
        include_on_deck: bool,
        base_url: str,
    ) -> dict[str, Any]:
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
                    tasks = self._build_watch_history_tasks(sections, account_id)
                    results = await asyncio.gather(*(coro for _, coro in tasks))
                    collected = self._collect_watch_history_results(tasks, results, account_id)

                    if collected["recently_watched"] or collected["recent_shows"] or collected["on_deck"]:
                        self._cached_watch_history = collected
                        self._cached_watch_history_at = time.time()
                    else:
                        self._cached_watch_history = None
                        self._cached_watch_history_at = 0.0
                        return {
                            "configured": True,
                            "recently_watched": [],
                            "recent_movies": [],
                            "recent_episodes": [],
                            "recent_shows": [],
                            "on_deck": [],
                        }

        return self._filter_watch_history_view(
            self._cached_watch_history or {},
            clean_type=clean_type,
            safe_limit=safe_limit,
            include_on_deck=include_on_deck,
            base_url=base_url,
        )

    def _append_video_search_result(
        self,
        raw: dict[str, Any],
        item_type: str,
        allowed_types: set[str],
        seen_keys: set[str],
        results: list[dict[str, Any]],
        base_url: str,
    ) -> None:
        if item_type not in allowed_types:
            return
        sec_title = str(raw.get("librarySectionTitle") or "")
        sec_id = str(raw.get("librarySectionID") or "")
        if not self._matches_video_section(item_type, sec_title, sec_id):
            return
        rk = str(raw.get("ratingKey") or raw.get("key") or "")
        if not rk or rk in seen_keys:
            return
        seen_keys.add(rk)
        raw_copy = dict(raw)
        raw_copy.setdefault("type", item_type)
        v = self._extract_video_dict(raw_copy, state="stopped")
        if item_type in ("movie", "episode"):
            v.update(self._extract_video_stream_info_json(raw_copy))
        results.append(self._format_public_video(v, base_url=base_url, state="stopped"))

    def _build_video_search_queries(
        self,
        sections: dict[str, list[dict[str, Any]]],
        allowed_types: set[str],
        encoded_q: str,
        safe_limit: int,
    ) -> list[tuple[str, str]]:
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
        return type_queries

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
                self._append_video_search_result(raw, item_type, allowed_types, seen_keys, results, base_url)

        # 2. Supplementary direct section queries if fewer results than requested
        if len(results) < safe_limit:
            sections = await self.get_video_sections()
            type_queries = self._build_video_search_queries(sections, allowed_types, encoded_q, safe_limit)
            if type_queries:
                fetched_batches = await asyncio.gather(
                    *(self._fetch_plex_items(path) for _, path in type_queries)
                )
                for (expected_type, _), items in zip(type_queries, fetched_batches):
                    for raw in items:
                        if not isinstance(raw, dict):
                            continue
                        item_type = str(raw.get("type") or expected_type).lower()
                        self._append_video_search_result(raw, item_type, allowed_types, seen_keys, results, base_url)
                        if len(results) >= safe_limit:
                            break
                    if len(results) >= safe_limit:
                        break

        return results[:safe_limit]

    async def _fetch_show_seasons(self, rating_key: str) -> list[dict[str, Any]]:
        children = await self._fetch_plex_items(f"/library/metadata/{rating_key}/children")
        seasons: list[dict[str, Any]] = []
        for ch in children:
            if not isinstance(ch, dict):
                continue
            if str(ch.get("type") or "season").lower() != "season":
                continue
            s_num_int = self._safe_video_int(ch.get("index"))
            ep_count = self._safe_video_int(ch.get("leafCount")) or 0
            watched_ep_count = self._safe_video_int(ch.get("viewedLeafCount")) or 0
            seasons.append({
                "rating_key": str(ch.get("ratingKey") or ch.get("key") or ""),
                "season_number": s_num_int,
                "title": str(
                    ch.get("title") or (f"Season {s_num_int}" if s_num_int is not None else "Season")
                ).strip(),
                "episode_count": ep_count,
                "watched_episode_count": watched_ep_count,
                "watched": ep_count > 0 and watched_ep_count >= ep_count,
            })
        return seasons

    async def _fetch_season_episodes(self, rating_key: str) -> list[dict[str, Any]]:
        children = await self._fetch_plex_items(f"/library/metadata/{rating_key}/children")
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
        return episodes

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
                detail["seasons"] = await self._fetch_show_seasons(clean_key)
            elif detail["media_type"] == "season":
                detail["episodes"] = await self._fetch_season_episodes(clean_key)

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

    def _build_video_stats_tasks(
        self, movie_secs: list[dict[str, Any]], show_secs: list[dict[str, Any]]
    ) -> list[tuple[str, Any]]:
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
        return tasks

    def _aggregate_video_stats(
        self,
        movie_secs: list[dict[str, Any]],
        show_secs: list[dict[str, Any]],
        tasks: list[tuple[str, Any]],
        results: list[Any],
    ) -> dict[str, Any]:
        def _get_size(c: dict[str, Any]) -> int:
            val = c.get("totalSize") or c.get("size")
            try:
                return int(val) if val is not None else 0
            except (ValueError, TypeError):
                return 0

        counts = {
            "m_total": 0,
            "m_watched": 0,
            "s_total": 0,
            "e_total": 0,
            "e_watched": 0,
        }
        buckets: dict[str, tuple[str, list[dict[str, Any]], bool]] = {
            "m_recent": ("movie", [], True),
            "m_top": ("movie", [], True),
            "s_recent": ("show", [], True),
            "e_recent": ("episode", [], False),
            "s_top": ("show", [], True),
        }
        genre_counts: dict[str, int] = {}

        for (kind, _), payload in zip(tasks, results):
            if kind in counts:
                counts[kind] += _get_size(payload)
            elif kind in buckets:
                default_type, target_list, tally = buckets[kind]
                for raw in payload:
                    rc = dict(raw)
                    rc.setdefault("type", default_type)
                    v = self._extract_video_dict(rc, state="stopped")
                    if tally:
                        for g in v.get("genres") or []:
                            genre_counts[g] = genre_counts.get(g, 0) + 1
                    target_list.append(v)

        m_recent = sorted(buckets["m_recent"][1], key=lambda x: int(x.get("added_at") or 0), reverse=True)
        s_recent = sorted(buckets["s_recent"][1], key=lambda x: int(x.get("added_at") or 0), reverse=True)
        e_recent = sorted(buckets["e_recent"][1], key=lambda x: int(x.get("added_at") or 0), reverse=True)
        m_top = sorted(buckets["m_top"][1], key=lambda x: int(x.get("view_count") or 0), reverse=True)
        s_top = sorted(buckets["s_top"][1], key=lambda x: int(x.get("view_count") or 0), reverse=True)

        top_genres = sorted(genre_counts.keys(), key=lambda g: genre_counts[g], reverse=True)[:10]
        locations: list[str] = []
        for sec in movie_secs + show_secs:
            for loc in sec.get("locations") or []:
                if loc not in locations:
                    locations.append(loc)

        return {
            "configured": True,
            "movie_libraries": [s.get("title") or s.get("key") for s in movie_secs],
            "tv_libraries": [s.get("title") or s.get("key") for s in show_secs],
            "locations": locations,
            "total_movies": counts["m_total"],
            "watched_movies": counts["m_watched"],
            "total_shows": counts["s_total"],
            "total_episodes": counts["e_total"],
            "watched_episodes": counts["e_watched"],
            "top_genres": top_genres,
            "recently_added_movies": m_recent[:6],
            "recently_added_shows": s_recent[:6],
            "recently_added_episodes": e_recent[:6],
            "most_watched_movies": m_top[:6],
            "most_watched_shows": s_top[:6],
        }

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
            tasks = self._build_video_stats_tasks(movie_secs, show_secs)
            results = await asyncio.gather(*(coro for _, coro in tasks)) if tasks else []

            res = self._aggregate_video_stats(movie_secs, show_secs, tasks, results)
            self._cached_video_stats = res
            self._cached_video_stats_at = time.time()
            return self._format_video_library_stats(res, base_url=base_url)
