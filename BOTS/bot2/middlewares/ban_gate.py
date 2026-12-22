"""Zero-Trust outermost security gate for Bot 2 (message + callback_query).

Guarantees that NO unknown, locked, or banned user can EVER trigger any Bot 2 handler
(even by typing '🖥️ BOT 1 LOGS' or sending raw callbacks without /start).
- Master Admin & unlocked sub-admins in `bot2_admins` pass through (15s cache).
- Banned users are silently dropped with ZERO response.
- Unknown / locked users receive ZERO response, trigger an immediate alert to MASTER_ADMIN_ID,
  and are auto-banned in `bot2` scope after 3 attempts within 5 minutes.
"""
import time
from datetime import timedelta
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from bot2.config import MASTER_ADMIN_ID, _escape_md, bot, now_local
from bot2.database import col_access_attempts, col_admins, col_banned_users


class Bot2BanBlockMiddleware(BaseMiddleware):
    """Outermost Zero-Trust admin & ban gate for all Bot 2 messages and callbacks."""

    _ADMIN_CACHE_TTL = 15.0  # seconds

    def __init__(self):
        self._allowed_admin_cache: Dict[int, float] = {}

    def invalidate(self, user_id: int) -> None:
        self._allowed_admin_cache.pop(user_id, None)

    def clear_cache(self) -> None:
        self._allowed_admin_cache.clear()

    def _is_unlocked_admin(self, user_id: int) -> bool:
        if user_id == MASTER_ADMIN_ID:
            return True
        now_m = time.monotonic()
        if now_m < self._allowed_admin_cache.get(user_id, 0.0):
            return True
        doc = col_admins.find_one({"user_id": user_id}, {"locked": 1})
        if doc and not doc.get("locked", False):
            if len(self._allowed_admin_cache) > 1000:
                self._allowed_admin_cache.clear()
            self._allowed_admin_cache[user_id] = now_m + self._ADMIN_CACHE_TTL
            return True
        self._allowed_admin_cache.pop(user_id, None)
        return False

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if not user:
            return

        uid = user.id
        if self._is_unlocked_admin(uid):
            return await handler(event, data)

        # 1. Banned anywhere (Bot 2 gate or Bot 1) -> drop silently (zero reply, zero alert noise)
        if col_banned_users.find_one({"user_id": uid}, {"_id": 1}):
            return

        # 2. Unknown or locked user -> log attempt, auto-ban at 3 strikes/5m, notify owner, ZERO reply!
        try:
            now = now_local()
            raw_input = getattr(event, "text", None) or getattr(event, "data", None) or type(event).__name__
            col_access_attempts.insert_one({
                "user_id": uid,
                "name": getattr(user, "full_name", "") or getattr(user, "first_name", "Unknown"),
                "username": getattr(user, "username", None),
                "input": str(raw_input)[:120],
                "attempted_at": now,
            })
            recent_cnt = col_access_attempts.count_documents({
                "user_id": uid,
                "attempted_at": {"$gte": now - timedelta(minutes=5)},
            })
            was_banned = False
            if recent_cnt >= 3:
                # $setOnInsert: NEVER overwrite an existing ban record. The old $set rewrote a
                # Bot 1 ban's scope to "bot2", which silently lifted that user's Bot 1 ban.
                col_banned_users.update_one(
                    {"user_id": uid},
                    {"$setOnInsert": {
                        "user_id": uid,
                        "scope": "bot2",
                        "banned_by": "SYSTEM",
                        "reason": "3+ unauthorized Bot 2 access attempts within 5 minutes",
                        "banned_at": now,
                    }},
                    upsert=True,
                )
                was_banned = True

            uname = f"@{user.username}" if getattr(user, "username", None) else "N/A"
            fname = getattr(user, "full_name", None) or getattr(user, "first_name", "Unknown")
            alert = (
                f"🚨 *UNAUTHORIZED BOT 2 ACCESS BLOCKED*\n\n"
                f"👤 User ID: `{uid}`\n"
                f"📝 Name: {_escape_md(fname)}\n"
                f"🔗 Username: {_escape_md(uname)}\n"
                f"💬 Sent: `{_escape_md(str(raw_input)[:80])}`\n"
                f"🔢 Attempts (5m): *{recent_cnt}*\n"
                f"🕐 Time: {now.strftime('%b %d, %Y — %I:%M:%S %p')}"
            )
            if was_banned:
                alert += "\n\n🚫 *AUTO-BANNED (BOT 2)* — All future messages silently dropped."
            if MASTER_ADMIN_ID:
                await bot.send_message(MASTER_ADMIN_ID, alert, parse_mode="Markdown")
        except Exception:
            pass

        # Silent drop — NEVER respond to unknown users!
        return
