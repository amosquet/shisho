import asyncio
import io

import discord
from discord import app_commands
from discord.ext import commands
import sentry_sdk
import httpx

import mimetypes
import json
import re
from google.genai import types

from utils.db import (
    get_pb_client,
    get_pb_field,
    get_pb_url,
    get_discord_user_id,
    get_user_book_titles_map,
    prepare_file_upload_payload,
    resolve_user_book_id,
    run_in_executor,
    user_book_autocomplete_choices,
)
from utils.discord_helpers import UNLINKED_ACCOUNT_MESSAGE
from utils.gemini_files import stage_or_inline_part
from utils.llm import get_gemini_client, get_gemini_model, generate_content_with_retry

STOP_WORDS = {
    "the", "a", "an", "my", "our", "your", "note", "notes", "memo", "memos",
    "in", "on", "at", "for", "with", "of", "about", "to", "and", "is", "doc", "document"
}


def clean_note_query(query: str) -> str:
    """Strips conversational fluff (e.g., 'my purdue hackers finance note' -> 'purdue hackers finance')."""
    if not query:
        return ""
    q = query.strip()
    cleaned = re.sub(r"^(?:my|the|a|an|our|your)\s+", "", q, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+(?:note|notes|memo|memos|doc|document)$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = cleaned.strip("\"' ")
    return cleaned if cleaned else q


def score_note_match(query: str, title: str, text: str, editor: str) -> float:
    """Scores how well a note matches a search query using substring and token overlap."""
    if not query:
        return 1.0
    q_raw = query.strip().lower()
    t = (title or "").strip().lower()
    b = f"{text or ''} {editor or ''}".strip().lower()

    if not t and not b:
        return 0.0

    if q_raw == t:
        return 100.0
    if q_raw in t:
        return 60.0
    if q_raw in b:
        return 40.0

    q_clean = clean_note_query(query).strip().lower()
    if q_clean and q_clean != q_raw:
        if q_clean == t:
            return 90.0
        if q_clean in t:
            return 55.0
        if q_clean in b:
            return 35.0

    # Token-based match
    tokens = [w for w in re.findall(r"\w+", q_raw) if len(w) > 1 and w not in STOP_WORDS]
    if not tokens:
        tokens = [w for w in re.findall(r"\w+", q_raw) if len(w) > 0]
    if not tokens:
        return 0.0

    matched_title = sum(1 for tok in tokens if tok in t)
    matched_body = sum(1 for tok in tokens if tok in b)
    matched_any = sum(1 for tok in tokens if tok in t or tok in b)

    if matched_any == len(tokens):
        # All search tokens matched somewhere
        return 20.0 + (matched_title * 6.0) + (matched_body * 2.0)
    elif matched_any >= max(1, len(tokens) * 0.6):
        # Majority of search tokens matched
        return 10.0 + (matched_title * 4.0) + (matched_body * 1.5)

    return 0.0


def find_single_note_record(pb, pb_user_id: str, target: str, archived_filter: bool | None = None):
    """Finds a single note record by exact ID, exact substring, cleaned query, or token scoring."""
    clean_target = (target or "").strip()
    if not clean_target:
        return None

    # Try finding by exact ID first
    try:
        record = pb.collection("notes").get_one(clean_target)
        record_owner = get_pb_field(record, "owner", "")
        if record_owner == pb_user_id:
            if archived_filter is None:
                return record
            is_arch = bool(get_pb_field(record, "archived", False))
            if is_arch == archived_filter:
                return record
    except Exception:
        pass

    base_filter_parts = [f"owner = '{pb_user_id}'"]
    if archived_filter is True:
        base_filter_parts.append("archived = true")
    elif archived_filter is False:
        base_filter_parts.append("(archived = false || archived = null)")

    safe_query = clean_target.replace("'", "\\'")
    filter_str = " && ".join(base_filter_parts + [f"(title ~ '{safe_query}' || text ~ '{safe_query}' || editor ~ '{safe_query}')"])
    records = pb.collection("notes").get_full_list(query_params={"filter": filter_str})

    if not records:
        cleaned = clean_note_query(clean_target)
        if cleaned and cleaned.lower() != clean_target.lower():
            safe_cleaned = cleaned.replace("'", "\\'")
            filter_str = " && ".join(base_filter_parts + [f"(title ~ '{safe_cleaned}' || text ~ '{safe_cleaned}' || editor ~ '{safe_cleaned}')"])
            records = pb.collection("notes").get_full_list(query_params={"filter": filter_str})

    if not records:
        filter_str = " && ".join(base_filter_parts)
        records = pb.collection("notes").get_full_list(query_params={"filter": filter_str})
        if not records:
            return None

    scored_records = []
    for r in records:
        r_title = get_pb_field(r, "title", "")
        r_text = get_pb_field(r, "text", "")
        r_editor = get_pb_field(r, "editor", "")
        score = score_note_match(clean_target, r_title, r_text, r_editor)
        if score > 0.0:
            scored_records.append((score, r))

    if not scored_records:
        return None

    scored_records.sort(key=lambda x: x[0], reverse=True)
    return scored_records[0][1]


class Notes(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def add_note(self, user_id: str, text: str = "", title: str = "", attachments: list = None, archived: bool = False, editor: str = "", book: str | None = None) -> str:
        try:
            if not text and not editor and attachments and len(attachments) > 0:
                attachment_filename, attachment_bytes = attachments[0]
                mime_type, _ = mimetypes.guess_type(attachment_filename)
                
                # Check for Discord's common voice message format as well, which might not be guessed correctly
                if attachment_filename.lower().endswith(('.jpg', '.jpeg')):
                    mime_type = 'image/jpeg'
                elif attachment_filename.lower().endswith('.png'):
                    mime_type = 'image/png'
                elif attachment_filename.lower().endswith('.webp'):
                    mime_type = 'image/webp'
                elif attachment_filename.lower().endswith('.gif'):
                    mime_type = 'image/gif'
                elif attachment_filename.lower().endswith(('.heic', '.heif')):
                    mime_type = 'image/heic'
                elif attachment_filename.endswith('.ogg'):
                    mime_type = 'audio/ogg'
                    
                if mime_type and (mime_type.startswith('audio/') or mime_type.startswith('image/')):
                    client = get_gemini_client()
                    if client:
                        try:
                            if mime_type.startswith('audio/'):
                                prompt = "Transcribe the audio accurately. Also generate a short, concise title for this note. Return ONLY a valid JSON object with 'title' and 'text' keys."
                            else:
                                prompt = "Analyze and extract all relevant text and key information from this image accurately for a personal note. Also generate a short, concise title for this note. Return ONLY a valid JSON object with 'title' and 'text' keys."
                            model_name = get_gemini_model()
                            part = await stage_or_inline_part(
                                client,
                                filename=attachment_filename,
                                file_bytes=attachment_bytes,
                                mime_type=mime_type,
                            )
                            response = await generate_content_with_retry(
                                client,
                                model=model_name,
                                contents=[part, prompt],
                            )
                            
                            res_text = response.text.strip()
                            if res_text.startswith("```json"):
                                res_text = res_text[7:-3].strip()
                            elif res_text.startswith("```"):
                                res_text = res_text[3:-3].strip()
                                
                            data = json.loads(res_text)
                            
                            text = data.get("text", "")
                            if not title:
                                title = data.get("title", "")
                                
                        except Exception as e:
                            sentry_sdk.capture_exception(e)
                            return "Failed to process attachment with AI. An internal error occurred."
                    else:
                        return "Gemini API key not configured for AI processing."

            def _add_to_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                entry = {
                    "owner": str(pb_user_id),
                    "text": text,
                    "title": title,
                    "editor": editor,
                    "archived": archived,
                }
                linked_book_title = ""
                if book and str(book).strip():
                    book_id, book_title = resolve_user_book_id(pb, pb_user_id, book)
                    if book_id:
                        entry["book"] = book_id
                        linked_book_title = book_title
                
                files = {"attachment": attachments} if attachments else None
                final_entry = prepare_file_upload_payload(entry, files)
                    
                pb.collection("notes").create(final_entry)
                if linked_book_title:
                    return f"Note saved successfully! [Linked to book: **{linked_book_title}**]"
                if book and str(book).strip():
                    return f"Note saved successfully! *(Note: could not find book '{book}' on your reading list to link)*"
                return "Note saved successfully!"

            res = await run_in_executor(_add_to_pb)
            return res
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return "Failed to save note. An internal error occurred."

    async def get_notes(self, user_id: str, limit: int = 10, query: str = None, archived: bool | None = False, book: str | None = None):
        try:
            def _get_from_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"
                
                books_map = get_user_book_titles_map(pb, pb_user_id)
                base_filter_parts = [f"owner = '{pb_user_id}'"]
                if archived is True:
                    base_filter_parts.append("archived = true")
                elif archived is False:
                    base_filter_parts.append("(archived = false || archived = null)")

                if book and str(book).strip():
                    filter_book_id, _ = resolve_user_book_id(pb, pb_user_id, book)
                    if not filter_book_id:
                        return []
                    base_filter_parts.append(f"book = '{filter_book_id}'")

                records = []
                # 1. Try exact query filter in PocketBase if query is provided
                if query:
                    safe_query = query.replace("'", "\\'")
                    pb_filter = " && ".join(base_filter_parts + [f"(title ~ '{safe_query}' || text ~ '{safe_query}' || editor ~ '{safe_query}')"])
                    records = pb.collection("notes").get_full_list(query_params={"sort": "-id", "filter": pb_filter})

                    # 2. If no records, try cleaned query in PocketBase
                    if not records:
                        cleaned = clean_note_query(query)
                        if cleaned and cleaned.lower() != query.lower():
                            safe_cleaned = cleaned.replace("'", "\\'")
                            pb_filter = " && ".join(base_filter_parts + [f"(title ~ '{safe_cleaned}' || text ~ '{safe_cleaned}' || editor ~ '{safe_cleaned}')"])
                            records = pb.collection("notes").get_full_list(query_params={"sort": "-id", "filter": pb_filter})

                    # 3. If still no records, fetch all matching user notes and score in-memory
                    if not records:
                        pb_filter = " && ".join(base_filter_parts)
                        records = pb.collection("notes").get_full_list(query_params={"sort": "-id", "filter": pb_filter})
                else:
                    pb_filter = " && ".join(base_filter_parts)
                    records = pb.collection("notes").get_full_list(query_params={"sort": "-id", "filter": pb_filter})
                
                base_url = get_pb_url()
                scored_results = []
                for record in records:
                    record_owner = get_pb_field(record, "owner", "")
                    if record_owner == pb_user_id:
                        title = get_pb_field(record, "title", "")
                        text = get_pb_field(record, "text", "")
                        editor = get_pb_field(record, "editor", "")
                        is_archived = bool(get_pb_field(record, "archived", False))
                        book_id = get_pb_field(record, "book", "") or ""

                        if archived is not None and is_archived != archived:
                            continue

                        score = 1.0
                        if query:
                            score = score_note_match(query, title, text, editor)
                            if score <= 0.0:
                                continue

                        created_val = get_pb_field(record, "created", "")
                        updated_val = get_pb_field(record, "updated", "")
                            
                        note = {
                            "id": record.id,
                            "title": title,
                            "text": text,
                            "editor": editor,
                            "archived": is_archived,
                            "book": book_id,
                            "book_title": books_map.get(book_id, "") if book_id else "",
                            "created": created_val,
                            "updated": updated_val,
                            "attachment_filenames": [],
                            "attachment_urls": [],
                            "file_token": "",
                            "_score": score,
                        }
                        
                        attachment = get_pb_field(record, "attachment", "")
                        if attachment:
                            if isinstance(attachment, list):
                                note["attachment_urls"] = [f"{base_url}/api/files/{record.collection_id}/{record.id}/{att}" for att in attachment]
                                note["attachment_filenames"] = attachment
                            else:
                                note["attachment_urls"] = [f"{base_url}/api/files/{record.collection_id}/{record.id}/{attachment}"]
                                note["attachment_filenames"] = [attachment]
                            note["file_token"] = pb.auth_store.token
                            
                        scored_results.append(note)
                
                def sort_key(n):
                    score = n.get("_score", 1.0)
                    updated = n.get("updated", "")
                    created = n.get("created", "")
                    has_updates = 1 if updated and updated != created else 0
                    return (score, has_updates, updated)
                
                scored_results.sort(key=sort_key, reverse=True)
                for n in scored_results:
                    n.pop("_score", None)
                return scored_results[:limit]

            notes = await run_in_executor(_get_from_pb)
            return notes
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return str(e)

    async def archive_note(self, user_id: str, note_id_or_query: str) -> str:
        try:
            def _archive_in_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                clean_target = (note_id_or_query or "").strip()
                if not clean_target:
                    return "Error: Please specify a note title, ID, or keyword to archive."

                matched_record = find_single_note_record(pb, pb_user_id, clean_target, archived_filter=False)
                if not matched_record:
                    # Fallback to any note owned by user
                    matched_record = find_single_note_record(pb, pb_user_id, clean_target)
                if not matched_record:
                    return f"No notes found matching '{clean_target}'."

                title = get_pb_field(matched_record, "title", "") or "Untitled Note"
                pb.collection("notes").update(matched_record.id, {"archived": True})
                return f"Successfully archived note: **{title}**"

            return await run_in_executor(_archive_in_pb)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to archive note: {e}"

    async def unarchive_note(self, user_id: str, note_id_or_query: str) -> str:
        try:
            def _unarchive_in_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                clean_target = (note_id_or_query or "").strip()
                if not clean_target:
                    return "Error: Please specify a note title, ID, or keyword to unarchive."

                matched_record = find_single_note_record(pb, pb_user_id, clean_target, archived_filter=True)
                if not matched_record:
                    matched_record = find_single_note_record(pb, pb_user_id, clean_target)
                if not matched_record:
                    return f"No notes found matching '{clean_target}'."

                title = get_pb_field(matched_record, "title", "") or "Untitled Note"
                pb.collection("notes").update(matched_record.id, {"archived": False})
                return f"Successfully unarchived note: **{title}**"

            return await run_in_executor(_unarchive_in_pb)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to unarchive note: {e}"

    async def update_note(
        self,
        user_id: str,
        note_id_or_query: str,
        title: str | None = None,
        text: str | None = None,
        editor: str | None = None,
        archived: bool | None = None,
        attachments: list = None,
        book: str | None = None,
    ) -> str:
        try:
            def _update_in_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                clean_target = (note_id_or_query or "").strip()
                if not clean_target:
                    return "Error: Please specify a note title, ID, or keyword to update."

                matched_record = find_single_note_record(pb, pb_user_id, clean_target)
                if not matched_record:
                    return f"No notes found matching '{clean_target}'."

                update_data = {}
                if title is not None:
                    update_data["title"] = title
                if text is not None:
                    update_data["text"] = text
                if editor is not None:
                    update_data["editor"] = editor
                if archived is not None:
                    update_data["archived"] = archived
                if book is not None:
                    clean_book = str(book).strip()
                    if clean_book.lower() in ("none", "clear", "unlink", "null", ""):
                        update_data["book"] = ""
                    else:
                        book_id, _ = resolve_user_book_id(pb, pb_user_id, clean_book)
                        if not book_id:
                            return f"Error: Could not find a book matching '{clean_book}' on your reading list."
                        update_data["book"] = book_id

                if not update_data and not attachments:
                    return "Error: No update fields provided."

                files = {"attachment": attachments} if attachments else None
                final_entry = prepare_file_upload_payload(update_data, files)

                pb.collection("notes").update(matched_record.id, final_entry)
                note_title = title or get_pb_field(matched_record, "title", "") or "Untitled Note"
                return f"Successfully updated note: **{note_title}**"

            return await run_in_executor(_update_in_pb)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to update note: {e}"

    async def delete_archived_notes(self, user_id: str) -> str:
        try:
            def _delete_archived_from_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                records = pb.collection("notes").get_full_list(
                    query_params={"filter": f"owner = '{pb_user_id}' && archived = true"}
                )
                if not records:
                    return "No archived notes found to delete."

                deleted_count = 0
                for r in records:
                    record_owner = get_pb_field(r, "owner", "")
                    if record_owner == pb_user_id:
                        pb.collection("notes").delete(r.id)
                        deleted_count += 1

                if deleted_count == 0:
                    return "No archived notes found to delete."
                return f"Successfully deleted {deleted_count} archived note{'s' if deleted_count != 1 else ''}."

            return await run_in_executor(_delete_archived_from_pb)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to delete archived notes: {e}"

    async def delete_note(self, user_id: str, note_id_or_query: str) -> str:
        clean_target = (note_id_or_query or "").strip().lower()
        if clean_target in ["all archived", "archived", "all_archived", "all archived notes"]:
            return await self.delete_archived_notes(user_id)

        try:
            def _delete_from_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                target = (note_id_or_query or "").strip()
                if not target:
                    return "Error: Please specify a note title, ID, or keyword to delete."

                matched_record = find_single_note_record(pb, pb_user_id, target)
                if not matched_record:
                    return f"No notes found matching '{target}'."

                title = get_pb_field(matched_record, "title", "") or "Untitled Note"
                pb.collection("notes").delete(matched_record.id)
                return f"Successfully deleted note: **{title}**"

            return await run_in_executor(_delete_from_pb)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to delete note: {e}"

    async def note_autocomplete(
        self, interaction: discord.Interaction, current: str, archived: bool | None = None
    ) -> list[app_commands.Choice[str]]:
        try:
            notes = await self.get_notes(str(interaction.user.id), limit=25, query=current if current else None, archived=archived)
            if isinstance(notes, str) or not notes:
                return []
            choices = []
            for n in notes:
                title = n.get("title") or " ".join((n.get("text") or n.get("editor") or "").split()[:5]) or "Untitled Note"
                if n.get("archived"):
                    title += " [Archived]"
                name_preview = title[:100]
                choices.append(app_commands.Choice(name=name_preview, value=n.get("id", name_preview)))
            return choices[:25]
        except Exception:
            return []

    async def book_link_autocomplete(
        self, interaction: discord.Interaction, current: str, include_unlink: bool = False
    ) -> list[app_commands.Choice[str]]:
        pairs = await run_in_executor(
            user_book_autocomplete_choices,
            str(interaction.user.id),
            current,
            include_unlink,
        )
        return [app_commands.Choice(name=label, value=val) for label, val in pairs]

    @app_commands.command(name="note", description="Add a personal note.")
    @app_commands.describe(
        text="The content of your note",
        title="Optional title for the note",
        archived="Whether to save the note directly as archived",
        book="Optional book from your reading list to link this note to",
        attachment="Optional file attachment",
        attachment2="Optional second file attachment",
        attachment3="Optional third file attachment",
        attachment4="Optional fourth file attachment",
        attachment5="Optional fifth file attachment"
    )
    async def slash_note(self, interaction: discord.Interaction, text: str = "", title: str = "", archived: bool = False, book: str = None, attachment: discord.Attachment = None, attachment2: discord.Attachment = None, attachment3: discord.Attachment = None, attachment4: discord.Attachment = None, attachment5: discord.Attachment = None):
        await interaction.response.defer(ephemeral=True)
        
        atts = []
        for att in [attachment, attachment2, attachment3, attachment4, attachment5]:
            if att:
                atts.append((att.filename, await att.read()))

        if not text and not atts:
            await interaction.followup.send("You must provide either text or an attachment.")
            return

        response = await self.add_note(str(interaction.user.id), text=text, title=title, attachments=atts, archived=archived, book=book)
        await interaction.followup.send(response)

    @slash_note.autocomplete("book")
    async def slash_note_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_link_autocomplete(interaction, current)

    @app_commands.command(name="notes", description="List your recent notes, or view a specific note by name.")
    @app_commands.describe(
        name="Optional name or keyword of a specific note to view fully",
        filter="Filter notes by status (active, archived, or all)",
        book="Optional book from your reading list to filter notes by"
    )
    @app_commands.choices(filter=[
        app_commands.Choice(name="Active (Unarchived)", value="active"),
        app_commands.Choice(name="Archived", value="archived"),
        app_commands.Choice(name="All", value="all"),
    ])
    async def slash_notes(self, interaction: discord.Interaction, name: str = None, filter: app_commands.Choice[str] = None, book: str = None):
        await interaction.response.defer(ephemeral=True)
        archived_filter = False
        if filter:
            if filter.value == "active":
                archived_filter = False
            elif filter.value == "archived":
                archived_filter = True
            elif filter.value == "all":
                archived_filter = None

        notes = await self.get_notes(str(interaction.user.id), limit=10, query=name, archived=archived_filter, book=book)
        
        if isinstance(notes, str):
            await interaction.followup.send(f"An error occurred fetching notes: {notes}")
            return
        
        if not notes:
            await interaction.followup.send(f"No notes found{' matching ' + name if name else ''}.")
            return

        if name and len(notes) == 1:
            note = notes[0]
            display_body = note["text"] or note["editor"] or ""
            title = note["title"] or " ".join(display_body.split()[:5]) + ("..." if len(display_body.split()) > 5 else "")
            if not title:
                title = "Untitled Note"
            if note.get("archived"):
                title += " *(Archived)*"
            
            msg = f"**{title}**\n"
            if note.get("book_title"):
                msg += f"📚 *Book: {note['book_title']}*\n"
            if display_body:
                msg += f"{display_body}\n"

            file_attachments = []
            if note.get("attachment_urls"):
                headers = {}
                if note.get("file_token"):
                    headers["Authorization"] = note["file_token"]
                
                try:
                    async with httpx.AsyncClient() as client:
                        for idx, att_url in enumerate(note["attachment_urls"]):
                            resp = await client.get(att_url, headers=headers)
                            if resp.status_code == 200:
                                att_name = note["attachment_filenames"][idx]
                                file_attachments.append(discord.File(io.BytesIO(resp.content), filename=att_name))
                except Exception as e:
                    print(f"Failed to download attachments: {e}")
                    sentry_sdk.capture_exception(e)

            if file_attachments:
                await interaction.followup.send(content=msg, files=file_attachments, suppress_embeds=True)
            else:
                await interaction.followup.send(content=msg, suppress_embeds=True)
        else:
            filter_label = "Archived Notes" if archived_filter is True else ("Active Notes" if archived_filter is False else "Recent Notes")
            msg = f"**Your {filter_label}:**\n\n"
            for idx, note in enumerate(reversed(notes), 1):
                title = note["title"]
                if not title:
                    body = note["text"] or note["editor"] or ""
                    words = body.split()
                    title = " ".join(words[:5]) + ("..." if len(words) > 5 else "")
                    if not title:
                        title = "Untitled Note"
                if note.get("archived") and archived_filter is None:
                    title += " *(Archived)*"
                book_tag = f" *(📚 {note['book_title']})*" if note.get("book_title") else ""
                
                msg += f"{idx}. **{title}**{book_tag}\n"
            
            await interaction.followup.send(content=msg, suppress_embeds=True)

    @slash_notes.autocomplete("book")
    async def slash_notes_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_link_autocomplete(interaction, current)

    @app_commands.command(name="archivenote", description="Archive a personal note.")
    @app_commands.describe(note="The note to archive (select from list or type title/ID)")
    async def slash_archivenote(self, interaction: discord.Interaction, note: str):
        await interaction.response.defer(ephemeral=True)
        response = await self.archive_note(str(interaction.user.id), note)
        await interaction.followup.send(response)

    @slash_archivenote.autocomplete("note")
    async def slash_archivenote_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.note_autocomplete(interaction, current, archived=False)

    @app_commands.command(name="unarchivenote", description="Unarchive / restore a personal note.")
    @app_commands.describe(note="The note to restore (select from list or type title/ID)")
    async def slash_unarchivenote(self, interaction: discord.Interaction, note: str):
        await interaction.response.defer(ephemeral=True)
        response = await self.unarchive_note(str(interaction.user.id), note)
        await interaction.followup.send(response)

    @slash_unarchivenote.autocomplete("note")
    async def slash_unarchivenote_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.note_autocomplete(interaction, current, archived=True)

    @app_commands.command(name="deletenote", description="Delete a personal note.")
    @app_commands.describe(note="The note to delete (select from list or type title/ID)")
    async def slash_deletenote(self, interaction: discord.Interaction, note: str):
        await interaction.response.defer(ephemeral=True)
        response = await self.delete_note(str(interaction.user.id), note)
        await interaction.followup.send(response)

    @slash_deletenote.autocomplete("note")
    async def slash_deletenote_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.note_autocomplete(interaction, current)

    @app_commands.command(name="deletearchivednotes", description="Delete all archived notes permanently.")
    async def slash_deletearchivednotes(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        response = await self.delete_archived_notes(str(interaction.user.id))
        await interaction.followup.send(response)

async def setup(bot):
    await bot.add_cog(Notes(bot))
