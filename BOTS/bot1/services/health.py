"""Bot 1 module: `bot1.services.health`."""
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.exceptions import TelegramRetryAfter
import asyncio
from datetime import datetime
import traceback
from aiogram import types

from bot1.config import OWNER_ID, TZ, bot, health_stats, logger, now_local
from bot1.database import connect_db, db

_BACKOFF_BASE = 1


_BACKOFF_MAX = 16


_MAX_HEAL_RETRIES = 5


_last_owner_alert: dict = {}


_NOTIFY_COOLDOWNS = {"WARNING": 1800, "ERROR": 600, "CRITICAL": 120}


async def notify_owner(error_type: str, error_msg: str, severity: str = "CRITICAL", auto_healed: bool = False):
    """Instantly notify owner of errors via Telegram with full context.

    Severity levels: WARNING | ERROR | CRITICAL
    Duplicate alerts of the same type+severity are suppressed within the cooldown window.
    """
    try:
        # --- Cooldown / deduplication ---
        cooldown = _NOTIFY_COOLDOWNS.get(severity, 600)
        alert_key = f"{severity}:{error_type}"
        last_sent = _last_owner_alert.get(alert_key)
        if last_sent:
            elapsed = (datetime.now(TZ) - last_sent).total_seconds()
            if elapsed < cooldown:
                logger.debug(f"[notify_owner] Suppressing {severity} alert '{error_type}' ({cooldown - elapsed:.0f}s left)")
                return
        _last_owner_alert[alert_key] = datetime.now(TZ)
        # --- end cooldown ---

        health_stats["owner_notified"] += 1

        emoji_map = {"CRITICAL": "🔴", "ERROR": "🟠", "WARNING": "🟡"}
        emoji = emoji_map.get(severity, "🟡")
        heal_status = "✅ AUTO-HEALED" if auto_healed else "❌ MANUAL FIX NEEDED"

        now_tz = datetime.now(TZ)
        uptime = now_tz - health_stats["bot_start_time"]
        hours = int(uptime.total_seconds() // 3600)
        minutes = int((uptime.total_seconds() % 3600) // 60)

        # Truncate error for Telegram (4096 char limit)
        safe_error = str(error_msg)[:600].replace("`", "'")

        notification = (
            f"{emoji} **BOT 1 — HEALTH ALERT**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"**Severity:** `{severity}`\n"
            f"**Type:** `{error_type}`\n"
            f"**Status:** {heal_status}\n\n"
            f"**Error Details:**\n"
            f"```\n{safe_error}\n```\n\n"
            f"**Bot Statistics:**\n"
            f"• Uptime: {hours}h {minutes}m\n"
            f"• Errors Caught: {health_stats['errors_caught']}\n"
            f"• Auto-Healed: {health_stats['auto_healed']}\n"
            f"• Owner Alerts: {health_stats['owner_notified']}\n"
            f"• DB Reconnects: {health_stats['db_reconnects']}\n\n"
            f"**Timestamp:** {now_tz.strftime('%B %d, %Y — %I:%M:%S %p %Z')}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🤖 MSA NODE Bot 1 — Health Monitor"
        )

        await bot.send_message(OWNER_ID, notification, parse_mode=ParseMode.MARKDOWN)
        logger.info(f"📢 Owner notified of {severity}: {error_type}")

    except TelegramRetryAfter as e:
        logger.info(f"[notify_owner] Flood control ({e.retry_after}s) — alert '{error_type}' skipped (cooldown will retry)")
    except Exception as e:
        logger.error(f"❌ Failed to notify owner: {e}")


async def auto_heal(error_type: str, error: Exception, context: dict[str, object] | None = None) -> bool:
    """Attempt automatic healing with exponential backoff retry.

    Returns True if healing succeeded.
    """
    error_str = str(error).lower()
    _ = traceback.format_exc()

    for attempt in range(1, _MAX_HEAL_RETRIES + 1):
        wait = min(_BACKOFF_BASE * (2 ** (attempt - 1)), _BACKOFF_MAX)
        try:
            logger.warning(f"🏥 Auto-heal attempt {attempt}/{_MAX_HEAL_RETRIES} for: {error_type}")

            # ── Database / MongoDB ──────────────────────────────────
            if any(k in error_str for k in ("mongo", "database", "pymongo", "serverselection", "autoreconnect", "networktimeout", "connectionfailure")):
                logger.info("🔌 Attempting database auto-heal & reconnection...")
                if connect_db(is_reconnect=True):
                    logger.info("✅ Database connection restored & collections rebound!")
                    health_stats["auto_healed"] += 1
                    return True

            # ── Telegram FloodWait / RetryAfter ─────────────────────
            if isinstance(error, TelegramRetryAfter):
                retry_after = getattr(error, 'retry_after', 30) + 1
                logger.info(f"⏳ Telegram FloodWait: sleeping {retry_after}s")
                await asyncio.sleep(retry_after)
                health_stats["auto_healed"] += 1
                return True

            # ── Generic timeout / network ───────────────────────────
            if any(k in error_str for k in ("timeout", "timed out", "read timeout")):
                logger.info(f"⏱️ Timeout — waiting {wait}s before retry")
                await asyncio.sleep(wait)
                health_stats["auto_healed"] += 1
                return True

            if any(k in error_str for k in ("connection", "network", "socket", "eof", "ssl")):
                logger.info(f"🔄 Network error — waiting {wait}s")
                await asyncio.sleep(wait)
                health_stats["auto_healed"] += 1
                return True

            # ── Rate-limit (non-Telegram) ──────────────────────────
            if "rate limit" in error_str:
                logger.info(f"🚦 Rate limit — waiting {wait}s")
                await asyncio.sleep(wait)
                health_stats["auto_healed"] += 1
                return True

            # ── Unknown ─────────────────────────────────────────────
            logger.warning(f"❓ Unknown error type — cannot auto-heal: {error_type}")
            return False

        except Exception as heal_err:
            logger.error(f"❌ Healing attempt {attempt} failed: {heal_err}")
            if attempt < _MAX_HEAL_RETRIES:
                await asyncio.sleep(wait)

    logger.error(f"💀 All {_MAX_HEAL_RETRIES} healing attempts exhausted for: {error_type}")
    return False


async def global_error_handler(update: types.Update, exception: Exception) -> bool:
    """Catch ALL unhandled errors from dispatcher and attempt auto-healing."""
    try:
        health_stats["errors_caught"] += 1
        health_stats["last_error"] = datetime.now(TZ)
        health_stats["last_error_msg"] = str(exception)[:200]

        error_type = type(exception).__name__
        error_msg = str(exception)
        tb = "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))

        logger.error(f"❌ Unhandled {error_type}: {error_msg}\n{str(tb)[:800]}")

        # Skip logging of harmless Telegram errors
        if isinstance(exception, TelegramAPIError):
            if "message is not modified" in error_msg.lower():
                return True  # Harmless, don't alert owner
            if "message to delete not found" in error_msg.lower():
                return True
            if "query is too old" in error_msg.lower():
                return True  # user tapped a stale inline button — nothing to heal

        # Attempt healing
        healed = await auto_heal(error_type, exception, {"update": update})

        # Severity determination
        if isinstance(exception, TelegramRetryAfter):
            severity = "WARNING"
        elif "critical" in error_msg.lower() or "fatal" in error_msg.lower():
            severity = "CRITICAL"
        elif healed:
            severity = "WARNING"
        else:
            severity = "ERROR"

        # Always alert owner (even for auto-healed errors) unless WARNING
        if severity != "WARNING" or not healed:
            await notify_owner(error_type, f"{error_msg}\n\nTraceback:\n{str(tb)[:400]}", severity, healed)

        logger.info(f"🏥 Error handled — Auto-healed: {healed}")
        return True

    except Exception as e:
        logger.critical(f"💥 Error handler itself crashed: {e}")
        try:
            await bot.send_message(
                OWNER_ID,
                f"🔴🔴🔴 **CRITICAL — ERROR HANDLER CRASHED**\n\n```{str(e)[:300]}```",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception:
            pass
        return False


def save_bot_state(key: str, value: dict):
    """Persist a key-value state to MongoDB so it survives restarts."""
    try:
        db["bot1_state_persistence"].update_one(
            {"key": key},
            {"$set": {"key": key, "value": value, "updated_at": now_local()}},
            upsert=True
        )
    except Exception as e:
        logger.error(f"❌ Failed to save bot state '{key}': {e}")


def load_bot_state(key: str) -> dict:
    """Load a persisted state from MongoDB. Returns {} if not found."""
    try:
        doc = db["bot1_state_persistence"].find_one({"key": key})
        if doc:
            return doc.get("value", {})
    except Exception as e:
        logger.error(f"Failed to load bot state '{key}': {e}")
    return {}


def restore_health_stats_from_db():
    """Restore cumulative health_stats counters from last run."""
    saved = load_bot_state("health_stats_cumulative")
    if saved:
        health_stats["errors_caught"] = saved.get("errors_caught", 0)
        health_stats["auto_healed"] = saved.get("auto_healed", 0)
        health_stats["owner_notified"] = saved.get("owner_notified", 0)
        health_stats["db_reconnects"] = saved.get("db_reconnects", 0)
        health_stats["reports_sent"] = saved.get("reports_sent", 0)
        logger.info("Health stats restored from DB")
