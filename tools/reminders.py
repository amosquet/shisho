"""
tools/reminders.py - AI Tool definitions and handlers for the Reminders domain.
"""

from google.genai import types

from tools._common import get_cog, parse_bool


SET_REMINDER_TOOL = types.FunctionDeclaration(
    name="set_reminder",
    description="Sets a reminder for the user. Supports natural language times like 'in 5 minutes', 'tomorrow at 3pm', 'next Friday at 10am'.",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "when": types.Schema(
                type=types.Type.STRING,
                description="When to remind the user (e.g. 'in 2 hours', 'tomorrow at 10am', 'Friday at 3pm')",
            ),
            "text": types.Schema(
                type=types.Type.STRING,
                description="The content / message of what to remind the user about",
            ),
            "timezone": types.Schema(
                type=types.Type.STRING,
                description="Optional timezone or abbreviation (e.g. 'US/Eastern', 'jp', 'fr', 'ca', 'US/Central', 'US/Pacific')",
            ),
            "book": types.Schema(
                type=types.Type.STRING,
                description="Optional title, ISBN, or ID of a book on the user's reading list to link this reminder to",
            ),
        },
        required=["when", "text"],
    ),
)

LIST_REMINDERS_TOOL = types.FunctionDeclaration(
    name="list_reminders",
    description="Lists the user's reminders from PocketBase. Can filter by status ('active', 'sent', or 'all').",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "status": types.Schema(
                type=types.Type.STRING,
                description="Status filter: 'active' (default for upcoming reminders), 'sent' (for completed/past reminders), or 'all'",
            ),
            "limit": types.Schema(
                type=types.Type.INTEGER,
                description="Maximum number of reminders to return (optional)",
            ),
            "book": types.Schema(
                type=types.Type.STRING,
                description="Optional book title, ISBN, or ID to filter reminders linked to a specific book",
            ),
        },
    ),
)

DELETE_REMINDER_TOOL = types.FunctionDeclaration(
    name="delete_reminder",
    description="Deletes or cancels an active reminder for the user by reminder text keyword, index number, ID, or 'all' to delete all active reminders.",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="The reminder text keyword, index number, ID, or 'all'",
            ),
        },
        required=["query"],
    ),
)

UPDATE_REMINDER_TOOL = types.FunctionDeclaration(
    name="update_reminder",
    description="Updates or reschedules an existing reminder for the user by reminder ID, index, or text keyword.",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="The reminder text keyword, index number, or ID to update",
            ),
            "when": types.Schema(
                type=types.Type.STRING,
                description="New reminder time (e.g. 'tomorrow at 3pm', 'in 2 hours')",
            ),
            "text": types.Schema(
                type=types.Type.STRING,
                description="New reminder message/text",
            ),
            "timezone": types.Schema(
                type=types.Type.STRING,
                description="Optional timezone (e.g. 'US/Eastern', 'US/Pacific', 'Asia/Tokyo')",
            ),
            "is_sent": types.Schema(
                type=types.Type.BOOLEAN,
                description="Optional flag to mark reminder as sent or active",
            ),
            "book": types.Schema(
                type=types.Type.STRING,
                description="Optional book title, ISBN, or ID to link this reminder to (pass 'none' to unlink)",
            ),
        },
        required=["query"],
    ),
)

BATCH_SET_REMINDERS_TOOL = types.FunctionDeclaration(
    name="batch_set_reminders",
    description="Schedules multiple reminders at once in PocketBase. Ideal for reading plans, study schedules, or multi-step tasks in a single tool call.",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "reminders": types.Schema(
                type=types.Type.ARRAY,
                description="List of reminder objects to schedule.",
                items=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "when": types.Schema(
                            type=types.Type.STRING,
                            description="When to remind the user (e.g. '2026-09-10 20:00', 'tomorrow at 8pm', 'Friday at 10am').",
                        ),
                        "text": types.Schema(
                            type=types.Type.STRING,
                            description="The reminder content or reading target (e.g. '📖 Read Dune: pp. 1–25').",
                        ),
                        "book": types.Schema(
                            type=types.Type.STRING,
                            description="Optional book title, ISBN, or ID to link this reminder to.",
                        ),
                    },
                    required=["when", "text"],
                ),
            ),
            "timezone": types.Schema(
                type=types.Type.STRING,
                description="Optional user timezone or abbreviation (e.g. 'US/Eastern', 'US/Pacific', 'Asia/Tokyo', 'est', 'pst').",
            ),
        },
        required=["reminders"],
    ),
)



async def handle_set_reminder(bot, args: dict, user_id: str) -> str:
    """Handler for the set_reminder AI tool."""
    reminders_cog, err = get_cog(bot, "Reminders")
    if err:
        return err
    when = str(args.get("when") or args.get("time") or args.get("remind_at") or "").strip()
    text = str(args.get("text") or args.get("reminder_text") or args.get("message") or "").strip()
    tz = str(args.get("timezone") or args.get("tz") or "").strip()
    book = str(args.get("book") or "").strip() or None
    if not when or not text:
        return "Error: 'when' and 'text' are required for a reminder."
    res = await reminders_cog.add_reminder(
        user_id, when, text, for_discord=True, user_tz=tz or None, book=book
    )
    return res


async def handle_list_reminders(bot, args: dict, user_id: str) -> str:
    """Handler for the list_reminders AI tool."""
    reminders_cog, err = get_cog(bot, "Reminders")
    if err:
        return err
    raw_status = args.get("status") or args.get("filter")
    status = str(raw_status).strip().lower() if raw_status is not None else "active"
    limit = args.get("limit")
    if isinstance(limit, str) and limit.isdigit():
        limit = int(limit)
    elif not isinstance(limit, int):
        limit = None
    book = str(args.get("book") or "").strip() or None
    res = await reminders_cog.get_reminders_text(user_id, for_discord=False, status=status, limit=limit, book=book)
    return res or "No reminders found."


async def handle_delete_reminder(bot, args: dict, user_id: str) -> str:
    """Handler for the delete_reminder AI tool."""
    reminders_cog, err = get_cog(bot, "Reminders")
    if err:
        return err
    query = str(args.get("query") or args.get("reminder") or args.get("id") or "").strip()
    if not query:
        return "Error: Reminder text, index, ID, or 'all' is required."
    res = await reminders_cog.delete_reminder(user_id, query)
    return res


async def handle_update_reminder(bot, args: dict, user_id: str) -> str:
    """Handler for the update_reminder AI tool."""
    reminders_cog, err = get_cog(bot, "Reminders")
    if err:
        return err
    query = str(args.get("query") or args.get("reminder") or args.get("id") or "").strip()
    if not query:
        return "Error: Reminder text, index, or ID is required."
    when = args.get("when") or args.get("time") or args.get("remind_at")
    when_str = str(when).strip() if when is not None else None
    text = args.get("text") or args.get("reminder_text") or args.get("message")
    text_str = str(text).strip() if text is not None else None
    tz = args.get("timezone") or args.get("tz")
    tz_str = str(tz).strip() if tz is not None else None
    book = args.get("book")
    book_str = str(book).strip() if book is not None else None
    raw_is_sent = args.get("is_sent")
    is_sent = parse_bool(raw_is_sent) if raw_is_sent is not None else None

    return await reminders_cog.update_reminder(
        user_id,
        reminder_id_or_query=query,
        when=when_str,
        text=text_str,
        user_tz=tz_str,
        is_sent=is_sent,
        book=book_str,
    )


async def handle_batch_set_reminders(bot, args: dict, user_id: str) -> str:
    """Handler for the batch_set_reminders AI tool."""
    reminders_cog, err = get_cog(bot, "Reminders")
    if err:
        return err

    raw_reminders = args.get("reminders")
    if not raw_reminders or not isinstance(raw_reminders, list):
        return "Error: 'reminders' must be a non-empty list of reminder items."

    tz = str(args.get("timezone") or args.get("tz") or "").strip()
    return await reminders_cog.add_reminders_batch(
        user_id=user_id,
        reminders=raw_reminders,
        user_tz=tz or None,
        for_discord=True,
    )


