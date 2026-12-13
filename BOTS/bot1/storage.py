"""
Bot 1 — MongoDB-Backed Persistent FSM Storage (`bot1_fsm_states`).

Replaces volatile `MemoryStorage` so active user states (Support ticket forms,
Review flows, Reward Store confirmations, Search prompts, Owner reset flows)
survive server restarts and Render redeploys cleanly.

Design:
  - Write-through L1 RAM cache for sub-millisecond reads (`get_state` / `get_data`).
  - Persisted to `bot1_fsm_states` with a 24-hour UTC TTL index on `updated_at`.
  - Graceful fallback to in-memory cache if MongoDB is temporarily unavailable.
"""
from datetime import datetime, timezone
import logging
from typing import Any, Dict, Optional

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

logger = logging.getLogger(__name__)


class MongoFSMStorage(BaseStorage):
    """Persistent MongoDB FSM storage with write-through L1 cache and 24h TTL."""

    def __init__(self, collection_name: str = "bot1_fsm_states") -> None:
        self._collection_name = collection_name
        self._cache: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _doc_id(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}"

    def _get_collection(self) -> Any:
        try:
            import bot1.database as _db_mod
            if _db_mod._DB_STATE.get("db") is not None:
                return _db_mod._DB_STATE["db"][self._collection_name]
        except Exception:
            pass
        return None

    def _load_entry(self, doc_id: str) -> dict[str, Any]:
        cached = self._cache.get(doc_id)
        if cached is not None:
            return cached
        col = self._get_collection()
        if col is not None:
            try:
                doc = col.find_one({"_id": doc_id})
                if doc:
                    entry = {
                        "state": doc.get("state"),
                        "data": dict(doc.get("data") or {}),
                    }
                    self._cache[doc_id] = entry
                    return entry
            except Exception as e:
                logger.warning(f"[FSM] MongoDB read fallback for {doc_id}: {e}")
        entry = {"state": None, "data": {}}
        self._cache[doc_id] = entry
        return entry

    def _persist_entry(self, doc_id: str, entry: dict[str, Any]) -> None:
        col = self._get_collection()
        if col is None:
            return
        try:
            if entry["state"] is None and not entry["data"]:
                col.delete_one({"_id": doc_id})
            else:
                col.update_one(
                    {"_id": doc_id},
                    {
                        "$set": {
                            "state": entry["state"],
                            "data": entry["data"],
                            "updated_at": datetime.now(timezone.utc),
                        }
                    },
                    upsert=True,
                )
        except Exception as e:
            logger.warning(f"[FSM] MongoDB persist fallback for {doc_id}: {e}")

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        doc_id = self._doc_id(key)
        entry = self._load_entry(doc_id)
        if isinstance(state, State):
            entry["state"] = state.state
        else:
            entry["state"] = state
        self._cache[doc_id] = entry
        self._persist_entry(doc_id, entry)

    async def get_state(self, key: StorageKey) -> Optional[str]:
        doc_id = self._doc_id(key)
        return self._load_entry(doc_id).get("state")

    async def set_data(self, key: StorageKey, data: Dict[str, Any]) -> None:
        doc_id = self._doc_id(key)
        entry = self._load_entry(doc_id)
        entry["data"] = dict(data)
        self._cache[doc_id] = entry
        self._persist_entry(doc_id, entry)

    async def get_data(self, key: StorageKey) -> Dict[str, Any]:
        doc_id = self._doc_id(key)
        return dict(self._load_entry(doc_id).get("data") or {})

    def clear_cache(self) -> None:
        """Drop in-memory L1 cache (forces fresh read from MongoDB on next access)."""
        self._cache.clear()

    async def close(self) -> None:
        self._cache.clear()
