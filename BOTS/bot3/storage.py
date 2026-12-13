"""MongoDB-backed persistent aiogram FSM storage for Bot 3 (`bot3_fsm_states` with 24h TTL)."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey


class MongoFSMStorage(BaseStorage):
    """
    Persistent FSM storage backed by MongoDB (`bot3_fsm_states`) with a write-through
    L1 RAM cache so active admin flows (PDF uploads, Milestones/Store/Economy edits,
    Backup restores, Admin role setup) survive Render restarts.
    """

    def __init__(self, collection_name: str = "bot3_fsm_states"):
        self._collection_name = collection_name
        self._state_cache: Dict[str, Optional[str]] = {}
        self._data_cache: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _key_str(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{key.thread_id or 0}:{key.business_connection_id or ''}:{key.destiny}"

    def _get_col(self):
        from bot3 import database as db_mod
        if db_mod.db is None:
            return None
        return db_mod.db[self._collection_name]

    def clear_cache(self) -> None:
        self._state_cache.clear()
        self._data_cache.clear()

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        k = self._key_str(key)
        state_val = state.state if isinstance(state, State) else state
        self._state_cache[k] = state_val
        col = self._get_col()
        if col is None:
            return
        try:
            now_utc = datetime.now(timezone.utc)
            if state_val is None and not self._data_cache.get(k):
                col.delete_one({"_id": k})
            else:
                col.update_one(
                    {"_id": k},
                    {"$set": {"state": state_val, "updated_at": now_utc}},
                    upsert=True,
                )
        except Exception:
            pass

    async def get_state(self, key: StorageKey) -> Optional[str]:
        k = self._key_str(key)
        if k in self._state_cache:
            return self._state_cache[k]
        col = self._get_col()
        if col is None:
            return None
        try:
            doc = col.find_one({"_id": k}, {"state": 1, "data": 1})
            if doc:
                st = doc.get("state")
                self._state_cache[k] = st
                if k not in self._data_cache:
                    self._data_cache[k] = dict(doc.get("data") or {})
                return st
            self._state_cache[k] = None
            return None
        except Exception:
            return None

    async def set_data(self, key: StorageKey, data: Dict[str, Any]) -> None:
        k = self._key_str(key)
        clean_data = dict(data) if data else {}
        self._data_cache[k] = clean_data
        col = self._get_col()
        if col is None:
            return
        try:
            now_utc = datetime.now(timezone.utc)
            if not clean_data and self._state_cache.get(k) is None:
                col.delete_one({"_id": k})
            else:
                col.update_one(
                    {"_id": k},
                    {"$set": {"data": clean_data, "updated_at": now_utc}},
                    upsert=True,
                )
        except Exception:
            pass

    async def get_data(self, key: StorageKey) -> Dict[str, Any]:
        k = self._key_str(key)
        if k in self._data_cache:
            return dict(self._data_cache[k])
        col = self._get_col()
        if col is None:
            return {}
        try:
            doc = col.find_one({"_id": k}, {"data": 1, "state": 1})
            if doc:
                d = dict(doc.get("data") or {})
                self._data_cache[k] = d
                if k not in self._state_cache:
                    self._state_cache[k] = doc.get("state")
                return dict(d)
            self._data_cache[k] = {}
            return {}
        except Exception:
            return {}

    async def close(self) -> None:
        self._state_cache.clear()
        self._data_cache.clear()
