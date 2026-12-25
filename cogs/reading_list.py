import os
from datetime import datetime

import discord
from discord import app_commands
import sentry_sdk
from discord.ext import commands

from utils.db import (
    get_pb_client,
    get_pb_field,
    get_discord_user_id,
    prepare_file_upload_payload,
    run_in_executor,
)
from utils.discord_helpers import UNLINKED_ACCOUNT_MESSAGE
from utils.tmdb import format_rating, normalize_rating

RATING_CHOICES = [
    app_commands.Choice(name="½ (0.5)", value=0.5),
    app_commands.Choice(name="★ (1.0)", value=1.0),
    app_commands.Choice(name="★½ (1.5)", value=1.5),
    app_commands.Choice(name="★★ (2.0)", value=2.0),
    app_commands.Choice(name="★★½ (2.5)", value=2.5),
    app_commands.Choice(name="★★★ (3.0)", value=3.0),
    app_commands.Choice(name="★★★½ (3.5)", value=3.5),
    app_commands.Choice(name="★★★★ (4.0)", value=4.0),
    app_commands.Choice(name="★★★★½ (4.5)", value=4.5),
    app_commands.Choice(name="★★★★★ (5.0)", value=5.0),
]

EDIT_RATING_CHOICES = [app_commands.Choice(name="Clear Rating (0)", value=0.0)] + RATING_CHOICES

class ReadingList(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.google_books_api_key = os.getenv("GOOGLE_BOOKS_API_KEY")

    def get_pb_client(self):
        return get_pb_client()

    @app_commands.command(name="addbook", description="Adds a book to the reading list on PocketBase.")
    @app_commands.describe(
        title="Title of the book",
        author="Author of the book",
        publish_date="Publish date",
        isbn="ISBN of the book",
        status="Status of the book",
        start_date="Start reading date (YYYY-MM-DD)",
        end_date="Finished reading date (YYYY-MM-DD)",
        completed="Completion details or notes",
        description="Book synopsis or review",
        cover_image="Optional cover image for the book",
        current_page="Current page number (>= 0)",
        total_pages="Total number of pages (>= 0, auto-filled if omitted)",
        rating="Rating from 0.5 to 5.0 stars"
    )
    @app_commands.choices(status=[
        app_commands.Choice(name="Planned", value="planned"),
        app_commands.Choice(name="Reading", value="reading"),
        app_commands.Choice(name="Read", value="read"),
        app_commands.Choice(name="Dropped", value="dropped"),
    ], rating=RATING_CHOICES)
    async def add_book(
        self,
        interaction: discord.Interaction,
        status: app_commands.Choice[str],
        title: str | None = None,
        author: str | None = None,
        isbn: str | None = None,
        publish_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        completed: str | None = None,
        description: str | None = None,
        cover_image: discord.Attachment = None,
        current_page: int | None = None,
        total_pages: int | None = None,
        rating: app_commands.Choice[float] | None = None,
    ):
        if not title and not isbn:
            await interaction.response.send_message("You must provide either a title or an ISBN.", ephemeral=True)
            return
            
        await interaction.response.defer()
        status_val = status.value
        today = datetime.now().strftime("%Y-%m-%d")

        final_start_date = (
            start_date
            if start_date
            else (today if status_val in ["read", "reading"] else "")
        )
        final_end_date = end_date if end_date else (today if status_val == "read" else "")

        cover_filename = None
        cover_data = None
        if cover_image:
            cover_filename = cover_image.filename
            cover_data = await cover_image.read()

        fetched_image_url = ""
        fetched_desc = ""
        fetched_total_pages = 0
        api_key = self.google_books_api_key or os.getenv("GOOGLE_BOOKS_API_KEY")
        if (
            not publish_date
            or not isbn
            or not cover_data
            or total_pages is None
            or not (title and author)
        ):
            from utils import google_books
            search_query = isbn if isbn else (f"{title} {author}".strip() if (title and author) else (title or ""))
            if search_query:
                book_data = await google_books.fetch_book_data(search_query, api_key)
                if isinstance(book_data, dict):
                    title = title or book_data.get("title", "Unknown Title")
                    authors = book_data.get("authors", [])
                    if not author and authors and authors != ["Unknown Author"]:
                        author = ", ".join(authors)
                    publish_date = publish_date or book_data.get("publishedDate", "")
                    isbn = isbn or book_data.get("isbn", "")
                    fetched_image_url = book_data.get("thumbnail", "")
                    fetched_total_pages = int(book_data.get("pageCount") or 0)
                    desc = book_data.get("description", "")
                    if desc and desc != "No description available.":
                        fetched_desc = desc

                    if not cover_data and fetched_image_url:
                        cover_filename, cover_data = await google_books.download_image(fetched_image_url)

        title = title or "Unknown Title"
        author = author or "Unknown Author"
        publish_date = publish_date or ""
        isbn = isbn or ""
        final_desc = description if description is not None else fetched_desc
        final_completed = completed or ""
        final_total_pages = max(0, int(total_pages if total_pages is not None else fetched_total_pages))
        final_current_page = max(0, int(current_page if current_page is not None else 0))
        if status_val == "read" and final_total_pages > 0 and final_current_page == 0:
            final_current_page = final_total_pages
        final_rating = normalize_rating(rating.value if rating is not None else 0.0)

        try:
            await self.add_book_to_pocketbase(
                str(interaction.user.id), 
                title, 
                author, 
                status_val, 
                publish_date, 
                isbn, 
                final_start_date, 
                final_end_date, 
                fetched_image_url,
                final_desc,
                cover_filename, 
                cover_data,
                completed=final_completed,
                current_page=final_current_page,
                total_pages=final_total_pages,
                rating=final_rating,
            )
            extras = []
            if final_total_pages > 0 or final_current_page > 0:
                if final_total_pages > 0:
                    pct = round((final_current_page / final_total_pages) * 100)
                    extras.append(f"Progress: {final_current_page}/{final_total_pages} pages ({pct}%)")
                else:
                    extras.append(f"Page {final_current_page}")
            if final_rating > 0:
                extras.append(f"Rating: {format_rating(final_rating)}")
            extra_str = f" [{' | '.join(extras)}]" if extras else ""
            await interaction.followup.send(
                f"Successfully added **{title}** by {author} to the reading list!{extra_str}"
            )
        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(f"An error occurred: {e}")

    async def add_book_to_pocketbase(
        self,
        discord_id: str,
        title: str,
        author: str,
        status_val: str = "planned",
        publish_date: str = "",
        isbn: str = "",
        final_start_date: str = "",
        final_end_date: str = "",
        image_url: str = "",
        description: str = "",
        cover_filename: str | None = None,
        cover_data: bytes | None = None,
        completed: str = "",
        current_page: int = 0,
        total_pages: int = 0,
        rating: float = 0.0,
        **kwargs,
    ):
        isbn = isbn.replace("-", "").replace(" ", "").strip() if isbn else ""
        status_val = kwargs.get("status", status_val)
        final_start_date = kwargs.get("startDate", kwargs.get("start_date", final_start_date))
        final_end_date = kwargs.get("endDate", kwargs.get("end_date", final_end_date))
        publish_date = kwargs.get("publishDate", publish_date)
        completed = kwargs.get("completed", completed)
        description = kwargs.get("description", description)
        image_url = kwargs.get("imageUrl", kwargs.get("image_url", image_url)) or ""

        raw_curr = kwargs.get("currentPage", kwargs.get("current_page", current_page))
        raw_total = kwargs.get("totalPages", kwargs.get("total_pages", total_pages))
        raw_rating = kwargs.get("rating", rating)

        safe_curr = max(0, int(raw_curr or 0))
        safe_total = max(0, int(raw_total or 0))
        safe_rating = normalize_rating(raw_rating)

        if status_val == "read" and safe_total > 0 and safe_curr == 0:
            safe_curr = safe_total

        def _add():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, discord_id)
            if not pb_user_id:
                raise Exception(UNLINKED_ACCOUNT_MESSAGE)

            new_book = {
                "owner": str(pb_user_id),
                "title": title,
                "author": author,
                "status": status_val,
                "publishDate": publish_date,
                "isbn": isbn,
                "startDate": final_start_date,
                "endDate": final_end_date,
                "completed": str(completed) if completed is not None else "",
                "description": description,
                "imageUrl": image_url,
                "currentPage": safe_curr,
                "totalPages": safe_total,
                "rating": safe_rating,
            }
            
            files = {"cover": (cover_filename, cover_data)} if cover_filename and cover_data else None
            final_entry = prepare_file_upload_payload(new_book, files)
                
            return pb.collection("shisho_books").create(final_entry)

        return await run_in_executor(_add)

    async def fetch_reading_list(self, discord_id: str) -> list[dict]:
        def _fetch():
            try:
                pb = self.get_pb_client()
                pb_user_id = get_discord_user_id(pb, discord_id)
                if not pb_user_id:
                    return []

                records = pb.collection("shisho_books").get_full_list(query_params={"filter": f"owner='{pb_user_id}'"})
                result = []
                for r in records:
                    result.append({
                        "id": get_pb_field(r, "id"),
                        "title": get_pb_field(r, "title"),
                        "author": get_pb_field(r, "author"),
                        "status": get_pb_field(r, "status"),
                        "publishDate": get_pb_field(r, "publishDate", get_pb_field(r, "publish_date")),
                        "isbn": get_pb_field(r, "isbn"),
                        "startDate": get_pb_field(r, "startDate", get_pb_field(r, "start_date")),
                        "endDate": get_pb_field(r, "endDate", get_pb_field(r, "end_date")),
                        "completed": get_pb_field(r, "completed"),
                        "cover": get_pb_field(r, "cover"),
                        "description": get_pb_field(r, "description"),
                        "imageUrl": get_pb_field(r, "imageUrl", get_pb_field(r, "image_url")),
                        "currentPage": int(get_pb_field(r, "currentPage", get_pb_field(r, "current_page", 0)) or 0),
                        "totalPages": int(get_pb_field(r, "totalPages", get_pb_field(r, "total_pages", 0)) or 0),
                        "rating": normalize_rating(get_pb_field(r, "rating", 0.0)),
                    })
                return result
            except Exception as e:
                sentry_sdk.capture_exception(e)
                return []

        return await run_in_executor(_fetch)

    async def update_book_in_pocketbase(
        self,
        user_id: str,
        book_query: str,
        update_data: dict,
        cover_file: tuple[str, bytes] | None = None,
    ) -> dict:
        def _update():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, str(user_id))
            if not pb_user_id:
                raise Exception(UNLINKED_ACCOUNT_MESSAGE)

            clean_target = str(book_query).strip()
            if not clean_target:
                raise ValueError("Book query is required.")

            # 1. Try exact ID lookup
            matched = None
            try:
                rec = pb.collection("shisho_books").get_one(clean_target)
                rec_owner = get_pb_field(rec, "owner")
                if rec_owner == pb_user_id:
                    matched = rec
            except Exception:
                matched = None

            # 2. If not found by ID, search by owner and fuzzy filter
            if not matched:
                clean_isbn = clean_target.replace("-", "").replace(" ", "").strip()
                safe_query = clean_target.replace("'", "\\'")
                filter_str = f"owner = '{pb_user_id}' && (title ~ '{safe_query}' || author ~ '{safe_query}' || isbn ~ '{clean_isbn}')"
                records = pb.collection("shisho_books").get_full_list(query_params={"filter": filter_str})
                if not records:
                    raise ValueError(f"No book found matching '{clean_target}' on your reading list.")

                # Prefer exact title or ISBN match
                for r in records:
                    r_title = get_pb_field(r, "title")
                    r_isbn = get_pb_field(r, "isbn")
                    if r_title.lower() == clean_target.lower() or (clean_isbn and r_isbn == clean_isbn):
                        matched = r
                        break
                if not matched:
                    matched = records[0]

            # Build fields to update
            payload = {}
            if "title" in update_data and update_data["title"] is not None:
                payload["title"] = str(update_data["title"]).strip()

            if "author" in update_data and update_data["author"] is not None:
                payload["author"] = str(update_data["author"]).strip()

            if "status" in update_data and update_data["status"] is not None:
                status_val = str(update_data["status"]).strip().lower()
                valid_statuses = ["planned", "reading", "read", "dropped"]
                if status_val not in valid_statuses:
                    raise ValueError(f"Invalid status '{status_val}'. Must be one of: {', '.join(valid_statuses)}")
                payload["status"] = status_val

            if "startDate" in update_data and update_data["startDate"] is not None:
                payload["startDate"] = str(update_data["startDate"]).strip()
            elif "start_date" in update_data and update_data["start_date"] is not None:
                payload["startDate"] = str(update_data["start_date"]).strip()

            if "endDate" in update_data and update_data["endDate"] is not None:
                payload["endDate"] = str(update_data["endDate"]).strip()
            elif "end_date" in update_data and update_data["end_date"] is not None:
                payload["endDate"] = str(update_data["end_date"]).strip()

            if "completed" in update_data and update_data["completed"] is not None:
                payload["completed"] = str(update_data["completed"]).strip()

            if "publishDate" in update_data and update_data["publishDate"] is not None:
                payload["publishDate"] = str(update_data["publishDate"]).strip()
            elif "publish_date" in update_data and update_data["publish_date"] is not None:
                payload["publishDate"] = str(update_data["publish_date"]).strip()

            if "description" in update_data and update_data["description"] is not None:
                payload["description"] = str(update_data["description"]).strip()

            if "isbn" in update_data and update_data["isbn"] is not None:
                payload["isbn"] = str(update_data["isbn"]).replace("-", "").replace(" ", "").strip()

            if "imageUrl" in update_data and update_data["imageUrl"] is not None:
                payload["imageUrl"] = str(update_data["imageUrl"]).strip()
            elif "image_url" in update_data and update_data["image_url"] is not None:
                payload["imageUrl"] = str(update_data["image_url"]).strip()

            if "currentPage" in update_data and update_data["currentPage"] is not None:
                payload["currentPage"] = max(0, int(update_data["currentPage"]))
            elif "current_page" in update_data and update_data["current_page"] is not None:
                payload["currentPage"] = max(0, int(update_data["current_page"]))

            if "totalPages" in update_data and update_data["totalPages"] is not None:
                payload["totalPages"] = max(0, int(update_data["totalPages"]))
            elif "total_pages" in update_data and update_data["total_pages"] is not None:
                payload["totalPages"] = max(0, int(update_data["total_pages"]))

            if "rating" in update_data and update_data["rating"] is not None:
                payload["rating"] = normalize_rating(update_data["rating"])

            # Auto-fill start/end dates and currentPage on status transitions
            new_status = payload.get("status")
            if new_status == "reading" and "startDate" not in payload and not get_pb_field(matched, "startDate", get_pb_field(matched, "start_date")):
                payload["startDate"] = datetime.now().strftime("%Y-%m-%d")
            elif new_status == "read":
                if "endDate" not in payload and not get_pb_field(matched, "endDate", get_pb_field(matched, "end_date")):
                    payload["endDate"] = datetime.now().strftime("%Y-%m-%d")
                eff_total = payload.get("totalPages", int(get_pb_field(matched, "totalPages", get_pb_field(matched, "total_pages", 0)) or 0))
                eff_curr = payload.get("currentPage", int(get_pb_field(matched, "currentPage", get_pb_field(matched, "current_page", 0)) or 0))
                if eff_total > 0 and eff_curr == 0 and "currentPage" not in payload:
                    payload["currentPage"] = eff_total

            # Handle cover
            files = None
            if cover_file and isinstance(cover_file, tuple) and len(cover_file) == 2:
                cover_filename, cover_data = cover_file
                if cover_filename and cover_data:
                    files = {"cover": (cover_filename, cover_data)}
            elif "cover" in update_data and isinstance(update_data["cover"], tuple):
                files = {"cover": update_data["cover"]}

            if not payload and not files:
                raise ValueError("No fields provided to update.")

            matched_id = get_pb_field(matched, "id", None)

            if files:
                final_entry = prepare_file_upload_payload(payload, files)
                updated_rec = pb.collection("shisho_books").update(matched_id, final_entry)
            else:
                updated_rec = pb.collection("shisho_books").update(matched_id, payload)

            # Return updated dictionary
            return {
                "id": matched_id,
                "title": get_pb_field(updated_rec, "title", payload.get("title", get_pb_field(matched, "title"))),
                "author": get_pb_field(updated_rec, "author", payload.get("author", get_pb_field(matched, "author"))),
                "status": get_pb_field(updated_rec, "status", payload.get("status", get_pb_field(matched, "status"))),
                "publishDate": get_pb_field(updated_rec, "publishDate", get_pb_field(updated_rec, "publish_date", payload.get("publishDate", get_pb_field(matched, "publishDate", get_pb_field(matched, "publish_date"))))),
                "isbn": get_pb_field(updated_rec, "isbn", payload.get("isbn", get_pb_field(matched, "isbn"))),
                "startDate": get_pb_field(updated_rec, "startDate", get_pb_field(updated_rec, "start_date", payload.get("startDate", get_pb_field(matched, "startDate", get_pb_field(matched, "start_date"))))),
                "endDate": get_pb_field(updated_rec, "endDate", get_pb_field(updated_rec, "end_date", payload.get("endDate", get_pb_field(matched, "endDate", get_pb_field(matched, "end_date"))))),
                "completed": get_pb_field(updated_rec, "completed", payload.get("completed", get_pb_field(matched, "completed"))),
                "cover": get_pb_field(updated_rec, "cover", get_pb_field(matched, "cover")),
                "description": get_pb_field(updated_rec, "description", payload.get("description", get_pb_field(matched, "description"))),
                "imageUrl": get_pb_field(updated_rec, "imageUrl", get_pb_field(updated_rec, "image_url", payload.get("imageUrl", get_pb_field(matched, "imageUrl")))),
                "currentPage": int(get_pb_field(updated_rec, "currentPage", get_pb_field(updated_rec, "current_page", payload.get("currentPage", get_pb_field(matched, "currentPage", 0)))) or 0),
                "totalPages": int(get_pb_field(updated_rec, "totalPages", get_pb_field(updated_rec, "total_pages", payload.get("totalPages", get_pb_field(matched, "totalPages", 0)))) or 0),
                "rating": normalize_rating(get_pb_field(updated_rec, "rating", payload.get("rating", get_pb_field(matched, "rating", 0.0)))),
            }

        return await run_in_executor(_update)

    async def delete_book_from_pocketbase(self, discord_id: str, query_or_id: str) -> str:
        def _delete():
            pb = self.get_pb_client()
            pb_user_id = get_discord_user_id(pb, discord_id)
            if not pb_user_id:
                return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

            clean_target = query_or_id.strip()
            if not clean_target:
                return "Error: Please specify a book title, ISBN, or ID to delete."

            # 1. Try exact ID
            try:
                record = pb.collection("shisho_books").get_one(clean_target)
                record_owner = get_pb_field(record, "owner", "")
                if record_owner == pb_user_id:
                    title = get_pb_field(record, "title", "") or "Unknown Title"
                    author = get_pb_field(record, "author", "")
                    pb.collection("shisho_books").delete(record.id)
                    author_str = f" by {author}" if author else ""
                    return f"Successfully removed **{title}**{author_str} from your reading list."
            except Exception:
                pass

            # 2. Search books owned by user
            clean_isbn = clean_target.replace("-", "").replace(" ", "").strip()
            safe_query = clean_target.replace("'", "\\'")
            filter_str = f"owner = '{pb_user_id}' && (title ~ '{safe_query}' || author ~ '{safe_query}' || isbn ~ '{clean_isbn}')"
            records = pb.collection("shisho_books").get_full_list(query_params={"filter": filter_str})
            if not records:
                return f"No book found matching '{clean_target}' on your reading list."

            # Prefer exact title or ISBN match
            matched = None
            for r in records:
                r_title = get_pb_field(r, "title", "")
                r_isbn = get_pb_field(r, "isbn", "")
                if r_title.lower() == clean_target.lower() or (clean_isbn and r_isbn == clean_isbn):
                    matched = r
                    break
            if not matched:
                matched = records[0]

            title = get_pb_field(matched, "title", "") or "Unknown Title"
            author = get_pb_field(matched, "author", "")
            pb.collection("shisho_books").delete(matched.id)
            author_str = f" by {author}" if author else ""
            return f"Successfully removed **{title}**{author_str} from your reading list."

        try:
            return await run_in_executor(_delete)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to delete book: {e}"

    async def book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            books = await self.fetch_reading_list(str(interaction.user.id))
            if not books:
                return []
            choices = []
            clean_cur = current.lower().strip()
            for b in books:
                title = b.get("title", "Unknown Title")
                author = b.get("author", "")
                isbn = b.get("isbn", "")
                display = f"{title} by {author}" if author else title
                if clean_cur and clean_cur not in display.lower() and clean_cur not in isbn.lower():
                    continue
                name_preview = display[:100]
                book_id = b.get("id") or title
                choices.append(app_commands.Choice(name=name_preview, value=book_id))
            return choices[:25]
        except Exception:
            return []

    @app_commands.command(name="editbook", description="Edits an existing book on your reading list.")
    @app_commands.describe(
        book="The book to edit (select from list or type title/ISBN/ID)",
        status="New status of the book",
        start_date="Start reading date (YYYY-MM-DD)",
        end_date="Finished reading date (YYYY-MM-DD)",
        completed="Completion details or notes",
        description="Book synopsis or notes",
        publish_date="Publish date or year",
        isbn="ISBN of the book",
        cover_image="Optional cover image to upload",
        current_page="Current page number (>= 0)",
        total_pages="Total number of pages (>= 0)",
        rating="Rating from 0.5 to 5.0 stars (0 to clear)"
    )
    @app_commands.choices(status=[
        app_commands.Choice(name="Planned", value="planned"),
        app_commands.Choice(name="Reading", value="reading"),
        app_commands.Choice(name="Read", value="read"),
        app_commands.Choice(name="Dropped", value="dropped"),
    ], rating=EDIT_RATING_CHOICES)
    async def edit_book(
        self,
        interaction: discord.Interaction,
        book: str,
        status: app_commands.Choice[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        completed: str | None = None,
        description: str | None = None,
        publish_date: str | None = None,
        isbn: str | None = None,
        cover_image: discord.Attachment | None = None,
        current_page: int | None = None,
        total_pages: int | None = None,
        rating: app_commands.Choice[float] | None = None,
    ):
        await interaction.response.defer(ephemeral=True)

        update_data = {}
        if status is not None:
            update_data["status"] = status.value
        if start_date is not None:
            update_data["startDate"] = start_date
        if end_date is not None:
            update_data["endDate"] = end_date
        if completed is not None:
            update_data["completed"] = completed
        if description is not None:
            update_data["description"] = description
        if publish_date is not None:
            update_data["publishDate"] = publish_date
        if isbn is not None:
            update_data["isbn"] = isbn
        if current_page is not None:
            update_data["currentPage"] = current_page
        if total_pages is not None:
            update_data["totalPages"] = total_pages
        if rating is not None:
            update_data["rating"] = float(rating.value)

        cover_file = None
        if cover_image:
            cover_filename = cover_image.filename
            cover_data = await cover_image.read()
            cover_file = (cover_filename, cover_data)

        if not update_data and not cover_file:
            await interaction.followup.send("Please specify at least one field to update.")
            return

        try:
            updated_record = await self.update_book_in_pocketbase(
                user_id=str(interaction.user.id),
                book_query=book,
                update_data=update_data,
                cover_file=cover_file,
            )
            title = updated_record.get("title", "book")
            details = [f"Status: {updated_record.get('status', 'unknown')}"]
            eff_curr = updated_record.get("currentPage", 0)
            eff_total = updated_record.get("totalPages", 0)
            if eff_total > 0:
                pct = round((eff_curr / eff_total) * 100)
                details.append(f"Progress: {eff_curr}/{eff_total} pages ({pct}%)")
            elif eff_curr > 0:
                details.append(f"Page: {eff_curr}")
            eff_rating = normalize_rating(updated_record.get("rating", 0.0))
            if eff_rating > 0:
                details.append(f"Rating: {format_rating(eff_rating)}")
            await interaction.followup.send(f"Successfully updated **{title}**! ({' | '.join(details)})")
        except Exception as e:
            sentry_sdk.capture_exception(e)
            await interaction.followup.send(f"Failed to update book: {e}")

    @edit_book.autocomplete("book")
    async def edit_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_autocomplete(interaction, current)

    @app_commands.command(name="deletebook", description="Removes a book from your reading list.")
    @app_commands.describe(book="The book to remove (select from list or type title/ISBN/ID)")
    async def delete_book_cmd(self, interaction: discord.Interaction, book: str):
        await interaction.response.defer(ephemeral=True)
        res = await self.delete_book_from_pocketbase(str(interaction.user.id), book)
        await interaction.followup.send(res)

    @delete_book_cmd.autocomplete("book")
    async def delete_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_autocomplete(interaction, current)

async def setup(bot):
    await bot.add_cog(ReadingList(bot))
