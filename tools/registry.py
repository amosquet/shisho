"""
tools/registry.py - Centralized AI Tool Registry and Dispatcher for Shisho.
"""

from dataclasses import dataclass
import inspect
from typing import Any, Callable, Coroutine

from google.genai import types
import sentry_sdk

from utils.llm import DOMAIN_TOOL_KEYWORDS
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


ToolHandler = Callable[..., Coroutine[Any, Any, str]]


@dataclass(frozen=True)
class ToolSpec:
    """Single-source metadata binding a Gemini declaration to its async handler."""

    name: str
    declaration: types.FunctionDeclaration
    handler: ToolHandler
    domain: str
    accepts_context: bool


def _spec(
    declaration: types.FunctionDeclaration,
    handler: ToolHandler,
    domain: str,
) -> ToolSpec:
    name = declaration.name
    if not name:
        raise ValueError(f"Tool declaration for domain '{domain}' is missing a name.")
    accepts_context = "context" in inspect.signature(handler).parameters
    return ToolSpec(
        name=name,
        declaration=declaration,
        handler=handler,
        domain=domain,
        accepts_context=accepts_context,
    )


# Single Source of Truth for all registered AI tools (71 total)
TOOL_SPECS: tuple[ToolSpec, ...] = (
    # Reading List & Recommendations
    _spec(ADD_BOOK_TOOL, handle_add_book, "reading_list"),
    _spec(GET_READING_LIST_TOOL, handle_get_reading_list, "reading_list"),
    _spec(UPDATE_BOOK_TOOL, handle_update_book, "reading_list"),
    _spec(DELETE_BOOK_TOOL, handle_delete_book, "reading_list"),
    # Watchlist
    _spec(ADD_MEDIA_TOOL, handle_add_media, "watchlist"),
    _spec(GET_WATCHLIST_TOOL, handle_get_watchlist, "watchlist"),
    _spec(UPDATE_MEDIA_TOOL, handle_update_media, "watchlist"),
    _spec(DELETE_MEDIA_TOOL, handle_delete_media, "watchlist"),
    # Reminders
    _spec(SET_REMINDER_TOOL, handle_set_reminder, "reminders"),
    _spec(BATCH_SET_REMINDERS_TOOL, handle_batch_set_reminders, "reminders"),
    _spec(LIST_REMINDERS_TOOL, handle_list_reminders, "reminders"),
    _spec(UPDATE_REMINDER_TOOL, handle_update_reminder, "reminders"),
    _spec(DELETE_REMINDER_TOOL, handle_delete_reminder, "reminders"),
    # Notes
    _spec(ADD_NOTE_TOOL, handle_add_note, "notes"),
    _spec(GET_NOTES_TOOL, handle_get_notes, "notes"),
    _spec(DELETE_NOTE_TOOL, handle_delete_note, "notes"),
    _spec(DELETE_ARCHIVED_NOTES_TOOL, handle_delete_archived_notes, "notes"),
    _spec(ARCHIVE_NOTE_TOOL, handle_archive_note, "notes"),
    _spec(UNARCHIVE_NOTE_TOOL, handle_unarchive_note, "notes"),
    _spec(UPDATE_NOTE_TOOL, handle_update_note, "notes"),
    # Recommendations (grouped with reading_list domain)
    _spec(GET_RECOMMENDATIONS_TOOL, handle_get_recommendations, "reading_list"),
    _spec(ADD_RECOMMENDATION_TOOL, handle_add_recommendation, "reading_list"),
    _spec(DELETE_RECOMMENDATION_TOOL, handle_delete_recommendation, "reading_list"),
    # Printing
    _spec(PRINT_DOCUMENT_TOOL, handle_print_document, "printing"),
    _spec(LIST_PRINT_JOBS_TOOL, handle_list_print_jobs, "printing"),
    _spec(CANCEL_PRINT_JOB_TOOL, handle_cancel_print_job, "printing"),
    # Core (models & channels)
    _spec(SET_AI_MODEL_TOOL, handle_set_ai_model, "core"),
    _spec(GET_AI_MODEL_TOOL, handle_get_ai_model, "core"),
    _spec(SEND_CHANNEL_MESSAGE_TOOL, handle_send_channel_message, "core"),
    _spec(LIST_CHANNELS_TOOL, handle_list_channels, "core"),
    # Obsidian Vault
    _spec(VAULT_LIST_FILES_TOOL, handle_vault_list_files, "vault"),
    _spec(VAULT_READ_NOTE_TOOL, handle_vault_read_note, "vault"),
    _spec(VAULT_WRITE_NOTE_TOOL, handle_vault_write_note, "vault"),
    _spec(VAULT_PATCH_NOTE_TOOL, handle_vault_patch_note, "vault"),
    _spec(VAULT_APPEND_NOTE_TOOL, handle_vault_append_note, "vault"),
    _spec(VAULT_SEARCH_TOOL, handle_vault_search, "vault"),
    _spec(VAULT_DELETE_NOTE_TOOL, handle_vault_delete_note, "vault"),
    _spec(VAULT_MOVE_NOTE_TOOL, handle_vault_move_note, "vault"),
    _spec(VAULT_GET_BACKLINKS_TOOL, handle_vault_get_backlinks, "vault"),
    # Anki
    _spec(CREATE_ANKI_DECK_TOOL, handle_create_anki_deck, "anki"),
    _spec(VAULT_EXPORT_ANKI_DECK_TOOL, handle_vault_export_anki_deck, "anki"),
    # iCalendar (grouped with reminders domain)
    _spec(CREATE_ICAL_EVENT_TOOL, handle_create_ical_event, "reminders"),
    _spec(CREATE_ICAL_TODO_TOOL, handle_create_ical_todo, "reminders"),
    _spec(EXPORT_REMINDERS_ICAL_TOOL, handle_export_reminders_ical, "reminders"),
    # Reading Pacer (grouped with reading_list domain)
    _spec(GENERATE_READING_PLAN_TOOL, handle_generate_reading_plan, "reading_list"),
    # PDF Export (grouped with printing domain)
    _spec(EXPORT_PDF_TOOL, handle_export_pdf, "printing"),
    # Core (user preferences)
    _spec(UPDATE_USER_PREFERENCE_TOOL, handle_update_user_preference, "core"),
    # Excel
    _spec(EXCEL_CREATE_WORKBOOK_TOOL, handle_excel_create_workbook, "excel"),
    _spec(EXCEL_READ_RANGE_TOOL, handle_excel_read_range, "excel"),
    _spec(EXCEL_UPDATE_CELLS_TOOL, handle_excel_update_cells, "excel"),
    _spec(EXCEL_MANAGE_SHEET_TOOL, handle_excel_manage_sheet, "excel"),
    _spec(EXCEL_EXPORT_WORKBOOK_TOOL, handle_excel_export_workbook, "excel"),
    _spec(EXCEL_LIST_WORKBOOKS_TOOL, handle_excel_list_workbooks, "excel"),
    # Plex Video
    _spec(GET_PLEX_STATUS_TOOL, handle_get_plex_status, "plex_video"),
    _spec(GET_PLEX_WATCH_HISTORY_TOOL, handle_get_plex_watch_history, "plex_video"),
    _spec(SEARCH_PLEX_VIDEO_TOOL, handle_search_plex_video, "plex_video"),
    _spec(GET_PLEX_VIDEO_DETAILS_TOOL, handle_get_plex_video_details, "plex_video"),
    _spec(GET_PLEX_VIDEO_LIBRARY_STATS_TOOL, handle_get_plex_video_library_stats, "plex_video"),
    # Plex Music
    _spec(SEARCH_PLEX_MUSIC_TOOL, handle_search_plex_music, "plex_music"),
    _spec(GET_PLEX_ALBUM_DETAILS_TOOL, handle_get_plex_album_details, "plex_music"),
    _spec(GET_PLEX_ARTIST_DETAILS_TOOL, handle_get_plex_artist_details, "plex_music"),
    _spec(GET_PLEX_LIBRARY_STATS_TOOL, handle_get_plex_library_stats, "plex_music"),
    _spec(BROWSE_PLEX_DIRECTORY_TOOL, handle_browse_plex_directory, "plex_music"),
    _spec(MANAGE_PLEX_PLAYLIST_TOOL, handle_manage_plex_playlist, "plex_music"),
    _spec(RATE_PLEX_MUSIC_TOOL, handle_rate_plex_music, "plex_music"),
    _spec(UPDATE_PLEX_METADATA_TOOL, handle_update_plex_metadata, "plex_music"),
    _spec(MATCH_PLEX_MEDIA_TOOL, handle_match_plex_media, "plex_music"),
    _spec(GET_PLEX_SONIC_SIMILAR_TOOL, handle_get_plex_sonic_similar, "plex_music"),
    _spec(GET_MUSIC_SUGGESTIONS_TOOL, handle_get_music_suggestions, "plex_music"),
    _spec(ADD_MUSIC_SUGGESTION_TOOL, handle_add_music_suggestion, "plex_music"),
    _spec(DELETE_MUSIC_SUGGESTION_TOOL, handle_delete_music_suggestion, "plex_music"),
)

_SPEC_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


def _decls_for_domain(*domains: str) -> list[types.FunctionDeclaration]:
    domain_set = set(domains)
    return [spec.declaration for spec in TOOL_SPECS if spec.domain in domain_set]


# Derived unified and categorized declarations for Gemini tool scoping
ALL_FUNCTION_DECLARATIONS: list[types.FunctionDeclaration] = [
    spec.declaration for spec in TOOL_SPECS
]

CORE_FUNCTION_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("core")
READING_LIST_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("reading_list")
WATCHLIST_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("watchlist")
REMINDER_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("reminders")
NOTE_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("notes")
PRINTING_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("printing")
VAULT_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("vault")
ANKI_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("anki")
EXCEL_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("excel")
PLEX_VIDEO_DECLARATIONS: list[types.FunctionDeclaration] = _decls_for_domain("plex_video")
PLEX_DECLARATIONS: list[types.FunctionDeclaration] = [
    *PLEX_VIDEO_DECLARATIONS,
    *_decls_for_domain("plex_music"),
]

# Dispatch table mapping tool names to async execution handlers
TOOL_HANDLERS: dict[str, ToolHandler] = {
    spec.name: spec.handler for spec in TOOL_SPECS
}

_DOMAIN_DECLARATIONS: tuple[tuple[str, tuple[types.FunctionDeclaration, ...]], ...] = (
    ("reading_list", tuple(READING_LIST_DECLARATIONS)),
    ("watchlist", (*WATCHLIST_DECLARATIONS, *PLEX_VIDEO_DECLARATIONS)),
    ("reminders", tuple(REMINDER_DECLARATIONS)),
    ("notes", tuple(NOTE_DECLARATIONS)),
    ("printing", tuple(PRINTING_DECLARATIONS)),
    ("vault", tuple(VAULT_DECLARATIONS)),
    ("anki", tuple(ANKI_DECLARATIONS)),
    ("excel", tuple(EXCEL_DECLARATIONS)),
    ("plex", tuple(PLEX_DECLARATIONS)),
)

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
    avoids sending all 71 function declarations.
    """
    if has_attachments or has_history_tool_calls:
        return GENERAL_AI_CHAT_TOOLS if enable_grounding else AI_CHAT_TOOLS

    t = (text or "").lower()

    selected_decls: list[types.FunctionDeclaration] = list(CORE_FUNCTION_DECLARATIONS)
    matched_domains = 0

    for domain_key, decls in _DOMAIN_DECLARATIONS:
        keywords = DOMAIN_TOOL_KEYWORDS.get(domain_key, ())
        if any(k in t for k in keywords):
            selected_decls.extend(decls)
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
        spec = _SPEC_BY_NAME.get(name)
        if spec is not None and spec.handler is handler:
            accepts_context = spec.accepts_context
        else:
            accepts_context = "context" in inspect.signature(handler).parameters

        if accepts_context:
            return await handler(bot, args, user_id, context=context)
        return await handler(bot, args, user_id)
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return f"An error occurred while executing {name}: {str(e)}"
