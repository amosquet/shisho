"""
tools/registry.py - Centralized AI Tool Registry and Dispatcher for Shisho.
"""

from typing import Callable, Coroutine, Any
from google.genai import types
import sentry_sdk

from tools.reading_list import (
    ADD_BOOK_TOOL,
    GET_READING_LIST_TOOL,
    UPDATE_BOOK_TOOL,
    DELETE_BOOK_TOOL,
    handle_add_book,
    handle_get_reading_list,
    handle_update_book,
    handle_delete_book,
)
from tools.watchlist import (
    ADD_MEDIA_TOOL,
    GET_WATCHLIST_TOOL,
    UPDATE_MEDIA_TOOL,
    DELETE_MEDIA_TOOL,
    handle_add_media,
    handle_get_watchlist,
    handle_update_media,
    handle_delete_media,
)
from tools.recommendations import (
    GET_RECOMMENDATIONS_TOOL,
    ADD_RECOMMENDATION_TOOL,
    DELETE_RECOMMENDATION_TOOL,
    handle_get_recommendations,
    handle_add_recommendation,
    handle_delete_recommendation,
)
from tools.reminders import (
    SET_REMINDER_TOOL,
    BATCH_SET_REMINDERS_TOOL,
    LIST_REMINDERS_TOOL,
    UPDATE_REMINDER_TOOL,
    DELETE_REMINDER_TOOL,
    handle_set_reminder,
    handle_batch_set_reminders,
    handle_list_reminders,
    handle_update_reminder,
    handle_delete_reminder,
)
from tools.notes import (
    ADD_NOTE_TOOL,
    GET_NOTES_TOOL,
    DELETE_NOTE_TOOL,
    ARCHIVE_NOTE_TOOL,
    UNARCHIVE_NOTE_TOOL,
    DELETE_ARCHIVED_NOTES_TOOL,
    UPDATE_NOTE_TOOL,
    handle_add_note,
    handle_get_notes,
    handle_delete_note,
    handle_archive_note,
    handle_unarchive_note,
    handle_delete_archived_notes,
    handle_update_note,
)
from tools.printing import (
    PRINT_DOCUMENT_TOOL,
    LIST_PRINT_JOBS_TOOL,
    CANCEL_PRINT_JOB_TOOL,
    handle_print_document,
    handle_list_print_jobs,
    handle_cancel_print_job,
)
from tools.models import (
    SET_AI_MODEL_TOOL,
    GET_AI_MODEL_TOOL,
    handle_set_ai_model,
    handle_get_ai_model,
)
from tools.channels import (
    SEND_CHANNEL_MESSAGE_TOOL,
    LIST_CHANNELS_TOOL,
    handle_send_channel_message,
    handle_list_channels,
)
from tools.obsidian import (
    VAULT_LIST_FILES_TOOL,
    VAULT_READ_NOTE_TOOL,
    VAULT_WRITE_NOTE_TOOL,
    VAULT_PATCH_NOTE_TOOL,
    VAULT_APPEND_NOTE_TOOL,
    VAULT_SEARCH_TOOL,
    VAULT_DELETE_NOTE_TOOL,
    VAULT_MOVE_NOTE_TOOL,
    VAULT_GET_BACKLINKS_TOOL,
    handle_vault_list_files,
    handle_vault_read_note,
    handle_vault_write_note,
    handle_vault_patch_note,
    handle_vault_append_note,
    handle_vault_search,
    handle_vault_delete_note,
    handle_vault_move_note,
    handle_vault_get_backlinks,
)
from tools.anki import (
    CREATE_ANKI_DECK_TOOL,
    VAULT_EXPORT_ANKI_DECK_TOOL,
    handle_create_anki_deck,
    handle_vault_export_anki_deck,
)
from tools.ical import (
    CREATE_ICAL_EVENT_TOOL,
    CREATE_ICAL_TODO_TOOL,
    EXPORT_REMINDERS_ICAL_TOOL,
    handle_create_ical_event,
    handle_create_ical_todo,
    handle_export_reminders_ical,
)
from tools.reading_pacer import (
    GENERATE_READING_PLAN_TOOL,
    handle_generate_reading_plan,
)
from tools.exporting import (
    EXPORT_PDF_TOOL,
    handle_export_pdf,
)
from tools.preferences import (
    UPDATE_USER_PREFERENCE_TOOL,
    handle_update_user_preference,
)
from tools.excel import (
    EXCEL_CREATE_WORKBOOK_TOOL,
    EXCEL_READ_RANGE_TOOL,
    EXCEL_UPDATE_CELLS_TOOL,
    EXCEL_MANAGE_SHEET_TOOL,
    EXCEL_EXPORT_WORKBOOK_TOOL,
    EXCEL_LIST_WORKBOOKS_TOOL,
    handle_excel_create_workbook,
    handle_excel_read_range,
    handle_excel_update_cells,
    handle_excel_manage_sheet,
    handle_excel_export_workbook,
    handle_excel_list_workbooks,
)
from tools.plex import (
    GET_PLEX_STATUS_TOOL,
    GET_PLEX_WATCH_HISTORY_TOOL,
    SEARCH_PLEX_VIDEO_TOOL,
    GET_PLEX_VIDEO_DETAILS_TOOL,
    GET_PLEX_VIDEO_LIBRARY_STATS_TOOL,
    SEARCH_PLEX_MUSIC_TOOL,
    GET_PLEX_ALBUM_DETAILS_TOOL,
    GET_PLEX_ARTIST_DETAILS_TOOL,
    GET_PLEX_LIBRARY_STATS_TOOL,
    BROWSE_PLEX_DIRECTORY_TOOL,
    MANAGE_PLEX_PLAYLIST_TOOL,
    RATE_PLEX_MUSIC_TOOL,
    UPDATE_PLEX_METADATA_TOOL,
    MATCH_PLEX_MEDIA_TOOL,
    GET_PLEX_SONIC_SIMILAR_TOOL,
    GET_MUSIC_SUGGESTIONS_TOOL,
    ADD_MUSIC_SUGGESTION_TOOL,
    DELETE_MUSIC_SUGGESTION_TOOL,
    handle_get_plex_status,
    handle_get_plex_watch_history,
    handle_search_plex_video,
    handle_get_plex_video_details,
    handle_get_plex_video_library_stats,
    handle_search_plex_music,
    handle_get_plex_album_details,
    handle_get_plex_artist_details,
    handle_get_plex_library_stats,
    handle_browse_plex_directory,
    handle_manage_plex_playlist,
    handle_rate_plex_music,
    handle_update_plex_metadata,
    handle_match_plex_media,
    handle_get_plex_sonic_similar,
    handle_get_music_suggestions,
    handle_add_music_suggestion,
    handle_delete_music_suggestion,
)


# Unified List of all Function Declarations for Gemini
ALL_FUNCTION_DECLARATIONS: list[types.FunctionDeclaration] = [
    ADD_BOOK_TOOL,
    GET_READING_LIST_TOOL,
    UPDATE_BOOK_TOOL,
    DELETE_BOOK_TOOL,
    ADD_MEDIA_TOOL,
    GET_WATCHLIST_TOOL,
    UPDATE_MEDIA_TOOL,
    DELETE_MEDIA_TOOL,
    SET_REMINDER_TOOL,
    BATCH_SET_REMINDERS_TOOL,
    LIST_REMINDERS_TOOL,
    UPDATE_REMINDER_TOOL,
    DELETE_REMINDER_TOOL,
    ADD_NOTE_TOOL,
    GET_NOTES_TOOL,
    DELETE_NOTE_TOOL,
    DELETE_ARCHIVED_NOTES_TOOL,
    ARCHIVE_NOTE_TOOL,
    UNARCHIVE_NOTE_TOOL,
    UPDATE_NOTE_TOOL,
    GET_RECOMMENDATIONS_TOOL,
    ADD_RECOMMENDATION_TOOL,
    DELETE_RECOMMENDATION_TOOL,
    PRINT_DOCUMENT_TOOL,
    LIST_PRINT_JOBS_TOOL,
    CANCEL_PRINT_JOB_TOOL,
    SET_AI_MODEL_TOOL,
    GET_AI_MODEL_TOOL,
    SEND_CHANNEL_MESSAGE_TOOL,
    LIST_CHANNELS_TOOL,
    VAULT_LIST_FILES_TOOL,
    VAULT_READ_NOTE_TOOL,
    VAULT_WRITE_NOTE_TOOL,
    VAULT_PATCH_NOTE_TOOL,
    VAULT_APPEND_NOTE_TOOL,
    VAULT_SEARCH_TOOL,
    VAULT_DELETE_NOTE_TOOL,
    VAULT_MOVE_NOTE_TOOL,
    VAULT_GET_BACKLINKS_TOOL,
    CREATE_ANKI_DECK_TOOL,
    VAULT_EXPORT_ANKI_DECK_TOOL,
    CREATE_ICAL_EVENT_TOOL,
    CREATE_ICAL_TODO_TOOL,
    EXPORT_REMINDERS_ICAL_TOOL,
    GENERATE_READING_PLAN_TOOL,
    EXPORT_PDF_TOOL,
    UPDATE_USER_PREFERENCE_TOOL,
    EXCEL_CREATE_WORKBOOK_TOOL,
    EXCEL_READ_RANGE_TOOL,
    EXCEL_UPDATE_CELLS_TOOL,
    EXCEL_MANAGE_SHEET_TOOL,
    EXCEL_EXPORT_WORKBOOK_TOOL,
    EXCEL_LIST_WORKBOOKS_TOOL,
    GET_PLEX_STATUS_TOOL,
    GET_PLEX_WATCH_HISTORY_TOOL,
    SEARCH_PLEX_VIDEO_TOOL,
    GET_PLEX_VIDEO_DETAILS_TOOL,
    GET_PLEX_VIDEO_LIBRARY_STATS_TOOL,
    SEARCH_PLEX_MUSIC_TOOL,
    GET_PLEX_ALBUM_DETAILS_TOOL,
    GET_PLEX_ARTIST_DETAILS_TOOL,
    GET_PLEX_LIBRARY_STATS_TOOL,
    BROWSE_PLEX_DIRECTORY_TOOL,
    MANAGE_PLEX_PLAYLIST_TOOL,
    RATE_PLEX_MUSIC_TOOL,
    UPDATE_PLEX_METADATA_TOOL,
    MATCH_PLEX_MEDIA_TOOL,
    GET_PLEX_SONIC_SIMILAR_TOOL,
    GET_MUSIC_SUGGESTIONS_TOOL,
    ADD_MUSIC_SUGGESTION_TOOL,
    DELETE_MUSIC_SUGGESTION_TOOL,
]

# Categorized Declarations for Dynamic Tool Scoping
CORE_FUNCTION_DECLARATIONS: list[types.FunctionDeclaration] = [
    UPDATE_USER_PREFERENCE_TOOL,
    SET_AI_MODEL_TOOL,
    GET_AI_MODEL_TOOL,
    SEND_CHANNEL_MESSAGE_TOOL,
    LIST_CHANNELS_TOOL,
]

READING_LIST_DECLARATIONS: list[types.FunctionDeclaration] = [
    ADD_BOOK_TOOL,
    GET_READING_LIST_TOOL,
    UPDATE_BOOK_TOOL,
    DELETE_BOOK_TOOL,
    GET_RECOMMENDATIONS_TOOL,
    ADD_RECOMMENDATION_TOOL,
    DELETE_RECOMMENDATION_TOOL,
    GENERATE_READING_PLAN_TOOL,
]

WATCHLIST_DECLARATIONS: list[types.FunctionDeclaration] = [
    ADD_MEDIA_TOOL,
    GET_WATCHLIST_TOOL,
    UPDATE_MEDIA_TOOL,
    DELETE_MEDIA_TOOL,
]

REMINDER_DECLARATIONS: list[types.FunctionDeclaration] = [
    SET_REMINDER_TOOL,
    BATCH_SET_REMINDERS_TOOL,
    LIST_REMINDERS_TOOL,
    UPDATE_REMINDER_TOOL,
    DELETE_REMINDER_TOOL,
    CREATE_ICAL_EVENT_TOOL,
    CREATE_ICAL_TODO_TOOL,
    EXPORT_REMINDERS_ICAL_TOOL,
]

NOTE_DECLARATIONS: list[types.FunctionDeclaration] = [
    ADD_NOTE_TOOL,
    GET_NOTES_TOOL,
    DELETE_NOTE_TOOL,
    DELETE_ARCHIVED_NOTES_TOOL,
    ARCHIVE_NOTE_TOOL,
    UNARCHIVE_NOTE_TOOL,
    UPDATE_NOTE_TOOL,
]

PRINTING_DECLARATIONS: list[types.FunctionDeclaration] = [
    PRINT_DOCUMENT_TOOL,
    LIST_PRINT_JOBS_TOOL,
    CANCEL_PRINT_JOB_TOOL,
    EXPORT_PDF_TOOL,
]

VAULT_DECLARATIONS: list[types.FunctionDeclaration] = [
    VAULT_LIST_FILES_TOOL,
    VAULT_READ_NOTE_TOOL,
    VAULT_WRITE_NOTE_TOOL,
    VAULT_PATCH_NOTE_TOOL,
    VAULT_APPEND_NOTE_TOOL,
    VAULT_SEARCH_TOOL,
    VAULT_DELETE_NOTE_TOOL,
    VAULT_MOVE_NOTE_TOOL,
    VAULT_GET_BACKLINKS_TOOL,
]

ANKI_DECLARATIONS: list[types.FunctionDeclaration] = [
    CREATE_ANKI_DECK_TOOL,
    VAULT_EXPORT_ANKI_DECK_TOOL,
]

EXCEL_DECLARATIONS: list[types.FunctionDeclaration] = [
    EXCEL_CREATE_WORKBOOK_TOOL,
    EXCEL_READ_RANGE_TOOL,
    EXCEL_UPDATE_CELLS_TOOL,
    EXCEL_MANAGE_SHEET_TOOL,
    EXCEL_EXPORT_WORKBOOK_TOOL,
    EXCEL_LIST_WORKBOOKS_TOOL,
]

PLEX_VIDEO_DECLARATIONS: list[types.FunctionDeclaration] = [
    GET_PLEX_STATUS_TOOL,
    GET_PLEX_WATCH_HISTORY_TOOL,
    SEARCH_PLEX_VIDEO_TOOL,
    GET_PLEX_VIDEO_DETAILS_TOOL,
    GET_PLEX_VIDEO_LIBRARY_STATS_TOOL,
]

PLEX_DECLARATIONS: list[types.FunctionDeclaration] = [
    GET_PLEX_STATUS_TOOL,
    GET_PLEX_WATCH_HISTORY_TOOL,
    SEARCH_PLEX_VIDEO_TOOL,
    GET_PLEX_VIDEO_DETAILS_TOOL,
    GET_PLEX_VIDEO_LIBRARY_STATS_TOOL,
    SEARCH_PLEX_MUSIC_TOOL,
    GET_PLEX_ALBUM_DETAILS_TOOL,
    GET_PLEX_ARTIST_DETAILS_TOOL,
    GET_PLEX_LIBRARY_STATS_TOOL,
    BROWSE_PLEX_DIRECTORY_TOOL,
    MANAGE_PLEX_PLAYLIST_TOOL,
    RATE_PLEX_MUSIC_TOOL,
    UPDATE_PLEX_METADATA_TOOL,
    MATCH_PLEX_MEDIA_TOOL,
    GET_PLEX_SONIC_SIMILAR_TOOL,
    GET_MUSIC_SUGGESTIONS_TOOL,
    ADD_MUSIC_SUGGESTION_TOOL,
    DELETE_MUSIC_SUGGESTION_TOOL,
]

GOOGLE_SEARCH_TOOL: types.Tool = types.Tool(google_search=types.GoogleSearch())

AI_CHAT_TOOLS: list[types.Tool] = [
    types.Tool(function_declarations=ALL_FUNCTION_DECLARATIONS)
]

GENERAL_AI_CHAT_TOOLS: list[types.Tool] = [
    types.Tool(
        function_declarations=ALL_FUNCTION_DECLARATIONS,
        google_search=types.GoogleSearch(),
    )
]


def select_tools_for_query(
    text: str,
    has_attachments: bool = False,
    has_history_tool_calls: bool = False,
    enable_grounding: bool = True,
) -> list[types.Tool]:
    """
    Dynamically select the minimal necessary tool declarations for a given request.
    If the request has attachments, active tool history, or targets multiple bot domains,
    returns full tool definitions.
    For pure conversational or general knowledge queries without tool intent,
    avoids sending all 62 function declarations (~13,800 tokens).
    """
    if has_attachments or has_history_tool_calls:
        return GENERAL_AI_CHAT_TOOLS if enable_grounding else AI_CHAT_TOOLS

    t = (text or "").lower()

    selected_decls: list[types.FunctionDeclaration] = list(CORE_FUNCTION_DECLARATIONS)
    matched_domains = 0

    if any(k in t for k in ["read", "book", "recommend", "suggestion", "author", "isbn", "pacer"]):
        selected_decls.extend(READING_LIST_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in [
        "movie", "movies", "film", "films", "show", "shows", "series", "tv",
        "episode", "season", "watch", "watched", "watching", "watchlist",
        "cinema", "anime", "rewatch", "letterboxd", "on deck", "continue watching"
    ]):
        selected_decls.extend(WATCHLIST_DECLARATIONS)
        selected_decls.extend(PLEX_VIDEO_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in ["remind", "alarm", "schedule", "calendar", "event", "todo", "ical"]):
        selected_decls.extend(REMINDER_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in ["note", "memo"]):
        selected_decls.extend(NOTE_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in ["print", "printer", "pdf", "export"]):
        selected_decls.extend(PRINTING_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in ["vault", "obsidian", "markdown", "backlink"]):
        selected_decls.extend(VAULT_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in ["anki", "flashcard", "deck"]):
        selected_decls.extend(ANKI_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in ["excel", "spreadsheet", "workbook", "sheet", "cell", "xlsx"]):
        selected_decls.extend(EXCEL_DECLARATIONS)
        matched_domains += 1

    if any(k in t for k in [
        "plex", "music", "song", "track", "album", "artist", "playlist",
        "playing", "played", "listen", "listening", "audio", "tune", "tunes",
        "hear", "heard", "soundtrack", "playback", "now playing", "nowplaying",
        "now watching", "nowwatching", "on deck", "continue watching"
    ]):
        selected_decls.extend(PLEX_DECLARATIONS)
        matched_domains += 1

    # If 3 or more domains matched or broad request, return full AI_CHAT_TOOLS to be completely safe
    if matched_domains >= 3:
        return GENERAL_AI_CHAT_TOOLS if enable_grounding else AI_CHAT_TOOLS

    # Deduplicate declarations by name while preserving order
    deduped_decls: list[types.FunctionDeclaration] = []
    seen_names: set[str] = set()
    for decl in selected_decls:
        d_name = getattr(decl, "name", None)
        if d_name and d_name in seen_names:
            continue
        if d_name:
            seen_names.add(d_name)
        deduped_decls.append(decl)

    if enable_grounding:
        return [
            types.Tool(
                function_declarations=deduped_decls,
                google_search=types.GoogleSearch(),
            )
        ]
    return [types.Tool(function_declarations=deduped_decls)]


# Dispatch Table mapping tool names to async execution handlers
TOOL_HANDLERS: dict[str, Callable[[Any, dict, str], Coroutine[Any, Any, str]]] = {
    "add_book": handle_add_book,
    "get_reading_list": handle_get_reading_list,
    "update_book": handle_update_book,
    "delete_book": handle_delete_book,
    "add_media": handle_add_media,
    "get_watchlist": handle_get_watchlist,
    "update_media": handle_update_media,
    "delete_media": handle_delete_media,
    "get_recommendations": handle_get_recommendations,
    "add_recommendation": handle_add_recommendation,
    "delete_recommendation": handle_delete_recommendation,
    "set_reminder": handle_set_reminder,
    "batch_set_reminders": handle_batch_set_reminders,
    "list_reminders": handle_list_reminders,
    "update_reminder": handle_update_reminder,
    "delete_reminder": handle_delete_reminder,
    "add_note": handle_add_note,
    "get_notes": handle_get_notes,
    "delete_note": handle_delete_note,
    "delete_archived_notes": handle_delete_archived_notes,
    "archive_note": handle_archive_note,
    "unarchive_note": handle_unarchive_note,
    "update_note": handle_update_note,
    "print_document": handle_print_document,
    "list_print_jobs": handle_list_print_jobs,
    "cancel_print_job": handle_cancel_print_job,
    "set_ai_model": handle_set_ai_model,
    "get_ai_model": handle_get_ai_model,
    "send_channel_message": handle_send_channel_message,
    "list_channels": handle_list_channels,
    "vault_list_files": handle_vault_list_files,
    "vault_read_note": handle_vault_read_note,
    "vault_write_note": handle_vault_write_note,
    "vault_patch_note": handle_vault_patch_note,
    "vault_append_note": handle_vault_append_note,
    "vault_search": handle_vault_search,
    "vault_delete_note": handle_vault_delete_note,
    "vault_move_note": handle_vault_move_note,
    "vault_get_backlinks": handle_vault_get_backlinks,
    "create_anki_deck": handle_create_anki_deck,
    "vault_export_anki_deck": handle_vault_export_anki_deck,
    "create_ical_event": handle_create_ical_event,
    "create_ical_todo": handle_create_ical_todo,
    "export_reminders_ical": handle_export_reminders_ical,
    "generate_reading_plan": handle_generate_reading_plan,
    "export_pdf": handle_export_pdf,
    "update_user_preference": handle_update_user_preference,
    "excel_create_workbook": handle_excel_create_workbook,
    "excel_read_range": handle_excel_read_range,
    "excel_update_cells": handle_excel_update_cells,
    "excel_manage_sheet": handle_excel_manage_sheet,
    "excel_export_workbook": handle_excel_export_workbook,
    "excel_list_workbooks": handle_excel_list_workbooks,
    "get_plex_status": handle_get_plex_status,
    "get_plex_watch_history": handle_get_plex_watch_history,
    "search_plex_video": handle_search_plex_video,
    "get_plex_video_details": handle_get_plex_video_details,
    "get_plex_video_library_stats": handle_get_plex_video_library_stats,
    "search_plex_music": handle_search_plex_music,
    "get_plex_album_details": handle_get_plex_album_details,
    "get_plex_artist_details": handle_get_plex_artist_details,
    "get_plex_library_stats": handle_get_plex_library_stats,
    "browse_plex_directory": handle_browse_plex_directory,
    "manage_plex_playlist": handle_manage_plex_playlist,
    "rate_plex_music": handle_rate_plex_music,
    "update_plex_metadata": handle_update_plex_metadata,
    "match_plex_media": handle_match_plex_media,
    "get_plex_sonic_similar": handle_get_plex_sonic_similar,
    "get_music_suggestions": handle_get_music_suggestions,
    "add_music_suggestion": handle_add_music_suggestion,
    "delete_music_suggestion": handle_delete_music_suggestion,
}


import inspect


async def execute_tool(
    bot: Any, name: str, args: dict, user_id: str, context: dict | None = None
) -> str:
    """
    Executes a tool call requested by Gemini.

    Args:
        bot: The discord.ext.commands.Bot instance.
        name: The name of the tool function to call.
        args: Dictionary of keyword arguments provided by the model.
        user_id: The Discord user ID of the caller as a string.
        context: Optional dictionary containing execution context (e.g. message attachments).

    Returns:
        String result message to feed back to the model.
    """
    handler = TOOL_HANDLERS.get(name)
    if not handler:
        return f"Error: Unknown tool '{name}'."

    try:
        sig = inspect.signature(handler)
        if "context" in sig.parameters:
            return await handler(bot, args, user_id, context=context)
        return await handler(bot, args, user_id)
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return f"An error occurred while executing {name}: {str(e)}"
