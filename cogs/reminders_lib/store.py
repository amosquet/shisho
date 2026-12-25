"""PocketBase storage helpers for Shisho reminders."""

import json
from typing import Any, Callable, TypeVar

from pocketbase.errors import ClientResponseError

from utils.db import get_pb_field, is_pb_auth_error, is_pb_transient_error

T = TypeVar("T")

ACTIVE_FILTER = "(is_sent = false || is_sent = null)"


def build_active_filter(pb_user_id: str) -> str:
    """Return a PocketBase filter matching active (unsent or null) reminders for a user."""
    return f"owner = '{pb_user_id}' && {ACTIVE_FILTER}"


def with_pb_retry(
    get_pb_client_fn: Callable[..., Any],
    operation: Callable[[Any], T],
) -> T:
    """Execute a PocketBase operation, retrying once with a refreshed client on auth errors."""
    pb = get_pb_client_fn()
    try:
        return operation(pb)
    except Exception as exc:
        if is_pb_transient_error(exc):
            raise
        if isinstance(exc, ClientResponseError) and not is_pb_auth_error(exc):
            raise
        pb = get_pb_client_fn(refresh=True)
        return operation(pb)


def build_record_dict(
    record: Any,
    *,
    fallback_id: str = "",
    fallback_owner: str = "",
    fallback_text: str = "",
    fallback_time: str = "",
    default_is_sent: bool = False,
) -> dict[str, Any]:
    """Normalize a PocketBase reminder record or dict into a plain scheduler dict."""
    return {
        "id": get_pb_field(record, "id", "") or fallback_id,
        "owner": get_pb_field(record, "owner", "") or fallback_owner,
        "reminder_text": get_pb_field(record, "reminder_text", "") or fallback_text,
        "remind_at": get_pb_field(record, "remind_at", "") or fallback_time,
        "is_sent": bool(get_pb_field(record, "is_sent", default_is_sent)),
    }


def list_active_reminders(pb: Any, pb_user_id: str) -> list[Any]:
    """Fetch all active reminders for a user sorted by remind_at ascending."""
    return pb.collection("reminders").get_full_list(
        query_params={"filter": build_active_filter(pb_user_id), "sort": "remind_at"}
    )


def list_reminder_records(
    pb: Any,
    pb_user_id: str,
    *,
    status: str = "active",
    limit: int | None = None,
    book: str | None = None,
    resolve_book_fn: Callable[[Any, str, str], tuple[str, str]] | None = None,
) -> list[Any]:
    """Query reminders for a user filtered by status and optional linked book."""
    status_norm = (status or "active").strip().lower()
    if status_norm == "sent":
        filter_str = f"owner = '{pb_user_id}' && is_sent = true"
        sort_str = "-remind_at"
    elif status_norm in ("all", "both", "any"):
        filter_str = f"owner = '{pb_user_id}'"
        sort_str = "-remind_at"
    else:
        filter_str = build_active_filter(pb_user_id)
        sort_str = "remind_at"

    if book and str(book).strip() and resolve_book_fn is not None:
        filter_book_id, _ = resolve_book_fn(pb, pb_user_id, book)
        if not filter_book_id:
            return []
        filter_str += f" && book = '{filter_book_id}'"

    records = pb.collection("reminders").get_full_list(
        query_params={"filter": filter_str, "sort": sort_str}
    )
    if limit and limit > 0:
        records = records[:limit]
    return records


def resolve_reminder_record(
    pb: Any,
    pb_user_id: str,
    target: str,
    *,
    include_sent: bool = False,
) -> tuple[Any | None, int | None]:
    """Resolve a reminder by exact ID, 1-based active index, or text keyword.

    Returns ``(record, matched_index)`` where ``matched_index`` is populated only
    when matched via 1-based index among active reminders.
    """
    clean_target = (target or "").strip()
    if not clean_target:
        return None, None

    # 1. Exact ID lookup (must belong to user)
    try:
        record = pb.collection("reminders").get_one(clean_target)
        if get_pb_field(record, "owner", "") == pb_user_id:
            return record, None
    except Exception:
        pass

    # 2. 1-based index number among active reminders sorted by remind_at
    if clean_target.isdigit():
        idx = int(clean_target)
        active_records = list_active_reminders(pb, pb_user_id)
        if 1 <= idx <= len(active_records):
            return active_records[idx - 1], idx

    # 3. Text keyword match (prefer exact case-insensitive match)
    safe_query = clean_target.replace("'", "\\'")
    if include_sent:
        query_params = {
            "filter": f"owner = '{pb_user_id}' && reminder_text ~ '{safe_query}'",
            "sort": "-remind_at",
        }
    else:
        query_params = {
            "filter": f"{build_active_filter(pb_user_id)} && reminder_text ~ '{safe_query}'",
        }

    records = pb.collection("reminders").get_full_list(query_params=query_params)
    if not records:
        return None, None

    target_lower = clean_target.lower()
    for record in records:
        r_text = str(get_pb_field(record, "reminder_text", "") or "")
        if r_text.lower() == target_lower:
            return record, None
    return records[0], None


def delete_all_active_reminders(pb: Any, pb_user_id: str) -> list[str]:
    """Delete all active reminders for a user and return the deleted record IDs."""
    records = pb.collection("reminders").get_full_list(
        query_params={"filter": build_active_filter(pb_user_id)}
    )
    deleted_ids: list[str] = []
    for record in records:
        rec_id = str(get_pb_field(record, "id", "") or "")
        if not rec_id:
            continue
        pb.collection("reminders").delete(rec_id)
        deleted_ids.append(rec_id)
    return deleted_ids


def fetch_all_unsent_reminders(get_pb_client_fn: Callable[..., Any]) -> list[Any]:
    """Fetch all unsent (or null is_sent) reminders across all users with stale-auth retry."""
    return with_pb_retry(
        get_pb_client_fn,
        lambda pb: pb.collection("reminders").get_full_list(
            query_params={"filter": ACTIVE_FILTER}
        ),
    )


def fetch_user_delivery_prefs(
    pb: Any,
    pb_user_id: str,
    user_cache: dict[str, tuple[str | None, bool]],
) -> tuple[str | None, bool]:
    """Look up a user's Discord ID and reminder DM preference, using ``user_cache``."""
    cached = user_cache.get(pb_user_id)
    if cached is not None:
        return cached

    discord_id_str: str | None = None
    send_reminders_to_discord = True
    try:
        user_record = pb.collection("shisho_users").get_one(pb_user_id)
        discord_id_str = get_pb_field(user_record, "discord_id", None)
        if (
            not discord_id_str
            and str(pb_user_id).isdigit()
            and len(str(pb_user_id)) >= 17
        ):
            discord_id_str = str(pb_user_id)

        preferences = get_pb_field(user_record, "preferences", {}) or {}
        if isinstance(preferences, str):
            try:
                preferences = json.loads(preferences)
            except Exception:
                preferences = {}
        general_prefs = (
            preferences.get("general", {}) if isinstance(preferences, dict) else {}
        )
        if not isinstance(general_prefs, dict):
            general_prefs = {}

        send_to_discord = general_prefs.get("send_reminders_to_discord")
        if send_to_discord is None:
            send_reminders_to_discord = True
        else:
            send_reminders_to_discord = bool(send_to_discord)

        if discord_id_str:
            user_cache[pb_user_id] = (discord_id_str, send_reminders_to_discord)
    except Exception as e:
        print(f"Error fetching user {pb_user_id} for reminder dispatch: {e}")
        if str(pb_user_id).isdigit() and len(str(pb_user_id)) >= 17:
            discord_id_str = str(pb_user_id)
            send_reminders_to_discord = True

    return discord_id_str, send_reminders_to_discord
