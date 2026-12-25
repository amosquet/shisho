import asyncio
import os
import random
import shutil
import traceback
from pathlib import Path

import aiohttp
import discord
import sentry_sdk
from discord.ext import commands
from discord import app_commands
from dotenv import load_dotenv

from utils.discord_helpers import is_user_authorized

# Load environment variables
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
_raw_owner_id = os.getenv("OWNER_ID", "0")
OWNER_ID = int(_raw_owner_id) if _raw_owner_id.isdigit() else 0

def _sentry_before_send(event: dict, hint: dict) -> dict | None:
    """Drop expected transient Discord gateway reconnect log errors."""
    log_record = hint.get("log_record")
    logger_name = (
        getattr(log_record, "name", None)
        if log_record is not None
        else event.get("logger")
    )
    if logger_name == "discord.client":
        if log_record is not None:
            log_msg = log_record.getMessage()
        else:
            logentry = event.get("logentry") or {}
            log_msg = (
                logentry.get("formatted")
                or logentry.get("message")
                or event.get("message")
                or ""
            )
        if "Attempting a reconnect" in str(log_msg):
            exc_info = hint.get("exc_info")
            exc = exc_info[1] if exc_info and len(exc_info) >= 2 else None
            if exc is None or isinstance(
                exc,
                (
                    aiohttp.ClientError,
                    asyncio.TimeoutError,
                    TimeoutError,
                    ConnectionError,
                    OSError,
                ),
            ):
                return None
    return event


# Initialise Sentry
SENTRY_DSN = os.getenv("SENTRY_DSN")
if SENTRY_DSN and SENTRY_DSN.startswith(("http://", "https://")):
    try:
        sentry_sdk.init(
            dsn=SENTRY_DSN,
            # Set traces_sample_rate to 1.0 to capture 100%
            # of transactions for performance monitoring.
            traces_sample_rate=1.0,
            # Set profiles_sample_rate to 1.0 to capture 100%
            # of transactions for profiling.
            profiles_sample_rate=1.0,
            before_send=_sentry_before_send,
        )
    except Exception as e:
        print(f"Failed to initialize Sentry: {e}")


def ensure_data_dir() -> str:
    """Ensure data directory exists and migrate legacy root JSON files if present."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(base_dir, "data")
    os.makedirs(data_dir, exist_ok=True)

    legacy_files = ["announcements.json", "book_cache.json", "notified_books.json"]
    for filename in legacy_files:
        old_path = os.path.join(base_dir, filename)
        new_path = os.path.join(data_dir, filename)
        if os.path.exists(old_path) and not os.path.exists(new_path):
            try:
                shutil.move(old_path, new_path)
                print(f"Migrated legacy file {old_path} -> {new_path}")
            except Exception as e:
                print(f"Failed to migrate {old_path} to {new_path}: {e}")
    return data_dir



async def is_authorised_interaction_check(interaction: discord.Interaction) -> bool:
    cog = getattr(interaction.command, "binding", None) if interaction.command else None
    cog_name = getattr(cog, "__cog_name__", "") if cog else ""
    return is_user_authorized(interaction.user.id, cog_name)


async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        print(
            f"Permission denied for user {interaction.user} (ID: {interaction.user.id}) "
            f"on command: {interaction.command.name if interaction.command else 'Unknown'}"
        )
        responses = [
            "Nice try!",
            "Access Denied!",
            "Not today, my friend.",
            "You're not on the list. *adjusts sunglasses*",
            "Error 403: Too much ambition, not enough permissions.",
            "*Shisho shakes its head in disapproval.*",
            "Only the chosen ones can do that.",
        ]
        msg = random.choice(responses)
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return

    # For all other errors, capture them in Sentry
    traceback.print_exception(type(error), error, error.__traceback__)
    sentry_sdk.capture_exception(error)

    # Notify the user
    msg = (
        f"An error occurred in `{interaction.command.name if interaction.command else 'Unknown'}`. "
        "The developers have been notified."
    )
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


class ShishoBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # Required for message parsing in listeners like notifications
        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None,
            owner_id=OWNER_ID if OWNER_ID else None,
        )
        self.tree.interaction_check = is_authorised_interaction_check
        self.tree.on_error = on_app_command_error
        self.disconnect_time = None
        self.is_first_ready = True

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        if isinstance(error, (commands.NotOwner, commands.CheckFailure)):
            print(
                f"Prefix permission denied for user {ctx.author} (ID: {ctx.author.id}) "
                f"on command: {ctx.command.name if ctx.command else 'Unknown'}"
            )
            return
        if isinstance(error, commands.CommandNotFound):
            return
        traceback.print_exception(type(error), error, error.__traceback__)
        sentry_sdk.capture_exception(error)

    async def on_error(self, event_method: str, *args, **kwargs):
        traceback.print_exc()
        sentry_sdk.capture_exception()

    def _format_duration(self, duration_seconds: int) -> str:
        hours, remainder = divmod(duration_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        
        parts = []
        if hours > 0:
            parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
        if minutes > 0:
            parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
        if seconds > 0 or not parts:
            parts.append(f"{seconds} second{'s' if seconds != 1 else ''}")
            
        return ", ".join(parts)

    async def _notify_reconnect(self):
        if not OWNER_ID:
            return
            
        try:
            owner = await self.fetch_user(OWNER_ID)
            if not owner:
                return

            if self.disconnect_time:
                duration = discord.utils.utcnow() - self.disconnect_time
                duration_seconds = int(duration.total_seconds())
                self.disconnect_time = None
                
                if duration_seconds > 5:
                    duration_str = self._format_duration(duration_seconds)
                    await owner.send(f"ししょ is back from a service interruption that lasted {duration_str}.")
        except Exception as e:
            print(f"Could not send reconnect message to owner: {e}")

    async def setup_hook(self):
        # Ensure data directory exists and legacy files are migrated
        ensure_data_dir()

        # Load extensions (cogs) deterministically relative to main.py
        cogs_dir = Path(__file__).resolve().parent / "cogs"
        for entry in sorted(cogs_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file() and entry.suffix == ".py" and entry.name != "__init__.py":
                try:
                    await self.load_extension(f"cogs.{entry.stem}")
                    print(f"Loaded extension: {entry.name}")
                except Exception as e:
                    print(f"Failed to load extension {entry.name}: {e}")
                    sentry_sdk.capture_exception(e)
                    
        # Sync the app commands
        await self.tree.sync()
        print("Application commands synced.")

    async def on_disconnect(self):
        if self.disconnect_time is None:
            self.disconnect_time = discord.utils.utcnow()
        print("Bot disconnected. Recorded disconnect time.")

    async def on_resumed(self):
        print("Bot session resumed.")
        await self._notify_reconnect()

    async def on_ready(self):
        if self.user:
            print(f"Logged in as {self.user} (ID: {self.user.id})")
        else:
            print("Logged in, but user information is unavailable.")
        print("------")
        
        if self.is_first_ready:
            self.is_first_ready = False
            if OWNER_ID:
                try:
                    owner = await self.fetch_user(OWNER_ID)
                    if owner:
                        await owner.send("ししょ is online and ready")
                except Exception as e:
                    print(f"Could not send startup message to owner: {e}")
        else:
            await self._notify_reconnect()


async def main():
    if not TOKEN:
        print("Error: DISCORD_TOKEN not found in environment variables.")
        print("Please copy .env.example to .env and fill in your tokens.")
        return
    try:
        from sentry_sdk.integrations.asyncio import enable_asyncio_integration

        enable_asyncio_integration(task_spans=False)
    except Exception as e:
        print(f"Failed to enable Sentry asyncio integration: {e}")
    bot = ShishoBot()
    async with bot:
        await bot.start(TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
