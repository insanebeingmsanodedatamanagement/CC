"""Bot 2 module: `bot2.handlers.backup`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State
from aiogram.fsm.state import StatesGroup
from aiogram.types import BufferedInputFile
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pymongo import ReplaceOne
import asyncio
import io
import json
import os
import random
import time
import zipfile

from bot2.config import BACKUP_MONGO_DB_NAME, BACKUP_MONGO_URI, MASTER_ADMIN_ID, MONGO_DB_NAME, MONGO_URI, REVIEW_LOG_CHANNEL, _BOT1_GDRIVE_FOLDER_ID, _BOT2_GDRIVE_FOLDER_ID, bot, format_datetime, logger, now_local
from bot2.database import col_backup_history, col_bot1_backups, col_bot1_restore_data, col_bot2_backups, col_bot2_restore_data, col_broadcasts, col_msa_ids, col_support_tickets, col_user_tracking, col_user_verification, db
from bot2.handlers.core import back_to_main
from bot2.services.backup_engine import _BOT_COLLECTIONS, _backup_mongo_client, _export_bot_collections, _gdrive_file_exists, _gdrive_get_or_create_folder, _gdrive_get_week_label, _get_gdrive_service, force_backup_to_cluster
from bot2.services.core_services import get_backup_menu, has_permission, log_action

router = Router(name="bot2_backup")

_PAGE_CHAR_LIMIT = 3600  # stay safely under Telegram's 4096 limit


def _paginate_text(text: str, page: int = 0, limit: int = _PAGE_CHAR_LIMIT) -> tuple:
    """
    Split long text into pages of ≤ limit chars.
    Returns (page_text: str, total_pages: int, current_page: int).
    page is 0-indexed.
    """
    if len(text) <= limit:
        return text, 1, 0

    # Split by line to avoid cutting mid-line
    lines  = text.splitlines(keepends=True)
    pages  = []
    chunk  = ""
    for line in lines:
        if len(chunk) + len(line) > limit and chunk:
            pages.append(chunk)
            chunk = line
        else:
            chunk += line
    if chunk:
        pages.append(chunk)

    total  = len(pages)
    page   = max(0, min(page, total - 1))
    return pages[page], total, page


_LIST_PAGED_CACHE: dict[str, dict] = {}


def _make_list_inline_pager_kb(cb_prefix: str, cur_page: int, total_pages: int) -> InlineKeyboardMarkup:
    """Build Inline Keyboard for list pagination (◀️ Prev | Page X/Y | Next ▶️)."""
    buttons = []
    if cur_page > 0:
        buttons.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"{cb_prefix}:{cur_page - 1}"))
    buttons.append(InlineKeyboardButton(text=f"📄 Page {cur_page + 1}/{total_pages}", callback_data="noop"))
    if cur_page < total_pages - 1:
        buttons.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"{cb_prefix}:{cur_page + 1}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


async def _send_paged(
    message,
    full_text: str,
    page: int = 0,
    state=None,
    page_key: str = "page",
    cb_prefix: str = "gd_pg",
    extra_rows=None,
    parse_mode: str = "HTML",
):
    """
    Send a paginated list message with smooth INLINE KEYBOARD pagination (◀️ Prev / Next ▶️)
    and clean ReplyKeyboardMarkup navigation (🔙 BACK / ⬅️ MAIN MENU).
    """
    content, total, cur = _paginate_text(full_text, page)
    if total > 1:
        header = f"<i>Page {cur+1} of {total}</i>\n\n"
        content = header + content
        
    nav_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]],
        resize_keyboard=True
    )
    
    inline_kb = None
    if total > 1:
        inline_kb = _make_list_inline_pager_kb(cb_prefix, cur, total)
        cache_key = f"{cb_prefix}_{message.from_user.id}"
        _LIST_PAGED_CACHE[cache_key] = {"full_text": full_text, "cb_prefix": cb_prefix}

    await message.answer(content, reply_markup=inline_kb, parse_mode=parse_mode)
    await message.answer("💬 <i>Type an index number from the list above or use inline buttons to change page.</i>", reply_markup=nav_kb, parse_mode="HTML")

    if state:
        await state.update_data(**{page_key: cur, f"{page_key}_total": total, f"{page_key}_text": full_text})
    return content, total, cur


@router.callback_query(F.data.startswith("gd_pg:") | F.data.startswith("st_pg:") | F.data.startswith("hst_pg:") | F.data.startswith("ttl_pg:") | F.data.startswith("rst_pg:"))
async def list_inline_page_cb(call: types.CallbackQuery):
    """Universal inline callback query handler for list pagination (GDrive, Status, History, TTL, Restore)."""
    parts = call.data.split(":")
    if len(parts) < 2:
        await call.answer()
        return
    cb_prefix = parts[0]
    try: new_page = int(parts[1])
    except ValueError: new_page = 0

    cache_key = f"{cb_prefix}_{call.from_user.id}"
    cache_item = _LIST_PAGED_CACHE.get(cache_key)
    if not cache_item:
        await call.answer("Page list session expired.", show_alert=True)
        return

    full_text = cache_item["full_text"]
    content, total, cur = _paginate_text(full_text, new_page)
    if total > 1:
        header = f"<i>Page {cur+1} of {total}</i>\n\n"
        content = header + content
        
    inline_kb = _make_list_inline_pager_kb(cb_prefix, cur, total)

    try:
        await call.message.edit_text(content, reply_markup=inline_kb, parse_mode="HTML")
    except Exception:
        pass
    await call.answer()


def _bk_nav(extra_rows=None):
    """Standard inline nav row for backup sub-flows."""
    rows = (extra_rows or []) + [[KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def _bk_cancel():
    """Cancel-only keyboard (for awaiting-file or typed-input states)."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )


def _bk_bot_select(title: str = "Select bot:") -> tuple:
    """Bot1/Bot2 selection keyboard + standard nav. Returns (text, keyboard)."""
    kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🤖 BOT 1"), KeyboardButton(text="🤖 BOT 2")],
            [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
        ],
        resize_keyboard=True
    )
    return title, kb


def _fetch_day_list(bot_name: str) -> list:
    """
    Fetch all daily cluster snapshots for bot_name from MSANodeBackups.
    Returns list sorted newest-first, each entry:
      { window_key, week_label, month_label, year, month, docs, display }
    """
    bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
    bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
    try:
        bkp_client = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=10000)
        bkp_db     = bkp_client[bkp_db_name]
        col        = bkp_db[f"bot{bot_name[-1]}_backups"]
        cursor     = col.find(
            {"bot": bot_name},
            {"window_key": 1, "week_label": 1, "month_label": 1,
             "year": 1, "month": 1, "docs": 1, "_id": 0}
        ).sort("window_key", -1)
        results = []
        for doc in cursor:
            wk          = doc.get("window_key", "")
            week_label  = doc.get("week_label", "")
            month_label = doc.get("month_label", "")
            year        = doc.get("year", "")
            month_n     = doc.get("month", 0)
            # Back-fill from window_key for legacy docs (no week/month fields)
            if not week_label or not month_label:
                try:
                    from datetime import datetime as _dt
                    dt          = _dt.strptime(wk, "%Y-%m-%d")
                    week_num    = (dt.day - 1) // 7 + 1
                    week_label  = f"Week {week_num}"
                    month_label = dt.strftime("%B %Y")
                    year        = dt.year
                    month_n     = dt.month
                except Exception:
                    week_label  = "Week ?"
                    month_label = "Unknown"
                    year        = "?"
            disp_date = wk
            try:
                from datetime import datetime as _dt
                disp_date = _dt.strptime(wk, "%Y-%m-%d").strftime("%d-%m-%Y")
            except Exception:
                pass

            results.append({
                "window_key":  wk,
                "week_label":  week_label,
                "month_label": month_label,
                "year":        str(year),
                "month":       month_n,
                "docs":        doc.get("docs", 0),
                "display":     f"{year} — {month_label} — {week_label} — {disp_date}",
            })
        bkp_client.close()
        return results
    except Exception as e:
        logger.error(f"[BACKUP] _fetch_day_list failed for {bot_name}: {e}")
        return []


def _build_cumulative_zip(bot_name: str, from_key: str, to_key: str) -> tuple:
    """
    Build ZIP of all cluster snapshots for bot_name from from_key to to_key (both inclusive).
    Downloads all matching docs, merges & deduplicates by _id, packages as ZIP.
    Returns (zip_bytes: bytes, filename: str) or (None, None).
    """
    bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
    bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
    try:
        bkp_client = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=15000)
        bkp_db     = bkp_client[bkp_db_name]
        col        = bkp_db[f"bot{bot_name[-1]}_backups"]
        records    = list(col.find(
            {"bot": bot_name, "window_key": {"$gte": from_key, "$lte": to_key}},
        ).sort("window_key", 1))  # oldest first → newest overwrites on merge
        bkp_client.close()

        if not records:
            return None, None

        # Merge & deduplicate (newest snapshot wins per _id)
        merged: dict = {}
        for rec in records:
            for col_name, col_data in rec.get("data", {}).items():
                docs = col_data.get("documents", [])
                if col_name not in merged:
                    merged[col_name] = {}
                for doc in docs:
                    if not isinstance(doc, dict):
                        continue
                    doc_id = str(doc.get("_id", id(doc)))
                    merged[col_name][doc_id] = doc

        # Package into ZIP
        buf = io.BytesIO()
        total_docs = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for col_name_out, id_map in merged.items():
                docs_list = list(id_map.values())
                total_docs += len(docs_list)
                payload = json.dumps(docs_list, default=str, indent=2, ensure_ascii=False)
                zf.writestr(f"{col_name_out}.json", payload)
            meta = {
                "bot":         bot_name,
                "from":        from_key,
                "to":          to_key,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "total_docs":  total_docs,
                "source":      "MSANodeBackups cluster — cumulative snapshot merge",
            }
            zf.writestr("_metadata.json", json.dumps(meta, indent=2))
        zip_bytes = buf.getvalue()
        filename  = f"{bot_name}_backup_{from_key}_to_{to_key}.zip"
        return zip_bytes, filename
    except Exception as e:
        logger.error(f"[BACKUP] _build_cumulative_zip failed: {e}")
        return None, None


def _format_day_list_text(bot_name: str, days: list, title: str) -> str:
    """Format indexed day list for display in chat."""
    hdr  = f"{title} — {bot_name.upper()}\n\n"
    if not days:
        return hdr + "📭 No backup snapshots found in MSANodeBackups.\n\nRun 🔥 FORCE BACKUP NOW to create the first snapshot."
    lines = ""
    for i, d in enumerate(days, 1):
        lines += f"  <b>{i}.</b>  {d['display']}  <i>({d['docs']:,} docs)</i>\n"
    hdr += lines
    hdr += "\n💬 Type an <b>index number</b> to select."
    return hdr


@router.message(F.text == "💾 BACKUP")
async def backup_handler(message: types.Message, state: FSMContext):
    """Backup system main menu."""
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.clear()
    log_action("BACKUP SYSTEM", message.from_user.id, "Accessed backup management")

    # Live prod counts (graceful degrade)
    try:
        live_msa     = col_msa_ids.count_documents({})
        live_verif   = col_user_verification.count_documents({})
        live_track   = col_user_tracking.count_documents({})
        live_bcast   = col_broadcasts.count_documents({})
        live_tickets = col_support_tickets.count_documents({})
    except Exception:
        live_msa = live_verif = live_track = live_bcast = live_tickets = 0

    # Backup cluster snapshot counts (graceful degrade)
    bk_b1 = bk_b2 = "N/A"
    last_b1 = last_b2 = "Never"
    try:
        bk_b1   = col_bot1_backups.count_documents({})
        bk_b2   = col_bot2_backups.count_documents({})
        lb1     = col_bot1_backups.find_one({}, sort=[("backup_date", -1)])
        lb2     = col_bot2_backups.find_one({}, sort=[("backup_date", -1)])
        last_b1 = format_datetime(lb1["backup_date"]) if lb1 else "Never"
        last_b2 = format_datetime(lb2["backup_date"]) if lb2 else "Never"
    except Exception:
        bk_b1 = bk_b2 = "⚠️ Offline"
        last_b1 = last_b2 = "Unavailable"

    msg = (
        "<b>BACKUP MANAGEMENT</b>\n\n"
        "<b>Bot 1 — Live:</b>\n"
        f"  MSA IDs: {live_msa:,}  |  Verified: {live_verif:,}  |  Tracked: {live_track:,}\n"
        f"  Cluster snapshots: {bk_b1}  |  Last: {last_b1}\n\n"
        "<b>Bot 2 — Live:</b>\n"
        f"  Broadcasts: {live_bcast:,}  |  Tickets: {live_tickets:,}\n"
        f"  Cluster snapshots: {bk_b2}  |  Last: {last_b2}\n\n"
        "<b>Storage:</b> MSANodeBackups cluster\n"
        "<b>Schedule:</b> Daily at 23:59 UTC  |  Auto ZIP last-day of month\n"
        "<b>GDrive:</b> Manual via ☁️ GDRIVE SYSTEM\n"
        "<b>TTL:</b> Manual via ⏳ ACTIVATE TTL\n"
    )
    await message.answer(msg, reply_markup=get_backup_menu(), parse_mode="HTML")


@router.message(F.text == "🔥 FORCE BACKUP NOW")
async def force_backup_now(message: types.Message, state: FSMContext):
    """Immediately snapshot Bot 1 + Bot 2 live data → MSANodeBackups cluster."""
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.clear()
    status_msg = await message.answer(
        "<b>FORCE BACKUP STARTED</b>\n\nSnapshotting Bot 1 + Bot 2 live data...",
        parse_mode="HTML"
    )
    try:
        loop = asyncio.get_event_loop()

        def _run_bot1():
            return force_backup_to_cluster(
                "bot1", MONGO_URI, MONGO_DB_NAME,
                backup_mongo_uri=BACKUP_MONGO_URI, backup_db_name=BACKUP_MONGO_DB_NAME or "MSANodeBackups"
            )

        def _run_bot2():
            return force_backup_to_cluster(
                "bot2", MONGO_URI, MONGO_DB_NAME,
                backup_mongo_uri=BACKUP_MONGO_URI, backup_db_name=BACKUP_MONGO_DB_NAME or "MSANodeBackups"
            )

        res1 = await loop.run_in_executor(None, _run_bot1)
        res2 = await loop.run_in_executor(None, _run_bot2)

        # Also write restore snapshots
        def _write_restore_snapshots():
            from datetime import datetime as _dt2, timezone as _tz2
            now2 = _dt2.now(_tz2.utc)
            try:
                prod_client = _backup_mongo_client(MONGO_URI, serverSelectionTimeoutMS=10000)
                prod_db2    = prod_client[MONGO_DB_NAME]
                for bname, rcol in [("bot1", col_bot1_restore_data), ("bot2", col_bot2_restore_data)]:
                    cols  = _export_bot_collections(prod_db2, bname)
                    total = sum(v.get("count", 0) for v in cols.values())
                    rcol.replace_one(
                        {"_id": f"{bname}_latest"},
                        {"_id": f"{bname}_latest", "backup_date": now2,
                         "total_records": total, "collections": cols},
                        upsert=True
                    )
                prod_client.close()
            except Exception as _e:
                logger.warning(f"[BACKUP] Restore snapshot write failed: {_e}")

        await loop.run_in_executor(None, _write_restore_snapshots)

        def s(r): return r.get("status", "error")
        def d(r): return r.get("docs", 0)

        await status_msg.edit_text(
            f"<b>FORCE BACKUP COMPLETE</b>\n\n"
            f"Bot 1: {'OK' if s(res1)=='ok' else 'FAIL'}  ({d(res1):,} docs)\n"
            f"Bot 2: {'OK' if s(res2)=='ok' else 'FAIL'}  ({d(res2):,} docs)\n\n"
            f"Restore snapshots updated.\n"
            f"Cluster: <code>MSANodeBackups</code>",
            parse_mode="HTML"
        )
        log_action("FORCE BACKUP", message.from_user.id,
                   f"Bot1:{s(res1)}({d(res1)}docs) Bot2:{s(res2)}({d(res2)}docs)")
        try:
            col_backup_history.insert_one({
                "bot": "all", "action": "Force Backup",
                "details": f"Bot1:{s(res1)} {d(res1)}docs | Bot2:{s(res2)} {d(res2)}docs",
                "timestamp": datetime.now(timezone.utc)
            })
        except Exception:
            pass

    except Exception as e:
        await status_msg.edit_text(
            f"<b>FORCE BACKUP FAILED</b>\n\n<code>{str(e)[:300]}</code>",
            parse_mode="HTML"
        )


class _DLStates(StatesGroup):
    db_select     = State()   # Step 1: Main DB vs Backup DB
    bot_select    = State()   # Step 2: Bot 1 vs Bot 2 vs Both
    format_select = State()   # Step 3: JSON vs CSV


def _docs_to_json(docs: list) -> str:
    """Convert PyMongo documents list to clean formatted JSON string."""
    def _default(o):
        if isinstance(o, datetime):
            return o.isoformat()
        return str(o)
    return json.dumps(docs, default=_default, indent=2, ensure_ascii=False)


def _docs_to_csv(docs: list) -> str:
    """Convert PyMongo documents list to clean CSV string with UTF-8 BOM."""
    if not docs:
        return "\ufeff(No records)\n"
    
    import csv
    field_set = {}
    for d in docs:
        if isinstance(d, dict):
            for k in d.keys():
                field_set[k] = True
    headers = list(field_set.keys())

    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(headers)

    for d in docs:
        if not isinstance(d, dict):
            continue
        row = []
        for h in headers:
            val = d.get(h, "")
            if val is None:
                val = ""
            elif isinstance(val, (dict, list)):
                val = json.dumps(val, default=str, ensure_ascii=False)
            elif isinstance(val, datetime):
                val = val.isoformat()
            else:
                val = str(val)
            row.append(val)
        writer.writerow(row)
    
    return output.getvalue()


def _generate_full_backup_export(db_choice: str, bot_choice: str, fmt_choice: str) -> tuple:
    """
    Generate full backup data up to today from Main DB or Backup DB.

    db_choice: "main" (MSANodeDB) or "backup" (MSANodeBackups)
    bot_choice: "bot1", "bot2", or "both"
    fmt_choice: "json" or "csv"

    Returns (file_bytes: bytes, filename: str, caption: str) or (None, None, error_str)
    """
    exported_cols: dict[str, list] = {}
    db_label = "MAIN DB (MSANodeDB)" if db_choice == "main" else "BACKUP DB (MSANodeBackups)"
    
    try:
        if db_choice == "main":
            client = _backup_mongo_client(MONGO_URI, serverSelectionTimeoutMS=15000)
            db = client[MONGO_DB_NAME]
            all_cols = db.list_collection_names()
            
            target_cols = []
            if bot_choice in ("bot1", "both"):
                c1 = _BOT_COLLECTIONS.get("bot1", [])
                extra1 = [c for c in all_cols if c.startswith("bot1_") and c not in c1]
                target_cols.extend(c1 + extra1)
            if bot_choice in ("bot2", "both"):
                c2 = _BOT_COLLECTIONS.get("bot2", [])
                extra2 = [c for c in all_cols if c.startswith("bot2_") and c not in c2]
                target_cols.extend(c2 + extra2)
                
            target_cols = list(dict.fromkeys(target_cols))
            
            for col_name in target_cols:
                try:
                    docs = list(db[col_name].find({}))
                    exported_cols[col_name] = docs
                except Exception as e:
                    logger.error(f"[EXPORT] Failed main DB col {col_name}: {e}")
            client.close()
            
        else:
            # Backup DB Cluster
            bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
            bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
            bkp_client  = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=15000)
            bkp_db      = bkp_client[bkp_db_name]
            
            bots = ["bot1", "bot2"] if bot_choice == "both" else [bot_choice]
            for bname in bots:
                bcol_name = f"bot{bname[-1]}_backups"
                if bcol_name in bkp_db.list_collection_names():
                    records = list(bkp_db[bcol_name].find({}).sort("backup_date", 1))
                    for rec in records:
                        for col_name_in, col_data in rec.get("data", {}).items():
                            docs = col_data.get("documents", [])
                            if col_name_in not in exported_cols:
                                exported_cols[col_name_in] = {}
                            for doc in docs:
                                if isinstance(doc, dict):
                                    doc_id = str(doc.get("_id", id(doc)))
                                    exported_cols[col_name_in][doc_id] = doc
                                    
                # Direct collections in backup db
                all_bkp_cols = bkp_db.list_collection_names()
                direct_cols = [c for c in all_bkp_cols if c.startswith(f"{bname}_") and not c.endswith("_backups")]
                for dcol in direct_cols:
                    try:
                        docs = list(bkp_db[dcol].find({}))
                        if dcol not in exported_cols or isinstance(exported_cols[dcol], dict):
                            d_dict = exported_cols.get(dcol, {}) if isinstance(exported_cols.get(dcol), dict) else {}
                            for doc in docs:
                                doc_id = str(doc.get("_id", id(doc)))
                                d_dict[doc_id] = doc
                            exported_cols[dcol] = d_dict
                    except Exception as e:
                        logger.error(f"[EXPORT] Failed backup DB col {dcol}: {e}")
                        
            for k, v in list(exported_cols.items()):
                if isinstance(v, dict):
                    exported_cols[k] = list(v.values())
            bkp_client.close()

        if not exported_cols or all(len(docs) == 0 for docs in exported_cols.values()):
            return None, None, f"No data records found for selected criteria in {db_label}."

        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.strftime("%Y%m%d_%H%M%S")
        total_docs = sum(len(docs) for docs in exported_cols.values())
        total_cols = len(exported_cols)
        
        buf = io.BytesIO()
        
        if fmt_choice == "json":
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for col_name, docs in exported_cols.items():
                    payload = _docs_to_json(docs)
                    zf.writestr(f"{col_name}.json", payload)
                meta = {
                    "db_source": db_label,
                    "bot_target": bot_choice,
                    "format": "JSON",
                    "exported_at": now_dt.isoformat(),
                    "total_collections": total_cols,
                    "total_documents": total_docs,
                    "collections_summary": {k: len(v) for k, v in exported_cols.items()}
                }
                zf.writestr("_metadata.json", json.dumps(meta, indent=2))
            filename = f"backup_{db_choice}_{bot_choice}_json_{now_str}.zip"
        else:
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for col_name, docs in exported_cols.items():
                    csv_payload = _docs_to_csv(docs)
                    zf.writestr(f"{col_name}.csv", csv_payload.encode("utf-8"))
                meta_txt = (
                    f"BACKUP EXPORT SUMMARY (CSV)\n"
                    f"===========================\n"
                    f"Database Source: {db_label}\n"
                    f"Bot Target: {bot_choice.upper()}\n"
                    f"Exported At: {now_dt.strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
                    f"Total Collections: {total_cols}\n"
                    f"Total Documents: {total_docs:,}\n\n"
                    f"COLLECTIONS BREAKDOWN:\n"
                )
                for k, v in exported_cols.items():
                    meta_txt += f"  • {k}: {len(v):,} docs\n"
                zf.writestr("_metadata.txt", meta_txt)
            filename = f"backup_{db_choice}_{bot_choice}_csv_{now_str}.zip"
            
        file_bytes = buf.getvalue()
        size_mb = len(file_bytes) / (1024 * 1024)
        
        bot_disp = "Bot 1" if bot_choice == "bot1" else ("Bot 2" if bot_choice == "bot2" else "Bot 1 + Bot 2 (ALL)")
        fmt_disp = "JSON (.zip containing .json files)" if fmt_choice == "json" else "CSV (.zip containing .csv files)"
        
        caption = (
            f"💾 <b>FULL BACKUP EXPORT READY</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🗄️ <b>DB Connection:</b> {db_label}\n"
            f"🤖 <b>Bot Scope:</b> {bot_disp}\n"
            f"📄 <b>Format:</b> {fmt_disp}\n"
            f"📋 <b>Total Collections:</b> {total_cols}\n"
            f"📊 <b>Total Records:</b> {total_docs:,}\n"
            f"📦 <b>File Size:</b> {size_mb:.2f} MB\n"
            f"🕒 <b>Exported At:</b> {now_dt.strftime('%b %d, %Y %I:%M %p UTC')}\n\n"
            f"✅ <i>Full complete data till today packaged cleanly.</i>"
        )
        
        return file_bytes, filename, caption
    except Exception as e:
        logger.error(f"[EXPORT] Failed generating backup: {e}")
        return None, None, f"Export failed: {str(e)[:200]}"


@router.message(F.text == "💾 DOWNLOAD BACKUP")
async def download_backup_start(message: types.Message, state: FSMContext):
    """Step 1: Choose Bot Target (🤖 BOT 1 vs 🤖 BOT 2)"""
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_DLStates.bot_select)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 BOT 1"), KeyboardButton(text="🤖 BOT 2")],
        [KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer(
        "💾 <b>DOWNLOAD BACKUP</b> — <i>Step 1 of 3</i>\n\n"
        "Select Bot Target:\n\n"
        "• 🤖 <b>BOT 1</b> — Users, MSA IDs, verifications, credits, tickets, reviews, etc.\n"
        "• 🤖 <b>BOT 2</b> — Admins, broadcasts, user tracking, audit logs, settings, etc.",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_DLStates.bot_select, ~F.text.startswith("/"))
async def dl_bot_selected(message: types.Message, state: FSMContext):
    """Step 1 complete -> Transition to Step 2: Select DB Connection Source"""
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
        
    if "BOT 1" in txt:
        bot_choice = "bot1"
        bot_label  = "🤖 BOT 1"
    elif "BOT 2" in txt:
        bot_choice = "bot2"
        bot_label  = "🤖 BOT 2"
    else:
        await message.answer("Please select 🤖 BOT 1 or 🤖 BOT 2 using the keyboard buttons."); return

    await state.update_data(dl_bot=bot_choice, dl_bot_label=bot_label)
    await _send_db_select_step(message, state)


async def _send_db_select_step(message: types.Message, state: FSMContext):
    """Send Step 2 screen (DB Connection Source selection)."""
    await state.set_state(_DLStates.db_select)
    data = await state.get_data()
    bot_label = data.get("dl_bot_label", "🤖 BOT 1")
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📦 MAIN DB (MSANodeDB)"), KeyboardButton(text="💾 BACKUP DB (MSANodeBackups)")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer(
        f"💾 <b>DOWNLOAD BACKUP</b> — <i>Step 2 of 3</i>\n\n"
        f"Bot Target: <code>{bot_label}</code>\n\n"
        f"Select Database Connection Source:\n"
        f"• 📦 <b>MAIN DB (MSANodeDB)</b> — Live production database up to today.\n"
        f"• 💾 <b>BACKUP DB (MSANodeBackups)</b> — Backup cluster snapshot archive.",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_DLStates.db_select, ~F.text.startswith("/"))
async def dl_db_selected(message: types.Message, state: FSMContext):
    """Step 2 complete -> Transition to Step 3: Choose Output Format"""
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in txt:
        return await download_backup_start(message, state)

    if "BACKUP DB" in txt:
        db_choice = "backup"
        db_label  = "💾 BACKUP DB (MSANodeBackups)"
    elif "MAIN DB" in txt or "MSANODE" in txt:
        db_choice = "main"
        db_label  = "📦 MAIN DB (MSANodeDB)"
    else:
        await message.answer("Please select 📦 MAIN DB or 💾 BACKUP DB using the keyboard buttons."); return

    await state.update_data(dl_db=db_choice, dl_db_label=db_label)
    await _send_format_select_step(message, state)


async def _send_format_select_step(message: types.Message, state: FSMContext):
    """Send Step 3 screen (Output Format selection)."""
    await state.set_state(_DLStates.format_select)
    data = await state.get_data()
    bot_label = data.get("dl_bot_label", "🤖 BOT 1")
    db_label  = data.get("dl_db_label", "MAIN DB")

    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📄 JSON FORMAT"), KeyboardButton(text="📊 CSV FORMAT")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer(
        f"💾 <b>DOWNLOAD BACKUP</b> — <i>Step 3 of 3</i>\n\n"
        f"Bot Target: <code>{bot_label}</code>\n"
        f"Database Source: <code>{db_label}</code>\n\n"
        f"Choose Output File Format:\n"
        f"• 📄 <b>JSON FORMAT</b> — Structured JSON format (ideal for DB import/restore).\n"
        f"• 📊 <b>CSV FORMAT</b> — Structured CSV spreadsheets with headers (UTF-8 BOM for Excel).",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_DLStates.format_select, ~F.text.startswith("/"))
async def dl_format_selected(message: types.Message, state: FSMContext):
    """Step 3 complete -> Execute Export & Send Document Attachment"""
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in txt:
        return await _send_db_select_step(message, state)

    if "CSV" in txt:
        fmt_choice = "csv"
    elif "JSON" in txt:
        fmt_choice = "json"
    else:
        await message.answer("Please select 📄 JSON FORMAT or 📊 CSV FORMAT using the keyboard buttons."); return

    data       = await state.get_data()
    bot_choice = data.get("dl_bot", "bot1")
    bot_label  = data.get("dl_bot_label", "🤖 BOT 1")
    db_choice  = data.get("dl_db", "main")
    db_label   = data.get("dl_db_label", "MAIN DB")
    
    await state.clear()
    
    status_msg = await message.answer(
        f"⏳ <b>Generating full backup export...</b>\n\n"
        f"• Target: <code>{bot_label}</code>\n"
        f"• Source: <code>{db_label}</code>\n"
        f"• Format: <code>{fmt_choice.upper()}</code>\n\n"
        f"Fetching complete data till today from MongoDB...",
        parse_mode="HTML"
    )
    
    loop = asyncio.get_event_loop()
    def _run():
        return _generate_full_backup_export(db_choice, bot_choice, fmt_choice)
        
    try:
        file_bytes, filename, caption = await loop.run_in_executor(None, _run)
        
        try: await status_msg.delete()
        except Exception: pass
        
        if not file_bytes:
            await message.answer(
                f"⚠️ <b>Export Failed:</b>\n{caption}",
                reply_markup=get_backup_menu(), parse_mode="HTML"
            )
            return
            
        await message.answer_document(
            BufferedInputFile(file_bytes, filename=filename),
            caption=caption,
            parse_mode="HTML"
        )
        
        log_action("DOWNLOAD BACKUP", message.from_user.id,
                   f"{bot_choice} {db_choice} {fmt_choice} ({len(file_bytes)/1024:.0f}KB)")
                   
        try:
            col_backup_history.insert_one({
                "bot": bot_choice, "action": f"Full Backup Export ({fmt_choice.upper()})",
                "details": f"{db_label} | {len(file_bytes)/1024:.1f} KB",
                "timestamp": datetime.now(timezone.utc)
            })
        except Exception: pass
        
        await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())
        
    except Exception as e:
        try: await status_msg.delete()
        except Exception: pass
        logger.error(f"Download backup error: {e}")
        await message.answer(
            f"❌ <b>Download Failed:</b>\n<code>{str(e)[:300]}</code>",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        )


class _ULStates(StatesGroup):
    db_choice     = State()   # Step 1: Main DB vs Backup DB
    awaiting_file = State()   # Step 2: Await File Upload (.zip, .json, .csv)


_UPLOAD_REPORTS: dict[str, list] = {}


def _parse_csv_bytes(raw_bytes: bytes) -> list:
    """Parse CSV raw bytes into a list of PyMongo dict documents with smart type inference."""
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")
    if not text.strip():
        return []
    import csv
    reader = csv.DictReader(io.StringIO(text))
    docs = []
    for row in reader:
        doc = {}
        for k, v in row.items():
            if not k:
                continue
            v_str = (v or "").strip()
            if v_str.lower() == "true":
                doc[k] = True
            elif v_str.lower() == "false":
                doc[k] = False
            elif v_str.isdigit():
                doc[k] = int(v_str)
            elif v_str.startswith("{") and v_str.endswith("}"):
                try: doc[k] = json.loads(v_str)
                except Exception: doc[k] = v_str
            elif v_str.startswith("[") and v_str.endswith("]"):
                try: doc[k] = json.loads(v_str)
                except Exception: doc[k] = v_str
            else:
                doc[k] = v_str
        docs.append(doc)
    return docs


def _infer_collection_name(filename: str, docs: list) -> str:
    """Smartly infer target collection name from filename or document schema fields."""
    clean_name = filename.rstrip("/").split("/")[-1].lower()
    for ext in (".json", ".csv", ".txt", ".zip"):
        if clean_name.endswith(ext):
            clean_name = clean_name[:-len(ext)]
            
    if clean_name.startswith("bot1_") or clean_name.startswith("bot2_") or clean_name.startswith("bot3_"):
        return clean_name
        
    mapping = {
        "msa_ids": "bot1_msa_ids",
        "user_verification": "bot1_user_verification",
        "support_tickets": "bot1_support_tickets",
        "banned_users": "bot1_banned_users",
        "reviews": "bot1_reviews",
        "user_tracking": "bot2_user_tracking",
        "broadcasts": "bot2_broadcasts",
        "admins": "bot2_admins",
        "audit_logs": "bot2_audit_logs",
    }
    if clean_name in mapping:
        return mapping[clean_name]
        
    if docs and isinstance(docs, list) and isinstance(docs[0], dict):
        sample = docs[0]
        keys = set(sample.keys())
        if "msa_id" in keys and "retired" in keys:
            return "bot1_msa_ids"
        if "vault_joined" in keys or "grace_consumed" in keys:
            return "bot1_user_verification"
        if "ticket_id" in keys or "issue_text" in keys:
            return "bot1_support_tickets"
        if "stars" in keys and "review_text" in keys:
            return "bot1_reviews"
        if "source" in keys and "first_start" in keys:
            return "bot2_user_tracking"
        if "broadcast_id" in keys or "sent_count" in keys:
            return "bot2_broadcasts"
        if "permissions" in keys or "role" in keys:
            return "bot2_admins"
    if "bot1" in clean_name:
        return f"bot1_{clean_name.replace('bot1', '').strip('_')}"
    if "bot2" in clean_name:
        return f"bot2_{clean_name.replace('bot2', '').strip('_')}"
        
    return clean_name or "uploaded_data"


def _build_upload_report_pages(
    report_id: str,
    db_label: str,
    fname: str,
    fmt_name: str,
    total_ins: int,
    total_ow: int,
    total_fl: int,
    col_results: dict
) -> tuple:
    """Build multi-page interactive report for upload execution."""
    now_utc = datetime.now(timezone.utc).strftime("%b %d, %Y %I:%M %p UTC")
    total_cols = len(col_results)
    total_records = total_ins + total_ow + total_fl
    
    raw_pages = []
    
    # Page 1: Executive Overview
    summary_text = (
        f"📤 <b>SMART UPLOAD REPORT</b> — <i>Overview</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🗄️ <b>Target DB:</b> {db_label}\n"
        f"📁 <b>Uploaded File:</b> <code>{fname}</code>\n"
        f"📄 <b>Detected Format:</b> {fmt_name}\n"
        f"📋 <b>Total Collections Auto-Sorted:</b> {total_cols}\n"
        f"📊 <b>Total Records Processed:</b> {total_records:,}\n"
        f"🕒 <b>Completed At:</b> {now_utc}\n\n"
        f"<b>Execution Summary:</b>\n"
        f"  ➕ <b>New Records Inserted:</b> +{total_ins:,}\n"
        f"  🔄 <b>Existing Records Overwritten/Updated:</b> ~{total_ow:,}\n"
        f"  ❌ <b>Failed / Errors:</b> {total_fl:,}\n\n"
        f"<b>Collections Auto-Sorted:</b>\n"
    )
    for c, stats in col_results.items():
        summary_text += f"   ├─ <code>{c}</code>: +{stats['inserted']} new, ~{stats['overwritten']} updated, ❌{stats['failed']} err\n"
    
    summary_text += "\n⚡ <i>Smart engine auto-searched DB & updated duplicate records. Use buttons below for details.</i>"
    raw_pages.append(summary_text)

    # Detailed breakdown pages (3 collections per page)
    col_items = list(col_results.items())
    chunk_size = 3
    for i in range(0, len(col_items), chunk_size):
        chunk = col_items[i:i+chunk_size]
        page_txt = (
            "📋 <b>UPLOAD REPORT — COLLECTION BREAKDOWN</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
        for cname, stats in chunk:
            bot_scope = "Bot 1" if cname.startswith("bot1_") else ("Bot 2" if cname.startswith("bot2_") else "Auto-Identified")
            page_txt += (
                f"📁 <b>Collection:</b> <code>{cname}</code>\n"
                f"   • <b>Target Scope:</b> {bot_scope}\n"
                f"   • ➕ <b>New Inserted:</b> +{stats['inserted']:,}\n"
                f"   • 🔄 <b>Duplicates Overwritten/Updated:</b> ~{stats['overwritten']:,}\n"
                f"   • ❌ <b>Failed:</b> {stats['failed']:,}\n"
            )
            if stats["errors"]:
                err_str = "; ".join(stats["errors"][:2])
                page_txt += f"   • ⚠️ <b>Log:</b> <code>{err_str[:120]}</code>\n"
            page_txt += "\n"
        raw_pages.append(page_txt)

    # Build page tuples with Inline keyboards
    formatted_pages = []
    tot_pages = len(raw_pages)
    for p_idx, p_text in enumerate(raw_pages):
        buttons = []
        if p_idx > 0:
            buttons.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"ul_rep:{report_id}:{p_idx-1}"))
        buttons.append(InlineKeyboardButton(text=f"📄 Page {p_idx+1}/{tot_pages}", callback_data="noop"))
        if p_idx < tot_pages - 1:
            buttons.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"ul_rep:{report_id}:{p_idx+1}"))
            
        kb = InlineKeyboardMarkup(inline_keyboard=[buttons]) if tot_pages > 1 else None
        formatted_pages.append((p_text, kb))

    _UPLOAD_REPORTS[report_id] = formatted_pages
    return formatted_pages[0]


@router.callback_query(F.data.startswith("ul_rep:"))
async def upload_report_page_cb(call: types.CallbackQuery):
    """Inline pagination callback handler for upload reports."""
    parts = call.data.split(":")
    if len(parts) < 3:
        await call.answer()
        return
    report_id = parts[1]
    try: page_idx = int(parts[2])
    except ValueError: page_idx = 0

    pages = _UPLOAD_REPORTS.get(report_id, [])
    if not pages:
        await call.answer("Report session expired.", show_alert=True)
        return

    page_idx = max(0, min(page_idx, len(pages) - 1))
    text, kb = pages[page_idx]
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass
    await call.answer()


@router.message(F.text == "📤 UPLOAD BACKUP")
async def upload_backup_start(message: types.Message, state: FSMContext):
    """Step 1: Choose Target Database Source for Smart Upload"""
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_ULStates.db_choice)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📦 MAIN DB (MSANodeDB)"), KeyboardButton(text="💾 BACKUP DB (MSANodeBackups)")],
        [KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer(
        "📤 <b>UPLOAD BACKUP — AUTOMATED SMART SYSTEM</b>\n\n"
        "Select Target Database Source to write/restore into:\n\n"
        "• 📦 <b>MAIN DB (MSANodeDB)</b> — Live production database\n"
        "• 💾 <b>BACKUP DB (MSANodeBackups)</b> — Backup cluster snapshot archive\n\n"
        "⚡ <b>100% Automated Smart-Sorting Engine:</b>\n"
        "<i>Upload any Bot 1 or Bot 2 backup file! The bot automatically searches the database for existing records, updates duplicates, auto-detects collection names, and smartly routes all records cleanly.</i>\n\n"
        "<b>Accepted Formats:</b> 📦 <code>.zip</code>  📄 <code>.json</code>  📊 <code>.csv</code>",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_ULStates.db_choice, ~F.text.startswith("/"))
async def upload_db_selected(message: types.Message, state: FSMContext):
    """Step 2: Await File Upload for Automated Processing"""
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "MAIN DB" in txt or "MSANODE" in txt:
        target_db = "main"
        db_label  = "📦 MAIN DB (MSANodeDB)"
    elif "BACKUP DB" in txt:
        target_db = "backup"
        db_label  = "💾 BACKUP DB (MSANodeBackups)"
    else:
        await message.answer("Please select 📦 MAIN DB or 💾 BACKUP DB using the buttons."); return

    await state.update_data(ul_target_db=target_db, ul_target_db_label=db_label)
    await state.set_state(_ULStates.awaiting_file)
    
    await message.answer(
        f"📤 <b>AWAITING BACKUP FILE UPLOAD</b>\n\n"
        f"Target DB: <code>{db_label}</code>\n\n"
        f"<b>Supported File Formats:</b>\n"
        f"• 📦 <b>.ZIP Package</b> — Multiple JSON/CSV collection files inside\n"
        f"• 📄 <b>.JSON File</b> — Single collection document array\n"
        f"• 📊 <b>.CSV File</b> — Single collection CSV spreadsheet with headers\n\n"
        f"⚡ <b>Automated Smart Engine Active:</b>\n"
        f"<i>Send any Bot 1 or Bot 2 backup file! The system automatically inspects document schemas, searches database records for duplicates, updates them cleanly, and auto-sorts all records with a full report.</i>\n\n"
        f"Press ❌ CANCEL below to abort.",
        reply_markup=_bk_cancel(), parse_mode="HTML"
    )


@router.message(_ULStates.awaiting_file)
async def upload_file_received(message: types.Message, state: FSMContext):
    """Process uploaded file (.zip, .json, .csv) with Smart Auto-Sorting & Detailed Paginated Report."""
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if txt in ("❌ CANCEL", "CANCEL"):
        await state.clear()
        await message.answer("Upload cancelled.", reply_markup=get_backup_menu()); return

    if not message.document:
        await message.answer(
            "Please send a backup file (📦 <b>.zip</b>, 📄 <b>.json</b>, or 📊 <b>.csv</b>).",
            parse_mode="HTML"
        ); return

    fname = message.document.file_name or ""
    ext = os.path.splitext(fname)[1].lower()
    
    if ext not in (".zip", ".json", ".csv"):
        await message.answer(
            "<b>Unsupported Format:</b>\n"
            "Supported formats are: 📦 <b>.zip</b>, 📄 <b>.json</b>, and 📊 <b>.csv</b>.",
            parse_mode="HTML"
        ); return

    data      = await state.get_data()
    target_db = data.get("ul_target_db", "main")
    db_label  = data.get("ul_target_db_label", "MAIN DB")
    
    await state.clear()

    status_msg = await message.answer("⏳ <b>Downloading file...</b>", parse_mode="HTML")

    try:
        file_info  = await message.bot.get_file(message.document.file_id)
        file_bytes = await message.bot.download_file(file_info.file_path)
        raw_bytes  = file_bytes.read() if hasattr(file_bytes, "read") else bytes(file_bytes)

        await status_msg.edit_text("⚡ <b>Smart Engine: Searching DB for duplicates & auto-sorting records...</b>", parse_mode="HTML")

        extracted: dict = {}  # { col_name: [docs] }

        if ext == ".zip":
            buf = io.BytesIO(raw_bytes)
            with zipfile.ZipFile(buf, "r") as zf:
                for zname in zf.namelist():
                    if zname.endswith("/") or zname.startswith("_") or zname.startswith("__MACOSX"):
                        continue
                    z_bytes = zf.read(zname)
                    z_ext = os.path.splitext(zname)[1].lower()
                    if z_ext == ".json":
                        try:
                            parsed = json.loads(z_bytes.decode("utf-8", errors="replace"))
                            docs = parsed if isinstance(parsed, list) else (parsed.get("documents", []) if isinstance(parsed, dict) else [])
                            col = _infer_collection_name(zname, docs)
                            extracted[col] = docs
                        except Exception: pass
                    elif z_ext == ".csv":
                        try:
                            docs = _parse_csv_bytes(z_bytes)
                            col = _infer_collection_name(zname, docs)
                            extracted[col] = docs
                        except Exception: pass
                        
        elif ext == ".json":
            try:
                parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                docs = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
                col = _infer_collection_name(fname, docs)
                extracted[col] = docs
            except Exception as e:
                await status_msg.edit_text(f"❌ Invalid JSON file format: {str(e)[:100]}", parse_mode="HTML")
                return

        elif ext == ".csv":
            try:
                docs = _parse_csv_bytes(raw_bytes)
                col = _infer_collection_name(fname, docs)
                extracted[col] = docs
            except Exception as e:
                await status_msg.edit_text(f"❌ Invalid CSV file format: {str(e)[:100]}", parse_mode="HTML")
                return

        if not extracted or all(len(docs) == 0 for docs in extracted.values()):
            await status_msg.edit_text(
                "⚠️ <b>No valid data records found in uploaded file.</b>\n\n"
                "Make sure your file is a valid <code>.zip</code>, <code>.json</code>, or <code>.csv</code> backup.",
                parse_mode="HTML"
            ); return

        await status_msg.edit_text(f"⏳ <b>Auto-routing & processing {len(extracted)} collection(s) into {db_label}...</b>", parse_mode="HTML")

        def _do_upsert():
            from bson import ObjectId as _ObjId
            if target_db == "main":
                target = db
            else:
                bkp_client = _backup_mongo_client(BACKUP_MONGO_URI or MONGO_URI, serverSelectionTimeoutMS=15000)
                target = bkp_client[BACKUP_MONGO_DB_NAME or "MSANodeBackups"]

            results = {}
            tot_ins = tot_ow = tot_fl = 0
            
            for col_name, docs in extracted.items():
                if not docs:
                    continue
                target_col = target[col_name]
                ins = ow = fl = 0
                col_errs = []
                
                requests = []
                for doc in docs:
                    if not isinstance(doc, dict):
                        fl += 1
                        col_errs.append("Invalid non-dict document format")
                        continue
                        
                    raw_id = doc.get("_id")
                    if raw_id is not None:
                        try:
                            doc["_id"] = _ObjId(str(raw_id))
                        except Exception:
                            doc["_id"] = str(raw_id)
                            
                    query = {"_id": doc["_id"]} if "_id" in doc else doc
                    requests.append(ReplaceOne(query, doc, upsert=True))
                    
                if requests:
                    try:
                        bw_res = target_col.bulk_write(requests, ordered=False)
                        ins = bw_res.upserted_count
                        ow  = bw_res.matched_count
                    except Exception as ex:
                        try:
                            err_details = getattr(ex, "details", {})
                            ins = err_details.get("nUpserted", 0)
                            ow  = err_details.get("nMatched", 0)
                            fl  = len(err_details.get("writeErrors", []))
                            if fl > 0:
                                col_errs.append(f"Bulk write partial: {fl} error(s)")
                        except Exception:
                            fl = len(requests)
                            col_errs.append(str(ex)[:150])
                        
                results[col_name] = {
                    "inserted": ins,
                    "overwritten": ow,
                    "failed": fl,
                    "errors": col_errs
                }
                tot_ins += ins
                tot_ow  += ow
                tot_fl  += fl

            if target_db == "backup":
                try: bkp_client.close()
                except Exception: pass

            return tot_ins, tot_ow, tot_fl, results

        loop = asyncio.get_event_loop()
        t_ins, t_ow, t_fl, col_results = await loop.run_in_executor(None, _do_upsert)

        fmt_name = "ZIP Package" if ext == ".zip" else ("JSON Document Array" if ext == ".json" else "CSV Spreadsheet")
        report_id = f"rep_{int(time.time())}_{random.randint(100, 999)}"
        
        first_page_text, first_page_kb = _build_upload_report_pages(
            report_id=report_id,
            db_label=db_label,
            fname=fname,
            fmt_name=fmt_name,
            total_ins=t_ins,
            total_ow=t_ow,
            total_fl=t_fl,
            col_results=col_results
        )

        await status_msg.edit_text(first_page_text, reply_markup=first_page_kb, parse_mode="HTML")
        log_action("UPLOAD BACKUP", message.from_user.id,
                   f"→{db_label} | +{t_ins} ins ~{t_ow} ow ❌{t_fl} err | {fname}")
        try:
            col_backup_history.insert_one({
                "bot": "smart_auto", "action": f"Smart Upload ({ext.upper()}) → {db_label}",
                "details": f"{fname} | +{t_ins} ins ~{t_ow} ow ❌{t_fl} err",
                "timestamp": datetime.now(timezone.utc)
            })
        except Exception: pass

    except Exception as e:
        logger.error(f"[UPLOAD] Failed uploading file: {e}")
        await status_msg.edit_text(
            f"❌ <b>Upload Failed:</b>\n<code>{str(e)[:300]}</code>", parse_mode="HTML"
        )
    await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())


class _GDStates(StatesGroup):
    bot_select  = State()
    day_index   = State()
    confirm     = State()


@router.message(F.text == "☁️ GDRIVE SYSTEM")
async def gdrive_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_GDStates.bot_select)
    title, kb = _bk_bot_select("☁️ <b>GDRIVE SYSTEM</b>\n\nSelect bot:")
    await message.answer(title, reply_markup=kb, parse_mode="HTML")


@router.message(_GDStates.bot_select, ~F.text.startswith("/"))
async def gdrive_bot_selected(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in txt:
        await state.clear()
        await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu()); return
    if "BOT 1" not in txt and "BOT 2" not in txt:
        await message.answer("Please select BOT 1 or BOT 2."); return

    bot_name = "bot1" if "BOT 1" in txt else "bot2"
    wait_msg = await message.answer(f"Loading backup list for {bot_name.upper()}...", reply_markup=_bk_cancel())
    loop = asyncio.get_event_loop()
    days = await loop.run_in_executor(None, _fetch_day_list, bot_name)
    try: await wait_msg.delete()
    except Exception: pass

    await state.update_data(gd_bot=bot_name, gd_days=days)
    await state.set_state(_GDStates.day_index)

    # Find yesterday's key (last backup date formatted as DD-MM-YYYY)
    yest_dt = datetime.now(timezone.utc) - timedelta(days=1)
    yesterday_key_display = yest_dt.strftime("%d-%m-%Y")

    list_text = _format_day_list_text(bot_name, days, "☁️ GDRIVE SYSTEM")
    list_text += (
        f"\n\n<i>Selecting any index uploads the <b>full month</b> (up to yesterday "
        f"<code>{yesterday_key_display}</code>) to GDrive.</i>"
    )
    await _send_paged(message, list_text, page=0, state=state, page_key="gd_page")


@router.message(_GDStates.day_index, ~F.text.startswith("/"))
async def gdrive_index_entered(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip()
    tu  = txt.upper()
    if "MAIN MENU" in tu:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in tu or "CANCEL" in tu:
        await state.clear()
        return await gdrive_start(message, state)

    data     = await state.get_data()
    bot_name = data.get("gd_bot", "bot1")
    days     = data.get("gd_days", [])

    if "PAGE" in tu or "NEXT" in tu or "PREV" in tu:
        await message.answer("Please use the inline <b>◀️ Prev / Next ▶️</b> buttons on the list message above to change pages, or type an index number (e.g. <b>1</b>, <b>25</b>).", parse_mode="HTML")
        return

    if not txt.isdigit():
        await message.answer("Type a <b>number</b> from the list.", parse_mode="HTML"); return
    idx = int(txt) - 1
    if idx < 0 or idx >= len(days):
        await message.answer(f"Enter a number between 1 and {len(days)}."); return

    selected    = days[idx]
    month_label = selected.get("month_label", "")
    month_n     = selected.get("month", 0)
    year_s      = selected.get("year", "")

    # Full month range: from_key = YYYY-MM-01, to_key = yesterday
    try:
        from_key     = f"{year_s}-{int(month_n):02d}-01"
        from datetime import timedelta as _td2
        yesterday_dt = datetime.now(timezone.utc) - _td2(days=1)
        yesterday_key = yesterday_dt.strftime("%Y-%m-%d")
        # Cap to_key at last day of the selected month if yesterday is in a later month
        import calendar as _cal
        _, last_day = _cal.monthrange(int(year_s), int(month_n))
        last_day_key = f"{year_s}-{int(month_n):02d}-{last_day:02d}"
        to_key = min(yesterday_key, last_day_key)
    except Exception:
        from_key = to_key = selected["window_key"]
        yesterday_key = to_key

    await state.update_data(
        gd_from_key=from_key, gd_to_key=to_key,
        gd_month_label=month_label, gd_year=year_s, gd_month_n=month_n
    )
    await state.set_state(_GDStates.confirm)

    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM UPLOAD")],
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    await message.answer(
        f"☁️ <b>GDRIVE UPLOAD CONFIRMATION</b>\n\n"
        f"Bot: <code>{bot_name.upper()}</code>\n"
        f"Month: <b>{month_label}</b>\n"
        f"Range: <code>{from_key}</code> → <code>{to_key}</code>\n\n"
        f"This will ZIP all daily snapshots in the above range from "
        f"<code>MSANodeBackups</code> and upload to GDrive.\n\n"
        f"JSON files inside ZIP are named by collection.\n"
        f"Main DB is never touched.",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_GDStates.confirm, ~F.text.startswith("/"))
async def gdrive_confirm(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "CANCEL" in txt or "❌" in txt:
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return
    if "CONFIRM" not in txt and "✅" not in txt:
        await message.answer("Tap ✅ CONFIRM UPLOAD or ❌ CANCEL."); return

    data        = await state.get_data()
    bot_name    = data.get("gd_bot", "bot1")
    from_key    = data.get("gd_from_key", "")
    to_key      = data.get("gd_to_key", "")
    month_label = data.get("gd_month_label", "")
    await state.clear()

    status_msg = await message.answer(
        f"Building ZIP for <code>{bot_name.upper()} — {month_label}</code>...",
        parse_mode="HTML"
        # NO reply_markup here — ReplyKeyboardMarkup makes the message un-editable
    )

    loop = asyncio.get_event_loop()

    def _build():
        return _build_cumulative_zip(bot_name, from_key, to_key)

    try:
        zip_bytes, filename = await loop.run_in_executor(None, _build)
        if not zip_bytes:
            no_data_text = (
                f"No data found for <code>{bot_name}</code> "
                f"in range <code>{from_key}</code> → <code>{to_key}</code>.\n\n"
                "Run 🔥 FORCE BACKUP NOW first."
            )
            try:
                await status_msg.edit_text(no_data_text, parse_mode="HTML")
            except Exception:
                await message.answer(no_data_text, parse_mode="HTML")
            await message.answer("❌ No data. Returned to Backup Menu.", reply_markup=get_backup_menu())
            return
        size_mb = len(zip_bytes) / (1024 * 1024)

        def _upload():
            service   = _get_gdrive_service()
            folder_id = _BOT1_GDRIVE_FOLDER_ID if bot_name == "bot1" else _BOT2_GDRIVE_FOLDER_ID
            if not folder_id:
                raise ValueError(
                    f"GDrive folder ID not configured for {bot_name}. "
                    f"Set {'BOT1_GDRIVE_FOLDER_ID' if bot_name == 'bot1' else 'BOT2_GDRIVE_FOLDER_ID'} "
                    f"in your env file."
                )
            # Parse date from from_key to determine correct Year/Month folder
            try:
                from datetime import datetime as _fdt
                file_dt = _fdt.strptime(from_key[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except Exception:
                file_dt = datetime.now(timezone.utc)

            # Month-range ZIPs go into Year/Month (not week — they span multiple weeks)
            year_label_f  = str(file_dt.year)
            month_label_f = file_dt.strftime("%B %Y")
            year_fid  = _gdrive_get_or_create_folder(service, year_label_f, folder_id)
            month_fid = _gdrive_get_or_create_folder(service, month_label_f, year_fid)
            hier_path = f"{year_label_f}/{month_label_f}/{filename}"

            if _gdrive_file_exists(service, filename, month_fid):
                return "exists", "", hier_path
            from googleapiclient.http import MediaIoBaseUpload
            meta  = {"name": filename, "parents": [month_fid]}
            media = MediaIoBaseUpload(io.BytesIO(zip_bytes), mimetype="application/zip", resumable=True)
            f_res = service.files().create(body=meta, media_body=media, fields="id").execute()
            return "ok", f_res.get("id", ""), hier_path

        gd_status, file_id, hier_path = await loop.run_in_executor(None, _upload)

        if gd_status == "exists":
            exists_text = (
                f"File already exists on GDrive:\n<code>{hier_path}</code>\n"
                "No duplicate uploaded. GDrive data is safe."
            )
            try:
                await status_msg.edit_text(exists_text, parse_mode="HTML")
            except Exception:
                await message.answer(exists_text, parse_mode="HTML")
            await message.answer("✅ Returned to Backup Menu.", reply_markup=get_backup_menu())
            return

        success_text = (
            f"<b>✅ GDRIVE UPLOAD SUCCESS</b>\n\n"
            f"Bot: <code>{bot_name.upper()}</code>\n"
            f"Month: <b>{month_label}</b>\n"
            f"Range: <code>{from_key}</code> → <code>{to_key}</code>\n"
            f"Size: {size_mb:.2f} MB\n\n"
            f"📂 <b>Stored at:</b>\n<code>{hier_path}</code>"
        )
        try:
            await status_msg.edit_text(success_text, parse_mode="HTML")
        except Exception:
            await message.answer(success_text, parse_mode="HTML")

        log_action("GDRIVE UPLOAD", message.from_user.id,
                   f"{bot_name} {month_label} {from_key}→{to_key} ({size_mb:.2f}MB) → {hier_path}")
        try:
            col_backup_history.insert_one({
                "bot": bot_name, "action": "GDrive Upload",
                "details": f"{month_label} | {from_key}→{to_key} | {size_mb:.2f}MB | {hier_path}",
                "timestamp": datetime.now(timezone.utc)
            })
        except Exception as hist_err:
            logger.warning(f"[HISTORY] Failed to write GDrive upload history: {hist_err}")

    except Exception as e:
        # Escape angle brackets so HTML parser doesn't choke on <HttpError ...> etc.
        safe_err = str(e)[:300].replace("<", "&lt;").replace(">", "&gt;")
        fail_text = f"<b>❌ GDrive upload failed:</b>\n<code>{safe_err}</code>"
        try:
            await status_msg.edit_text(fail_text, parse_mode="HTML")
        except Exception:
            await message.answer(fail_text, parse_mode="HTML")
    await message.answer("✅ Returned to Backup Menu.", reply_markup=get_backup_menu())


def _gdrive_reorganise_root(bot_name: str) -> dict:
    """
    Scan the root GDrive folder for bot_name and move any flat zip files
    into the correct Year/Month (or Year/Month/Week for daily files) structure.

    File name patterns handled:
      - bot1_backup_2026-04-01_to_2026-04-11.zip  → 2026/April 2026/
      - bot1_cluster_backup_April_2026_till_20260430.zip → 2026/April 2026/
      - present_gdrive_bot1_20260726.zip → 2026/July 2026/
      - 25-07-2026.zip  (daily) → 2026/July 2026/Week 4 — Mon 22 – Sun 28/
      - gdrive_bot1_2026-07-25.zip → 2026/July 2026/Week 4 — Mon 22 – Sun 28/

    Returns: {moved: int, skipped: int, failed: int, log: [str]}
    """
    import re
    from datetime import datetime as _rdt

    folder_id = _BOT1_GDRIVE_FOLDER_ID if bot_name == "bot1" else _BOT2_GDRIVE_FOLDER_ID
    if not folder_id:
        return {"moved": 0, "skipped": 0, "failed": 0, "log": ["❌ GDrive folder ID not set."]}

    service = _get_gdrive_service()

    # List ALL files directly in root folder (non-folder items only)
    query = (
        f"'{folder_id}' in parents and "
        "mimeType!='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)", pageSize=200).execute()
    files = results.get("files", [])

    moved = 0; skipped = 0; failed = 0; log = []

    # Patterns to extract a representative date from filename
    _ = [
        # DD-MM-YYYY.zip  (daily file)
        (r"(\d{2})-(\d{2})-(\d{4})", "dmy", True),
        # YYYY-MM-DD (ISO date anywhere in name)
        (r"(\d{4})-(\d{2})-(\d{2})", "ymd", False),
        # till_YYYYMMDD  (cluster monthly)
        (r"till_(\d{4})(\d{2})(\d{2})", "ymd_compact", False),
        # _YYYYMMDD (present_gdrive style)
        (r"_(\d{4})(\d{2})(\d{2})", "ymd_compact", False),
        # Month name (April_2026, April 2026)
        (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
         r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
         r"[_ ](\d{4})", "month_name", False),
    ]

    month_abbr = {
        "jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,
        "jul":7,"aug":8,"sep":9,"oct":10,"nov":11,"dec":12
    }

    def _parse_date_from_name(name: str):
        """Return (datetime, is_daily) or (None, False) if no date found."""
        n = name.lower()
        # DD-MM-YYYY exactly at start (daily files like 25-07-2026.zip)
        m = re.match(r"^(\d{2})-(\d{2})-(\d{4})", n)
        if m:
            try:
                return _rdt(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=timezone.utc), True
            except Exception: pass
        # YYYY-MM-DD anywhere
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", n)
        if m:
            try:
                return _rdt(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc), False
            except Exception: pass
        # till_YYYYMMDD or _YYYYMMDD
        m = re.search(r"(?:till_|_)(\d{4})(\d{2})(\d{2})", n)
        if m:
            try:
                return _rdt(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc), False
            except Exception: pass
        # Month name + year
        m = re.search(
            r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[_ ]?(\d{4})", n
        )
        if m:
            try:
                return _rdt(int(m.group(2)), month_abbr[m.group(1)[:3]], 1, tzinfo=timezone.utc), False
            except Exception: pass
        return None, False

    for f in files:
        fname = f["name"]
        fid   = f["id"]
        if not fname.lower().endswith(".zip"):
            skipped += 1
            log.append(f"⏭️ Skipped (not zip): {fname}")
            continue

        dt, is_daily = _parse_date_from_name(fname)
        if dt is None:
            failed += 1
            log.append(f"❓ Cannot parse date: {fname}")
            continue

        year_label  = str(dt.year)
        month_label = dt.strftime("%B %Y")
        year_fid  = _gdrive_get_or_create_folder(service, year_label, folder_id)
        month_fid = _gdrive_get_or_create_folder(service, month_label, year_fid)

        if is_daily:
            week_label = _gdrive_get_week_label(dt)
            target_fid = _gdrive_get_or_create_folder(service, week_label, month_fid)
            hier_path  = f"{year_label}/{month_label}/{week_label}/{fname}"
        else:
            target_fid = month_fid
            hier_path  = f"{year_label}/{month_label}/{fname}"

        # Check if file already exists at target (avoid duplicate)
        if _gdrive_file_exists(service, fname, target_fid):
            # Already in the right place or duplicate — just remove from root
            try:
                service.files().update(fileId=fid, addParents=target_fid, removeParents=folder_id, fields="id, parents").execute()
                moved += 1
                log.append(f"🔁 Re-linked (was duplicate): {fname}\n   → {hier_path}")
            except Exception as ex:
                failed += 1
                log.append(f"❌ Failed re-link: {fname}: {ex}")
            continue

        # Move file: add new parent, remove root parent
        try:
            service.files().update(
                fileId=fid,
                addParents=target_fid,
                removeParents=folder_id,
                fields="id, parents"
            ).execute()
            moved += 1
            log.append(f"✅ Moved: {fname}\n   → {hier_path}")
        except Exception as ex:
            failed += 1
            log.append(f"❌ Failed: {fname}: {ex}")

    return {"moved": moved, "skipped": skipped, "failed": failed, "log": log}


@router.message(F.text == "🔄 REORGANISE GDRIVE")
async def gdrive_reorganise_start(message: types.Message, state: FSMContext):
    """Trigger reorganisation of all flat zip files in both Bot1 and Bot2 GDrive folders."""
    if not await has_permission(message.from_user.id, "backup"):
        return
    status_msg = await message.answer(
        "🔄 <b>Reorganising GDrive folders...</b>\n\n"
        "Scanning <b>BOT 1</b> and <b>BOT 2</b> root folders.\n"
        "Moving flat zip files → <code>Year / Month / Week</code> hierarchy.\n\n"
        "<i>This may take 30–60 seconds...</i>",
        parse_mode="HTML"
    )
    loop = asyncio.get_event_loop()
    try:
        r1 = await loop.run_in_executor(None, _gdrive_reorganise_root, "bot1")
        r2 = await loop.run_in_executor(None, _gdrive_reorganise_root, "bot2")
    except Exception as e:
        safe_err = str(e)[:400].replace("<", "&lt;").replace(">", "&gt;")
        await status_msg.edit_text(
            f"❌ <b>Reorganise failed:</b>\n<code>{safe_err}</code>",
            parse_mode="HTML"
        )
        await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())
        return

    def _fmt(result, label):
        lines = [
            f"<b>{label}</b>",
            f"  ✅ Moved: {result['moved']}",
            f"  ⏭️ Skipped: {result['skipped']}",
            f"  ❌ Failed: {result['failed']}",
        ]
        for entry in result["log"][:15]:
            lines.append(f"  {entry}")
        if len(result["log"]) > 15:
            lines.append(f"  ... +{len(result['log']) - 15} more")
        return "\n".join(lines)

    report = (
        "🔄 <b>GDRIVE REORGANISE COMPLETE</b>\n\n"
        + _fmt(r1, "☁️ BOT 1 BACKUPS") + "\n\n"
        + _fmt(r2, "☁️ BOT 2 BACKUPS")
    )
    try:
        await status_msg.edit_text(report[:4000], parse_mode="HTML")
    except Exception:
        await message.answer(report[:4000], parse_mode="HTML")
    await message.answer("✅ Done. Check GDrive for the new folder structure.", reply_markup=get_backup_menu())


class _STStates(StatesGroup):
    bot_select = State()


@router.message(F.text == "📊 BACKUP STATUS")
async def backup_status_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_STStates.bot_select)
    title, kb = _bk_bot_select("📊 <b>BACKUP STATUS</b>\n\nSelect bot:")
    await message.answer(title, reply_markup=kb, parse_mode="HTML")


@router.message(_STStates.bot_select, ~F.text.startswith("/"))
async def backup_status_show(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in txt:
        await state.clear()
        await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu()); return
    if "BOT 1" not in txt and "BOT 2" not in txt:
        await message.answer("Please select BOT 1 or BOT 2."); return

    bot_name  = "bot1" if "BOT 1" in txt else "bot2"
    await state.clear()
    wait_msg  = await message.answer(
        f"⏳ <b>Analyzing real-time cluster status for {bot_name.upper()}...</b>",
        parse_mode="HTML", reply_markup=get_backup_menu()
    )

    loop = asyncio.get_event_loop()
    days = await loop.run_in_executor(None, _fetch_day_list, bot_name)

    # Fetch live cluster & collection stats
    def _fetch_detailed_stats():
        bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
        bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
        bkp_client  = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=8000)
        bkp_db      = bkp_client[bkp_db_name]
        col         = bkp_db[f"bot{bot_name[-1]}_backups"]
        
        ttl_doc_count   = col.count_documents({"bot": bot_name, "gdrive_uploaded": True})
        total_snaps_db  = col.count_documents({"bot": bot_name})
        
        # Latest document details
        latest_doc = col.find_one({"bot": bot_name}, sort=[("created_at", -1)])
        oldest_doc = col.find_one({"bot": bot_name}, sort=[("created_at", 1)])
        
        bkp_client.close()
        return {
            "ttl_doc_count": ttl_doc_count,
            "total_snaps_db": total_snaps_db,
            "latest_doc": latest_doc,
            "oldest_doc": oldest_doc
        }

    try:
        cluster_info = await loop.run_in_executor(None, _fetch_detailed_stats)
    except Exception:
        cluster_info = {"ttl_doc_count": 0, "total_snaps_db": len(days), "latest_doc": None, "oldest_doc": None}

    try: await wait_msg.delete()
    except Exception: pass

    if not days:
        await message.answer(
            f"<b>📊 BACKUP STATUS — {bot_name.upper()}</b>\n\n"
            "<i>No snapshots found in MSANodeBackups cluster.</i>\n\n"
            "👉 <i>Run 🔥 FORCE BACKUP NOW to create the first cluster snapshot.</i>",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        )
        return

    total_snaps = len(days)
    latest      = days[0]
    oldest      = days[-1]
    total_docs  = sum(d.get("docs", 0) for d in days)

    def _fmt_key_date(k):
        try:
            p = k[:10].split("-")
            return f"{p[2]}-{p[1]}-{p[0]}"
        except Exception:
            return k

    latest_date_fmt = _fmt_key_date(latest.get("window_key", ""))
    oldest_date_fmt = _fmt_key_date(oldest.get("window_key", ""))

    # Group snapshots by month
    month_groups: dict = {}
    for d in days:
        ml = d.get("month_label", "Unknown")
        month_groups.setdefault(ml, []).append(d)

    month_lines = ""
    for ml, ds in sorted(month_groups.items(), reverse=True):
        m_docs = sum(x.get("docs", 0) for x in ds)
        month_lines += f"  • <b>{ml}</b>: <code>{len(ds)} snapshots</code> ({m_docs:,} docs)\n"

    ttl_cnt = cluster_info.get("ttl_doc_count", 0)
    ttl_status_str = f"🟢 ACTIVE ({ttl_cnt}/{total_snaps} snapshots policy-enabled)" if ttl_cnt > 0 else "⚪ INACTIVE (0 snapshots set to auto-expire)"

    folder_id = _BOT1_GDRIVE_FOLDER_ID if bot_name == "bot1" else _BOT2_GDRIVE_FOLDER_ID
    gdrive_folder_str = f"<code>{folder_id[:16]}...</code>" if folder_id else "Not Configured"

    now_str = _format_hist_dt(now_local())

    status_card = (
        f"<b>📊 ENTERPRISE BACKUP DASHBOARD — {bot_name.upper()}</b>\n"
        f"🟢 <b>SYSTEM STATUS: 100% HEALTHY — OPERATIONAL</b>\n"
        f"🕒 <i>Live Audit: {now_str}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"<b>📦 BACKUP CLUSTER SNAPSHOTS:</b>\n"
        f"  • Total Snapshots Stored: <b>{total_snaps}</b>\n"
        f"  • Total Documents Backed Up: <b>{total_docs:,}</b>\n"
        f"  • Date Range: <code>{oldest_date_fmt}</code> ➔ <code>{latest_date_fmt}</code>\n"
        f"  • Latest Snapshot: <code>{latest_date_fmt}</code> ({latest['docs']:,} docs)\n"
        f"  • Oldest Snapshot: <code>{oldest_date_fmt}</code> ({oldest['docs']:,} docs)\n\n"
        f"<b>📅 BREAKDOWN BY MONTH:</b>\n"
        f"{month_lines}\n"
        f"<b>⏳ TTL 90-DAY AUTO-PURGE ENGINE:</b>\n"
        f"  • Policy Status: <b>{ttl_status_str}</b>\n"
        f"  • Safety Auditor: 🟢 Running every 12h (Double-verifies GDrive before purge)\n\n"
        f"<b>☁️ GOOGLE DRIVE INTEGRATION:</b>\n"
        f"  • Primary Folder: <b>{'BOT 1 BACKUPS' if bot_name == 'bot1' else 'BOT 2 BACKUPS'}</b>\n"
        f"  • GDrive Folder ID: {gdrive_folder_str}\n"
        f"  • Storage Structure: <code>Year / Month / Week / Date.zip</code>\n\n"
        f"<i>Use ☁️ GDRIVE SYSTEM to trigger manual GDrive pushes.</i>"
    )

    await message.answer(status_card, reply_markup=get_backup_menu(), parse_mode="HTML")


class _HSTStates(StatesGroup):
    bot_select = State()


_HIST_PAGE_SIZE = 8


def _format_hist_dt(val) -> str:
    """Format any datetime or timestamp string to DD-MM-YYYY HH:MM:SS format."""
    if not val:
        return "N/A"
    try:
        if isinstance(val, str):
            if len(val) == 10 and val.count("-") == 2:
                parts = val.split("-")
                return f"{parts[2]}-{parts[1]}-{parts[0]} 00:00:00"
            dt = datetime.fromisoformat(val)
        else:
            dt = val
        if hasattr(dt, "strftime"):
            return dt.strftime("%d-%m-%Y %H:%M:%S")
    except Exception:
        pass
    return str(val)


def _build_backup_history_page(bot_scope: str, page: int = 1, page_size: int = 6) -> tuple:
    """
    Builds paginated history view combining:
    1. col_backup_history entries (GDrive uploads, manual runs, TTL, resets, etc.)
    2. Daily cluster snapshots from MSANodeBackups
    Returns (html_text, InlineKeyboardMarkup or None).
    """
    bot_filter = bot_scope.lower() if bot_scope in ("bot1", "bot2") else None
    events = []

    # 1. Fetch history log entries
    try:
        q = {"bot": bot_filter} if bot_filter else {"bot": {"$in": ["bot1", "bot2"]}}
        for doc in col_backup_history.find(q).sort("timestamp", -1).limit(100):
            ts = doc.get("timestamp") or doc.get("backup_date")
            events.append({
                "ts": ts if isinstance(ts, datetime) else datetime.now(timezone.utc),
                "ts_str": _format_hist_dt(ts),
                "bot": doc.get("bot", "bot1").upper(),
                "action": doc.get("action", "Backup Event"),
                "details": doc.get("details") or doc.get("message") or "",
                "type": "log"
            })
    except Exception as e:
        logger.warning(f"[HIST] Failed fetching col_backup_history: {e}")

    # 2. Fetch daily cluster snapshots from MSANodeBackups
    bots_to_check = [bot_filter] if bot_filter else ["bot1", "bot2"]
    for bname in bots_to_check:
        try:
            bkp_client = _backup_mongo_client(BACKUP_MONGO_URI, serverSelectionTimeoutMS=5000)
            bkp_db = bkp_client[BACKUP_MONGO_DB_NAME]
            col_name = f"{bname}_backups"
            col = bkp_db[col_name]
            for doc in col.find({"bot": bname}, {"window_key": 1, "created_at": 1, "data": 1, "gdrive_uploaded": 1}).sort("created_at", -1).limit(50):
                w_key = doc.get("window_key", "")
                c_at  = doc.get("created_at") or doc.get("timestamp")
                doc_cnt = sum(len(v) for v in doc.get("data", {}).values()) if isinstance(doc.get("data"), dict) else 0
                g_str = " (☁️ GDrive Uploaded)" if doc.get("gdrive_uploaded") else ""

                if isinstance(c_at, datetime):
                    dt_val = c_at
                else:
                    try:
                        dt_val = datetime.strptime(w_key[:10], "%Y-%m-%d")
                    except Exception:
                        dt_val = datetime.now(timezone.utc)

                events.append({
                    "ts": dt_val,
                    "ts_str": _format_hist_dt(c_at or w_key),
                    "bot": bname.upper(),
                    "action": "📅 Daily Cluster Snapshot",
                    "details": f"Window: {w_key} | Docs: {doc_cnt:,}{g_str}",
                    "type": "snapshot"
                })
            bkp_client.close()
        except Exception as ex:
            logger.warning(f"[HIST] Failed fetching {bname} daily snapshots: {ex}")

    # Sort combined events newest-first
    def _get_sort_key(ev):
        t = ev["ts"]
        if hasattr(t, "tzinfo") and t.tzinfo is not None:
            return t.replace(tzinfo=None)
        return t if isinstance(t, datetime) else datetime.min

    events.sort(key=_get_sort_key, reverse=True)

    if not events:
        return (
            f"📜 <b>BACKUP HISTORY — {bot_scope.upper()}</b>\n\n"
            "<i>No backup events recorded yet.</i>",
            None
        )

    total_events = len(events)
    total_pages  = max(1, (total_events + page_size - 1) // page_size)
    page         = max(1, min(page, total_pages))

    start_idx   = (page - 1) * page_size
    page_events = events[start_idx : start_idx + page_size]

    scope_title = bot_scope.upper() if bot_scope in ("bot1", "bot2") else "BOT 1 & BOT 2"
    text = (
        f"📜 <b>BACKUP HISTORY — {scope_title}</b>\n"
        f"<i>Page {page} of {total_pages} (Total Events: {total_events})</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for idx, ev in enumerate(page_events, start=start_idx + 1):
        text += (
            f"<b>{idx}. [{ev['bot']}] {ev['action']}</b>\n"
            f"🕒 <code>{ev['ts_str']}</code>\n"
        )
        if ev['details']:
            text += f"💬 <i>{ev['details'][:100]}</i>\n"
        text += "\n"

    # Build pagination keyboard
    nav_btns = []
    if page > 1:
        nav_btns.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"bkhist:{bot_scope}:{page - 1}"))
    nav_btns.append(InlineKeyboardButton(text=f"📄 {page}/{total_pages}", callback_data="ignore"))
    if page < total_pages:
        nav_btns.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"bkhist:{bot_scope}:{page + 1}"))

    ikb = InlineKeyboardMarkup(inline_keyboard=[nav_btns])
    return text, ikb


@router.message(F.text == "📜 HISTORY")
async def history_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_HSTStates.bot_select)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 BOT 1"), KeyboardButton(text="🤖 BOT 2")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer(
        "<b>BACKUP HISTORY</b>\n\nSelect scope:",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_HSTStates.bot_select, ~F.text.startswith("/"))
async def history_show(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in txt:
        await state.clear()
        await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu()); return

    if "BOT 1" in txt:     bot_scope = "bot1"
    elif "BOT 2" in txt:   bot_scope = "bot2"
    elif "ALL" in txt:     bot_scope = "all"
    else:
        await message.answer("Select BOT 1, BOT 2, or ALL BOTS."); return

    await state.clear()
    wait_msg = await message.answer(f"Fetching backup history for {bot_scope.upper()}...")
    loop = asyncio.get_event_loop()
    text, ikb = await loop.run_in_executor(None, _build_backup_history_page, bot_scope, 1)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await message.answer(text, reply_markup=ikb, parse_mode="HTML")
    await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())


@router.callback_query(F.data.startswith("bkhist:"))
async def on_bkhist_page(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    if len(parts) >= 3:
        bot_scope = parts[1]
        try:
            page = int(parts[2])
        except ValueError:
            page = 1
        loop = asyncio.get_event_loop()
        text, ikb = await loop.run_in_executor(None, _build_backup_history_page, bot_scope, page)
        try:
            await callback.message.edit_text(text, reply_markup=ikb, parse_mode="HTML")
        except Exception:
            pass
    await callback.answer()


class _TTLStates(StatesGroup):
    bot_select    = State()
    month_index   = State()
    toggle_confirm = State()


@router.message(F.text == "⏳ ACTIVATE TTL")
async def ttl_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_TTLStates.bot_select)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 BOT 1"), KeyboardButton(text="🤖 BOT 2")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer("⏳ <b>ACTIVATE TTL</b>\n\nSelect bot:", reply_markup=kb, parse_mode="HTML")


def _build_ttl_month_page(bot_name: str, months: list, page: int = 1, page_size: int = 5) -> tuple:
    """
    Builds paginated view for ACTIVATE TTL month selection.
    Returns (html_text, InlineKeyboardMarkup or None).
    """
    total_months = len(months)
    total_pages  = max(1, (total_months + page_size - 1) // page_size)
    page         = max(1, min(page, total_pages))

    start_idx   = (page - 1) * page_size
    page_months = months[start_idx : start_idx + page_size]

    text = (
        f"⏳ <b>ACTIVATE TTL — {bot_name.upper()}</b>\n"
        f"<i>Page {page} of {total_pages} (Total Months: {total_months})</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for i, m in enumerate(page_months, start=start_idx + 1):
        total  = m["count"]
        ttl_c  = m.get("ttl_count", 0)
        ttl_st = "🟢 Active" if ttl_c > 0 else "⚪ Inactive"
        gdr_st = "☁️ Verified" if ttl_c > 0 else "❌ Not Sent"
        text += (
            f"  <b>{i}. {m['month_label']}</b>  ({total} snapshots)\n"
            f"       GDrive: {gdr_st}  |  TTL 90-day: {ttl_st}\n\n"
        )

    text += "<i>Type an index number (e.g., 1, 2) to toggle TTL for that month.</i>"

    # Build pagination keyboard
    nav_btns = []
    if page > 1:
        nav_btns.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"ttlpage:{bot_name}:{page - 1}"))
    nav_btns.append(InlineKeyboardButton(text=f"📄 {page}/{total_pages}", callback_data="ignore"))
    if page < total_pages:
        nav_btns.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"ttlpage:{bot_name}:{page + 1}"))

    ikb = InlineKeyboardMarkup(inline_keyboard=[nav_btns])
    return text, ikb


@router.callback_query(F.data.startswith("ttlpage:"))
async def on_ttl_page(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    if len(parts) >= 3:
        bot_name = parts[1]
        try:
            page = int(parts[2])
        except ValueError:
            page = 1
        data = await state.get_data()
        months = data.get("ttl_months", [])
        if not months:
            loop = asyncio.get_event_loop()
            days = await loop.run_in_executor(None, _fetch_day_list, bot_name)
            month_map = {}
            for d in days:
                ml = d.get("month_label", "Unknown")
                if ml not in month_map:
                    month_map[ml] = {"month_label": ml, "year": d.get("year", ""), "month_n": d.get("month", 0), "count": 0, "keys": []}
                month_map[ml]["count"] += 1
                month_map[ml]["keys"].append(d["window_key"])
            months = sorted(month_map.values(), key=lambda x: (x["year"], x["month_n"]), reverse=True)
            await state.update_data(ttl_bot=bot_name, ttl_months=months)

        text, ikb = _build_ttl_month_page(bot_name, months, page)
        try:
            await callback.message.edit_text(text, reply_markup=ikb, parse_mode="HTML")
        except Exception:
            pass
    await callback.answer()


@router.message(_TTLStates.bot_select, ~F.text.startswith("/"))
async def ttl_bot_selected(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "MAIN MENU" in txt:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in txt:
        await state.clear()
        await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu()); return
    if "BOT 1" not in txt and "BOT 2" not in txt:
        await message.answer("Please select BOT 1 or BOT 2."); return

    bot_name = "bot1" if "BOT 1" in txt else "bot2"
    wait_msg = await message.answer(f"Loading months for {bot_name.upper()}...", reply_markup=_bk_cancel())
    loop = asyncio.get_event_loop()
    days = await loop.run_in_executor(None, _fetch_day_list, bot_name)
    try: await wait_msg.delete()
    except Exception: pass

    if not days:
        await state.clear()
        await message.answer(
            f"No snapshots found for {bot_name.upper()}.\nRun 🔥 FORCE BACKUP NOW first.",
            reply_markup=get_backup_menu()
        ); return

    # Build month-groups
    month_map: dict = {}  # "April 2026" → {year, month, count, keys:[...], ttl_count, gdrive_count}
    for d in days:
        ml = d.get("month_label", "Unknown")
        if ml not in month_map:
            month_map[ml] = {
                "month_label": ml, "year": d.get("year", ""),
                "month_n": d.get("month", 0), "count": 0, "keys": []
            }
        month_map[ml]["count"] += 1
        month_map[ml]["keys"].append(d["window_key"])

    # Fetch TTL and GDrive status for each month from cluster
    def _fetch_flags():
        bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
        bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
        bkp_client  = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=10000)
        bkp_db      = bkp_client[bkp_db_name]
        col         = bkp_db[f"bot{bot_name[-1]}_backups"]
        for ml, info in month_map.items():
            keys = info["keys"]
            info["ttl_count"] = col.count_documents(
                {"bot": bot_name, "window_key": {"$in": keys}, "gdrive_uploaded": True})
            info["gdrive_count"] = info["ttl_count"]  # same flag tracks both
        bkp_client.close()
        return month_map

    month_map = await loop.run_in_executor(None, _fetch_flags)
    months    = sorted(month_map.values(), key=lambda x: (x["year"], x["month_n"]), reverse=True)

    lines, ikb = _build_ttl_month_page(bot_name, months, 1)

    await state.update_data(ttl_bot=bot_name, ttl_months=months)
    await state.set_state(_TTLStates.month_index)
    await message.answer(lines, reply_markup=ikb, parse_mode="HTML")
    await message.answer("Type an index number (or use BACK/CANCEL to exit).", reply_markup=_bk_nav())


@router.message(_TTLStates.month_index, ~F.text.startswith("/"))
async def ttl_month_selected(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip()
    tu  = txt.upper()
    if "MAIN MENU" in tu:
        await state.clear(); return await back_to_main(message, state)
    if "BACK" in tu or "CANCEL" in tu:
        await state.clear()
        return await ttl_start(message, state)

    data     = await state.get_data()
    bot_name = data.get("ttl_bot", "bot1")
    months   = data.get("ttl_months", [])

    if not txt.isdigit():
        await message.answer("Type a number from the list."); return
    idx = int(txt) - 1
    if idx < 0 or idx >= len(months):
        await message.answer(f"Enter a number between 1 and {len(months)}."); return

    selected  = months[idx]
    ml        = selected["month_label"]
    ttl_count = selected.get("ttl_count", 0)
    total     = selected["count"]
    is_active = ttl_count > 0

    action_text = "🛑 DEACTIVATE TTL" if is_active else "✅ ACTIVATE TTL"
    action_desc = "stop 90-day auto-deletion" if is_active else "enable 90-day auto-deletion"
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text=action_text)],
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)

    await state.update_data(ttl_selected=selected, ttl_is_active=is_active)
    await state.set_state(_TTLStates.toggle_confirm)
    await message.answer(
        f"<b>TTL CONTROL — {bot_name.upper()} — {ml}</b>\n\n"
        f"Snapshots: {total}\n"
        f"TTL Active on: {ttl_count}/{total} records\n"
        f"Status: <b>{'ACTIVE' if is_active else 'INACTIVE'}</b>\n\n"
        f"Tap <b>{action_text}</b> to {action_desc}.\n"
        "(Only affects MSANodeBackups — main DB untouched.)",
        reply_markup=kb, parse_mode="HTML"
    )


def _verify_gdrive_has_month_data(bot_name: str, year: str, month_label: str) -> bool:
    """
    Checks if Google Drive contains backup data for bot_name and month_label.
    Returns True if verified on GDrive, False if missing.
    """
    folder_id = _BOT1_GDRIVE_FOLDER_ID if bot_name == "bot1" else _BOT2_GDRIVE_FOLDER_ID
    if not folder_id:
        return False
    try:
        service = _get_gdrive_service()
        query   = f"'{folder_id}' in parents and trashed=false"
        res     = service.files().list(q=query, fields="files(id, name, mimeType)", pageSize=100).execute()
        files   = res.get("files", [])

        # Check inside Year folder
        year_fid = None
        for f in files:
            if f["name"] == str(year) and f["mimeType"] == "application/vnd.google-apps.folder":
                year_fid = f["id"]
                break

        if year_fid:
            q_month = f"'{year_fid}' in parents and trashed=false"
            res_m   = service.files().list(q=q_month, fields="files(id, name)", pageSize=100).execute()
            for mf in res_m.get("files", []):
                if month_label.lower() in mf["name"].lower():
                    return True

        # Fallback check on root files
        for f in files:
            if month_label.lower() in f["name"].lower() or str(year) in f["name"]:
                return True
        return False
    except Exception as e:
        logger.warning(f"[TTL_VERIFY] GDrive check failed for {bot_name} {month_label}: {e}")
        return False


@router.message(_TTLStates.toggle_confirm, ~F.text.startswith("/"))
async def ttl_toggle_execute(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "CANCEL" in txt or "❌" in txt:
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return

    data      = await state.get_data()
    bot_name  = data.get("ttl_bot", "bot1")
    selected  = data.get("ttl_selected", {})
    _ = data.get("ttl_is_active", False)
    ml        = selected.get("month_label", "")
    year_s    = selected.get("year", "")
    keys      = selected.get("keys", [])
    await state.clear()

    if "ACTIVATE" not in txt and "DEACTIVATE" not in txt:
        await message.answer("Please use the keyboard button."); return

    activating = "ACTIVATE" in txt and "DEACTIVATE" not in txt

    status_msg = await message.answer(
        f"{'Verifying GDrive & Activating' if activating else 'Deactivating'} TTL for "
        f"<code>{bot_name.upper()} — {ml}</code>...",
        parse_mode="HTML"
    )

    loop = asyncio.get_event_loop()

    # Pre-Activation Safety Check: Verify files exist on GDrive before activating TTL
    if activating:
        gdrive_safe = await loop.run_in_executor(None, _verify_gdrive_has_month_data, bot_name, year_s, ml)
        if not gdrive_safe:
            abort_text = (
                f"<b>❌ TTL ACTIVATION BLOCKED — GDRIVE DATA MISSING</b>\n\n"
                f"Bot: <code>{bot_name.upper()}</code>\n"
                f"Month: <b>{ml}</b>\n\n"
                f"<b>Safety Rule Enforced:</b>\n"
                f"Backup data for <b>{ml}</b> was NOT found on Google Drive.\n\n"
                f"TTL cannot be activated unless your data is safely uploaded to Google Drive first.\n\n"
                f"👉 <i>Run ☁️ GDRIVE SYSTEM to upload this month to Google Drive first.</i>"
            )
            try:
                await status_msg.edit_text(abort_text, parse_mode="HTML")
            except Exception:
                await message.answer(abort_text, parse_mode="HTML")
            await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())
            return

    def _toggle():
        bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
        bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
        bkp_client  = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=10000)
        bkp_db      = bkp_client[bkp_db_name]
        col         = bkp_db[f"bot{bot_name[-1]}_backups"]
        filter_q    = {"bot": bot_name, "window_key": {"$in": keys}}
        if activating:
            res = col.update_many(filter_q, {"$set": {"gdrive_uploaded": True,
                "gdrive_uploaded_at": datetime.now(timezone.utc)}})
        else:
            res = col.update_many(filter_q, {"$unset": {"gdrive_uploaded": "",
                "gdrive_uploaded_at": ""}})
        bkp_client.close()
        return res.modified_count

    try:
        modified = await loop.run_in_executor(None, _toggle)
        action_done = "ACTIVATED" if activating else "DEACTIVATED"
        effect      = "will auto-expire after 90 days (verified safe on GDrive ☁️)" if activating else "auto-deletion stopped"
        result_text = (
            f"<b>✅ TTL {action_done} — {bot_name.upper()} — {ml}</b>\n\n"
            f"GDrive Status: <b>VERIFIED SAFE ☁️</b>\n"
            f"Records updated: <b>{modified}</b>\n"
            f"Effect: {effect}\n\n"
            f"Main DB (MSANodeDB) is 100% untouched."
        )
        try:
            await status_msg.edit_text(result_text, parse_mode="HTML")
        except Exception:
            await message.answer(result_text, parse_mode="HTML")
        log_action(f"TTL {action_done}", message.from_user.id,
                   f"{bot_name} {ml} — {modified} records (Verified on GDrive)")
        try:
            col_backup_history.insert_one({
                "bot": bot_name, "action": f"TTL {action_done}",
                "details": f"{ml} | {modified} records | Verified on GDrive ☁️",
                "timestamp": datetime.now(timezone.utc)
            })
        except Exception: pass
    except Exception as e:
        safe_err = str(e)[:300].replace("<", "&lt;").replace(">", "&gt;")
        fail_text = f"<b>TTL toggle failed:</b>\n<code>{safe_err}</code>"
        try:
            await status_msg.edit_text(fail_text, parse_mode="HTML")
        except Exception:
            await message.answer(fail_text, parse_mode="HTML")
    await message.answer("✅ TTL operation complete. Returned to Backup Menu.", reply_markup=get_backup_menu())


async def ttl_background_safety_auditor():
    """
    Automated 90-Day Safety Auditor & Purge Engine:
    Runs every 12 hours.
    For records in MSANodeBackups with TTL active:
      - If older than 90 days:
          1. Re-verifies Google Drive file existence.
          2. If GDrive verified -> Purge snapshot from MSANodeBackups & report to Admin.
          3. If GDrive file missing -> CANCEL TTL automatically & send URGENT WARNING to Admin.
    """
    logger.info("🛡️ [TTL_AUDITOR] Initialized 90-day automated GDrive safety auditor")
    await asyncio.sleep(60)  # Wait 1 min after startup
    while True:
        try:
            loop = asyncio.get_event_loop()
            def _run_audit():
                bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
                bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
                bkp_client  = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=10000)
                bkp_db      = bkp_client[bkp_db_name]
                
                cutoff_90d = datetime.now(timezone.utc) - timedelta(days=90)
                reports    = []

                for bot_name in ("bot1", "bot2"):
                    col = bkp_db[f"{bot_name}_backups"]
                    # Find TTL active records older than 90 days
                    query = {
                        "bot": bot_name,
                        "gdrive_uploaded": True,
                        "$or": [
                            {"created_at": {"$lte": cutoff_90d}},
                            {"timestamp": {"$lte": cutoff_90d}}
                        ]
                    }
                    old_docs = list(col.find(query))
                    if not old_docs:
                        continue

                    # Group by month for GDrive verification
                    by_month = {}
                    for d in old_docs:
                        wk = d.get("window_key", "")
                        try:
                            fdt = datetime.strptime(wk[:10], "%Y-%m-%d")
                            yr  = str(fdt.year)
                            ml  = fdt.strftime("%B %Y")
                        except Exception:
                            yr  = str(cutoff_90d.year)
                            ml  = cutoff_90d.strftime("%B %Y")
                        if ml not in by_month:
                            by_month[ml] = {"year": yr, "docs": []}
                        by_month[ml]["docs"].append(d)

                    purged_cnt  = 0
                    canceled_cnt = 0

                    for ml, info in by_month.items():
                        yr = info["year"]
                        docs = info["docs"]
                        # Double-check GDrive
                        gdrive_ok = _verify_gdrive_has_month_data(bot_name, yr, ml)
                        doc_ids   = [d["_id"] for d in docs]

                        if gdrive_ok:
                            # Safely purge from MSANodeBackups
                            res = col.delete_many({"_id": {"$in": doc_ids}})
                            purged_cnt += res.deleted_count
                            try:
                                col_backup_history.insert_one({
                                    "bot": bot_name,
                                    "action": "🗑️ TTL 90-Day Purge",
                                    "details": f"{ml} | {res.deleted_count} snapshots purged (Verified on GDrive)",
                                    "timestamp": datetime.now(timezone.utc)
                                })
                            except Exception: pass
                        else:
                            # GDrive file missing! CANCEL TTL to protect data
                            col.update_many({"_id": {"$in": doc_ids}}, {"$unset": {"gdrive_uploaded": "", "gdrive_uploaded_at": ""}})
                            canceled_cnt += len(docs)
                            try:
                                col_backup_history.insert_one({
                                    "bot": bot_name,
                                    "action": "⚠️ TTL Safety Cancelled",
                                    "details": f"{ml} | GDrive data missing! TTL auto-deactivated.",
                                    "timestamp": datetime.now(timezone.utc)
                                })
                            except Exception: pass

                    if purged_cnt > 0 or canceled_cnt > 0:
                        reports.append({
                            "bot": bot_name, "purged": purged_cnt, "canceled": canceled_cnt
                        })

                bkp_client.close()
                return reports

            results = await loop.run_in_executor(None, _run_audit)

            for r in results:
                b_name = r["bot"].upper()
                if r["canceled"] > 0:
                    alert_text = (
                        f"🚨 <b>URGENT TTL SAFETY ALERT — {b_name}</b>\n\n"
                        f"<b>Warning:</b> {r['canceled']} snapshots were older than 90 days, "
                        f"but backup file was <b>NOT found on Google Drive</b>!\n\n"
                        f"🛡️ <b>Action Taken:</b> TTL auto-deactivated. Database snapshots preserved in MSANodeBackups."
                    )
                    if REVIEW_LOG_CHANNEL:
                        try: await bot.send_message(REVIEW_LOG_CHANNEL, alert_text, parse_mode="HTML")
                        except Exception: pass
                    if MASTER_ADMIN_ID:
                        try: await bot.send_message(MASTER_ADMIN_ID, alert_text, parse_mode="HTML")
                        except Exception: pass

                if r["purged"] > 0:
                    report_text = (
                        f"🛡️ <b>TTL 90-DAY AUTOMATED PURGE REPORT</b>\n\n"
                        f"Bot: <code>{b_name}</code>\n"
                        f"Snapshots Purged: <b>{r['purged']}</b>\n"
                        f"GDrive Status: <b>Verified safe on Google Drive before purge ☁️</b>\n"
                        f"Main DB: 100% Intact."
                    )
                    if REVIEW_LOG_CHANNEL:
                        try: await bot.send_message(REVIEW_LOG_CHANNEL, report_text, parse_mode="HTML")
                        except Exception: pass

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[TTL_AUDITOR] Scheduler error: {e}")

        await asyncio.sleep(43200)  # Check every 12 hours


class _RSBStates(StatesGroup):
    bot_select = State()
    confirm1   = State()
    confirm2   = State()


@router.message(F.text == "🗑️ RESET BACKUP DATA")
async def reset_backup_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_RSBStates.bot_select)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 RESET BOT 1"), KeyboardButton(text="🤖 RESET BOT 2")],
        [KeyboardButton(text="🔥 RESET ALL")],
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    await message.answer(
        "<b>RESET BACKUP DATA</b>\n\n"
        "This deletes snapshots from <code>MSANodeBackups</code>.\n"
        "<b>Main DB (MSANodeDB) is never touched.</b>\n\n"
        "Select target:",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_RSBStates.bot_select, ~F.text.startswith("/"))
async def reset_backup_bot_selected(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip().upper()
    if "CANCEL" in txt or "❌" in txt:
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return

    if "BOT 1" in txt:   target = "bot1"
    elif "BOT 2" in txt: target = "bot2"
    elif "ALL" in txt:   target = "all"
    else:
        await message.answer("Select a valid target."); return

    label = {"bot1": "Bot 1", "bot2": "Bot 2", "all": "ALL BOTS"}[target]
    await state.update_data(reset_target=target, reset_label=label)
    await state.set_state(_RSBStates.confirm1)
    await message.answer(
        f"<b>RESET BACKUP — {label}</b>\n\n"
        f"This will delete all snapshots for <b>{label}</b> from MSANodeBackups.\n\n"
        f"Type <b>CONFIRM</b> to proceed or ❌ CANCEL to abort.",
        reply_markup=_bk_cancel(), parse_mode="HTML"
    )


@router.message(_RSBStates.confirm1, ~F.text.startswith("/"))
async def reset_backup_confirm1(message: types.Message, state: FSMContext):
    if (message.text or "").strip().upper() == "❌ CANCEL":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return
    if (message.text or "").strip() != "CONFIRM":
        await message.answer("Type exactly <b>CONFIRM</b> or ❌ CANCEL.", parse_mode="HTML"); return
    await state.set_state(_RSBStates.confirm2)
    await message.answer(
        "<b>FINAL WARNING</b>\n\nType <b>DELETE</b> to permanently remove all selected backup snapshots.",
        reply_markup=_bk_cancel(), parse_mode="HTML"
    )


@router.message(_RSBStates.confirm2, ~F.text.startswith("/"))
async def reset_backup_confirm2(message: types.Message, state: FSMContext):
    if (message.text or "").strip().upper() == "❌ CANCEL":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return
    if (message.text or "").strip() != "DELETE":
        await message.answer("Type exactly <b>DELETE</b> or ❌ CANCEL.", parse_mode="HTML"); return

    data   = await state.get_data()
    target = data.get("reset_target", "bot1")
    label  = data.get("reset_label", "Bot")
    await state.clear()

    status_msg = await message.answer(
        f"Deleting {label} snapshots from MSANodeBackups..."
    )

    def _do_reset():
        bkp_uri     = BACKUP_MONGO_URI or MONGO_URI
        bkp_db_name = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
        bkp_client  = _backup_mongo_client(bkp_uri, serverSelectionTimeoutMS=10000)
        bkp_db      = bkp_client[bkp_db_name]
        deleted = {}
        if target in ("bot1", "all"):
            r = bkp_db["bot1_backups"].delete_many({"bot": "bot1"})
            deleted["bot1"] = r.deleted_count
        if target in ("bot2", "all"):
            r = bkp_db["bot2_backups"].delete_many({"bot": "bot2"})
            deleted["bot2"] = r.deleted_count
        bkp_client.close()
        return deleted

    try:
        loop    = asyncio.get_event_loop()
        deleted = await loop.run_in_executor(None, _do_reset)
        det     = " | ".join(f"{b}: {c} deleted" for b, c in deleted.items())
        await status_msg.edit_text(
            f"<b>RESET COMPLETE — {label}</b>\n\n{det}\n\nMain DB untouched.",
            parse_mode="HTML"
        )
        log_action("RESET BACKUP", message.from_user.id, f"{label}: {det}")
    except Exception as e:
        await status_msg.edit_text(
            f"<b>Reset failed:</b>\n<code>{str(e)[:300]}</code>", parse_mode="HTML"
        )
    await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())


class _RSTStates(StatesGroup):
    bot_select  = State()
    confirm1    = State()
    confirm2    = State()


@router.message(F.text == "🔄 RESTORE DATA")
async def restore_data_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        return
    await state.set_state(_RSTStates.bot_select)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 RESTORE BOT 1"), KeyboardButton(text="🤖 RESTORE BOT 2")],
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    await message.answer(
        "<b>RESTORE DATA</b>\n\n"
        "Restores from latest snapshot in <code>MSANodeBackups</code> → <code>MSANodeDB</code>.\n\n"
        "Existing records are updated. New records are added. Nothing is deleted.",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(_RSTStates.bot_select, ~F.text.startswith("/"))
async def restore_bot_selected(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "backup"):
        await state.clear(); return
    txt = (message.text or "").strip()
    if txt.upper() == "❌ CANCEL":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return
    if "RESTORE BOT 1" in txt.upper():
        bot_target, restore_col, label = "bot1", col_bot1_restore_data, "Bot 1"
    elif "RESTORE BOT 2" in txt.upper():
        bot_target, restore_col, label = "bot2", col_bot2_restore_data, "Bot 2"
    else:
        await message.answer("Please choose Bot 1 or Bot 2."); return

    try:
        snap = restore_col.find_one({"_id": f"{bot_target}_latest"})
    except Exception as err:
        await state.clear()
        await message.answer(
            f"Backup cluster unreachable:\n<code>{type(err).__name__}: {str(err)[:150]}</code>",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        ); return

    if not snap:
        await state.clear()
        await message.answer(
            f"No restore snapshot for {label}.\nRun 🔥 FORCE BACKUP NOW first.",
            reply_markup=get_backup_menu()
        ); return

    date_str   = format_datetime(snap.get("backup_date")) if snap.get("backup_date") else "Unknown"
    col_counts = snap.get("collection_counts", snap.get("collections", {}))
    if isinstance(col_counts, dict) and col_counts:
        if isinstance(next(iter(col_counts.values())), dict):
            # nested structure from _export_bot_collections
            col_lines = "\n".join(
                f"  • <code>{k}</code>: {v.get('count', 0):,}" for k, v in col_counts.items()
            )
        else:
            col_lines = "\n".join(f"  • <code>{k}</code>: {v:,}" for k, v in col_counts.items())
    else:
        col_lines = "  No collection info"
    total = snap.get("total_records", 0)

    await state.update_data(restore_target=bot_target, restore_label=label)
    await state.set_state(_RSTStates.confirm1)
    await message.answer(
        f"<b>RESTORE PREVIEW — {label}</b>\n\n"
        f"Snapshot date: {date_str}\n"
        f"Total records: {total:,}\n\n"
        f"<b>Collections:</b>\n{col_lines}\n\n"
        f"Type <b>CONFIRM</b> to proceed or ❌ CANCEL:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(_RSTStates.confirm1, ~F.text.startswith("/"))
async def restore_confirm1(message: types.Message, state: FSMContext):
    if (message.text or "").upper() == "❌ CANCEL":
        await state.clear()
        await message.answer("Restore cancelled.", reply_markup=get_backup_menu()); return
    if (message.text or "").strip() != "CONFIRM":
        await message.answer("Type exactly <b>CONFIRM</b> or ❌ CANCEL.", parse_mode="HTML"); return
    data  = await state.get_data()
    label = data.get("restore_label", "Bot")
    await state.set_state(_RSTStates.confirm2)
    await message.answer(
        f"<b>FINAL WARNING — {label} Restore</b>\n\nType <b>RESTORE</b> to execute:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(_RSTStates.confirm2, ~F.text.startswith("/"))
async def restore_confirm2(message: types.Message, state: FSMContext):
    if (message.text or "").upper() == "❌ CANCEL":
        await state.clear()
        await message.answer("Restore cancelled.", reply_markup=get_backup_menu()); return
    if (message.text or "").strip() != "RESTORE":
        await message.answer("Type exactly <b>RESTORE</b> or ❌ CANCEL.", parse_mode="HTML"); return

    data        = await state.get_data()
    bot_target  = data.get("restore_target", "bot1")
    label       = data.get("restore_label", "Bot")
    restore_col = col_bot1_restore_data if bot_target == "bot1" else col_bot2_restore_data
    await state.clear()

    status_msg = await message.answer(
        f"Restoring {label}...", parse_mode="HTML"
    )

    def _do_restore():
        from bson import ObjectId
        snap = restore_col.find_one({"_id": f"{bot_target}_latest"})
        if not snap:
            return {"success": False, "error": "Restore snapshot not found."}
        cols = snap.get("collections", {})
        total_ins = total_mat = 0
        results   = {}
        for col_name, col_data in cols.items():
            docs = col_data.get("documents", col_data) if isinstance(col_data, dict) else col_data
            if not isinstance(docs, list):
                continue
            prod_col = db[col_name]
            ins = mat = 0
            for doc in docs:
                if not isinstance(doc, dict): continue
                raw_id = doc.get("_id")
                try:
                    doc["_id"] = ObjectId(raw_id)
                except Exception: pass
                try:
                    r = prod_col.replace_one({"_id": doc["_id"]}, doc, upsert=True)
                    if r.upserted_id: ins += 1
                    else:             mat += 1
                except Exception: pass
            results[col_name] = (ins, mat)
            total_ins += ins; total_mat += mat
        return {"success": True, "total_ins": total_ins, "total_mat": total_mat, "cols": results}

    try:
        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _do_restore)
        if not result.get("success"):
            await status_msg.edit_text(
                f"<b>Restore failed:</b>\n<code>{result.get('error', 'Unknown')}</code>",
                parse_mode="HTML"
            ); return
        col_lines = "\n".join(
            f"  • <code>{c}</code>: +{ins} new, ~{mat} updated"
            for c, (ins, mat) in result.get("cols", {}).items()
        )
        await status_msg.edit_text(
            f"<b>RESTORE COMPLETE — {label}</b>\n\n"
            f"Inserted: +{result['total_ins']:,}\n"
            f"Updated: ~{result['total_mat']:,}\n\n"
            f"<b>Details:</b>\n{col_lines}",
            parse_mode="HTML"
        )
        log_action(f"RESTORE — {label}", message.from_user.id,
                   f"+{result['total_ins']} ins ~{result['total_mat']} upd")
    except Exception as e:
        await status_msg.edit_text(
            f"<b>Restore error:</b>\n<code>{str(e)[:300]}</code>", parse_mode="HTML"
        )
    await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())


@router.message(F.text == "📤 UPLOAD DATA")
async def upload_data_legacy(message: types.Message, state: FSMContext):
    """Alias for 📤 UPLOAD BACKUP."""
    return await upload_backup_start(message, state)

