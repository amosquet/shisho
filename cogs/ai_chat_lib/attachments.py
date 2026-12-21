"""MIME classification, attachment caching/staging, Excel ingestion, and message part extraction."""

import asyncio
import mimetypes
import os
import re
from collections.abc import Awaitable, Callable

import discord
import sentry_sdk
from google.genai import types

from utils.excel_manager import get_excel_dir, get_workbook_summary
from utils.gemini_files import get_gemini_file_cache, stage_or_inline_part

MAX_EXCEL_BYTES = 25 * 1024 * 1024

EXCEL_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

AUDIO_EXT_MAP = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".mp3": "audio/mp3",
    ".mpeg": "audio/mpeg",
    ".wav": "audio/wav",
    ".wave": "audio/wav",
    ".m4a": "audio/m4a",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".weba": "audio/webm",
}

IMAGE_EXT_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".gif": "image/gif",
}

DOCUMENT_CONTENT_TYPES = (
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/html",
    "text/xml",
    "application/json",
    "text/tab-separated-values",
)

DOCUMENT_EXT_MAP = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".html": "text/html",
    ".htm": "text/html",
    ".xml": "text/xml",
    ".py": "text/plain",
    ".js": "text/plain",
    ".ts": "text/plain",
    ".c": "text/plain",
    ".cpp": "text/plain",
    ".h": "text/plain",
    ".java": "text/plain",
    ".go": "text/plain",
    ".rs": "text/plain",
    ".sh": "text/plain",
    ".yaml": "text/plain",
    ".yml": "text/plain",
    ".css": "text/plain",
}

EXCEL_CONTENT_TYPES = (
    EXCEL_MIME_TYPE,
    "application/wps-office.xlsx",
)


def get_audio_mime(filename: str, content_type: str | None = None) -> str | None:
    if content_type and content_type.startswith("audio/"):
        return content_type
    ext = os.path.splitext(filename.lower())[1]
    if ext in AUDIO_EXT_MAP:
        return AUDIO_EXT_MAP[ext]
    mime, _ = mimetypes.guess_type(filename)
    if mime and mime.startswith("audio/"):
        return mime
    return None


def get_image_mime(filename: str, content_type: str | None = None) -> str | None:
    if content_type and content_type.startswith("image/"):
        return content_type
    ext = os.path.splitext(filename.lower())[1]
    if ext in IMAGE_EXT_MAP:
        return IMAGE_EXT_MAP[ext]
    mime, _ = mimetypes.guess_type(filename)
    if mime and mime.startswith("image/"):
        return mime
    return None


def get_document_mime(filename: str, content_type: str | None = None) -> str | None:
    if content_type:
        ct = content_type.lower().split(";")[0].strip()
        if ct in DOCUMENT_CONTENT_TYPES or ct.startswith("text/"):
            return ct
    ext = os.path.splitext(filename.lower())[1]
    if ext in DOCUMENT_EXT_MAP:
        return DOCUMENT_EXT_MAP[ext]
    mime, _ = mimetypes.guess_type(filename)
    if mime and (
        mime == "application/pdf"
        or mime.startswith("text/")
        or mime == "application/json"
    ):
        return mime
    return None


def get_excel_mime(filename: str, content_type: str | None = None) -> str | None:
    if content_type:
        ct = content_type.lower().split(";")[0].strip()
        if ct in EXCEL_CONTENT_TYPES:
            return EXCEL_MIME_TYPE
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".xlsx":
        return EXCEL_MIME_TYPE
    mime, _ = mimetypes.guess_type(filename)
    if mime == EXCEL_MIME_TYPE:
        return mime
    return None


def is_excel_attachment(filename: str, content_type: str | None = None) -> bool:
    return get_excel_mime(filename, content_type) is not None


def detect_media_mime(filename: str, content_type: str | None = None) -> str | None:
    """Return the first supported non-Excel media MIME type (document, image, audio)."""
    return (
        get_document_mime(filename, content_type)
        or get_image_mime(filename, content_type)
        or get_audio_mime(filename, content_type)
    )


def classify_message_attachments(attachments) -> dict[str, bool]:
    """Summarize which attachment categories are present on a collection of attachments."""
    atts = list(attachments or [])
    return {
        "has_audio": any(get_audio_mime(a.filename, a.content_type) for a in atts),
        "has_image": any(get_image_mime(a.filename, a.content_type) for a in atts),
        "has_document": any(
            get_document_mime(a.filename, a.content_type) for a in atts
        ),
        "has_excel": any(get_excel_mime(a.filename, a.content_type) for a in atts),
        "has_any": bool(atts),
    }


async def read_attachment_bytes(att: discord.Attachment) -> bytes:
    """Read attachment bytes, caching them on the attachment instance to avoid duplicate downloads."""
    cached = getattr(att, "_cached_bytes", None)
    if isinstance(cached, bytes):
        return cached
    raw = await att.read()
    try:
        att._cached_bytes = raw
    except Exception:
        pass
    return raw


async def stage_attachment_part(
    client,
    att: discord.Attachment,
    *,
    mime_type: str | None,
    attachments_out: list[dict] | None = None,
    force_stage: bool = False,
    label: str = "attachment",
    record_octet_stream: bool = False,
    capture_errors: bool = True,
) -> types.Part | None:
    """Read, optionally record in attachments_out, and stage/inline an attachment as a Gemini Part."""
    effective_mime = mime_type or ("application/octet-stream" if record_octet_stream else None)
    if not effective_mime:
        return None
    try:
        raw_bytes = await read_attachment_bytes(att)
        if not raw_bytes:
            return None
        if attachments_out is not None:
            attachments_out.append(
                {
                    "filename": att.filename,
                    "bytes": raw_bytes,
                    "content_type": effective_mime,
                }
            )
        if effective_mime == "application/octet-stream":
            return None
        return await stage_or_inline_part(
            client,
            filename=att.filename,
            file_bytes=raw_bytes,
            mime_type=effective_mime,
            attachment_id=getattr(att, "id", None),
            force_stage=force_stage,
        )
    except Exception as e:
        print(f"Failed to read {label} {att.filename}: {e}")
        if capture_errors:
            sentry_sdk.capture_exception(e)
        return None


async def _ingest_excel_attachment(
    att: discord.Attachment,
    excel_mime: str,
    attachments_out: list[dict] | None = None,
) -> types.Part | None:
    """Validate, save to data/excel/, and summarize an attached .xlsx workbook."""
    att_size = getattr(att, "size", None)
    if att_size is not None and att_size > MAX_EXCEL_BYTES:
        print(
            f"Excel attachment '{att.filename}' exceeds 25 MB limit ({att_size} bytes). Skipping."
        )
        return None

    try:
        raw_bytes = await read_attachment_bytes(att)
    except Exception as e:
        print(f"Failed to read excel attachment {att.filename}: {e}")
        sentry_sdk.capture_exception(e)
        return None

    if not raw_bytes:
        print(f"Excel attachment '{att.filename}' is empty. Skipping.")
        return None

    if len(raw_bytes) > MAX_EXCEL_BYTES:
        print(
            f"Excel attachment '{att.filename}' exceeds 25 MB limit ({len(raw_bytes)} bytes). Skipping."
        )
        return None

    if not raw_bytes.startswith(b"PK\x03\x04"):
        print(
            f"Attachment '{att.filename}' is not a valid OpenXML archive (missing PK zip header). Skipping."
        )
        return None

    safe_name = os.path.basename(att.filename or "").strip() or "spreadsheet.xlsx"
    safe_name = (
        safe_name.replace("/", "").replace("\\", "").replace("\0", "").strip()
    )
    if not safe_name.lower().endswith(".xlsx"):
        safe_name += ".xlsx"

    save_path = get_excel_dir() / safe_name
    try:
        save_path.write_bytes(raw_bytes)
    except Exception as e:
        print(f"Failed to save excel attachment {safe_name}: {e}")
        sentry_sdk.capture_exception(e)
        return None

    if attachments_out is not None:
        attachments_out.append(
            {
                "filename": safe_name,
                "bytes": raw_bytes,
                "content_type": excel_mime,
            }
        )

    try:
        summary = await asyncio.to_thread(get_workbook_summary, save_path)
        return types.Part.from_text(text=summary)
    except Exception as e:
        print(f"Failed to generate summary for {safe_name}: {e}")
        sentry_sdk.capture_exception(e)
        return types.Part.from_text(
            text=(
                f"[Attached Excel spreadsheet: `{safe_name}` (stored in data/excel/{safe_name})]\n"
                f"*Note: Could not parse workbook metadata: {e}*"
            )
        )


def _extract_embed_texts(message: discord.Message) -> list[str]:
    embed_texts: list[str] = []
    for embed in getattr(message, "embeds", []):
        if not embed:
            continue
        e_parts = []
        if getattr(embed, "title", None):
            e_parts.append(f"Title: {embed.title}")
        if getattr(embed, "description", None):
            e_parts.append(f"Description: {embed.description}")
        for field in getattr(embed, "fields", []):
            e_parts.append(f"{field.name}: {field.value}")
        if e_parts:
            embed_texts.append("\n".join(e_parts))
    return embed_texts


def _format_other_mentions(message: discord.Message, bot_user) -> str | None:
    if not (hasattr(message, "mentions") and message.mentions):
        return None
    bot_id = getattr(bot_user, "id", None) if bot_user else None
    other_mentions = [
        m for m in message.mentions if bot_id is None or m.id != bot_id
    ]
    if not other_mentions:
        return None
    mention_info = ", ".join(
        f"@{getattr(m, 'name', 'User')} (ID: {getattr(m, 'id', 'unknown')})"
        for m in other_mentions
    )
    return f"[Context - Mentioned Discord Users: {mention_info}]"


async def extract_message_parts(
    client,
    bot_user,
    message: discord.Message,
    *,
    is_prefix: bool = False,
    attachments_out: list[dict] | None = None,
    force_stage: bool = False,
    mention_stripper: Callable[[str, discord.Message, object], str] | None = None,
) -> list[types.Part]:
    """Convert a Discord message (text, attachments, embeds, mentions) into Gemini Parts."""
    parts: list[types.Part] = []

    content = message.clean_content.strip()
    if is_prefix or re.match(r"^!ask\b", content, re.IGNORECASE):
        content = re.sub(r"^!ask\s*", "", content, flags=re.IGNORECASE).strip()

    if mention_stripper is not None:
        content = mention_stripper(content, message, bot_user)

    for att in getattr(message, "attachments", []):
        att_id = getattr(att, "id", None)

        excel_mime = get_excel_mime(att.filename, getattr(att, "content_type", None))
        if excel_mime:
            part = await _ingest_excel_attachment(
                att, excel_mime, attachments_out=attachments_out
            )
            if part is not None:
                parts.append(part)
            continue

        # Reuse cached staged URI before downloading bytes when we don't need raw bytes.
        if force_stage and attachments_out is None and att_id is not None:
            cached = get_gemini_file_cache().get(f"att_{att_id}")
            if cached and cached.get("uri"):
                target_mime = cached.get("mime_type") or detect_media_mime(
                    att.filename, att.content_type
                )
                if target_mime:
                    parts.append(
                        types.Part.from_uri(
                            file_uri=cached["uri"], mime_type=target_mime
                        )
                    )
                    continue

        classified = (
            ("audio attachment", get_audio_mime(att.filename, att.content_type)),
            ("image attachment", get_image_mime(att.filename, att.content_type)),
            ("document attachment", get_document_mime(att.filename, att.content_type)),
        )
        matched = False
        for label, mime in classified:
            if mime:
                matched = True
                part = await stage_attachment_part(
                    client,
                    att,
                    mime_type=mime,
                    attachments_out=attachments_out,
                    force_stage=force_stage,
                    label=label,
                )
                if part is not None:
                    parts.append(part)
                break

        if not matched:
            await stage_attachment_part(
                client,
                att,
                mime_type=att.content_type or "application/octet-stream",
                attachments_out=attachments_out,
                force_stage=force_stage,
                label="attachment",
                record_octet_stream=True,
                capture_errors=False,
            )

    combined_text = content
    embed_texts = _extract_embed_texts(message)
    if embed_texts:
        embeds_block = "[Embed Content:\n" + "\n---\n".join(embed_texts) + "]"
        combined_text = f"{combined_text}\n{embeds_block}" if combined_text else embeds_block

    mention_block = _format_other_mentions(message, bot_user)
    if mention_block:
        combined_text = f"{combined_text}\n{mention_block}" if combined_text else mention_block

    if combined_text:
        parts.append(types.Part.from_text(text=combined_text))

    return parts


async def extract_attachments_from_message(
    message: discord.Message | None,
) -> list[dict]:
    """Extract all valid attachments from a single Discord message."""
    if not message:
        return []
    results: list[dict] = []
    for att in getattr(message, "attachments", []):
        try:
            raw_bytes = await read_attachment_bytes(att)
            if not raw_bytes:
                continue
            ctype = (
                att.content_type
                or get_excel_mime(att.filename, None)
                or detect_media_mime(att.filename, None)
                or "application/octet-stream"
            )
            results.append(
                {
                    "filename": att.filename,
                    "bytes": raw_bytes,
                    "content_type": ctype,
                    "size": len(raw_bytes),
                    "message_id": getattr(message, "id", None),
                }
            )
        except Exception as e:
            print(f"Failed to read attachment {getattr(att, 'filename', '')}: {e}")
            sentry_sdk.capture_exception(e)
    return results


async def gather_context_attachments(
    *,
    bot=None,
    current_message: discord.Message | None = None,
    referenced_message: discord.Message | None = None,
    channel: discord.abc.Messageable | None = None,
    explicit_attachments: list[dict] | None = None,
    history_limit: int = 15,
    cached_history: list[discord.Message] | None = None,
    resolve_ref: Callable[..., Awaitable[discord.Message | None]] | None = None,
) -> dict[str, list[dict]]:
    """
    Gather attachments prioritized by recency and relevance:
    current -> reply -> history (newest first), deduplicated by (filename, byte length).
    """
    current_attachments: list[dict] = []
    reply_attachments: list[dict] = []
    history_attachments: list[dict] = []

    if explicit_attachments:
        current_attachments.extend(explicit_attachments)
    elif current_message:
        current_attachments = await extract_attachments_from_message(current_message)

    ref_msg = referenced_message
    if not ref_msg and current_message and resolve_ref is not None:
        ref_msg = await resolve_ref(
            bot,
            current_message,
            channel=channel,
            require_attr="attachments",
        )

    if ref_msg:
        reply_attachments = await extract_attachments_from_message(ref_msg)

    excluded_ids = set()
    if current_message and getattr(current_message, "id", None):
        excluded_ids.add(current_message.id)
    if ref_msg and getattr(ref_msg, "id", None):
        excluded_ids.add(ref_msg.id)

    target_channel = channel or getattr(current_message, "channel", None)
    history_source = cached_history
    if history_source is None and target_channel and hasattr(target_channel, "history"):
        try:
            history_source = [m async for m in target_channel.history(limit=history_limit)]
        except Exception as e:
            print(f"Could not gather history attachments: {e}")
            history_source = []

    for h_msg in history_source or []:
        if getattr(h_msg, "id", None) in excluded_ids:
            continue
        if getattr(h_msg.author, "bot", False):
            continue
        if getattr(h_msg, "attachments", None):
            msg_atts = await extract_attachments_from_message(h_msg)
            for att in msg_atts:
                history_attachments.append(att)
                if len(history_attachments) >= 10:
                    break
        if len(history_attachments) >= 10:
            break

    seen_keys = set()
    combined: list[dict] = []
    for att in current_attachments + reply_attachments + history_attachments:
        key = (att.get("filename"), len(att.get("bytes") or b""))
        if key not in seen_keys:
            seen_keys.add(key)
            combined.append(att)

    return {
        "current_attachments": current_attachments,
        "reply_attachments": reply_attachments,
        "history_attachments": history_attachments,
        "attachments": combined,
    }
