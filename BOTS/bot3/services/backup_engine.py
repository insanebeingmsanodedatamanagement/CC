"""Bot 3 module: `bot3.services.backup_engine`."""
from calendar import monthrange
from datetime import datetime
from datetime import timedelta
from pymongo import ASCENDING
from bson.binary import Binary
import asyncio
import bson
import certifi
import io
import json
import logging
import os
import zlib
import zipfile

from bot3.config import DISABLE_GDRIVE_IN_TEST, logger, now_local
from bot3.database import col_admins, col_backups, col_banned_users, col_bot3_restore_data, col_ig_content, col_logs, col_milestones, col_pdfs, col_rewards, col_settings, col_store_items, col_user_activity, db

_LOCAL_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "MSANode_Local_Backups",
)


_BOT3_GDRIVE_FOLDER_ID = os.environ.get("BOT3_GDRIVE_FOLDER_ID", "")


_BOT1_GDRIVE_FOLDER_ID = os.environ.get("BOT1_GDRIVE_FOLDER_ID", "")


_BOT2_GDRIVE_FOLDER_ID = os.environ.get("BOT2_GDRIVE_FOLDER_ID", "")


_TTL_SECONDS = 90 * 24 * 3600  # 90-day TTL for cluster backup docs


_BOT_COLLECTIONS = {
    "bot3": [
        # ── Core content (permanent — must survive any reset) ───────────────────
        "bot3_pdfs",
        "bot3_ig_content",
        "bot3_rewards",
        # ── Economy & Shop (critical — loss breaks reward/store systems) ─────────
        "bot3_store_items",    # Vault Shop inventory
        "bot3_milestones",     # Referral milestone tier definitions
        "bot3_tutorials",      # Tutorial PK links
        # ── Admin & Config ────────────────────────────────────────────────────────
        "bot3_admins",
        "bot3_settings",
        # ── Security & Activity (lower priority — have TTLs) ─────────────────────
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
    except Exception:
        pass  # Non-fatal — backup cluster may have transient SSL/network issues


def _backup_mongo_client(uri: str, **kwargs):
    """Create a MongoClient using verified certifi TLS for Atlas and plain TCP for local Docker."""
    from pymongo import MongoClient as _MC
    opts = {
        "serverSelectionTimeoutMS": 10000,
    }
    u = (uri or "").lower()
    if "://127.0.0.1" not in u and "://localhost" not in u:
        opts["tlsCAFile"] = certifi.where()
    opts.update(kwargs)
    return _MC(uri, **opts)


def _get_gdrive_service():
    """Build and return an authenticated Google Drive service object."""
    if DISABLE_GDRIVE_IN_TEST:
        raise RuntimeError("Google Drive is disabled in test mode (DISABLE_GDRIVE_IN_TEST=true)")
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
    """Upload bytes as a file to GDrive, return the file ID."""
    from googleapiclient.http import MediaIoBaseUpload
    meta = {"name": filename, "parents": [folder_id]}
    media = MediaIoBaseUpload(io.BytesIO(zip_bytes), mimetype="application/zip", resumable=True)
    f = service.files().create(body=meta, media_body=media, fields="id").execute()
    return f.get("id", "")


def _gdrive_get_or_create_folder(service, name: str, parent_id: str) -> str:
    """Get existing GDrive subfolder inside parent_id or create it."""
    query = (
        f"name='{name}' and '{parent_id}' in parents and "
        "mimeType='application/vnd.google-apps.folder' and trashed=false"
    )
    files = service.files().list(q=query, fields="files(id, name)", pageSize=5).execute().get("files", [])
    if files:
        return files[0]["id"]
    meta = {"name": name, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]}
    return service.files().create(body=meta, fields="id").execute()["id"]


def _gdrive_get_week_label(dt: datetime) -> str:
    """Return human-readable week label like 'Week 2 (8-14)' for a date."""
    wk = ((dt.day - 1) // 7) + 1
    lo = (wk - 1) * 7 + 1
    hi = min(wk * 7, monthrange(dt.year, dt.month)[1])
    return f"Week {wk} ({lo}-{hi})"


def _get_or_create_gdrive_folder(service, folder_name: str, parent_id: str) -> str:
    """Get an existing GDrive folder by name, or create it if it doesn't exist."""
    query = (
        f"name='{folder_name}' and "
        f"'{parent_id}' in parents and "
        "mimeType='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)").execute()
    files = results.get("files", [])
    if files:
        return files[0]["id"]
    
    meta = {
        "name": folder_name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent_id]
    }
    f = service.files().create(body=meta, fields="id").execute()
    return f.get("id")


def _resolve_gdrive_path(service, base_folder_id: str, ts_dt) -> str:
    """
    Resolve the nested GDrive folder structure:
    Base -> Year -> Month -> Week -> Date
    Creates any missing folders along the way.
    """
    year_str = ts_dt.strftime("%Y")
    month_str = ts_dt.strftime("%B")  # e.g., 'July'
    date_str = ts_dt.strftime("%Y-%m-%d")
    day_of_month = ts_dt.day
    week_num = ((day_of_month - 1) // 7) + 1
    week_str = f"Week {week_num}"

    year_id = _get_or_create_gdrive_folder(service, year_str, base_folder_id)
    month_id = _get_or_create_gdrive_folder(service, month_str, year_id)
    week_id = _get_or_create_gdrive_folder(service, week_str, month_id)
    date_id = _get_or_create_gdrive_folder(service, date_str, week_id)
    return date_id


def _export_bot_collections(prod_db, bot_name: str) -> dict:
    """Export all collections for a bot from PROD DB."""
    result = {}
    cols = _BOT_COLLECTIONS.get(bot_name, [])
    all_db_cols = prod_db.list_collection_names()
    prefix = f"{bot_name}_"
    # Never copy backup stores / ephemeral FSM state into a snapshot (snapshot-in-snapshot growth)
    _skip_suffixes = ("_backups", "_restore_data", "_fsm_states", "_backup_history", "_link_registry")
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


# MongoDB rejects documents over 16 MB: plain `data` while small (backward compatible),
# zlib-compressed JSON (`data_gz`) above this size.
_SNAPSHOT_PLAIN_MAX_BYTES = 14 * 1024 * 1024
_SNAPSHOT_COMPRESSED_MAX_BYTES = 15 * 1024 * 1024


def _pack_snapshot(collections: dict) -> dict:
    try:
        if len(bson.encode({"data": collections})) <= _SNAPSHOT_PLAIN_MAX_BYTES:
            return {"data": collections, "data_format": "plain"}
    except Exception:
        pass
    raw = json.dumps(collections, default=str, ensure_ascii=False).encode("utf-8")
    packed = zlib.compress(raw, 9)
    if len(packed) > _SNAPSHOT_COMPRESSED_MAX_BYTES:
        raise ValueError(f"Snapshot too large even compressed ({len(packed) / 1_048_576:.1f} MB > 15 MB)")
    logger.info(f"[BACKUP] Snapshot compressed: {len(raw) / 1_048_576:.1f} MB → {len(packed) / 1_048_576:.1f} MB")
    return {"data_gz": Binary(packed), "data_format": "json+zlib"}


def _unpack_snapshot(record: dict) -> dict:
    """Collections from a snapshot record in either storage format."""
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
    from datetime import timezone as _tz
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for col_name, col_data in collections.items():
            docs = col_data.get("documents", [])
            payload = json.dumps(docs, default=str, indent=2, ensure_ascii=False)
            zf.writestr(f"{col_name}.json", payload)
        meta = {
            "bot": bot_name,
            "exported_at": datetime.now(_tz.utc).isoformat(),
            "collections": {k: v.get("count", 0) for k, v in collections.items()},
        }
        zf.writestr("_metadata.json", json.dumps(meta, indent=2))
    buf.seek(0)
    return buf


def _save_local_daily_backup(bot_name: str, prod_db, now: datetime):
    """Save daily JSON export to local folder hierarchy."""
    try:
        year     = str(now.year)
        month    = now.strftime("%B %Y")
        week_num = (now.day - 1) // 7 + 1
        day      = now.strftime("%Y-%m-%d")
        day_dir  = os.path.join(_LOCAL_ROOT, bot_name, year, month, f"Week {week_num}", day)
        os.makedirs(day_dir, exist_ok=True)
        collections = _export_bot_collections(prod_db, bot_name)
        for col_name, col_data in collections.items():
            docs = col_data.get("documents", [])
            if docs:
                fpath = os.path.join(day_dir, f"{col_name}.json")
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(docs, f, default=str, indent=2, ensure_ascii=False)
        logging.info(f"[BACKUP] Daily local export saved: {day_dir}")
    except Exception as e:
        logging.error(f"[BACKUP] _save_local_daily_backup failed for {bot_name}: {e}")


def _upsert_cluster_snapshot(bot_name: str, prod_db, bkp_db, now: datetime) -> int:
    """Upsert today's snapshot into MSANodeBackups (one doc per day per bot).
    Returns the number of documents saved and RAISES on failure, so the scheduler never
    reports a backup as successful when nothing was written."""
    bot_num     = bot_name[-1]
    bkp_col     = bkp_db[f'bot{bot_num}_backups']
    _ensure_ttl_index(bkp_col)
    day_key     = now.strftime('%Y-%m-%d')
    week_num    = (now.day - 1) // 7 + 1
    collections = _export_bot_collections(prod_db, bot_name)
    doc_count   = sum(v.get('count', 0) for v in collections.values())
    payload     = _pack_snapshot(collections)
    bkp_col.update_one(
        {'bot': bot_name, 'window_key': day_key},
        {'$set': {
            'bot':         bot_name,
            'window_key':  day_key,
            'backup_date': now,
            'backup_type': 'daily',
            'docs':        doc_count,
            **payload,
            'week_num':    week_num,
            'week_label':  f'Week {week_num}',
            'month_label': now.strftime('%B %Y'),
            'year':        now.year,
            'month':       now.month,
        }, '$unset': ({'data_gz': ''} if 'data' in payload else {'data': ''})},
        upsert=True
    )
    logging.info(f'[BACKUP] Cluster snapshot upserted: {bot_name} {day_key} ({doc_count} docs)')
    return doc_count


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
    Called as: await loop.run_in_executor(None, force_backup_to_cluster, "bot3", ...)
    """
    from pymongo import MongoClient as _MC
    from datetime import timezone as _tz
    _write_uri = backup_mongo_uri or mongo_uri
    _write_db  = backup_db_name if backup_mongo_uri else db_name

    try:
        prod_client = _MC(mongo_uri, serverSelectionTimeoutMS=10000)
        bkp_client  = _backup_mongo_client(_write_uri)
        prod_db = prod_client[db_name]
        bkp_db  = bkp_client[_write_db]

        collections = _export_bot_collections(prod_db, bot_name)
        prod_client.close()

        col_count = len(collections)
        doc_count = sum(v.get("count", 0) for v in collections.values())
        now = datetime.now(_tz.utc)
        ts  = now.strftime("%Y%m%d_%H%M%S")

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
        logging.error(f"[BACKUP] force_backup_to_cluster failed for {bot_name}: {e}")
        return {"status": "error", "error": str(e), "collections": 0, "docs": 0}


def list_cluster_backups(
    bot_name: str,
    backup_mongo_uri: str,
    backup_db_name: str = "MSANodeBackups",
) -> list:
    """
    List all backup records for bot_name from MSANodeBackups cluster.
    Returns sorted list (newest first) of metadata dicts.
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
                {"data": 0, "data_gz": 0}
            ).sort("backup_date", -1)
        )
        bkp_client.close()

        for r in records:
            r["_id"] = str(r["_id"])

        return records
    except Exception as e:
        logging.error(f"[BACKUP] list_cluster_backups failed for {bot_name}: {e}")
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
    """
    from bson import ObjectId
    from datetime import timezone as _tz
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
        ts_str      = record.get("window_key", datetime.now(_tz.utc).strftime("%Y%m%d_%H%M%S"))
        filename    = f"bot3_backup_{ts_str}.zip"

        buf = _build_zip_from_collections(bot_name, collections)
        return buf.read(), filename

    except Exception as e:
        logging.error(f"[BACKUP] download_cluster_backup failed for {bot_name}/{backup_id}: {e}")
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
    On SUCCESS: marks gdrive_uploaded=True in the record.
    On FAILURE: leaves the record untouched. NEVER deletes on failure.
    Returns: {status, zip_name, size_mb, file_id, message}
    """
    from bson import ObjectId
    from datetime import timezone as _tz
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
        ts_str      = record.get("window_key", datetime.now(_tz.utc).strftime("%Y%m%d_%H%M%S"))
        zip_name    = f"gdrive_{bot_name}_{ts_str}.zip"

        buf       = _build_zip_from_collections(bot_name, collections)
        zip_bytes = buf.read()
        size_mb   = len(zip_bytes) / (1024 * 1024)

        service = _get_gdrive_service()
        
        # Parse timestamp string from record (e.g. 20260724_093000) or use current time
        from datetime import datetime as _dt
        try:
            ts_dt = _dt.strptime(ts_str.split("_")[0], "%Y%m%d")
        except:
            ts_dt = _dt.utcnow()
            
        final_folder_id = _resolve_gdrive_path(service, _folder, ts_dt)

        if _gdrive_file_exists(service, zip_name, final_folder_id):
            bkp_client.close()
            return {"status": "error", "message": f"File '{zip_name}' already exists in GDrive — skipped duplicate."}

        file_id = _gdrive_upload_bytes(service, zip_bytes, zip_name, final_folder_id)

        bkp_col.update_one(
            {"_id": ObjectId(backup_id)},
            {"$set": {
                "gdrive_uploaded": True,
                "gdrive_file_id": file_id,
                "gdrive_uploaded_at": datetime.now(_tz.utc)
            }}
        )
        bkp_client.close()

        return {
            "status":   "success",
            "zip_name": zip_name,
            "size_mb":  size_mb,
            "file_id":  file_id,
            "message":  f"Uploaded {zip_name} ({size_mb:.2f} MB) — record marked for 90-day TTL cleanup.",
        }

    except Exception as e:
        logging.error(f"[BACKUP] gdrive_upload_cluster_backup failed for {bot_name}/{backup_id}: {e}")
        return {"status": "error", "message": str(e)}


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
    Daily at 23:59 UTC: save local JSON + upsert to cluster.
    Also triggers month-end ZIP on the last day of the month.
    Runs forever; auto-restarts on crash with owner alert.
    """
    from datetime import timezone as _tz
    from pymongo import MongoClient as _MC
    _write_uri = backup_mongo_uri or mongo_uri
    _write_db  = backup_db_name if backup_mongo_uri else db_name

    while True:
        try:
            while True:
                now = datetime.now(_tz.utc)

                next_run = now.replace(hour=23, minute=59, second=0, microsecond=0)
                if next_run <= now:
                    next_run += timedelta(days=1)

                wait_seconds = (next_run - now).total_seconds()
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)

                run_now = datetime.now(_tz.utc)

                prod_client = bkp_client = None

                try:

                    prod_client = _MC(mongo_uri, serverSelectionTimeoutMS=10000)
                    bkp_client  = _backup_mongo_client(_write_uri)
                    prod_db     = prod_client[db_name]
                    bkp_db      = bkp_client[_write_db]

                    _IS_RENDER_LOCAL = os.environ.get("RENDER", "").lower() in ("true", "1", "yes")
                    if not _IS_RENDER_LOCAL:
                        _save_local_daily_backup(bot_name, prod_db, run_now)
                    else:
                        logging.info(f"[BACKUP] Render detected — skipping local disk write for {bot_name}")

                    doc_count = _upsert_cluster_snapshot(bot_name, prod_db, bkp_db, run_now)  # raises if nothing written

                    _, last_day = monthrange(run_now.year, run_now.month)
                    if run_now.day == last_day:
                        # ── MONTH-END: upload this snapshot to Google Drive ──────────
                        try:
                            bkp_col_name = f"bot{bot_name[-1]}_backups"
                            latest_rec = bkp_db[bkp_col_name].find_one(
                                {"bot": bot_name},
                                sort=[("backup_date", -1)]
                            )
                            if latest_rec:
                                gdrive_result = await asyncio.to_thread(
                                    gdrive_upload_cluster_backup,
                                    str(latest_rec["_id"]),
                                    bot_name,
                                    _write_uri,
                                    _write_db,
                                    None  # uses _BOT3_GDRIVE_FOLDER_ID from env
                                )
                                if gdrive_result.get("status") == "success":
                                    logging.info(f"[BACKUP] Month-end GDrive upload OK: {gdrive_result['zip_name']}")
                                    try:
                                        await bot_instance.send_message(
                                            chat_id=owner_id,
                                            text=(
                                                f"☁️ <b>Month-End GDrive Backup</b> — <code>{bot_name}</code>\n"
                                                f"📁 <b>File:</b> {gdrive_result['zip_name']}\n"
                                                f"💾 <b>Size:</b> {gdrive_result['size_mb']:.2f} MB\n"
                                                f"✅ Uploaded to Google Drive folder"
                                            ),
                                            parse_mode="HTML"
                                        )
                                    except Exception:
                                        pass
                                else:
                                    logging.error(f"[BACKUP] Month-end GDrive FAILED: {gdrive_result.get('message')}")
                                    try:
                                        await bot_instance.send_message(
                                            chat_id=owner_id,
                                            text=(
                                                f"⚠️ <b>Month-End GDrive FAILED</b> — <code>{bot_name}</code>\n"
                                                f"<code>{str(gdrive_result.get('message', 'Unknown error'))[:200]}</code>"
                                            ),
                                            parse_mode="HTML"
                                        )
                                    except Exception:
                                        pass
                        except Exception as gdrive_err:
                            logging.error(f"[BACKUP] Month-end GDrive upload exception for {bot_name}: {gdrive_err}")

                    # Success confirmed weekly (Sunday); every failure is alerted immediately below
                    if run_now.weekday() == 6:
                        await bot_instance.send_message(
                            chat_id=owner_id,
                            text=(
                                f"✅ <b>Weekly Backup Check</b> — <code>{bot_name}</code>\n"
                                f"📅 {run_now.strftime('%B %d, %Y — %I:%M %p UTC')}\n"
                                f"🗄️ Cluster snapshot saved: <b>{doc_count:,}</b> documents\n"
                                f"🔁 Daily snapshots ran all week (failures are alerted instantly)\n"
                                f"🕐 TTL: 90 days on cluster"
                            ),
                            parse_mode="HTML"
                        )
                    logging.info(f"[BACKUP] Daily backup OK for {bot_name}: {doc_count} docs")
                except Exception as e:
                    logging.error(f"[BACKUP] Daily run failed for {bot_name}: {e}")
                    try:
                        import html as _html
                        await bot_instance.send_message(
                            chat_id=owner_id,
                            text=f"❌ <b>Daily backup FAILED</b> — <code>{bot_name}</code>\n<code>{_html.escape(str(e)[:300])}</code>",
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

                await asyncio.sleep(60)

        except asyncio.CancelledError:
            logging.info(f"[BACKUP] weekly_backup_scheduler cancelled for {bot_name}")
            return
        except Exception as crash_err:
            logging.error(f"[BACKUP] weekly_backup_scheduler CRASHED for {bot_name}: {crash_err}")
            try:
                await bot_instance.send_message(
                    chat_id=owner_id,
                    text=f"⚠️ <b>Backup scheduler CRASHED</b> — <code>{bot_name}</code>\nAuto-restarting in 5 min.\n<code>{str(crash_err)[:200]}</code>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
            await asyncio.sleep(300)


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
    The actual monthly logic is embedded in weekly_backup_scheduler.
    This function is a no-op loop to prevent errors when called.
    """
    logging.info(f"[BACKUP] monthly_export_scheduler started for {bot_name} (handled by weekly_backup_scheduler)")
    while True:
        try:
            await asyncio.sleep(86400)
        except asyncio.CancelledError:
            logging.info(f"[BACKUP] monthly_export_scheduler cancelled for {bot_name}")
            return
        except Exception:
            await asyncio.sleep(3600)


def get_month_year_name():
    """Get current month and year in format: 2026_February"""
    now = now_local()
    month_name = now.strftime("%B")  # Full month name
    year = now.year
    return f"{year}_{month_name}"


async def create_backup_file(auto=False, fmt="zip"):
    """
    Create a backup containing all collections (either as a single JSON or ZIP).
    Returns: (success: bool, filepath: str, metadata: dict)
    """
    import zipfile
    import json
    import tempfile

    def _serialize(docs):
        """Convert ObjectId / datetime fields to JSON-safe strings (12-h time)."""
        result = []
        for doc in docs:
            d = dict(doc)
            if '_id' in d:
                d['_id'] = str(d['_id'])
            for k, v in d.items():
                if isinstance(v, datetime):
                    d[k] = v.strftime("%Y-%m-%d %I:%M:%S %p")
            result.append(d)
        return result

    try:
        backup_dir = "backups"
        os.makedirs(backup_dir, exist_ok=True)

        now_ts      = now_local()
        month_year  = get_month_year_name()                          # e.g. "March_2026"
        ts_label    = now_ts.strftime("%Y-%m-%d_%I-%M-%S_%p")       # e.g. "2026-03-12_02-00-00_AM"
        
        filename    = f"Backup_{month_year}_{ts_label}.{fmt}"
        filepath    = os.path.join(backup_dir, filename)

        # ── Collect all collections ──────────────────────────────────────────
        collections_data = {
            # ── Core content (permanent) ────────────────────────────────────────
            "bot3_pdfs":          _serialize(list(col_pdfs.find({}))),
            "bot3_ig_content":    _serialize(list(col_ig_content.find({}))),
            "bot3_rewards":       _serialize(list(col_rewards.find({}))),
            # ── Economy & Shop (critical — new collections added) ────────────────
            "bot3_store_items":   _serialize(list(col_store_items.find({}))),
            "bot3_milestones":    _serialize(list(col_milestones.find({}))),
            "bot3_tutorials":     _serialize(list(db["bot3_tutorials"].find({}))),
            # ── Admin & Config ───────────────────────────────────────────────────
            "bot3_admins":        _serialize(list(col_admins.find({}))),
            "bot3_settings":      _serialize(list(col_settings.find({}))),
            # ── Security & Activity (capped to prevent oversized backups) ────────
            "bot3_banned_users":  _serialize(list(col_banned_users.find({}))),
            "bot3_logs":          _serialize(list(col_logs.find({}).sort("timestamp", -1).limit(500))),
            "bot3_user_activity": _serialize(list(col_user_activity.find({}).sort("timestamp", -1).limit(1000))),
        }

        # ── Click totals for metadata ────────────────────────────────────────
        pdfs_list = collections_data["bot3_pdfs"]
        ig_list   = collections_data["bot3_ig_content"]
        total_clicks     = sum(p.get('clicks', 0) for p in pdfs_list)
        total_ig_clicks  = sum(p.get('ig_start_clicks', 0) for p in pdfs_list)
        total_yt_clicks  = sum(p.get('yt_start_clicks', 0) for p in pdfs_list)
        total_igcc_clicks= sum(p.get('ig_cc_clicks', 0) for p in ig_list)
        total_ytcode_clicks = sum(p.get('yt_code_clicks', 0) for p in pdfs_list)

        metadata = {
            "backup_type":        "auto" if auto else "manual",
            "created_at":         now_ts,
            "created_at_str":     now_ts.strftime("%Y-%m-%d %I:%M:%S %p"),
            "month":              now_ts.strftime("%B"),
            "month_num":          now_ts.month,
            "year":               now_ts.year,
            "backup_key":         f"{now_ts.year}/{now_ts.month:02d}",
            "filename":           filename,
            "pdfs_count":         len(pdfs_list),
            "ig_count":           len(ig_list),
            "admins_count":       len(collections_data["bot3_admins"]),
            "banned_count":       len(collections_data["bot3_banned_users"]),
            "total_clicks":       total_clicks,
            "total_ig_clicks":    total_ig_clicks,
            "total_yt_clicks":    total_yt_clicks,
            "total_igcc_clicks":  total_igcc_clicks,
            "total_ytcode_clicks":total_ytcode_clicks,
        }

        # ── Build output file (JSON or ZIP) ───────────────
        if fmt == "json":
            meta_copy = dict(metadata)
            meta_copy['created_at'] = meta_copy['created_at_str']
            collections_data["metadata"] = meta_copy
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(collections_data, f, indent=2, ensure_ascii=False)
        else:
            temp_files = {}
            try:
                for col_name, docs in collections_data.items():
                    tf = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                                     delete=False, suffix='.json')
                    json.dump(docs, tf, indent=2, default=str, ensure_ascii=False)
                    tf.close()
                    temp_files[col_name] = tf.name

                meta_tf = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                                      delete=False, suffix='.json')
                meta_copy = dict(metadata)
                meta_copy['created_at'] = meta_copy['created_at_str']
                json.dump(meta_copy, meta_tf, indent=2, ensure_ascii=False)
                meta_tf.close()

                with zipfile.ZipFile(filepath, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for col_name, tmp_path in temp_files.items():
                        zf.write(tmp_path, f"{col_name}.json")
                    zf.write(meta_tf.name, "metadata.json")
            finally:
                for tmp_path in temp_files.values():
                    try: os.remove(tmp_path)
                    except: pass
                try: os.remove(meta_tf.name)
                except: pass

        file_size_mb = os.path.getsize(filepath) / (1024 * 1024)
        metadata['file_size_mb'] = round(file_size_mb, 2)

        # ── Upsert into backup history (keyed by filename for idempotency) ───
        meta_db = dict(metadata)
        meta_db.pop('created_at', None)   # keep only the str version for clean storage
        col_backups.update_one(
            {"filename": filename},
            {"$set": meta_db},
            upsert=True
        )

        # ── Save full restorable snapshot to backup cluster (single always-replaced doc) ──
        # Mirrors bot1's col_bot1_restore_data design.
        # Full raw docs → col_bot3_restore_data["bot3_latest"] on MSANodeBackups.
        # This is the one-click restore point used by the admin panel UPLOAD DATA flow.
        try:
            total_records = sum(len(v) for v in collections_data.values())
            col_bot3_restore_data.replace_one(
                {"_id": "bot3_latest"},
                {
                    "_id":               "bot3_latest",
                    "backup_date":       now_ts,
                    "timestamp":         ts_label,
                    "total_records":     total_records,
                    "collection_counts": {k: len(v) for k, v in collections_data.items()},
                    "collections":       collections_data,
                },
                upsert=True,
            )
            logger.info(f"✅ Bot3 restore snapshot updated — {total_records:,} records restorable")
        except Exception as _snap_err:
            logger.warning(f"⚠️ Bot3 restore snapshot warning: {_snap_err}")

        logger.info(f"✅ Backup created: {filename} ({file_size_mb:.2f} MB, "
                    f"{len(pdfs_list)} PDFs, {len(ig_list)} IG)")
        return True, filepath, metadata

    except Exception as e:
        logger.error(f"❌ Backup creation failed: {e}")
        return False, None, None

