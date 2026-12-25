"""In-memory timer scheduler, SSE realtime listener, and fallback sync for reminders."""

import asyncio
import json
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import aiohttp
import sentry_sdk

from utils.db import is_pb_transient_error, run_in_executor

from .store import (
    fetch_all_unsent_reminders,
    fetch_user_delivery_prefs,
    get_pb_field,
    with_pb_retry,
)
from .time_utils import parse_remind_at

MAX_DISPATCHED_IDS = 1000
DISPATCHED_ID_TTL_SECONDS = 24 * 3600
SYNC_FAILURE_REPORT_THRESHOLD = 5
SYNC_FAILURE_REPEAT_INTERVAL = 20


class ReminderScheduler:
    """Manages in-memory reminder timers, dispatch deduplication, SSE stream, and fallback sync."""

    def __init__(
        self,
        bot: Any,
        pb_url: str | None,
        get_pb_client_fn: Callable[..., Any],
        get_pb_url_fn: Callable[[str | None], str],
        send_dm_fn: Callable[[int, str, str], Awaitable[None]],
        schedule_fn: Callable[[dict | Any], None] | None = None,
        *,
        max_dispatched_ids: int = MAX_DISPATCHED_IDS,
        dispatched_ttl_seconds: float = DISPATCHED_ID_TTL_SECONDS,
        sync_failure_report_threshold: int = SYNC_FAILURE_REPORT_THRESHOLD,
    ):
        self.bot = bot
        self.pb_url = pb_url
        self._get_pb_client = get_pb_client_fn
        self._get_pb_url = get_pb_url_fn
        self._send_dm = send_dm_fn
        self._schedule_fn = schedule_fn or self.schedule_from_record

        self.max_dispatched_ids = max_dispatched_ids
        self.dispatched_ttl_seconds = dispatched_ttl_seconds

        self.scheduled_tasks: dict[str, asyncio.Task] = {}
        self.dispatched_ids: set[str] = set()
        self._dispatched_at: OrderedDict[str, float] = OrderedDict()
        self.in_flight_ids: set[str] = set()
        self.dispatch_lock = asyncio.Lock()
        self.sse_task: asyncio.Task | None = None
        self.user_cache: dict[str, tuple[str | None, bool]] = {}
        self._consecutive_sync_failures: int = 0
        self._sync_failure_report_threshold: int = max(1, sync_failure_report_threshold)

    def start(self) -> None:
        """Start the SSE realtime listener task."""
        self.sse_task = asyncio.create_task(self.run_sse_listener())

    def stop(self) -> None:
        """Cancel the SSE listener and all pending in-memory reminder timers."""
        if self.sse_task and not self.sse_task.done():
            self.sse_task.cancel()
        for task in list(self.scheduled_tasks.values()):
            if not task.done():
                task.cancel()
        self.scheduled_tasks.clear()
        self.in_flight_ids.clear()

    # -------------------------------------------------------------
    # Bounded Dispatched-ID Tracking
    # -------------------------------------------------------------
    def mark_dispatched(self, record_id: str) -> None:
        """Record a reminder ID as dispatched and bound set growth."""
        now = time.monotonic()
        self.dispatched_ids.add(record_id)
        self._dispatched_at.pop(record_id, None)
        self._dispatched_at[record_id] = now
        if len(self.dispatched_ids) > self.max_dispatched_ids:
            self.prune_dispatched_ids()

    def unmark_dispatched(self, record_id: str) -> None:
        """Remove a reminder ID from dispatched tracking."""
        self.dispatched_ids.discard(record_id)
        self._dispatched_at.pop(record_id, None)

    def prune_dispatched_ids(self, active_ids: set[str] | None = None) -> int:
        """Evict expired or excess dispatched IDs so memory cannot grow unbounded.

        IDs present in ``active_ids`` (still returned as unsent by PocketBase) are
        preferred to be retained so fallback sync does not duplicate delivery.
        Returns the number of pruned IDs.
        """
        protected = active_ids or set()
        now = time.monotonic()
        pruned = 0

        # Ensure any IDs added directly to dispatched_ids have a timestamp
        for rid in self.dispatched_ids:
            if rid not in self._dispatched_at:
                self._dispatched_at[rid] = now

        # Drop stale timestamps no longer in dispatched_ids
        stale_keys = [
            rid for rid in self._dispatched_at if rid not in self.dispatched_ids
        ]
        for rid in stale_keys:
            self._dispatched_at.pop(rid, None)

        # 1. TTL eviction (oldest first; skip protected IDs)
        cutoff = now - self.dispatched_ttl_seconds
        for rid, ts in list(self._dispatched_at.items()):
            if ts > cutoff:
                break
            if rid in protected:
                continue
            self._dispatched_at.pop(rid, None)
            self.dispatched_ids.discard(rid)
            pruned += 1

        # 2. Hard cap eviction (prefer evicting unprotected oldest entries first)
        if len(self.dispatched_ids) > self.max_dispatched_ids:
            for rid in list(self._dispatched_at.keys()):
                if len(self.dispatched_ids) <= self.max_dispatched_ids:
                    break
                if rid in protected:
                    continue
                self._dispatched_at.pop(rid, None)
                self.dispatched_ids.discard(rid)
                pruned += 1

        # 3. If protected IDs alone still exceed max_dispatched_ids, evict oldest anyway
        if len(self.dispatched_ids) > self.max_dispatched_ids:
            for rid in list(self._dispatched_at.keys()):
                if len(self.dispatched_ids) <= self.max_dispatched_ids:
                    break
                self._dispatched_at.pop(rid, None)
                self.dispatched_ids.discard(rid)
                pruned += 1

        return pruned

    # -------------------------------------------------------------
    # In-Memory Scheduler & Event Handling
    # -------------------------------------------------------------
    def cancel_scheduled(self, record_id: str) -> None:
        """Cancel an in-memory scheduled reminder task if present."""
        task = self.scheduled_tasks.pop(record_id, None)
        if task and not task.done():
            task.cancel()

    def schedule_from_record(self, record_data: dict | Any) -> None:
        """Schedule an in-memory timer for a reminder record."""
        record_id = get_pb_field(record_data, "id", None)
        if not record_id:
            return

        if record_id in self.dispatched_ids or record_id in self.in_flight_ids:
            self.cancel_scheduled(record_id)
            return

        is_sent = get_pb_field(record_data, "is_sent", False)
        if is_sent:
            self.mark_dispatched(record_id)
            self.cancel_scheduled(record_id)
            return

        remind_at_raw = get_pb_field(record_data, "remind_at", None)
        remind_at_dt = parse_remind_at(remind_at_raw)
        if not remind_at_dt:
            return

        delay = (remind_at_dt - datetime.now(timezone.utc)).total_seconds()
        self.cancel_scheduled(record_id)

        task = asyncio.create_task(self.reminder_timer(record_data, delay))
        self.scheduled_tasks[record_id] = task

    async def reminder_timer(self, record_data: dict | Any, delay: float) -> None:
        """Sleep until remind_at timestamp and dispatch the reminder."""
        record_id = get_pb_field(record_data, "id", None)
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await self.dispatch_reminder(record_data)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"Error in reminder timer task for {record_id}: {e}")
            sentry_sdk.capture_exception(e)
        finally:
            self.scheduled_tasks.pop(record_id, None)

    async def dispatch_reminder(self, record_data: dict | Any) -> None:
        """Verify reminder status, mark is_sent = True, and deliver DM / email."""
        record_id = get_pb_field(record_data, "id", None)
        if not record_id:
            return

        async with self.dispatch_lock:
            if record_id in self.dispatched_ids or record_id in self.in_flight_ids:
                return
            self.in_flight_ids.add(record_id)

        self.cancel_scheduled(record_id)

        def _fetch_user_and_claim():
            try:
                pb, current_rec = with_pb_retry(
                    self._get_pb_client,
                    lambda client: (client, client.collection("reminders").get_one(record_id)),
                )
                if get_pb_field(current_rec, "is_sent", False):
                    return None, None, False, False
            except Exception:
                # If record check completely fails and is_sent is unknown, do not duplicate
                return None, None, False, False

            pb_user_id = get_pb_field(current_rec, "owner", "")
            text = get_pb_field(current_rec, "reminder_text", "") or get_pb_field(
                record_data, "reminder_text", ""
            )

            # Mark is_sent = True in PocketBase immediately to claim it
            try:
                with_pb_retry(
                    self._get_pb_client,
                    lambda client: client.collection("reminders").update(
                        record_id, {"is_sent": True}
                    ),
                )
            except Exception as e:
                print(f"Failed to pre-mark reminder {record_id} as sent in PB: {e}")
                if not is_pb_transient_error(e):
                    sentry_sdk.capture_exception(e)

            if not pb_user_id:
                pb_user_id = get_pb_field(record_data, "owner", "")

            if not pb_user_id:
                return None, text, False, True

            discord_id_str, send_reminders_to_discord = fetch_user_delivery_prefs(
                pb, pb_user_id, self.user_cache
            )
            return discord_id_str, text, send_reminders_to_discord, True

        try:
            (
                discord_id_str,
                text,
                send_reminders_to_discord,
                should_deliver,
            ) = await run_in_executor(_fetch_user_and_claim)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            should_deliver = False
            discord_id_str = None
            text = None
            send_reminders_to_discord = False

        try:
            if should_deliver and text and send_reminders_to_discord and discord_id_str:
                try:
                    await self._send_dm(int(discord_id_str), text, record_id)
                except Exception as e:
                    sentry_sdk.capture_exception(e)
        finally:
            self.mark_dispatched(record_id)
            self.in_flight_ids.discard(record_id)

    async def handle_realtime_event(self, action: str, record: dict) -> None:
        """Process incoming PocketBase realtime CRUD events for reminders."""
        record_id = get_pb_field(record, "id", None)
        if not record_id:
            return

        if action == "delete":
            self.unmark_dispatched(record_id)
            self.in_flight_ids.discard(record_id)
            self.cancel_scheduled(record_id)
        elif action == "create":
            self.unmark_dispatched(record_id)
            self.in_flight_ids.discard(record_id)
            if get_pb_field(record, "is_sent", False):
                self.mark_dispatched(record_id)
                self.cancel_scheduled(record_id)
            else:
                self._schedule_fn(record)
        elif action == "update":
            if get_pb_field(record, "is_sent", False):
                self.mark_dispatched(record_id)
                self.cancel_scheduled(record_id)
            else:
                self._schedule_fn(record)

    # -------------------------------------------------------------
    # PocketBase Realtime SSE Stream & Reconnection
    # -------------------------------------------------------------
    async def run_sse_listener(self) -> None:
        """Persistent background task consuming the PocketBase realtime SSE stream."""
        await self.bot.wait_until_ready()
        base_url = self._get_pb_url(self.pb_url)
        if not base_url:
            return

        backoff = 1
        while True:
            try:
                sse_url = f"{base_url}/api/realtime"
                timeout = aiohttp.ClientTimeout(
                    total=None, sock_connect=10, sock_read=None
                )
                headers = {"Accept": "text/event-stream"}

                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(sse_url, headers=headers) as response:
                        if response.status != 200:
                            raise aiohttp.ClientError(
                                f"Unexpected status from SSE endpoint: {response.status}"
                            )

                        backoff = 1
                        current_event = ""
                        current_data: list[str] = []
                        current_id = ""

                        async for raw_line in response.content:
                            line = raw_line.decode("utf-8", errors="replace").rstrip(
                                "\r\n"
                            )
                            if not line:
                                if current_event or current_data:
                                    await self.handle_raw_sse_message(
                                        current_event,
                                        "\n".join(current_data),
                                        current_id,
                                        session,
                                        base_url,
                                    )
                                    current_event = ""
                                    current_data = []
                                    current_id = ""
                                continue

                            if line.startswith(":"):
                                continue

                            if ":" in line:
                                field, value = line.split(":", 1)
                                if value.startswith(" "):
                                    value = value[1:]
                            else:
                                field = line
                                value = ""

                            if field == "event":
                                current_event = value
                            elif field == "data":
                                current_data.append(value)
                            elif field == "id":
                                current_id = value

                # Sleep before reconnecting after a clean EOF so we never tight-loop
                await asyncio.sleep(2)

            except asyncio.CancelledError:
                break
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                ConnectionResetError,
                BrokenPipeError,
                OSError,
            ) as e:
                print(
                    f"PocketBase reminders SSE stream disconnected ({type(e).__name__}: {e}). Reconnecting in {backoff}s..."
                )
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    break
                backoff = min(backoff * 2, 60)
            except Exception as e:
                print(
                    f"PocketBase reminders SSE unexpected error: {e}. Reconnecting in {backoff}s..."
                )
                sentry_sdk.capture_exception(e)
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    break
                backoff = min(backoff * 2, 60)

    async def handle_raw_sse_message(
        self,
        event_name: str,
        data_str: str,
        event_id: str,
        session: aiohttp.ClientSession,
        base_url: str,
    ) -> None:
        """Handle a parsed SSE event frame from PocketBase."""
        try:
            if event_name == "PB_CONNECT":
                payload = json.loads(data_str) if data_str else {}
                client_id = payload.get("clientId")
                if client_id:
                    def _get_token():
                        pb = self._get_pb_client()
                        return getattr(getattr(pb, "auth_store", None), "token", "")

                    token = await run_in_executor(_get_token)
                    sub_headers = {"Content-Type": "application/json"}
                    if token:
                        sub_headers["Authorization"] = token

                    sub_body = {
                        "clientId": client_id,
                        "subscriptions": ["reminders", "reminders/*", "*"],
                    }
                    async with session.post(
                        f"{base_url}/api/realtime",
                        json=sub_body,
                        headers=sub_headers,
                    ) as sub_res:
                        if sub_res.status >= 300:
                            print(
                                f"Failed to subscribe to reminders SSE: HTTP {sub_res.status}"
                            )

                    await self.sync_pending_reminders()

            elif event_name in ("reminders", "*") or event_name.startswith("reminders/"):
                payload = json.loads(data_str) if data_str else {}
                action = payload.get("action", "")
                record = payload.get("record", {})
                if record:
                    await self.handle_realtime_event(action, record)
        except Exception as e:
            print(f"Error handling SSE message ({event_name}): {e}")
            sentry_sdk.capture_exception(e)

    # -------------------------------------------------------------
    # Fallback Sync
    # -------------------------------------------------------------
    async def sync_pending_reminders(self) -> None:
        """Fetch all unsent reminders from PocketBase and synchronize in-memory timers."""
        try:
            records = await run_in_executor(
                fetch_all_unsent_reminders, self._get_pb_client
            )
        except Exception as e:
            if is_pb_transient_error(e):
                self._consecutive_sync_failures += 1
                print(
                    f"PocketBase reminders sync transient error "
                    f"({self._consecutive_sync_failures}): {type(e).__name__}: {e}"
                )
                count = self._consecutive_sync_failures
                threshold = self._sync_failure_report_threshold
                if count == threshold or (
                    count > threshold
                    and (count - threshold) % SYNC_FAILURE_REPEAT_INTERVAL == 0
                ):
                    sentry_sdk.capture_exception(e)
            else:
                sentry_sdk.capture_exception(e)
            return

        if self._consecutive_sync_failures > 0:
            print(
                f"PocketBase reminders sync recovered after "
                f"{self._consecutive_sync_failures} transient failure(s)."
            )
            self._consecutive_sync_failures = 0

        server_unsent_ids: set[str] = set()
        active_ids: set[str] = set()
        for rec in records:
            rec_id = get_pb_field(rec, "id", None)
            if not rec_id:
                continue

            server_unsent_ids.add(rec_id)
            if rec_id in self.dispatched_ids or rec_id in self.in_flight_ids:
                def _bg_mark(rid=rec_id):
                    try:
                        with_pb_retry(
                            self._get_pb_client,
                            lambda pb: pb.collection("reminders").update(
                                rid, {"is_sent": True}
                            ),
                        )
                    except Exception:
                        pass

                asyncio.create_task(run_in_executor(_bg_mark))
                continue

            active_ids.add(rec_id)
            self._schedule_fn(rec)

        for task_id in list(self.scheduled_tasks.keys()):
            if task_id not in active_ids:
                self.cancel_scheduled(task_id)

        self.prune_dispatched_ids(active_ids=server_unsent_ids)
