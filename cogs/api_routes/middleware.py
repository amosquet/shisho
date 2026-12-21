"""Shared middleware, request parsing, rate limiting, and auth helpers for Shisho API."""

import inspect
import ipaddress
import os
import time
from typing import Any, Callable

import aiohttp.web

from utils.db import run_in_executor, validate_pb_token


@aiohttp.web.middleware
async def cors_middleware(request: aiohttp.web.Request, handler):
    if request.method == "OPTIONS":
        response = aiohttp.web.Response(status=204)
    else:
        try:
            response = await handler(request)
        except aiohttp.web.HTTPException as ex:
            response = ex

    # Configurable CORS origins with fallback to '*'
    raw_origins = os.getenv("CORS_ALLOWED_ORIGINS", "*").strip()
    if raw_origins == "*":
        response.headers["Access-Control-Allow-Origin"] = "*"
    else:
        allowed = [o.strip() for o in raw_origins.split(",") if o.strip()]
        origin = request.headers.get("Origin")
        if origin and origin in allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"

    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"

    # Security headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


async def _maybe_await(fn, *args, **kwargs):
    if not callable(fn):
        return None
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _extract_bearer_token(request: aiohttp.web.Request) -> str | None:
    """Extract the Bearer token from the Authorization header robustly."""
    auth_header = request.headers.get("Authorization", "").strip()
    parts = auth_header.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1].strip()
        if token and len(token) >= 10:
            return token
    return None


def _get_client_ip(request: aiohttp.web.Request) -> str:
    """Extract and validate client IP with proxy verification."""
    trust_proxy = os.getenv("TRUST_PROXIES", "true").lower() in ("true", "1", "yes")
    if trust_proxy:
        cf_ip = request.headers.get("CF-Connecting-IP", "").strip()
        if cf_ip:
            try:
                ipaddress.ip_address(cf_ip)
                return cf_ip
            except ValueError:
                pass
        xff = request.headers.get("X-Forwarded-For", "").strip()
        if xff:
            candidate = xff.split(",")[0].strip()
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                pass
    return request.remote or "unknown"


def _get_query_param(request: aiohttp.web.Request, key: str, default: str = "") -> str:
    """Safely extract and strip a query parameter from an aiohttp request (or mock)."""
    if hasattr(request, "query"):
        query = request.query
        if hasattr(query, "get"):
            val = query.get(key, default)
            return str(val if val is not None else default).strip()
        if isinstance(query, dict):
            val = query.get(key, default)
            return str(val if val is not None else default).strip()
    return default


def _get_public_base_url(request: aiohttp.web.Request) -> str:
    env_base = os.getenv("PUBLIC_API_URL", "").strip()
    if env_base:
        return env_base.rstrip("/")
    host = request.headers.get("Host", "").strip()
    if not host:
        return ""
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    if proto not in ("http", "https"):
        proto = getattr(request, "scheme", "https") or "https"
    return f"{proto}://{host}"


class RateLimiter:
    """Simple in-memory sliding-window rate limiter keyed by client IP."""

    def __init__(self):
        self.rate_limits: dict[str, list[float]] = {}

    def check(self, request: aiohttp.web.Request, limit: int = 5, window: int = 300) -> bool:
        ip = _get_client_ip(request)
        now = time.time()
        self.rate_limits[ip] = [t for t in self.rate_limits.get(ip, []) if now - t < window]
        if len(self.rate_limits[ip]) >= limit:
            return False
        self.rate_limits[ip].append(now)
        return True

    def cleanup(self, now: float | None = None, window: int = 300) -> int:
        ts = time.time() if now is None else now
        empty_ips = []
        for ip, times in self.rate_limits.items():
            valid_times = [t for t in times if ts - t < window]
            if not valid_times:
                empty_ips.append(ip)
            else:
                self.rate_limits[ip] = valid_times
        for ip in empty_ips:
            del self.rate_limits[ip]
        return len(empty_ips)


async def require_pb_auth(
    request: aiohttp.web.Request,
    rate_limiter: RateLimiter,
    *,
    limit: int = 5,
    window: int = 300,
    validator: Callable[[str], Any] = validate_pb_token,
) -> tuple[Any | None, aiohttp.web.Response | None]:
    """Enforce rate limiting and PocketBase Bearer-token authentication."""
    if not rate_limiter.check(request, limit=limit, window=window):
        return None, aiohttp.web.json_response(
            {"error": "Rate limit exceeded. Please try again later."},
            status=429,
        )

    token = _extract_bearer_token(request)
    if not token:
        return None, aiohttp.web.json_response(
            {"error": "Authorization required"},
            status=401,
        )

    user_record = await run_in_executor(validator, token)
    if not user_record:
        return None, aiohttp.web.json_response(
            {"error": "Invalid or expired token"},
            status=401,
        )

    return user_record, None
