import asyncio
import os
from datetime import datetime, timezone
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
import sentry_sdk

from cogs.reminders_lib import (
    ReminderScheduler,
    build_record_dict,
    delete_all_active_reminders,
    format_pb_datetime,
    format_reminder_time,
    get_pb_field,
    list_active_reminders,
    list_reminder_records,
    parse_natural_time,
    parse_remind_at,
    resolve_reminder_record,
)
from utils.db import (
    get_discord_user_id,
    get_pb_client,
    get_pb_url,
    get_user_book_titles_map,
    resolve_user_book_id,
    run_in_executor,
    user_book_autocomplete_choices,
)
from utils.discord_helpers import UNLINKED_ACCOUNT_MESSAGE


def _parse_owner_id() -> int:
    raw = os.getenv("OWNER_ID", "0").strip()
    return int(raw) if raw.isdigit() else 0


def _call_pb_client(refresh: bool = False):
    """Indirection so ``mock.patch('cogs.reminders.get_pb_client')`` intercepts all calls."""
    if refresh:
        return get_pb_client(refresh=True)
    return get_pb_client()


def _call_pb_url(url: str | None = None) -> str:
    return get_pb_url(url)


class Reminders(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.pb_url = os.getenv("POCKETBASE_URL")
        self.pb_user = os.getenv("POCKETBASE_USER")
        self.pb_password = os.getenv("POCKETBASE_PASSWORD")
        self.owner_id = _parse_owner_id()

        allowed = os.getenv("ALLOWED_EMAILS", "")
        self.owner_email = allowed.split(",")[0].strip() if allowed else ""

        self._scheduler = ReminderScheduler(
            bot=bot,
            pb_url=self.pb_url,
            get_pb_client_fn=_call_pb_client,
            get_pb_url_fn=_call_pb_url,
            send_dm_fn=self.send_reminder_dm,
            schedule_fn=lambda rec: self._schedule_from_record(rec),
        )
        # Preserve direct attribute references used internally and by tests
        self._scheduled_tasks = self._scheduler.scheduled_tasks
        self._dispatched_ids = self._scheduler.dispatched_ids
        self._in_flight_ids = self._scheduler.in_flight_ids
        self._dispatch_lock = self._scheduler.dispatch_lock
        self._user_cache = self._scheduler.user_cache

    @property
    def _sse_task(self) -> asyncio.Task | None:
        return self._scheduler.sse_task

    @_sse_task.setter
    def _sse_task(self, value: asyncio.Task | None) -> None:
        self._scheduler.sse_task = value

    async def cog_load(self):
        if self.pb_url and self.pb_user and self.pb_password:
            self._scheduler.start()
            self.fallback_sync.start()

    def cog_unload(self):
        self.fallback_sync.cancel()
        self._scheduler.stop()

    # -------------------------------------------------------------
    # Scheduler & Realtime Facade Methods
    # -------------------------------------------------------------
    def _cancel_scheduled(self, record_id: str) -> None:
        self._scheduler.cancel_scheduled(record_id)

    def _schedule_from_record(self, record_data: dict | Any) -> None:
        self._scheduler.schedule_from_record(record_data)

    async def _reminder_timer(self, record_data: dict | Any, delay: float) -> None:
        await self._scheduler.reminder_timer(record_data, delay)

    async def _dispatch_reminder(self, record_data: dict | Any) -> None:
        await self._scheduler.dispatch_reminder(record_data)

    async def _handle_realtime_event(self, action: str, record: dict):
        await self._scheduler.handle_realtime_event(action, record)

    async def _run_sse_listener(self):
        await self._scheduler.run_sse_listener()

    async def _handle_raw_sse_message(
        self,
        event_name: str,
        data_str: str,
        event_id: str,
        session: aiohttp.ClientSession,
        base_url: str,
    ):
        await self._scheduler.handle_raw_sse_message(
            event_name, data_str, event_id, session, base_url
        )

    async def _sync_pending_reminders(self):
        await self._scheduler.sync_pending_reminders()

    @tasks.loop(seconds=30.0)
    async def fallback_sync(self):
        try:
            await self._sync_pending_reminders()
        except Exception as e:
            print(f"Error in fallback reminder sync: {e}")
            sentry_sdk.capture_exception(e)

    @fallback_sync.before_loop
    async def before_fallback_sync(self):
        await self.bot.wait_until_ready()

    # -------------------------------------------------------------
    # Reminder Management Commands & Helpers
    # -------------------------------------------------------------
    async def add_reminder(
        self,
        user_id: str,
        when: str,
        text: str,
        for_discord: bool = True,
        user_tz: str = None,
        book: str | None = None,
    ) -> str:
        parsed_time = parse_natural_time(when, user_tz)
        if not parsed_time:
            return f"Sorry, I couldn't understand the time '{when}'. Please try another format."

        if parsed_time < datetime.now(timezone.utc):
            return "That time is in the past! Please specify a future time."

        dt_str = format_pb_datetime(parsed_time)

        try:
            def add_to_pocketbase():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}", None, ""

                entry = {
                    "owner": str(pb_user_id),
                    "reminder_text": text,
                    "remind_at": dt_str,
                    "is_sent": False,
                }
                linked_book_title = ""
                if book and str(book).strip():
                    book_id, book_title = resolve_user_book_id(pb, pb_user_id, book)
                    if book_id:
                        entry["book"] = book_id
                        linked_book_title = book_title
                created_rec = pb.collection("reminders").create(entry)
                return "success", created_rec, linked_book_title

            res, created_record, linked_book_title = await run_in_executor(
                add_to_pocketbase
            )
            if res != "success":
                return res

            if created_record:
                rec_dict = build_record_dict(
                    created_record,
                    fallback_text=text,
                    fallback_time=dt_str,
                    default_is_sent=False,
                )
                rec_dict["is_sent"] = False
                self._schedule_from_record(rec_dict)

            formatted_time = format_reminder_time(parsed_time, for_discord=for_discord)
            book_suffix = (
                f" (📚 Linked to **{linked_book_title}**)" if linked_book_title else ""
            )
            return f"Got it! I will remind you: **{text}** at {formatted_time}{book_suffix}"
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"An error occurred while saving the reminder: {e}"

    async def add_reminders_batch(
        self,
        user_id: str,
        reminders: list[dict],
        user_tz: str = None,
        for_discord: bool = True,
    ) -> str:
        """Add multiple reminders in a batch, saving to PocketBase and arming in-memory timers."""
        if not reminders or not isinstance(reminders, list):
            return "Error: 'reminders' must be a non-empty list of reminder objects."

        if len(reminders) > 100:
            return "Error: Batch size exceeds limit of 100 reminders at a time."

        now_utc = datetime.now(timezone.utc)

        try:
            def batch_add_to_pocketbase():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}", [], []

                created_records = []
                skipped_items = []

                for idx, item in enumerate(reminders, 1):
                    if not isinstance(item, dict):
                        skipped_items.append(f"Item #{idx}: invalid structure")
                        continue

                    when = str(
                        item.get("when") or item.get("time") or item.get("remind_at") or ""
                    ).strip()
                    text = str(
                        item.get("text")
                        or item.get("reminder_text")
                        or item.get("message")
                        or ""
                    ).strip()

                    if not when or not text:
                        skipped_items.append(f"Item #{idx}: missing 'when' or 'text'")
                        continue

                    parsed_time = parse_natural_time(when, user_tz)
                    if not parsed_time:
                        skipped_items.append(
                            f"'{text[:25]}...': unrecognized time '{when}'"
                        )
                        continue

                    if parsed_time < now_utc:
                        skipped_items.append(
                            f"'{text[:25]}...': time is in the past ({when})"
                        )
                        continue

                    entry = {
                        "owner": str(pb_user_id),
                        "reminder_text": text,
                        "remind_at": format_pb_datetime(parsed_time),
                        "is_sent": False,
                    }
                    item_book = item.get("book")
                    if item_book and str(item_book).strip():
                        book_id, _ = resolve_user_book_id(
                            pb, pb_user_id, str(item_book)
                        )
                        if book_id:
                            entry["book"] = book_id

                    try:
                        rec = pb.collection("reminders").create(entry)
                        created_records.append((rec, parsed_time, text))
                    except Exception as ce:
                        skipped_items.append(
                            f"'{text[:25]}...': creation failed ({ce})"
                        )

                return "success", created_records, skipped_items

            res, created_records, skipped_items = await run_in_executor(
                batch_add_to_pocketbase
            )
            if res != "success":
                return res

            if not created_records:
                err_msg = "Could not schedule any reminders."
                if skipped_items:
                    err_msg += " Issues encountered:\n" + "\n".join(
                        f"- {s}" for s in skipped_items[:5]
                    )
                return err_msg

            for created_rec, parsed_time, text in created_records:
                rec_dict = build_record_dict(
                    created_rec,
                    fallback_text=text,
                    fallback_time=format_pb_datetime(parsed_time),
                    default_is_sent=False,
                )
                rec_dict["is_sent"] = False
                self._schedule_from_record(rec_dict)

            success_count = len(created_records)
            lines = [
                f"✅ Successfully scheduled **{success_count}** reminder{'s' if success_count != 1 else ''} in PocketBase:"
            ]

            created_records.sort(key=lambda x: x[1])

            for _, pt, txt in created_records[:3]:
                lines.append(
                    f"- **{txt}** at {format_reminder_time(pt, for_discord=for_discord)}"
                )

            if len(created_records) > 4:
                lines.append(
                    f"- *... and {len(created_records) - 4} intermediate scheduled reminders ...*"
                )

            if len(created_records) >= 4:
                _, last_pt, last_txt = created_records[-1]
                lines.append(
                    f"- **{last_txt}** at {format_reminder_time(last_pt, for_discord=for_discord)}"
                )

            if skipped_items:
                lines.append(
                    f"\n⚠️ *Skipped {len(skipped_items)} item(s) due to invalid time or past date.*"
                )

            return "\n".join(lines)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"An error occurred while saving batch reminders: {e}"

    async def get_reminders_text(
        self,
        user_id: str,
        for_discord: bool = True,
        status: str = "active",
        limit: int | None = None,
        book: str | None = None,
    ) -> str:
        try:
            def get_from_pocketbase():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return None, {}

                books_map = get_user_book_titles_map(pb, pb_user_id)
                records = list_reminder_records(
                    pb,
                    pb_user_id,
                    status=status,
                    limit=limit,
                    book=book,
                    resolve_book_fn=resolve_user_book_id,
                )
                return records, books_map

            records, books_map = await run_in_executor(get_from_pocketbase)

            if records is None:
                return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

            status_norm = (status or "active").strip().lower()
            if not records:
                if status_norm == "sent":
                    return "You have no past/sent reminders."
                elif status_norm in ("all", "both", "any"):
                    return "You have no reminders."
                return "You have no active reminders."

            if status_norm == "sent":
                title_label = "Your Past/Sent Reminders"
            elif status_norm in ("all", "both", "any"):
                title_label = "Your Reminders (All)"
            else:
                title_label = "Your Active Reminders"

            response = f"**{title_label}:**\n"
            for idx, record in enumerate(records, 1):
                r_text = get_pb_field(record, "reminder_text", "Unknown")
                r_time = get_pb_field(record, "remind_at", "Unknown time")
                r_sent = get_pb_field(record, "is_sent", False)
                r_book_id = get_pb_field(record, "book", "") or ""
                book_title = books_map.get(r_book_id, "") if r_book_id else ""
                book_tag = f" [📚 {book_title}]" if book_title else ""
                sent_tag = " [Sent]" if r_sent else ""

                try:
                    parsed_dt = parse_remind_at(r_time)
                    time_display = format_reminder_time(
                        parsed_dt, for_discord=for_discord, fallback=str(r_time)
                    )
                except Exception:
                    time_display = f"`{r_time}`"

                response += (
                    f"{idx}. **{r_text}**{sent_tag}{book_tag} (at {time_display})\n"
                )

            return response
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return "An error occurred while fetching your reminders. Ensure the 'reminders' collection exists in PocketBase with 'owner', 'reminder_text', 'remind_at', and 'is_sent' fields."

    async def update_reminder(
        self,
        user_id: str,
        reminder_id_or_query: str,
        when: str | None = None,
        text: str | None = None,
        user_tz: str | None = None,
        is_sent: bool | None = None,
        book: str | None = None,
    ) -> str:
        try:
            clean_target = (reminder_id_or_query or "").strip()
            if not clean_target:
                return "Error: Please specify a reminder ID, text keyword, or index number to update."

            parsed_time = None
            if when:
                parsed_time = parse_natural_time(when, user_tz)
                if not parsed_time:
                    return f"Sorry, I couldn't understand the time '{when}'. Please try another format."
                if parsed_time < datetime.now(timezone.utc) and (
                    is_sent is None or not is_sent
                ):
                    return "That time is in the past! Please specify a future time."

            def _update_in_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}", None

                matched_record, _ = resolve_reminder_record(
                    pb, pb_user_id, clean_target, include_sent=True
                )
                if not matched_record:
                    return f"No reminder found matching '{clean_target}'.", None

                update_data: dict[str, Any] = {}
                if text is not None and text.strip():
                    update_data["reminder_text"] = text.strip()
                if parsed_time is not None:
                    update_data["remind_at"] = format_pb_datetime(parsed_time)
                    if is_sent is None and parsed_time >= datetime.now(timezone.utc):
                        update_data["is_sent"] = False
                if is_sent is not None:
                    update_data["is_sent"] = is_sent
                if book is not None:
                    clean_book = str(book).strip()
                    if clean_book.lower() in ("none", "clear", "unlink", "null", ""):
                        update_data["book"] = ""
                    else:
                        book_id, _ = resolve_user_book_id(pb, pb_user_id, clean_book)
                        if not book_id:
                            return (
                                f"Error: Could not find a book matching '{clean_book}' on your reading list.",
                                None,
                            )
                        update_data["book"] = book_id

                if not update_data:
                    return "Error: No update fields provided.", None

                matched_id = get_pb_field(matched_record, "id", "")
                updated_rec = pb.collection("reminders").update(
                    matched_id, update_data
                )
                return "success", updated_rec

            status, updated_record = await run_in_executor(_update_in_pb)
            if status != "success":
                return status

            rec_id = get_pb_field(updated_record, "id", "") or clean_target
            rec_owner = get_pb_field(updated_record, "owner", "")
            rec_text = (
                text
                if (text is not None and text.strip())
                else get_pb_field(updated_record, "reminder_text", "")
            )
            rec_time = (
                format_pb_datetime(parsed_time) if parsed_time is not None else None
            ) or get_pb_field(updated_record, "remind_at", "")
            rec_sent = (
                is_sent
                if is_sent is not None
                else get_pb_field(updated_record, "is_sent", False)
            )

            rec_dict = {
                "id": rec_id,
                "owner": rec_owner,
                "reminder_text": rec_text,
                "remind_at": rec_time,
                "is_sent": rec_sent,
            }
            if rec_dict["is_sent"]:
                self._scheduler.mark_dispatched(rec_dict["id"])
                self._cancel_scheduled(rec_dict["id"])
            else:
                self._scheduler.unmark_dispatched(rec_dict["id"])
                self._schedule_from_record(rec_dict)

            final_text = rec_dict["reminder_text"] or "Reminder"
            final_time = rec_dict["remind_at"]
            time_display = format_reminder_time(
                parse_remind_at(final_time),
                for_discord=True,
                fallback=str(final_time),
            )
            return f"Successfully updated reminder: **{final_text}** (at {time_display})"
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to update reminder: {e}"

    async def book_link_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
        include_unlink: bool = False,
    ) -> list[app_commands.Choice[str]]:
        pairs = await run_in_executor(
            user_book_autocomplete_choices,
            str(interaction.user.id),
            current,
            include_unlink,
        )
        return [app_commands.Choice(name=label, value=val) for label, val in pairs]

    @app_commands.command(name="remind", description="Set a reminder.")
    @app_commands.describe(
        when="When to remind you (e.g. 'in 5 minutes', 'tomorrow at 3pm')",
        text="What to remind you about",
        timezone="Optional timezone (defaults to Eastern Time. e.g. 'jp', 'fr', 'Asia/Tokyo')",
        book="Optional book from your reading list to link this reminder to",
    )
    async def set_reminder(
        self,
        interaction: discord.Interaction,
        when: str,
        text: str,
        timezone: str = None,
        book: str = None,
    ):
        await interaction.response.defer(ephemeral=True)
        response = await self.add_reminder(
            str(interaction.user.id), when, text, user_tz=timezone, book=book
        )
        await interaction.followup.send(response)

    @set_reminder.autocomplete("book")
    async def set_reminder_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_link_autocomplete(interaction, current)

    @app_commands.command(
        name="reminders", description="List your reminders (active, sent, or all)."
    )
    @app_commands.describe(
        filter="Filter reminders by status (active, sent, or all)",
        book="Optional book from your reading list to filter reminders by",
    )
    @app_commands.choices(
        filter=[
            app_commands.Choice(name="Active (Upcoming)", value="active"),
            app_commands.Choice(name="Sent (Past)", value="sent"),
            app_commands.Choice(name="All Reminders", value="all"),
        ]
    )
    async def list_reminders(
        self,
        interaction: discord.Interaction,
        filter: app_commands.Choice[str] = None,
        book: str = None,
    ):
        await interaction.response.defer(ephemeral=True)
        status_val = filter.value if filter else "active"
        response = await self.get_reminders_text(
            str(interaction.user.id), for_discord=True, status=status_val, book=book
        )
        await interaction.followup.send(response)

    @list_reminders.autocomplete("book")
    async def list_reminders_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_link_autocomplete(interaction, current)

    @app_commands.command(
        name="editreminder", description="Edit or reschedule an existing reminder."
    )
    @app_commands.describe(
        reminder="The reminder to edit (select from list, type #index, text keyword, or ID)",
        when="New time to remind you (e.g. 'in 10 minutes', 'tomorrow at 4pm')",
        text="New reminder message",
        timezone="Optional timezone (defaults to Eastern Time. e.g. 'jp', 'fr', 'Asia/Tokyo')",
        book="Optional book to link this reminder to (choose None / Unlink to clear)",
    )
    async def slash_edit_reminder(
        self,
        interaction: discord.Interaction,
        reminder: str,
        when: str = None,
        text: str = None,
        timezone: str = None,
        book: str = None,
    ):
        await interaction.response.defer(ephemeral=True)
        response = await self.update_reminder(
            str(interaction.user.id),
            reminder_id_or_query=reminder,
            when=when,
            text=text,
            user_tz=timezone,
            book=book,
        )
        await interaction.followup.send(response)

    @slash_edit_reminder.autocomplete("reminder")
    async def slash_edit_reminder_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.reminder_autocomplete(interaction, current)

    @slash_edit_reminder.autocomplete("book")
    async def slash_edit_reminder_book_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.book_link_autocomplete(
            interaction, current, include_unlink=True
        )

    async def delete_reminder(self, user_id: str, reminder_id_or_query: str) -> str:
        try:
            def _delete_from_pb():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, user_id)
                if not pb_user_id:
                    return f"Error: {UNLINKED_ACCOUNT_MESSAGE}"

                clean_target = reminder_id_or_query.strip()
                if not clean_target:
                    return "Error: Please specify a reminder ID, text keyword, index number, or 'all'."

                if clean_target.lower() == "all":
                    deleted_ids = delete_all_active_reminders(pb, pb_user_id)
                    if not deleted_ids:
                        return "You have no active reminders to delete."
                    for rid in deleted_ids:
                        self._cancel_scheduled(rid)
                        self._scheduler.unmark_dispatched(rid)
                    return f"Successfully deleted all ({len(deleted_ids)}) active reminder(s)."

                matched, matched_idx = resolve_reminder_record(
                    pb, pb_user_id, clean_target, include_sent=False
                )
                if not matched:
                    return f"No active reminder found matching '{clean_target}'."

                rec_id = str(get_pb_field(matched, "id", "") or "")
                text = get_pb_field(matched, "reminder_text", "Reminder")
                pb.collection("reminders").delete(rec_id)
                self._cancel_scheduled(rec_id)
                self._scheduler.unmark_dispatched(rec_id)
                if matched_idx is not None:
                    return f"Successfully deleted reminder #{matched_idx}: **{text}**"
                return f"Successfully deleted reminder: **{text}**"

            return await run_in_executor(_delete_from_pb)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            return f"Failed to delete reminder: {e}"

    async def reminder_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            def _fetch_active():
                pb = get_pb_client()
                pb_user_id = get_discord_user_id(pb, str(interaction.user.id))
                if not pb_user_id:
                    return []
                return list_active_reminders(pb, pb_user_id)

            records = await run_in_executor(_fetch_active)
            if not records:
                return []

            choices = []
            if not current or "all".startswith(current.lower()):
                choices.append(
                    app_commands.Choice(
                        name="[Delete All Active Reminders]", value="all"
                    )
                )

            clean_cur = current.lower().strip()
            for idx, r in enumerate(records, 1):
                text = str(get_pb_field(r, "reminder_text", "Reminder") or "Reminder")
                if (
                    clean_cur
                    and clean_cur != "all"
                    and clean_cur not in text.lower()
                    and str(idx) != clean_cur
                ):
                    continue
                rec_id = str(get_pb_field(r, "id", "") or "")
                choices.append(
                    app_commands.Choice(name=f"#{idx}: {text}"[:100], value=rec_id)
                )
            return choices[:25]
        except Exception:
            return []

    @app_commands.command(
        name="deletereminder",
        description="Delete or cancel an active reminder.",
    )
    @app_commands.describe(
        reminder="The reminder to delete (select from list, type #index, text keyword, or 'all')"
    )
    async def slash_delete_reminder(
        self, interaction: discord.Interaction, reminder: str
    ):
        await interaction.response.defer(ephemeral=True)
        response = await self.delete_reminder(str(interaction.user.id), reminder)
        await interaction.followup.send(response)

    @slash_delete_reminder.autocomplete("reminder")
    async def slash_delete_reminder_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self.reminder_autocomplete(interaction, current)

    async def send_reminder_dm(self, user_id: int, text: str, record_id: str):
        user = self.bot.get_user(user_id)
        if not user:
            try:
                user = await self.bot.fetch_user(user_id)
            except Exception as e:
                print(f"Failed to fetch user {user_id} for reminder DM: {e}")
                sentry_sdk.capture_exception(e)
                user = None

        if user:
            try:
                await user.send(f"⏰ **Reminder:** {text}")
            except discord.Forbidden:
                print(
                    f"Cannot send DM to user {user_id}: Discord Forbidden (User may have DMs closed or blocked bot)"
                )
            except discord.HTTPException as e:
                print(f"Discord HTTP exception sending DM to user {user_id}: {e}")
                sentry_sdk.capture_exception(e)
            except Exception as e:
                print(f"Unexpected error sending DM to user {user_id}: {e}")
                sentry_sdk.capture_exception(e)
        else:
            print(
                f"Could not find or fetch Discord user {user_id} to deliver reminder DM."
            )

        if user_id == self.owner_id and self.owner_email:
            email_cog = self.bot.get_cog("EmailGateway")
            if email_cog:
                try:
                    await asyncio.to_thread(
                        email_cog._send_email,
                        self.owner_email,
                        "Shisho Bot Reminder",
                        f"Reminder: {text}",
                    )
                except Exception as e:
                    print(f"Failed to send email reminder: {e}")
                    sentry_sdk.capture_exception(e)


async def setup(bot):
    await bot.add_cog(Reminders(bot))
