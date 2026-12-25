"""Uptime Kuma public status proxy and HTTP handler for Shisho API."""

from datetime import datetime, timezone
import os
import time
from typing import Any

import aiohttp
import aiohttp.web
import sentry_sdk

DEFAULT_UPTIME_KUMA_URL = "https://kuma.amcloud.dev"
DEFAULT_UPTIME_KUMA_SLUG = "public"
DEFAULT_CACHE_TTL = 30
MAX_STALE_AGE = 300


def _read_cache_ttl(raw: str | None = None) -> int:
    val = raw if raw is not None else os.getenv("UPTIME_KUMA_CACHE_TTL", str(DEFAULT_CACHE_TTL))
    try:
        parsed = int(str(val).strip())
        if parsed >= 0:
            return parsed
    except (ValueError, TypeError):
        pass
    return DEFAULT_CACHE_TTL


def summarize_kuma_status(
    page_data: dict[str, Any],
    heartbeat_data: dict[str, Any],
    *,
    status_url: str = "",
) -> dict[str, Any]:
    """Summarize Uptime Kuma public status page + heartbeat payloads."""
    monitor_names: dict[str, str] = {}
    public_groups = page_data.get("publicGroupList") or []
    for group in public_groups:
        if not isinstance(group, dict):
            continue
        for monitor in group.get("monitorList") or []:
            if not isinstance(monitor, dict) or monitor.get("id") is None:
                continue
            mid = str(monitor["id"])
            monitor_names[mid] = str(monitor.get("name") or f"Monitor {mid}").strip()

    heartbeat_list = heartbeat_data.get("heartbeatList") or {}
    if not isinstance(heartbeat_list, dict):
        heartbeat_list = {}

    uptime_list = heartbeat_data.get("uptimeList") or {}
    if not isinstance(uptime_list, dict):
        uptime_list = {}

    monitor_ids = list(monitor_names.keys()) if monitor_names else [str(k) for k in heartbeat_list.keys()]

    up = 0
    down = 0
    pending = 0
    maintenance = 0
    down_monitors: list[str] = []

    for mid in monitor_ids:
        beats = heartbeat_list.get(mid)
        if not isinstance(beats, list) or not beats:
            continue
        last_beat = beats[-1]
        if not isinstance(last_beat, dict):
            continue
        status_code = last_beat.get("status")
        if status_code == 1:
            up += 1
        elif status_code == 0:
            down += 1
            down_monitors.append(monitor_names.get(mid) or f"Monitor {mid}")
        elif status_code == 2:
            pending += 1
        elif status_code == 3:
            maintenance += 1

    total = len(monitor_ids)
    has_maintenance = maintenance > 0 or bool(page_data.get("maintenanceList"))

    if total == 0:
        state = "unknown"
    elif down == total or (down >= 2 and down * 2 >= total):
        state = "outage"
    elif down > 0:
        state = "degraded"
    elif has_maintenance:
        state = "maintenance"
    elif pending > 0:
        state = "degraded"
    else:
        state = "operational"

    uptime_values: list[float] = []
    for mid in monitor_ids:
        raw_uptime = uptime_list.get(f"{mid}_24")
        if isinstance(raw_uptime, (int, float)) and not isinstance(raw_uptime, bool):
            uptime_values.append(float(raw_uptime))

    uptime_24h = (
        round((sum(uptime_values) / len(uptime_values)) * 100, 2)
        if uptime_values
        else None
    )

    return {
        "state": state,
        "monitors": {
            "total": total,
            "up": up,
            "down": down,
            "pending": pending,
            "maintenance": maintenance,
        },
        "uptime_24h": uptime_24h,
        "down_monitors": down_monitors,
        "status_url": status_url,
        "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


class StatusMonitor:
    """Async cached client for Uptime Kuma's public status page endpoints."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        slug: str | None = None,
        cache_ttl: int | None = None,
    ):
        raw_url = base_url if base_url is not None else os.getenv("UPTIME_KUMA_URL", DEFAULT_UPTIME_KUMA_URL)
        self.base_url = (raw_url or DEFAULT_UPTIME_KUMA_URL).strip().rstrip("/")
        raw_slug = slug if slug is not None else os.getenv("UPTIME_KUMA_SLUG", DEFAULT_UPTIME_KUMA_SLUG)
        self.slug = (raw_slug or DEFAULT_UPTIME_KUMA_SLUG).strip().strip("/")
        self.cache_ttl = cache_ttl if cache_ttl is not None else _read_cache_ttl()

        self._session: aiohttp.ClientSession | None = None
        self._cache_data: dict[str, Any] | None = None
        self._cache_ts: float = 0.0

    @property
    def status_page_url(self) -> str:
        return f"{self.base_url}/status/{self.slug}"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=8)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _fetch_kuma_payloads(self) -> tuple[dict[str, Any], dict[str, Any]]:
        session = await self._get_session()
        page_url = f"{self.base_url}/api/status-page/{self.slug}"
        heartbeat_url = f"{self.base_url}/api/status-page/heartbeat/{self.slug}"

        async with session.get(page_url) as page_resp:
            page_resp.raise_for_status()
            page_data = await page_resp.json()

        async with session.get(heartbeat_url) as hb_resp:
            hb_resp.raise_for_status()
            hb_data = await hb_resp.json()

        return page_data, hb_data

    async def get_status(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._cache_data is not None and (now - self._cache_ts) < self.cache_ttl:
            return self._cache_data

        try:
            page_data, hb_data = await self._fetch_kuma_payloads()
            summary = summarize_kuma_status(
                page_data,
                hb_data,
                status_url=self.status_page_url,
            )
            self._cache_data = summary
            self._cache_ts = now
            return summary
        except Exception:
            if self._cache_data is not None and (now - self._cache_ts) < MAX_STALE_AGE:
                return self._cache_data
            raise


async def handle_status(
    request: aiohttp.web.Request,
    *,
    status_monitor: Any,
) -> aiohttp.web.Response:
    try:
        data = await status_monitor.get_status()
        return aiohttp.web.json_response(
            data,
            headers={"Cache-Control": "public, max-age=30"},
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"state": "unknown", "error": "Failed to fetch homelab status"},
            status=502,
        )
