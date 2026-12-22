"""Bot 3 module: `bot3.handlers.diagnosis_analytics`."""
import html as _html
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import timedelta
import asyncio
import os
import psutil
import re
import sys

from bot3.config import BOT_TOKEN, MASTER_ADMIN_ID, MONGO_URI, bot, logger, now_local
from bot3.database import client, col_admins, col_backups, col_bot3_backups, col_ig_content, col_live_logs, col_logs, col_pdfs, col_rewards, col_settings, db
from bot3.services.backup_engine import create_backup_file
from bot3.services.core_services import AnalyticsStates, IGAffiliateDeleteStates, IGAffiliateEditStates, IGAffiliateStates, check_authorization, check_authorization_user, ensure_pdf_codes, ensure_unique_msa_code_index, generate_unique_pdf_start_code, get_analytics_menu, get_cancel_keyboard, get_ig_affiliate_menu, get_ig_menu, health_monitor, log_to_terminal, log_user_action, randomize_non_4_digit_msa_codes, repair_missing_duplicate_msa_codes, send_chunked_message, send_ig_list_view, split_text_chunks
from bot3.services.once import claim_once

router = Router(name="bot3_diagnosis_analytics")

def get_diagnosis_nav_keyboard(page: int, total_pages: int) -> ReplyKeyboardMarkup:
    """Reply keyboard for diagnosis long-report pagination."""
    row = []
    if page > 0:
        row.append(KeyboardButton(text="⬅️ PREV_DIAG"))
    if page < total_pages - 1:
        row.append(KeyboardButton(text="➡️ NEXT_DIAG"))
    keyboard = []
    if row:
        keyboard.append(row)
    keyboard.append([KeyboardButton(text="⬅️ BACK TO ANALYTICS")])
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


@router.message(F.text == "🩺 DIAGNOSIS")
async def diagnosis_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "System Diagnosis", "can_diagnosis"):
        return
    """Comprehensive System Health Check & Diagnosis"""
    status_msg = await message.answer("🔍 <b>Running Complete System Diagnosis...</b>\n\n⏳ This may take a moment...", parse_mode="HTML")
    
    issues = []
    warnings = []
    checks_passed = 0
    total_checks = 0
    
    # --- 1. DATABASE CONNECTION CHECK ---
    total_checks += 1
    try:
        start_t = now_local()
        client.admin.command('ping')
        ping_ms = (now_local() - start_t).microseconds / 1000
        
        if ping_ms > 100:
            warnings.append(f"⚠️ Database latency high: {ping_ms:.1f}ms (&gt;100ms)")
        else:
            checks_passed += 1
            
        # Test write operation
        test_doc = {"test": True, "timestamp": now_local()}
        col_logs.insert_one(test_doc)
        col_logs.delete_one({"_id": test_doc["_id"]})
        checks_passed += 1
        total_checks += 1
        
    except Exception as e:
        issues.append(f"❌ Database Connection: {str(e)}")
        total_checks += 1
    
    # --- 2. COLLECTION INTEGRITY CHECK ---
    collections_to_check = {
        "bot3_pdfs": col_pdfs,
        "bot3_ig_content": col_ig_content,
        "bot3_logs": col_logs,
        "bot3_settings": col_settings
    }
    
    for coll_name, coll in collections_to_check.items():
        total_checks += 1
        try:
            count = coll.count_documents({})
            if count >= 0:
                checks_passed += 1
        except Exception as e:
            issues.append(f"❌ Collection '{coll_name}': {str(e)}")
    
    # --- 3. DATA INTEGRITY CHECK ---
    total_checks += 1
    try:
        # Check PDFs for missing critical fields
        pdfs_no_index = col_pdfs.count_documents({"index": {"$exists": False}})
        pdfs_no_name = col_pdfs.count_documents({"name": {"$exists": False}})
        pdfs_no_link = col_pdfs.count_documents({"link": {"$exists": False}})
        
        if pdfs_no_index > 0:
            issues.append(f"❌ {pdfs_no_index} PDFs missing 'index' field")
        if pdfs_no_name > 0:
            issues.append(f"❌ {pdfs_no_name} PDFs missing 'name' field")
        if pdfs_no_link > 0:
            issues.append(f"❌ {pdfs_no_link} PDFs missing 'link' field")
            
        if pdfs_no_index == 0 and pdfs_no_name == 0 and pdfs_no_link == 0:
            checks_passed += 1
            
    except Exception as e:
        issues.append(f"❌ Data Integrity Check: {str(e)}")
    
    # --- 4. DUPLICATE DETECTION ---
    total_checks += 1
    try:
        migrated_legacy_msa = await asyncio.to_thread(randomize_non_4_digit_msa_codes)
        if migrated_legacy_msa > 0:
            warnings.append(f"ℹ️ Migrated {migrated_legacy_msa} non-4-digit MSA code(s) to strict random MSA1234 format")

        repaired_msa = await asyncio.to_thread(repair_missing_duplicate_msa_codes)
        await asyncio.to_thread(ensure_unique_msa_code_index)
        if repaired_msa > 0:
            warnings.append(f"ℹ️ Auto-repaired {repaired_msa} invalid/duplicate MSA code(s)")

        # Check for duplicate MSA codes
        pipeline = [
            {"$match": {"msa_code": {"$exists": True, "$nin": [None, ""]}}},
            {"$group": {"_id": "$msa_code", "count": {"$sum": 1}}},
            {"$match": {"count": {"$gt": 1}}}
        ]
        duplicates = list(col_pdfs.aggregate(pipeline))
        
        if len(duplicates) > 0:
            issues.append(f"❌ Found {len(duplicates)} duplicate MSA codes")
            for dup in duplicates[:3]:  # Show first 3
                issues.append(f"   • Code '{dup['_id']}' used {dup['count']} times")
        else:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Duplicate Check: {str(e)}")
    
    # --- 5. INDEX VERIFICATION ---
    total_checks += 1
    try:
        required_indexes = {
            "pdf_index_unique": (col_pdfs, "index", {"unique": True, "name": "pdf_index_unique"}),
            "pdf_created_at": (col_pdfs, "created_at", {"name": "pdf_created_at"}),
            "pdf_msa_code": (col_pdfs, "msa_code", {"sparse": True, "name": "pdf_msa_code"}),
        }

        current_names = [idx["name"] for idx in col_pdfs.list_indexes()]
        missing_indexes = [name for name in required_indexes if name not in current_names]

        if missing_indexes:
            created = []
            failed = []
            for idx_name in missing_indexes:
                coll, key_spec, kwargs = required_indexes[idx_name]
                try:
                    coll.create_index(key_spec, **kwargs)
                    created.append(idx_name)
                except Exception as ie:
                    failed.append(f"{idx_name} ({ie})")

            if created:
                warnings.append(f"ℹ️ Auto-created missing indexes: {', '.join(created)}")

            current_names = [idx["name"] for idx in col_pdfs.list_indexes()]
            still_missing = [name for name in required_indexes if name not in current_names]
            if still_missing:
                warnings.append(f"⚠️ Named indexes still missing: {', '.join(still_missing)}")
            if failed:
                warnings.append(f"⚠️ Index create errors: {len(failed)}")

        checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Index Check: {str(e)}")
    
    # --- 6. STORAGE CHECK ---
    total_checks += 1
    try:
        db_stats    = db.command("dbStats")
        data_mb     = db_stats.get("dataSize",  0) / (1024 * 1024)
        index_mb    = db_stats.get("indexSize", 0) / (1024 * 1024)
        storage_limit = 512  # MB (Atlas M0 cap)
        # Atlas M0: totalSize/fsTotalSize are always 0. Use dataSize+indexSize (real values).
        used_mb = data_mb + index_mb

        if used_mb > storage_limit * 0.9:
            issues.append(f"❌ Database nearly full: {used_mb:.2f}MB / {storage_limit}MB ({used_mb/storage_limit*100:.1f}%)")
        elif used_mb > storage_limit * 0.7:
            warnings.append(f"⚠️ Database usage high: {used_mb:.2f}MB / {storage_limit}MB ({used_mb/storage_limit*100:.1f}%)")
        else:
            checks_passed += 1

    except Exception as e:
        warnings.append(f"⚠️ Storage Check: {str(e)}")
    
    # --- 7. FILE SYSTEM CHECK ---
    total_checks += 1
    try:
        log_file = "logs/bot3.log"
        if os.path.exists(log_file):
            log_size = os.path.getsize(log_file) / (1024 * 1024)  # MB
            if log_size > 100:
                warnings.append(f"⚠️ Log file large: {log_size:.2f}MB (consider rotation)")
            else:
                checks_passed += 1
        else:
            warnings.append("⚠️ Log file not found")
            
    except Exception as e:
        warnings.append(f"⚠️ File System Check: {str(e)}")
    
    # --- 8. SYSTEM RESOURCES CHECK ---
    total_checks += 1
    try:
        cpu_percent = psutil.cpu_percent(interval=0.5)
        memory = psutil.Process().memory_info()
        memory_mb = memory.rss / (1024 * 1024)
        
        if cpu_percent > 80:
            warnings.append(f"⚠️ High CPU usage: {cpu_percent:.1f}%")
        if memory_mb > 500:
            warnings.append(f"⚠️ High memory usage: {memory_mb:.2f}MB")
            
        if cpu_percent <= 80 and memory_mb <= 500:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Resource Check: {str(e)}")
    
    # --- 9. CONFIGURATION CHECK ---
    total_checks += 1
    try:
        config_ok = True
        if not BOT_TOKEN:
            issues.append("❌ BOT_TOKEN not configured")
            config_ok = False
        if not MONGO_URI:
            issues.append("❌ MONGO_URI not configured")
            config_ok = False
        if not MASTER_ADMIN_ID or MASTER_ADMIN_ID == 0:
            warnings.append("⚠️ MASTER_ADMIN_ID not configured")
            config_ok = False
            
        if config_ok:
            checks_passed += 1
            
    except Exception as e:
        issues.append(f"❌ Config Check: {str(e)}")
    
    # --- 10. DATA CONSISTENCY CHECK ---
    total_checks += 1
    try:
        # Check for orphaned data
        total_pdfs = col_pdfs.count_documents({})
        _ = col_pdfs.count_documents({"msa_code": {"$exists": True, "$nin": [None, ""]}})
        
        # Verify index sequence
        if total_pdfs > 0:
            highest_index = col_pdfs.find_one(sort=[("index", -1)])
            if highest_index:
                expected_max = highest_index.get("index", 0)
                if expected_max > total_pdfs + 100:  # Allow some gaps
                    warnings.append(f"⚠️ Index gaps detected (max: {expected_max}, count: {total_pdfs})")
                else:
                    checks_passed += 1
        else:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Consistency Check: {str(e)}")
    
    # --- 11. CLICK TRACKING FIELDS CHECK ---
    total_checks += 1
    try:
        # Auto-fill missing tracking fields live.
        click_defaults = {
            "clicks": 0,
            "affiliate_clicks": 0,
            "ig_start_clicks": 0,
            "yt_start_clicks": 0,
            "yt_code_clicks": 0,
            "last_clicked_at": None,
            "last_affiliate_click": None,
            "last_ig_click": None,
            "last_yt_click": None,
            "last_yt_code_click": None,
        }
        click_missing_query = {
            "$or": [{k: {"$exists": False}} for k in click_defaults.keys()]
        }
        fix_res = col_pdfs.update_many(click_missing_query, {"$set": click_defaults})
        if fix_res.modified_count > 0:
            warnings.append(f"ℹ️ Auto-filled click tracking fields for {fix_res.modified_count} PDF(s)")

        remaining_missing = col_pdfs.count_documents(click_missing_query)
        if remaining_missing > 0:
            warnings.append(f"⚠️ {remaining_missing} PDFs still missing click tracking fields")
        else:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Click Tracking Check: {str(e)}")
    
    # --- 12. DEEP LINK START CODES CHECK ---
    total_checks += 1
    try:
        missing_code_query = {
            "$or": [
                {"ig_start_code": {"$exists": False}},
                {"ig_start_code": None},
                {"ig_start_code": ""},
                {"yt_start_code": {"$exists": False}},
                {"yt_start_code": None},
                {"yt_start_code": ""},
            ]
        }
        missing_docs = list(col_pdfs.find(missing_code_query, {"_id": 1, "ig_start_code": 1, "yt_start_code": 1}))
        if missing_docs:
            for pdf_doc in missing_docs:
                await ensure_pdf_codes(pdf_doc)
            warnings.append(f"ℹ️ Auto-generated deep-link codes for {len(missing_docs)} PDF(s)")

        # Repair duplicate start codes by reassigning all but one occurrence per duplicate value.
        repaired_ig_dups = 0
        repaired_yt_dups = 0
        for field_name, is_alpha in (("ig_start_code", True), ("yt_start_code", False)):
            dup_pipeline = [
                {"$match": {field_name: {"$exists": True, "$nin": [None, ""]}}},
                {"$group": {"_id": f"${field_name}", "ids": {"$push": "$_id"}, "count": {"$sum": 1}}},
                {"$match": {"count": {"$gt": 1}}},
            ]
            dup_docs = list(col_pdfs.aggregate(dup_pipeline))
            for dup in dup_docs:
                for dup_id in dup["ids"][1:]:
                    new_code = generate_unique_pdf_start_code(field_name, length=8, alphanumeric=is_alpha)
                    col_pdfs.update_one({"_id": dup_id}, {"$set": {field_name: new_code}})
                    if field_name == "ig_start_code":
                        repaired_ig_dups += 1
                    else:
                        repaired_yt_dups += 1

        if repaired_ig_dups > 0:
            warnings.append(f"ℹ️ Repaired {repaired_ig_dups} duplicate IG start code assignment(s)")
        if repaired_yt_dups > 0:
            warnings.append(f"ℹ️ Repaired {repaired_yt_dups} duplicate YT start code assignment(s)")

        pdfs_no_ig_code = col_pdfs.count_documents({"$or": [{"ig_start_code": {"$exists": False}}, {"ig_start_code": None}, {"ig_start_code": ""}]})
        pdfs_no_yt_code = col_pdfs.count_documents({"$or": [{"yt_start_code": {"$exists": False}}, {"yt_start_code": None}, {"yt_start_code": ""}]})

        dup_ig_codes = list(col_pdfs.aggregate([
            {"$match": {"ig_start_code": {"$exists": True, "$nin": [None, ""]}}},
            {"$group": {"_id": "$ig_start_code", "count": {"$sum": 1}}},
            {"$match": {"count": {"$gt": 1}}},
        ]))
        dup_yt_codes = list(col_pdfs.aggregate([
            {"$match": {"yt_start_code": {"$exists": True, "$nin": [None, ""]}}},
            {"$group": {"_id": "$yt_start_code", "count": {"$sum": 1}}},
            {"$match": {"count": {"$gt": 1}}},
        ]))

        if pdfs_no_ig_code > 0 or pdfs_no_yt_code > 0:
            warnings.append(f"⚠️ {max(pdfs_no_ig_code, pdfs_no_yt_code)} PDFs still missing deep link codes")
        if len(dup_ig_codes) > 0:
            issues.append(f"❌ Found {len(dup_ig_codes)} duplicate IG start codes")
        if len(dup_yt_codes) > 0:
            issues.append(f"❌ Found {len(dup_yt_codes)} duplicate YT start codes")

        if pdfs_no_ig_code == 0 and pdfs_no_yt_code == 0 and len(dup_ig_codes) == 0 and len(dup_yt_codes) == 0:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Deep Link Codes Check: {str(e)}")
    
    # --- 13. IG CONTENT VALIDATION ---
    total_checks += 1
    try:
        _ = col_ig_content.count_documents({})
        
        # Check for missing critical IG fields
        ig_no_cc = col_ig_content.count_documents({"cc_code": {"$exists": False}})
        ig_no_name = col_ig_content.count_documents({"name": {"$exists": False}})
        ig_no_start_code = col_ig_content.count_documents({"start_code": {"$exists": False}})
        
        # Check for duplicate CC codes
        cc_code_pipeline = [
            {"$match": {"cc_code": {"$exists": True, "$nin": [None, ""]}}},
            {"$group": {"_id": "$cc_code", "count": {"$sum": 1}}},
            {"$match": {"count": {"$gt": 1}}}
        ]
        dup_cc_codes = list(col_ig_content.aggregate(cc_code_pipeline))
        
        if ig_no_cc > 0 or ig_no_name > 0 or ig_no_start_code > 0:
            issues.append(f"❌ {max(ig_no_cc, ig_no_name, ig_no_start_code)} IG items missing critical fields")
        if len(dup_cc_codes) > 0:
            issues.append(f"❌ Found {len(dup_cc_codes)} duplicate CC codes in IG content")
            
        if ig_no_cc == 0 and ig_no_name == 0 and ig_no_start_code == 0 and len(dup_cc_codes) == 0:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ IG Content Check: {str(e)}")
    
    # --- 14. AFFILIATE LINK INTEGRITY ---
    total_checks += 1
    try:
        # Count PDFs with affiliate links
        _ = col_pdfs.count_documents({"affiliate_link": {"$exists": True, "$nin": [None, ""]}})
        _ = col_ig_content.count_documents({"affiliate_link": {"$exists": True, "$nin": [None, ""]}})
        
        # Check for broken/invalid affiliate URLs
        pdfs_invalid_aff = 0
        for pdf in col_pdfs.find({"affiliate_link": {"$exists": True, "$nin": [None, ""]}}, {"affiliate_link": 1}):
            aff_link = pdf.get("affiliate_link", "")
            if not aff_link.startswith("http://") and not aff_link.startswith("https://"):
                pdfs_invalid_aff += 1
        
        if pdfs_invalid_aff > 0:
            warnings.append(f"⚠️ {pdfs_invalid_aff} PDFs have invalid affiliate URL format")
        else:
            checks_passed += 1
            
    except Exception as e:
        warnings.append(f"⚠️ Affiliate Links Check: {str(e)}")

    # --- 15. ADMIN STATUS CHECK ---
    total_checks += 1
    try:
        total_admins = col_admins.count_documents({})
        active_admins = col_admins.count_documents({"is_locked": False})
        locked_admins = col_admins.count_documents({"is_locked": True})
        if total_admins == 0:
            warnings.append("⚠️ No admins configured (only master admin has access)")
        else:
            checks_passed += 1
        # summarize in report as info
        extra_admin_info = f"👥 Admins: {total_admins} total — {active_admins} active, {locked_admins} locked"
        warnings.append(f"ℹ️ {extra_admin_info}")  # informational, not a warning
    except Exception as e:
        warnings.append(f"⚠️ Admin Check: {str(e)}")

    # --- 16. BACKUP HEALTH CHECK ---
    total_checks += 1
    try:
        # Check dedicated MSANodeBackups cluster first, then legacy primary DB metadata
        last_backup = None
        try:
            last_backup = col_bot3_backups.find_one(sort=[("backup_date", -1)])
        except Exception:
            pass
        if not last_backup:
            last_backup = col_backups.find_one(sort=[("created_at", -1)])
        if last_backup:
            last_bk_time = last_backup.get("backup_date") or last_backup.get("created_at")
            if not last_bk_time:
                obj_id = last_backup.get("_id")
                if hasattr(obj_id, "generation_time"):
                    inferred_time = obj_id.generation_time.replace(tzinfo=None)
                    col_backups.update_one({"_id": obj_id}, {"$set": {"created_at": inferred_time}})
                    last_bk_time = inferred_time
                    warnings.append("ℹ️ Auto-filled missing backup timestamp from record metadata")
            if last_bk_time:
                delta = now_local() - last_bk_time
                days_ago = delta.days
                if days_ago > 35:
                    warnings.append(f"⚠️ Last backup was {days_ago} days ago — consider creating a new backup")
                else:
                    checks_passed += 1
                bk_time_str = last_bk_time.strftime("%b %d, %Y  %I:%M %p") if hasattr(last_bk_time, 'strftime') else str(last_bk_time)
                warnings.append(f"ℹ️ Last backup: {bk_time_str} "
                                 f"({last_backup.get('filename', 'unknown')}, "
                                 f"{last_backup.get('file_size_mb', 0):.2f} MB)")
            else:
                warnings.append("⚠️ Last backup has no timestamp")
        else:
            warnings.append("⚠️ No backups found — create a backup via 💾 BACKUP DATA")
    except Exception as e:
        warnings.append(f"⚠️ Backup Health Check: {str(e)}")

    # --- 17. USER SOURCE TRACKING CHECK ---
    total_checks += 1
    try:
        tracking_col = db["bot2_user_tracking"]
        tracked_total = tracking_col.count_documents({})
        with_source = tracking_col.count_documents({"source": {"$exists": True}})
        dedup_col = db["bot3_user_activity"]
        dedup_records = dedup_col.count_documents({})

        source_pipeline = [
            {"$group": {"_id": "$source", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}}
        ]
        source_dist = {doc["_id"]: doc["count"] for doc in tracking_col.aggregate(source_pipeline)}
        src_summary = ", ".join([f"{k}: {v}" for k, v in source_dist.items()]) if source_dist else "none"

        checks_passed += 1
        warnings.append(
            f"ℹ️ Source tracking: {tracked_total} users tracked, {with_source} with source locked. "
            f"Distribution: [{src_summary}]. Dedup records: {dedup_records:,}"
        )
    except Exception as e:
        warnings.append(f"⚠️ Source Tracking Check: {str(e)}")

    
    # --- GENERATE REPORT ---
    health_score = (checks_passed / total_checks * 100) if total_checks > 0 else 0
    
    # Determine health status
    if health_score >= 95 and len(issues) == 0:
        status_emoji = "🟢"
        status_text = "EXCELLENT"
        status_msg_text = "All systems operating perfectly!"
    elif health_score >= 80 and len(issues) == 0:
        status_emoji = "🟡"
        status_text = "GOOD"
        status_msg_text = "System healthy with minor warnings"
    elif health_score >= 60:
        status_emoji = "🟠"
        status_text = "FAIR"
        status_msg_text = "Some issues detected, review recommended"
    else:
        status_emoji = "🔴"
        status_text = "CRITICAL"
        status_msg_text = "Immediate attention required!"
    
    # Build detailed report
    report = f"""
🩺 <b>SYSTEM DIAGNOSIS REPORT</b>
━━━━━━━━━━━━━━━━━━━━━━━━

{status_emoji} <b>HEALTH STATUS: {status_text}</b>
{status_msg_text}

<b>📊 CHECKS SUMMARY</b>
• Total Checks: <code>{total_checks}</code>
• Passed: <code>{checks_passed}</code> ✅
• Warnings: <code>{len(warnings)}</code> ⚠️
• Critical: <code>{len(issues)}</code> ❌

<b>🎯 HEALTH SCORE</b>
{status_emoji} <b>{health_score:.1f}%</b>
"""

    # Add critical issues
    if issues:
        report += "\n<b>❌ CRITICAL ISSUES:</b>\n"
        for issue in issues:
            report += f"{issue}\n"
    
    # Add warnings
    if warnings:
        report += "\n<b>⚠️ WARNINGS:</b>\n"
        for warning in warnings[:5]:  # Limit to 5
            report += f"{warning}\n"
        if len(warnings) > 5:
            report += f"<i>...and {len(warnings) - 5} more warnings</i>\n"
    
    # Add all clear message
    if not issues and not warnings:
        report += "\n<b>✅ ALL CHECKS PASSED</b>\n"
        report += "• Database: Healthy\n"
        report += "• Collections: Valid\n"
        report += "• Data Integrity: Perfect\n"
        report += "• No Duplicates: Verified\n"
        report += "• Indexes: Optimal\n"
        report += "• Storage: Sufficient\n"
        report += "• Logs: Normal\n"
        report += "• Resources: Optimal\n"
        report += "• Configuration: Complete\n"
        report += "• Consistency: Validated\n"
        report += "\n🎉 <b>System is running flawlessly!</b>\n"
    
    # Add recommendations
    # Add recommendations (ignoring informational ℹ️ messages)
    real_warnings = [w for w in warnings if not str(w).startswith("ℹ️")]
    recs = ""
    if len(issues) > 0:
        recs += "• Address critical issues immediately\n"
    if any("duplicate" in str(w).lower() for w in real_warnings + issues):
        recs += "• Run duplicate cleanup\n"
    if any("storage" in str(w).lower() or "database" in str(w).lower() for w in real_warnings):
        recs += "• Consider archiving old data\n"
    if any("log" in str(w).lower() for w in real_warnings):
        recs += "• Rotate log files\n"
    if any("index" in str(w).lower() and "rebuilt" not in str(w).lower() for w in real_warnings):
        recs += "• Rebuild database indexes\n"

    if recs:
        report += "\n<b>💡 RECOMMENDATIONS:</b>\n" + recs
    
    report += "\n━━━━━━━━━━━━━━━━━━━━━━━━\n"
    report += f"<i>Diagnostic completed at {now_local().strftime('%I:%M:%S %p')}</i>"

    diag_pages = split_text_chunks(report, chunk_size=3800)
    if len(diag_pages) == 1:
        await state.update_data(diagnosis_pages=[], diagnosis_page=0)
        await status_msg.edit_text(diag_pages[0], parse_mode="HTML")
    else:
        await state.update_data(diagnosis_pages=diag_pages, diagnosis_page=0)
        try:
            await status_msg.delete()
        except Exception:
            pass
        await message.answer(
            diag_pages[0],
            parse_mode="HTML",
            reply_markup=get_diagnosis_nav_keyboard(0, len(diag_pages)),
        )

    log_user_action(message.from_user, "Ran System Diagnosis", f"Score: {health_score:.1f}%")


@router.message(F.text == "➡️ NEXT_DIAG")
async def diagnosis_next_page_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "diagnosis_next_page_handler", "can_diagnosis"):
        return
    data = await state.get_data()
    pages = data.get("diagnosis_pages") or []
    if not pages:
        return

    page = int(data.get("diagnosis_page", 0))
    page = min(page + 1, len(pages) - 1)
    await state.update_data(diagnosis_page=page)
    await message.answer(
        pages[page],
        reply_markup=get_diagnosis_nav_keyboard(page, len(pages)),
        parse_mode="HTML",
    )


@router.message(F.text == "⬅️ PREV_DIAG")
async def diagnosis_prev_page_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "diagnosis_prev_page_handler", "can_diagnosis"):
        return
    data = await state.get_data()
    pages = data.get("diagnosis_pages") or []
    if not pages:
        return

    page = int(data.get("diagnosis_page", 0))
    page = max(page - 1, 0)
    await state.update_data(diagnosis_page=page)
    await message.answer(
        pages[page],
        reply_markup=get_diagnosis_nav_keyboard(page, len(pages)),
        parse_mode="HTML",
    )


def get_recent_logs(lines_count=30):
    """Refactored log reader"""
    # Logs are written to logs/bot3.log by the RotatingFileHandler
    log_file = "logs/bot3.log"
    if not os.path.exists(log_file):
        # Fallback: try Render's stdout capture via /proc/1/fd/1 is not readable,
        # so we read from the rotating log file only.
        return "⚠️ No logs found yet. (Log file not created - bot may have just started)"
    try:
        with open(log_file, "r", encoding="utf-8") as f:
            lines = f.readlines()
            content = "".join(lines[-lines_count:])
            if len(content) > 3500:
                content = content[-3500:]
                content = "..." + content
            return _html.escape(content) if content.strip() else "No recent logs."
    except Exception as e:
        return f"Error reading logs: {e}"


@router.message(F.text == "🖥️ TERMINAL")
async def terminal_handler(message: types.Message):
    if not await check_authorization(message, "Terminal", "can_terminal"):
        return
    log_user_action(message.from_user, "Viewed Terminal")

    user        = message.from_user
    user_name   = user.full_name or str(user.id)
    username    = f"@{user.username}" if user.username else f"ID:{user.id}"
    now_str     = now_local().strftime("%b %d, %Y  %I:%M:%S %p")
    uptime_raw  = now_local() - health_monitor.system_metrics["uptime_start"]
    h3 = int(uptime_raw.total_seconds() // 3600)
    m3 = int((uptime_raw.total_seconds() % 3600) // 60)
    started_str = health_monitor.system_metrics["uptime_start"].strftime("%b %d, %Y  %I:%M:%S %p")

    # Build live action log from MongoDB (bot3 entries)
    live_log_lines = []
    live_log_count = 0
    try:
        docs = list(col_live_logs.find({"bot": "bot3"}, {"_id": 0}).sort("created_at", -1).limit(40))
        live_log_count = col_live_logs.count_documents({"bot": "bot3"})
        docs.reverse()
        for doc in docs:
            raw_ca = doc.get("created_at")
            ts = raw_ca.strftime('%b %d  %I:%M:%S %p') if raw_ca and hasattr(raw_ca, "strftime") else doc.get("timestamp", "??")
            action  = doc.get("action", "")
            detail  = doc.get("details", "")
            uid     = doc.get("user_id", "")
            uname   = doc.get("user_name", "")
            parts = []
            if uname: parts.append(str(uname))
            if uid:   parts.append(f"ID:{uid}")
            tag = (" [" + " | ".join(parts) + "]") if parts else ""
            line = f"[{ts}]{tag} {action}" + (f" > {detail}" if detail else "")
            live_log_lines.append(line)
    except Exception:
        pass

    live_logs_text = "\n".join(live_log_lines) if live_log_lines else ">> NO LIVE LOGS YET..."
    sys_logs = get_recent_logs(lines_count=20)

    header = (
        f"🖥️ <b>BOT 3 — LIVE TERMINAL</b>\n"
        f"<code>"
        f"Triggered by : {user_name} ({username})\n"
        f"User ID      : {user.id}\n"
        f"Time         : {now_str}\n"
        f"Bot 3 Started: {started_str}\n"
        f"Bot 3 Uptime : {h3}h {m3}m\n"
        f"Live DB Logs : {live_log_count} entries\n"
        f"Format       : [Date  Time] [Name|ID] Action > Detail\n"
        f"{'━'*42}\n"
        f"</code>"
    )
    text = (
        header
        + "\n<b>📋 LIVE ACTION LOG (MongoDB):</b>\n"
        + f"<pre>{live_logs_text}</pre>"
        + "\n<b>🖥️ SYSTEM LOG (Process):</b>\n"
        + f"<pre><code>{sys_logs}</code></pre>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔄 REFRESH", callback_data="refresh_terminal")]])
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "refresh_terminal")
async def refresh_terminal_callback(callback: types.CallbackQuery):
    if not await check_authorization_user(callback.from_user, callback.message, "Refresh Terminal", "can_terminal"):
         await callback.answer("⛔ Access Denied", show_alert=True)
         return

    user        = callback.from_user
    user_name   = user.full_name or str(user.id)
    username    = f"@{user.username}" if user.username else f"ID:{user.id}"
    now_str     = now_local().strftime("%b %d, %Y  %I:%M:%S %p")
    uptime_raw  = now_local() - health_monitor.system_metrics["uptime_start"]
    h3 = int(uptime_raw.total_seconds() // 3600)
    m3 = int((uptime_raw.total_seconds() % 3600) // 60)
    started_str = health_monitor.system_metrics["uptime_start"].strftime("%b %d, %Y  %I:%M:%S %p")

    live_log_lines = []
    live_log_count = 0
    try:
        docs = list(col_live_logs.find({"bot": "bot3"}, {"_id": 0}).sort("created_at", -1).limit(40))
        live_log_count = col_live_logs.count_documents({"bot": "bot3"})
        docs.reverse()
        for doc in docs:
            raw_ca = doc.get("created_at")
            ts = raw_ca.strftime('%b %d  %I:%M:%S %p') if raw_ca and hasattr(raw_ca, "strftime") else doc.get("timestamp", "??")
            action  = doc.get("action", "")
            detail  = doc.get("details", "")
            uid     = doc.get("user_id", "")
            uname   = doc.get("user_name", "")
            parts = []
            if uname: parts.append(str(uname))
            if uid:   parts.append(f"ID:{uid}")
            tag = (" [" + " | ".join(parts) + "]") if parts else ""
            line = f"[{ts}]{tag} {action}" + (f" > {detail}" if detail else "")
            live_log_lines.append(line)
    except Exception:
        pass

    live_logs_text = "\n".join(live_log_lines) if live_log_lines else ">> NO LIVE LOGS YET..."
    sys_logs = get_recent_logs(lines_count=20)

    header = (
        f"🖥️ <b>BOT 3 — LIVE TERMINAL</b>\n"
        f"<code>"
        f"Refreshed by : {user_name} ({username})\n"
        f"User ID      : {user.id}\n"
        f"Time         : {now_str}\n"
        f"Bot 3 Started: {started_str}\n"
        f"Bot 3 Uptime : {h3}h {m3}m\n"
        f"Live DB Logs : {live_log_count} entries\n"
        f"Format       : [Date  Time] [Name|ID] Action > Detail\n"
        f"{'━'*42}\n"
        f"</code>"
    )
    text = (
        header
        + "\n<b>📋 LIVE ACTION LOG (MongoDB):</b>\n"
        + f"<pre>{live_logs_text}</pre>"
        + "\n<b>🖥️ SYSTEM LOG (Process):</b>\n"
        + f"<pre><code>{sys_logs}</code></pre>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔄 REFRESH", callback_data="refresh_terminal")]])
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer("Refreshed ✅")


GUIDE_PAGES = [
    # ── PAGE 1 ── Overview + Main Menu buttons
    (
        "📚 <b>BOT 3 — COMPLETE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📄 *Page 1 / 4 — Overview & Main Menu*\n\n"

        "🤖 <b>WHAT IS BOT 3?</b>\n"
        "Bot 3 is the <b>content management & analytics hub</b>.\n"
        "It stores PDFs, IG content, affiliate links, YT links, and\n"
        "generates unique tracking links for Bot 1 users.\n\n"

        "🏠 <b>MAIN MENU BUTTONS</b>\n"
        "┌─────────────────────────────\n"
        "│ 📋 LIST       — Browse all stored content\n"
        "│ ➕ ADD        — Add new content (PDF/IG/YT/Code)\n"
        "│ 🔍 SEARCH     — Search content by keyword/code\n"
        "│ 🔗 LINKS      — Generate & view tracking links\n"
        "│ 📊 ANALYTICS  — View click stats & performance\n"
        "│ 🩺 DIAGNOSIS  — System health & DB diagnostics\n"
        "│ 🖥️ TERMINAL    — Run shell commands (Master only)\n"
        "│ 💾 BACKUP DATA — Export/backup the database\n"
        "│ 👥 ADMINS     — Manage admin accounts\n"
        "│ 📚 BOT GUIDE  — This guide\n"
        "└─────────────────────────────\n\n"

        "🔐 <b>ACCESS LEVELS</b>\n"
        "• <b>Master Admin</b> — Full access to all features\n"
        "• <b>Admin</b> — Access based on assigned permissions\n"
        "• <b>Unauthorized</b> — Blocked, only sees Bot Guide\n\n"

        "⬇️ *Use the buttons below to navigate pages*"
    ),

    # ── PAGE 2 ── ADD / LIST / SEARCH / LINKS
    (
        "📚 <b>BOT 3 — COMPLETE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📄 *Page 2 / 4 — Content Management*\n\n"

        "➕ <b>ADD MENU</b> *(Add new content)*\n"
        "├ 📄 <b>PDF</b> — Add / Edit / Delete / List PDFs\n"
        "│   └ Each PDF gets a unique link for Bot 1 users\n"
        "│   └ Supports: name, link, MSA code, IG code, YT link\n"
        "├ 💸 <b>AFFILIATE</b> — Manage affiliate links per PDF\n"
        "│   └ Add / Edit / Delete / List affiliate links\n"
        "│   └ Tracks affiliate clicks separately\n"
        "├ 🔑 <b>CODE</b> — YT Code management\n"
        "│   └ Add / Edit / Delete / List YT access codes\n"
        "│   └ Used for YTCODE tracking links\n"
        "├ ▶️ <b>YT</b> — YouTube link management\n"
        "│   └ Add / Edit / Delete / List YT links\n"
        "│   └ Links YT content to PDFs for tracking\n"
        "└ 📸 <b>IG</b> — Instagram content management\n"
        "    └ Add / Edit / Delete / List IG content\n"
        "    └ Supports IG CC codes & click tracking\n\n"

        "📋 <b>LIST MENU</b> *(Browse stored content)*\n"
        "├ 📚 ALL      — Show all PDFs with full details\n"
        "├ 📸 IG CONTENT — Show all IG content\n"
        "└ Paginated with ⬅️ PREV / NEXT ➡️ buttons\n\n"

        "🔍 <b>SEARCH MENU</b> *(Find content fast)*\n"
        "├ 🔍 SEARCH PDF    — Search PDFs by name/code\n"
        "└ 🔍 SEARCH IG CC  — Search IG content by code\n\n"

        "🔗 <b>LINKS MENU</b> *(Generate tracking links)*\n"
        "├ 🏠 HOME YT   — YT homepage tracking link\n"
        "├ 📑 ALL PDF   — Direct PDF tracking links\n"
        "├ 📸 IG CC     — IG CC tracking links\n"
        "└ All links auto-route users through Bot 1"
    ),

    # ── PAGE 3 ── Analytics / Diagnosis / Backup / Terminal
    (
        "📚 <b>BOT 3 — COMPLETE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📄 *Page 3 / 4 — Analytics, Diagnosis & Tools*\n\n"

        "📊 <b>ANALYTICS MENU</b> *(Click tracking & stats)*\n"
        "├ 📊 OVERVIEW         — Full dashboard: total clicks,\n"
        "│                        top performers, content counts\n"
        "├ 📄 PDF Clicks        — Per-PDF click breakdown\n"
        "├ 💸 Affiliate Clicks  — Per-affiliate click stats\n"
        "├ 📸 IG Start Clicks   — IG start link clicks\n"
        "├ ▶️ YT Start Clicks   — YT start link clicks\n"
        "├ 📸 IG CC Start Clicks— IG CC link clicks\n"
        "└ 🔑 YT Code Clicks   — YT Code link clicks\n\n"

        "🩺 *DIAGNOSIS MENU* _(System health checks)_\n"
        "├ Checks MongoDB connection & collection sizes\n"
        "├ Detects orphaned records & broken references\n"
        "├ Reports missing MSA codes, empty fields\n"
        "└ Validates PDF links & IG content integrity\n\n"

        "💾 <b>BACKUP MENU</b> *(Data safety tools)*\n"
        "├ 💾 DOWNLOAD BACKUP      — Export entire DB to JSON file\n"
        "├ 📤 JSON RESTORE     — Restore Bot3 data: single/multi JSON or ZIP\n"
        "├ 📊 BACKUP STATS     — Show DB collection sizes\n"
        "├ 📜 BACKUP HISTORY   — View past backup records\n"
        "🗑️ <b>RESET BACKUPS</b> — Wipe local history logs (Master Admin only)\n\n"

        "🖥️ <b>TERMINAL</b> *(Master Admin only)*\n"
        "├ Run any shell command directly from Telegram\n"
        "├ Output streamed back to chat\n"
        "└ Use with caution — no restrictions applied\n\n"

        "└ Wipes selected collections — irreversible!\n"
        "   Requires double confirmation before executing"
    ),

    # ── PAGE 4 ── Admins / Permissions / Ban / Roles
    (
        "📚 <b>BOT 3 — COMPLETE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📄 *Page 4 / 4 — Admin & Permission System*\n\n"

        "👥 <b>ADMINS MENU</b> *(Manage admin accounts)*\n"
        "├ ➕ NEW ADMIN     — Add a new admin by user ID\n"
        "├ ➖ REMOVE ADMIN  — Remove an admin\n"
        "├ 📋 LIST ADMINS   — Show all admins with roles\n"
        "├ 🔐 PERMISSIONS   — Set per-admin permissions\n"
        "├ 👔 ROLES         — Assign role presets\n"
        "├ 🔒 LOCK/UNLOCK   — Temporarily disable an admin\n"
        "└ 🚫 BAN CONFIG    — Ban/unban users from Bot 1\n\n"

        "🔐 <b>PERMISSION FLAGS</b> *(Per-admin access control)*\n"
        "├ can_list         — View content lists\n"
        "├ can_add          — Add/edit/delete content\n"
        "├ can_search       — Use search feature\n"
        "├ can_links        — Access link generator\n"
        "├ can_analytics    — View analytics data\n"
        "├ can_diagnosis    — Run system diagnostics\n"
        "├ can_terminal     — Use terminal (⚠️ powerful)\n"
        "├ can_backup       — Access backup tools\n"
        "├ can_manage_admins— Add/remove other admins\n"
        "└ can_reset        — Reset bot data (⚠️ dangerous)\n\n"

        "🚫 <b>BAN SYSTEM</b>\n"
        "├ 🚫 BAN USER    — Block a user from Bot 1\n"
        "├ ✅ UNBAN USER  — Remove a ban\n"
        "└ 📋 LIST BANNED — See all currently banned users\n\n"

        "📎 <b>ADD AFFILIATE</b> *(Quick inline affiliate tool)*\n"
        "└ Shortcut to attach affiliate links to PDFs\n\n"

        "💡 <b>TIPS</b>\n"
        "• All actions are logged to console\n"
        "• Unauthorized access is auto-blocked & logged\n"
        "• Bot 3 feeds content to Bot 1 in real-time\n"
        "• Back buttons always available to navigate safely"
    ),
]


def get_guide_nav_keyboard(page: int) -> ReplyKeyboardMarkup:
    """Navigation keyboard for bot guide pages"""
    total = len(GUIDE_PAGES)
    row = []
    if page > 0:
        row.append(KeyboardButton(text="⬅️ GUIDE PREV"))
    if page < total - 1:
        row.append(KeyboardButton(text="GUIDE NEXT ➡️"))
    keyboard = []
    if row:
        keyboard.append(row)
    keyboard.append([KeyboardButton(text="🏠 MAIN MENU")])
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


@router.message(F.text == "📚 BOT GUIDE")
async def guide_handler(message: types.Message, state: FSMContext):
    await state.update_data(guide_page=0)
    await message.answer(
        GUIDE_PAGES[0],
        reply_markup=get_guide_nav_keyboard(0),
        parse_mode="HTML"
    )


@router.message(F.text == "GUIDE NEXT ➡️")
async def guide_next_handler(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = data.get("guide_page", 0)
    page = min(page + 1, len(GUIDE_PAGES) - 1)
    await state.update_data(guide_page=page)
    await message.answer(
        GUIDE_PAGES[page],
        reply_markup=get_guide_nav_keyboard(page),
        parse_mode="HTML"
    )


@router.message(F.text == "⬅️ GUIDE PREV")
async def guide_prev_handler(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = data.get("guide_page", 0)
    page = max(page - 1, 0)
    await state.update_data(guide_page=page)
    await message.answer(
        GUIDE_PAGES[page],
        reply_markup=get_guide_nav_keyboard(page),
        parse_mode="HTML"
    )


@router.message(F.text == "📊 ANALYTICS")
async def analytics_menu_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Analytics Menu", "can_analytics"):
        return
    """Show Analytics Menu"""
    await state.set_state(AnalyticsStates.viewing_analytics)
    await message.answer(
        "📊 <b>ANALYTICS DASHBOARD</b>\n\n"
        "Select a category to view detailed analytics:",
        reply_markup=get_analytics_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "📊 OVERVIEW")
async def analytics_overview_handler(message: types.Message):
    if not await check_authorization(message, "Analytics Overview", "can_analytics"):
        return
    """Show comprehensive analytics overview"""
    
    # Gather all stats efficiently using aggregation
    total_pdfs = col_pdfs.count_documents({})
    total_ig_content = col_ig_content.count_documents({"cc_code": {"$exists": True}})
    
    # Use aggregation pipeline for efficient click totals (single query)
    pdf_stats = list(col_pdfs.aggregate([
        {"$group": {
            "_id": None,
            "pdf_clicks": {"$sum": {"$ifNull": ["$clicks", 0]}},
            "aff_clicks": {"$sum": {"$ifNull": ["$affiliate_clicks", 0]}},
            "ig_clicks": {"$sum": {"$ifNull": ["$ig_start_clicks", 0]}},
            "yt_clicks": {"$sum": {"$ifNull": ["$yt_start_clicks", 0]}},
            "yt_code_clicks": {"$sum": {"$ifNull": ["$yt_code_clicks", 0]}}
        }}
    ]))
    
    ig_stats = list(col_ig_content.aggregate([
        {"$group": {
            "_id": None,
            "ig_cc_clicks": {"$sum": {"$ifNull": ["$ig_cc_clicks", 0]}}
        }}
    ]))
    
    # Extract values (default to 0 if no data)
    pdf_clicks = pdf_stats[0].get("pdf_clicks", 0) if pdf_stats else 0
    aff_clicks = pdf_stats[0].get("aff_clicks", 0) if pdf_stats else 0
    ig_clicks = pdf_stats[0].get("ig_clicks", 0) if pdf_stats else 0
    yt_clicks = pdf_stats[0].get("yt_clicks", 0) if pdf_stats else 0
    yt_code_clicks = pdf_stats[0].get("yt_code_clicks", 0) if pdf_stats else 0
    ig_cc_clicks = ig_stats[0].get("ig_cc_clicks", 0) if ig_stats else 0
    
    total_clicks = pdf_clicks + aff_clicks + ig_clicks + yt_clicks + ig_cc_clicks + yt_code_clicks
    
    # Configuration status
    pdfs_with_affiliate = col_pdfs.count_documents({"affiliate_link": {"$exists": True, "$ne": ""}})
    pdfs_with_ig = col_pdfs.count_documents({"ig_start_code": {"$exists": True, "$ne": ""}})
    pdfs_with_yt = col_pdfs.count_documents({"yt_link": {"$exists": True, "$ne": ""}})
    pdfs_with_msa = col_pdfs.count_documents({"msa_code": {"$exists": True, "$ne": ""}})
    
    # Top 5 performers overall using optimized aggregation
    all_items = []
    
    # Get top PDFs (only fetch name and clicks fields)
    for pdf in col_pdfs.find(
        {"link": {"$exists": True}, "clicks": {"$gt": 0}},
        {"name": 1, "clicks": 1, "_id": 0}
    ).sort("clicks", -1).limit(20):
        all_items.append({"name": pdf.get("name", "Unnamed"), "clicks": pdf.get("clicks", 0), "type": "📄 PDF"})
    
    # Get top Affiliates (only fetch name and affiliate_clicks fields)
    for pdf in col_pdfs.find(
        {"affiliate_link": {"$exists": True, "$ne": ""}, "affiliate_clicks": {"$gt": 0}},
        {"name": 1, "affiliate_clicks": 1, "_id": 0}
    ).sort("affiliate_clicks", -1).limit(20):
        all_items.append({"name": pdf.get("name", "Unnamed"), "clicks": pdf.get("affiliate_clicks", 0), "type": "💸 Affiliate"})
    
    # Get top IG CC (only fetch name and ig_cc_clicks fields)
    for ig in col_ig_content.find(
        {"ig_cc_clicks": {"$gt": 0}},
        {"name": 1, "ig_cc_clicks": 1, "_id": 0}
    ).sort("ig_cc_clicks", -1).limit(20):
        all_items.append({"name": ig.get("name", "Unnamed"), "clicks": ig.get("ig_cc_clicks", 0), "type": "📸 IG CC"})
    
    # Sort all items by clicks and get top 5
    all_items.sort(key=lambda x: x["clicks"], reverse=True)
    top_5 = all_items[:5]
    
    # ── Source tracking from bot2_user_tracking (permanent first-source lock) ──
    try:
        tracking_col = db["bot2_user_tracking"]
        source_pipeline = [
            {"$group": {"_id": "$source", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}}
        ]
        source_counts = {doc["_id"]: doc["count"] for doc in tracking_col.aggregate(source_pipeline)}
        total_tracked_users = tracking_col.count_documents({})
        src_ig      = source_counts.get("IG", 0)
        src_yt      = source_counts.get("YT", 0)
        src_igcc    = source_counts.get("IGCC", 0)
        src_ytcode  = source_counts.get("YTCODE", 0)
        src_other   = total_tracked_users - src_ig - src_yt - src_igcc - src_ytcode
    except Exception:
        total_tracked_users = src_ig = src_yt = src_igcc = src_ytcode = src_other = 0

    # Build overview message
    text = "📊 <b>ANALYTICS OVERVIEW</b>\n"
    text += "═══════════════════════\n\n"
    
    text += f"📈 <b>TOTAL CLICKS:</b> {total_clicks:,}\n\n"
    
    text += "<b>📊 Clicks by Category:</b>\n"
    text += f"├ 📄 PDFs: {pdf_clicks:,}\n"
    text += f"├ 💸 Affiliates: {aff_clicks:,}\n"
    text += f"├ 📸 IG Start: {ig_clicks:,}\n"
    text += f"├ ▶️ YT Start: {yt_clicks:,}\n"
    text += f"├ 📸 IG CC: {ig_cc_clicks:,}\n"
    text += f"└ 🔑 YT Code: {yt_code_clicks:,}\n\n"

    text += "<b>📡 TRAFFIC SOURCES (Unique Users — Permanently Locked):</b>\n"
    text += f"├ 👥 Total Tracked Users: {total_tracked_users:,}\n"
    text += f"├ 📸 IG Start: {src_ig:,} users\n"
    text += f"├ ▶️ YT Start: {src_yt:,} users\n"
    text += f"├ 📸 IG CC: {src_igcc:,} users\n"
    text += f"├ 🔑 YT Code: {src_ytcode:,} users\n"
    if src_other > 0:
        text += f"└ ❓ Other: {src_other:,} users\n\n"
    else:
        text += "└ _(Each user's source is locked on first click — never changes)_\n\n"

    text += "<b>📚 Content Library:</b>\n"
    text += f"├ Total PDFs: {total_pdfs}\n"
    text += f"├ IG Content: {total_ig_content}\n"
    text += f"├ With Affiliates: {pdfs_with_affiliate}\n"
    text += f"├ With IG Codes: {pdfs_with_ig}\n"
    text += f"├ With YT Links: {pdfs_with_yt}\n"
    text += f"└ With MSA Codes: {pdfs_with_msa}\n\n"
    
    if top_5:
        text += "🏆 <b>TOP 5 PERFORMERS:</b>\n"
        for idx, item in enumerate(top_5, 1):
            text += f"{idx}. {item['type']} <b>{_html.escape(str(item['name']))}</b> - {item['clicks']:,} clicks\n"
        text += "\n"
    else:
        text += "📭 No clicks recorded yet.\n\n"
    
    # Performance indicators
    if total_pdfs > 0:
        complete_pdfs = col_pdfs.count_documents({
            "link": {"$exists": True},
            "affiliate_link": {"$exists": True, "$ne": ""},
            "ig_start_code": {"$exists": True, "$ne": ""},
            "yt_link": {"$exists": True, "$ne": ""},
            "msa_code": {"$exists": True, "$ne": ""}
        })
        completion_rate = (complete_pdfs / total_pdfs * 100) if total_pdfs > 0 else 0
        text += f"✅ <b>Setup Completion:</b> {completion_rate:.1f}% ({complete_pdfs}/{total_pdfs} fully configured)\n"

    # ── Referral stats from bot1_referrals ────────────────────────────────────
    try:
        _ref_col = db["bot1_referrals"]
        _ref_confirmed = _ref_col.count_documents({"status": "confirmed"})
        _ref_pending   = _ref_col.count_documents({"status": "pending"})
        _ref_total     = _ref_col.count_documents({})
        _ref_unique    = len(_ref_col.distinct("referrer_id"))
        _recent_cutoff = now_local() - timedelta(days=7)
        _ref_recent    = _ref_col.count_documents({"confirmed_at": {"$gte": _recent_cutoff}, "status": "confirmed"})
        text += "\n\n🤝 <b>REFERRAL SYSTEM:</b>\n"
        text += f"├ ✅ Confirmed: {_ref_confirmed:,}  ⏳ Pending: {_ref_pending:,}\n"
        text += f"├ 👥 Unique Referrers: {_ref_unique:,}  📌 Total Records: {_ref_total:,}\n"
        text += f"└ 🕗 Last 7 days: {_ref_recent:,} new confirmations\n"
    except Exception:
        pass
    
    text += "\n═══════════════════════\n"
    text += "💡 Select a category below for detailed analytics."
    
    await send_chunked_message(
        message,
        text,
        reply_markup=get_analytics_menu(),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def send_analytics_view(message: types.Message, category: str, page: int = 0):
    """Display top clicked items for a category with pagination"""
    items_per_page = 10
    skip = page * items_per_page
    
    # Determine collection, fields, and query based on category
    if category == "pdf":
        collection = col_pdfs
        title = "📄 TOP CLICKED PDFs"
        name_field = "name"
        click_field = "clicks"
        # Show all PDFs that have a link configured
        query = {"link": {"$exists": True}}
    elif category == "affiliate":
        collection = col_pdfs
        title = "💸 TOP CLICKED AFFILIATES"
        name_field = "name"
        click_field = "affiliate_clicks"
        # Show only PDFs that have affiliate link configured
        query = {"affiliate_link": {"$exists": True, "$ne": ""}}
    elif category == "ig_start":
        collection = col_pdfs
        title = "📸 TOP CLICKED IG START LINKS"
        name_field = "name"
        click_field = "ig_start_clicks"
        # Show only PDFs that have IG start code configured
        query = {"ig_start_code": {"$exists": True, "$ne": ""}}
    elif category == "yt_start":
        collection = col_pdfs
        title = "▶️ TOP CLICKED YT START LINKS"
        name_field = "name"
        click_field = "yt_start_clicks"
        # Show only PDFs that have YT link configured
        query = {"yt_link": {"$exists": True, "$ne": ""}}
    elif category == "ig_cc_start":
        collection = col_ig_content
        title = "📸 TOP CLICKED IG CC START LINKS"
        name_field = "name"
        click_field = "ig_cc_clicks"
        # Show all IG content (all have CC codes)
        query = {"cc_code": {"$exists": True}}
    elif category == "yt_code_start":
        collection = col_pdfs
        title = "🔑 TOP CLICKED YT CODE START LINKS"
        name_field = "name"
        click_field = "yt_code_clicks"
        # Show only PDFs that have MSA code configured
        query = {"msa_code": {"$exists": True, "$ne": ""}}
    else:
        await message.answer("⚠️ Invalid category")
        return
    
    # Count total items matching criteria
    total_items = collection.count_documents(query)
    
    if total_items == 0:
        # Determine empty message based on category
        if category == "affiliate":
            empty_msg = "No PDFs with affiliate links configured yet."
        elif category == "ig_start":
            empty_msg = "No PDFs with IG start codes configured yet."
        elif category == "yt_start":
            empty_msg = "No PDFs with YT links configured yet."
        elif category == "yt_code_start":
            empty_msg = "No PDFs with MSA codes configured yet."
        elif category == "ig_cc_start":
            empty_msg = "No IG content configured yet."
        else:
            empty_msg = "No items configured yet."
            
        await message.answer(
            f"{title}\n\n"
            f"📭 {empty_msg}",
            reply_markup=get_analytics_menu(),
            parse_mode="HTML"
        )
        return
    
    # Fetch top items for current page with field projection (only needed fields)
    projection = {name_field: 1, click_field: 1, "index": 1, "cc_code": 1, "_id": 0}
    if category in ["pdf", "affiliate", "ig_start", "yt_start", "yt_code_start"]:
        projection["link"] = 1
        projection["affiliate_link"] = 1
        projection["ig_start_code"] = 1
        projection["yt_link"] = 1
        projection["msa_code"] = 1
    
    # Add timestamp fields for last clicked info
    if category == "pdf":
        projection["last_clicked_at"] = 1
    elif category == "affiliate":
        projection["last_affiliate_click"] = 1
    elif category == "ig_start":
        projection["last_ig_click"] = 1
    elif category == "yt_start":
        projection["last_yt_click"] = 1
    elif category == "ig_cc_start":
        projection["last_ig_cc_click"] = 1
    elif category == "yt_code_start":
        projection["last_yt_code_click"] = 1
    
    items = list(collection.find(query, projection).sort(click_field, -1).skip(skip).limit(items_per_page))
    
    if not items:
        await message.answer(
            "⚠️ No more items on this page.",
            reply_markup=get_analytics_menu()
        )
        return
    
    # Build display text
    text = f"{title}\n"
    text += "━━━━━━━━━━━━━━━━━━━━\n\n"
    
    for idx, item in enumerate(items, start=skip + 1):
        # For IG CC: show only cc_code (not full content text)
        if category == "ig_cc_start":
            item_name = item.get("cc_code", "Unknown")
        else:
            item_name = item.get(name_field, "Unnamed")
        clicks = item.get(click_field, 0)
        
        # Get last clicked timestamp
        last_click_field = {
            "clicks": "last_clicked_at",
            "affiliate_clicks": "last_affiliate_click",
            "ig_start_clicks": "last_ig_click",
            "yt_start_clicks": "last_yt_click",
            "ig_cc_clicks": "last_ig_cc_click",
            "yt_code_clicks": "last_yt_code_click"
        }.get(click_field, "last_clicked_at")
        
        last_clicked = item.get(last_click_field)
        
        # Performance indicator
        if clicks == 0:
            indicator = "⚪"
        elif clicks < 10:
            indicator = "🟡"
        elif clicks < 50:
            indicator = "🟢"
        elif clicks < 100:
            indicator = "🔵"
        else:
            indicator = "🔥"
        
        item_name_clean = _html.escape(str(item_name)[:30])
        text += f"{idx}. {indicator} <b>{item_name_clean}</b>\n"
        text += f"   🔢 Clicks: <b>{clicks:,}</b>"
        
        if last_clicked:
            from datetime import datetime as _dt
            now = now_local()
            # Guard: DB may store timestamp as string (old records) — coerce safely
            if isinstance(last_clicked, str):
                try:
                    from dateutil import parser as _dp
                    last_clicked = _dp.parse(last_clicked)
                except Exception:
                    last_clicked = None
            
            # Ensure last_clicked is naive before subtraction to prevent TypeError
            if last_clicked and isinstance(last_clicked, _dt):
                if last_clicked.tzinfo is not None:
                    last_clicked = last_clicked.replace(tzinfo=None)
                try:
                    time_diff = now - last_clicked
                    if time_diff.days > 0:
                        time_ago = f"{time_diff.days}d ago"
                    elif time_diff.seconds >= 3600:
                        time_ago = f"{time_diff.seconds // 3600}h ago"
                    elif time_diff.seconds >= 60:
                        time_ago = f"{time_diff.seconds // 60}m ago"
                    else:
                        time_ago = "just now"
                    text += f" | 🕐 {time_ago}"
                except Exception:
                    pass
        elif clicks > 0:
            text += " | 🕐 timestamp missing"
        
        text += "\n\n"
    
    text += "━━━━━━━━━━━━━━━━━━━━\n"
    text += f"📊 Showing {skip + 1}-{skip + len(items)} of {total_items} items\n"

    # Pagination buttons
    keyboard = []
    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text=f"⬅️ ANA_PREV ({category})"))
    if skip + items_per_page < total_items:
        nav_row.append(KeyboardButton(text=f"➡️ ANA_NEXT ({category})"))
    if nav_row:
        keyboard.append(nav_row)
    keyboard.append([KeyboardButton(text="⬅️ BACK TO ANALYTICS")])

    reply_kb = ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

    if len(text) > 4000:
        # Split into chunks, last chunk gets keyboard
        parts = []
        chunk = ""
        for line in text.split("\n"):
            if len(chunk) + len(line) + 1 > 4000:
                parts.append(chunk)
                chunk = line + "\n"
            else:
                chunk += line + "\n"
        if chunk:
            parts.append(chunk)
        for i, part in enumerate(parts):
            if i == len(parts) - 1:
                await message.answer(part, reply_markup=reply_kb, parse_mode="HTML")
            else:
                await message.answer(part, parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=reply_kb, parse_mode="HTML")


@router.message(F.text == "🤝 Referral Overview")
async def referral_overview_handler(message: types.Message):
    if not await check_authorization(message, "Referral Overview", "can_analytics"):
        return
    try:
        _ref_col = db["bot1_referrals"]
        _uv_col  = db["bot1_user_verification"]

        _confirmed  = _ref_col.count_documents({"status": "confirmed"})
        _pending    = _ref_col.count_documents({"status": "pending"})
        _total      = _ref_col.count_documents({})
        _referrers  = len(_ref_col.distinct("referrer_id"))
        _referred   = len(_ref_col.distinct("referred_id"))

        _now = now_local()
        _7d  = _now - timedelta(days=7)
        _30d = _now - timedelta(days=30)
        _recent_7d  = _ref_col.count_documents({"confirmed_at": {"$gte": _7d},  "status": "confirmed"})
        _recent_30d = _ref_col.count_documents({"confirmed_at": {"$gte": _30d}, "status": "confirmed"})

        confirm_rate = (_confirmed / _total * 100) if _total > 0 else 0.0

        # Top 5 referrers
        pipeline = [
            {"$group": {"_id": "$referrer_id",
                "confirmed": {"$sum": {"$cond": [{"$eq": ["$status","confirmed"]}, 1, 0]}},
                "pending":   {"$sum": {"$cond": [{"$eq": ["$status","pending"]},   1, 0]}}}},
            {"$match": {"confirmed": {"$gt": 0}}},
            {"$sort": {"confirmed": -1}},
            {"$limit": 5}
        ]
        top_refs = list(_ref_col.aggregate(pipeline))

        medals = ["🥇","🥈","🥉","4️⃣","5️⃣"]
        top_lines = []
        for m, r in zip(medals, top_refs):
            uid = r["_id"]
            u_doc = _uv_col.find_one({"user_id": uid}, {"first_name": 1})
            uname = (u_doc or {}).get("first_name") or f"ID {uid}"
            top_lines.append(f"   {m} <b>{_html.escape(str(uname))}</b> — {r['confirmed']} confirmed, {r['pending']} pending")

        bar_filled = int(confirm_rate / 10)
        bar = "█" * bar_filled + "░" * (10 - bar_filled)

        text  = "🤝 <b>REFERRAL SYSTEM OVERVIEW</b>\n"
        text += "═══════════════════════\n\n"
        text += "<b>📊 Live Totals:</b>\n"
        text += f"├ ✅ Confirmed: <b>{_confirmed:,}</b>\n"
        text += f"├ ⏳ Pending:   <b>{_pending:,}</b>\n"
        text += f"├ 📌 Total records: <b>{_total:,}</b>\n"
        text += f"├ 👤 Unique Referrers: <b>{_referrers:,}</b>\n"
        text += f"└ 🎯 Unique Referred: <b>{_referred:,}</b>\n\n"
        text += "<b>📈 Conversion Rate:</b>\n"
        text += f"[{bar}] {confirm_rate:.1f}%\n\n"
        text += "<b>🕗 Trends:</b>\n"
        text += f"├ Last 7 days:  <b>{_recent_7d:,}</b> confirmed\n"
        text += f"└ Last 30 days: <b>{_recent_30d:,}</b> confirmed\n\n"
        if top_lines:
            text += "<b>🏆 TOP REFERRERS:</b>\n"
            text += "\n".join(top_lines) + "\n"
        else:
            text += "📭 No confirmed referrals yet.\n"
        text += "\n═══════════════════════\n"
        text += "<i>Live — no cache. Source: bot1_referrals</i>"

        await message.answer(text, parse_mode="HTML", reply_markup=get_analytics_menu())
    except Exception as e:
        await message.answer(f"❌ Referral overview error: {str(e)[:200]}", reply_markup=get_analytics_menu())


@router.message(F.text == "📄 PDF Clicks")
async def pdf_clicks_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "pdf_clicks_handler", "can_analytics"):
        return
    await state.update_data(analytics_category="pdf", analytics_page=0)
    await send_analytics_view(message, "pdf", 0)


@router.message(F.text == "💸 Affiliate Clicks")
async def affiliate_clicks_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "affiliate_clicks_handler", "can_analytics"):
        return
    await state.update_data(analytics_category="affiliate", analytics_page=0)
    await send_analytics_view(message, "affiliate", 0)


@router.message(F.text == "📸 IG Start Clicks")
async def ig_start_clicks_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "ig_start_clicks_handler", "can_analytics"):
        return
    await state.update_data(analytics_category="ig_start", analytics_page=0)
    await send_analytics_view(message, "ig_start", 0)


@router.message(F.text == "▶️ YT Start Clicks")
async def yt_start_clicks_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "yt_start_clicks_handler", "can_analytics"):
        return
    await state.update_data(analytics_category="yt_start", analytics_page=0)
    await send_analytics_view(message, "yt_start", 0)


@router.message(F.text == "📸 IG CC Start Clicks")
async def ig_cc_clicks_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "ig_cc_clicks_handler", "can_analytics"):
        return
    await state.update_data(analytics_category="ig_cc_start", analytics_page=0)
    await send_analytics_view(message, "ig_cc_start", 0)


@router.message(F.text == "🔑 YT Code Start Clicks")
async def yt_code_clicks_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "yt_code_clicks_handler", "can_analytics"):
        return
    await state.update_data(analytics_category="yt_code_start", analytics_page=0)
    await send_analytics_view(message, "yt_code_start", 0)


@router.message(F.text.startswith("⬅️ ANA_PREV ("))
async def analytics_prev_handler(message: types.Message, state: FSMContext):
    """Handle previous page in analytics"""
    if not await check_authorization(message, "analytics_prev_handler", "can_analytics"):
        return
    data = await state.get_data()
    category = data.get("analytics_category")
    current_page = data.get("analytics_page", 0)
    
    if current_page > 0:
        new_page = current_page - 1
        await state.update_data(analytics_page=new_page)
        await send_analytics_view(message, category, new_page)
    else:
        await message.answer("⚠️ Already on first page.")


@router.message(F.text.startswith("➡️ ANA_NEXT ("))
async def analytics_next_handler(message: types.Message, state: FSMContext):
    """Handle next page in analytics"""
    if not await check_authorization(message, "analytics_next_handler", "can_analytics"):
        return
    data = await state.get_data()
    category = data.get("analytics_category")
    current_page = data.get("analytics_page", 0)
    
    new_page = current_page + 1
    await state.update_data(analytics_page=new_page)
    await send_analytics_view(message, category, new_page)


@router.message(F.text == "⬅️ BACK TO ANALYTICS")
async def back_to_analytics_handler(message: types.Message, state: FSMContext):
    """Return to analytics menu"""
    await state.update_data(diagnosis_pages=[], diagnosis_page=0)
    await state.set_state(AnalyticsStates.viewing_analytics)
    await message.answer(
        "📊 <b>ANALYTICS DASHBOARD</b>",
        reply_markup=get_analytics_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🆔 MSA ID POOL")
async def msa_id_pool_handler(message: types.Message):
    """Show live MSA code integrity and auto-ID pool usage from bot3_pdfs."""
    if not await check_authorization(message, "MSA ID Pool", "can_analytics"):
        return
    try:
        msa_exists_query = {"msa_code": {"$exists": True, "$nin": [None, ""]}}
        total_pdfs = col_pdfs.count_documents({})
        with_code = col_pdfs.count_documents(msa_exists_query)

        unique_count_docs = list(col_pdfs.aggregate([
            {"$match": msa_exists_query},
            {"$group": {"_id": "$msa_code"}},
            {"$count": "n"},
        ]))
        unique_codes = unique_count_docs[0]["n"] if unique_count_docs else 0
        duplicate_assignments = max(0, with_code - unique_codes)

        valid_format_count = col_pdfs.count_documents({"msa_code": {"$regex": r"^MSA\d{4}$"}})
        invalid_format_count = max(0, with_code - valid_format_count)

        # Auto-generated pool uses strict 4-digit IDs: MSA1000..MSA9999
        auto_unique_docs = list(col_pdfs.aggregate([
            {"$match": {"msa_code": {"$regex": r"^MSA\d{4}$"}}},
            {"$group": {"_id": "$msa_code"}},
            {"$count": "n"},
        ]))
        auto_unique_used = auto_unique_docs[0]["n"] if auto_unique_docs else 0

        non_4_digit_count = col_pdfs.count_documents({"msa_code": {"$exists": True, "$not": {"$regex": r"^MSA\d{4}$"}}})

        AUTO_POOL_SIZE = 9_000
        available = max(0, AUTO_POOL_SIZE - auto_unique_used)
        pct_used = (auto_unique_used / AUTO_POOL_SIZE * 100) if AUTO_POOL_SIZE else 0
        filled = round(pct_used / 5)  # 20-block bar (each block = 5%)
        bar = "█" * filled + "░" * (20 - filled)

        if pct_used > 90:
            risk = "🔴 CRITICAL"
        elif pct_used > 50:
            risk = "🟠 HIGH"
        elif pct_used > 20:
            risk = "🟡 MODERATE"
        else:
            risk = "🟢 ABUNDANT"

        integrity = "✅ CLEAN" if duplicate_assignments == 0 and invalid_format_count == 0 else "⚠️ REVIEW NEEDED"

        text = (
            "🆔 <b>MSA NODE ID POOL STATUS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📚 <b>Total PDFs:</b> {total_pdfs:,}\n"
            f"🔑 <b>PDFs With MSA Code:</b> {with_code:,}\n"
            f"🧬 <b>Unique MSA Codes:</b> {unique_codes:,}\n"
            f"🟢 <b>Code Integrity:</b> {integrity}\n"
            f"⚠️ <b>Duplicate Assignments:</b> {duplicate_assignments:,}\n"
            f"⚠️ <b>Invalid Format Codes:</b> {invalid_format_count:,}\n\n"
            f"📊 <b>Auto-ID Pool (MSA1000-MSA9999):</b> {AUTO_POOL_SIZE:,}\n"
            f"🔢 <b>Unique Auto IDs Used:</b> {auto_unique_used:,}\n"
            f"🟢 <b>Available Auto IDs:</b> {available:,}\n"
            f"🧹 <b>Non-4-digit Legacy IDs:</b> {non_4_digit_count:,}\n"
            f"📈 <b>Pool Usage:</b>\n<code>[{bar}]</code>\n"
            f"<code>{pct_used:.6f}%</code> used — {risk}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 {now_local().strftime('%B %d, %Y  %I:%M:%S %p')}"
        )
        await send_chunked_message(
            message,
            text,
            reply_markup=get_analytics_menu(),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        await message.answer(
            f"❌ MSA Pool check failed: `{str(e)[:150]}`",
            parse_mode="HTML",
            reply_markup=get_analytics_menu()
        )


@router.message(F.text == "📎 ADD AFFILIATE")
async def ig_affiliate_menu_handler(message: types.Message):
    if not await check_authorization(message, "IG Affiliate Menu", "can_add"):
        return
    """Show IG Affiliate Submenu"""
    await message.answer(
        "📎 <b>IG AFFILIATE MANAGEMENT</b>\n\nSelect an option:",
        reply_markup=get_ig_affiliate_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "◀️ Back")
async def ig_affiliate_back_handler(message: types.Message, state: FSMContext):
    """Return from affiliate menu to IG menu"""
    await state.clear()
    await message.answer("📸 <b>IG CODE MANAGEMENT</b>", reply_markup=get_ig_menu(), parse_mode="HTML")


@router.message(F.text == "📎 Add")
async def start_add_ig_affiliate(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Add IG Affiliate", "can_add"):
        return
    """Start Add Affiliate flow"""
    await state.set_state(IGAffiliateStates.waiting_for_ig_selection)
    await send_ig_list_view(message, page=0, mode="ig_affiliate_select")


@router.message(IGAffiliateStates.waiting_for_ig_selection, ~F.text.startswith("/"))
async def process_ig_affiliate_selection(message: types.Message, state: FSMContext):
    """Process IG selection for adding affiliate"""
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_affiliate_menu())
    
    # Handle Pagination
    if message.text.startswith("⬅️ PREV_IGAFFS") or message.text.startswith("➡️ NEXT_IGAFFS"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_ig_list_view(message, page=page, mode="ig_affiliate_select")
            return
        except: pass
    
    raw_input = message.text.strip()
    queries = [q.strip() for q in raw_input.split(",")]
    
    # ✅ FIX: Filter to ONLY items without affiliate_link — matching exactly what's displayed in list
    all_contents = list(col_ig_content.find(
        {"$or": [{"affiliate_link": {"$exists": False}}, {"affiliate_link": ""}, {"affiliate_link": None}]}
    ).sort("cc_number", 1))
    
    found_contents = []
    seen_ids = set()
    not_found = []
    
    for q in queries:
        if not q: continue
        
        content = None
        m = re.match(r"^CC0*(\d+)$", q, re.IGNORECASE)
        if m:
            num = int(m.group(1))
            content = next((c for c in all_contents if c.get('cc_number') == num or c.get('cc_code', '').upper() == f"CC{num}"), None)
        elif q.isdigit():
            val = int(q)
            content = next((c for c in all_contents if c.get('cc_number') == val), None)
            if not content and 0 <= val - 1 < len(all_contents):
                content = all_contents[val - 1]
        elif q.upper().startswith("CC"):
            content = next((c for c in all_contents if c.get('cc_code', '').upper() == q.upper()), None)
        else:
            content = next((c for c in all_contents if q.lower() in c.get('name', '').lower()), None)
            
        if content:
            cid = str(content["_id"])
            if cid not in seen_ids:
                seen_ids.add(cid)
                found_contents.append(content)
        else:
            not_found.append(q)
            
    if not found_contents:
        msg = "❌ <b>No Content Found</b>"
        if not_found:
             msg += "\nNot found: " + ", ".join(not_found)
        await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    
    # Store IDs
    affiliate_ids = [str(c["_id"]) for c in found_contents]
    
    await state.update_data(affiliate_ids=affiliate_ids)
    await state.set_state(IGAffiliateStates.waiting_for_link)
    
    # ✅ FIX: Show only CC code — never dump full content name
    msg = f"✅ <b>Selected {len(found_contents)} IG item(s):</b>"
    for c in found_contents:
        msg += f"\n• {c['cc_code']}"
    
    msg += "\n\n🔗 <b>Enter Affiliate Link (applies to all above):</b>"
    
    await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(IGAffiliateStates.waiting_for_link, ~F.text.startswith("/"))
async def process_ig_affiliate_link(message: types.Message, state: FSMContext):
    """Process affiliate link input"""
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_affiliate_menu())
    
    link = message.text.strip()
    
    # Basic validation
    if "http" not in link:
        await message.answer("⚠️ Invalid Link. Please enter a valid URL.", reply_markup=get_cancel_keyboard())
        return
    
    data = await state.get_data()
    from bson.objectid import ObjectId
    
    affiliate_ids = data.get('affiliate_ids', [])
    
    if affiliate_ids:
        object_ids = [ObjectId(uid) for uid in affiliate_ids]
        col_ig_content.update_many(
            {"_id": {"$in": object_ids}},
            {"$set": {"affiliate_link": link}}
        )
        
        log_user_action(message.from_user, "Bulk Added IG Affiliate", f"Count: {len(affiliate_ids)}")
        
        await state.clear()
        await message.answer(
            f"✅ <b>Bulk Affiliate Link Applied!</b>\n\n"
            f"🔗 Link: `{link}`\n"
            f"📊 Applied to {len(affiliate_ids)} items.",
            reply_markup=get_ig_affiliate_menu(),
            parse_mode="HTML"
        )
    else:
        await state.clear()
        await message.answer("❌ Error: No items selected.", reply_markup=get_ig_affiliate_menu())


@router.message(F.text == "✏️ Edit")
async def start_edit_ig_affiliate(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Edit IG Affiliate", "can_add"):
        return
    """Start Edit Affiliate flow"""
    # Check if any IG content has affiliate links
    count = col_ig_content.count_documents({"affiliate_link": {"$exists": True, "$ne": ""}})
    if count == 0:
        return await message.answer(
            "⚠️ <b>No affiliate links found!</b>\n\nAdd an affiliate link first.",
            reply_markup=get_ig_affiliate_menu(),
            parse_mode="HTML"
        )
    
    await state.set_state(IGAffiliateEditStates.waiting_for_selection)
    await send_ig_list_view(message, page=0, mode="ig_affiliate_edit")


@router.message(IGAffiliateEditStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_ig_affiliate_edit_selection(message: types.Message, state: FSMContext):
    """Process IG selection for editing affiliate"""
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_affiliate_menu())
    
    # Handle Pagination
    if message.text.startswith("⬅️ PREV_IGAFFE") or message.text.startswith("➡️ NEXT_IGAFFE"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_ig_list_view(message, page=page, mode="ig_affiliate_edit")
            return
        except: pass
    
    query = message.text.strip()
    content = None
    
    # Try by index (display index)
    if query.isdigit():
        idx = int(query) - 1
        all_contents = list(col_ig_content.find({"affiliate_link": {"$exists": True, "$ne": ""}}).sort("cc_number", 1))
        if 0 <= idx < len(all_contents):
            content = all_contents[idx]
    # Try by CC code
    elif query.upper().startswith("CC"):
        content = col_ig_content.find_one({
            "cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"},
            "affiliate_link": {"$exists": True, "$ne": ""}
        })
    
    if not content:
        await message.answer("❌ Content Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return
    
    await state.update_data(
        content_id=str(content["_id"]),
        cc_code=content["cc_code"],
        name=content["name"],
        old_link=content.get("affiliate_link", "")
    )
    await state.set_state(IGAffiliateEditStates.waiting_for_new_link)
    
    await message.answer(
        f"✅ <b>Selected:</b> {content['cc_code']} - {content['name']}\n\n"
        f"📎 Current Link: {content.get('affiliate_link', 'N/A')}\n\n"
        f"🔗 <b>Enter New Affiliate Link:</b>",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(IGAffiliateEditStates.waiting_for_new_link, ~F.text.startswith("/"))
async def process_ig_affiliate_edit_link(message: types.Message, state: FSMContext):
    """Process new affiliate link"""
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_affiliate_menu())
    
    link = message.text.strip()
    
    # Basic validation
    if "http" not in link:
        await message.answer("⚠️ Invalid Link. Please enter a valid URL.", reply_markup=get_cancel_keyboard())
        return
    
    data = await state.get_data()
    
    # Check if link is same as old link
    if link == data.get('old_link'):
        await message.answer("⚠️ <b>Link is identical to current link.</b>\nNo changes made.", reply_markup=get_ig_affiliate_menu(), parse_mode="HTML")
        await state.clear()
        return

    from bson.objectid import ObjectId
    
    # Update affiliate link
    col_ig_content.update_one(
        {"_id": ObjectId(data['content_id'])},
        {"$set": {"affiliate_link": link}}
    )
    
    log_user_action(message.from_user, "Edited IG Affiliate", f"Code: {data['cc_code']}")
    
    await state.clear()
    await message.answer(
        f"✅ <b>Affiliate Link Updated!</b>\n\n"
        f"🆔 Code: {data['cc_code']}\n"
        f"📝 Content: {data['name']}\n"
        f"🔗 New Link: {link}",
        reply_markup=get_ig_affiliate_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🗑️ Delete")
async def start_delete_ig_affiliate(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete IG Affiliate", "can_add"):
        return
    """Start Delete Affiliate flow"""
    # Check if any IG content has affiliate links
    count = col_ig_content.count_documents({"affiliate_link": {"$exists": True, "$ne": ""}})
    if count == 0:
        return await message.answer(
            "⚠️ <b>No affiliate links found!</b>\n\nNothing to delete.",
            reply_markup=get_ig_affiliate_menu(),
            parse_mode="HTML"
        )
    
    await state.set_state(IGAffiliateDeleteStates.waiting_for_selection)
    await send_ig_list_view(message, page=0, mode="ig_affiliate_delete")


@router.message(IGAffiliateDeleteStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_ig_affiliate_delete_selection(message: types.Message, state: FSMContext):
    """Process IG selection for deleting affiliate"""
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_affiliate_menu())
    
    # Handle Pagination
    if message.text.startswith("⬅️ PREV_IGAFFD") or message.text.startswith("➡️ NEXT_IGAFFD"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_ig_list_view(message, page=page, mode="ig_affiliate_delete")
            return
        except: pass
    
    query = message.text.strip()
    content = None
    
    # Try by index (display index)
    if query.isdigit():
        idx = int(query) - 1
        all_contents = list(col_ig_content.find({"affiliate_link": {"$exists": True, "$ne": ""}}).sort("cc_number", 1))
        if 0 <= idx < len(all_contents):
            content = all_contents[idx]
    # Try by CC code
    elif query.upper().startswith("CC"):
        content = col_ig_content.find_one({
            "cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"},
            "affiliate_link": {"$exists": True, "$ne": ""}
        })
    
    if not content:
        await message.answer("❌ Content Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return
    
    await state.update_data(
        content_id=str(content["_id"]),
        cc_code=content["cc_code"],
        name=content["name"],
        affiliate_link=content.get("affiliate_link", "")
    )
    await state.set_state(IGAffiliateDeleteStates.waiting_for_confirm)
    
    keyboard = [[KeyboardButton(text="✅ CONFIRM"), KeyboardButton(text="❌ CANCEL")]]
    confirm_kb = ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
    
    await message.answer(
        f"⚠️ <b>CONFIRM DELETE AFFILIATE</b>\n\n"
        f"🆔 Code: {content['cc_code']}\n"
        f"📝 Content: {content['name']}\n"
        f"🔗 Link: {content.get('affiliate_link', '')}\n\n"
        f"Are you sure?",
        reply_markup=confirm_kb,
        parse_mode="HTML"
    )


@router.message(IGAffiliateDeleteStates.waiting_for_confirm, ~F.text.startswith("/"))
async def process_ig_affiliate_delete_confirm(message: types.Message, state: FSMContext):
    """Process delete confirmation"""
    if message.text == "✅ CONFIRM":
        data = await state.get_data()
        from bson.objectid import ObjectId
        
        # Remove affiliate link from IG content
        col_ig_content.update_one(
            {"_id": ObjectId(data['content_id'])},
            {"$unset": {"affiliate_link": ""}}
        )
        
        log_user_action(message.from_user, "Deleted IG Affiliate", f"Code: {data['cc_code']}")
        
        await state.clear()
        await message.answer(
            f"🗑️ <b>Affiliate Link Deleted!</b>\n\n"
            f"🆔 Code: {data['cc_code']}\n"
            f"📝 Content: {data['name']}",
            reply_markup=get_ig_affiliate_menu(),
            parse_mode="HTML"
        )
    else:
        await state.clear()
        await message.answer("❌ Cancelled", reply_markup=get_ig_affiliate_menu())


async def send_ig_affiliate_list_view_text(message: types.Message, page=0):
    """Helper to send paginated text list of affiliates"""
    limit = 5  # Limit 5 items per page as requested
    skip = page * limit
    
    query = {"affiliate_link": {"$exists": True, "$ne": ""}}
    total = col_ig_content.count_documents(query)
    contents = list(col_ig_content.find(query).sort("cc_number", 1).skip(skip).limit(limit))
    
    if not contents and page == 0:
        return await message.answer(
            "⚠️ <b>No affiliate links found!</b>\n\nAdd an affiliate link first.",
            reply_markup=get_ig_affiliate_menu(),
            parse_mode="HTML"
        )
    
    text = f"📋 <b>IG CONTENT WITH AFFILIATE LINKS (Page {page+1}):</b>\nResult {skip+1}-{min(skip+len(contents), total)} of {total}\n━━━━━━━━━━━━━━━━━━━━\n\n"
    
    for idx, content in enumerate(contents, start=skip+1):
        text += f"{idx}. <b>{content['cc_code']}</b>\n"
        text += f"   🔗 {content.get('affiliate_link', 'N/A')}\n\n"
    
    text += f"━━━━━━━━━━━━━━━━━━━━\nTotal: <b>{total}</b> affiliate link(s)"
    
    # Pagination Keyboard
    buttons = []
    if page > 0: 
        buttons.append(KeyboardButton(text=f"⬅️ PREV_IGAFF {page}"))
    if (skip + limit) < total: 
        buttons.append(KeyboardButton(text=f"➡️ NEXT_IGAFF {page+2}"))
    
    keyboard = []
    if buttons: keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="◀️ Back")]) # Navigate back to affiliate menu
    
    _ = sys.getsizeof(text) # Basic size check
    if len(text) > 4000:
        # Split logic if dangerously huge (fallback)
        parts = [text[i:i+4000] for i in range(0, len(text), 4000)]
        for part in parts:
             await message.answer(part, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


@router.message(F.text == "📋 List")
async def list_ig_affiliates_handler(message: types.Message):
    if not await check_authorization(message, "List IG Affiliates", "can_list"):
        return
    """List all IG content with affiliate links"""
    await send_ig_affiliate_list_view_text(message, page=0)


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_IGAFF") or m.text.startswith("➡️ NEXT_IGAFF")))
async def ig_affiliate_pagination_handler(message: types.Message):
    """Handle pagination for affiliate text list"""
    try:
        page = int(message.text.split()[-1]) - 1
        await send_ig_affiliate_list_view_text(message, page)
    except:
        await send_ig_affiliate_list_view_text(message, 0)


@router.message(F.text.in_({"📋 LIST", "🔍 SEARCH", "🔗 LINKS"}))
async def not_implemented_handler(message: types.Message):
    """Handler for main menu features not yet implemented"""
    await message.answer("🚧 This feature is coming soon!")


col_purchase_history = db["bot3_purchase_history"]


try:
    try: col_purchase_history.drop_index("purchase_history_ttl_365d")
    except Exception: pass
    col_purchase_history.create_index(
        [("purchased_at", 1)], expireAfterSeconds=31_536_000,
        name="purchase_history_ttl_365d", background=True
    )
    col_purchase_history.create_index([("user_id", 1)],  name="purchase_user_idx",  background=True)
    col_purchase_history.create_index([("item_id", 1)],  name="purchase_item_idx",  background=True)
    logger.info("✅ bot3_purchase_history TTL index set (365-day auto-purge)")
except Exception as _ph_err:
    logger.warning(f"⚠️ purchase_history index warning: {_ph_err}")


def record_store_purchase(
    user_id: int,
    item_id: str,
    item_name: str,
    credits_spent: int,
    username: str = "",
    first_name: str = "",
) -> None:
    """Write a purchase record to bot3_purchase_history. Called from bot1 store purchase flow."""
    try:
        col_purchase_history.insert_one({
            "user_id":       user_id,
            "username":      username,
            "first_name":    first_name,
            "item_id":       item_id,
            "item_name":     item_name,
            "credits_spent": credits_spent,
            "purchased_at":  now_local(),
        })
    except Exception as _pe:
        logger.warning(f"[PURCHASE_HISTORY] Failed to record for {user_id}: {_pe}")


_REWARD_LOW_STOCK_THRESHOLD = 5


def _check_reward_pool_stock() -> None:
    """Check reward pool count and alert MASTER_ADMIN_ID if below threshold. Non-blocking."""
    try:
        import asyncio as _asyncio
        count = col_rewards.count_documents({})
        if count < _REWARD_LOW_STOCK_THRESHOLD:
            async def _alert():
                try:
                    await bot.send_message(
                        MASTER_ADMIN_ID,
                        f"⚠️ <b>Reward Pool Low Stock Alert!</b>\n\n"
                        f"🎁 Only <b>{count} reward{'s' if count != 1 else ''}</b> remaining in the pool.\n\n"
                        f"Add more rewards via <b>🎁 REWARDS → ➕ ADD REWARD</b> to prevent delivery failures.",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
            try:
                loop = _asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(_alert())
            except Exception:
                pass
    except Exception as _se:
        logger.warning(f"[REWARD_STOCK] Stock check failed: {_se}")


async def notify_admin_milestone_hit(
    user_id: int,
    user_name: str,
    tier_name: str,
    badge: str,
    referral_count: int,
) -> None:
    """Send a milestone notification to MASTER_ADMIN_ID. Called when a referral tier fires."""
    try:
        emoji_map = {"starter": "🌟", "silver": "🥈", "gold": "🥇"}
        emoji = emoji_map.get(tier_name.lower(), "🏆")
        await bot.send_message(
            MASTER_ADMIN_ID,
            f"{emoji} <b>Referral Milestone Hit!</b>\n\n"
            f"👤 <b>{user_name}</b> (ID: <code>{user_id}</code>)\n"
            f"🎖 Tier: <b>{badge}</b>\n"
            f"📊 Referrals confirmed: <b>{referral_count}</b>\n\n"
            f"<i>This is auto-notified from the milestone system.</i>",
            parse_mode="HTML"
        )
        log_to_terminal("MILESTONE_ALERT", MASTER_ADMIN_ID, f"{user_name} hit {badge} ({referral_count} refs)")
    except Exception as _me:
        logger.warning(f"[MILESTONE_NOTIFY] Failed: {_me}")


async def weekly_click_reset_scheduler():
    """
    Runs weekly (every Monday at 00:05 local time).
    Rotates clicks_this_week → clicks_last_week for all PDFs and IG content.
    Enables trending direction display in analytics.
    Feature #17.
    """
    while True:
        try:
            now = now_local()
            # Once per ISO week, any time from Monday 00:05 on (catches up after downtime;
            # never rotates twice, which would wipe last week's numbers).
            _iso = now.isocalendar()
            if (now.weekday() > 0 or now.hour > 0 or now.minute >= 5) and claim_once(f"click_rotation:{_iso[0]}-W{_iso[1]:02d}"):
                # Rotate clicks_this_week → clicks_last_week for PDFs
                try:
                    # Use aggregation pipeline update: set last week = this week, zero this week
                    col_pdfs.update_many(
                        {},
                        [{"$set": {
                            "clicks_last_week": {"$ifNull": ["$clicks_this_week", 0]},
                            "clicks_this_week": 0,
                        }}]
                    )
                except Exception as _pdf_e:
                    logger.warning(f"[HEATMAP] PDF click reset failed: {_pdf_e}")

                try:
                    col_ig_content.update_many(
                        {},
                        [{"$set": {
                            "clicks_last_week": {"$ifNull": ["$clicks_this_week", 0]},
                            "clicks_this_week": 0,
                        }}]
                    )
                except Exception as _ig_e:
                    logger.warning(f"[HEATMAP] IG click reset failed: {_ig_e}")

                logger.info("[HEATMAP] Weekly click rotation complete (clicks_this_week → clicks_last_week)")
            await asyncio.sleep(600)   # Check every 10 minutes

        except asyncio.CancelledError:
            break
        except Exception as _we:
            logger.error(f"[HEATMAP] Scheduler error: {_we}")
            await asyncio.sleep(3600)


async def zero_click_content_scanner():
    """
    Runs every Sunday at 23:00 local time.
    Finds PDFs with clicks=0 AND created_at older than 60 days.
    Flags them needs_review=True and sends admin a list.
    Feature #18.
    """
    while True:
        try:
            now = now_local()
            # Sunday 23:00+ once per ISO week (exactly-once across restarts)
            _iso = now.isocalendar()
            if now.weekday() == 6 and now.hour == 23 and claim_once(f"zero_click_scan:{_iso[0]}-W{_iso[1]:02d}"):
                cutoff = now - timedelta(days=60)
                stale_pdfs = list(col_pdfs.find(
                    {
                        "clicks":        {"$not": {"$gt": 0}},   # 0 or never clicked
                        "created_at":    {"$lte": cutoff},
                        "needs_review":  {"$ne": True},
                        "is_scheduled":  {"$ne": True},       # only released content
                    },
                    {"_id": 1, "name": 1, "created_at": 1, "msa_code": 1}
                ))

                if stale_pdfs:
                    # Flag all of them
                    ids = [p["_id"] for p in stale_pdfs]
                    col_pdfs.update_many(
                        {"_id": {"$in": ids}},
                        {"$set": {"needs_review": True, "needs_review_flagged_at": now}}
                    )
                    # Build admin message
                    lines = "\n".join(
                        f"• <code>{_html.escape(str(p.get('msa_code','?')))}</code> — {_html.escape(str(p.get('name',''))[:50])}"
                        for p in stale_pdfs[:20]
                    )
                    try:
                        await bot.send_message(
                            MASTER_ADMIN_ID,
                            f"🔍 <b>Zero-Click Content Review</b>\n\n"
                            f"📋 <b>{len(stale_pdfs)} PDF(s)</b> have 0 clicks and are 60+ days old:\n\n"
                            f"{lines}\n\n"
                            f"⚠️ These have been flagged <code>needs_review=True</code>.\n"
                            f"Review them in <b>📄 PDF MANAGEMENT</b> and delete if stale.",
                            parse_mode="HTML"
                        )
                    except Exception as _ne:
                        logger.warning(f"[ZERO_CLICK] Admin notify failed: {_ne}")

                    logger.info(f"[ZERO_CLICK] Flagged {len(stale_pdfs)} stale PDFs for review")
                else:
                    logger.info("[ZERO_CLICK] No stale PDFs found this week")

            await asyncio.sleep(1800)  # Check every 30 minutes

        except asyncio.CancelledError:
            break
        except Exception as _ze:
            logger.error(f"[ZERO_CLICK] Scanner error: {_ze}")
            await asyncio.sleep(3600)


@router.message(F.text == "🔍 SEARCH CONTENT")
async def search_content_start(message: types.Message, state: FSMContext):
    """Prompt admin to enter a search keyword to find tagged content (Feature #20)."""
    if not await check_authorization(message, "Search Content", "can_list"):
        return

    await message.answer(
        "🔍 <b>Content Search</b>\n\n"
        "Enter a keyword to search across PDF names, descriptions, and tags:\n"
        "<i>(e.g. 'instagram', 'discord', 'growth', 'setup')</i>",
        parse_mode="HTML",
        reply_markup=get_cancel_keyboard()
    )
    await state.set_state("content_search_waiting")


@router.message(StateFilter("content_search_waiting"))
async def content_search_handler(message: types.Message, state: FSMContext):
    if message.text in {"❌ CANCEL", "/cancel"}:
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_cancel_keyboard())

    keyword = message.text.strip().lower()
    if not keyword or len(keyword) < 2:
        await message.answer("⚠️ Enter at least 2 characters.", reply_markup=get_cancel_keyboard())
        return

    await state.clear()

    # Search PDFs: name, description, tags array
    kw_esc = re.escape(keyword)
    pdf_results = list(col_pdfs.find(
        {"$or": [
            {"name":        {"$regex": kw_esc, "$options": "i"}},
            {"description": {"$regex": kw_esc, "$options": "i"}},
            {"tags":        {"$regex": kw_esc, "$options": "i"}},
            {"msa_code":    {"$regex": kw_esc, "$options": "i"}},
        ]},
        {"name": 1, "msa_code": 1, "clicks": 1, "tags": 1}
    ).limit(10))

    ig_results = list(col_ig_content.find(
        {"$or": [
            {"ig_username": {"$regex": kw_esc, "$options": "i"}},
            {"caption":     {"$regex": kw_esc, "$options": "i"}},
            {"tags":        {"$regex": kw_esc, "$options": "i"}},
        ]},
        {"ig_username": 1, "cc_code": 1, "ig_start_clicks": 1, "tags": 1}
    ).limit(5))

    if not pdf_results and not ig_results:
        await message.answer(
            f"🔍 No results for <b>'{keyword}'</b>.\n\n"
            f"<i>Tip: Add tags to content items with ✏️ EDIT to make them searchable.</i>",
            parse_mode="HTML"
        )
        return

    lines = [f"🔍 <b>Search: '{keyword}'</b>\n━━━━━━━━━━━━━━━━━━━━━━━\n"]
    if pdf_results:
        lines.append(f"📄 <b>PDFs ({len(pdf_results)} found):</b>")
        for p in pdf_results:
            tags_str = ", ".join(p.get("tags", [])) or "—"
            lines.append(
                f"  • <code>{p.get('msa_code','?')}</code> — {str(p.get('name',''))[:40]}\n"
                f"    👁 {p.get('clicks',0)} clicks | 🏷 {tags_str}"
            )
    if ig_results:
        lines.append(f"\n📸 <b>IG Content ({len(ig_results)} found):</b>")
        for ig in ig_results:
            tags_str = ", ".join(ig.get("tags", [])) or "—"
            lines.append(
                f"  • <code>{ig.get('cc_code','?')}</code> — @{ig.get('ig_username','?')}\n"
                f"    👁 {ig.get('ig_start_clicks',0)} clicks | 🏷 {tags_str}"
            )

    await message.answer("\n".join(lines), parse_mode="HTML")


async def auto_backup_task():

    """Background task — runs monthly auto-backup with catch-up if schedule was missed."""
    last_successful_month_key = None

    while True:
        try:
            now = now_local()
            month_key = f"{now.year}-{now.month:02d}"
            scheduled_window = (now.day == 1 and now.hour == 2)

            auto_exists_this_month = col_backups.count_documents({
                "backup_type": "auto",
                "year": now.year,
                "month_num": now.month,
            }) > 0

            # Catch-up mode ensures a monthly backup still happens even if bot was offline at 2 AM.
            needs_catchup = (now.day >= 1) and (not auto_exists_this_month)
            should_run_now = scheduled_window or needs_catchup

            if should_run_now and month_key != last_successful_month_key:
                trigger_reason = "scheduled (1st day at 2 AM)" if scheduled_window else "catch-up (missed schedule window)"
                logger.info(f"🔄 Starting monthly auto-backup: {trigger_reason}")

                success, filepath, metadata = await create_backup_file(auto=True)

                if success and metadata:
                    last_successful_month_key = month_key
                    logger.info(f"✅ Auto-backup completed: {metadata['filename']}")
                    caption = (
                        f"✅ <b>MONTHLY AUTO-BACKUP</b>\n\n"
                        f"📦 <b>File:</b> <code>{metadata['filename']}</code>\n"
                        f"💾 <b>Size:</b> {metadata['file_size_mb']:.2f} MB\n"
                        f"🕐 <b>Created:</b> {metadata['created_at_str']}\n\n"
                        f"<b>📊 Contents:</b>\n"
                        f"├ 📄 pdfs.json — {metadata['pdfs_count']} records\n"
                        f"├ 📸 ig_content.json — {metadata['ig_count']} records\n"
                        f"├ 👤 admins.json — {metadata['admins_count']} records\n"
                        f"├ 🚫 banned_users.json — {metadata['banned_count']} records\n"
                        f"├ ⚙️ settings.json\n"
                        f"├ 📝 logs.json (last 500)\n"
                        f"└ 📋 metadata.json\n\n"
                        f"<b>🎯 Click Stats:</b>\n"
                        f"├ 📸 IG: {metadata['total_ig_clicks']:,}\n"
                        f"├ ▶️ YT: {metadata['total_yt_clicks']:,}\n"
                        f"├ 📸 IGCC: {metadata['total_igcc_clicks']:,}\n"
                        f"└ 🔑 YT Code: {metadata['total_ytcode_clicks']:,}\n\n"
                        f"🔄 Trigger: {trigger_reason}."
                    )
                    try:
                        await bot.send_document(
                            MASTER_ADMIN_ID,
                            types.FSInputFile(filepath),
                            caption=caption,
                            parse_mode="HTML"
                        )
                    except Exception as send_err:
                        logger.error(f"❌ Could not send auto-backup file: {send_err}")
                        await bot.send_message(
                            MASTER_ADMIN_ID,
                            f"✅ <b>Auto-backup created</b> but file could not be sent to Telegram.\n"
                            f"📦 File: <code>{metadata['filename']}</code>\n"
                            f"❌ Error: <code>{send_err}</code>",
                            parse_mode="HTML"
                        )
                else:
                    try:
                        await bot.send_message(
                            MASTER_ADMIN_ID,
                            f"🚨 <b>AUTO-BACKUP FAILED!</b>\n\n"
                            f"⚠️ The monthly backup could not be created.\n"
                            f"📌 Trigger: <b>{trigger_reason}</b>\n"
                            f"📅 Date: {now.strftime('%B %d, %Y')}\n"
                            f"🕐 Time: {now.strftime('%I:%M %p')}\n\n"
                            f"Please check the system immediately!",
                            parse_mode="HTML"
                        )
                    except:
                        logger.error("Could not notify admin of backup failure!")

                # Sleep 2 hours to avoid re-triggering on the same day
                await asyncio.sleep(7200)
            else:
                # Check every hour
                await asyncio.sleep(3600)

        except Exception as e:
            logger.error(f"❌ Auto-backup task error: {e}")
            try:
                await bot.send_message(
                    MASTER_ADMIN_ID,
                    f"🚨 <b>BACKUP SYSTEM ERROR!</b>\n\n"
                    f"❌ Error: <code>{str(e)}</code>\n"
                    f"🕐 Time: {now_local().strftime('%I:%M %p')}\n\n"
                    f"The auto-backup system encountered an error.",
                    parse_mode="HTML"
                )
            except:
                logger.error("Could not notify admin of backup system error!")
            await asyncio.sleep(3600)

