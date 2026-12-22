"""Bot 1 module: `bot1.middlewares.ban_gate`."""
from typing import Any
from typing import Awaitable
from aiogram import BaseMiddleware
from typing import Callable
from typing import Dict
from aiogram.types import CallbackQuery, TelegramObject
import time

from bot1.config import OWNER_ID, _BAN_CACHE_TTL_SECS, _ban_cache
from bot1.database import col_banned_users

class BanGateMiddleware(BaseMiddleware):
    """
    Global hard gate — runs BEFORE every message AND callback_query handler.
    Permanently banned users: ALL interaction is silently dropped (no response).
    Temporarily banned users: passed through — their per-handler support flow applies.
    Bot owner is always exempted.
    """
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user = data.get("event_from_user")
        if user and user.id and user.id != OWNER_ID:
            try:
                now_ts = time.time()
                cached = _ban_cache.get(user.id)
                if cached and (now_ts - cached[0]) < _BAN_CACHE_TTL_SECS:
                    ban_doc = cached[1]
                else:
                    ban_doc = col_banned_users.find_one(
                        {"user_id": user.id, "scope": {"$ne": "bot2"}}
                    )
                    _ban_cache[user.id] = (now_ts, ban_doc)
                if ban_doc:
                    ban_type = ban_doc.get("ban_type", "permanent")
                    # Temp ban: let through — per-handler logic handles it
                    if ban_type == "temporary":
                        pass
                    else:
                        # Permanent ban: hard drop — no response, no bypass
                        # Silently close the button spinner; never reply to messages
                        if isinstance(event, CallbackQuery):
                            try:
                                await event.answer()
                            except Exception:
                                pass
                        return  # Do NOT call handler under any circumstances
            except Exception:
                pass  # DB error: fail-open (never block legitimate users)
        return await handler(event, data)
