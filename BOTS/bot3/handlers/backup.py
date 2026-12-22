"""Bot 3 module: `bot3.handlers.backup`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from bson.objectid import ObjectId
from datetime import datetime, timezone
import asyncio
import io
import json
import re
import zipfile

from bot3.config import BACKUP_MONGO_DB_NAME, BACKUP_MONGO_URI, DISABLE_GDRIVE_IN_TEST, MONGO_DB_NAME, MONGO_URI, bot, logger, now_local
from bot3.database import _bkp_db_b3, col_admins, col_banned_users, col_bot3_backups, col_bot3_bk_history, col_bot3_link_registry, col_bot3_restore_data, col_ig_content, col_logs, col_pdfs, col_settings, col_user_activity, db
from bot3.services.backup_engine import _BOT3_GDRIVE_FOLDER_ID, _backup_mongo_client, _unpack_snapshot, _export_bot_collections, _gdrive_file_exists, _gdrive_get_or_create_folder, _gdrive_get_week_label, _gdrive_upload_bytes, _get_gdrive_service, force_backup_to_cluster
from bot3.services.core_services import BackupStates, Bot3BackupStates, check_authorization, format_datetime_12h, get_backup_menu, log_user_action

router = Router(name="bot3_backup")

async def _b3_send_paged(message, text, reply_markup=None, parse_mode="HTML"):
    """Auto-split and send messages that exceed Telegram's 4096 char limit."""
    MAX = 4000
    if len(text) <= MAX:
        await message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)
        return
    parts = []
    while text:
        if len(text) <= MAX:
            parts.append(text); break
        cut = text.rfind('\n', 0, MAX)
        if cut == -1: cut = MAX
        parts.append(text[:cut])
        text = text[cut:].lstrip('\n')
    for i, part in enumerate(parts):
        kb = reply_markup if i == len(parts) - 1 else None
        await message.answer(part, parse_mode=parse_mode, reply_markup=kb)


def _b3_group_backups(records, current_date):
    """
    Groups daily backup documents into UI chunks:
      - Past months  → one chunk per month (Full Month)
      - Current month → one chunk per 7-day week (Week 1..5)
    Returns list of (key, label, docs_list, is_full_month)  newest-first.
    """
    import calendar as _cal
    groups = {}
    for r in records:
        dt = r.get("backup_date")
        if not dt:
            continue
        is_past = (dt.year < current_date.year or
                   (dt.year == current_date.year and dt.month < current_date.month))
        if is_past:
            k   = f"{dt.year}_{dt.month:02d}_FULL"
            lbl = f"{dt.year} {dt.strftime('%B')} (Full Month)"
        else:
            w   = min((dt.day - 1) // 7 + 1, 5)
            k   = f"{dt.year}_{dt.month:02d}_W{w}"
            s_d = (w - 1) * 7 + 1
            e_d = _cal.monthrange(dt.year, dt.month)[1] if w == 5 else w * 7
            lbl = f"{dt.year} {dt.strftime('%B')} (Week {w}: {s_d}–{e_d})"
        if k not in groups:
            groups[k] = {"label": lbl, "docs": [], "is_full": is_past}
        groups[k]["docs"].append(r)
    sorted_keys = sorted(groups.keys(), reverse=True)
    return [(k, groups[k]["label"], groups[k]["docs"], groups[k]["is_full"])
            for k in sorted_keys]


@router.message(F.text == "🔥 FORCE BACKUP NOW", StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_force_backup_now(message: types.Message, state: FSMContext):
    """Trigger an immediate Bot 3 snapshot into MSANodeBackups cluster."""
    if not await check_authorization(message, "Force Backup", "can_backup"):
        return
    await state.set_state(BackupStates.viewing_backup_menu)
    status_msg = await message.answer("⏳ <b>Running immediate Bot 3 backup...</b>", parse_mode="HTML")
    try:
        loop = asyncio.get_event_loop()
        res = await loop.run_in_executor(
            None,
            lambda: force_backup_to_cluster(
                "bot3",
                MONGO_URI,
                MONGO_DB_NAME,
                backup_mongo_uri=BACKUP_MONGO_URI or MONGO_URI,
                backup_db_name=BACKUP_MONGO_DB_NAME or "MSANodeBackups",
            ),
        )
        ok = res.get("status") == "ok"
        docs = res.get("docs", 0)

        # Also update quick-restore snapshot (`bot3_latest`) for 1-click 🔄 RESTORE DATA
        def _write_restore_snapshot():
            c = _backup_mongo_client(MONGO_URI, serverSelectionTimeoutMS=10000)
            try:
                prod_db = c[MONGO_DB_NAME]
                cols = _export_bot_collections(prod_db, "bot3")
                total_recs = sum(v.get("count", 0) for v in cols.values())
                col_bot3_restore_data.replace_one(
                    {"_id": "bot3_latest"},
                    {
                        "_id": "bot3_latest",
                        "backup_date": datetime.now(timezone.utc),
                        "total_records": total_recs,
                        "collections": cols,
                    },
                    upsert=True,
                )
            finally:
                c.close()

        try:
            await loop.run_in_executor(None, _write_restore_snapshot)
        except Exception as _rs_err:
            logger.warning(f"[BOT3 BACKUP] Restore snapshot write failed: {_rs_err}")

        try:
            col_bot3_bk_history.insert_one({
                "bot": "bot3",
                "action": "force_backup",
                "status": "ok" if ok else "error",
                "docs": docs,
                "by_user_id": message.from_user.id,
                "timestamp": now_local(),
            })
        except Exception:
            pass
        log_user_action(message.from_user, "Force Backup", f"status={res.get('status')} docs={docs}")
        if ok:
            await status_msg.edit_text(
                f"✅ <b>BOT 3 FORCE BACKUP COMPLETE</b>\n\n"
                f"📦 Records backed up: <code>{docs:,}</code>\n"
                f"🗄️ Stored in: <code>{BACKUP_MONGO_DB_NAME or 'MSANodeBackups'}</code>\n"
                f"🔄 Quick-restore point: <code>bot3_latest</code> updated\n"
                f"🕐 Time: <code>{now_local().strftime('%b %d, %Y %I:%M:%S %p')}</code>",
                parse_mode="HTML",
            )
        else:
            await status_msg.edit_text(
                f"❌ <b>Bot 3 Backup Failed</b>\n<code>{res.get('error', 'Unknown error')[:200]}</code>",
                parse_mode="HTML",
            )
    except Exception as e:
        await status_msg.edit_text(f"❌ <b>Backup Error:</b> <code>{str(e)[:200]}</code>", parse_mode="HTML")


@router.message(F.text == "🔄 RESTORE DATA", StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_restore_data_start(message: types.Message, state: FSMContext):
    """Preview latest Bot 3 restore snapshot from MSANodeBackups and ask for 2-step confirmation."""
    if not await check_authorization(message, "Restore Data", "can_backup"):
        return
    try:
        snap = col_bot3_restore_data.find_one({"_id": "bot3_latest"})
    except Exception as err:
        await message.answer(
            f"❌ Backup cluster unreachable:\n<code>{type(err).__name__}: {str(err)[:150]}</code>",
            reply_markup=get_backup_menu(),
            parse_mode="HTML",
        )
        return

    if not snap:
        await message.answer(
            "⚠️ No restore snapshot found for Bot 3 yet.\nTap <b>🔥 FORCE BACKUP NOW</b> first.",
            reply_markup=get_backup_menu(),
            parse_mode="HTML",
        )
        return

    date_str = format_datetime_12h(snap.get("backup_date")) if snap.get("backup_date") else "Unknown"
    cols = snap.get("collections", {})
    col_lines = "\n".join(
        f"  • <code>{k}</code>: {(v.get('count', 0) if isinstance(v, dict) else len(v)):,}"
        for k, v in cols.items()
    ) if isinstance(cols, dict) and cols else "  No collection info"
    total = snap.get("total_records", 0)

    await state.set_state(Bot3BackupStates.restore_confirm1)
    await message.answer(
        f"🔄 <b>RESTORE PREVIEW — Bot 3</b>\n\n"
        f"📅 Snapshot date: <code>{date_str}</code>\n"
        f"📦 Total records: <code>{total:,}</code>\n\n"
        f"<b>Collections:</b>\n{col_lines}\n\n"
        f"<i>Safe merge: missing records are restored and existing ones updated — nothing extra is deleted.</i>\n\n"
        f"Type <b>CONFIRM</b> to proceed or tap ❌ CANCEL:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="HTML",
    )


@router.message(Bot3BackupStates.restore_confirm1, ~F.text.startswith("/"))
async def bot3_restore_confirm1(message: types.Message, state: FSMContext):
    txt = (message.text or "").strip()
    if txt.upper() == "❌ CANCEL":
        await state.set_state(BackupStates.viewing_backup_menu)
        await message.answer("Restore cancelled.", reply_markup=get_backup_menu())
        return
    if txt != "CONFIRM":
        await message.answer("Type exactly <b>CONFIRM</b> or tap ❌ CANCEL.", parse_mode="HTML")
        return
    await state.set_state(Bot3BackupStates.restore_confirm2)
    await message.answer(
        "⚠️ <b>FINAL WARNING — Bot 3 Restore</b>\n\nType <b>RESTORE</b> to execute:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="HTML",
    )


@router.message(Bot3BackupStates.restore_confirm2, ~F.text.startswith("/"))
async def bot3_restore_confirm2(message: types.Message, state: FSMContext):
    txt = (message.text or "").strip()
    if txt.upper() == "❌ CANCEL":
        await state.set_state(BackupStates.viewing_backup_menu)
        await message.answer("Restore cancelled.", reply_markup=get_backup_menu())
        return
    if txt != "RESTORE":
        await message.answer("Type exactly <b>RESTORE</b> or tap ❌ CANCEL.", parse_mode="HTML")
        return

    await state.set_state(BackupStates.viewing_backup_menu)
    status_msg = await message.answer("⏳ <b>Restoring Bot 3 data...</b>", parse_mode="HTML")

    def _do_restore():
        snap = col_bot3_restore_data.find_one({"_id": "bot3_latest"})
        if not snap:
            return {"success": False, "error": "Restore snapshot not found."}
        cols = snap.get("collections", {})
        total_ins = total_mat = 0
        results = {}
        for col_name, col_data in cols.items():
            docs = col_data.get("documents", col_data) if isinstance(col_data, dict) else col_data
            if not isinstance(docs, list):
                continue
            prod_col = db[col_name]
            ins = mat = 0
            for doc in docs:
                if not isinstance(doc, dict):
                    continue
                d = dict(doc)
                raw_id = d.get("_id")
                try:
                    d["_id"] = ObjectId(raw_id)
                except Exception:
                    pass
                try:
                    r = prod_col.replace_one({"_id": d["_id"]}, d, upsert=True)
                    if r.upserted_id:
                        ins += 1
                    else:
                        mat += 1
                except Exception:
                    pass
            results[col_name] = (ins, mat)
            total_ins += ins
            total_mat += mat
        return {"success": True, "total_ins": total_ins, "total_mat": total_mat, "cols": results}

    try:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _do_restore)
        if not result.get("success"):
            await status_msg.edit_text(
                f"❌ <b>Restore Failed:</b> <code>{result.get('error', 'Unknown')}</code>",
                parse_mode="HTML",
            )
        else:
            col_lines = "\n".join(
                f"  • <code>{c}</code>: +{ins} new, ~{mat} updated"
                for c, (ins, mat) in result.get("cols", {}).items()
            )
            await status_msg.edit_text(
                f"✅ <b>RESTORE COMPLETE — Bot 3</b>\n\n"
                f"Inserted: <code>+{result['total_ins']:,}</code>\n"
                f"Updated: <code>~{result['total_mat']:,}</code>\n\n"
                f"<b>Details:</b>\n{col_lines}",
                parse_mode="HTML",
            )
            try:
                col_bot3_bk_history.insert_one({
                    "bot": "bot3",
                    "action": "restore_data",
                    "status": "ok",
                    "inserted": result["total_ins"],
                    "updated": result["total_mat"],
                    "by_user_id": message.from_user.id,
                    "timestamp": now_local(),
                })
            except Exception:
                pass
            log_user_action(message.from_user, "Restore Data", f"+{result['total_ins']} ins ~{result['total_mat']} upd")
    except Exception as e:
        await status_msg.edit_text(f"❌ <b>Restore Error:</b> <code>{str(e)[:200]}</code>", parse_mode="HTML")
    await message.answer("Returned to Backup Menu.", reply_markup=get_backup_menu())


@router.message(F.text == "🔄 REORGANISE GDRIVE", StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_reorganise_gdrive(message: types.Message, state: FSMContext):
    """Move any loose root .zip files in BOT 3 BACKUPS GDrive folder into Year / Month / Week subfolders."""
    if not await check_authorization(message, "Reorganise GDrive", "can_backup"):
        return
    if DISABLE_GDRIVE_IN_TEST:
        await message.answer(
            "🧪 <b>Google Drive Disabled in Test Mode</b>\n\n"
            "<code>DISABLE_GDRIVE_IN_TEST=true</code> is active so test runs never touch your production Google Drive folders.",
            reply_markup=get_backup_menu(),
            parse_mode="HTML",
        )
        return
    if not _BOT3_GDRIVE_FOLDER_ID:
        await message.answer(
            "⚠️ <code>BOT3_GDRIVE_FOLDER_ID</code> is not configured in env.",
            reply_markup=get_backup_menu(),
            parse_mode="HTML",
        )
        return

    status_msg = await message.answer("🔄 <b>Scanning BOT 3 BACKUPS on Google Drive...</b>", parse_mode="HTML")

    def _run_reorg():
        service = _get_gdrive_service()
        query = (
            f"'{_BOT3_GDRIVE_FOLDER_ID}' in parents and "
            "mimeType!='application/vnd.google-apps.folder' and trashed=false"
        )
        files = service.files().list(q=query, fields="files(id, name)", pageSize=200, spaces="drive").execute().get("files", [])
        moved = skipped = failed = 0
        for f in files:
            fname = f.get("name", "")
            fid = f.get("id", "")
            m = re.search(r"(\d{4})-(\d{2})-(\d{2})", fname) or re.search(r"(\d{4})(\d{2})(\d{2})", fname)
            if not m:
                skipped += 1
                continue
            try:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                yr_id = _gdrive_get_or_create_folder(service, str(dt.year), _BOT3_GDRIVE_FOLDER_ID)
                mo_id = _gdrive_get_or_create_folder(service, dt.strftime("%B %Y"), yr_id)
                wk_id = _gdrive_get_or_create_folder(service, _gdrive_get_week_label(dt), mo_id)
                service.files().update(fileId=fid, addParents=wk_id, removeParents=_BOT3_GDRIVE_FOLDER_ID, fields="id").execute()
                moved += 1
            except Exception:
                failed += 1
        return {"total": len(files), "moved": moved, "skipped": skipped, "failed": failed}

    try:
        loop = asyncio.get_event_loop()
        r = await loop.run_in_executor(None, _run_reorg)
        log_user_action(message.from_user, "Reorganise GDrive", f"moved={r['moved']} skipped={r['skipped']} failed={r['failed']}")
        await status_msg.edit_text(
            f"✅ <b>GDRIVE REORGANISE COMPLETE — Bot 3</b>\n\n"
            f"📁 Root files scanned: <code>{r['total']}</code>\n"
            f"📦 Moved into Year/Month/Week: <code>{r['moved']}</code>\n"
            f"⏭️ Skipped: <code>{r['skipped']}</code>\n"
            f"❌ Failed: <code>{r['failed']}</code>",
            parse_mode="HTML",
        )
    except Exception as e:
        await status_msg.edit_text(f"❌ <b>GDrive Reorganise Error:</b> <code>{str(e)[:200]}</code>", parse_mode="HTML")


def _build_bot3_backup_guide_page(page: int = 1) -> tuple:
    total_pages = 5
    page = max(1, min(page, total_pages))
    pages = {
        1: (
            "📖 <b>BOT 3 BACKUP GUIDE — PAGE 1/5: QUICK CHEAT SHEET</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>🎯 WHEN TO USE WHAT (SIMPLE GUIDE)</b>\n\n"
            "• <b>Before adding/editing bulk PDFs, IG CC, or Store items?</b>\n"
            "  → Tap <b>🔥 FORCE BACKUP NOW</b> (saves a fresh copy in 2 seconds).\n\n"
            "• <b>Live Bot 3 catalog accidentally wiped or broken?</b>\n"
            "  → Tap <b>🔄 RESTORE DATA</b> (brings back your latest saved copy in 1 click).\n\n"
            "• <b>Want a ZIP file saved on your phone / PC?</b>\n"
            "  → Tap <b>💾 DOWNLOAD BACKUP</b> (sends a ZIP straight in Telegram).\n\n"
            "• <b>Have a ZIP/JSON file you want to restore?</b>\n"
            "  → Tap <b>📤 UPLOAD BACKUP</b> (upload the file and Bot 3 restores it).\n\n"
            "• <b>Want a permanent copy on Google Drive?</b>\n"
            "  → Tap <b>☁️ GDRIVE SYSTEM</b> (uploads to <code>BOT 3 BACKUPS</code>).\n\n"
            "• <b>Backup storage getting full?</b>\n"
            "  → Upload to Drive first, then use <b>⏳ ACTIVATE TTL</b> or <b>🗑️ RESET BACKUP DATA</b>."
        ),
        2: (
            "📖 <b>BOT 3 BACKUP GUIDE — PAGE 2/5: INSTANT SAVE &amp; RESTORE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>🔥 1. FORCE BACKUP NOW (Save Everything Right Now)</b>\n"
            "• Immediately snapshots all Bot 3 collections (PDFs, IG CC, Rewards, Milestones, Store, Tutorials, Admins, Settings) into <code>MSANodeBackups</code>.\n"
            "• Also updates the instant restore point (<code>bot3_latest</code>).\n\n"
            "<b>🔄 2. RESTORE DATA (1-Click Recovery)</b>\n"
            "• Copies your latest saved snapshot from <code>MSANodeBackups</code> back into live <code>MSANodeDB</code>.\n"
            "• Protected by 2 confirmations (type <code>CONFIRM</code> → <code>RESTORE</code>) and uses safe upsert so nothing extra is deleted."
        ),
        3: (
            "📖 <b>BOT 3 BACKUP GUIDE — PAGE 3/5: DOWNLOAD &amp; UPLOAD FILES</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>💾 1. DOWNLOAD BACKUP</b>\n"
            "• Pick any saved month/week snapshot and download a clean <code>.zip</code> directly in Telegram.\n\n"
            "<b>📤 2. UPLOAD BACKUP</b>\n"
            "• Pick target database (Main DB or Backup DB), send your <code>.zip</code> or <code>.json</code> file, and choose whether to restore previous codes or assign fresh ones."
        ),
        4: (
            "📖 <b>BOT 3 BACKUP GUIDE — PAGE 4/5: GOOGLE DRIVE &amp; STATUS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>☁️ 1. GDRIVE SYSTEM</b>\n"
            "• Browse snapshots and push any month/week ZIP to <code>BOT 3 BACKUPS / Year / Month / Week</code> on Google Drive with duplicate protection.\n\n"
            "<b>🔄 2. REORGANISE GDRIVE</b>\n"
            "• Auto-sorts any loose root <code>.zip</code> files in <code>BOT 3 BACKUPS</code> into clean <code>Year / Month / Week</code> subfolders.\n\n"
            "<b>📊 3. BACKUP STATUS</b>\n"
            "• Live dashboard showing snapshot counts, newest/oldest dates, and backup cluster storage usage."
        ),
        5: (
            "📖 <b>BOT 3 BACKUP GUIDE — PAGE 5/5: CLEANUP &amp; HISTORY</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>⏳ 1. ACTIVATE TTL</b>\n"
            "• Toggle safe 90-day auto-expiry per month (blocked unless already uploaded to Google Drive).\n\n"
            "<b>🗑️ 2. RESET BACKUP DATA</b>\n"
            "• Clears old snapshots from <code>MSANodeBackups</code> (double-confirmed; never touches live <code>MSANodeDB</code> or Google Drive).\n\n"
            "<b>📜 3. HISTORY</b>\n"
            "• Permanent timestamped audit log of every Force Backup, Restore, Download, Upload, GDrive push, and Reset."
        ),
    }
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"b3bkguide:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"📄 Page {page}/{total_pages}", callback_data="b3bkguide_noop"))
    if page < total_pages:
        nav.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"b3bkguide:{page + 1}"))
    return pages[page], InlineKeyboardMarkup(inline_keyboard=[nav])


@router.message(F.text == "📖 BACKUP GUIDE", StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_backup_guide_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Backup Guide", "can_backup"):
        return
    text, ikb = _build_bot3_backup_guide_page(1)
    await message.answer(text, reply_markup=ikb, parse_mode="HTML")


@router.callback_query(F.data.startswith("b3bkguide:"))
async def on_b3_bkguide_page(callback: types.CallbackQuery):
    try:
        page = int(callback.data.split(":")[1])
    except Exception:
        page = 1
    text, ikb = _build_bot3_backup_guide_page(page)
    try:
        await callback.message.edit_text(text, reply_markup=ikb, parse_mode="HTML")
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data == "b3bkguide_noop")
async def on_b3_bkguide_noop(callback: types.CallbackQuery):
    await callback.answer()


@router.message(F.text.in_({"💾 DOWNLOAD BACKUP"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_dl_backup_start(message: types.Message, state: FSMContext):
    """Show structured grouped list of backup chunks from cluster."""
    if not await check_authorization(message, "Download Backup", "can_manage_admins"): return
    await state.clear()
    loading = await message.answer("⏳ Loading available backups...")
    try:
        loop = asyncio.get_event_loop()
        records = await loop.run_in_executor(
            None, lambda: list(col_bot3_backups.find(
                {}, {"backup_date": 1, "backup_type": 1, "docs": 1}
            ).sort("backup_date", -1))
        )
        try: await loading.delete()
        except: pass

        if not records:
            await message.answer(
                "📦 <b>DOWNLOAD BACKUP — Bot 3</b>\n\n"
                "❌ No snapshots found in backup cluster yet.\n"
                "The daily auto-backup runs at <b>23:59 UTC</b> every night.",
                reply_markup=get_backup_menu(), parse_mode="HTML"
            )
            return

        chunks    = _b3_group_backups(records, now_local())
        text      = "📦 <b>DOWNLOAD BACKUP — Bot 3</b>\n<i>Select a time period by number:</i>\n" + "─" * 28 + "\n\n"
        chunk_ids = []

        for i, (k, lbl, docs, is_full) in enumerate(chunks, 1):
            dates = [d["backup_date"] for d in docs if d.get("backup_date")]
            latest_str   = max(dates).strftime("%d %b %Y") if dates else "Unknown"
            earliest_str = min(dates).strftime("%d %b %Y") if dates else "Unknown"
            ttl_cnt = sum(1 for d in docs if "ttl_date" in d)
            ttl_ico = "🗑️" if ttl_cnt > 0 else "🔒"
            text += (
                f"{i}. <b>{lbl}</b>\n"
                f"   📅 {earliest_str} → {latest_str}\n"
                f"   📦 {len(docs)} snapshot(s)  {ttl_ico} TTL: {ttl_cnt}/{len(docs)}\n\n"
            )
            chunk_ids.append([str(d["_id"]) for d in docs])

        text += f"<i>Type a number (1–{len(chunks)}) or press 🔙 BACK</i>"
        await state.update_data(b3_dl_chunks=chunk_ids, b3_dl_labels=[c[1] for c in chunks])
        await state.set_state(Bot3BackupStates.dl_month_select)
        await _b3_send_paged(
            message, text,
            reply_markup=ReplyKeyboardMarkup(keyboard=[
                [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
            ], resize_keyboard=True)
        )
    except Exception as e:
        try: await loading.delete()
        except: pass
        await message.answer(f"❌ Error:\n<code>{str(e)[:300]}</code>", reply_markup=get_backup_menu(), parse_mode="HTML")


@router.message(Bot3BackupStates.dl_month_select, ~F.text.startswith("/"))
async def bot3_dl_backup_month_chosen(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Download Select", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())

    data   = await state.get_data()
    chunks = data.get("b3_dl_chunks", [])
    labels = data.get("b3_dl_labels", [])
    count  = len(chunks)
    txt    = (message.text or "").strip()
    if not txt.isdigit() or not (1 <= int(txt) <= count):
        return await message.answer(f"❌ Enter a number between 1 and {count}.")

    idx    = int(txt) - 1
    label  = labels[idx]
    doc_ids = chunks[idx]
    await state.clear()

    # ── Auto-deliver ZIP immediately — no format selection step ─────────────────────
    loading = await message.answer("⏳ <b>Generating ZIP...</b>", parse_mode="HTML")
    try:
        loop = asyncio.get_event_loop()
        buf  = io.BytesIO()
        snap_count = 0

        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for doc_id in doc_ids:
                doc = await loop.run_in_executor(None, lambda i=doc_id: col_bot3_backups.find_one({"_id": ObjectId(i)}))
                if not doc: continue
                dt = doc.get("backup_date")
                if not dt: continue
                c_data = _unpack_snapshot(doc)
                w    = min((dt.day - 1) // 7 + 1, 5)
                path = f"{dt.strftime('%Y')}/{dt.strftime('%B')}/Week {w}/{dt.strftime('%Y-%m-%d_%A')}.json"
                out  = {cn: (cd.get("documents", []) if isinstance(cd, dict) else cd)
                        for cn, cd in c_data.items()}
                zf.writestr(path, json.dumps(out, default=str, indent=2, ensure_ascii=False))
                snap_count += 1

        buf.seek(0)
        safe  = label.replace(" ", "_").replace("(", "").replace(")", "").replace("–", "-")
        fname = f"Bot3_{safe}.zip"

        try: await loading.delete()
        except: pass

        await message.answer_document(
            types.BufferedInputFile(buf.read(), filename=fname),
            caption=(
                f"✅ <b>Bot 3 Backup — {label}</b>\n"
                f"📦 ZIP | {snap_count} daily snapshot(s)\n"
                f"📄 Structure: <code>YYYY/Month/Week N/YYYY-MM-DD_Day.json</code>"
            ),
            parse_mode="HTML",
            reply_markup=get_backup_menu()
        )
        # ── Log success to history ──
        try:
            from datetime import timezone as _tz
            col_bot3_bk_history.insert_one({
                "bot": "bot3", "action": "📥 Download Backup",
                "details": f"{fname} | {snap_count} snapshot(s)",
                "status": "success", "timestamp": datetime.now(_tz.utc)
            })
        except: pass

    except Exception as e:
        try: await loading.delete()
        except: pass
        safe_err = str(e)[:300].replace("<", "&lt;").replace(">", "&gt;")
        await message.answer(
            f"❌ <b>Download failed:</b>\n<code>{safe_err}</code>",
            parse_mode="HTML", reply_markup=get_backup_menu()
        )


@router.message(F.text.in_({"📤 UPLOAD BACKUP", "📤 UPLOAD DATA"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_upload_backup_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Upload Backup", "can_manage_admins"): return
    await state.clear()
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🗄️ MAIN DB (MSANodeDB)"), KeyboardButton(text="🔐 BACKUP DB (MSANodeBackups)")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await state.set_state(Bot3BackupStates.upload_db_choice)
    await message.answer(
        "📤 <b>UPLOAD BACKUP — Bot 3</b>\n\n"
        "Choose the <b>strict target database</b>:\n\n"
        "🗄️ <b>MAIN DB</b> — Restores into <code>MSANodeDB</code> (live production)\n"
        "🔐 <b>BACKUP DB</b> — Restores into <code>MSANodeBackups</code> (cluster only)\n\n"
        "⚠️ Completely separate. No cross-DB writing. All inserts use <b>upsert</b> (no duplicates).",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(Bot3BackupStates.upload_db_choice, ~F.text.startswith("/"))
async def bot3_upload_backup_db_chosen(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Upload DB Choose", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())
    if "MAIN DB" not in message.text and "BACKUP DB" not in message.text:
        return await message.answer("Choose MAIN DB or BACKUP DB.")
    use_backup   = "BACKUP DB" in message.text
    target_label = "MSANodeBackups (cluster)" if use_backup else "MSANodeDB (production)"
    await state.update_data(b3_upload_target="backup" if use_backup else "main")
    await state.set_state(Bot3BackupStates.upload_file_wait)
    await message.answer(
        f"✅ Target locked: <b>{target_label}</b>\n\n"
        "Send a <b>.json</b> or <b>.zip</b> file now.\n"
        "Use 🔙 BACK or ⬅️ MAIN MENU to abort.",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]], resize_keyboard=True),
        parse_mode="HTML"
    )


@router.message(Bot3BackupStates.upload_file_wait)
async def bot3_upload_backup_receive(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Upload Receive", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())
    if not message.document:
        return await message.answer("❌ Please send a .json or .zip file.")

    fname = (message.document.file_name or "").lower()
    if not (fname.endswith(".json") or fname.endswith(".zip")):
        return await message.answer("❌ Only .json or .zip files accepted.")

    data       = await state.get_data()
    use_backup = data.get("b3_upload_target") == "backup"
    target_db  = _bkp_db_b3 if use_backup else db
    target_lbl = "MSANodeBackups" if use_backup else "MSANodeDB"

    # ── Check if a link registry exists ─────────────────────────────────
    # Only offer restore-codes option when targeting the main production DB
    latest_registry = None
    if not use_backup:
        try:
            latest_registry = col_bot3_link_registry.find_one(
                sort=[("saved_at", -1)]  # most recent snapshot
            )
        except Exception:
            pass

    if latest_registry and not use_backup:
        # Ask admin: restore old codes or generate fresh ones
        saved_at  = latest_registry.get("saved_at")
        ts_str    = saved_at.strftime("%d %b %Y at %I:%M %p") if saved_at else "Unknown"
        ig_n      = latest_registry.get("ig_count", 0)
        pdf_n     = latest_registry.get("pdf_count", 0)
        await state.update_data(
            b3_upload_target="backup" if use_backup else "main",
            b3_upload_fname=fname,
            b3_upload_file_id=message.document.file_id,
            b3_registry_id=str(latest_registry["_id"]),
        )
        await state.set_state(Bot3BackupStates.upload_restore_choice)
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="🔗 RESTORE PREVIOUS CODES")],
            [KeyboardButton(text="🔢 ASSIGN NEW CODES")],
            [KeyboardButton(text="❌ CANCEL")],
        ], resize_keyboard=True)
        await message.answer(
            f"🔀 <b>CODE RESTORE OPTION</b>\n{'─'*28}\n\n"
            f"A link registry from a previous reset was found:\n"
            f"  🗓 Saved: <b>{ts_str}</b>\n"
            f"  📷 IG CC codes: <b>{ig_n}</b> entries\n"
            f"  📄 PDF indices: <b>{pdf_n}</b> entries\n\n"
            f"<b>🔗 RESTORE PREVIOUS CODES</b>\n"
            f"  Matches each URL to its old code/index.\n"
            f"  Same CC3 stays CC3. Same PDF 5 stays PDF 5.\n"
            f"  New URLs that weren't in the old data get auto-assigned.\n\n"
            f"<b>🔢 ASSIGN NEW CODES</b>\n"
            f"  Ignores the registry. All codes renumbered sequentially from 1.\n\n"
            f"Which would you like?",
            parse_mode="HTML", reply_markup=kb
        )
        return  # Wait for the admin's choice

    # No registry — proceed with direct upload
    await state.update_data(
        b3_upload_target="backup" if use_backup else "main",
        b3_upload_fname=fname,
        b3_upload_file_id=message.document.file_id,
        b3_registry_id=None,
        b3_restore_codes=False,
    )
    await state.clear()
    await _b3_do_upload(message, state, target_db, target_lbl, fname,
                        message.document.file_id, restore_codes=False, registry_doc=None)


@router.message(Bot3BackupStates.upload_restore_choice, ~F.text.startswith("/"))
async def bot3_upload_restore_choice(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Upload Restore Choice", "can_manage_admins"): return
    txt = (message.text or "").strip()
    if "❌" in txt or "CANCEL" in txt:
        await state.clear()
        return await message.answer("❌ Upload cancelled.", reply_markup=get_backup_menu())
    if "RESTORE" not in txt and "NEW" not in txt and "ASSIGN" not in txt:
        return await message.answer("Please choose one of the options above.")

    restore = "RESTORE" in txt
    data    = await state.get_data()
    fname   = data.get("b3_upload_fname", "upload")
    file_id = data.get("b3_upload_file_id", "")
    reg_id  = data.get("b3_registry_id")
    use_backup = data.get("b3_upload_target") == "backup"
    target_db  = _bkp_db_b3 if use_backup else db
    target_lbl = "MSANodeBackups" if use_backup else "MSANodeDB"
    await state.clear()

    registry_doc = None
    if restore and reg_id:
        try:
            from bson import ObjectId as _OID2
            registry_doc = col_bot3_link_registry.find_one({"_id": _OID2(reg_id)})
        except Exception:
            pass

    await _b3_do_upload(message, state, target_db, target_lbl, fname,
                        file_id, restore_codes=restore, registry_doc=registry_doc)


async def _b3_do_upload(
    message,
    state,
    target_db,
    target_lbl: str,
    fname: str,
    file_id: str,
    restore_codes: bool,
    registry_doc: dict | None,
):
    """Core upload logic. Optionally remaps IG/PDF codes from a pre-reset registry."""
    status = await message.answer(
        f"⏳ <b>{'Restoring with previous codes...' if restore_codes else 'Processing upload...'}</b>",
        parse_mode="HTML"
        # NO reply_markup — needs to stay editable for edit_text calls
    )

    async def _safe_edit(text: str):
        try:
            await status.edit_text(text, parse_mode="HTML")
        except Exception:
            await message.answer(text, parse_mode="HTML")

    try:
        file_info = await bot.get_file(file_id)
        buf       = io.BytesIO()
        await bot.download_file(file_info.file_path, buf)
        raw       = buf.getvalue()

        col_map: dict = {}
        if fname.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for member in [n for n in zf.namelist() if n.lower().endswith(".json")]:
                    payload = json.loads(zf.read(member).decode("utf-8-sig"))
                    if isinstance(payload, dict):
                        for k, v in payload.items():
                            if isinstance(v, list):
                                col_map.setdefault(k, []).extend(v)
                    elif isinstance(payload, list):
                        import os as _os
                        stem = _os.path.splitext(_os.path.basename(member))[0]
                        col_map.setdefault(stem, []).extend(payload)
        else:
            payload = json.loads(raw.decode("utf-8-sig"))
            if isinstance(payload, dict):
                for k, v in payload.items():
                    if isinstance(v, list):
                        col_map[k] = v
            elif isinstance(payload, list):
                import os as _os
                stem = _os.path.splitext(_os.path.basename(fname))[0]
                col_map[stem] = payload

        # ── Smart deduplication: most-recent snapshot wins ───────────────────────
        # A multi-snapshot ZIP may contain the same PDF/IG entry N times across
        # N daily snapshots. We must keep EXACTLY ONE copy per unique item.
        # Strategy: sort by created_at DESCENDING first (newest entry first),
        # then take only the first occurrence of each unique key.
        # Primary key: 'link' for PDFs, 'url' for IG — the actual content URL.
        # Fallback key: 'name' for PDFs, 'cc_number' for IG — used when the
        # primary key is missing, so nothing is silently lost.
        def _get_doc_ts(doc):
            """Return a sortable timestamp string for recency comparison."""
            for field in ("created_at", "backup_date", "added_at", "updated_at"):
                v = doc.get(field)
                if v:
                    if hasattr(v, "isoformat"):
                        return v.isoformat()
                    return str(v)
            return ""

        _DEDUP_CFG = {
            # collection_name: (primary_key, fallback_key)
            "bot3_pdfs":       ("link",       "name"),
            "bot3_ig_content": ("name",       "cc_number"),
            "bot3_settings":   ("key",        None),
        }
        for _cname, (_pk, _fk) in _DEDUP_CFG.items():
            if _cname not in col_map:
                continue
            # Sort newest → oldest so first-seen = most recent
            _sorted = sorted(col_map[_cname], key=_get_doc_ts, reverse=True)
            _seen_pk = {}   # primary_key_val   → doc
            _seen_fk = {}   # fallback_key_val  → doc
            _no_key  = []   # no usable key at all
            for _doc in _sorted:
                _pv = _doc.get(_pk) if _pk else None
                _fv = _doc.get(_fk) if _fk else None
                if _pv:
                    if _pv not in _seen_pk:
                        _seen_pk[_pv] = _doc        # first (newest) wins
                elif _fv:
                    if _fv not in _seen_fk:
                        _seen_fk[_fv] = _doc        # fallback: deduplicate by name
                else:
                    _no_key.append(_doc)            # no key — keep all
            col_map[_cname] = list(_seen_pk.values()) + list(_seen_fk.values()) + _no_key
        # ────────────────────────────────────────────────────────────────────────


        ig_registry  = {}   # url → cc_number  from saved registry
        pdf_registry = {}   # url → {index, msa_code}  from saved registry
        restored_ig  = 0
        restored_pdf = 0
        new_ig       = 0
        new_pdf      = 0

        if restore_codes and registry_doc:
            ig_registry  = registry_doc.get("ig_url_map", {})
            pdf_registry = registry_doc.get("pdf_url_map", {})
            set_registry = registry_doc.get("settings_snap", {})

        if restore_codes and ig_registry and "bot3_ig_content" in col_map:
            # Safely extract existing cc_numbers (handles both old string format and new dict format)
            existing_nums = []
            for v in ig_registry.values():
                if isinstance(v, dict) and "cc_number" in v:
                    try: existing_nums.append(int(v["cc_number"]))
                    except: pass
                elif not isinstance(v, dict) and str(v).isdigit():
                    existing_nums.append(int(v))
                    
            next_cc = (max(existing_nums) + 1) if existing_nums else 1
            for doc in col_map["bot3_ig_content"]:
                # IG CC uses 'name' as unique content identifier for remapping
                key = doc.get("name", "")
                if key and key in ig_registry:
                    old = ig_registry[key]
                    if isinstance(old, dict):
                        doc["cc_number"] = old.get("cc_number", next_cc)
                        doc["start_code"] = old.get("start_code", doc.get("start_code", ""))
                    else:
                        doc["cc_number"] = int(old) if str(old).isdigit() else next_cc  # legacy fallback
                    doc["cc_code"] = f"CC{doc['cc_number']}"
                    restored_ig += 1
                else:
                    doc["cc_number"] = next_cc
                    doc["cc_code"] = f"CC{next_cc}"
                    next_cc += 1
                    new_ig += 1

        if restore_codes and set_registry and "bot3_settings" in col_map:
            for doc in col_map["bot3_settings"]:
                key = doc.get("key")
                if key and key in set_registry:
                    doc["value"] = set_registry[key]

        if restore_codes and pdf_registry and "bot3_pdfs" in col_map:
            existing_idxs = [v["index"] for v in pdf_registry.values() if isinstance(v, dict)]
            next_idx = (max(existing_idxs) + 1) if existing_idxs else 1
            for doc in col_map["bot3_pdfs"]:
                # PDFs use 'link' field (not 'url') as their unique download identifier
                link = doc.get("link", "") or doc.get("url", "")
                if link and link in pdf_registry:
                    old = pdf_registry[link]
                    doc["index"]    = old.get("index", next_idx)
                    doc["msa_code"] = old.get("msa_code", doc.get("msa_code", ""))
                    # Preserve name if not already in doc
                    if not doc.get("name") and old.get("name"):
                        doc["name"] = old["name"]
                    restored_pdf += 1
                else:
                    # New PDF not in registry — keep its own msa_code from backup,
                    # only assign a new index position
                    doc["index"] = next_idx
                    next_idx += 1
                    new_pdf += 1
        # ──────────────────────────────────────────────────────────────────

        UPSERT_KEYS = {
            "bot3_pdfs": "msa_code", "bot3_ig_content": "cc_number",
            "bot3_admins": "user_id", "bot3_banned_users": "user_id",
            "bot3_settings": "key", "bot3_logs": "_id",
            "bot3_backups": "_id", "bot3_restore_data": "_id",
            "bot3_backup_history": "_id",
        }
        total_up     = 0
        report_lines = []
        for cname, docs in col_map.items():
            if not docs: continue
            col_obj  = target_db[cname]
            ukey     = UPSERT_KEYS.get(cname, "_id")
            upserted = 0
            for doc in docs:
                try:
                    from bson import ObjectId as _OID
                    if ukey == "_id" and isinstance(doc.get("_id"), str):
                        try: doc["_id"] = _OID(doc["_id"])
                        except: pass
                    fq = {ukey: doc[ukey]} if ukey in doc else {"_id": doc.get("_id")}
                    col_obj.replace_one(fq, doc, upsert=True)
                    upserted += 1
                except: pass
            total_up += upserted
            report_lines.append(f"  • <code>{cname}</code>: {upserted:,} upserted")

        detail = "\n".join(report_lines) or "  (no valid collections found)"

        # ── Build restore note ──
        restore_note = ""
        if restore_codes and registry_doc:
            restore_note = (
                f"\n\n🔗 <b>Code Restore Summary:</b>\n"
                f"  📷 IG: {restored_ig} codes restored, {new_ig} new assigned\n"
                f"  📄 PDF: {restored_pdf} codes restored, {new_pdf} new assigned"
            )
        elif restore_codes:
            restore_note = "\n\n⚠️ Registry not found — codes assigned sequentially."

        success_text = (
            f"✅ <b>UPLOAD COMPLETE — {target_lbl}</b>\n{'─'*28}\n\n"
            f"{detail}\n\n"
            f"📊 <b>Total upserted: {total_up:,}</b>"
            f"{restore_note}"
        )
        await _safe_edit(success_text)

        # ── Log to history ──
        try:
            from datetime import timezone as _tz
            col_bot3_bk_history.insert_one({
                "bot": "bot3", "action": "📤 Upload Data",
                "details": f"{fname} → {target_lbl} | {total_up} docs{'| Codes restored' if restore_codes else ''}",
                "status": "success", "timestamp": datetime.now(_tz.utc)
            })
        except: pass

    except Exception as e:
        safe_err = str(e)[:300].replace("<", "&lt;").replace(">", "&gt;")
        await _safe_edit(f"❌ <b>Upload failed:</b>\n<code>{safe_err}</code>")

    await message.answer("✅ Returned to Backup Menu.", reply_markup=get_backup_menu())


_B3_HIST_PG = 8


def _b3_hist_kb(page: int, total: int) -> ReplyKeyboardMarkup:
    nav = []
    if page > 0:
        nav.append(KeyboardButton(text=f"⬅️ B3HIST_PREV {page - 1}"))
    if page < total - 1:
        nav.append(KeyboardButton(text=f"➡️ B3HIST_NEXT {page + 1}"))
    rows = [nav] if nav else []
    rows.append([KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


async def _b3_render_history(message: types.Message, page: int):
    try:
        total_docs = col_bot3_bk_history.count_documents({})
        if total_docs == 0:
            await message.answer(
                "📜 <b>BACKUP HISTORY — Bot 3</b>\n\n"
                "❌ No events logged yet.\n"
                "Events are recorded for every backup, upload, GDrive transfer and reset.",
                reply_markup=get_backup_menu(), parse_mode="HTML"
            )
            return
        total_pages = max(1, -(-total_docs // _B3_HIST_PG))
        page = max(0, min(page, total_pages - 1))
        skip = page * _B3_HIST_PG
        events = list(col_bot3_bk_history.find().sort("timestamp", -1).skip(skip).limit(_B3_HIST_PG))
        text   = (
            f"📜 <b>BACKUP HISTORY — Bot 3</b>  (Page {page+1}/{total_pages})\n"
            f"📊 Total: {total_docs:,} events  |  🔒 Permanent (no TTL)\n" + "─" * 28 + "\n\n"
        )
        for ev in events:
            ts     = ev.get("timestamp") or ev.get("backup_date")
            ts_str = format_datetime_12h(ts) if ts else "Unknown"
            action = ev.get("action", ev.get("type", "?"))
            detail = ev.get("details") or ev.get("message") or ""
            icon   = "✅" if ev.get("status") != "error" else "❌"
            text  += f"{icon} <b>{action}</b>\n  🕐 {ts_str}\n"
            if detail:
                text += f"  💬 {str(detail)[:120]}\n"
            text += "\n"
        await _b3_send_paged(message, text, reply_markup=_b3_hist_kb(page, total_pages))
    except Exception as e:
        await message.answer(
            f"❌ <b>Could not read history:</b>\n<code>{str(e)[:200]}</code>",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        )


@router.message(F.text.in_({"📜 HISTORY", "📜 BACKUP HISTORY"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_backup_history_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Backup History", "can_manage_admins"): return
    await state.set_state(Bot3BackupStates.history_viewing)
    await _b3_render_history(message, 0)


@router.message(lambda m: m.text and m.text.startswith("⬅️ B3HIST_PREV"))
async def b3_hist_prev(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Backup History Prev", "can_manage_admins"): return
    try: await _b3_render_history(message, int(message.text.split()[-1]))
    except: await _b3_render_history(message, 0)


@router.message(lambda m: m.text and m.text.startswith("➡️ B3HIST_NEXT"))
async def b3_hist_next(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Backup History Next", "can_manage_admins"): return
    try: await _b3_render_history(message, int(message.text.split()[-1]))
    except: await _b3_render_history(message, 0)


@router.message(F.text.in_({"◀️ BACK TO BACKUP MENU", "🔙 BACK"}))
async def b3_hist_back(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("📂 Backup menu:", reply_markup=get_backup_menu())


@router.message(F.text.in_({"☁️ GDRIVE SYSTEM", "☁️ GDRIVE UPLOAD"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_gdrive_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "GDrive System", "can_manage_admins"): return
    await state.clear()
    loading = await message.answer("⏳ Loading cluster chunks for GDrive...")
    try:
        loop    = asyncio.get_event_loop()
        records = await loop.run_in_executor(
            None, lambda: list(col_bot3_backups.find(
                {}, {"backup_date": 1, "gdrive_uploaded": 1, "ttl_date": 1}
            ).sort("backup_date", -1))
        )
        try: await loading.delete()
        except: pass

        if not records:
            await message.answer("❌ No snapshots in cluster for GDrive upload.", reply_markup=get_backup_menu())
            return

        chunks = _b3_group_backups(records, now_local())
        text   = "☁️ <b>GDRIVE SYSTEM — Bot 3</b>\n<i>Select time period to transfer:</i>\n" + "─" * 28 + "\n\n"
        chunk_store = []

        for i, (k, lbl, docs, is_full) in enumerate(chunks, 1):
            dates      = [d["backup_date"] for d in docs if d.get("backup_date")]
            latest_str = max(dates).strftime("%d %b %Y %I:%M %p") if dates else "?"
            gd_cnt     = sum(1 for d in docs if d.get("gdrive_uploaded"))
            ttl_cnt    = sum(1 for d in docs if "ttl_date" in d)
            gd_ico     = "☁️" if gd_cnt == len(docs) else ("⚡" if gd_cnt > 0 else "📦")
            full_ico   = "📅 Full month" if is_full else "🗓️ Partial"
            text += (
                f"{i}. <b>{lbl}</b>  {gd_ico}\n"
                f"   Latest: {latest_str}  |  {full_ico}\n"
                f"   GDrive: {gd_cnt}/{len(docs)}  |  TTL: {ttl_cnt}/{len(docs)}\n\n"
            )
            chunk_store.append((lbl, [str(d["_id"]) for d in docs], is_full))

        text += f"<i>Type number (1–{len(chunks)}) or press 🔙 BACK</i>"
        await state.update_data(b3_gdrive_chunks=chunk_store)
        await state.set_state(Bot3BackupStates.gdrive_month_select)
        await _b3_send_paged(
            message, text,
            reply_markup=ReplyKeyboardMarkup(keyboard=[
                [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
            ], resize_keyboard=True)
        )
    except Exception as e:
        try: await loading.delete()
        except: pass
        await message.answer(f"❌ Error:\n<code>{str(e)[:200]}</code>", reply_markup=get_backup_menu(), parse_mode="HTML")


@router.message(Bot3BackupStates.gdrive_month_select, ~F.text.startswith("/"))
async def bot3_gdrive_month_chosen(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "GDrive Select", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())

    data   = await state.get_data()
    chunks = data.get("b3_gdrive_chunks", [])
    count  = len(chunks)
    txt    = (message.text or "").strip()
    if not txt.isdigit() or not (1 <= int(txt) <= count):
        return await message.answer(f"❌ Enter a number between 1 and {count}.")

    idx              = int(txt) - 1
    lbl, doc_ids, is_full = chunks[idx]
    await state.update_data(b3_gdrive_lbl=lbl, b3_gdrive_selected_docs=doc_ids, b3_gdrive_is_full=is_full)

    if is_full:
        # Complete month → ask about 90-day TTL
        await state.set_state(Bot3BackupStates.gdrive_ttl_confirm)
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="✅ ACTIVATE 90-DAY TTL")],
            [KeyboardButton(text="❌ NO TTL — Keep Forever")],
            [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
        ], resize_keyboard=True)
        await message.answer(
            f"☁️ <b>FULL MONTH DETECTED — {lbl}</b>\n\n"
            "This is a <b>completed calendar month</b>.\n\n"
            "🗑️ Activate <b>90-day auto-deletion</b> on these cluster snapshots after GDrive upload?\n\n"
            "• ✅ ACTIVATE — Cluster records auto-deleted in 90 days (GDrive copy is permanent)\n"
            "• ❌ NO TTL — Keep cluster records forever (no deletion schedule)",
            reply_markup=kb, parse_mode="HTML"
        )
    else:
        # Partial month → upload directly, never ask TTL
        await bot3_gdrive_execute_upload(message, state, activate_ttl=False)


@router.message(Bot3BackupStates.gdrive_ttl_confirm, ~F.text.startswith("/"))
async def bot3_gdrive_ttl_answer(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "GDrive TTL", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())
    if message.text not in ("✅ ACTIVATE 90-DAY TTL", "❌ NO TTL — Keep Forever"):
        return await message.answer("Please choose ✅ ACTIVATE or ❌ NO TTL.")
    activate = message.text == "✅ ACTIVATE 90-DAY TTL"
    await bot3_gdrive_execute_upload(message, state, activate_ttl=activate)


async def bot3_gdrive_execute_upload(message: types.Message, state: FSMContext, activate_ttl: bool):
    data     = await state.get_data()
    lbl      = data.get("b3_gdrive_lbl", "backup")
    doc_ids  = data.get("b3_gdrive_selected_docs", [])
    await state.clear()

    # NO reply_markup on status — ReplyKeyboardMarkup makes messages un-editable
    status = await message.answer(
        f"⏳ <b>Generating ZIP and uploading to GDrive...</b>\n📦 {lbl}",
        parse_mode="HTML"
    )

    async def _safe_edit(text: str):
        """Try edit_text first, fallback to new message if edit fails."""
        try:
            await status.edit_text(text, parse_mode="HTML")
        except Exception:
            await message.answer(text, parse_mode="HTML")

    try:
        loop = asyncio.get_event_loop()
        buf  = io.BytesIO()
        snap_count = 0

        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for doc_id in doc_ids:
                doc = await loop.run_in_executor(None, lambda i=doc_id: col_bot3_backups.find_one({"_id": ObjectId(i)}))
                if not doc: continue
                dt = doc.get("backup_date")
                if not dt: continue
                c_data = _unpack_snapshot(doc)
                w      = min((dt.day - 1) // 7 + 1, 5)
                path   = f"{dt.strftime('%Y')}/{dt.strftime('%B')}/Week {w}/{dt.strftime('%Y-%m-%d_%A')}.json"
                out    = {cn: (cd.get("documents", []) if isinstance(cd, dict) else cd)
                          for cn, cd in c_data.items()}
                zf.writestr(path, json.dumps(out, default=str, indent=2, ensure_ascii=False))
                snap_count += 1

        zip_bytes = buf.getvalue()
        size_mb   = round(len(zip_bytes) / 1024 / 1024, 2)
        safe_lbl  = lbl.replace(" ", "_").replace("(", "").replace(")", "").replace("–", "-")
        fname     = f"Bot3_GDrive_{safe_lbl}.zip"

        # ── Direct GDrive upload using Bot 3's isolated folder ──────────────
        folder_id = _BOT3_GDRIVE_FOLDER_ID
        if not folder_id:
            raise ValueError(
                "GDrive folder ID not configured for Bot 3. "
                "Set BOT3_GDRIVE_FOLDER_ID in bot3.env."
            )

        def _do_upload():
            service = _get_gdrive_service()
            # Dedup check — never overwrite an existing file
            if _gdrive_file_exists(service, fname, folder_id):
                return "exists", ""
            file_id = _gdrive_upload_bytes(service, zip_bytes, fname, folder_id)
            return "ok", file_id

        upload_status, file_id = await loop.run_in_executor(None, _do_upload)

        if upload_status == "exists":
            await _safe_edit(
                f"☁️ <b>File already exists on GDrive — not uploaded again.</b>\n"
                f"📦 <code>{fname}</code>\n"
                f"No duplicate created. GDrive data is safe."
            )
            await message.answer("✅ Returned to Backup Menu.", reply_markup=get_backup_menu())
            return

        upload_ok  = True
        gdrive_msg = f"🆔 File ID: <code>{file_id}</code>"

        if upload_ok:
            # Apply TTL flags only on successful upload
            ttl_applied = 0
            if activate_ttl:
                for doc_id in doc_ids:
                    doc = await loop.run_in_executor(None, lambda i=doc_id: col_bot3_backups.find_one({"_id": ObjectId(i)}))
                    if doc and "backup_date" in doc:
                        col_bot3_backups.update_one({"_id": ObjectId(doc_id)}, {"$set": {"ttl_date": doc["backup_date"]}})
                        ttl_applied += 1
            # Mark as GDrive uploaded
            for doc_id in doc_ids:
                col_bot3_backups.update_one({"_id": ObjectId(doc_id)}, {"$set": {"gdrive_uploaded": True}})

            ttl_note = (f"\n🗑️ <b>90-day TTL activated</b> on {ttl_applied} snapshot(s)."
                        if activate_ttl else "\n🔒 <b>No TTL applied</b> — cluster records kept permanently.")

            await _safe_edit(
                f"✅ <b>GDRIVE UPLOAD COMPLETE</b>\n{'─'*28}\n\n"
                f"📦 <code>{fname}</code>\n"
                f"💾 {size_mb} MB  |  {snap_count} snapshot(s)\n"
                f"{gdrive_msg}{ttl_note}"
            )
            try:
                from datetime import timezone as _tz
                col_bot3_bk_history.insert_one({
                    "bot": "bot3", "action": "GDrive Upload",
                    "details": f"{fname} ({size_mb} MB) | TTL:{activate_ttl} | ID:{file_id}",
                    "status": "success", "timestamp": datetime.now(_tz.utc)
                })
            except Exception as hist_err:
                logger.warning(f"[HISTORY] Bot3 GDrive history write failed: {hist_err}")

    except Exception as e:
        safe_err = str(e)[:300].replace("<", "&lt;").replace(">", "&gt;")
        await _safe_edit(
            f"❌ <b>GDrive execution error:</b>\n<code>{safe_err}</code>"
        )
    await message.answer("✅ Returned to Backup Menu.", reply_markup=get_backup_menu())


@router.message(F.text.in_({"⏳ ACTIVATE TTL", "⏱️ ACTIVE DELETION"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_activate_ttl_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Activate TTL", "can_manage_admins"): return
    await state.clear()
    loading = await message.answer("⏳ Analyzing TTL status across all snapshots...")
    try:
        loop    = asyncio.get_event_loop()
        records = await loop.run_in_executor(
            None, lambda: list(col_bot3_backups.find(
                {}, {"backup_date": 1, "ttl_date": 1, "gdrive_uploaded": 1}
            ).sort("backup_date", -1))
        )
        try: await loading.delete()
        except: pass

        if not records:
            await message.answer("❌ No snapshots found in cluster yet.", reply_markup=get_backup_menu())
            return

        chunks      = _b3_group_backups(records, now_local())
        text        = "⏳ <b>ACTIVATE TTL — 90-Day Manager</b>\n\n"
        text       += "🔒 <i>Backup History is ALWAYS exempt from any deletion.</i>\n" + "─" * 28 + "\n\n"
        chunk_store = []

        for i, (k, lbl, docs, is_full) in enumerate(chunks, 1):
            ttl_cnt = sum(1 for d in docs if "ttl_date" in d)
            gd_cnt  = sum(1 for d in docs if d.get("gdrive_uploaded"))
            if ttl_cnt == len(docs) and len(docs) > 0:
                ttl_ico = "✅ ACTIVE"
            elif ttl_cnt == 0:
                ttl_ico = "❌ INACTIVE"
            else:
                ttl_ico = f"⚠️ PARTIAL ({ttl_cnt}/{len(docs)})"
            text += (
                f"{i}. <b>{lbl}</b>\n"
                f"   ⏳ TTL: {ttl_ico}  |  ☁️ GDrive: {gd_cnt}/{len(docs)}\n\n"
            )
            chunk_store.append((lbl, [str(d["_id"]) for d in docs]))

        text += f"\n<i>Type a number (1–{len(chunks)}) or press 🔙 BACK</i>"
        await state.update_data(b3_ttl_chunks=chunk_store)
        await state.set_state(Bot3BackupStates.ttl_month_select)
        await _b3_send_paged(
            message, text,
            reply_markup=ReplyKeyboardMarkup(keyboard=[
                [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
            ], resize_keyboard=True)
        )
    except Exception as e:
        try: await loading.delete()
        except: pass
        await message.answer(f"❌ Error:\n<code>{str(e)[:200]}</code>", reply_markup=get_backup_menu(), parse_mode="HTML")


@router.message(Bot3BackupStates.ttl_month_select, ~F.text.startswith("/"))
async def bot3_ttl_month_chosen(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "TTL Month Select", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())

    data   = await state.get_data()
    chunks = data.get("b3_ttl_chunks", [])
    count  = len(chunks)
    txt    = (message.text or "").strip()
    if not txt.isdigit() or not (1 <= int(txt) <= count):
        return await message.answer(f"❌ Enter a number between 1 and {count}.")

    idx  = int(txt) - 1
    lbl, doc_ids = chunks[idx]
    await state.update_data(b3_ttl_selected=doc_ids, b3_ttl_lbl=lbl)
    await state.set_state(Bot3BackupStates.ttl_active_toggle)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ ACTIVATE TTL (90 days)"), KeyboardButton(text="🛑 DEACTIVATE TTL")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await message.answer(
        f"⏳ <b>TTL Manager:</b> {lbl}\n\n"
        "✅ <b>ACTIVATE TTL</b> — Cluster snapshots auto-delete 90 days after backup date.\n"
        "🛑 <b>DEACTIVATE TTL</b> — Remove countdown; snapshots kept permanently in cluster.\n\n"
        "⚠️ Backup History is always excluded from this action.",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(Bot3BackupStates.ttl_active_toggle, ~F.text.startswith("/"))
async def bot3_ttl_toggle_action(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "TTL Toggle", "can_manage_admins"): return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        return await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu())
    if message.text not in ("✅ ACTIVATE TTL (90 days)", "🛑 DEACTIVATE TTL"):
        return await message.answer("❌ Choose ✅ ACTIVATE TTL or 🛑 DEACTIVATE TTL.")

    start_ttl = message.text == "✅ ACTIVATE TTL (90 days)"
    data      = await state.get_data()
    doc_ids   = data.get("b3_ttl_selected", [])
    lbl       = data.get("b3_ttl_lbl", "")
    await state.clear()

    loop     = asyncio.get_event_loop()
    applied  = 0
    errors   = 0
    for doc_id in doc_ids:
        try:
            doc = await loop.run_in_executor(None, lambda i=doc_id: col_bot3_backups.find_one({"_id": ObjectId(i)}))
            if not doc: continue
            if start_ttl:
                col_bot3_backups.update_one({"_id": ObjectId(doc_id)}, {"$set": {"ttl_date": doc.get("backup_date")}})
            else:
                col_bot3_backups.update_one({"_id": ObjectId(doc_id)}, {"$unset": {"ttl_date": ""}})
            applied += 1
        except:
            errors += 1

    action_lbl = "✅ <b>90-DAY TTL ACTIVATED</b>" if start_ttl else "🛑 <b>TTL DEACTIVATED — Permanent Retention</b>"
    err_note   = f"\n⚠️ {errors} error(s) encountered." if errors else ""
    await message.answer(
        f"{action_lbl}\n\n"
        f"📦 Chunk: <b>{lbl}</b>\n"
        f"✅ Applied to: {applied} snapshot(s){err_note}",
        parse_mode="HTML", reply_markup=get_backup_menu()
    )


@router.message(F.text.in_({"📊 BACKUP STATUS", "📊 BACKUP STATS"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_backup_status_start(message: types.Message, state: FSMContext):
    """Show full live backup statistics for Bot 3."""
    if not await check_authorization(message, "Backup Status", "can_manage_admins"):
        return
    await state.clear()
    loading = await message.answer("⏳ Gathering Bot 3 backup status...")

    from datetime import datetime, timezone, timedelta
    now_utc = datetime.now(timezone.utc)

    # ── Production DB live counts ─────────────────────────────────────────────
    prod_cols = [
        ("bot3_pdfs",         col_pdfs),
        ("bot3_ig_content",   col_ig_content),
        ("bot3_admins",       col_admins),
        ("bot3_banned_users", col_banned_users),
        ("bot3_settings",     col_settings),
        ("bot3_logs",         col_logs),
        ("bot3_user_activity",col_user_activity),
    ]
    prod_lines = ""
    total_prod = 0
    for name, col in prod_cols:
        try:
            cnt = col.count_documents({})
            total_prod += cnt
            prod_lines += f"  {'🔴' if cnt == 0 else '🟢'} <code>{name}</code>: {cnt:,}\n"
        except Exception:
            prod_lines += f"  ⚠️ <code>{name}</code>: (error)\n"

    # ── Backup cluster snapshots ──────────────────────────────────────────────
    try:
        snap_count  = col_bot3_backups.count_documents({})
        latest      = col_bot3_backups.find_one({}, sort=[("backup_date", -1)])
        last_bk_str = format_datetime_12h(latest["backup_date"]) if latest and latest.get("backup_date") else "Never"
        last_bk_type= latest.get("backup_type", "?") if latest else "—"
        last_bk_docs= latest.get("docs", "?") if latest else "—"
    except Exception as _e:
        snap_count = 0; last_bk_str = f"⚠️ {type(_e).__name__}"; last_bk_type = last_bk_docs = "—"

    # ── Restore snapshot ─────────────────────────────────────────────────────
    try:
        restore_doc = col_bot3_restore_data.find_one({"_id": "bot3_latest"})
        if restore_doc:
            restore_status = (
                f"✅ Exists — {restore_doc.get('total_records', '?'):,} records "
                f"as of {format_datetime_12h(restore_doc.get('backup_date'))}"
            )
        else:
            restore_status = "❌ No restore snapshot yet"
    except Exception:
        restore_status = "⚠️ Cluster unreachable"

    # ── History count ─────────────────────────────────────────────────────────
    try:
        history_count = col_bot3_bk_history.count_documents({"bot": "bot3"})
    except Exception:
        history_count = "?"

    # ── Next auto-backup ETA ─────────────────────────────────────────────────
    next_run = now_utc.replace(hour=23, minute=59, second=0, microsecond=0)
    if next_run <= now_utc:
        next_run += timedelta(days=1)
    wait_s = int((next_run - now_utc).total_seconds())
    h, m = divmod(wait_s // 60, 60)
    eta_str = f"{h}h {m}m" if h else f"{m}m"
    is_sunday = next_run.weekday() == 6

    # ── TTL index check (MongoDB infrastructure) ─────────────────────────────
    try:
        ttl_index_ok = any(
            idx.get("expireAfterSeconds") == 7_776_000
            for idx in col_bot3_backups.list_indexes()
        )
        ttl_index_str = "Configured (90-day index exists)" if ttl_index_ok else "Not configured!"
    except Exception:
        ttl_index_ok  = False
        ttl_index_str = "Unknown"

    # ── Per-document TTL activation count (manual via ACTIVATE TTL) ──────────
    try:
        ttl_docs_active = col_bot3_backups.count_documents({"ttl_date": {"$exists": True}})
        ttl_docs_total  = col_bot3_backups.count_documents({})
        if ttl_docs_active == 0:
            ttl_docs_str = "None activated (use ACTIVATE TTL to schedule deletion)"
        else:
            ttl_docs_str = f"{ttl_docs_active}/{ttl_docs_total} snapshots scheduled for deletion"
    except Exception:
        ttl_docs_str = "Unknown"

    # ── Live Atlas storage stats (production DB) ──────────────────────────────
    try:
        _st   = db.command("dbStats")
        _d_mb = _st.get("dataSize",  0) / 1_048_576
        _i_mb = _st.get("indexSize", 0) / 1_048_576
        _used = _d_mb + _i_mb
        _pct  = round(_used / 512 * 100, 1)
        _fill = round(_pct / 5)
        _bar  = "█" * _fill + "░" * (20 - _fill)
        _risk = ("🔴 CRITICAL" if _pct > 90 else "🟠 HIGH" if _pct > 75 else "🟡 MODERATE" if _pct > 50 else "🟢 HEALTHY")
        storage_line = (
            f"  📊 <code>[{_bar}]</code> {_pct:.1f}% of 512MB M0  {_risk}\n"
            f"  📦 Data: {_d_mb:.2f}MB  🔖 Indexes: {_i_mb:.2f}MB  → <b>{_used:.2f}MB used</b>\n"
        )
    except Exception as _se:
        storage_line = f"  ⚠️ Storage check unavailable: {str(_se)[:60]}\n"

    report = (
        f"📊 <b>BACKUP STATUS — Bot 3</b>\n{'─'*28}\n\n"
        f"🗄️ <b>MSANodeDB (Production)</b>\n{prod_lines}"
        f"📊 Total live docs: <b>{total_prod:,}</b>\n\n"
        f"💾 <b>Atlas Storage (Live)</b>\n{storage_line}\n"
        f"🔐 <b>MSANodeBackups (Cluster)</b>\n"
        f"  📦 Snapshots stored: <b>{snap_count:,}</b>\n"
        f"  🕐 Last backup: <b>{last_bk_str}</b>\n"
        f"  🏷️ Type: <code>{last_bk_type}</code> | Docs: <code>{last_bk_docs}</code>\n"
        f"  🗃️ TTL Index: {'\u2705' if ttl_index_ok else '\u274c'} {ttl_index_str}\n"
        f"  ⏳ TTL Activated: {ttl_docs_str}\n\n"
        f"🔄 <b>Restore Snapshot</b>\n  {restore_status}\n\n"
        f"📜 <b>Backup History</b>\n  {history_count} event(s) logged\n\n"
        f"⏰ <b>Next Auto-Backup</b>\n"
        f"  📅 {next_run.strftime('%a %b %d, %Y')} at 23:59 UTC\n"
        f"  ⏳ In <b>{eta_str}</b>"
        + (" — <b>WEEKLY SUNDAY backup 🗓️</b>" if is_sunday else " (daily run)") + "\n\n"
        "🏠 <b>Deployment Note</b>\n"
        "  ☁️ Local disk: <i>N/A on Render (ephemeral)</i>\n"
        "  ✅ Cluster + GDrive = permanent backup layers\n"
    )
    try: await loading.delete()
    except Exception: pass
    # ── TTL-activated months list ──────────────────────────────────────────────
    ttl_months_text = ""
    try:
        all_snaps = list(col_bot3_backups.find({}, {"backup_date": 1, "ttl_date": 1}))
        ttl_chunks = {}
        for snap in all_snaps:
            bd = snap.get("backup_date")
            if not bd: continue
            mk = f"{bd.year}-{bd.month:02d}"
            ttl_chunks.setdefault(mk, {"total": 0, "ttl": 0, "month_name": bd.strftime("%B %Y")})
            ttl_chunks[mk]["total"] += 1
            if "ttl_date" in snap: ttl_chunks[mk]["ttl"] += 1
        if ttl_chunks:
            ttl_months_text = "\n🗑️ <b>90-Day TTL Status per Month:</b>\n"
            for mk in sorted(ttl_chunks.keys(), reverse=True):
                info = ttl_chunks[mk]
                ico  = "✅" if info["ttl"] == info["total"] else ("⚠️" if info["ttl"] > 0 else "❌")
                ttl_months_text += f"  {ico} {info['month_name']}: {info['ttl']}/{info['total']} active\n"
        else:
            ttl_months_text = "\n🗑️ <b>90-Day TTL:</b> No snapshots stored\n"
    except Exception:
        ttl_months_text = "\n🗑️ <b>TTL status:</b> ⚠️ Could not read\n"

    report = report.rstrip("\n") + ttl_months_text
    await message.answer(report, parse_mode="HTML", reply_markup=get_backup_menu())


@router.message(F.text.in_({"🗑️ RESET BACKUP DATA", "🗑️ RESET BACKUPS"}), StateFilter(None, BackupStates.viewing_backup_menu))
async def bot3_reset_backup_start(message: types.Message, state: FSMContext):
    """Step 1 — Safety gate + show erase options."""
    if not await check_authorization(message, "Reset Backup Data", "can_manage_admins"):
        return
    if not BACKUP_MONGO_URI:
        await message.answer(
            "🚫 <b>RESET BLOCKED</b>\n\n<code>BACKUP_MONGO_URI</code> is not set.\n"
            "Cannot safely erase backup data without a dedicated cluster URI.",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        )
        return
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 BOT 3 BACKUPS"), KeyboardButton(text="🗑️ ERASE ALL BACKUPS")],
        [KeyboardButton(text="🔙 BACK"), KeyboardButton(text="⬅️ MAIN MENU")]
    ], resize_keyboard=True)
    await state.set_state(Bot3BackupStates.reset_target_select)
    await message.answer(
        "🗑️ <b>RESET BACKUPS — Bot 3</b>\n"
        "─────────────────────────\n\n"
        "✅ <b>WILL erase from MSANodeBackups only:</b>\n"
        "  • <code>bot3_backups</code> (snapshots)\n"
        "  • <code>bot3_restore_data</code> (restore point)\n"
        "  • <code>bot3_backup_history</code> — if ERASE ALL\n\n"
        "🛡️ <b>Will NEVER touch:</b>\n"
        "  • <code>MSANodeDB</code> (Production) — completely separate\n\n"
        f"🔗 Backup: <code>{BACKUP_MONGO_URI[:40]}...</code>\n"
        f"🔗 Prod: <code>{MONGO_URI[:40]}...</code>\n\n"
        "Choose scope:",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(Bot3BackupStates.reset_target_select, ~F.text.startswith("/"))
async def bot3_reset_backup_target(message: types.Message, state: FSMContext):
    """Step 2 — Count records and request CONFIRM."""
    if not await check_authorization(message, "Reset Target", "can_manage_admins"):
        await state.clear(); return
    if message.text and message.text in ("🔙 BACK", "⬅️ MAIN MENU"):
        await state.clear()
        await message.answer("↩️ Returned to backup menu.", reply_markup=get_backup_menu()); return
    if message.text == "🤖 BOT 3 BACKUPS":
        target, label = "bot3", "Bot 3"
    elif message.text == "🗑️ ERASE ALL BACKUPS":
        target, label = "all", "ALL BACKUPS"
    else:
        await message.answer("Please choose one of the options above."); return

    try:
        if target == "all":
            all_cols = _bkp_db_b3.list_collection_names()
            col_lines = "\n".join(
                f"  • <code>{c}</code>: {_bkp_db_b3[c].count_documents({}):,} docs"
                for c in sorted(all_cols)
            ) or "  (already empty)"
            preview = f"🗑️ <b>ALL collections to erase:</b>\n{col_lines}"
        else:
            s_cnt = col_bot3_backups.count_documents({})
            r_cnt = col_bot3_restore_data.count_documents({})
            preview = (
                f"🗑️ <b>Will delete from MSANodeBackups:</b>\n"
                f"  • <code>bot3_backups</code>: {s_cnt:,} records\n"
                f"  • <code>bot3_restore_data</code>: {r_cnt} doc"
            )
    except Exception as e:
        await state.clear()
        await message.answer(f"⚠️ Cluster unreachable:\n<code>{str(e)[:150]}</code>", reply_markup=get_backup_menu(), parse_mode="HTML")
        return

    await state.update_data(b3_reset_target=target, b3_reset_label=label)
    await state.set_state(Bot3BackupStates.reset_confirm1)
    await message.answer(
        f"⚠️ <b>CONFIRM DELETION — Step 1 of 2</b>\n{'─'*28}\n\n{preview}\n\n"
        f"🛡️ <b>MSANodeDB (Production) = 100% untouched</b>\n\nType <b>CONFIRM</b> (all caps):",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="HTML"
    )


@router.message(Bot3BackupStates.reset_confirm1, ~F.text.startswith("/"))
async def bot3_reset_backup_confirm1(message: types.Message, state: FSMContext):
    """Step 3 — Must type CONFIRM."""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return
    if message.text != "CONFIRM":
        await message.answer("❌ Type exactly <b>CONFIRM</b> (all caps) or press ❌ CANCEL.", parse_mode="HTML"); return
    data = await state.get_data()
    label = data.get("b3_reset_label", "Selected")
    await state.set_state(Bot3BackupStates.reset_confirm2)
    await message.answer(
        f"🔴 <b>FINAL WARNING — Step 2 of 2</b>\n\n"
        f"Erasing <b>{label}</b> from <b>MSANodeBackups cluster</b>.\n"
        f"<b>MSANodeDB (Production) is NOT affected.</b>\n\n"
        f"Type <b>DELETE</b> (all caps) to execute:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="HTML"
    )


@router.message(Bot3BackupStates.reset_confirm2, ~F.text.startswith("/"))
async def bot3_reset_backup_confirm2(message: types.Message, state: FSMContext):
    """Step 4 — Execute erase on BACKUP cluster ONLY."""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_backup_menu()); return
    if message.text != "DELETE":
        await message.answer("❌ Type exactly <b>DELETE</b> (all caps) or press ❌ CANCEL.", parse_mode="HTML"); return

    data = await state.get_data()
    target = data.get("b3_reset_target")
    label  = data.get("b3_reset_label", "Selected")
    await state.clear()

    if not BACKUP_MONGO_URI:
        await message.answer("🚫 <b>ABORTED</b> — No backup cluster URI. No data deleted.", reply_markup=get_backup_menu(), parse_mode="HTML")
        return

    try:
        report_lines = []
        total_deleted = 0
        if target == "all":
            for col_name in sorted(_bkp_db_b3.list_collection_names()):
                res = _bkp_db_b3[col_name].delete_many({})
                report_lines.append(f"  • <code>{col_name}</code>: {res.deleted_count:,} deleted")
                total_deleted += res.deleted_count
        else:
            r1 = col_bot3_backups.delete_many({})
            r2 = col_bot3_restore_data.delete_many({})
            report_lines.append(f"  • <code>bot3_backups</code>: {r1.deleted_count:,} deleted")
            report_lines.append(f"  • <code>bot3_restore_data</code>: {r2.deleted_count} deleted")
            total_deleted = r1.deleted_count + r2.deleted_count

        await message.answer(
            f"✅ <b>BACKUP DATA ERASED — {label}</b>\n{'─'*28}\n\n"
            + "\n".join(report_lines) + f"\n\n📊 <b>Total: {total_deleted:,} docs deleted</b>\n\n"
            "🛡️ <code>MSANodeDB</code> (Production) — 100% intact",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        )
        logger.warning(f"🗑️ Bot3 RESET BACKUP executed: {label} — {total_deleted} docs by {message.from_user.id}")
    except Exception as e:
        await message.answer(
            f"❌ <b>Reset error:</b>\n<code>{str(e)[:300]}</code>\n\nProduction data NOT touched.",
            reply_markup=get_backup_menu(), parse_mode="HTML"
        )


@router.message(F.text == "💾 BACKUP DATA", StateFilter(None, BackupStates.viewing_backup_menu))
async def backup_menu_handler(message: types.Message, state: FSMContext):
    """Show backup menu"""
    if not await check_authorization(message, "Backup Menu", "can_manage_admins"):
        return
    await state.set_state(BackupStates.viewing_backup_menu)
    await message.answer(
        "💾 <b>BACKUP &amp; RESTORE — Bot 3</b>\n\n"
        "💾 <b>DOWNLOAD BACKUP</b> — Cluster snapshot → select index → ZIP or JSON\n"
        "📤 <b>UPLOAD BACKUP</b> — Restore into Main DB or Backup cluster\n"
        "☁️ <b>GDRIVE SYSTEM</b> — Index pick → full-month TTL detection → upload\n"
        "📊 <b>BACKUP STATUS</b> — Live prod + cluster stats, TTL &amp; ETA\n"
        "📜 <b>HISTORY</b> — Paginated cluster event log (auto prev/next)\n"
        "⏳ <b>ACTIVATE TTL</b> — Toggle 90-day TTL policies per month\n"
        "🗑️ <b>RESET BACKUP DATA</b> — Wipe MSANodeBackups only (prod untouched)\n\n"
        "Auto-backup: <b>23:59 UTC</b> daily → <b>MSANodeBackups cluster</b>",
        reply_markup=get_backup_menu(),
        parse_mode="HTML"
    )

