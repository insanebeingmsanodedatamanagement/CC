"""Bot 2 database connection, dynamic reconnect-safe proxies, and safe index management."""
import sys
from typing import Any

import certifi
from pymongo import MongoClient
from pymongo.errors import OperationFailure

from bot2.config import (
    BACKUP_MONGO_DB_NAME,
    BACKUP_MONGO_URI,
    MONGO_DB_NAME,
    MONGO_URI,
    _IS_TEST_ENV,
    format_datetime,
)

# Shared mutable state backing all proxy handles so `connect_db(is_reconnect=True)`
# transparently refreshes every imported collection reference across all submodules.
_DB_STATE: dict[str, Any] = {
    "client": None,
    "db": None,
    "backup_client": None,
    "backup_db": None,
}


class _ClientProxy:
    def __init__(self, key: str):
        self._key = key

    def _target(self):
        return _DB_STATE[self._key]

    def __getattr__(self, name: str):
        return getattr(self._target(), name)

    def __getitem__(self, item):
        return self._target()[item]

    def __bool__(self) -> bool:
        return self._target() is not None


class _DatabaseProxy:
    def __init__(self, key: str):
        self._key = key

    def _target(self):
        return _DB_STATE[self._key]

    def __getattr__(self, name: str):
        return getattr(self._target(), name)

    def __getitem__(self, item):
        return _CollectionProxy(self._key, item)

    def __bool__(self) -> bool:
        return self._target() is not None


class _CollectionProxy:
    def __init__(self, db_key: str, col_name: str):
        self._db_key = db_key
        self._col_name = col_name

    def _target(self):
        database = _DB_STATE[self._db_key]
        if database is None:
            raise RuntimeError(f"MongoDB '{self._db_key}' not connected yet (collection: {self._col_name})")
        return database[self._col_name]

    def __getattr__(self, name: str):
        return getattr(self._target(), name)

    def __getitem__(self, item):
        return self._target()[item]

    def __bool__(self) -> bool:
        return _DB_STATE[self._db_key] is not None


client = _ClientProxy("client")
db = _DatabaseProxy("db")
backup_client = _ClientProxy("backup_client")
backup_db = _DatabaseProxy("backup_db")

# Bot 2 private collections
col_broadcasts = _CollectionProxy("db", "bot2_broadcasts")
col_bot2_backups = _CollectionProxy("backup_db", "bot2_backups")
col_admins = _CollectionProxy("db", "bot2_admins")
col_access_attempts = _CollectionProxy("db", "bot2_access_attempts")
col_cleanup_backups = _CollectionProxy("db", "bot2_cleanup_backups")
col_cleanup_logs = _CollectionProxy("db", "bot2_cleanup_logs")
col_backup_history = _CollectionProxy("db", "bot2_backup_history")
col_fsm_states = _CollectionProxy("db", "bot2_fsm_states")

# Bot 1 / shared user data collections
col_user_tracking = _CollectionProxy("db", "bot2_user_tracking")
col_support_tickets = _CollectionProxy("db", "bot1_support_tickets")
col_banned_users = _CollectionProxy("db", "bot1_banned_users")
col_suspended_features = _CollectionProxy("db", "bot1_suspended_features")
col_bot1_settings = _CollectionProxy("db", "bot1_settings")
col_bot2_settings = _CollectionProxy("db", "bot2_settings")
col_user_verification = _CollectionProxy("db", "bot1_user_verification")
col_msa_ids = _CollectionProxy("db", "bot1_msa_ids")
col_referrals = _CollectionProxy("db", "bot1_referrals")
col_reviews = _CollectionProxy("db", "bot1_reviews")
col_bot1_backups = _CollectionProxy("backup_db", "bot1_backups")
col_permanently_banned_msa = _CollectionProxy("db", "bot1_permanently_banned_msa")
col_offline_log = _CollectionProxy("db", "bot1_offline_log")
col_bot2_restore_data = _CollectionProxy("backup_db", "bot2_restore_data")
col_bot1_restore_data = _CollectionProxy("backup_db", "bot1_restore_data")

# Analytics & Admin Tools collections
col_daily_stats = _CollectionProxy("db", "bot2_daily_stats")
col_admin_audit_log = _CollectionProxy("db", "bot2_admin_audit_log")
col_live_terminal_logs = _CollectionProxy("db", "bot2_live_terminal_logs")
bot2_STATE_COLLECTION = _CollectionProxy("db", "bot2_runtime_state")


def _is_local_mongo_uri(uri: str) -> bool:
    u = (uri or "").lower()
    return u.startswith("mongodb://127.0.0.1") or u.startswith("mongodb://localhost") or "://127.0.0.1" in u or "://localhost" in u


def _build_mongo_client(uri: str, max_pool: int = 50, min_pool: int = 5) -> MongoClient:
    kwargs: dict[str, Any] = {
        "maxPoolSize": max_pool,
        "minPoolSize": min_pool,
        "maxIdleTimeMS": 45000,
        "heartbeatFrequencyMS": 10000,
        "serverSelectionTimeoutMS": 10000,
        "connectTimeoutMS": 10000,
        "socketTimeoutMS": 30000,
        "retryWrites": True,
        "retryReads": True,
        "w": "majority",
    }
    if not _is_local_mongo_uri(uri):
        kwargs["tlsCAFile"] = certifi.where()
    return MongoClient(uri, **kwargs)


def _safe_create_index(col, keys, **kwargs) -> bool:
    """Create an index safely, auto-upgrading MongoDB code 85/86 spec conflicts."""
    try:
        col.create_index(keys, **kwargs)
        return True
    except OperationFailure as e:
        if e.code in (85, 86):
            idx_name = kwargs.get("name")
            try:
                if idx_name:
                    col.drop_index(idx_name)
                else:
                    # Drop conflicting index matching the same key pattern
                    target_keys = keys if isinstance(keys, list) else [(keys, 1)]
                    for existing_name, spec in col.index_information().items():
                        if existing_name != "_id_" and list(spec.get("key", [])) == list(target_keys):
                            col.drop_index(existing_name)
                            break
                col.create_index(keys, **kwargs)
                return True
            except Exception as drop_err:
                print(f"⚠️ Index upgrade warning on {getattr(col, '_col_name', 'col')}: {drop_err}")
                return False
        print(f"⚠️ Index warning on {getattr(col, '_col_name', 'col')}: {e}")
        return False
    except Exception as e:
        print(f"⚠️ Index warning on {getattr(col, '_col_name', 'col')}: {e}")
        return False


def connect_db(is_reconnect: bool = False) -> bool:
    """Connect or reconnect to MongoDB clusters with strict prod/test guard & verified TLS."""
    try:
        old_client = _DB_STATE["client"]
        if is_reconnect and old_client is not None:
            try:
                old_client.close()
            except Exception:
                pass

        new_client = _build_mongo_client(MONGO_URI, max_pool=50, min_pool=5)
        new_client.admin.command("ping")
        new_db = new_client[MONGO_DB_NAME]

        if _IS_TEST_ENV:
            if not (new_db.name.endswith("_Test") or new_db.name.endswith("_Staging")):
                print(f"❌ FATAL: Test mode requires *_Test or *_Staging DB, got '{new_db.name}'.")
                if not is_reconnect:
                    sys.exit(1)
                return False
        else:
            if new_db.name != "MSANodeDB":
                print(f"❌ FATAL: MONGO_DB_NAME is '{new_db.name}' — must be 'MSANodeDB'. Fix your env vars and restart.")
                if not is_reconnect:
                    sys.exit(1)
                return False

        _DB_STATE["client"] = new_client
        _DB_STATE["db"] = new_db
        if not is_reconnect:
            print(f"✅ Database guard passed: writing to '{new_db.name}'")

        # Dedicated backup cluster
        _backup_uri = BACKUP_MONGO_URI or MONGO_URI
        _backup_db_name = BACKUP_MONGO_DB_NAME or ("MSANodeBackups_Test" if _IS_TEST_ENV else "MSANodeBackups")

        if not BACKUP_MONGO_URI or _backup_uri == MONGO_URI:
            _DB_STATE["backup_client"] = new_client
        else:
            old_bk = _DB_STATE["backup_client"]
            if is_reconnect and old_bk is not None and old_bk != old_client:
                try:
                    old_bk.close()
                except Exception:
                    pass
            new_bk_client = _build_mongo_client(_backup_uri, max_pool=10, min_pool=1)
            try:
                new_bk_client.admin.command("ping")
                if not is_reconnect:
                    print(f"✅ Backup cluster connected & ping OK: {_backup_db_name}")
            except Exception as _bk_err:
                print(f"🚨 BACKUP CLUSTER UNREACHABLE: {_bk_err}")
            _DB_STATE["backup_client"] = new_bk_client

        _DB_STATE["backup_db"] = _DB_STATE["backup_client"][_backup_db_name]

        if not is_reconnect:
            print(f"💾 Connected to MongoDB: {MONGO_DB_NAME}")
        return True
    except Exception as e:
        print(f"❌ MongoDB connect_db error: {e}")
        return False


def init_database_indexes() -> None:
    """Create/upgrade all Bot 2 indexes safely + run legacy broadcast field migration."""
    # Broadcast unique ID + legacy field migration
    _safe_create_index(col_broadcasts, "broadcast_id", unique=True)
    try:
        for doc in col_broadcasts.find({"is_scheduled": {"$exists": False}}):
            bid = str(doc.get("broadcast_id", ""))
            is_sch = bid.startswith("schbrd") or doc.get("sched_index") is not None or doc.get("sch_brd_index") is not None
            col_broadcasts.update_one({"_id": doc["_id"]}, {"$set": {"is_scheduled": is_sch}})
        for doc in col_broadcasts.find({"index": {"$exists": True}, "br_index": {"$exists": False}}):
            col_broadcasts.update_one({"_id": doc["_id"]}, {"$set": {"br_index": doc["index"]}})
        for doc in col_broadcasts.find({"sched_index": {"$exists": True}, "sch_brd_index": {"$exists": False}}):
            col_broadcasts.update_one({"_id": doc["_id"]}, {"$set": {"sch_brd_index": doc["sched_index"]}})
        col_broadcasts.update_many({"is_scheduled": True}, {"$unset": {"index": ""}})
        col_broadcasts.update_many({"is_scheduled": False}, {"$unset": {"sched_index": ""}})
        for doc in col_broadcasts.find({"sent_at": {"$exists": True}, "sent_at_formatted": {"$exists": False}}):
            fmt = format_datetime(doc["sent_at"])
            if fmt:
                col_broadcasts.update_one({"_id": doc["_id"]}, {"$set": {"sent_at_formatted": fmt}})
        for doc in col_broadcasts.find({"created_at": {"$exists": True}, "created_at_formatted": {"$exists": False}}):
            fmt = format_datetime(doc["created_at"])
            if fmt:
                col_broadcasts.update_one({"_id": doc["_id"]}, {"$set": {"created_at_formatted": fmt}})

        _safe_create_index(col_broadcasts, "index", unique=True, sparse=True)
        _safe_create_index(col_broadcasts, "br_index", unique=True, sparse=True)
        _safe_create_index(col_broadcasts, "sched_index", unique=True, sparse=True)
        _safe_create_index(col_broadcasts, "sch_brd_index", unique=True, sparse=True)
    except Exception as idx_err:
        print(f"⚠️ Broadcast migration warning: {idx_err}")

    # User tracking & support ticket performance indexes
    _safe_create_index(col_user_tracking, "user_id", unique=True)
    _safe_create_index(col_support_tickets, [("status", 1), ("created_at", -1)])
    _safe_create_index(col_support_tickets, [("user_id", 1), ("created_at", -1)])
    _safe_create_index(col_support_tickets, [("msa_id", 1)])
    _safe_create_index(col_support_tickets, [("status", 1), ("resolved_at", 1)])
    _safe_create_index(col_support_tickets, [("user_name", "text"), ("username", "text")])

    # Cleanup & backup cluster indexes
    _safe_create_index(col_cleanup_backups, [("backup_date", -1)])
    _safe_create_index(col_cleanup_logs, [("cleanup_date", -1)])
    _safe_create_index(col_bot2_backups, [("backup_date", -1)])
    _safe_create_index(col_bot2_backups, [("backup_type", 1)])
    _safe_create_index(col_bot1_backups, [("backup_date", -1)])
    _safe_create_index(col_bot1_backups, [("backup_type", 1)])
    _safe_create_index(col_bot1_backups, [("bot", 1)])

    # Moderation, admin, and runtime indexes
    _safe_create_index(col_offline_log, [("triggered_at", -1)])
    _safe_create_index(col_permanently_banned_msa, "user_id")
    _safe_create_index(col_permanently_banned_msa, "msa_id")
    _safe_create_index(col_banned_users, "user_id", unique=True)
    _safe_create_index(col_suspended_features, "user_id", unique=True)
    _safe_create_index(col_admins, "user_id", unique=True)
    _safe_create_index(col_admins, [("added_at", -1)])
    _safe_create_index(col_access_attempts, [("user_id", 1), ("attempted_at", -1)])
    _safe_create_index(col_access_attempts, [("attempted_at", -1)])
    _safe_create_index(bot2_STATE_COLLECTION, "state_key", unique=True)

    # TTL auto-expiry indexes (all per-index conflict-safe)
    _safe_create_index(col_fsm_states, [("updated_at", 1)], expireAfterSeconds=24 * 3600, name="fsm_ttl_24h")
    _safe_create_index(col_access_attempts, [("attempted_at", 1)], expireAfterSeconds=604_800, sparse=True, name="attempted_at_ttl_7d")
    _safe_create_index(col_cleanup_logs, [("cleanup_date", 1)], expireAfterSeconds=2_592_000, sparse=True, name="cleanup_date_ttl_30d")
    _safe_create_index(col_offline_log, [("triggered_at", 1)], expireAfterSeconds=7_776_000, sparse=True, name="triggered_at_ttl_90d")
    _safe_create_index(col_live_terminal_logs, [("created_at", 1)], expireAfterSeconds=259_200, sparse=True, name="created_at_ttl_3d")
    _safe_create_index(db["bot3_user_activity"], [("first_click_at", 1)], expireAfterSeconds=15_552_000, sparse=True, name="first_click_at_ttl_180d")
    _safe_create_index(col_cleanup_backups, [("backup_date", 1)], expireAfterSeconds=5_184_000, sparse=True, name="cleanup_backup_ttl_60d")
    _safe_create_index(col_bot2_backups, [("backup_date", 1)], expireAfterSeconds=7_776_000, sparse=True, name="bot2_backup_ttl_90d")
    _safe_create_index(col_backup_history, [("timestamp", 1)], expireAfterSeconds=31_536_000, sparse=True, name="backup_history_ttl_365d")
    print("✅ Bot 2 database indexes created/verified (including bot2_fsm_states 24h TTL)")


# Initialize DB connection & indexes on module import
connect_db(is_reconnect=False)
init_database_indexes()
