"""Bot 3 database connection, reconnect-safe dynamic proxies, verified TLS, and safe index management."""
import sys
from typing import Any

import certifi
import pymongo
from pymongo.errors import OperationFailure

from bot3.config import (
    ALLOW_DB_FINGERPRINT_CHANGE,
    BACKUP_MONGO_DB_NAME,
    BACKUP_MONGO_URI,
    MONGO_CONNECT_TIMEOUT_MS,
    MONGO_DB_NAME,
    MONGO_MAX_POOL_SIZE,
    MONGO_MIN_POOL_SIZE,
    MONGO_URI,
    _IS_TEST_ENV,
    logger,
    now_local,
)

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
_bkp_client_b3 = _ClientProxy("backup_client")
_bkp_db_b3 = _DatabaseProxy("backup_db")

# Primary Bot 3 collections (MSANodeDB)
col_logs = _CollectionProxy("db", "bot3_logs")
col_pdfs = _CollectionProxy("db", "bot3_pdfs")
col_ig_content = _CollectionProxy("db", "bot3_ig_content")
col_rewards = _CollectionProxy("db", "bot3_rewards")
col_settings = _CollectionProxy("db", "bot3_settings")
col_admins = _CollectionProxy("db", "bot3_admins")
col_banned_users = _CollectionProxy("db", "bot3_banned_users")
col_user_activity = _CollectionProxy("db", "bot3_user_activity")
col_backups = _CollectionProxy("db", "bot3_backups")
col_live_logs = _CollectionProxy("db", "bot2_live_terminal_logs")
col_store_items = _CollectionProxy("db", "bot3_store_items")
col_milestones = _CollectionProxy("db", "bot3_milestones")
col_tutorials = _CollectionProxy("db", "bot3_tutorials")
col_purchase_history = _CollectionProxy("db", "bot3_purchase_history")
col_fsm_states = _CollectionProxy("db", "bot3_fsm_states")

# Backup cluster collections (MSANodeBackups)
col_bot3_backups = _CollectionProxy("backup_db", "bot3_backups")
col_bot3_restore_data = _CollectionProxy("backup_db", "bot3_restore_data")
col_bot3_bk_history = _CollectionProxy("backup_db", "bot3_backup_history")
col_bot3_link_registry = _CollectionProxy("backup_db", "bot3_link_registry")


def _is_local_mongo_uri(uri: str) -> bool:
    u = (uri or "").lower()
    return "://127.0.0.1" in u or "://localhost" in u


def _build_mongo_client(uri: str, max_pool: int = MONGO_MAX_POOL_SIZE, min_pool: int = MONGO_MIN_POOL_SIZE) -> pymongo.MongoClient:
    kwargs: dict[str, Any] = {
        "serverSelectionTimeoutMS": MONGO_CONNECT_TIMEOUT_MS,
        "connectTimeoutMS": MONGO_CONNECT_TIMEOUT_MS,
        "maxPoolSize": max_pool,
        "minPoolSize": min_pool,
        "maxIdleTimeMS": 45000,
        "heartbeatFrequencyMS": 10000,
        "retryWrites": True,
        "retryReads": True,
    }
    if not _is_local_mongo_uri(uri):
        kwargs["tlsCAFile"] = certifi.where()
    return pymongo.MongoClient(uri, **kwargs)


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
                    target_keys = keys if isinstance(keys, list) else [(keys, 1)]
                    for existing_name, spec in col.index_information().items():
                        if existing_name != "_id_" and list(spec.get("key", [])) == list(target_keys):
                            col.drop_index(existing_name)
                            break
                col.create_index(keys, **kwargs)
                return True
            except Exception as drop_err:
                logger.warning(f"⚠️ Index upgrade warning on {getattr(col, '_col_name', 'col')}: {drop_err}")
                return False
        logger.warning(f"⚠️ Index warning on {getattr(col, '_col_name', 'col')}: {e}")
        return False
    except Exception as e:
        logger.warning(f"⚠️ Index warning on {getattr(col, '_col_name', 'col')}: {e}")
        return False


def connect_db(is_reconnect: bool = False) -> bool:
    """Connect or reconnect to MongoDB primary & backup clusters with strict prod/test guard & verified TLS."""
    try:
        old_client = _DB_STATE["client"]
        if is_reconnect and old_client is not None:
            try:
                old_client.close()
            except Exception:
                pass

        new_client = _build_mongo_client(MONGO_URI)
        new_db = new_client[MONGO_DB_NAME]
        new_client.admin.command("ping")

        if _IS_TEST_ENV:
            if not (new_db.name.endswith("_Test") or new_db.name.endswith("_Staging")):
                print(f"❌ FATAL: Test mode requires *_Test or *_Staging DB, got '{new_db.name}'.")
                if not is_reconnect:
                    sys.exit(1)
                return False
        else:
            if new_db.name != "MSANodeDB":
                print(f"❌ FATAL: Connected to wrong database '{new_db.name}' (expected MSANodeDB).")
                if not is_reconnect:
                    sys.exit(1)
                return False

        _DB_STATE["client"] = new_client
        _DB_STATE["db"] = new_db

        # Dedicated backup cluster
        _bkp_uri = BACKUP_MONGO_URI or MONGO_URI
        _bkp_name = BACKUP_MONGO_DB_NAME or ("MSANodeBackups_Test" if _IS_TEST_ENV else "MSANodeBackups")
        if not BACKUP_MONGO_URI or _bkp_uri == MONGO_URI:
            _DB_STATE["backup_client"] = new_client
        else:
            old_bk = _DB_STATE["backup_client"]
            if is_reconnect and old_bk is not None and old_bk != old_client:
                try:
                    old_bk.close()
                except Exception:
                    pass
            new_bk = _build_mongo_client(_bkp_uri, max_pool=10, min_pool=1)
            try:
                new_bk.admin.command("ping")
            except Exception as _bk_err:
                logger.warning(f"⚠️ Bot3 backup cluster unreachable: {_bk_err}")
            _DB_STATE["backup_client"] = new_bk
        _DB_STATE["backup_db"] = _DB_STATE["backup_client"][_bkp_name]

        if not is_reconnect:
            print(f"✅ Bot 3 connected to MongoDB: '{new_db.name}' (backup: '{_bkp_name}')")
        return True
    except Exception as e:
        logger.error(f"❌ connect_db failed: {e}")
        return False


def _verify_db_fingerprint() -> None:
    if _IS_TEST_ENV:
        return
    try:
        def _host(uri: str) -> str:
            s = (uri or "").split("://", 1)[-1]
            if "@" in s:
                s = s.split("@", 1)[1]
            return s.split("/", 1)[0].split("?", 1)[0] or "unknown"

        current_fp = f"{_host(MONGO_URI)}|{MONGO_DB_NAME}"
        fp_doc = col_settings.find_one({"key": "db_fingerprint"})
        saved_fp = fp_doc.get("value") if fp_doc else None
        if not saved_fp:
            col_settings.update_one(
                {"key": "db_fingerprint"},
                {"$set": {"key": "db_fingerprint", "value": current_fp, "updated_at": now_local()}},
                upsert=True,
            )
        elif saved_fp != current_fp:
            if ALLOW_DB_FINGERPRINT_CHANGE:
                col_settings.update_one({"key": "db_fingerprint"}, {"$set": {"value": current_fp, "updated_at": now_local()}})
            else:
                print(f"CRITICAL: Database fingerprint mismatch (saved={saved_fp}, current={current_fp})")
                sys.exit(1)
    except Exception as _fp_err:
        logger.warning(f"⚠️ DB fingerprint guard warning: {_fp_err}")


def init_database_indexes() -> None:
    """Create/upgrade all Bot 3 indexes safely + initialize click-tracking fields."""
    _safe_create_index(col_pdfs, "index", unique=True, name="pdf_index_unique")
    _safe_create_index(col_pdfs, "created_at", name="pdf_created_at")
    _safe_create_index(col_pdfs, "msa_code", sparse=True, name="pdf_msa_code")
    _safe_create_index(col_pdfs, "yt_start_code", sparse=True, name="pdf_yt_start_code")
    _safe_create_index(col_ig_content, "created_at", name="ig_created_at")
    _safe_create_index(col_ig_content, "cc_number", unique=True, name="ig_cc_number_unique")
    _safe_create_index(col_logs, "timestamp", name="log_timestamp")

    _safe_create_index(col_banned_users, "user_id", unique=True, name="banned_user_id_unique")
    _safe_create_index(col_user_activity, [("user_id", 1), ("timestamp", -1)], name="activity_user_time")
    _safe_create_index(col_user_activity, [("timestamp", -1)], name="activity_timestamp")

    # Analytics performance indexes
    _safe_create_index(col_pdfs, [("clicks", -1)], sparse=True, name="pdf_clicks_desc")
    _safe_create_index(col_pdfs, [("affiliate_clicks", -1)], sparse=True, name="pdf_aff_clicks_desc")
    _safe_create_index(col_pdfs, [("ig_start_clicks", -1)], sparse=True, name="pdf_ig_clicks_desc")
    _safe_create_index(col_pdfs, [("yt_start_clicks", -1)], sparse=True, name="pdf_yt_clicks_desc")
    _safe_create_index(col_pdfs, [("yt_code_clicks", -1)], sparse=True, name="pdf_yt_code_clicks_desc")
    _safe_create_index(col_ig_content, [("ig_cc_clicks", -1)], sparse=True, name="ig_cc_clicks_desc")
    _safe_create_index(col_pdfs, [("affiliate_link", 1), ("affiliate_clicks", -1)], name="pdf_aff_link_clicks")
    _safe_create_index(col_pdfs, [("ig_start_code", 1), ("ig_start_clicks", -1)], name="pdf_ig_code_clicks")
    _safe_create_index(col_pdfs, [("yt_link", 1), ("yt_start_clicks", -1)], name="pdf_yt_link_clicks")
    _safe_create_index(col_pdfs, [("msa_code", 1), ("yt_code_clicks", -1)], name="pdf_msa_yt_clicks")

    _safe_create_index(col_backups, "created_at", name="backup_created_at")
    _safe_create_index(col_backups, "filename", name="backup_filename")
    _safe_create_index(col_admins, "user_id", unique=True, name="admin_user_id_unique")
    _safe_create_index(col_settings, "key", unique=True, name="settings_key_unique")
    _safe_create_index(col_rewards, "rw_number", unique=True, name="reward_rw_number_unique")
    _safe_create_index(col_rewards, "created_at", name="reward_created_at")

    # TTL indexes (per-index conflict-safe)
    _safe_create_index(col_fsm_states, [("updated_at", 1)], expireAfterSeconds=24 * 3600, name="fsm_ttl_24h")
    _safe_create_index(col_user_activity, [("timestamp", 1)], expireAfterSeconds=604_800, sparse=True, name="activity_timestamp_ttl_7d")
    _safe_create_index(col_logs, [("timestamp", 1)], expireAfterSeconds=604_800, sparse=True, name="log_timestamp_ttl_7d")
    _safe_create_index(col_banned_users, [("banned_at", 1)], expireAfterSeconds=2_592_000, sparse=True, name="banned_at_ttl_30d")
    _safe_create_index(col_bot3_backups, [("ttl_date", 1)], expireAfterSeconds=7_776_000, name="bot3_ttl_date_90d")

    # Click tracking field backfill
    try:
        col_pdfs.update_many(
            {"clicks": {"$exists": False}},
            {"$set": {"clicks": 0, "affiliate_clicks": 0, "ig_start_clicks": 0, "yt_start_clicks": 0, "yt_code_clicks": 0}},
        )
        col_ig_content.update_many(
            {"ig_cc_clicks": {"$exists": False}},
            {"$set": {"ig_cc_clicks": 0}},
        )
    except Exception:
        pass
    print("✅ Bot 3 database indexes created/verified (including bot3_fsm_states 24h TTL)")


if not connect_db(is_reconnect=False):
    raise ConnectionError("Initial Bot 3 connect_db() failed")
_verify_db_fingerprint()
init_database_indexes()
