"""
Bot 2 — exactly-once guards for scheduled owner notifications.

`claim_once("daily_report:2026-12-22_AM")` returns True for exactly one caller, ever —
across restarts, redeploys and multiple running instances — by inserting a document
whose `_id` is the key (MongoDB `_id` is always unique).
"""
from pymongo.errors import DuplicateKeyError

from bot2.config import logger, now_local
from bot2.database import db

_col = db["bot2_once_claims"]


def claim_once(key: str) -> bool:
    """True if this call is the first to claim `key`; False if it was already claimed."""
    try:
        _col.insert_one({"_id": key, "claimed_at": now_local()})
        return True
    except DuplicateKeyError:
        return False
    except Exception as e:
        # DB unavailable: prefer sending (worst case one duplicate) over silently skipping
        logger.warning(f"[ONCE] claim failed for {key!r} ({e}) — proceeding")
        return True
