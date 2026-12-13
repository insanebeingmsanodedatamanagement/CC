"""
Bot 1 — MongoDB Connection, Dynamic Proxies & Index/TTL Initialization.

Uses dynamic proxies (`client`, `db`, `col_*`) so `connect_db(is_reconnect=True)`
transparently updates every imported handle across all Bot 1 submodules.
"""
import logging
import os
import sys
from typing import Any
import certifi
import pymongo

from bot1.config import (
    BACKUP_MONGO_DB_NAME,
    BACKUP_MONGO_URI,
    IS_TEST_ENV,
    MONGO_DB_NAME,
    MONGO_URI,
    health_stats,
    now_local,
)

logger = logging.getLogger(__name__)

_DB_STATE: dict[str, Any] = {
    "client": None,
    "db": None,
    "backup_client": None,
    "backup_db": None,
}


class _ClientProxy:
    def __getattr__(self, item: str) -> Any:
        c = _DB_STATE["client"]
        if c is None:
            raise RuntimeError("MongoDB client is not connected yet. Call connect_db() first.")
        return getattr(c, item)

    def __bool__(self) -> bool:
        return _DB_STATE["client"] is not None


class _DatabaseProxy:
    def __init__(self, key: str):
        self._key = key

    def __getitem__(self, name: str) -> Any:
        d = _DB_STATE[self._key]
        if d is None:
            raise RuntimeError(f"MongoDB database ({self._key}) is not connected yet. Call connect_db() first.")
        return d[name]

    def __getattr__(self, item: str) -> Any:
        d = _DB_STATE[self._key]
        if d is None:
            raise RuntimeError(f"MongoDB database ({self._key}) is not connected yet. Call connect_db() first.")
        return getattr(d, item)

    def __bool__(self) -> bool:
        return _DB_STATE[self._key] is not None


class _CollectionProxy:
    def __init__(self, db_key: str, col_name: str):
        self._db_key = db_key
        self._col_name = col_name

    def _target(self) -> Any:
        d = _DB_STATE[self._db_key]
        if d is None:
            raise RuntimeError(
                f"MongoDB collection '{self._col_name}' accessed before connect_db() initialized '{self._db_key}'."
            )
        return d[self._col_name]

    def __getattr__(self, item: str) -> Any:
        return getattr(self._target(), item)

    def __bool__(self) -> bool:
        return _DB_STATE[self._db_key] is not None


client = _ClientProxy()
db = _DatabaseProxy("db")
backup_client_b1 = _ClientProxy()
backup_db_b1 = _DatabaseProxy("backup_db")

col_user_verification = _CollectionProxy("db", "bot1_user_verification")
col_msa_ids = _CollectionProxy("db", "bot1_msa_ids")
col_pdfs = _CollectionProxy("db", "bot3_pdfs")
col_ig_content = _CollectionProxy("db", "bot3_ig_content")
col_support_tickets = _CollectionProxy("db", "bot1_support_tickets")
col_banned_users = _CollectionProxy("db", "bot1_banned_users")
col_suspended_features = _CollectionProxy("db", "bot1_suspended_features")
col_bot1_settings = _CollectionProxy("db", "bot1_settings")
col_referrals = _CollectionProxy("db", "bot1_referrals")
col_reviews = _CollectionProxy("db", "bot1_reviews")
col_rewards = _CollectionProxy("db", "bot3_rewards")
col_live_logs = _CollectionProxy("db", "bot2_live_terminal_logs")
col_msa_credits = _CollectionProxy("db", "bot1_msa_credits")
col_store_items = _CollectionProxy("db", "bot3_store_items")
col_milestones = _CollectionProxy("db", "bot3_milestones")
col_broadcasts = _CollectionProxy("db", "bot2_broadcasts")
col_bot1_backups = _CollectionProxy("backup_db", "bot1_backups")
col_bot1_restore_data = _CollectionProxy("backup_db", "bot1_restore_data")


def _mongo_tls_kwargs(uri: str | None) -> dict[str, Any]:
    """Enforce verified TLS for remote/SRV clusters; skip TLS for local plain mongodb:// test hosts."""
    u = (uri or "").strip().lower()
    if u.startswith("mongodb+srv://") or "tls=true" in u or "ssl=true" in u:
        return {"tls": True, "tlsCAFile": certifi.where()}
    if any(h in u for h in ("127.0.0.1", "localhost", "mongo-test")):
        return {}
    return {"tls": True, "tlsCAFile": certifi.where()}


def connect_db(is_reconnect: bool = False) -> bool:
    """Connect or reconnect to primary & backup MongoDB clusters."""
    try:
        old_client = _DB_STATE["client"]
        if is_reconnect and old_client is not None:
            try:
                old_client.close()
            except Exception:
                pass

        new_client = pymongo.MongoClient(
            MONGO_URI,
            maxPoolSize=50,
            minPoolSize=2,
            maxIdleTimeMS=45000,
            heartbeatFrequencyMS=10000,
            serverSelectionTimeoutMS=10000,
            connectTimeoutMS=10000,
            socketTimeoutMS=30000,
            retryWrites=True,
            retryReads=True,
            w="majority",
            **_mongo_tls_kwargs(MONGO_URI),
        )
        new_client.admin.command("ping")
        new_db = new_client[MONGO_DB_NAME]

        allowed_test_db = IS_TEST_ENV and (
            new_db.name.endswith("_Test")
            or new_db.name.endswith("_Staging")
            or os.getenv("ALLOW_TEST_DB", "false").lower() == "true"
        )
        if new_db.name != "MSANodeDB" and not allowed_test_db:
            logger.critical(
                f"❌ FATAL: MONGO_DB_NAME is '{new_db.name}' — must be 'MSANodeDB' in production (or '*_Test' with APP_ENV=test)."
            )
            if not is_reconnect:
                sys.exit(1)
            return False

        _DB_STATE["client"] = new_client
        _DB_STATE["db"] = new_db

        _bk_uri = BACKUP_MONGO_URI or MONGO_URI
        _bk_db = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
        old_bk = _DB_STATE["backup_client"]
        if not BACKUP_MONGO_URI:
            if not is_reconnect:
                logger.warning("⚠️ BACKUP_MONGO_URI not set — bot1 backup collections falling back to primary cluster!")
            new_bk_client = new_client
        else:
            if is_reconnect and old_bk is not None and old_bk is not old_client:
                try:
                    old_bk.close()
                except Exception:
                    pass
            try:
                new_bk_client = pymongo.MongoClient(
                    _bk_uri,
                    maxPoolSize=10,
                    minPoolSize=1,
                    maxIdleTimeMS=45000,
                    serverSelectionTimeoutMS=8000,
                    connectTimeoutMS=10000,
                    socketTimeoutMS=30000,
                    retryWrites=True,
                    w="majority",
                    **_mongo_tls_kwargs(_bk_uri),
                )
                new_bk_client.admin.command("ping")
            except Exception as _bke:
                logger.warning(f"⚠️ Backup cluster ping failed ({_bke}) — falling back to main client")
                new_bk_client = new_client

        _DB_STATE["backup_client"] = new_bk_client
        _DB_STATE["backup_db"] = new_bk_client[_bk_db]

        if is_reconnect:
            health_stats["db_reconnects"] += 1
            logger.info(f"✅ MongoDB auto-reconnected successfully (reconnect count: {health_stats['db_reconnects']})")
        else:
            logger.info(f"✅ Database guard passed: writing to '{new_db.name}'")
            logger.info("✅ MongoDB connected successfully")
            logger.info(f"✅ Backup cluster connected: {_bk_db}")
        return True

    except Exception as e:
        logger.error(f"❌ MongoDB connection failed: {e}")
        if not is_reconnect:
            sys.exit(1)
        return False


def _safe_create_index(collection: Any, keys: Any, **kwargs: Any) -> None:
    """Create or upgrade a MongoDB index safely without aborting sibling index creation on conflict."""
    try:
        collection.create_index(keys, **kwargs)
    except pymongo.errors.OperationFailure as op_err:
        if op_err.code in (85, 86):  # IndexOptionsConflict / IndexKeySpecsConflict
            try:
                existing = collection.index_information()
                key_spec = [(keys, 1)] if isinstance(keys, str) else list(keys)
                for idx_name, meta in existing.items():
                    if idx_name != "_id_" and list(meta.get("key", [])) == key_spec:
                        collection.drop_index(idx_name)
                        collection.create_index(keys, **kwargs)
                        logger.info(f"🔄 Upgraded conflicting index '{idx_name}' on '{collection.name}'")
                        return
            except Exception as retry_err:
                logger.warning(f"⚠️ Could not auto-upgrade index {keys} on '{getattr(collection, 'name', '?')}': {retry_err}")
                return
        logger.warning(f"⚠️ Index warning on '{getattr(collection, 'name', '?')}' ({keys}): {op_err}")
    except Exception as e:
        logger.warning(f"⚠️ Index creation error on '{getattr(collection, 'name', '?')}' ({keys}): {e}")


def init_database_indexes():
    """Create and verify all database indexes and deduplication constraints."""
    try:
        _safe_create_index(col_user_verification, "user_id", unique=True)
        _safe_create_index(col_msa_ids, "user_id", unique=True)
        try:
            col_msa_ids.drop_index("msa_number_1")
        except Exception:
            pass
        _safe_create_index(col_msa_ids, "msa_number", unique=True, sparse=True, name="msa_number_unique")
        _safe_create_index(col_pdfs, "ig_start_code")
        _safe_create_index(col_pdfs, "yt_start_code")
        _safe_create_index(col_pdfs, "index")
        _safe_create_index(col_ig_content, "cc_code")
        _safe_create_index(col_ig_content, "start_code")
        _safe_create_index(col_support_tickets, "user_id")
        _safe_create_index(col_support_tickets, "status")
        # Enterprise extra indexes
        _safe_create_index(col_banned_users, "user_id", unique=True)
        _safe_create_index(col_support_tickets, [("user_id", 1), ("status", 1)])
        _safe_create_index(col_support_tickets, "created_at")
        # Note: resolved_at index intentionally omitted — tickets are permanent, no TTL needed
        # Referral indexes
        _safe_create_index(col_referrals, [("referrer_id", 1)], name="ref_referrer_idx")
        _safe_create_index(col_referrals, [("referred_id", 1)], unique=True, name="ref_referred_unique")
        _safe_create_index(col_referrals, [("status", 1)], name="ref_status_idx")
        # MSA Credits indexes
        _safe_create_index(col_msa_credits, "user_id", unique=True, name="credits_user_idx")
        # Store items + milestones indexes
        _safe_create_index(col_store_items, "item_id", unique=True, name="store_item_id_idx")
        _safe_create_index(col_store_items, "active", name="store_active_idx", sparse=True)
        _safe_create_index(col_milestones, "refs_required", unique=True, name="milestone_refs_idx")
        # Reviews indexes — unique per user (no duplicates ever), stars filter, time sort
        _safe_create_index(col_reviews, "user_id", unique=True, name="reviews_user_idx")           # ← unique: 1 review per user, enforced at DB layer
        _safe_create_index(col_reviews, [("stars", -1)], name="reviews_stars_idx")
        _safe_create_index(col_reviews, [("submitted_at", -1)], name="reviews_time_idx", sparse=True)
        _safe_create_index(db["bot2_user_tracking"], "user_id", unique=True)
        _safe_create_index(db["bot1_state_persistence"], "key", unique=True)
        _safe_create_index(col_bot1_settings, "setting", unique=True)
        _safe_create_index(db["bot1_permanently_banned_msa"], "user_id", unique=True)
        _safe_create_index(db["bot1_permanently_banned_msa"], "msa_id", unique=True, sparse=True)
        _safe_create_index(col_bot1_backups, [("backup_date", -1)])
        _safe_create_index(col_bot1_backups, [("backup_type", 1)])
        _safe_create_index(col_broadcasts, [("index", -1)])
        _safe_create_index(col_broadcasts, "broadcast_id", unique=True)
        # ── Unique dedup index: prevents duplicate click-tracking rows even under concurrent load
        _safe_create_index(db["bot3_user_activity"], 
            [("user_id", 1), ("item_id", 1), ("click_type", 1)],
            unique=True,
            name="unique_user_item_click"
        )
        # ── Grace funnel indexes (vault nudge scheduler performance at scale) ──
        _safe_create_index(col_user_verification, "grace_consumed_at", name="grace_consumed_at_idx")
        _safe_create_index(col_user_verification, 
            [("grace_consumed", 1), ("vault_joined", 1), ("grace_consumed_at", 1)],
            name="grace_funnel_compound"
        )
        _safe_create_index(col_user_verification, "vault_nudge_2h_sent",  name="nudge_2h_idx",  sparse=True)
        _safe_create_index(col_user_verification, "vault_nudge_12h_sent", name="nudge_12h_idx", sparse=True)
        _safe_create_index(col_referrals, [("referrer_id", 1), ("status", 1), ("confirmed_at", -1)], name="leaderboard_compound")
        _safe_create_index(col_referrals, "confirmed_at", name="confirmed_at_idx", sparse=True)
        # ── Fast live-referral count per user (used on dashboard & referral panel) ──
        _safe_create_index(col_referrals, [("referrer_id", 1), ("status", 1)], name="ref_live_count_idx")
        # ── Credits leaderboard: sorted by balance descending (Top 3 query) ──
        _safe_create_index(col_msa_credits, [("balance", -1)], name="credits_balance_desc")
        _safe_create_index(col_user_verification, "referral_tier", name="referral_tier_idx", sparse=True)
        _safe_create_index(col_user_verification, "vault_nudge_24h_sent", name="nudge_24h_idx", sparse=True)
        _safe_create_index(col_user_verification, "vault_nudge_72h_sent", name="nudge_72h_idx", sparse=True)
        _safe_create_index(col_user_verification, "vault_nudge_7d_sent",  name="nudge_7d_idx",  sparse=True)
        # ── bot_unreachable index: speeds up all scheduler queries that skip blocked users ──
        _safe_create_index(col_user_verification, "bot_unreachable", name="bot_unreachable_idx", sparse=True)
        # ── Real TTL: auto-delete expired temp bans when ban_expires timestamp passes ──
        try:
            col_banned_users.drop_index("ban_expires_1")  # Drop old non-TTL hint index
        except Exception:
            pass
        _safe_create_index(col_banned_users, 
            [("ban_expires", 1)],
            expireAfterSeconds=0,
            name="ban_expires_ttl",
            sparse=True
        )
        # ── Real TTL: auto-purge bot1 snapshots older than 90 days ──────────────────
        _safe_create_index(col_bot1_backups, 
            [("backup_date", 1)],
            expireAfterSeconds=90 * 24 * 3600,  # 90 days
            name="backup_ttl_90d"
        )
        # ── TTL: auto-expire stale FSM screen states after 24 hours ──────────────
        _safe_create_index(
            db["bot1_fsm_states"],
            [("updated_at", 1)],
            expireAfterSeconds=24 * 3600,
            name="fsm_ttl_24h",
        )
        # ── TTL: auto-expire stale feature suspensions after 90 days ──────────────
        try:
            try:
                col_suspended_features.drop_index("suspended_at_ttl_90d")
            except Exception:
                pass
            _safe_create_index(col_suspended_features, 
                [("suspended_at", 1)],
                expireAfterSeconds=90 * 24 * 3600,  # 90 days
                sparse=True,
                name="suspended_at_ttl_90d"
            )
        except Exception:
            pass
        logger.info("✅ Database indexes created/verified (including TTL: ban_expires, backup_date, suspended_at)")
    except Exception as idx_error:
        logger.warning(f"⚠️ Index creation warning: {idx_error}")

    # ── Drop any legacy TTL index on resolved_at (all variants) ───────────────────────
    try:
        for _idx_name in ("resolved_at_1", "resolved_at_ttl_180d", "resolved_at_ttl_30d"):
            try:
                col_support_tickets.drop_index(_idx_name)
            except Exception:
                pass
        logger.info("✅ Ticket TTL cleared — tickets are permanent, no auto-deletion")
    except Exception as ttl_err:
        logger.warning(f"⚠️ Ticket TTL drop warning: {ttl_err}")

    # ── Startup orphan cleanup: fix grace docs missing grace_consumed_at ──────────────
    try:
        _orphan_result = col_user_verification.update_many(
            {
                "grace_consumed": True,
                "$or": [
                    {"grace_consumed_at": {"$exists": False}},
                    {"grace_consumed_at": None},
                ]
            },
            {"$set": {"grace_consumed_at": now_local()}}  # Set to now so scheduler picks them up
        )
        if _orphan_result.modified_count:
            logger.info(f"✅ Patched {_orphan_result.modified_count} orphan grace docs (missing grace_consumed_at)")
    except Exception as _orp_err:
        logger.warning(f"⚠️ Orphan grace patch warning: {_orp_err}")

    # ── Partial unique: prevent duplicate open tickets per user ──────────
    try:
        _safe_create_index(col_support_tickets, 
            [("user_id", 1)],
            unique=True,
            partialFilterExpression={"status": "open"},
            name="unique_open_ticket_per_user"
        )
        logger.info("✅ Unique partial index: one open ticket per user enforced")
    except Exception as uniq_err:
        logger.warning(f"⚠️ Partial unique index warning (may already exist): {uniq_err}")

    # ── Backup dedup index: one backup summary per bot/window key ───────────
    try:
        _safe_create_index(col_bot1_backups, 
            [("bot", 1), ("window_key", 1)],
            unique=True,
            sparse=True,
            name="unique_bot_window_key"
        )
        logger.info("✅ Backup dedup index active: unique (bot, window_key)")
    except Exception as bidx_err:
        logger.warning(f"⚠️ Backup dedup index warning: {bidx_err}")

    # ── Growth Feature Indexes ────────────────────────────────────────────────
    try:
        _safe_create_index(col_user_verification, "last_content_access_at", name="last_access_idx",        sparse=True)
        _safe_create_index(col_user_verification, "onboarding_started_at",  name="onboarding_ts_idx",      sparse=True)
        _safe_create_index(col_user_verification, "onboarding_step",        name="onboarding_step_idx",    sparse=True)
        _safe_create_index(col_user_verification, "bot_blocked_at",         name="bot_blocked_idx",        sparse=True)
        _safe_create_index(col_user_verification, "first_name",             name="first_name_idx",         sparse=True)
        _safe_create_index(col_user_verification, "streak_nudge_sent",      name="streak_nudge_idx",       sparse=True)
        logger.info("✅ Growth feature indexes created/verified")
    except Exception as _gidx_err:
        logger.warning(f"⚠️ Growth index warning: {_gidx_err}")


if os.getenv("BOT1_SKIP_AUTO_CONNECT", "0") != "1":
    if not connect_db(is_reconnect=False):
        sys.exit(1)
    init_database_indexes()
