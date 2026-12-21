"""Announcements and book suggestion HTTP handlers."""

import json
import os
import re
from typing import Any, Callable

import aiohttp.web
import sentry_sdk

from utils.db import _get_pb_field as get_pb_field
from utils.db import get_pb_client, run_in_executor

from .middleware import RateLimiter


def validate_and_sanitize_suggestion_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Payload must be a JSON object.")

    def clean_str(val: str, max_len: int, allow_newlines: bool = False) -> str:
        s = str(val or "")
        if allow_newlines:
            s = "".join(
                ch for ch in s if ch in "\r\n\t" or not (0 <= ord(ch) < 32 or ord(ch) == 127)
            )
        else:
            s = "".join(ch for ch in s if not (0 <= ord(ch) < 32 or ord(ch) == 127))
        return s.strip()[:max_len].strip()

    title = clean_str(data.get("title", ""), max_len=200)
    author = clean_str(data.get("author", ""), max_len=150)
    reason = clean_str(data.get("reason", ""), max_len=1000, allow_newlines=True)
    submitter = clean_str(data.get("submitter", ""), max_len=100) or "Anonymous"

    raw_isbn = str(data.get("isbn", "") or "").strip()
    clean_isbn = re.sub(r"[\s\-]", "", raw_isbn)
    if clean_isbn:
        if not (re.fullmatch(r"^\d{13}$", clean_isbn) or re.fullmatch(r"^\d{9}[\dXx]$", clean_isbn)):
            raise ValueError("Invalid ISBN format. ISBN must be a valid 10 or 13-digit number.")

    if not title and not clean_isbn:
        raise ValueError("Please provide a Book Title or an ISBN.")

    return {
        "title": title,
        "author": author,
        "isbn": clean_isbn,
        "reason": reason,
        "submitter": submitter,
    }


async def handle_get_announcements(request: aiohttp.web.Request) -> aiohttp.web.Response:
    def _read_announcements():
        filename = os.path.join("data", "announcements.json")
        if not os.path.exists(filename) and os.path.exists("announcements.json"):
            filename = "announcements.json"

        if os.path.exists(filename):
            with open(filename, "r", encoding="utf-8") as f:
                return json.load(f)
        return []

    try:
        data = await run_in_executor(_read_announcements)
        return aiohttp.web.json_response(data)
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response({"error": "An internal error occurred"}, status=500)


async def handle_book_suggest(
    request: aiohttp.web.Request,
    *,
    bot: Any,
    rate_limiter: RateLimiter,
) -> aiohttp.web.Response:
    if not rate_limiter.check(request, limit=15, window=300):
        return aiohttp.web.json_response(
            {"error": "Rate limit exceeded. Please try again later."},
            status=429,
        )

    try:
        data = await request.json()
    except Exception:
        return aiohttp.web.json_response({"error": "Invalid JSON body."}, status=400)

    try:
        validated = validate_and_sanitize_suggestion_payload(data)
    except ValueError as ve:
        return aiohttp.web.json_response({"error": str(ve)}, status=400)

    suggested_books_cog = bot.get_cog("SuggestedBooks")
    if not suggested_books_cog:
        return aiohttp.web.json_response(
            {"error": "Suggestion service is temporarily unavailable."},
            status=503,
        )

    try:
        res_data = await suggested_books_cog.add_suggestion(
            title=validated["title"],
            author=validated["author"],
            isbn=validated["isbn"],
            sender_name=validated["submitter"],
            message=validated["reason"],
            is_public=True,
            suggested_from="Web Form",
        )
        display_name = res_data.get(
            "display_name", validated["title"] or validated["isbn"] or "Unknown Book"
        )
        return aiohttp.web.json_response(
            {
                "success": True,
                "display_name": display_name,
                "book": {
                    "id": res_data.get("id", ""),
                    "title": res_data.get("title", validated["title"]),
                    "author": res_data.get("author", validated["author"]),
                    "isbn": res_data.get("isbn", validated["isbn"]),
                },
            }
        )
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response(
            {"error": "Failed to save suggestion. Please try again later."},
            status=500,
        )


async def handle_get_suggestions(
    request: aiohttp.web.Request,
    *,
    pb_url: str | None,
    get_pb: Callable[[], Any] = get_pb_client,
) -> aiohttp.web.Response:
    def _fetch():
        pb = get_pb()
        records = pb.collection("shisho_books_recommendations").get_list(
            1,
            50,
            query_params={
                "sort": "-date_suggested,-created",
                "filter": "is_public = true",
            },
        )
        books = []
        for r in records.items:
            cover_name = get_pb_field(r, "cover", "")
            coll_id = get_pb_field(r, "collection_id", "") or "shisho_books_recommendations"
            rec_id = get_pb_field(r, "id", "")

            cover_url = ""
            if cover_name and pb_url and rec_id:
                cover_url = f"{pb_url.rstrip('/')}/api/files/{coll_id}/{rec_id}/{cover_name}"

            books.append(
                {
                    "id": rec_id,
                    "title": get_pb_field(r, "title", ""),
                    "author": get_pb_field(r, "author", ""),
                    "isbn": get_pb_field(r, "isbn", ""),
                    "message": get_pb_field(r, "message", ""),
                    "date_suggested": get_pb_field(r, "date_suggested", ""),
                    "suggested_from": get_pb_field(r, "suggested_from", ""),
                    "cover_url": cover_url,
                }
            )
        return books

    try:
        books = await run_in_executor(_fetch)
        return aiohttp.web.json_response({"books": books})
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response({"error": "Failed to fetch suggestions"}, status=500)
