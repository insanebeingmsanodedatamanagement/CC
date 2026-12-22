"""
Bot 1 — Audience guards shared by every automated sender (schedulers & broadcasts).

Keeps banned users out of promotional / reward DMs. One cached query per minute,
so even a broadcast to thousands of members costs a single DB read.
"""
import time

from bot1.config import logger
from bot1.database import col_banned_users

_BANNED_CACHE_TTL_SECS = 60.0
_banned_cache: dict = {"ids": frozenset(), "fetched_at": 0.0}


def banned_user_ids() -> frozenset:
    """User IDs with an active Bot 1 ban (temporary or permanent; bot2-only bans excluded)."""
    now = time.monotonic()
    if now - _banned_cache["fetched_at"] > _BANNED_CACHE_TTL_SECS:
        try:
            _banned_cache["ids"] = frozenset(
                col_banned_users.distinct("user_id", {"scope": {"$ne": "bot2"}})
            )
            _banned_cache["fetched_at"] = now
        except Exception as e:
            logger.warning(f"[AUDIENCE] banned list refresh failed (keeping last known): {e}")
    return _banned_cache["ids"]


def is_banned(user_id: int) -> bool:
    return user_id in banned_user_ids()
