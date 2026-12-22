"""
utils/grimmory.py - Async Grimmory API client and reading-progress mapping helpers.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

import aiohttp

from utils.db import get_pb_field

_SUBTITLE_SPLIT_RE = re.compile(r"\s*(?::|—|–|\s-\s)\s*")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def is_grimmory_configured() -> bool:
    """Return True if all required Grimmory environment variables are set."""
    return all(
        (os.getenv(k) or "").strip()
        for k in ("GRIMMORY_URL", "GRIMMORY_USERNAME", "GRIMMORY_PASSWORD")
    )


def normalize_base_url(url: str) -> str:
    """Strip trailing slashes and ensure scheme is present."""
    clean = (url or "").strip().rstrip("/")
    if clean and "://" not in clean:
        clean = f"http://{clean}"
    return clean


def clean_isbn(value: str | None) -> str:
    """Strip hyphens, spaces, and whitespace from an ISBN string."""
    if not value:
        return ""
    return re.sub(r"[\s\-]", "", str(value)).strip().upper()


def normalize_title(title: str | None) -> str:
    """Normalize a book title for matching by stripping subtitles and punctuation."""
    raw = str(title or "").strip().lower()
    if not raw:
        return ""
    main = _SUBTITLE_SPLIT_RE.split(raw, maxsplit=1)[0]
    cleaned = _NON_ALNUM_RE.sub(" ", main).strip()
    return cleaned


def _author_surnames(authors: Any) -> set[str]:
    """Extract lowercase surname tokens from a list or comma-separated author string."""
    if isinstance(authors, str):
        parts = [p.strip() for p in re.split(r"[,;&]|\band\b", authors, flags=re.I) if p.strip()]
    elif isinstance(authors, (list, tuple, set)):
        parts = [str(a).strip() for a in authors if str(a).strip()]
    else:
        return set()

    surnames: set[str] = set()
    for part in parts:
        tokens = [t for t in _NON_ALNUM_RE.sub(" ", part.lower()).split() if len(t) > 1]
        if tokens:
            surnames.add(tokens[-1])
    return surnames


def _clamp_pct(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num < 0.0:
        return 0.0
    if num > 100.0:
        return 100.0
    return num


def _positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def extract_progress(book: dict) -> tuple[float | None, int | None]:
    """
    Extract reading progress percentage (0.0-100.0) and optional exact page
    from a Grimmory book object. Prefers koreaderProgress when > 0.
    """
    if not isinstance(book, dict):
        return None, None

    koreader_obj = book.get("koreaderProgress")
    koreader_pct = (
        _clamp_pct(koreader_obj.get("percentage")) if isinstance(koreader_obj, dict) else None
    )

    candidates: list[float] = []
    for key in (
        "koreaderProgress",
        "epubProgress",
        "pdfProgress",
        "cbxProgress",
        "koboProgress",
        "audiobookProgress",
    ):
        obj = book.get(key)
        if isinstance(obj, dict):
            pct = _clamp_pct(obj.get("percentage"))
            if pct is not None:
                candidates.append(pct)

    exact_page: int | None = None
    for page_key in ("pdfProgress", "cbxProgress"):
        obj = book.get(page_key)
        if isinstance(obj, dict):
            p = _positive_int(obj.get("page"))
            if p is not None:
                exact_page = p
                break

    if koreader_pct is not None and koreader_pct > 0:
        return koreader_pct, exact_page

    if not candidates:
        return None, exact_page

    return max(candidates), exact_page


def map_read_status(book: dict, percentage: float | None) -> str | None:
    """
    Map a Grimmory book's readStatus / dateFinished / percentage to a Shisho status.
    Returns None for untouched books so unread library entries are not imported.
    """
    raw_status = str(book.get("readStatus") or "").strip().upper()
    date_finished = book.get("dateFinished")

    if raw_status == "READ" or bool(date_finished) or (percentage is not None and percentage >= 99.0):
        return "read"
    if raw_status in {"ABANDONED", "WONT_READ"}:
        return "dropped"
    if raw_status in {"READING", "RE_READING", "PARTIALLY_READ", "PAUSED"} or (
        percentage is not None and percentage > 0.0
    ):
        return "reading"
    return None


def extract_rating(book: dict) -> int:
    """Map Grimmory personalRating to Shisho's 0-5 integer star scale."""
    raw = book.get("personalRating")
    if raw is None or isinstance(raw, bool):
        return 0
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0
    if val <= 0:
        return 0
    if val <= 5:
        return max(1, min(5, int(round(val))))
    if val <= 10:
        return max(1, min(5, int(round(val / 2.0))))
    return 5


def match_pb_record(grimmory_book: dict, pb_records: list[Any]) -> Any | None:
    """
    Match a Grimmory book dict against existing PocketBase `shisho_books` records.
    Priority: ISBN-13/ISBN-10 -> exact title -> normalized title (+ author check if short).
    """
    meta = grimmory_book.get("metadata") if isinstance(grimmory_book.get("metadata"), dict) else {}
    g_isbns = {
        c
        for c in (
            clean_isbn(meta.get("isbn13")),
            clean_isbn(meta.get("isbn10")),
        )
        if c
    }
    g_title_raw = str(meta.get("title") or grimmory_book.get("title") or "").strip()
    g_title_lower = g_title_raw.lower()
    g_title_norm = normalize_title(g_title_raw)
    g_surnames = _author_surnames(meta.get("authors"))

    # 1. Exact ISBN match
    if g_isbns:
        for rec in pb_records:
            r_isbn = clean_isbn(get_pb_field(rec, "isbn", ""))
            if r_isbn and r_isbn in g_isbns:
                return rec

    # 2. Exact case-insensitive title match
    if g_title_lower:
        for rec in pb_records:
            r_title = str(get_pb_field(rec, "title", "")).strip().lower()
            if r_title and r_title == g_title_lower:
                return rec

    # 3. Normalized title match (require shared author surname for short titles)
    if g_title_norm:
        for rec in pb_records:
            r_title_norm = normalize_title(get_pb_field(rec, "title", ""))
            if r_title_norm and r_title_norm == g_title_norm:
                r_surnames = _author_surnames(get_pb_field(rec, "author", ""))
                if len(g_title_norm) < 12 and g_surnames and r_surnames:
                    if not (g_surnames & r_surnames):
                        continue
                return rec

    return None


def compute_pages(
    book: dict,
    pb_record: Any | None,
    percentage: float | None,
    exact_page: int | None,
    target_status: str,
    fallback_total_pages: int = 0,
) -> tuple[int, int]:
    """
    Compute (current_page, total_pages) from Grimmory progress, existing PB record,
    and metadata page count.
    """
    meta = book.get("metadata") if isinstance(book.get("metadata"), dict) else {}

    pb_total = 0
    pb_curr = 0
    if pb_record is not None:
        pb_total = int(get_pb_field(pb_record, "totalPages", get_pb_field(pb_record, "total_pages", 0)) or 0)
        pb_curr = int(get_pb_field(pb_record, "currentPage", get_pb_field(pb_record, "current_page", 0)) or 0)

    g_pages = _positive_int(meta.get("pageCount")) or 0
    fb_pages = _positive_int(fallback_total_pages) or 0

    if pb_total > 0:
        total_pages = pb_total
    elif g_pages > 0:
        total_pages = g_pages
    elif fb_pages > 0:
        total_pages = fb_pages
    elif percentage is not None:
        total_pages = 100
    else:
        total_pages = 0

    if exact_page is not None and exact_page > 0:
        current_page = min(total_pages, exact_page) if total_pages > 0 else exact_page
    elif target_status == "read" and total_pages > 0:
        current_page = total_pages
    elif percentage is not None and total_pages > 0:
        current_page = min(total_pages, max(0, round((percentage / 100.0) * total_pages)))
    else:
        current_page = pb_curr

    return current_page, total_pages


class GrimmoryClient:
    """Minimal async HTTP client for Grimmory's REST API."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout_seconds: float = 20.0,
    ):
        self.base_url = normalize_base_url(base_url)
        self.username = (username or "").strip()
        self.password = password or ""
        self.timeout_seconds = timeout_seconds
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at: float = 0.0

    def _is_token_valid(self) -> bool:
        return bool(self._access_token) and (self._expires_at == 0.0 or time.time() < self._expires_at - 30)

    async def login(self, session: aiohttp.ClientSession) -> str:
        """Authenticate against POST /api/v1/auth/login and cache the access token."""
        url = f"{self.base_url}/api/v1/auth/login"
        payload = {"username": self.username, "password": self.password}
        async with session.post(url, json=payload) as resp:
            if resp.status >= 400:
                text = await resp.text()
                raise RuntimeError(f"Grimmory login failed ({resp.status}): {text[:200]}")
            data = await resp.json()

        token = data.get("accessToken") or data.get("token")
        if not token:
            raise RuntimeError("Grimmory login response missing accessToken.")
        self._access_token = str(token)
        self._refresh_token = data.get("refreshToken")
        expires = data.get("expires")
        if isinstance(expires, (int, float)) and expires > 0:
            # Handle either epoch seconds/ms or TTL seconds
            if expires > 1e12:
                self._expires_at = float(expires) / 1000.0
            elif expires > 1e9:
                self._expires_at = float(expires)
            else:
                self._expires_at = time.time() + float(expires)
        else:
            self._expires_at = time.time() + 3600.0
        return self._access_token

    async def fetch_books(self) -> list[dict]:
        """Fetch all books from GET /api/v1/books?withDescription=false with auto-auth retry."""
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if not self._is_token_valid():
                await self.login(session)

            url = f"{self.base_url}/api/v1/books"
            params = {"withDescription": "false"}
            headers = {"Authorization": f"Bearer {self._access_token}"}

            async with session.get(url, params=params, headers=headers) as resp:
                if resp.status == 401:
                    await self.login(session)
                    headers = {"Authorization": f"Bearer {self._access_token}"}
                    async with session.get(url, params=params, headers=headers) as retry_resp:
                        if retry_resp.status >= 400:
                            text = await retry_resp.text()
                            raise RuntimeError(
                                f"Grimmory fetch_books failed ({retry_resp.status}): {text[:200]}"
                            )
                        data = await retry_resp.json()
                elif resp.status >= 400:
                    text = await resp.text()
                    raise RuntimeError(f"Grimmory fetch_books failed ({resp.status}): {text[:200]}")
                else:
                    data = await resp.json()

        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            items = data.get("content") or data.get("items") or data.get("data") or []
            return items if isinstance(items, list) else []
        return []
