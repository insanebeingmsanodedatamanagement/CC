"""Bot 1 module: `bot1.middlewares.terminal_log`."""
from typing import Any
from typing import Awaitable
from aiogram import BaseMiddleware
from typing import Callable
from typing import Dict
from aiogram.types import TelegramObject
import asyncio
import time

from bot1.config import now_local
from bot1.database import col_live_logs, col_user_verification

_LAST_SEEN_THROTTLE_SECS = 600   # at most one activity write per user per 10 minutes
_last_seen_written: dict[int, float] = {}


def _touch_last_seen_sync(user_id: int) -> None:
    try:
        col_user_verification.update_one(
            {"user_id": user_id},
            # Real activity: refresh last_seen and re-arm the 14-day re-engagement nudge
            {"$set": {"last_seen": now_local()}, "$unset": {"vault_reengagement_sent": ""}},
        )
    except Exception:
        pass


def touch_last_seen(user_id: int) -> None:
    """Record user activity (throttled, off the event loop). Feeds inactivity-based schedulers."""
    now_ts = time.monotonic()
    if now_ts - _last_seen_written.get(user_id, -_LAST_SEEN_THROTTLE_SECS) < _LAST_SEEN_THROTTLE_SECS:
        return
    if len(_last_seen_written) > 50_000:
        _last_seen_written.clear()
    _last_seen_written[user_id] = now_ts
    try:
        asyncio.get_running_loop().run_in_executor(None, _touch_last_seen_sync, user_id)
    except RuntimeError:
        _touch_last_seen_sync(user_id)

class Bot1TerminalMiddleware(BaseMiddleware):
    """Intercepts every message and logs it to shared MongoDB live_terminal_logs collection."""
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        # Only log Message events with text
        msg = getattr(event, 'message', event) if not hasattr(event, 'text') else event
        user = getattr(msg, 'from_user', None)
        text = getattr(msg, 'text', None) or getattr(msg, 'caption', None) or "[media]"
        if user and user.id:
            touch_last_seen(user.id)
            try:
                # Trim long messages
                display_text = text[:60] + "..." if len(text) > 60 else text
                # We call log_to_terminal only after DB is ready (guarded by try/except inside)
                log_to_terminal(
                    action_type=f"MSG from {user.full_name or user.id}",
                    user_id=user.id,
                    details=display_text
                )
            except Exception:
                pass
        return await handler(event, data)


_BOT1_LOG_MAX = 100  # Keep last 100 bot1 logs in MongoDB


_BOT1_LOG_TRIM_EVERY = 25


_terminal_log_write_count = 0


def _write_terminal_log_sync(doc: dict, do_trim: bool) -> None:
    try:
        if col_live_logs is None:
            return
        col_live_logs.insert_one(doc)
        if do_trim:
            count = col_live_logs.count_documents({"bot": "bot1"})
            if count > _BOT1_LOG_MAX:
                oldest = list(
                    col_live_logs.find({"bot": "bot1"}, {"_id": 1})
                    .sort("created_at", 1)
                    .limit(count - _BOT1_LOG_MAX)
                )
                if oldest:
                    col_live_logs.delete_many({"_id": {"$in": [d["_id"] for d in oldest]}})
    except Exception:
        pass


def log_to_terminal(action_type: str, user_id: int, details: str = "", user_name: str = ""):
    """Write a log entry to shared live_terminal_logs without blocking the asyncio event loop."""
    global _terminal_log_write_count
    try:
        if col_live_logs is None:
            return
        now = now_local()
        _terminal_log_write_count += 1
        do_trim = (_terminal_log_write_count % _BOT1_LOG_TRIM_EVERY == 0)
        doc = {
            "timestamp": now.strftime('%I:%M:%S %p'),
            "created_at": now,
            "bot": "bot1",
            "action": action_type,
            "user_id": user_id,
            "user_name": user_name,
            "details": details,
        }
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _write_terminal_log_sync, doc, do_trim)
        except RuntimeError:
            _write_terminal_log_sync(doc, do_trim)
    except Exception:
        pass  # Never let logging crash the bot
