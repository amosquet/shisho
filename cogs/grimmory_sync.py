"""
cogs/grimmory_sync.py - Automatically sync reading progress from Grimmory to Shisho's PocketBase reading list.
"""

from __future__ import annotations

from datetime import datetime
import os
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks
import sentry_sdk

from utils import google_books
from utils.db import (
    get_discord_user_id,
    get_pb_client,
    get_pb_field,
    prepare_file_upload_payload,
    run_in_executor,
)
from utils.env import get_owner_id, parse_int_env
from utils.grimmory import (
    GrimmoryClient,
    clean_isbn,
    compute_pages,
    extract_progress,
    extract_rating,
    is_grimmory_configured,
    map_read_status,
    match_pb_record,
)
from utils.json_store import read_json, write_json_atomic

STATE_PATH = os.path.join("data", "grimmory_sync_state.json")


class GrimmorySync(commands.Cog):
    """Polls Grimmory and mirrors active/finished reading progress into `shisho_books`."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.owner_id = get_owner_id()
        self.google_books_api_key = os.getenv("GOOGLE_BOOKS_API_KEY")
        self.state_path = STATE_PATH
        self.interval_minutes = max(1, parse_int_env("GRIMMORY_SYNC_INTERVAL_MINUTES", 10))
        self._client: GrimmoryClient | None = None

    def get_pb_client(self):
        return get_pb_client()

    def get_grimmory_client(self) -> GrimmoryClient:
        if self._client is None:
            self._client = GrimmoryClient(
                base_url=os.getenv("GRIMMORY_URL", ""),
                username=os.getenv("GRIMMORY_USERNAME", ""),
                password=os.getenv("GRIMMORY_PASSWORD", ""),
            )
        return self._client

    def _load_state(self) -> dict[str, dict[str, Any]]:
        try:
            data = read_json(self.state_path, default={})
            return data if isinstance(data, dict) else {}
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return {}

    def _save_state(self, state: dict[str, dict[str, Any]]) -> None:
        write_json_atomic(self.state_path, state)

    async def cog_load(self):
        has_pb_config = all(
            (os.getenv(k) or "").strip()
            for k in ("POCKETBASE_URL", "POCKETBASE_USER", "POCKETBASE_PASSWORD")
        )
        if is_grimmory_configured() and has_pb_config and self.owner_id:
            self.sync_grimmory_progress.change_interval(minutes=float(self.interval_minutes))
            if not self.sync_grimmory_progress.is_running():
                self.sync_grimmory_progress.start()

    def cog_unload(self):
        if self.sync_grimmory_progress.is_running():
            self.sync_grimmory_progress.cancel()

    async def sync_once(self, force: bool = False) -> dict[str, int]:
        """
        Run a single Grimmory -> PocketBase reading progress sync pass.
        Returns counts: added, updated, unchanged, skipped, errors.
        """
        stats = {"added": 0, "updated": 0, "unchanged": 0, "skipped": 0, "errors": 0}
        if not self.owner_id:
            return stats

        client = self.get_grimmory_client()
        books = await client.fetch_books()

        def _fetch_pb_books():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, self.owner_id)
            if not pb_user_id:
                return None, []
            records = pb.collection("shisho_books").get_full_list(
                query_params={"filter": f"owner='{pb_user_id}'"}
            )
            return pb_user_id, records

        pb_user_id, pb_records = await run_in_executor(_fetch_pb_books)
        if not pb_user_id:
            return stats

        pb_by_id = {str(get_pb_field(r, "id", "")): r for r in pb_records}
        state = self._load_state()
        state_dirty = False
        today = datetime.now().strftime("%Y-%m-%d")

        for book in books:
            try:
                if not isinstance(book, dict) or book.get("id") is None:
                    stats["skipped"] += 1
                    continue

                book_id_str = str(book["id"])
                percentage, exact_page = extract_progress(book)
                target_status = map_read_status(book, percentage)
                if target_status is None:
                    stats["skipped"] += 1
                    continue

                g_rating = extract_rating(book)
                date_finished_raw = str(book.get("dateFinished") or "").strip()
                date_finished = date_finished_raw[:10] if len(date_finished_raw) >= 10 else ""
                last_read_time = str(book.get("lastReadTime") or "").strip()

                fingerprint = {
                    "status": target_status,
                    "pct": round(percentage, 1) if percentage is not None else None,
                    "exactPage": exact_page,
                    "rating": g_rating,
                    "dateFinished": date_finished,
                }
                prev = state.get(book_id_str)
                if (
                    not force
                    and isinstance(prev, dict)
                    and prev.get("status") == fingerprint["status"]
                    and prev.get("pct") == fingerprint["pct"]
                    and prev.get("exactPage") == fingerprint["exactPage"]
                    and prev.get("rating") == fingerprint["rating"]
                    and prev.get("dateFinished") == fingerprint["dateFinished"]
                ):
                    stats["unchanged"] += 1
                    continue

                # Match previously linked PB ID first, then ISBN / title matching
                matched = None
                if isinstance(prev, dict) and prev.get("pbId"):
                    matched = pb_by_id.get(str(prev["pbId"]))
                if matched is None:
                    matched = match_pb_record(book, pb_records)

                meta = book.get("metadata") if isinstance(book.get("metadata"), dict) else {}

                if matched is not None:
                    matched_id = str(get_pb_field(matched, "id", ""))
                    current_page, total_pages = compute_pages(
                        book, matched, percentage, exact_page, target_status
                    )

                    cur_status = str(get_pb_field(matched, "status", "")).strip().lower()
                    cur_page = int(
                        get_pb_field(matched, "currentPage", get_pb_field(matched, "current_page", 0))
                        or 0
                    )
                    cur_total = int(
                        get_pb_field(matched, "totalPages", get_pb_field(matched, "total_pages", 0))
                        or 0
                    )
                    cur_start = str(
                        get_pb_field(matched, "startDate", get_pb_field(matched, "start_date", ""))
                        or ""
                    ).strip()
                    cur_end = str(
                        get_pb_field(matched, "endDate", get_pb_field(matched, "end_date", ""))
                        or ""
                    ).strip()
                    cur_rating = int(get_pb_field(matched, "rating", 0) or 0)

                    update_payload: dict[str, Any] = {}
                    if target_status != cur_status:
                        update_payload["status"] = target_status
                    if current_page != cur_page:
                        update_payload["currentPage"] = current_page
                    if cur_total == 0 and total_pages > 0:
                        update_payload["totalPages"] = total_pages
                    if target_status == "reading" and not cur_start:
                        update_payload["startDate"] = today
                    elif target_status == "read" and not cur_end:
                        update_payload["endDate"] = date_finished or today
                    if g_rating > 0 and cur_rating == 0:
                        update_payload["rating"] = g_rating

                    if update_payload:
                        def _update(rec_id=matched_id, payload=update_payload):
                            pb = self.get_pb_client()
                            return pb.collection("shisho_books").update(rec_id, payload)

                        updated_rec = await run_in_executor(_update)
                        pb_by_id[matched_id] = updated_rec
                        for idx, rec in enumerate(pb_records):
                            if str(get_pb_field(rec, "id", "")) == matched_id:
                                pb_records[idx] = updated_rec
                                break
                        stats["updated"] += 1
                    else:
                        stats["unchanged"] += 1

                    state[book_id_str] = {
                        **fingerprint,
                        "currentPage": current_page,
                        "totalPages": total_pages,
                        "lastReadTime": last_read_time,
                        "pbId": matched_id,
                    }
                    state_dirty = True
                else:
                    # New active/read book: enrich missing metadata cleanly if possible
                    title = str(meta.get("title") or book.get("title") or "Unknown Title").strip()
                    raw_authors = meta.get("authors") or []
                    author = (
                        ", ".join(str(a).strip() for a in raw_authors if str(a).strip())
                        if isinstance(raw_authors, list)
                        else str(raw_authors or "").strip()
                    ) or "Unknown Author"
                    isbn = clean_isbn(meta.get("isbn13")) or clean_isbn(meta.get("isbn10"))
                    publish_date = str(meta.get("publishedDate") or "").strip()
                    description = str(meta.get("description") or "").strip()
                    image_url = ""
                    cover_filename = None
                    cover_data = None
                    fallback_pages = 0

                    if not isbn or not publish_date or not meta.get("pageCount") or not description:
                        query = f"isbn:{isbn}" if isbn else f"{title} {author}".strip()
                        if query:
                            try:
                                gb = await google_books.fetch_book_data(
                                    query, self.google_books_api_key
                                )
                                if isinstance(gb, dict):
                                    isbn = isbn or clean_isbn(gb.get("isbn"))
                                    if not publish_date and gb.get("publishedDate") not in (
                                        None,
                                        "",
                                        "Unknown",
                                    ):
                                        publish_date = str(gb["publishedDate"])
                                    if not description and gb.get("description") not in (
                                        None,
                                        "",
                                        "No description available.",
                                    ):
                                        description = str(gb["description"])
                                    if gb.get("pageCount"):
                                        fallback_pages = int(gb["pageCount"] or 0)
                                    thumb = str(gb.get("thumbnail") or "").strip()
                                    if thumb:
                                        image_url = thumb
                                        cover_filename, cover_data = (
                                            await google_books.download_image(thumb)
                                        )
                            except Exception as e:
                                sentry_sdk.capture_exception(e)

                    current_page, total_pages = compute_pages(
                        book,
                        None,
                        percentage,
                        exact_page,
                        target_status,
                        fallback_total_pages=fallback_pages,
                    )

                    new_book = {
                        "owner": str(pb_user_id),
                        "title": title,
                        "author": author,
                        "status": target_status,
                        "publishDate": publish_date,
                        "isbn": isbn,
                        "startDate": today if target_status in ("reading", "read") else "",
                        "endDate": (date_finished or today) if target_status == "read" else "",
                        "completed": "",
                        "description": description,
                        "imageUrl": image_url,
                        "currentPage": current_page,
                        "totalPages": total_pages,
                        "rating": g_rating,
                    }

                    def _create(entry=new_book, c_name=cover_filename, c_bytes=cover_data):
                        pb = self.get_pb_client()
                        files = {"cover": (c_name, c_bytes)} if c_name and c_bytes else None
                        payload = prepare_file_upload_payload(entry, files)
                        return pb.collection("shisho_books").create(payload)

                    created_rec = await run_in_executor(_create)
                    created_id = str(get_pb_field(created_rec, "id", ""))
                    if created_id:
                        pb_by_id[created_id] = created_rec
                        pb_records.append(created_rec)

                    state[book_id_str] = {
                        **fingerprint,
                        "currentPage": current_page,
                        "totalPages": total_pages,
                        "lastReadTime": last_read_time,
                        "pbId": created_id,
                    }
                    state_dirty = True
                    stats["added"] += 1
            except Exception as e:
                stats["errors"] += 1
                sentry_sdk.capture_exception(e)

        if state_dirty:
            self._save_state(state)

        return stats

    @tasks.loop(minutes=10.0)
    async def sync_grimmory_progress(self):
        try:
            await self.sync_once(force=False)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            print(f"Error in Grimmory reading progress sync task: {e}")

    @sync_grimmory_progress.before_loop
    async def before_sync_grimmory_progress(self):
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="sync_grimmory",
        description="Sync reading progress from Grimmory to your reading list.",
    )
    async def sync_grimmory_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not is_grimmory_configured():
            await interaction.followup.send(
                "Grimmory sync is not configured. Set `GRIMMORY_URL`, `GRIMMORY_USERNAME`, "
                "and `GRIMMORY_PASSWORD` in `.env`."
            )
            return
        try:
            stats = await self.sync_once(force=True)
            await interaction.followup.send(
                f"Grimmory sync complete — Added: **{stats['added']}**, "
                f"Updated: **{stats['updated']}**, Unchanged: **{stats['unchanged']}**, "
                f"Skipped (unread): **{stats['skipped']}**, Errors: **{stats['errors']}**."
            )
        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(f"Grimmory sync failed: {e}")


async def setup(bot: commands.Bot):
    await bot.add_cog(GrimmorySync(bot))
