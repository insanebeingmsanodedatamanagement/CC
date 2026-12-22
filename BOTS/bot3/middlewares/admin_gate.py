"""Zero-Trust outermost security gate for Bot 3 (message + callback_query).

Guarantees that NO unknown, locked, or banned user can EVER trigger any Bot 3 handler
or receive any response — no matter what command, button text, or callback they send.
- Master Admin / Owner & unlocked admins in `bot3_admins` pass through (15s cache).
- Banned users are silently dropped with ZERO response.
- Unknown / locked users receive ZERO response, trigger an alert to MASTER_ADMIN_ID,
  and are auto-banned in `bot3_banned_users` after 3 attempts within 5 minutes.
"""
import time
from datetime import timedelta
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from bot3.config import MASTER_ADMIN_ID, OWNER_ID, _html_escape, bot, now_local
from bot3.database import col_admins, col_banned_users, col_logs


class Bot3AdminGateMiddleware(BaseMiddleware):
    """Outermost Zero-Trust admin & ban gate for all Bot 3 messages and callbacks."""

    _ADMIN_CACHE_TTL = 15.0  # seconds

    def __init__(self):
        self._allowed_admin_cache: Dict[int, float] = {}
        self._recent_attempts: Dict[int, list[float]] = {}

    def invalidate(self, user_id: int) -> None:
        self._allowed_admin_cache.pop(user_id, None)

    def clear_cache(self) -> None:
        self._allowed_admin_cache.clear()
        self._recent_attempts.clear()

    def _is_unlocked_admin(self, user_id: int) -> bool:
        if user_id and user_id in (MASTER_ADMIN_ID, OWNER_ID):
            return True
        now_m = time.monotonic()
        if now_m < self._allowed_admin_cache.get(user_id, 0.0):
            return True
        # The lock UI writes `is_locked` (new admins start locked); `locked` is the legacy name.
        # Checking only `locked` let locked / not-yet-approved admins straight through the gate.
        doc = col_admins.find_one({"user_id": user_id}, {"is_locked": 1, "locked": 1, "active": 1})
        if doc and not doc.get("is_locked", False) and not doc.get("locked", False) and doc.get("active", True):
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

        # 1. Already banned -> drop silently (zero reply, zero alert noise)
        if col_banned_users.find_one({"user_id": uid}):
            return

        # 2. Unknown or locked user -> track 5m window, auto-ban at 3 strikes, notify owner, ZERO reply!
        try:
            now = now_local()
            now_m = time.monotonic()
            raw_input = getattr(event, "text", None) or getattr(event, "data", None) or type(event).__name__

            hits = [t for t in self._recent_attempts.get(uid, []) if now_m - t <= 300.0]
            hits.append(now_m)
            self._recent_attempts[uid] = hits
            recent_cnt = len(hits)

            try:
                col_logs.insert_one({
                    "user_id": uid,
                    "action": "UNAUTHORIZED_ACCESS",
                    "details": str(raw_input)[:120],
                    "timestamp": now,
                })
            except Exception:
                pass

            was_banned = False
            if recent_cnt >= 3:
                # $setOnInsert: never overwrite an existing ban record (e.g. a Bot 1 flood ban sync)
                col_banned_users.update_one(
                    {"user_id": uid},
                    {"$setOnInsert": {
                        "user_id": uid,
                        "banned_by": "SYSTEM",
                        "reason": "3+ unauthorized Bot 3 access attempts within 5 minutes",
                        "banned_at": now,
                        "expires_at": now + timedelta(days=30),
                    }},
                    upsert=True,
                )
                was_banned = True

            uname = f"@{user.username}" if getattr(user, "username", None) else "N/A"
            fname = getattr(user, "full_name", None) or getattr(user, "first_name", "Unknown")
            alert = (
                f"🚨 <b>UNAUTHORIZED BOT 3 ACCESS BLOCKED</b>\n\n"
                f"👤 User ID: <code>{uid}</code>\n"
                f"📝 Name: {_html_escape(fname)}\n"
                f"🔗 Username: {_html_escape(uname)}\n"
                f"💬 Sent: <code>{_html_escape(str(raw_input)[:80])}</code>\n"
                f"🔢 Attempts (5m): <b>{recent_cnt}</b>\n"
                f"🕐 Time: {now.strftime('%b %d, %Y — %I:%M:%S %p')}"
            )
            if was_banned:
                alert += "\n\n🚫 <b>AUTO-BANNED (BOT 3)</b> — All future messages silently dropped."
            if MASTER_ADMIN_ID:
                await bot.send_message(MASTER_ADMIN_ID, alert, parse_mode="HTML")
        except Exception:
            pass

        # Silent drop — NEVER respond to unknown users!
        return
