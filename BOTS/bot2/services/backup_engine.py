"""Bot 2 module: `bot2.services.backup_engine`."""
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pymongo import ASCENDING, MongoClient
import asyncio
import html
import certifi
import json
import os
import zlib

import bson
from bson.binary import Binary

from bot2.config import DISABLE_GDRIVE_IN_TEST, MONGO_URI, _GDRIVE_FOLDER_NAMES
from bot2.database import col_backup_history

"""
MSA Node — Unified Backup Scheduler System (v3 — Complete)

Provides:
  - _LOCAL_ROOT            : Base path for local JSON backup folders
  - create_manual_zip      : Export bot collections from PROD → in-memory ZIP
  - force_backup_to_cluster: Snapshot bot collections → MSANodeBackups cluster
  - list_available_local_backups: List available month folders on disk
  - monthly_gdrive_upload  : Upload a monthly local ZIP folder to Google Drive
  - present_gdrive_upload  : Upload present MSANodeBackups records → GDrive, then delete
  - weekly_backup_scheduler: Async task — weekly Sunday 23:59 UTC auto-backup
  - monthly_export_scheduler: Async task — last day of month 23:59 UTC ZIP delivery

Backup tiers:
  1. Manual (instant) → create_manual_zip / force_backup_to_cluster
  2. Weekly auto-scheduler (Sunday 23:59 UTC) → MSANodeBackups cluster
  3. Monthly ZIP (last day 23:59 UTC) → Local folder
  4. GDrive upload (manual or auto) → permanent remote storage
"""


import io


import logging


import zipfile


from calendar import monthrange


logger = logging.getLogger(__name__)


_LOCAL_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "MSANode_Local_Backups",
)


_IS_RENDER = os.environ.get("RENDER", "").lower() in ("true", "1", "yes")


_BOT1_GDRIVE_FOLDER_ID = ""  # set after load_dotenv


_BOT2_GDRIVE_FOLDER_ID = ""  # set after load_dotenv


_BOT3_GDRIVE_FOLDER_ID = ""  # set after load_dotenv


_TTL_SECONDS = 90 * 24 * 3600


_BOT_COLLECTIONS = {
    "bot1": [
        # ── Core user data ───────────────────────────────────────────────────────
        "bot1_msa_ids",
        "bot1_user_verification",
        "bot1_support_tickets",
        "bot1_banned_users",
        "bot1_suspended_features",
        "bot1_permanently_banned_msa",
        "bot1_offline_log",
        "bot1_settings",
        # ── Economy & Credits (explicitly listed — also auto-discovered, but safer) ──
        "bot1_referrals",
        "bot1_msa_credits",
        "bot1_reviews",
        "bot1_state_persistence",
        # ── Cross-bot collections used by Bot 1 (NOT auto-discovered — different prefix) ──
        "bot3_store_items",        # Vault Shop inventory — Bot 1 reads/serves this
        "bot3_milestones",         # Referral milestone tiers — Bot 1 tracks progress
        "bot3_rewards",            # Referral reward pool — Bot 1 delivers rewards
        "bot2_user_tracking",      # Source attribution (IG/YT/IGCC) — critical for rewards
    ],
    "bot2": [
        # ── Broadcasts (critical — rebuilding lost broadcasts is impossible) ──
        "bot2_broadcasts",
        # ── Admin & Auth ─────────────────────────────────────────────────────
        "bot2_admins",             # Admin records & permissions
        "bot2_access_attempts",
        # ── Runtime State (restart recovery) ─────────────────────────────────
        "bot2_runtime_state",      # Broadcast position, scheduler state
        # ── User Data ────────────────────────────────────────────────────────
        "bot2_user_tracking",
        # ── Logs (lower priority — have TTLs) ────────────────────────────────
        "bot2_live_terminal_logs",
        "bot2_cleanup_logs",
        "bot2_cleanup_backups",
        "bot2_backup_history",     # Permanent audit log of all backup actions
    ],
    # ── Bot 3 — strictly isolated, never mixed with bot1/bot2 ──────────────
    "bot3": [
        "bot3_pdfs",
        "bot3_ig_content",
        "bot3_admins",
        "bot3_settings",
        "bot3_banned_users",
        "bot3_logs",
        "bot3_user_activity",
    ],
}


def _ensure_ttl_index(col):
    """Create 90-day TTL index on backup_date field (idempotent)."""
    try:
        col.create_index(
            [("backup_date", ASCENDING)],
            expireAfterSeconds=_TTL_SECONDS,
            name="backup_ttl_90d",
            background=True
        )
    except Exception as e:
        # Non-fatal: backup cluster may have transient SSL/network issues.
        # Silenced to DEBUG so it doesn't pollute startup logs.
        logger.debug(f"[BACKUP] TTL index setup skipped (non-fatal): {type(e).__name__}")


def _backup_mongo_client(uri: str, **kwargs) -> MongoClient:
    """Create a MongoClient using verified certifi TLS for Atlas and plain TCP for local Docker."""
    opts = {
        "serverSelectionTimeoutMS": 10000,
    }
    u = (uri or "").lower()
    is_local = "://127.0.0.1" in u or "://localhost" in u
    if not is_local:
        opts["tlsCAFile"] = certifi.where()
    opts.update(kwargs)
    return MongoClient(uri, **opts)


def _get_gdrive_service():
    if DISABLE_GDRIVE_IN_TEST:
        raise RuntimeError("Google Drive is disabled in test mode (DISABLE_GDRIVE_IN_TEST=true)")
    """Build and return an authenticated Google Drive service object."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    _project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    token_path = os.path.join(_project_root, "token.json")

    SCOPES = ["https://www.googleapis.com/auth/drive"]
    creds = None

    gdrive_env_json = os.getenv("GDRIVE_TOKEN_JSON", "").strip()
    if gdrive_env_json:
        creds = Credentials.from_authorized_user_info(json.loads(gdrive_env_json), SCOPES)
    elif os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            raise RuntimeError(
                "Google Drive token.json (or GDRIVE_TOKEN_JSON) missing or invalid. "
                "Re-run the OAuth flow to generate a fresh token."
            )
        if not gdrive_env_json:
            with open(token_path, "w", encoding="utf-8") as f:
                f.write(creds.to_json())

    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _gdrive_file_exists(service, filename: str, folder_id: str) -> bool:
    """Return True if a file with this exact name already exists in the GDrive folder."""
    query = (
        f"name='{filename}' and "
        f"'{folder_id}' in parents and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)").execute()
    return len(results.get("files", [])) > 0


def _gdrive_upload_bytes(service, zip_bytes: bytes, filename: str, folder_id: str) -> str:
    """Upload bytes as a file to GDrive into a flat folder, return the file ID."""
    from googleapiclient.http import MediaIoBaseUpload
    meta = {"name": filename, "parents": [folder_id]}
    media = MediaIoBaseUpload(io.BytesIO(zip_bytes), mimetype="application/zip", resumable=True)
    f = service.files().create(body=meta, media_body=media, fields="id").execute()
    return f.get("id", "")


def _gdrive_get_or_create_folder(service, name: str, parent_id: str) -> str:
    """
    Get an existing Google Drive subfolder by name inside parent_id,
    or create it if it doesn't exist. Returns the folder ID.
    This is the core engine behind smart auto-hierarchy creation.
    """
    query = (
        f"name='{name}' and "
        f"'{parent_id}' in parents and "
        "mimeType='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)", pageSize=5).execute()
    files = results.get("files", [])
    if files:
        return files[0]["id"]
    # Folder doesn't exist — create it
    meta = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent_id]
    }
    folder = service.files().create(body=meta, fields="id").execute()
    return folder["id"]


def _gdrive_get_week_label(dt) -> str:
    """
    Return the week folder label for a given date, e.g.:
    'Week 4 — Mon 22 – Sun 28'
    Weeks are based on day-of-month groups: 1-7, 8-14, 15-21, 22-28, 29-31.
    """
    import calendar
    day = dt.day
    week_num = (day - 1) // 7 + 1
    # Calculate the start and end days of the week
    week_start_day = (week_num - 1) * 7 + 1
    _, last_in_month = calendar.monthrange(dt.year, dt.month)
    week_end_day = min(week_num * 7, last_in_month)
    # Build the start and end date objects
    start_dt = dt.replace(day=week_start_day)
    end_dt   = dt.replace(day=week_end_day)
    # Format: "Week 4 — Mon 22 – Sun 28"
    start_str = start_dt.strftime("%a %d")
    end_str   = end_dt.strftime("%a %d")
    return f"Week {week_num} — {start_str} – {end_str}"


def _gdrive_smart_folder_for_date(service, root_folder_id: str, dt) -> str:
    """
    Auto-create and return the target GDrive folder ID for a given datetime.
    Creates the full hierarchy: Root → Year → Month Year → Week label.

    Example: 'MSANode_Bot1_Backups/2026/July 2026/Week 4 — Mon 22 – Sun 28'
    Returns: The week-level folder ID where the daily zip file should be uploaded.
    """
    year_label  = str(dt.year)                            # e.g. "2026"
    month_label = dt.strftime("%B %Y")                    # e.g. "July 2026"
    week_label  = _gdrive_get_week_label(dt)              # e.g. "Week 4 — Mon 22 – Sun 28"

    year_id  = _gdrive_get_or_create_folder(service, year_label, root_folder_id)
    month_id = _gdrive_get_or_create_folder(service, month_label, year_id)
    week_id  = _gdrive_get_or_create_folder(service, week_label, month_id)
    return week_id


def _gdrive_upload_to_hierarchy(service, zip_bytes: bytes, filename: str, root_folder_id: str, dt=None) -> str:
    """
    Upload a daily zip file into the smart hierarchy:
        Root → Year → 'Month Year' → 'Week N — Mon DD – Sun DD' → filename.zip

    If dt is None, today's UTC date is used.
    Returns the GDrive file ID.
    """
    from googleapiclient.http import MediaIoBaseUpload
    if dt is None:
        dt = datetime.now(timezone.utc)
    
    target_folder_id = _gdrive_smart_folder_for_date(service, root_folder_id, dt)
    
    meta  = {"name": filename, "parents": [target_folder_id]}
    media = MediaIoBaseUpload(io.BytesIO(zip_bytes), mimetype="application/zip", resumable=True)
    f = service.files().create(body=meta, media_body=media, fields="id").execute()
    return f.get("id", "")


def _export_bot_collections(prod_db, bot_name: str) -> dict:
    """
    Export all collections for a bot from PROD DB.
    Returns: { col_name: { count, documents:[...] } }
    """
    result = {}
    cols = _BOT_COLLECTIONS.get(bot_name, [])
    # Also try any extra collections that match the prefix but aren't hardcoded
    all_db_cols = prod_db.list_collection_names()
    prefix = f"{bot_name}_"
    # Never auto-include backup stores or ephemeral FSM state: a snapshot containing
    # previous snapshots grows every day until it breaks the 16 MB document limit.
    _skip_suffixes = ("_backups", "_restore_data", "_fsm_states")
    extra = [c for c in all_db_cols
             if c.startswith(prefix) and c not in cols and not c.endswith(_skip_suffixes)]
    all_cols = list(cols) + extra

    for col_name in all_cols:
        try:
            docs = []
            for d in prod_db[col_name].find({}):
                d["_id"] = str(d["_id"])
                docs.append(d)
            result[col_name] = {"count": len(docs), "documents": docs}
        except Exception as e:
            result[col_name] = {"count": 0, "error": str(e)}
    return result


# MongoDB rejects documents over 16 MB. Snapshots stay in the plain `data` field while
# small (fully backward compatible) and switch to zlib-compressed JSON above this size.
_SNAPSHOT_PLAIN_MAX_BYTES = 14 * 1024 * 1024
_SNAPSHOT_COMPRESSED_MAX_BYTES = 15 * 1024 * 1024  # stay under MongoDB's 16 MB document cap


def _pack_snapshot(collections: dict) -> dict:
    """Return the snapshot payload fields: plain `data`, or compressed `data_gz` when large."""
    try:
        if len(bson.encode({"data": collections})) <= _SNAPSHOT_PLAIN_MAX_BYTES:
            return {"data": collections, "data_format": "plain"}
    except Exception:
        pass  # un-encodable / oversized → compress
    raw = json.dumps(collections, default=str, ensure_ascii=False).encode("utf-8")
    packed = zlib.compress(raw, 9)
    if len(packed) > _SNAPSHOT_COMPRESSED_MAX_BYTES:
        raise ValueError(
            f"Snapshot too large even compressed ({len(packed) / 1_048_576:.1f} MB > 15 MB) — "
            "split backups per collection before data grows further"
        )
    logger.info(f"[BACKUP] Snapshot compressed: {len(raw) / 1_048_576:.1f} MB → {len(packed) / 1_048_576:.1f} MB")
    return {"data_gz": Binary(packed), "data_format": "json+zlib"}


def _unpack_snapshot(record: dict) -> dict:
    """Read collections from a snapshot record in either storage format."""
    if not record:
        return {}
    if record.get("data_gz") is not None:
        try:
            return json.loads(zlib.decompress(bytes(record["data_gz"])).decode("utf-8"))
        except Exception as e:
            logger.error(f"[BACKUP] Could not decompress snapshot {record.get('_id')}: {e}")
            return {}
    data = record.get("data")
    return data if isinstance(data, dict) else {}


def _build_zip_from_collections(bot_name: str, collections: dict) -> io.BytesIO:
    """Package collections dict into an in-memory ZIP of JSON files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for col_name, col_data in collections.items():
            docs = col_data.get("documents", [])
            payload = json.dumps(docs, default=str, indent=2, ensure_ascii=False)
            zf.writestr(f"{col_name}.json", payload)
        meta = {
            "bot": bot_name,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "collections": {k: v.get("count", 0) for k, v in collections.items()},
        }
        zf.writestr("_metadata.json", json.dumps(meta, indent=2))
    buf.seek(0)
    return buf


def create_manual_zip(bot_name: str, mongo_uri: str, db_name: str) -> io.BytesIO:
    """
    Export all of a bot's live collections from PROD → in-memory BytesIO ZIP.
    Called as: await loop.run_in_executor(None, create_manual_zip, "bot1", MONGO_URI, MONGO_DB_NAME)
    Returns a seeked BytesIO ready for .read().
    """
    client = _backup_mongo_client(mongo_uri, serverSelectionTimeoutMS=10000)
    try:
        db = client[db_name]
        collections = _export_bot_collections(db, bot_name)
        return _build_zip_from_collections(bot_name, collections)
    finally:
        client.close()


def force_backup_to_cluster(
    bot_name: str,
    mongo_uri: str,
    db_name: str,
    backup_mongo_uri: str = None,
    backup_db_name: str = "MSANodeBackups",
) -> dict:
    """
    Snapshot all of a bot's live collections → MSANodeBackups cluster.
    Returns: { status: "ok"|"error", collections: int, docs: int, error: str }
    Called as: await loop.run_in_executor(None, force_backup_to_cluster, "bot1", ...)
    """
    _write_uri = backup_mongo_uri or mongo_uri
    _write_db  = backup_db_name if backup_mongo_uri else db_name

    try:
        prod_client = _backup_mongo_client(mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_client  = _backup_mongo_client(_write_uri)
        prod_db = prod_client[db_name]
        bkp_db  = bkp_client[_write_db]

        collections = _export_bot_collections(prod_db, bot_name)
        prod_client.close()

        col_count = len(collections)
        doc_count = sum(v.get("count", 0) for v in collections.values())
        now = datetime.now(timezone.utc)
        ts  = now.strftime("%Y%m%d_%H%M%S")

        # Store full snapshot in MSANodeBackups
        bkp_col = bkp_db[f"bot{bot_name[-1]}_backups"] if bot_name.startswith("bot") else bkp_db["bot_backups"]
        _ensure_ttl_index(bkp_col)

        snap = {
            "bot":         bot_name,
            "backup_date": now,
            "backup_type": "force",
            "window_key":  ts,
            "collections": col_count,
            "docs":        doc_count,
            **_pack_snapshot(collections),
        }
        bkp_col.insert_one(snap)
        bkp_client.close()

        return {"status": "ok", "collections": col_count, "docs": doc_count}

    except Exception as e:
        logger.error(f"[BACKUP] force_backup_to_cluster failed for {bot_name}: {e}")
        return {"status": "error", "error": str(e), "collections": 0, "docs": 0}


def list_available_local_backups(bot_name: str) -> list:
    """
    Scan _LOCAL_ROOT/<bot_name>/ and return a sorted list of month folder names.
    E.g. ["January 2026", "February 2026"]
    """
    bot_dir = os.path.join(_LOCAL_ROOT, bot_name)
    if not os.path.isdir(bot_dir):
        return []

    months = []
    for year_folder in sorted(os.listdir(bot_dir)):
        year_path = os.path.join(bot_dir, year_folder)
        if not os.path.isdir(year_path):
            continue
        for month_folder in sorted(os.listdir(year_path)):
            month_path = os.path.join(year_path, month_folder)
            if os.path.isdir(month_path):
                months.append(month_folder)

    return months


def monthly_gdrive_upload(
    bot_name: str,
    month_label: str,
    mongo_uri: str,
    backup_mongo_uri: str = None,
    backup_db_name: str = "MSANodeBackups",
    cutoff_date: datetime = None,
) -> dict:
    """
    Package the local monthly backup folder into a ZIP and upload to Google Drive.

    IMPORTANT: This function DOES NOT apply any TTL/auto-deletion flags and does
    NOT delete any local or cluster data. Call apply_gdrive_ttl_flag() separately
    ONLY after the user explicitly confirms they want to enable auto-deletion.

    Args:
        bot_name:        "bot1" or "bot2"
        month_label:     e.g. "March 2026" (matches folder name in _LOCAL_ROOT)
        mongo_uri:       production URI (not used for data — only kept for signature compat)
        backup_mongo_uri: backup cluster URI (not used here — see apply_gdrive_ttl_flag)
        backup_db_name:  backup DB name
        cutoff_date:     optional UTC datetime upper bound — only files on/before this
                         date are included in the ZIP (default = now UTC).
                         Handles partial months (e.g. April when today is April 15).

    Returns:
        {
          status:    "success" | "error",
          zip_name:  filename,
          size_mb:   float,
          file_id:   GDrive file ID,
          weeks_included: list[str],   # e.g. ["Week 1", "Week 2"]
          days_count: int,             # number of day folders included
          cutoff_str: "2026-04-15",
          message:   str,
        }
    """
    if cutoff_date is None:
        cutoff_date = datetime.now(timezone.utc)

    try:
        # ── Find the local month folder ─────────────────────────────────────
        year      = month_label.split()[-1]
        month_dir = os.path.join(_LOCAL_ROOT, bot_name, year, month_label)

        if not os.path.isdir(month_dir):
            return {"status": "error", "message": f"Local folder not found: {month_dir}"}

        cutoff_str = cutoff_date.strftime("%Y-%m-%d")

        # ── Collect files respecting cutoff ────────────────────────────────
        # Structure: month_dir / Week N / YYYY-MM-DD / *.json
        # Include a day folder only if its name (YYYY-MM-DD) <= cutoff_str.
        included_weeks: set = set()
        days_count = 0
        file_list: list = []  # list of (abs_path, zip_arcname)

        for week_name in sorted(os.listdir(month_dir)):
            week_path = os.path.join(month_dir, week_name)
            if not os.path.isdir(week_path):
                continue
            for day_name in sorted(os.listdir(week_path)):
                if day_name > cutoff_str:
                    continue  # future date — skip
                day_path = os.path.join(week_path, day_name)
                if not os.path.isdir(day_path):
                    continue
                for fname in os.listdir(day_path):
                    fpath = os.path.join(day_path, fname)
                    arcname = os.path.join(month_label, week_name, day_name, fname)
                    file_list.append((fpath, arcname))
                included_weeks.add(week_name)
                days_count += 1

        if not file_list:
            return {
                "status":  "error",
                "message": f"No backup files found on or before {cutoff_str} in {month_dir}",
            }

        # ── Build ZIP in-memory ─────────────────────────────────────────────
        ts_str   = cutoff_date.strftime("%Y%m%d_%H%M%S")
        zip_name = f"monthly_{bot_name}_{month_label.replace(' ', '_')}_till_{cutoff_str}_{ts_str}.zip"

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for fpath, arcname in file_list:
                zf.write(fpath, arcname)
        zip_bytes = buf.getvalue()
        size_mb   = len(zip_bytes) / (1024 * 1024)

        # ── Upload to GDrive (duplicate guard) ─────────────────────────────
        service = _get_gdrive_service()
        if bot_name == "bot1":   target_folder = _BOT1_GDRIVE_FOLDER_ID
        elif bot_name == "bot2": target_folder = _BOT2_GDRIVE_FOLDER_ID
        else:                    target_folder = _BOT3_GDRIVE_FOLDER_ID

        if _gdrive_file_exists(service, zip_name, target_folder):
            return {"status": "error", "message": f"File '{zip_name}' already exists in GDrive."}

        file_id = _gdrive_upload_bytes(service, zip_bytes, zip_name, target_folder)

        return {
            "status":          "success",
            "zip_name":        zip_name,
            "size_mb":         size_mb,
            "file_id":         file_id,
            "weeks_included":  sorted(included_weeks),
            "days_count":      days_count,
            "cutoff_str":      cutoff_str,
            "message":         "Upload successful",
        }

    except Exception as e:
        logger.error(f"[BACKUP] monthly_gdrive_upload failed: {e}")
        return {"status": "error", "message": str(e)}


def apply_gdrive_ttl_flag(
    bot_name: str,
    file_id: str,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
    month_label: str = "",
    cutoff_str: str = "",
) -> dict:
    """
    Mark MSANodeBackups records as gdrive_uploaded=True for the given bot_name.
    Only records with backup_date on/before cutoff_str are flagged.

    IMPORTANT:
    - Only call this AFTER explicit user confirmation in the Telegram UI.
    - Does NOT delete any data. The 90-day TTL index on backup_date handles
      actual expiry automatically within MongoDB (not triggered here).
    - Main DB (MSANodeDB) NEVER touched.

    Returns: { status, updated_count, message }
    """
    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[backup_db_name]
        bkp_col    = bkp_db[f"bot{bot_name[-1]}_backups"]

        filter_q: dict = {"bot": bot_name}
        if cutoff_str:
            # Only flag records whose window_key (YYYY-MM-DD) is <= cutoff_str
            filter_q["window_key"] = {"$lte": cutoff_str}

        result = bkp_col.update_many(
            filter_q,
            {"$set": {
                "gdrive_uploaded":    True,
                "gdrive_file_id":     file_id,
                "gdrive_uploaded_at": datetime.now(timezone.utc),
            }}
        )
        updated_count = result.modified_count
        bkp_client.close()

        logger.info(f"[BACKUP] GDrive TTL flag applied: {updated_count} records for {bot_name} ≤ {cutoff_str}")

        return {
            "status":        "ok",
            "updated_count": updated_count,
            "message":       f"auto-deletion flag set on {updated_count} record(s) in MSANodeBackups",
        }

    except Exception as e:
        logger.error(f"[BACKUP] apply_gdrive_ttl_flag failed for {bot_name}: {e}")
        return {"status": "error", "updated_count": 0, "message": str(e)}


def present_gdrive_upload(
    bot_name: str,
    prod_mongo_uri: str,
    prod_db_name: str = "MSANodeDB",
    backup_mongo_uri: str = None,
    backup_db_name: str = "MSANodeBackups",
) -> dict:
    """
    Snapshot the bot's LIVE collections from the production cluster (MSANodeDB),
    package them as a ZIP, and upload to Google Drive.

    NOTE: Production data is NEVER deleted — this is a read-only snapshot upload.
    The backup cluster (MSANodeBackups) is not used here due to SSL issues.

    Args:
        bot_name:      "bot1" or "bot2"
        prod_mongo_uri: production cluster URI
        prod_db_name:  production DB name  (default: MSANodeDB)

    Returns:
        { status: "success"|"error", zip_name, size_mb, file_id, doc_count, message }
    """
    try:
        # ── Read from production DB ──────────────────────────────────────────
        prod_client = _backup_mongo_client(prod_mongo_uri, serverSelectionTimeoutMS=10000)
        prod_db     = prod_client[prod_db_name]

        collections = _export_bot_collections(prod_db, bot_name)
        prod_client.close()

        doc_count = sum(v.get("count", 0) for v in collections.values())

        if doc_count == 0:
            return {"status": "error", "message": f"No data found in production DB for {bot_name} — skipping upload."}

        # ── Build ZIP in-memory ──────────────────────────────────────────────
        ts_str   = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        zip_name = f"present_gdrive_{bot_name}_{ts_str}.zip"

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            meta = {
                "bot":         bot_name,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "total_docs":  doc_count,
                "source":      prod_db_name,
                "note":        "Snapshot of live production data — nothing deleted",
            }
            zf.writestr("_metadata.json", json.dumps(meta, default=str, indent=2))
            for col_name, col_data in collections.items():
                docs    = col_data.get("documents", [])
                payload = json.dumps(docs, default=str, indent=2, ensure_ascii=False)
                zf.writestr(f"{col_name}.json", payload)

        zip_bytes = buf.getvalue()
        size_mb   = len(zip_bytes) / (1024 * 1024)

        # ── Upload to GDrive (no duplicates) ───────────────────────────────
        service = _get_gdrive_service()
        if bot_name == "bot1": target_folder = _BOT1_GDRIVE_FOLDER_ID
        elif bot_name == "bot2": target_folder = _BOT2_GDRIVE_FOLDER_ID
        else: target_folder = _BOT3_GDRIVE_FOLDER_ID
        if _gdrive_file_exists(service, zip_name, target_folder):
            return {"status": "error", "message": f"File '{zip_name}' already exists in GDrive."}

        file_id = _gdrive_upload_bytes(service, zip_bytes, zip_name, target_folder)

        # ── Log to production DB history ─────────────────────────────────────
        try:
            _log_present_gdrive_prod(bot_name, zip_name, doc_count, prod_mongo_uri, prod_db_name)
        except Exception:
            pass

        return {
            "status":    "success",
            "zip_name":  zip_name,
            "size_mb":   size_mb,
            "file_id":   file_id,
            "doc_count": doc_count,
            "message":   f"Uploaded {zip_name} to GDrive ({doc_count:,} docs). Production data untouched.",
        }

    except Exception as e:
        logger.error(f"[BACKUP] present_gdrive_upload failed for {bot_name}: {e}")
        return {"status": "error", "message": str(e)}


def list_cluster_backup_months(
    bot_name: str,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
) -> list:
    """
    Return a deduplicated, sorted list of month+year groups available in the
    MSANodeBackups cluster for bot_name.

    Each entry is a dict:
      {
        "label":   "April 2026",   # human-readable month label
        "year":    2026,
        "month":   4,              # integer 1–12
        "count":   15,             # number of daily snapshots stored
        "earliest": "2026-04-01",  # first backup_date in that month (YYYY-MM-DD)
        "latest":   "2026-04-15",  # last  backup_date in that month (YYYY-MM-DD)
      }

    Results are returned newest-month-first.  Only entries with backup_date ≤
    now (UTC) are included — no future-dated records are ever shown.
    """
    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[backup_db_name]
        col_name   = f"bot{bot_name[-1]}_backups" if bot_name.startswith("bot") else "bot_backups"
        bkp_col    = bkp_db[col_name]

        now = datetime.now(timezone.utc)

        # Pull only the backup_date + window_key — exclude heavy 'data' field
        cursor = bkp_col.find(
            {"bot": bot_name, "backup_date": {"$lte": now}},
            {"backup_date": 1, "window_key": 1, "_id": 0}
        )

        # Group by (year, month)
        month_map: dict = {}  # key = (year, month)  →  {count, min_date, max_date}
        for rec in cursor:
            bd = rec.get("backup_date")
            if not bd:
                continue
            # Ensure timezone-aware datetime
            if bd.tzinfo is None:
                bd = bd.replace(tzinfo=timezone.utc)
            key = (bd.year, bd.month)
            if key not in month_map:
                month_map[key] = {"count": 0, "min_date": bd, "max_date": bd}
            month_map[key]["count"]   += 1
            if bd < month_map[key]["min_date"]:
                month_map[key]["min_date"] = bd
            if bd > month_map[key]["max_date"]:
                month_map[key]["max_date"] = bd

        bkp_client.close()

        # Build result list, sorted newest first
        result = []
        for (year, month), info in sorted(month_map.items(), key=lambda x: x[0], reverse=True):
            label = datetime(year, month, 1).strftime("%B %Y")  # e.g. "April 2026"
            result.append({
                "label":    label,
                "year":     year,
                "month":    month,
                "count":    info["count"],
                "earliest": info["min_date"].strftime("%Y-%m-%d"),
                "latest":   info["max_date"].strftime("%Y-%m-%d"),
            })

        return result

    except Exception as e:
        logger.error(f"[BACKUP] list_cluster_backup_months failed for {bot_name}: {e}")
        return []


def download_cluster_backup_for_month(
    bot_name: str,
    year: int,
    month: int,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
    cutoff_date: datetime = None,
) -> tuple:
    """
    Download all backup records for bot_name in the given (year, month) from
    MSANodeBackups, merging and deduplicating them into a single in-memory ZIP.

    - cutoff_date: timezone-aware UTC datetime upper bound (default = now).
      Only records with backup_date <= cutoff_date are included.
    - Records are merged collection-by-collection. Documents with the same
      '_id' are deduplicated — the latest snapshot's version is kept.
    - Does NOT modify or delete any records. Read-only.
    - Strictly scoped to bot_name — no other bot's data is touched.

    Returns: (zip_bytes: bytes, filename: str)  or  (None, None) on error.
    """
    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[backup_db_name]
        col_name   = f"bot{bot_name[-1]}_backups" if bot_name.startswith("bot") else "bot_backups"
        bkp_col    = bkp_db[col_name]

        if cutoff_date is None:
            cutoff_date = datetime.now(timezone.utc)

        # Month boundaries (inclusive start, inclusive end clipped to cutoff)
        month_start = datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc)
        # Last second of the month or cutoff_date — whichever is earlier
        if month + 1 > 12:
            month_end_naive = datetime(year + 1, 1, 1) - timedelta(seconds=1)
        else:
            month_end_naive = datetime(year, month + 1, 1) - timedelta(seconds=1)
        month_end = month_end_naive.replace(tzinfo=timezone.utc)
        effective_end = min(month_end, cutoff_date)

        # Fetch all records for this bot in the date range, oldest first
        records = list(
            bkp_col.find(
                {
                    "bot": bot_name,
                    "backup_date": {"$gte": month_start, "$lte": effective_end},
                }
            ).sort("backup_date", 1)  # oldest first → newest overwrites
        )
        bkp_client.close()

        if not records:
            return None, None

        # ── Merge all records, deduplicate by _id per collection ──────────────
        # We iterate oldest→newest so the newest record's version of each doc wins.
        merged: dict = {}  # col_name → {str(_id): doc}

        for rec in records:
            collections_data = _unpack_snapshot(rec)
            for col_name_in_rec, col_data in collections_data.items():
                docs = col_data.get("documents", [])
                if col_name_in_rec not in merged:
                    merged[col_name_in_rec] = {}
                for doc in docs:
                    if not isinstance(doc, dict):
                        continue
                    doc_id = str(doc.get("_id", id(doc)))
                    merged[col_name_in_rec][doc_id] = doc

        # ── Package into ZIP ───────────────────────────────────────────────────
        ts_str    = effective_end.strftime("%Y%m%d")
        month_lbl = datetime(year, month, 1).strftime("%B_%Y")
        filename  = f"{bot_name}_cluster_backup_{month_lbl}_till_{ts_str}.zip"

        buf = io.BytesIO()
        total_docs = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for col_name_out, id_map in merged.items():
                docs_list = list(id_map.values())
                total_docs += len(docs_list)
                payload = json.dumps(docs_list, default=str, indent=2, ensure_ascii=False)
                zf.writestr(f"{col_name_out}.json", payload)

            meta = {
                "bot":            bot_name,
                "month":          f"{year}-{month:02d}",
                "records_merged": len(records),
                "total_docs":     total_docs,
                "cutoff_date":    effective_end.isoformat(),
                "exported_at":    datetime.now(timezone.utc).isoformat(),
                "note":           "Deduplicated merge of all daily snapshots in this month range.",
            }
            zf.writestr("_metadata.json", json.dumps(meta, indent=2))

        buf.seek(0)
        return buf.read(), filename

    except Exception as e:
        logger.error(f"[BACKUP] download_cluster_backup_for_month failed for {bot_name} {year}-{month}: {e}")
        return None, None


def list_cluster_backups(
    bot_name: str,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
) -> list:
    """
    List all backup records for bot_name from MSANodeBackups cluster.
    Returns sorted list (newest first) of metadata dicts:
      {_id, backup_date, backup_type, window_key, docs, collections, gdrive_uploaded}
    The heavy 'data' field is excluded for performance.
    """
    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[backup_db_name]
        col_name   = f"bot{bot_name[-1]}_backups" if bot_name.startswith("bot") else "bot_backups"
        bkp_col    = bkp_db[col_name]

        records = list(
            bkp_col.find(
                {"bot": bot_name},
                {"data": 0, "data_gz": 0}   # exclude the heavy payload for listing
            ).sort("backup_date", -1)
        )
        bkp_client.close()

        # Convert ObjectId → str so it can be serialised / passed via FSM state
        for r in records:
            r["_id"] = str(r["_id"])

        return records
    except Exception as e:
        logger.error(f"[BACKUP] list_cluster_backups failed for {bot_name}: {e}")
        return []


def download_cluster_backup(
    backup_id: str,
    bot_name: str,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
) -> tuple:
    """
    Fetch one backup record by _id from MSANodeBackups, build an in-memory ZIP.
    Returns: (zip_bytes: bytes, filename: str) or (None, None) on error.
    Bot 3 data only — strictly isolated.
    """
    from bson import ObjectId
    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[backup_db_name]
        col_name   = f"bot{bot_name[-1]}_backups" if bot_name.startswith("bot") else "bot_backups"
        bkp_col    = bkp_db[col_name]

        record = bkp_col.find_one({"_id": ObjectId(backup_id), "bot": bot_name})
        bkp_client.close()

        if not record:
            return None, None

        collections = _unpack_snapshot(record)
        ts_str      = record.get("window_key", datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S"))
        filename    = f"bot3_backup_{ts_str}.zip"

        buf = _build_zip_from_collections(bot_name, collections)
        return buf.read(), filename

    except Exception as e:
        logger.error(f"[BACKUP] download_cluster_backup failed for {bot_name}/{backup_id}: {e}")
        return None, None


def gdrive_upload_cluster_backup(
    backup_id: str,
    bot_name: str,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
    gdrive_folder_id: str = None,
) -> dict:
    """
    Upload one MSANodeBackups record to Google Drive.
    - On SUCCESS: marks gdrive_uploaded=True in the record. The existing 90-day TTL
      index will naturally expire the record 90 days from backup_date.
    - On FAILURE: leaves the record untouched. NEVER deletes on failure.
    Returns: {status, zip_name, size_mb, file_id, message}
    """
    from bson import ObjectId
    if gdrive_folder_id:
        _folder = gdrive_folder_id
    elif bot_name == "bot1":
        _folder = _BOT1_GDRIVE_FOLDER_ID
    elif bot_name == "bot2":
        _folder = _BOT2_GDRIVE_FOLDER_ID
    else:
        _folder = _BOT3_GDRIVE_FOLDER_ID

    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[backup_db_name]
        col_name   = f"bot{bot_name[-1]}_backups" if bot_name.startswith("bot") else "bot_backups"
        bkp_col    = bkp_db[col_name]

        record = bkp_col.find_one({"_id": ObjectId(backup_id), "bot": bot_name})
        if not record:
            bkp_client.close()
            return {"status": "error", "message": f"Backup record {backup_id} not found."}

        collections = _unpack_snapshot(record)
        ts_str      = record.get("window_key", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        # Filename: DD-MM-YYYY.zip (as displayed in listing)
        try:
            from datetime import datetime as _dt2
            file_dt = _dt2.strptime(ts_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            zip_name = file_dt.strftime("%d-%m-%Y") + ".zip"
        except Exception:
            zip_name = f"{ts_str}.zip"
            file_dt  = datetime.now(timezone.utc)

        buf       = _build_zip_from_collections(bot_name, collections)
        zip_bytes = buf.read()
        size_mb   = len(zip_bytes) / (1024 * 1024)

        # ── Smart Hierarchy Upload: Root → Year → Month → Week → DD-MM-YYYY.zip ─
        service = _get_gdrive_service()

        # Check if file already exists at the week-level folder (duplicate guard)
        week_folder_id = _gdrive_smart_folder_for_date(service, _folder, file_dt)
        if _gdrive_file_exists(service, zip_name, week_folder_id):
            bkp_client.close()
            hierarchy_path = (
                f"{file_dt.year}/{file_dt.strftime('%B %Y')}/"
                f"{_gdrive_get_week_label(file_dt)}/{zip_name}"
            )
            return {"status": "error", "message": f"File already exists in GDrive at: {hierarchy_path}"}

        from googleapiclient.http import MediaIoBaseUpload
        meta  = {"name": zip_name, "parents": [week_folder_id]}
        media = MediaIoBaseUpload(io.BytesIO(zip_bytes), mimetype="application/zip", resumable=True)
        f_res = service.files().create(body=meta, media_body=media, fields="id").execute()
        file_id = f_res.get("id", "")

        # ── Mark uploaded in the record (TTL index handles 90-day cleanup) ───
        bkp_col.update_one(
            {"_id": ObjectId(backup_id)},
            {"$set": {"gdrive_uploaded": True, "gdrive_file_id": file_id, "gdrive_uploaded_at": datetime.now(timezone.utc)}}
        )
        bkp_client.close()

        hierarchy_path = (
            f"{file_dt.year}/{file_dt.strftime('%B %Y')}/"
            f"{_gdrive_get_week_label(file_dt)}/{zip_name}"
        )
        return {
            "status":    "success",
            "zip_name":  zip_name,
            "size_mb":   size_mb,
            "file_id":   file_id,
            "hierarchy": hierarchy_path,
            "message":   f"Uploaded {size_mb:.2f} MB → {hierarchy_path}",
        }

    except Exception as e:
        logger.error(f"[BACKUP] gdrive_upload_cluster_backup failed for {bot_name}/{backup_id}: {e}")
        return {"status": "error", "message": str(e)}


def _log_present_gdrive(bot_name: str, zip_name: str, deleted_count: int, backup_mongo_uri: str, backup_db_name: str):
    """Write a history entry for the present GDrive upload (legacy — backup cluster)."""
    try:
        bkp_client = _backup_mongo_client(backup_mongo_uri, serverSelectionTimeoutMS=6000)
        bkp_db     = bkp_client[backup_db_name]
        history_col = bkp_db["bot2_backup_history"]
        history_col.insert_one({
            "bot":         bot_name,
            "action":      "Gdrive Upload Present",
            "status":      "success",
            "message":     f"Uploaded {zip_name} to GDrive. Deleted {deleted_count} records from {backup_db_name}.",
            "backup_date": datetime.now(timezone.utc),
        })
        bkp_client.close()
    except Exception:
        pass


def _log_present_gdrive_prod(bot_name: str, zip_name: str, doc_count: int, prod_mongo_uri: str, prod_db_name: str):
    """Write a history entry for the present GDrive upload (production DB path)."""
    try:
        prod_client = _backup_mongo_client(prod_mongo_uri, serverSelectionTimeoutMS=6000)
        prod_db     = prod_client[prod_db_name]
        history_col = prod_db["bot2_backup_history"]
        history_col.insert_one({
            "bot":         bot_name,
            "action":      "Gdrive Upload Present",
            "status":      "success",
            "message":     f"Uploaded {zip_name} to GDrive ({doc_count:,} docs from production). Data untouched.",
            "backup_date": datetime.now(timezone.utc),
        })
        prod_client.close()
    except Exception:
        pass


def _save_local_daily_backup(bot_name: str, prod_db, now: datetime):
    """
    Save daily JSON export to local folder hierarchy:
    _LOCAL_ROOT/<bot>/<year>/<Month Year>/Week <1-5>/<YYYY-MM-DD>/

    Weeks are week-of-month (not ISO year-week):
      Week 1 = days  1–7
      Week 2 = days  8–14
      Week 3 = days 15–21
      Week 4 = days 22–28
      Week 5 = days 29–31  (months with 29/30/31 days)
    """
    try:
        year     = str(now.year)
        month    = now.strftime("%B %Y")          # e.g. "March 2026"
        week_num = (now.day - 1) // 7 + 1        # week-of-month: 1..5
        day      = now.strftime("%Y-%m-%d")

        day_dir = os.path.join(_LOCAL_ROOT, bot_name, year, month, f"Week {week_num}", day)
        os.makedirs(day_dir, exist_ok=True)

        collections = _export_bot_collections(prod_db, bot_name)
        for col_name, col_data in collections.items():
            docs = col_data.get("documents", [])
            if docs:
                fpath = os.path.join(day_dir, f"{col_name}.json")
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(docs, f, default=str, indent=2, ensure_ascii=False)

        logger.info(f"[BACKUP] Daily local export saved: {day_dir}")
    except Exception as e:
        logger.error(f"[BACKUP] _save_local_daily_backup failed for {bot_name}: {e}")


def _upsert_cluster_snapshot(bot_name: str, prod_db, bkp_db, now: datetime) -> int:
    """Upsert today's snapshot into MSANodeBackups cluster (one doc per day per bot).
    Adds week_num, week_label, month_label, year for structured list display.
    Returns the number of documents saved. RAISES on failure — the caller must never
    report a backup as successful when nothing was written."""
    bot_num    = bot_name[-1]
    bkp_col    = bkp_db[f'bot{bot_num}_backups']
    _ensure_ttl_index(bkp_col)
    day_key     = now.strftime('%Y-%m-%d')
    week_num    = (now.day - 1) // 7 + 1
    week_label  = f'Week {week_num}'
    month_label = now.strftime('%B %Y')
    year        = now.year
    month_n     = now.month
    collections = _export_bot_collections(prod_db, bot_name)
    doc_count   = sum(v.get('count', 0) for v in collections.values())
    _payload = _pack_snapshot(collections)
    _unset = {"data_gz": ""} if "data" in _payload else {"data": ""}
    bkp_col.update_one(
        {'bot': bot_name, 'window_key': day_key},
        {'$set': {
            'bot':         bot_name,
            'window_key':  day_key,
            'backup_date': now,
            'backup_type': 'daily',
            'docs':        doc_count,
            **_payload,
            'week_num':    week_num,
            'week_label':  week_label,
            'month_label': month_label,
            'year':        year,
            'month':       month_n,
        }, '$unset': _unset},
        upsert=True
    )
    logger.info(f'[BACKUP] Cluster snapshot upserted: {bot_name} {day_key} ({doc_count} docs)')
    return doc_count


async def weekly_backup_scheduler(
    bot_instance,
    bot_name: str,
    owner_id: int,
    mongo_uri: str,
    db_name: str,
    backup_mongo_uri: str = None,
    backup_db_name: str = "MSANodeBackups",
):
    """
    Weekly backup — runs every Sunday at 23:59 UTC (and a lightweight daily at 23:59 every night).
    Reads from PROD (mongo_uri/db_name), writes to BACKUP cluster.
    Also saves local JSON hierarchy daily.
    Auto-restarts on crash with owner Telegram alert.
    """
    _write_uri = backup_mongo_uri or mongo_uri
    _write_db  = backup_db_name if backup_mongo_uri else db_name

    while True:
        try:
            while True:
                now = datetime.now(timezone.utc)

                # ── Next 23:59 UTC (daily for local export + cluster upsert) ──
                next_run = now.replace(hour=23, minute=59, second=0, microsecond=0)
                if next_run <= now:
                    next_run += timedelta(days=1)

                wait_seconds = (next_run - now).total_seconds()
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)

                # ── RUN DAILY BACKUP ──────────────────────────────────────────
                run_now = datetime.now(timezone.utc)
                prod_client = bkp_client = None
                try:
                    prod_client = _backup_mongo_client(mongo_uri, serverSelectionTimeoutMS=10000)
                    bkp_client  = _backup_mongo_client(_write_uri)
                    prod_db     = prod_client[db_name]
                    bkp_db      = bkp_client[_write_db]

                    # Save to local folder (skipped on Render — ephemeral disk)
                    local_saved = False
                    if not _IS_RENDER:
                        _save_local_daily_backup(bot_name, prod_db, run_now)
                        local_saved = True

                    # Upsert to cluster (every day) — raises if nothing was written
                    doc_count = _upsert_cluster_snapshot(bot_name, prod_db, bkp_db, run_now)

                    # ── Monthly: last day of month → also build month ZIP ─────
                    _, last_day = monthrange(run_now.year, run_now.month)
                    if run_now.day == last_day:
                        await _auto_monthly_zip_and_gdrive(
                            bot_name         = bot_name,
                            now              = run_now,
                            bot_instance     = bot_instance,
                            owner_id         = owner_id,
                            backup_mongo_uri = backup_mongo_uri,
                            backup_db_name   = backup_db_name,
                        )

                    # Success is confirmed once a week (Sunday) to keep alerts meaningful;
                    # every FAILURE is still reported immediately below.
                    if run_now.weekday() == 6:
                        await bot_instance.send_message(
                            chat_id=owner_id,
                            text=(
                                f"✅ <b>Weekly Backup Check</b> — <code>{bot_name}</code>\n"
                                f"📅 {run_now.strftime('%B %d, %Y — %I:%M %p UTC')}\n"
                                f"🗄️ Cluster snapshot saved: <b>{doc_count:,}</b> documents\n"
                                + ("📂 Local folder saved\n" if local_saved else "")
                                + "🔁 Daily snapshots ran all week (failures are alerted instantly)\n"
                                "🕐 TTL: 90 days on cluster"
                            ),
                            parse_mode="HTML"
                        )
                    logger.info(f"[BACKUP] Daily backup OK for {bot_name}: {doc_count} docs")

                except Exception as e:
                    logger.error(f"[BACKUP] Daily run failed for {bot_name}: {e}")
                    try:
                        await bot_instance.send_message(
                            chat_id=owner_id,
                            text=f"❌ <b>Daily backup FAILED</b> — <code>{bot_name}</code>\n<code>{html.escape(str(e)[:300])}</code>",
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass
                finally:
                    for _c in (prod_client, bkp_client):
                        try:
                            if _c is not None:
                                _c.close()
                        except Exception:
                            pass

                await asyncio.sleep(60)  # avoid double-run

        except asyncio.CancelledError:
            logger.info(f"[BACKUP] weekly_backup_scheduler cancelled for {bot_name}")
            return
        except Exception as crash_err:
            logger.error(f"[BACKUP] weekly_backup_scheduler CRASHED for {bot_name}: {crash_err}")
            try:
                await bot_instance.send_message(
                    chat_id=owner_id,
                    text=f"⚠️ <b>Backup scheduler CRASHED</b> — <code>{bot_name}</code>\nAuto-restarting in 5 min.\n<code>{str(crash_err)[:200]}</code>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
            await asyncio.sleep(300)


async def _auto_monthly_zip_and_gdrive(
    bot_name: str,
    now: datetime,
    bot_instance,
    owner_id: int,
    backup_mongo_uri: str = None,
    backup_db_name: str = 'MSANodeBackups',
):
    """
    Auto month-end: build ZIP from cluster for full month → upload to GDrive → flag the
    month's snapshots as uploaded → notify. (Snapshots always expire after 90 days via
    the TTL index on backup_date.)
    """
    month_label = now.strftime('%B %Y')
    try:
        loop = asyncio.get_event_loop()
        from calendar import monthrange as _mr
        _, last_day = _mr(now.year, now.month)
        _ = now.strftime('%Y-%m-01')
        _   = now.strftime(f'%Y-%m-{last_day:02d}')

        def _build_zip():
            return download_cluster_backup_for_month(
                bot_name=bot_name, year=now.year, month=now.month,
                backup_mongo_uri=backup_mongo_uri or MONGO_URI,
                backup_db_name=backup_db_name, cutoff_date=now,
            )

        zip_bytes, filename = await loop.run_in_executor(None, _build_zip)
        if not zip_bytes:
            await bot_instance.send_message(
                chat_id=owner_id,
                text=(
                    f'Auto Monthly GDrive — {bot_name.upper()}\n'
                    f'Month: {month_label}\n'
                    f'No cluster data found for this month.\n'
                    f'Ensure daily backups ran this month.'
                ), parse_mode='HTML'
            )
            return

        size_mb = len(zip_bytes) / (1024 * 1024)

        def _upload():
            service   = _get_gdrive_service()
            folder_id = _BOT1_GDRIVE_FOLDER_ID if bot_name == 'bot1' else _BOT2_GDRIVE_FOLDER_ID
            if _gdrive_file_exists(service, filename, folder_id):
                return 'exists', ''
            fid = _gdrive_upload_bytes(service, zip_bytes, filename, folder_id)
            return 'ok', fid

        gd_status, file_id = await loop.run_in_executor(None, _upload)

        # Mark this month's cluster snapshots as safely on Google Drive (the TTL early-
        # warning auditor relies on this flag; previously nothing ever set it).
        def _mark_uploaded():
            _month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            _c = _backup_mongo_client(backup_mongo_uri or MONGO_URI)
            try:
                _c[backup_db_name][f"bot{bot_name[-1]}_backups"].update_many(
                    {"bot": bot_name, "backup_date": {"$gte": _month_start, "$lte": now}},
                    {"$set": {"gdrive_uploaded": True, "gdrive_uploaded_at": now, "gdrive_file": filename}}
                )
            finally:
                _c.close()
        try:
            await loop.run_in_executor(None, _mark_uploaded)
        except Exception as _mark_err:
            logger.warning(f"[BACKUP] Could not flag {bot_name} {month_label} snapshots as uploaded: {_mark_err}")

        if gd_status == 'exists':
            await bot_instance.send_message(
                chat_id=owner_id,
                text=(
                    f'Auto Monthly GDrive — {bot_name.upper()}: {month_label}\n'
                    f'File already on GDrive: {filename}\n'
                    f'No duplicate uploaded.'
                ), parse_mode='HTML'
            )
            return

        try:
            col_backup_history.insert_one({
                'bot': bot_name, 'action': 'Auto Monthly GDrive Upload',
                'details': f'{month_label} | {size_mb:.2f}MB | GDrive:{file_id}',
                'timestamp': now,
            })
        except Exception:
            pass

        await bot_instance.send_message(
            chat_id=owner_id,
            text=(
                f'Auto Monthly GDrive SUCCESS\n\n'
                f'Bot: {bot_name.upper()}\n'
                f'Month: {month_label}\n'
                f'File: {filename}\n'
                f'Size: {size_mb:.2f} MB\n'
                f'GDrive ID: {file_id}\n\n'
                f'Cluster snapshots stay 90 days, then expire automatically.\n'
                f'Main DB untouched.'
            ), parse_mode='HTML'
        )

    except Exception as gdrive_err:
        logger.error(f'[BACKUP] Auto monthly GDrive FAILED for {bot_name}: {gdrive_err}')
        try:
            await bot_instance.send_message(
                chat_id=owner_id,
                text=(
                    f'Auto Monthly GDrive FAILED\n'
                    f'Bot: {bot_name.upper()} | Month: {month_label}\n'
                    f'Error: {str(gdrive_err)[:300]}\n'
                    f'Cluster data is safe. Retry via GDRIVE SYSTEM.'
                ), parse_mode='HTML'
            )
        except Exception:
            pass


async def monthly_export_scheduler(
    bot_instance,
    bot_name: str,
    owner_id: int,
    mongo_uri: str,
    db_name: str,
    backup_mongo_uri: str = None,
    backup_db_name: str = "MSANodeBackups",
):
    """
    Monthly export scheduler — kept for compatibility.
    The actual monthly export logic is now embedded in weekly_backup_scheduler
    (triggered on the last day of month).
    This function is a no-op loop to prevent ImportError.
    """
    logger.info(f"[BACKUP] monthly_export_scheduler started for {bot_name} (handled by weekly_backup_scheduler)")
    while True:
        try:
            await asyncio.sleep(86400)  # sleep 24h, do nothing (handled by weekly_backup_scheduler)
        except asyncio.CancelledError:
            logger.info(f"[BACKUP] monthly_export_scheduler cancelled for {bot_name}")
            return
        except Exception:
            await asyncio.sleep(3600)


def _gdrive_auto_discover_folder_id(service, folder_name: str) -> str:
    """
    Search Google Drive (My Drive + Shared drives) for a folder by name.
    Returns the folder ID if found, or '' if not found.
    """
    try:
        query = (
            f"name='{folder_name}' and "
            "mimeType='application/vnd.google-apps.folder' and "
            "trashed=false"
        )
        results = service.files().list(
            q=query,
            fields="files(id, name, parents)",
            pageSize=5,
            spaces="drive"
        ).execute()
        files = results.get("files", [])
        if files:
            return files[0]["id"]
    except Exception as e:
        logger.warning(f"[GDRIVE] Auto-discover folder '{folder_name}' failed: {e}")
    return ""


def _gdrive_resolve_folder_ids():
    """
    At startup: if any GDrive folder ID is missing from .env,
    auto-discover it from GDrive by searching for the folder name.
    Updates the global _BOT1/2/3_GDRIVE_FOLDER_ID variables in-place.
    """
    global _BOT1_GDRIVE_FOLDER_ID, _BOT2_GDRIVE_FOLDER_ID, _BOT3_GDRIVE_FOLDER_ID
    if _BOT1_GDRIVE_FOLDER_ID and _BOT2_GDRIVE_FOLDER_ID and _BOT3_GDRIVE_FOLDER_ID:
        return  # All IDs already set — nothing to do
    try:
        service = _get_gdrive_service()
        if not _BOT1_GDRIVE_FOLDER_ID:
            _BOT1_GDRIVE_FOLDER_ID = _gdrive_auto_discover_folder_id(service, _GDRIVE_FOLDER_NAMES["bot1"])
            if _BOT1_GDRIVE_FOLDER_ID:
                print(f"☁️ [GDRIVE] Auto-discovered Bot 1 folder: {_BOT1_GDRIVE_FOLDER_ID}")
        if not _BOT2_GDRIVE_FOLDER_ID:
            _BOT2_GDRIVE_FOLDER_ID = _gdrive_auto_discover_folder_id(service, _GDRIVE_FOLDER_NAMES["bot2"])
            if _BOT2_GDRIVE_FOLDER_ID:
                print(f"☁️ [GDRIVE] Auto-discovered Bot 2 folder: {_BOT2_GDRIVE_FOLDER_ID}")
        if not _BOT3_GDRIVE_FOLDER_ID:
            _BOT3_GDRIVE_FOLDER_ID = _gdrive_auto_discover_folder_id(service, _GDRIVE_FOLDER_NAMES["bot3"])
            if _BOT3_GDRIVE_FOLDER_ID:
                print(f"☁️ [GDRIVE] Auto-discovered Bot 3 folder: {_BOT3_GDRIVE_FOLDER_ID}")
    except Exception as e:
        logger.warning(f"[GDRIVE] Auto-discover startup failed (GDrive may not be configured yet): {e}")

