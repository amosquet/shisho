"""Discord account-linking authentication endpoints (PIN request, link, unlink)."""

import secrets
import time
from typing import Any, Callable

import aiohttp.web
import sentry_sdk

from utils.db import get_pb_client, run_in_executor, validate_pb_token

from .middleware import RateLimiter, require_pb_auth


def cleanup_pending_pins(pending_pins: dict[str, dict[str, Any]], now: float | None = None) -> int:
    """Remove expired Discord link PINs in place and return the count removed."""
    ts = time.time() if now is None else now
    expired_pins = [
        did for did, data in pending_pins.items()
        if ts > data.get("expires_at", 0)
    ]
    for did in expired_pins:
        del pending_pins[did]
    return len(expired_pins)


async def handle_request_pin(
    request: aiohttp.web.Request,
    *,
    bot: Any,
    pending_pins: dict[str, dict[str, Any]],
    rate_limiter: RateLimiter,
    validator: Callable[[str], Any] = validate_pb_token,
) -> aiohttp.web.Response:
    user_record, error_response = await require_pb_auth(
        request, rate_limiter, validator=validator
    )
    if error_response is not None:
        return error_response

    try:
        data = await request.json()
        discord_id = data.get("discord_id")
        if not discord_id:
            return aiohttp.web.json_response({"error": "Missing discord_id"}, status=400)

        try:
            user = await bot.fetch_user(int(discord_id))
        except Exception:
            return aiohttp.web.json_response(
                {"error": "Invalid discord_id or bot cannot access user"},
                status=400,
            )

        pin = f"{100000 + secrets.randbelow(900000)}"
        pending_pins[discord_id] = {
            "pin": pin,
            "expires_at": time.time() + 300,
            "attempts": 0,
        }

        await user.send(
            f"Your Shisho Discord link PIN is: **{pin}**. This PIN expires in 5 minutes."
        )
        return aiohttp.web.json_response({"message": "PIN sent via DM"})
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response({"error": "An internal error occurred"}, status=500)


async def handle_link_discord(
    request: aiohttp.web.Request,
    *,
    bot: Any,
    pending_pins: dict[str, dict[str, Any]],
    rate_limiter: RateLimiter,
    get_pb: Callable[[], Any] = get_pb_client,
    validator: Callable[[str], Any] = validate_pb_token,
) -> aiohttp.web.Response:
    user_record, error_response = await require_pb_auth(
        request, rate_limiter, validator=validator
    )
    if error_response is not None:
        return error_response

    try:
        data = await request.json()
        discord_id = data.get("discord_id")
        pin = data.get("pin")

        if not discord_id or not pin:
            return aiohttp.web.json_response({"error": "Missing discord_id or pin"}, status=400)

        # Derive pb_user_id from the validated token — not from the request body
        pb_user_id = user_record.id

        pending = pending_pins.get(discord_id)
        if not pending:
            return aiohttp.web.json_response(
                {"error": "No pending PIN found for this user"},
                status=400,
            )

        if time.time() > pending["expires_at"]:
            del pending_pins[discord_id]
            return aiohttp.web.json_response({"error": "PIN expired"}, status=400)

        if pending["pin"] != pin:
            pending["attempts"] = pending.get("attempts", 0) + 1
            if pending["attempts"] >= 5:
                del pending_pins[discord_id]
                return aiohttp.web.json_response(
                    {"error": "Too many failed attempts. PIN invalidated."},
                    status=400,
                )
            return aiohttp.web.json_response({"error": "Invalid PIN"}, status=400)

        del pending_pins[discord_id]

        def _update():
            pb = get_pb()
            pb.collection("shisho_users").update(pb_user_id, {"discord_id": str(discord_id)})

        await run_in_executor(_update)

        try:
            user = await bot.fetch_user(int(discord_id))
            await user.send(
                "Your Discord account has been successfully linked to your Shisho app! "
                "You will now receive reminders and can manage your notes here."
            )
        except Exception:
            pass

        return aiohttp.web.json_response({"success": True})
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response({"error": "An internal error occurred"}, status=500)


async def handle_unlink_discord(
    request: aiohttp.web.Request,
    *,
    bot: Any,
    rate_limiter: RateLimiter,
    get_pb: Callable[[], Any] = get_pb_client,
    validator: Callable[[str], Any] = validate_pb_token,
) -> aiohttp.web.Response:
    user_record, error_response = await require_pb_auth(
        request, rate_limiter, validator=validator
    )
    if error_response is not None:
        return error_response

    try:
        # Derive pb_user_id from the validated token — caller can only unlink themselves
        pb_user_id = user_record.id

        def _update():
            pb = get_pb()
            user = pb.collection("shisho_users").get_one(pb_user_id)
            discord_id = getattr(user, "discord_id", None)
            pb.collection("shisho_users").update(pb_user_id, {"discord_id": ""})
            return discord_id

        discord_id = await run_in_executor(_update)

        if discord_id:
            try:
                user = await bot.fetch_user(int(discord_id))
                await user.send("Your Discord account has been disconnected from your Shisho app.")
            except Exception:
                pass

        return aiohttp.web.json_response({"success": True})
    except Exception as e:
        sentry_sdk.capture_exception(e)
        return aiohttp.web.json_response({"error": "An internal error occurred"}, status=500)
