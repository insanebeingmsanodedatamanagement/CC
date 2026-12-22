"""Bot 2 module: `bot2.handlers.power_tools`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import datetime
from datetime import timedelta
import asyncio
import html
import time

from bot2.services.core_services import _parse_custom_buttons
from bot2.services.once import claim_once
from bot2.config import MASTER_ADMIN_ID, OWNER_ID, _fmt_12h, bot, bot_1, format_datetime, logger, now_local, safe_format_date
from bot2.database import client, col_admins, col_banned_users, col_broadcasts, col_cleanup_backups, col_cleanup_logs, col_msa_ids, col_referrals, col_support_tickets, col_suspended_features, col_user_tracking, col_user_verification, connect_db, db
from bot2.handlers.core import broadcast_handler
from bot2.services.core_services import CATEGORY_MAP, FindStates, PowerStates, bot2_health, get_category_menu, get_category_prompt_text, get_power_menu, get_sched_back_menu, get_sched_broadcast_menu, get_sched_type_menu, has_permission, is_admin, log_action, reindex_broadcasts

router = Router(name="bot2_power_tools")

async def automated_database_cleanup():
    """
    Automated cleanup that runs daily at 3 AM
    - Cleans broadcasts older than 90 days (backed up before deletion)
    - Support tickets are PERMANENT — never auto-deleted
    - Auto-backup to MongoDB (cloud-safe, works on Render/Heroku/Railway)
    """
    now = now_local()
    print("\n🧹 ═══════════════════════════════════════")
    print("🧹 AUTOMATED DATABASE CLEANUP")
    print(f"🧹 Started at: {now.strftime('%Y-%m-%d %H:%M:%S')}")
    print("🧹 ═══════════════════════════════════════\n")
    
    cleanup_stats = {
        "cleanup_date": now,
        "tickets_deleted": 0,
        "broadcasts_deleted": 0,
        "backup_created": False,
        "old_backups_deleted": 0
    }
    
    try:
        # === GET BROADCASTS TO BACKUP BEFORE DELETION ===
        # Tickets are permanent records — never backed-up-then-deleted here
        old_broadcasts = list(col_broadcasts.find({
            "created_at": {"$lt": now - timedelta(days=90)}
        }))
        
        # === SAVE BROADCAST BACKUP TO MONGODB (Cloud-Safe!) ===
        if old_broadcasts:
            backup_doc = {
                "backup_date": now,
                "broadcasts_count": len(old_broadcasts),
                "broadcasts": old_broadcasts
            }
            
            col_cleanup_backups.insert_one(backup_doc)
            cleanup_stats['backup_created'] = True
            
            print("💾 Broadcast backup saved to MongoDB (cloud-safe)")
            print(f"   📢 Broadcasts backed up: {len(old_broadcasts)}\n")
        else:
            print("📦 No broadcasts old enough to delete\n")
        
        # === CLEANUP OLD BACKUPS IN MONGODB (Keep only last 30) ===
        backup_count = col_cleanup_backups.count_documents({})
        
        if backup_count > 30:
            # Get oldest backups to delete
            old_backups = list(col_cleanup_backups.find({}).sort("backup_date", 1).limit(backup_count - 30))
            old_backup_ids = [b['_id'] for b in old_backups]
            
            result = col_cleanup_backups.delete_many({"_id": {"$in": old_backup_ids}})
            cleanup_stats['old_backups_deleted'] = result.deleted_count
            
            print(f"🧹 Deleted {result.deleted_count} old backups from MongoDB")
            print("📦 Kept: 30 most recent backups\n")
        else:
            print(f"📦 MongoDB backups: {backup_count}/30 (no cleanup needed)\n")
        
        # === TICKETS ARE PERMANENT — no auto-deletion ever ===
        cleanup_stats['tickets_deleted'] = 0
        print("🎫 Support tickets: permanent records — no auto-deletion")
        
        # === CLEANUP OLD BROADCASTS (90+ days) ===
        cutoff_date_broadcasts = now - timedelta(days=90)
        result_broadcasts = col_broadcasts.delete_many({
            "created_at": {"$lt": cutoff_date_broadcasts}
        })
        cleanup_stats['broadcasts_deleted'] = result_broadcasts.deleted_count
        
        if result_broadcasts.deleted_count > 0:
            print(f"📢 Deleted {result_broadcasts.deleted_count} old broadcasts (>90 days)")
        else:
            print("📢 No old broadcasts to delete")
        
        # === SAVE CLEANUP LOG TO MONGODB ===
        col_cleanup_logs.insert_one(cleanup_stats)
        
        # Keep only last 30 logs in MongoDB
        log_count = col_cleanup_logs.count_documents({})
        if log_count > 30:
            old_logs = list(col_cleanup_logs.find({}).sort("cleanup_date", 1).limit(log_count - 30))
            old_log_ids = [log['_id'] for log in old_logs]
            col_cleanup_logs.delete_many({"_id": {"$in": old_log_ids}})
            print("📋 Cleaned up old logs (kept last 30)")
        
        print("\n✅ Cleanup completed successfully!")
        print(f"   🗑️ Total deleted: {cleanup_stats['tickets_deleted'] + cleanup_stats['broadcasts_deleted']} items")
        print("   💾 Backup: Stored in MongoDB (cloud-safe)")
        print("   📋 Log: Saved to cleanup_logs collection")
        
    except Exception as e:
        print(f"❌ Cleanup failed: {str(e)}")
        cleanup_stats['error'] = str(e)
        cleanup_stats['cleanup_date'] = now
        col_cleanup_logs.insert_one(cleanup_stats)
    
    print("\n🧹 ═══════════════════════════════════════")
    print(f"🧹 Cleanup finished at: {now_local().strftime('%Y-%m-%d %H:%M:%S')}")
    print("🧹 ═══════════════════════════════════════\n")
    
    return cleanup_stats


def build_daily_report() -> str:
    """
    Thin synchronous wrapper around generate_daily_report().
    The real report is built by generate_daily_report() (async, live DB).
    This stub is kept for backward compat — any legacy sync callers will get a
    basic fallback; actual scheduling uses generate_daily_report() directly.
    """
    now = now_local()
    period = "🌅 MORNING" if now.hour < 12 else "🌆 EVENING"
    report_time = now.strftime("%B %d, %Y  %I:%M %p")
    uptime = now - bot2_health.get("bot_start_time", now)
    h = int(uptime.total_seconds() // 3600)
    m = int((uptime.total_seconds() % 3600) // 60)
    return (
        f"📊 **DAILY {period} REPORT**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🗓 **{report_time}**\n\n"
        f"⚡ **BOT 2 — SYSTEM STATUS**\n"
        f"• Status: ✅ Online | Uptime: `{h}h {m}m`\n"
        f"• Auto-Healer: ✅ Active | Watchdog: ✅ Hourly\n"
        f"• Errors Caught: `{bot2_health.get('errors_caught', 0)}` "
        f"| Auto-Healed: `{bot2_health.get('auto_healed', 0)}` "
        f"| Alerts Sent: `{bot2_health.get('owner_notified', 0)}`\n\n"
        f"_Full live report runs via generate_daily_report() at 8:40 AM/PM_\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"_Auto-report · Next in 12h_"
    )


async def schedule_daily_cleanup():
    """Schedule cleanup to run daily at 3 AM"""
    while True:
        now = now_local()
        
        # Calculate next 3 AM
        next_run = now.replace(hour=3, minute=0, second=0, microsecond=0)
        if now.hour >= 3:
            next_run += timedelta(days=1)
        
        # Calculate seconds until next run
        seconds_until_run = (next_run - now).total_seconds()
        
        print(f"🕒 Next automated cleanup scheduled for: {next_run.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"⏰ Time until cleanup: {seconds_until_run / 3600:.1f} hours\n")
        
        # Wait until 3 AM
        await asyncio.sleep(seconds_until_run)
        
        # Run cleanup
        await automated_database_cleanup()
        
        # Wait 1 hour before checking again (prevents multiple runs)
        await asyncio.sleep(3600)


_bot2_last_alert: dict = {}


async def notify_master_admin(error_type: str, error_msg: str, severity: str = "ERROR", auto_healed: bool = False):
    """Instantly notify owner (MASTER_ADMIN_ID) of any error via Telegram — with per-type deduplication"""
    try:
        # --- Cooldown / deduplication to prevent notification spam ---
        _alert_cooldowns = {"CRITICAL": 120, "ERROR": 600, "WARNING": 1800}
        cooldown = _alert_cooldowns.get(severity, 600)
        alert_key = f"{severity}:{error_type}"
        last_sent = _bot2_last_alert.get(alert_key)
        if last_sent:
            elapsed = (now_local() - last_sent).total_seconds()
            if elapsed < cooldown:
                print(f"[BOT2] Suppressing {severity} alert '{error_type}' (cooldown {cooldown - elapsed:.0f}s left)")
                return
        _bot2_last_alert[alert_key] = now_local()
        # --- end cooldown ---

        bot2_health["owner_notified"] += 1
        emoji = {"CRITICAL": "🔴", "ERROR": "🟠", "WARNING": "🟡"}.get(severity, "🟡")
        heal_status = "✅ AUTO-HEALED" if auto_healed else "❌ NEEDS ATTENTION"
        uptime = now_local() - bot2_health["bot_start_time"]
        h = int(uptime.total_seconds() // 3600)
        m = int((uptime.total_seconds() % 3600) // 60)

        msg = (
            f"{emoji} <b>BOT 2 ALERT — {severity}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Type:</b> <code>{html.escape(str(error_type))}</code>\n"
            f"<b>Status:</b> {heal_status}\n\n"
            f"<b>Error:</b>\n<pre>{html.escape(str(error_msg)[:1500])}</pre>\n\n"
            f"<b>Stats:</b>\n"
            f"• Uptime: {h}h {m}m\n"
            f"• Errors Caught: {bot2_health['errors_caught']}\n"
            f"• Auto-Healed: {bot2_health['auto_healed']}\n"
            f"• Alerts Sent: {bot2_health['owner_notified']}\n\n"
            f"<b>Time:</b> {now_local().strftime('%B %d, %Y — %I:%M:%S %p')}"
        )

        await bot.send_message(MASTER_ADMIN_ID, msg, parse_mode="HTML")
        print(f"📢 [ALERT] Notified owner: {severity} — {error_type}")
    except Exception as e:
        print(f"❌ Failed to notify owner: {e}")


async def bot2_auto_heal(error_type: str, error: Exception) -> bool:
    """Attempt automatic recovery before escalating to owner"""
    try:
        print(f"🏥 [AUTO-HEAL] Attempting recovery: {error_type}")
        err_str = str(error).lower()

        # MongoDB / DB connection issues
        if any(k in err_str for k in ["mongo", "database", "pymongo", "connection refused"]):
            print("🔌 [AUTO-HEAL] Reconnecting to MongoDB & rebinding collections...")
            try:
                if connect_db(is_reconnect=True):
                    client.admin.command('ping')
                    print("✅ [AUTO-HEAL] MongoDB reconnected & collections rebound!")
                    bot2_health["auto_healed"] += 1
                    bot2_health["consecutive_failures"] = 0
                    return True
                else:
                    print("❌ [AUTO-HEAL] MongoDB reconnect failed")
                    return False
            except Exception as e:
                print(f"❌ [AUTO-HEAL] MongoDB reconnect failed: {e}")
                return False

        # Timeout / network blips
        elif any(k in err_str for k in ["timeout", "timed out", "temporarily unavailable"]):
            print("⏱️ [AUTO-HEAL] Timeout — waiting 2s and continuing...")
            await asyncio.sleep(2)
            bot2_health["auto_healed"] += 1
            bot2_health["consecutive_failures"] = 0
            return True

        # Telegram rate limit
        elif "retry after" in err_str or "flood" in err_str or "too many requests" in err_str:
            wait = 5
            try:
                import re
                m = re.search(r'retry after (\d+)', err_str)
                if m:
                    wait = int(m.group(1)) + 1
            except Exception:
                pass
            print(f"⏳ [AUTO-HEAL] Rate limit — waiting {wait}s...")
            await asyncio.sleep(wait)
            bot2_health["auto_healed"] += 1
            bot2_health["consecutive_failures"] = 0
            return True

        # Generic connection error
        elif any(k in err_str for k in ["connection", "network", "socket", "ssl"]):
            print("🔄 [AUTO-HEAL] Connection issue — waiting 5s...")
            await asyncio.sleep(5)
            bot2_health["auto_healed"] += 1
            bot2_health["consecutive_failures"] = 0
            return True

        # Telegram bad request — "can't parse entities" (markdown error) → silent suppress
        elif "can't parse entities" in err_str or "parse entities" in err_str or "byte offset" in err_str:
            print("📝 [AUTO-HEAL] Markdown parse error — silently suppressed (no user impact)")
            bot2_health["auto_healed"] += 1
            bot2_health["consecutive_failures"] = 0
            return True

        # Telegram bad request — message edit failures (too old, deleted, already same content)
        elif any(k in err_str for k in ["message can't be edited", "message is not modified", "message to edit not found"]):
            print("✏️ [AUTO-HEAL] Edit-message error suppressed — message is old/deleted/unchanged")
            bot2_health["auto_healed"] += 1
            bot2_health["consecutive_failures"] = 0
            return True

        # Telegram bad request — bad request misc (bot blocked, chat not found, etc.)
        elif "bad request" in err_str and any(k in err_str for k in [
            "chat not found", "user not found", "bot was blocked",
            "deactivated", "kicked", "not enough rights", "member list is inaccessible"
        ]):
            print("🤖 [AUTO-HEAL] Telegram user/chat issue suppressed (user-side, not our fault)")
            bot2_health["auto_healed"] += 1
            bot2_health["consecutive_failures"] = 0
            return True

        # DuplicateKeyError — MongoDB index conflict (e.g. index_1 null collision)
        elif (error_type == "DuplicateKeyError" or "duplicate key error" in err_str) and (
            "bot2_broadcasts" in err_str and "index" in err_str
        ):
            print("🔑 [AUTO-HEAL] DuplicateKeyError detected — fixing index_1 and cleaning null index fields...")
            try:
                col_broadcasts.update_many({"status": "scheduled"}, {"$unset": {"index": ""}})
                col_broadcasts.update_many({"index": None}, {"$unset": {"index": ""}})
                existing_idxs = col_broadcasts.index_information()
                if "index_1" in existing_idxs and not existing_idxs["index_1"].get("sparse", False):
                    col_broadcasts.drop_index("index_1")
                col_broadcasts.create_index("index", unique=True, sparse=True)
                reindex_broadcasts()
                _reindex_scheduled_broadcasts()
                print("✅ [AUTO-HEAL] DuplicateKeyError healed successfully!")
                bot2_health["auto_healed"] += 1
                bot2_health["consecutive_failures"] = 0
                return True
            except Exception as heal_err:
                print(f"❌ [AUTO-HEAL] DuplicateKeyError repair failed: {heal_err}")
                return False

        else:
            print(f"❓ [AUTO-HEAL] Unknown error type, cannot auto-heal: {error_type}")
            return False

    except Exception as ex:
        print(f"❌ [AUTO-HEAL] Healing itself failed: {ex}")
        return False


import traceback


_recent_error_times: list = []
_CRITICAL_WINDOW_SECS = 300   # 5+ unhandled errors within 5 minutes = CRITICAL
_CRITICAL_BURST = 5


async def bot2_global_error_handler(event: types.ErrorEvent):
    """Global error handler — catches ALL unhandled errors in bot2 handlers."""
    exception = event.exception
    try:
        err_type = type(exception).__name__
        err_msg = str(exception)
        tb = "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))
        logger.error(f"[BOT2 ERROR] {err_type}: {err_msg[:300]}\n{tb[-2000:]}")

        bot2_health["errors_caught"] += 1
        bot2_health["last_error"] = now_local()
        bot2_health["last_error_type"] = err_type

        healed = await bot2_auto_heal(err_type, exception)

        # Escalate only on a real burst (the old counter never reset, so after 5 errors
        # ever, EVERY later error was reported as CRITICAL)
        now_ts = time.monotonic()
        if not healed:
            _recent_error_times.append(now_ts)
        while _recent_error_times and now_ts - _recent_error_times[0] > _CRITICAL_WINDOW_SECS:
            _recent_error_times.pop(0)
        bot2_health["consecutive_failures"] = len(_recent_error_times)

        err_lower = err_msg.lower()
        if len(_recent_error_times) >= _CRITICAL_BURST or "fatal" in err_lower:
            severity = "CRITICAL"
        elif healed:
            severity = "WARNING"
        else:
            severity = "ERROR"

        # Telegram operational noise — never worth an owner alert
        _silent_patterns = [
            "can't parse entities", "message can't be edited",
            "message is not modified", "message to edit not found",
            "message to delete not found", "query is too old",
            "chat not found", "user not found",
            "bot was blocked", "deactivated", "kicked",
        ]
        is_silent = any(p in err_lower for p in _silent_patterns)

        if not is_silent and (not healed or severity == "CRITICAL"):
            await notify_master_admin(err_type, f"{err_msg}\n\n{tb[-700:]}", severity, healed)

            # Tell the admin who pressed the button that it failed (instead of silence)
            try:
                upd = event.update
                target = (upd.message if upd and upd.message else
                          upd.callback_query.message if upd and upd.callback_query else None)
                if upd and upd.callback_query:
                    await upd.callback_query.answer("⚠️ That action failed — details sent to the owner.", show_alert=True)
                elif target:
                    await target.answer("⚠️ That action failed — details were sent to the owner. Please try again.")
            except Exception:
                pass
        return True

    except Exception as handler_err:
        logger.critical(f"Bot2 error handler crashed: {handler_err}")
        try:
            await bot.send_message(
                MASTER_ADMIN_ID,
                f"🔴 <b>BOT 2 — ERROR HANDLER CRASHED</b>\n<code>{html.escape(str(handler_err)[:300])}</code>",
                parse_mode="HTML"
            )
        except Exception:
            pass
        return False


col_admin_audit_log = db["bot2_admin_audit_log"]


try:
    try: col_admin_audit_log.drop_index("admin_audit_ttl_90d")
    except Exception: pass
    col_admin_audit_log.create_index(
        [("timestamp", 1)], expireAfterSeconds=7_776_000,
        name="admin_audit_ttl_90d", background=True
    )
    col_admin_audit_log.create_index([("admin_id", 1)], name="audit_admin_idx", background=True)
    col_admin_audit_log.create_index([("action", 1)],   name="audit_action_idx", background=True)
    print("✅ bot2_admin_audit_log TTL index set (90-day auto-purge)")
except Exception as _audit_err:
    print(f"⚠️ admin_audit_log index warning: {_audit_err}")


def log_admin_action(
    admin_id: int,
    action: str,
    details: str = "",
    target_user_id: int = None,
    admin_name: str = "",
) -> None:
    """Write a record to bot2_admin_audit_log. Non-blocking best-effort."""
    try:
        doc = {
            "admin_id":      admin_id,
            "admin_name":    admin_name,
            "action":        action,
            "details":       details,
            "timestamp":     now_local(),
        }
        if target_user_id is not None:
            doc["target_user_id"] = target_user_id
        col_admin_audit_log.insert_one(doc)
    except Exception:
        pass  # Non-fatal — never let audit logging break the main flow


col_daily_stats = db["bot2_daily_stats"]


try:
    col_daily_stats.create_index([("date", 1)], unique=True, name="daily_stats_date_idx", background=True)
    # 90-day TTL so historical stats self-clean
    try: col_daily_stats.drop_index("daily_stats_ttl_90d")
    except Exception: pass
    col_daily_stats.create_index(
        [("recorded_at", 1)], expireAfterSeconds=7_776_000,
        name="daily_stats_ttl_90d", background=True
    )
    print("✅ bot2_daily_stats ready (anomaly detection baseline storage)")
except Exception as _ds_err:
    print(f"⚠️ daily_stats index warning: {_ds_err}")


async def anomaly_detection_scheduler():
    """
    Runs every 24 hours (at midnight UTC).
    1. Snapshot today's metrics → col_daily_stats.
    2. Compare to 7-day average — alert owner if any metric drops >50%.
    Feature #11.
    """
    while True:
        # Measure COMPLETE days only: run at 23:55 local. (Running at boot / every 24h from
        # boot compared a partial day against full-day averages → false "anomaly" alerts.)
        _now = now_local()
        _next = _now.replace(hour=23, minute=55, second=0, microsecond=0)
        if _next <= _now:
            _next += timedelta(days=1)
        await asyncio.sleep((_next - _now).total_seconds())
        try:
            now  = now_local()
            today_key = now.strftime("%Y-%m-%d")

            # ── Snapshot today's metrics ─────────────────────────────────────
            yesterday_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            new_users_today  = col_user_verification.count_documents({"first_start": {"$gte": yesterday_start}})
            vault_joins_today = col_user_verification.count_documents({"vault_joined": True, "first_start": {"$gte": yesterday_start}})
            tickets_today    = col_support_tickets.count_documents({"created_at": {"$gte": yesterday_start}})

            snapshot = {
                "date":         today_key,
                "recorded_at":  now,
                "new_users":    new_users_today,
                "vault_joins":  vault_joins_today,
                "tickets":      tickets_today,
            }
            col_daily_stats.update_one(
                {"date": today_key},
                {"$set": snapshot},
                upsert=True
            )

            # ── Compute 7-day averages from last 7 records ───────────────────
            last7 = list(col_daily_stats.find(
                {"date": {"$lt": today_key}},
                {"new_users": 1, "vault_joins": 1, "tickets": 1}
            ).sort("date", -1).limit(7))

            if len(last7) >= 3:  # Need at least 3 days to detect anomalies
                metrics = {
                    "New Users":   (new_users_today,  sum(d.get("new_users", 0) for d in last7) / len(last7)),
                    "Vault Joins": (vault_joins_today, sum(d.get("vault_joins", 0) for d in last7) / len(last7)),
                    "Tickets":     (tickets_today,     sum(d.get("tickets", 0) for d in last7) / len(last7)),
                }
                anomalies = []
                for name, (today_val, avg) in metrics.items():
                    if avg > 2 and today_val < avg * 0.5:  # >50% below average
                        pct = int((1 - today_val / avg) * 100) if avg else 0
                        anomalies.append(f"• {name}: {today_val} today vs avg {avg:.1f} ({pct}% below)")

                if anomalies:
                    alert_text = (
                        f"⚠️ <b>Anomaly Detected — {today_key}</b>\n\n"
                        + "\n".join(anomalies) + "\n\n"
                        + "<i>Check funnel for issues. Could be a source-side problem.</i>"
                    )
                    try:
                        await bot.send_message(OWNER_ID, alert_text, parse_mode="HTML")
                        log_action("ANOMALY_ALERT", OWNER_ID, "Sent anomaly alert", bot="bot2")
                    except Exception as _alert_err:
                        print(f"[ANOMALY] Alert send failed: {_alert_err}")

            logger.info(f"[ANOMALY] Snapshot saved for {today_key}: "
                        f"users={new_users_today}, joins={vault_joins_today}, tickets={tickets_today}")

        except asyncio.CancelledError:
            break
        except Exception as _e:
            logger.error(f"[ANOMALY] Scheduler error: {_e}")

        await asyncio.sleep(120)  # step past 23:55 before computing the next run


@router.message(F.text.in_({"📈 GROWTH TRENDS", "📈 GROWTH"}))
async def growth_trends_handler(message: types.Message):
    """Show weekly user growth trends from anomaly detection baseline (Feature #15)."""
    if not await is_admin(message.from_user.id):
        return
    loading = await message.answer("📊 Compiling growth trends...")

    try:
        last30 = list(col_daily_stats.find(
            {}, {"date": 1, "new_users": 1, "vault_joins": 1}
        ).sort("date", -1).limit(30))
        last30.reverse()  # oldest first

        if not last30:
            await loading.edit_text("⚠️ No baseline data yet. Growth tracking will populate after 24 hours.")
            return

        # Group into weeks
        weeks = {}
        for day in last30:
            try:
                from datetime import datetime as _dt
                d = _dt.strptime(day["date"], "%Y-%m-%d")
                week_label = f"W{d.isocalendar()[1]} ({d.strftime('%b %d')}–)"
                weeks.setdefault(week_label, []).append(day)
            except Exception:
                continue

        lines = ["📈 <b>User Growth — Last 30 Days</b>\n━━━━━━━━━━━━━━━━━━━━━━━\n"]
        prev_new = None
        for week_label, days in list(weeks.items())[-4:]:  # last 4 weeks
            total_new   = sum(d.get("new_users", 0) for d in days)
            total_joins = sum(d.get("vault_joins", 0) for d in days)
            trend = ""
            if prev_new is not None and prev_new > 0:
                change = int((total_new - prev_new) / prev_new * 100)
                trend = f" ({'🔺' if change >= 0 else '🔻'} {change:+d}%)"
            lines.append(
                f"<b>{week_label}</b>{trend}\n"
                f"  👤 New Users: <b>{total_new}</b>\n"
                f"  🏛️ Vault Joins: <b>{total_joins}</b>\n"
            )
            prev_new = total_new

        await loading.edit_text("\n".join(lines), parse_mode="HTML")

    except Exception as _e:
        await loading.edit_text(f"❌ Error generating growth trends: {_e}")


@router.message(F.text.in_({"📋 EXPORT CSV", "📋 EXPORT USERS"}))
async def export_users_csv(message: types.Message):
    """Generate and send CSV of all vault members with key fields (Feature #16)."""
    if not await is_admin(message.from_user.id):
        return
    loading = await message.answer("⏳ Generating user export CSV...")

    try:
        import csv
        import io as _io

        vault_users = list(col_user_verification.find(
            {"vault_joined": True},
            {"user_id": 1, "first_name": 1, "username": 1, "first_start": 1, "initial_source": 1}
        ))

        # Build CSV in memory
        output = _io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["user_id", "first_name", "username", "joined_date", "source", "msa_id", "credit_balance", "referral_count"])

        for u in vault_users:
            uid = u["user_id"]
            # MSA ID
            msa_doc = col_msa_ids.find_one({"user_id": uid}, {"msa_id": 1})
            msa_id  = msa_doc.get("msa_id", "") if msa_doc else ""
            # Credits
            cr_doc  = db["bot1_msa_credits"].find_one({"user_id": uid}, {"balance": 1})
            balance = cr_doc.get("balance", 0) if cr_doc else 0
            # Referrals
            ref_count = col_referrals.count_documents({"referrer_id": uid, "status": "confirmed"})
            # Join date
            joined = u.get("first_start")
            joined_str = joined.strftime("%Y-%m-%d") if joined else ""

            writer.writerow([
                uid,
                u.get("first_name", ""),
                u.get("username", ""),
                joined_str,
                u.get("initial_source", "UNKNOWN"),
                msa_id,
balance,
                ref_count,
            ])

        csv_bytes = output.getvalue().encode("utf-8")
        from aiogram.types import BufferedInputFile
        now_str = now_local().strftime("%Y%m%d_%H%M")
        filename = f"vault_members_{now_str}.csv"

        await message.answer_document(
            BufferedInputFile(csv_bytes, filename=filename),
            caption=f"📋 <b>Vault Member Export</b>\n\n"
                    f"👥 Total: <b>{len(vault_users)}</b> vault members\n"
                    f"📅 Generated: {now_local().strftime('%Y-%m-%d %H:%M')}",
            parse_mode="HTML"
        )
        await loading.delete()
        log_admin_action(message.from_user.id, "EXPORT_CSV", f"{len(vault_users)} vault members exported", admin_name=message.from_user.first_name or "")
        log_action("EXPORT_CSV", message.from_user.id, f"Exported {len(vault_users)} users", bot="bot2")

    except Exception as _e:
        await loading.edit_text(f"❌ Export failed: {_e}")


try:
    col_credit_adjustments   = db["bot2_credit_adjustments"]
    col_ticket_notifications = db["bot2_ticket_notifications"]

    # bot2_credit_adjustments — 365-day TTL
    try: col_credit_adjustments.drop_index("cr_adj_ttl_365d")
    except Exception: pass
    col_credit_adjustments.create_index(
        [("timestamp", 1)], expireAfterSeconds=31_536_000,
        name="cr_adj_ttl_365d", background=True
    )
    col_credit_adjustments.create_index([("user_id", 1)], name="cr_adj_uid_idx", background=True)

    # bot2_ticket_notifications — 30-day TTL
    try: col_ticket_notifications.drop_index("tk_notif_ttl_30d")
    except Exception: pass
    col_ticket_notifications.create_index(
        [("notified_at", 1)], expireAfterSeconds=2_592_000,
        name="tk_notif_ttl_30d", background=True
    )
    col_ticket_notifications.create_index([("ticket_id", 1)], unique=True, name="tk_notif_tid_idx", background=True)

    print("✅ Power Features DB collections ready (bot2_credit_adjustments, bot2_ticket_notifications)")
except Exception as _pf_col_err:
    print(f"⚠️ Power features collection init warning: {_pf_col_err}")


@router.message(F.text == "🔍 USER SEARCH")
async def user_search_handler(message: types.Message, state: FSMContext):
    """F1: Full user search — name, @username, MSA ID, or Telegram ID."""
    if not await is_admin(message.from_user.id):
        return
    await state.set_state(FindStates.waiting_for_search)
    await message.answer(
        "🔍 <b>USER SEARCH</b>\n\n"
        "Search by any of:\n"
        "• <code>MSA+042...</code> — MSA ID\n"
        "• <code>123456789</code> — Telegram ID\n"
        "• <code>@username</code> — Telegram username\n"
        "• <code>John</code> — First name (partial match)\n\n"
        "Type ⬅️ BACK to return.",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


async def _resolve_user_from_query(search_clean: str) -> tuple:
    """
    F1 helper: resolve user_id + tracking_doc + msa_doc from any search type.
    Returns (user_id, tracking_doc, msa_doc, uv_doc) or (None, None, None, None) if not found.
    Supports: MSA ID, numeric Telegram ID, @username, first_name partial match.
    """
    tracking_doc = None
    msa_doc      = None
    uv_doc       = None

    s = search_clean.strip()

    if s.upper().startswith("MSA"):
        msa_doc      = col_msa_ids.find_one({"msa_id": s.upper()})
        tracking_doc = col_user_tracking.find_one({"user_id": (msa_doc or {}).get("user_id")})

    elif s.isdigit():
        uid          = int(s)
        tracking_doc = col_user_tracking.find_one({"user_id": uid})
        msa_doc      = col_msa_ids.find_one({"user_id": uid})
        if not tracking_doc and not msa_doc:
            uv_doc = col_user_verification.find_one({"user_id": uid})

    elif s.startswith("@"):
        uname = s[1:].lower()
        # Search user_tracking first, then user_verification
        tracking_doc = col_user_tracking.find_one(
            {"username": {"$regex": f"^{uname}$", "$options": "i"}}
        )
        if not tracking_doc:
            uv_doc = col_user_verification.find_one(
                {"username": {"$regex": f"^{uname}$", "$options": "i"}},
                {"user_id": 1, "first_name": 1, "username": 1}
            )
        if tracking_doc:
            msa_doc = col_msa_ids.find_one({"user_id": tracking_doc["user_id"]})
        elif uv_doc:
            msa_doc = col_msa_ids.find_one({"user_id": uv_doc["user_id"]})

    else:
        # Partial first_name search — up to 5 matches
        candidates = list(col_user_verification.find(
            {"first_name": {"$regex": s, "$options": "i"}},
            {"user_id": 1, "first_name": 1, "username": 1}
        ).limit(5))
        if len(candidates) == 1:
            uv_doc       = candidates[0]
            tracking_doc = col_user_tracking.find_one({"user_id": uv_doc["user_id"]})
            msa_doc      = col_msa_ids.find_one({"user_id": uv_doc["user_id"]})
        elif len(candidates) > 1:
            # Return special multi-result signal
            return "MULTI", candidates, None, None
        else:
            tracking_doc = col_user_tracking.find_one(
                {"first_name": {"$regex": s, "$options": "i"}}
            )
            if tracking_doc:
                msa_doc = col_msa_ids.find_one({"user_id": tracking_doc["user_id"]})

    uid = None
    if tracking_doc:  uid = tracking_doc.get("user_id")
    elif msa_doc:     uid = msa_doc.get("user_id")
    elif uv_doc:      uid = uv_doc.get("user_id")

    return uid, tracking_doc, msa_doc, uv_doc


col_auto_engage_config = db["bot2_auto_engage_config"]


col_auto_engage_history = db["bot2_auto_engage_history"]


try:
    try: col_auto_engage_history.drop_index("ae_history_ttl_90d")
    except Exception: pass
    col_auto_engage_history.create_index(
        [("sent_at", 1)], expireAfterSeconds=7_776_000,
        name="ae_history_ttl_90d", background=True
    )
    col_auto_engage_history.create_index([("user_id", 1)], name="ae_user_idx", background=True)
except Exception:
    pass


async def run_smart_auto_engagement(manual_trigger: bool = False) -> dict:
    """
    Automated behavioral user segmentation & smart re-engagement.
    Anti-irritation rules:
    - 10-day global cooldown per user (tracked in col_auto_engage_history)
    - Active User Shield: DO NOT send if user active in last 3 days
    - Never send to banned/suspended users
    - Max 30 messages per background run (rate-limited)
    - 100% natural, polite, psychological English copy
    """
    config = col_auto_engage_config.find_one({"_id": "config"}) or {}
    if not config.get("enabled", True) and not manual_trigger:
        return {"status": "disabled", "sent": 0}

    now = now_local()
    active_shield_cutoff = now - timedelta(days=3)
    cooldown_cutoff = now - timedelta(days=10)

    # Exclude banned and suspended users
    banned_uids = set(doc.get("user_id") for doc in col_banned_users.find({}, {"user_id": 1}))
    suspended_uids = set(doc.get("user_id") for doc in col_suspended_features.find({}, {"user_id": 1}))
    exclude_uids = (banned_uids | suspended_uids) - {None}

    # Anti-irritation: exclude users messaged in last 10 days
    recent_ae_uids = set(
        doc.get("user_id") for doc in col_auto_engage_history.find(
            {"sent_at": {"$gte": cooldown_cutoff}},
            {"user_id": 1}
        )
    ) - {None}
    exclude_uids |= recent_ae_uids

    # Fetch reachable vault members. Bot 1 records activity in `last_seen` (there is no
    # `last_start` in bot1_user_verification — the old field made the active-user shield a no-op).
    all_users = list(col_user_verification.find(
        {"vault_joined": True, "bot_unreachable": {"$ne": True}},
        {"user_id": 1, "first_start": 1, "last_seen": 1, "last_auto_promo_at": 1}
    ))
    # Shared anti-spam gap with Bot 1's own nudges (Bot 1 stamps/reads last_auto_promo_at)
    shared_gap_cutoff = now - timedelta(hours=48)
    
    sent_count = 0
    max_run_limit = 30

    # Natural Psychological Copy Templates
    COPY_TEMPLATES = {
        "DORMANT_REENGAGE": (
            "Hey! Just wanted to drop a quick note to check in and make sure everything was working smoothly for you. "
            "If you ever need help with any tools or setups, our support team is always here to assist you! Have a great day ahead 😊"
        ),
        "NON_REFERRER_TIP": (
            "Quick pro-tip! Did you know you can unlock bonus perks and extra credits just by inviting friends with your personal link? "
            "You can grab your personal link anytime from your profile menu. Hope you're enjoying MSA! 🚀"
        ),
        "VIP_REFERRER_THANKS": (
            "We noticed you've been sharing MSA with your network — thank you so much for being such an awesome part of our community! "
            "We truly appreciate your support. Keep up the amazing work! ⭐"
        ),
        "NEWBIE_WELCOME": (
            "Welcome to the family! 🎉 We're super excited to have you here. "
            "If you ever need any assistance or have questions as you get started, feel free to tap Support in the menu anytime!"
        )
    }

    # Pre-fetch referral counts
    ref_counts = {}
    for doc in col_referrals.find({"status": "confirmed"}, {"referrer_id": 1}):
        rid = doc.get("referrer_id")
        if rid:
            ref_counts[rid] = ref_counts.get(rid, 0) + 1

    def _to_dt(val):
        if not val:
            return None
        if isinstance(val, datetime):
            return val.replace(tzinfo=None) if val.tzinfo is not None else val
        if isinstance(val, str):
            try:
                dt = datetime.fromisoformat(val)
                return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt
            except Exception:
                try:
                    return datetime.strptime(val[:19], "%Y-%m-%d %H:%M:%S")
                except Exception:
                    return None
        return None

    for user in all_users:
        if sent_count >= max_run_limit:
            break

        uid = user.get("user_id")
        if not uid or uid in exclude_uids:
            continue

        last_start  = _to_dt(user.get("last_seen"))
        first_start = _to_dt(user.get("first_start"))
        _last_promo = _to_dt(user.get("last_auto_promo_at"))
        if _last_promo and _last_promo >= shared_gap_cutoff:
            continue  # Bot 1 (or a previous run) nudged this user within 48h

        # Anti-Irritation Rule: Do NOT send to users active in last 3 days
        if last_start and last_start >= active_shield_cutoff:
            continue

        selected_segment = None

        # Segment 1: DORMANT (inactive > 14 days)
        if last_start and last_start <= (now - timedelta(days=14)):
            selected_segment = "DORMANT_REENGAGE"
        # Segment 2: NEWBIE (joined in last 2 days)
        elif first_start and first_start >= (now - timedelta(days=2)):
            selected_segment = "NEWBIE_WELCOME"
        # Segment 3: VIP REFERRER (>= 5 refs)
        elif ref_counts.get(uid, 0) >= 5:
            selected_segment = "VIP_REFERRER_THANKS"
        # Segment 4: NON-REFERRER (joined > 3 days ago, 0 refs)
        elif first_start and first_start <= (now - timedelta(days=3)) and ref_counts.get(uid, 0) == 0:
            selected_segment = "NON_REFERRER_TIP"

        if selected_segment and selected_segment in COPY_TEMPLATES:
            msg_text = COPY_TEMPLATES[selected_segment]
            try:
                await bot_1.send_message(uid, msg_text)
                sent_count += 1
                col_auto_engage_history.insert_one({
                    "user_id": uid,
                    "segment": selected_segment,
                    "sent_at": now
                })
                # Let Bot 1's schedulers see this nudge too (shared 48h gap)
                col_user_verification.update_one(
                    {"user_id": uid},
                    {"$set": {"last_auto_promo_at": now, f"nudge_history.bot2_{selected_segment.lower()}": now}}
                )
                await asyncio.sleep(0.5)
            except Exception as e:
                _es = str(e).lower()
                if "forbidden" in _es or "blocked" in _es or "deactivated" in _es or "chat not found" in _es:
                    col_user_verification.update_one(
                        {"user_id": uid},
                        {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(e)[:200]}}
                    )
                logger.debug(f"[AUTO_ENGAGE] Skip {uid}: {e}")

    # Update config stats
    col_auto_engage_config.update_one(
        {"_id": "config"},
        {
            "$set": {"enabled": config.get("enabled", True), "last_run": now},
            "$inc": {"total_sent": sent_count}
        },
        upsert=True
    )

    return {"status": "success", "sent": sent_count}


async def smart_auto_engage_scheduler():
    """Runs Smart Auto-Engagement Engine automatically every day."""
    logger.info("[AUTO_ENGAGE] Scheduler initialized — daily at 12:00 local")
    while True:
        # Fixed daytime slot (the old "every 24h from boot" could DM users at 3 AM)
        _now = now_local()
        _next = _now.replace(hour=12, minute=0, second=0, microsecond=0)
        if _next <= _now:
            _next += timedelta(days=1)
        await asyncio.sleep((_next - _now).total_seconds())
        if not claim_once(f"auto_engage:{now_local().date()}"):
            continue  # another instance already ran today
        try:
            res = await run_smart_auto_engagement(manual_trigger=False)
            logger.info(f"[AUTO_ENGAGE] Daily automated run completed: {res}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[AUTO_ENGAGE] Scheduler error: {e}")
        await asyncio.sleep(120)


def _get_auto_engage_kb(enabled: bool) -> ReplyKeyboardMarkup:
    toggle_text = "🔴 DISABLE AUTO-ENGAGE" if enabled else "🟢 ENABLE AUTO-ENGAGE"
    keyboard = [
        [KeyboardButton(text=toggle_text)],
        [KeyboardButton(text="📊 RE-ENGAGEMENT STATS")],
        [KeyboardButton(text="⬅️ BROADCAST MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


@router.message(F.text == "🤖 SMART AUTO-ENGAGE")
async def smart_auto_engage_menu_handler(message: types.Message, state: FSMContext):
    """Admin Dashboard displaying Engine Status, Live Stats, Trigger Schedules, and Full Message Copy."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "broadcast"):
        return
    await state.clear()

    config = col_auto_engage_config.find_one({"_id": "config"}) or {}
    enabled = config.get("enabled", True)
    last_run = config.get("last_run")
    total_sent = config.get("total_sent", 0)

    status_str = "🟢 <b>ACTIVE (AUTOMATED DAILY)</b>" if enabled else "🔴 <b>DISABLED</b>"
    last_run_str = last_run.strftime("%b %d, %Y — %I:%M %p") if last_run else "Never"

    text = (
        f"🤖 <b>SMART AUTO-ENGAGEMENT ENGINE</b>\n\n"
        f"Engine Status: {status_str}\n"
        f"Total Users Re-Engaged Till Now: <b>{total_sent:,}</b>\n"
        f"Last Automated Run: <b>{last_run_str}</b>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>📋 AUTOMATED MESSAGES &amp; TRIGGER SCHEDULE</b>\n\n"

        f"<b>1. 😴 Dormant Re-Engagement</b>\n"
        f"• <b>When Sent:</b> Users inactive for 14+ days (Runs daily)\n"
        f"• <b>Anti-Spam Shield:</b> Skips users active in last 3 days\n"
        f"• <b>Message Sent:</b>\n"
        f"<i>\"Hey! Just wanted to drop a quick note to check in and make sure everything was working smoothly for you. If you ever need help with any tools or setups, our support team is always here to assist you! Have a great day ahead 😊\"</i>\n\n"

        f"<b>2. 💡 Non-Referrer Tip</b>\n"
        f"• <b>When Sent:</b> Users registered &gt; 3 days ago with 0 referrals\n"
        f"• <b>Message Sent:</b>\n"
        f"<i>\"Quick pro-tip! Did you know you can unlock bonus perks and extra credits just by inviting friends with your personal link? You can grab your personal link anytime from your profile menu. Hope you're enjoying MSA! 🚀\"</i>\n\n"

        f"<b>3. ⭐ VIP Referrer Thanks</b>\n"
        f"• <b>When Sent:</b> Top promoters with 5+ confirmed referrals\n"
        f"• <b>Message Sent:</b>\n"
        f"<i>\"We noticed you've been sharing MSA with your network — thank you so much for being such an awesome part of our community! We truly appreciate your support. Keep up the amazing work! ⭐\"</i>\n\n"

        f"<b>4. 🎉 Newbie Welcome</b>\n"
        f"• <b>When Sent:</b> New members registered in last 24–48 hours\n"
        f"• <b>Message Sent:</b>\n"
        f"<i>\"Welcome to the family! 🎉 We're super excited to have you here. If you ever need any assistance or have questions as you get started, feel free to tap Support in the menu anytime!\"</i>\n"

        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ <i>Strict 10-day anti-irritation cooldown active per user.</i>"
    )

    await message.answer(
        text,
        reply_markup=_get_auto_engage_kb(enabled),
        parse_mode="HTML"
    )


@router.message(F.text.in_({"🟢 ENABLE AUTO-ENGAGE", "🔴 DISABLE AUTO-ENGAGE"}))
async def smart_auto_engage_toggle(message: types.Message, state: FSMContext):
    """Toggle Auto-Engagement ON or OFF."""
    if not await is_admin(message.from_user.id):
        return
    config = col_auto_engage_config.find_one({"_id": "config"}) or {}
    new_state = not config.get("enabled", True)

    col_auto_engage_config.update_one(
        {"_id": "config"},
        {"$set": {"enabled": new_state}},
        upsert=True
    )

    state_text = "🟢 <b>ENABLED (AUTOMATED DAILY)</b>" if new_state else "🔴 <b>DISABLED</b>"
    await message.answer(
        f"✅ Smart Auto-Engagement Engine is now {state_text}!",
        reply_markup=_get_auto_engage_kb(new_state),
        parse_mode="HTML"
    )


@router.message(F.text == "📊 RE-ENGAGEMENT STATS")
async def smart_auto_engage_stats(message: types.Message, state: FSMContext):
    """View stats and segment history breakdown."""
    if not await is_admin(message.from_user.id):
        return
    config = col_auto_engage_config.find_one({"_id": "config"}) or {}
    enabled = config.get("enabled", True)

    total_history = col_auto_engage_history.count_documents({})
    dormant_cnt = col_auto_engage_history.count_documents({"segment": "DORMANT_REENGAGE"})
    non_ref_cnt = col_auto_engage_history.count_documents({"segment": "NON_REFERRER_TIP"})
    vip_cnt = col_auto_engage_history.count_documents({"segment": "VIP_REFERRER_THANKS"})
    newbie_cnt = col_auto_engage_history.count_documents({"segment": "NEWBIE_WELCOME"})

    await message.answer(
        f"📊 <b>SMART AUTO-ENGAGEMENT STATS</b>\n\n"
        f"Total Engagement Messages Delivered: <b>{total_history:,}</b>\n\n"
        f"<b>Segment Breakdown:</b>\n"
        f"• 😴 Dormant Re-engagements: <b>{dormant_cnt:,}</b>\n"
        f"• 💡 Non-Referrer Tips: <b>{non_ref_cnt:,}</b>\n"
        f"• ⭐ VIP Referrer Thanks: <b>{vip_cnt:,}</b>\n"
        f"• 🎉 Newbie Welcomes: <b>{newbie_cnt:,}</b>\n\n"
        f"🛡️ <i>All messages delivered automatically with 10-day anti-irritation cooldowns.</i>",
        reply_markup=_get_auto_engage_kb(enabled),
        parse_mode="HTML"
    )


async def _build_broadcast_guide_page(page: int = 0) -> tuple:
    """Build paginated Broadcast Master Manual with inline navigation buttons (6 Pages, Clean HTML)."""
    TOTAL_PAGES = 6
    page = max(0, min(page, TOTAL_PAGES - 1))

    if page == 0:
        content = (
            f"📖 <b>BROADCAST MASTER MANUAL</b>  ·  <b>Page 1 / {TOTAL_PAGES}</b>\n"
            f"<i>Immediate Blasts, Category Filtering & Safety</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📤 <b>IMMEDIATE BROADCASTS (`📢 IMMEDIATE BLAST`)</b>\n\n"
            f"• <b>Execution Pipeline:</b> Sends messages instantly to selected audience categories via Bot 1 token (<code>bot_1.send_message</code>).\n\n"
            f"• <b>Sequential ID Indexing:</b> Immediate blasts receive clean tracking IDs in MongoDB: <code>brd1</code>, <code>brd2</code>, <code>brd3</code>...\n\n"
            f"🎯 <b>TARGET CATEGORIES:</b>\n"
            f"  • <code>ALL</code> — Queries <code>col_user_verification</code> (vault_joined: True)\n"
            f"  • <code>YT</code> — Queries <code>col_user_tracking</code> (source: YT)\n"
            f"  • <code>IG</code> — Queries <code>col_user_tracking</code> (source: IG)\n"
            f"  • <code>IGCC</code> — Queries <code>col_user_tracking</code> (source: IGCC)\n"
            f"  • <code>YTCODE</code> — Queries <code>col_user_tracking</code> (source: YTCODE)\n\n"
            f"🛡️ <b>SAFETY & ANTI-FLOOD PROTECTION:</b>\n"
            f"  • <b>Batch Rate-Limit:</b> 0.5s pause every 25 messages to stay under Telegram API flood limits.\n"
            f"  • <b>Filter Shield:</b> Excludes users present in <code>col_banned_users</code> or <code>col_suspended_features</code>."
        )
    elif page == 1:
        content = (
            f"📖 <b>BROADCAST MASTER MANUAL</b>  ·  <b>Page 2 / {TOTAL_PAGES}</b>\n"
            f"<i>12h AM/PM Scheduling, Sequential IDs & Atomic Locks</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📅 <b>SCHEDULED BROADCAST SYSTEM (`📅 SCHEDULE BROADCAST`)</b>\n\n"
            f"• <b>Background Scheduler Worker:</b> <code>scheduled_broadcast_runner()</code> loop polls MongoDB every 30 seconds for due broadcasts (send_at &lt;= now).\n\n"
            f"• <b>12-Hour AM/PM Time Format:</b> Enter custom dates (e.g. <code>2026-08-01 09:30 AM</code>) or select quick timing presets (<i>⚡ In 1h, 🌅 Tomorrow 9 AM, 🌙 Tonight 9 PM</i>).\n\n"
            f"• <b>Sequential IDs & Gapless Re-Indexing:</b> Scheduled blasts get IDs: <code>schbrd1</code>, <code>schbrd2</code>, <code>schbrd3</code>...\n"
            f"  <i>Adding, editing, or deleting schedules triggers auto-reindexing to ensure gapless index numbers (#1, #2, #3...).</i>\n\n"
            f"🔒 <b>ATOMIC LOCK (ZERO DUPLICATE SENDS):</b>\n"
            f"  Before sending, worker performs atomic MongoDB update:\n"
            f"  <code>col_broadcasts.update_one({{'_id': doc_id, 'status': 'scheduled'}}, {{'$set': {{'status': 'sending'}}}})</code>\n"
            f"  <i>If modified_count == 0, another worker locked it. Guaranteed exactly 1 send attempt per broadcast.</i>"
        )
    elif page == 2:
        content = (
            f"📖 <b>BROADCAST MASTER MANUAL</b>  ·  <b>Page 3 / {TOTAL_PAGES}</b>\n"
            f"<i>Rich Media Attachments & Caption Formatting</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🖼️ <b>RICH MEDIA BROADCASTS</b>\n\n"
            f"• Attach high-impact rich media during schedule creation or editing:\n"
            f"  • 📷 <b>Photo</b> — Dispatched via <code>bot_1.send_photo()</code>\n"
            f"  • 🎥 <b>Video</b> — Dispatched via <code>bot_1.send_video()</code>\n"
            f"  • 📎 <b>Document / File</b> — Dispatched via <code>bot_1.send_document()</code>\n"
            f"  • 🎞️ <b>Animation / GIF</b> — Dispatched via <code>bot_1.send_animation()</code>\n"
            f"  • 💬 <b>Plain HTML Text</b> — Dispatched via <code>bot_1.send_message()</code>\n\n"
            f"📝 <b>CAPTION & HTML FORMATTING:</b>\n"
            f"  Supports standard Telegram HTML formatting (<b>bold</b>, <i>italic</i>, <code>code</code>, links).\n\n"
            f"✏️ <b>REAL-TIME MEDIA EDITING:</b>\n"
            f"  Modify or clear attached media anytime before delivery via:\n"
            f"  <code>✏️ EDIT SCHEDULE</code> → <code>📷 EDIT MEDIA</code> → <code>❌ REMOVE MEDIA</code>."
        )
    elif page == 3:
        content = (
            f"📖 <b>BROADCAST MASTER MANUAL</b>  ·  <b>Page 4 / {TOTAL_PAGES}</b>\n"
            f"<i>Custom & Preset Interactive Inline Keyboard Buttons</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🔘 <b>INTERACTIVE INLINE BUTTONS</b>\n\n"
            f"• Attach clickable Telegram inline buttons directly underneath message text or media captions.\n\n"
            f"🎁 <b>PRESET QUICK BUTTONS:</b>\n"
            f"  • <code>🎁 CLAIM OFFER</code> → Renders button: <i>🎁 Claim Special Offer</i>\n"
            f"  • <code>📖 VIEW GUIDE</code> → Renders button: <i>📖 View Guide & Tutorials</i>\n"
            f"  • <code>💬 CONTACT SUPPORT</code> → Renders button: <i>💬 Contact Live Support</i>\n\n"
            f"✏️ <b>CUSTOM LINK BUTTON SYNTAX:</b>\n"
            f"  Send in chat line-by-line format: <code>Button Text | https://yourlink.com</code>\n\n"
            f"  <i>Example:</i>\n"
            f"  <code>Join VIP Channel | https://t.me/msanode</code>\n"
            f"  <code>Claim Bonus Points | https://msanode.com/claim</code>\n\n"
            f"✏️ <b>EDITING BUTTONS:</b>\n"
            f"  Update or clear buttons anytime via <code>✏️ EDIT SCHEDULE</code> → <code>🔘 EDIT BUTTONS</code> → <code>❌ REMOVE BUTTONS</code>."
        )
    elif page == 4:
        content = (
            f"📖 <b>BROADCAST MASTER MANUAL</b>  ·  <b>Page 5 / {TOTAL_PAGES}</b>\n"
            f"<i>100% Automated Behavioral Re-Engagement Engine</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🤖 <b>SMART AUTO-ENGAGEMENT ENGINE (`🤖 SMART AUTO-ENGAGE`)</b>\n\n"
            f"• <b>Automated Daily Scheduler:</b> <code>smart_auto_engage_scheduler()</code> runs daily in background to re-engage dormant users.\n\n"
            f"🛡️ <b>STRICT ANTI-IRRITATION RULES:</b>\n"
            f"  • <b>10-Day Cooldown:</b> Max 1 auto-message per user per 10 days.\n"
            f"  • <b>3-Day Active Shield:</b> Skips users active in the last 3 days.\n"
            f"  • <b>Daily Cap:</b> Max 30 messages sent per daily run.\n\n"
            f"📋 <b>AUTOMATED BEHAVIORAL SEGMENTS & MESSAGES:</b>\n"
            f"  1. 😴 <b>Dormant (Inactive &gt;14d):</b> Friendly check-in & support offer.\n"
            f"  2. 💡 <b>Non-Referrer Tip (Joined &gt;3d, 0 refs):</b> Referral link unlocking tip.\n"
            f"  3. ⭐ <b>VIP Referrer Thanks (≥5 refs):</b> Appreciation note to top promoters.\n"
            f"  4. 🎉 <b>Newbie Welcome (Joined last 48h):</b> Onboarding welcome message."
        )
    else:
        content = (
            f"📖 <b>BROADCAST MASTER MANUAL</b>  ·  <b>Page 6 / {TOTAL_PAGES}</b>\n"
            f"<i>MongoDB Database Collections & Technical Schema Reference</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🗄️ <b>MONGODB DATABASE COLLECTIONS USED:</b>\n\n"
            f"• <code>col_broadcasts</code> (`db['bot2_broadcasts']`):\n"
            f"  - Stores immediate & scheduled broadcast documents.\n"
            f"  - Fields: <code>broadcast_id</code>, <code>message</code>, <code>media_type</code>, <code>media_file_id</code>, <code>buttons</code>, <code>category</code>, <code>send_at</code>, <code>status</code> ('scheduled'|'sending'|'sent'), <code>sent_logs</code>, <code>sched_index</code>.\n\n"
            f"• <code>col_auto_engage_config</code> (`db['bot2_auto_engage_config']`):\n"
            f"  - Configuration state (<code>enabled: True/False</code>) & cumulative delivery counter (<code>total_sent</code>).\n\n"
            f"• <code>col_auto_engage_history</code> (`db['bot2_auto_engage_history']`):\n"
            f"  - 90-day TTL log collection enforcing 10-day user cooldowns.\n\n"
            f"• <code>col_user_verification</code> & <code>col_user_tracking</code>:\n"
            f"  - User directory & entry source attribution collections."
        )

    # Inline Navigation Keyboard
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b2_bcguide:{page - 1}"))
    nav_row.append(InlineKeyboardButton(text=f"📄 Page {page + 1}/{TOTAL_PAGES}", callback_data="b2_bcguide_nop"))
    if page < TOTAL_PAGES - 1:
        nav_row.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b2_bcguide:{page + 1}"))

    markup = InlineKeyboardMarkup(inline_keyboard=[nav_row])
    return content, markup


@router.callback_query(F.data.startswith("b2_bcguide:"))
async def broadcast_guide_cb(callback: types.CallbackQuery):
    """Handle pagination callback for Broadcast Master Manual."""
    page = int(callback.data.split(":")[1])
    content, markup = await _build_broadcast_guide_page(page=page)
    try:
        await callback.message.edit_text(content, parse_mode="HTML", reply_markup=markup)
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data == "b2_bcguide_nop")
async def broadcast_guide_nop_cb(callback: types.CallbackQuery):
    await callback.answer()


async def ticket_push_scheduler():
    """
    F3: Runs every 5 minutes.
    Finds new bot1_support_tickets not yet push-notified → DMs all admins with 'support' permission.
    Stamps push_notified=True on ticket + inserts to bot2_ticket_notifications dedup guard.
    """
    logger.info("[TICKET_PUSH] Scheduler started — new ticket alerts active")
    await asyncio.sleep(180)  # 3 min warm-up after boot

    while True:
        try:
            # Find tickets not yet push-notified
            unnotified = list(col_support_tickets.find(
                {"push_notified": {"$ne": True}, "status": "open"},
                {"_id": 1, "user_id": 1, "user_name": 1, "username": 1, "first_name": 1, "issue_text": 1,
                 "message": 1, "ticket_type": 1, "category": 1, "msa_id": 1, "created_at": 1, "ticket_id": 1}
            ).sort("created_at", -1).limit(20))

            for ticket in unnotified:
                tid_str = str(ticket["_id"])
                # Dedup guard
                if col_ticket_notifications.find_one({"ticket_id": tid_str}):
                    continue

                uid    = ticket.get("user_id", "?")
                # Bot 1 stores tickets as user_name / issue_text / ticket_type
                fname  = ticket.get("user_name") or ticket.get("first_name") or f"User {uid}"
                cat    = ticket.get("ticket_type") or ticket.get("category") or "Text Only"
                preview = (ticket.get("issue_text") or ticket.get("message") or "")[:200]
                created_str = safe_format_date(ticket.get("created_at"), "%b %d  %I:%M %p", "")

                alert_text = (
                    f"🎫 <b>NEW SUPPORT TICKET</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"👤 <b>{html.escape(str(fname))}</b> (ID: <code>{uid}</code>)\n"
                    f"🆔 MSA: <code>{html.escape(str(ticket.get('msa_id') or '—'))}</code>\n"
                    f"🏷️ Type: {html.escape(str(cat))}\n"
                    f"🕐 {created_str}\n\n"
                    f"💬 <i>{html.escape(preview)}</i>\n\n"
                    f"Ticket ID: <code>{tid_str}</code>\n"
                    f"→ Go to 💬 SUPPORT to respond."
                )

                # Find admins with 'support' or 'all' permission (not locked)
                support_admins = list(col_admins.find(
                    {"locked": {"$ne": True},
                     "$or": [{"permissions": "support"}, {"permissions": "all"}]},
                    {"user_id": 1}
                ))

                for admin in support_admins:
                    try:
                        await bot.send_message(admin["user_id"], alert_text, parse_mode="HTML")
                        await asyncio.sleep(0.3)
                    except Exception:
                        pass

                # Also notify master admin if not in admin list
                admin_ids = {a["user_id"] for a in support_admins}
                if MASTER_ADMIN_ID not in admin_ids:
                    try:
                        await bot.send_message(MASTER_ADMIN_ID, alert_text, parse_mode="HTML")
                    except Exception:
                        pass

                # Stamp ticket + dedup record
                col_support_tickets.update_one(
                    {"_id": ticket["_id"]},
                    {"$set": {"push_notified": True, "push_notified_at": now_local()}}
                )
                col_ticket_notifications.insert_one({
                    "ticket_id": tid_str,
                    "notified_at": now_local()
                })

        except asyncio.CancelledError:
            break
        except Exception as _te:
            logger.error(f"[TICKET_PUSH] Error: {_te}")

        await asyncio.sleep(300)  # Every 5 minutes


def _reindex_scheduled_broadcasts():
    """Re-sort all scheduled broadcasts by send_at ascending and assign sequential sch_brd_index and sched_index (1, 2, 3...) and broadcast_id (schbrd1, schbrd2...)."""
    try:
        sched_filter = {"is_scheduled": True}
        col_broadcasts.update_many(sched_filter, {"$unset": {"index": "", "br_index": ""}})
        scheduled = list(col_broadcasts.find(sched_filter).sort("send_at", 1))
        # Pass 1: negative temporary index and temp broadcast_id to avoid duplicate key collisions
        for idx_temp, doc in enumerate(scheduled, start=1):
            col_broadcasts.update_one(
                {"_id": doc["_id"]},
                {"$set": {"sch_brd_index": -idx_temp, "sched_index": -idx_temp, "broadcast_id": f"temp_sch_{doc['_id']}"}}
            )
        # Pass 2: assign clean sequential 1, 2, 3... and schbrd1, schbrd2, schbrd3...
        for new_idx, doc in enumerate(scheduled, start=1):
            col_broadcasts.update_one(
                {"_id": doc["_id"]},
                {"$set": {"sch_brd_index": new_idx, "sched_index": new_idx, "broadcast_id": f"schbrd{new_idx}"}}
            )
        return scheduled
    except Exception as e:
        logger.error(f"[SCHED_REINDEX] Error reindexing scheduled broadcasts: {e}")
        return []


@router.message(F.text.in_({"📅 SCHEDULE BROADCAST", "⬅️ SCHEDULE MENU"}))
async def sched_bc_menu_start(message: types.Message, state: FSMContext):
    """Schedule Broadcast Submenu entry point."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "broadcast"):
        return
    await state.clear()
    _reindex_scheduled_broadcasts()
    count = col_broadcasts.count_documents({"is_scheduled": True, "status": "scheduled"})
    await message.answer(
        f"📅 <b>SCHEDULED BROADCAST SYSTEM</b>\n\n"
        f"Active Scheduled Blasts: <b>{count}</b>\n\n"
        f"Select an action:\n"
        f"• ➕ <b>ADD SCHEDULE</b> — Schedule a new broadcast\n"
        f"• 📋 <b>VIEW SCHEDULED</b> — View upcoming scheduled blasts\n"
        f"• ✏️ <b>EDIT SCHEDULE</b> — Modify scheduled message or time\n"
        f"• 🗑️ <b>DELETE SCHEDULE</b> — Cancel scheduled broadcasts",
        reply_markup=get_sched_broadcast_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "➕ ADD SCHEDULE")
async def sched_bc_add_start(message: types.Message, state: FSMContext):
    """Step 1 of Add Schedule: Select type (Normal or With Buttons)."""
    if not await is_admin(message.from_user.id):
        return
    await state.set_state(PowerStates.sched_bc_add_mode)
    await message.answer(
        "➕ <b>ADD SCHEDULED BROADCAST</b>\n\n"
        "Select broadcast type:\n"
        "• 📝 <b>NORMAL SCHEDULED BROADCAST</b> — Text message\n"
        "• 🔗 <b>SCHEDULED BROADCAST WITH BUTTONS</b> — Message with inline buttons",
        reply_markup=get_sched_type_menu(),
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_add_mode, ~F.text.startswith("/"))
async def sched_bc_type_chosen(message: types.Message, state: FSMContext):
    """Process broadcast mode selection (Normal vs With Buttons)."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU", "⬅️ BROADCAST MENU"]:
        await sched_bc_menu_start(message, state)
        return

    if text == "📝 NORMAL SCHEDULED BROADCAST":
        await state.update_data(sched_has_buttons=False, sched_buttons=[])
    elif text == "🔗 SCHEDULED BROADCAST WITH BUTTONS":
        await state.update_data(sched_has_buttons=True, sched_buttons=[])
    else:
        await message.answer("⚠️ Please select a valid option from the keyboard.", reply_markup=get_sched_type_menu())
        return

    await state.set_state(PowerStates.sched_bc_message)
    await message.answer(
        "📝 <b>SCHEDULED BROADCAST MESSAGE</b>\n\n"
        "Write the broadcast message content below:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_message, ~F.text.startswith("/"))
async def sched_bc_msg_received(message: types.Message, state: FSMContext):
    """Step 2 of Add Schedule: Message received -> check if buttons step needed, else ask Category."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    await state.update_data(sched_message=text)
    data = await state.get_data()

    if data.get("sched_has_buttons", False):
        await state.set_state(PowerStates.sched_bc_buttons)
        await message.answer(
            "🔘 <b>ADD INTERACTIVE INLINE BUTTONS</b>\n\n"
            "Enter buttons in <code>Button Text | URL</code> format (one per line).\n\n"
            "<b>Example:</b>\n"
            "<code>🌐 Official Website | https://example.com</code>\n"
            "<code>💬 Join Telegram Channel | https://t.me/channel</code>\n\n"
            "Or click <b>⏩ SKIP BUTTONS</b> to continue without buttons:",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[
                    [KeyboardButton(text="⏩ SKIP BUTTONS")],
                    [KeyboardButton(text="⬅️ BACK")]
                ],
                resize_keyboard=True
            ),
            parse_mode="HTML"
        )
    else:
        await state.set_state(PowerStates.sched_bc_category)
        await message.answer(
            get_category_prompt_text("SCHEDULE BROADCAST — Target Category"),
            reply_markup=get_category_menu(),
            parse_mode="HTML"
        )


@router.message(PowerStates.sched_bc_buttons, ~F.text.startswith("/"))
async def sched_bc_buttons_received(message: types.Message, state: FSMContext):
    """Process buttons input for scheduled broadcast."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    buttons = _parse_custom_buttons(text)
    await state.update_data(sched_buttons=buttons)

    await state.set_state(PowerStates.sched_bc_category)
    await message.answer(
        get_category_prompt_text("SCHEDULE BROADCAST — Target Category"),
        reply_markup=get_category_menu(),
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_category, ~F.text.startswith("/"))
async def sched_bc_category_chosen(message: types.Message, state: FSMContext):
    """Step 3 of Add Schedule: Pick timing."""
    txt = (message.text or "").strip()
    if txt in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return
    if txt not in CATEGORY_MAP:
        await message.answer("⚠️ Invalid category. Select from the keyboard.")
        return
    cat = CATEGORY_MAP[txt]
    await state.update_data(sched_category=cat)
    await state.set_state(PowerStates.sched_bc_when)
    
    when_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⚡ In 1 hour"),   KeyboardButton(text="🌅 Tomorrow 9 AM")],
            [KeyboardButton(text="🌙 Tonight 9 PM"), KeyboardButton(text="📅 Custom date/time")],
            [KeyboardButton(text="⬅️ BACK")]
        ],
        resize_keyboard=True
    )
    await message.answer(
        "📅 <b>Select Broadcast Time:</b>\n\n"
        "Choose a quick preset or type a custom date/time:",
        reply_markup=when_kb,
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_when, ~F.text.startswith("/"))
async def sched_bc_when_chosen(message: types.Message, state: FSMContext):
    """Process timing choice."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    now = now_local()
    send_at = None

    if text == "⚡ In 1 hour":
        send_at = now + timedelta(hours=1)
    elif text == "🌅 Tomorrow 9 AM":
        tomorrow = now + timedelta(days=1)
        send_at  = tomorrow.replace(hour=9, minute=0, second=0, microsecond=0)
    elif text == "🌙 Tonight 9 PM":
        send_at = now.replace(hour=21, minute=0, second=0, microsecond=0)
        if send_at <= now:
            send_at += timedelta(days=1)
    elif text == "📅 Custom date/time":
        await state.set_state(PowerStates.sched_bc_custom_date)
        await message.answer(
            "✏️ <b>ENTER SCHEDULE DATE & TIME</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Please enter date and time in any of these formats:\n\n"
            "• <code>MM/DD/YYYY HH:MM AM/PM</code> (e.g. <code>08/01/2026 09:30 PM</code>)\n"
            "• <code>MM/DD/YYYY HH:MM</code> (24h e.g. <code>08/01/2026 21:30</code>)\n"
            "• <code>YYYY-MM-DD HH:MM AM/PM</code> (e.g. <code>2026-08-01 09:30 PM</code>)\n"
            "• <code>YYYY-MM-DD HH:MM</code> (24h e.g. <code>2026-08-01 21:30</code>)",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="⬅️ BACK")]],
                resize_keyboard=True
            ),
            parse_mode="HTML"
        )
        return
    else:
        await message.answer("⚠️ Please select a valid option from the keyboard.")
        return

    await state.update_data(sched_send_at=send_at, sched_send_at_str=_fmt_12h(send_at))
    await state.set_state(PowerStates.sched_bc_confirm)
    data = await state.get_data()

    btn_list = data.get("sched_buttons", [])
    btn_info = f"<b>{len(btn_list)} Attached</b>" if btn_list else "<i>None</i>"

    await message.answer(
        f"📋 <b>SCHEDULED BROADCAST SUMMARY</b>\n\n"
        f"👥 <b>Category:</b> {data.get('sched_category', 'ALL')}\n"
        f"🔘 <b>Inline Buttons:</b> {btn_info}\n"
        f"🕐 <b>Send at:</b> {data.get('sched_send_at_str')}\n\n"
        f"📝 <b>Message preview:</b>\n<i>{html.escape(data.get('sched_message', '')[:300])}</i>\n\n"
        f"Confirm scheduling?",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✅ SCHEDULE IT")],
                [KeyboardButton(text="⬅️ BACK")],
            ],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_custom_date, ~F.text.startswith("/"))
async def sched_bc_custom_date_input(message: types.Message, state: FSMContext):
    """Process custom date input in 12-hour or 24-hour format."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return
    
    send_at = None
    date_formats = [
        "%m/%d/%Y %I:%M %p", "%m/%d/%Y %I:%M%p", "%m/%d/%Y %H:%M",
        "%m-%d-%Y %I:%M %p", "%m-%d-%Y %I:%M%p", "%m-%d-%Y %H:%M",
        "%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M%p", "%Y-%m-%d %H:%M",
    ]
    for fmt in date_formats:
        try:
            send_at = datetime.strptime(text, fmt)
            break
        except ValueError:
            pass
            
    if not send_at:
        await message.answer(
            "⚠️ <b>Invalid Date Format!</b>\n\n"
            "Please use one of these formats:\n"
            "• <code>08/01/2026 09:30 PM</code> (MM/DD/YYYY 12-hour)\n"
            "• <code>08/01/2026 21:30</code> (MM/DD/YYYY 24-hour)\n"
            "• <code>2026-08-01 09:30 PM</code> (YYYY-MM-DD 12-hour)",
            parse_mode="HTML"
        )
        return
        
    if send_at <= now_local():
        await message.answer("⚠️ The scheduled time must be in the future. Try again:")
        return

    fmt_str = _fmt_12h(send_at)
    await state.update_data(sched_send_at=send_at, sched_send_at_str=fmt_str)
    await state.set_state(PowerStates.sched_bc_confirm)
    data = await state.get_data()

    btn_list = data.get("sched_buttons", [])
    btn_info = f"<b>{len(btn_list)} Attached</b>" if btn_list else "<i>None</i>"

    await message.answer(
        f"📋 <b>SCHEDULED BROADCAST SUMMARY</b>\n\n"
        f"👥 <b>Category:</b> {data.get('sched_category', 'ALL')}\n"
        f"🔘 <b>Inline Buttons:</b> {btn_info}\n"
        f"🕐 <b>Send at:</b> {fmt_str}\n\n"
        f"📝 <b>Message preview:</b>\n<i>{html.escape(data.get('sched_message', '')[:300])}</i>\n\n"
        f"Confirm scheduling?",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✅ SCHEDULE IT")],
                [KeyboardButton(text="❌ CANCEL")],
            ],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


def get_next_scheduled_broadcast_id() -> str:
    """Generate clean sequential scheduled broadcast ID: schbrd1, schbrd2, schbrd3..."""
    highest = 0
    docs = list(col_broadcasts.find({"broadcast_id": {"$regex": "^schbrd\\d+"}}))
    for d in docs:
        b_id = str(d.get("broadcast_id", ""))
        num_part = b_id.replace("schbrd", "")
        if num_part.isdigit():
            val = int(num_part)
            if val > highest:
                highest = val
    next_num = highest + 1
    return f"schbrd{next_num}"


@router.message(PowerStates.sched_bc_confirm, ~F.text.startswith("/"))
async def sched_bc_save(message: types.Message, state: FSMContext):
    """Save scheduled broadcast to DB and re-index."""
    text = (message.text or "").strip()
    if text != "✅ SCHEDULE IT":
        await sched_bc_menu_start(message, state)
        return

    data = await state.get_data()
    msg_text = data.get("sched_message", "")
    send_at = data.get("sched_send_at")
    send_at_str = data.get("sched_send_at_str", "")
    cat = data.get("sched_category", "ALL")
    has_btns = data.get("sched_has_buttons", False)
    btns = data.get("sched_buttons", [])
    await state.clear()

    bc_id = get_next_scheduled_broadcast_id()

    now_time = now_local()
    col_broadcasts.insert_one({
        # ── Identity ─────────────────────────────────────────────────
        "broadcast_id":          bc_id,
        # ── Type flags ───────────────────────────────────────────────
        "is_scheduled":          True,
        "has_buttons":           has_btns,
        # ── Content ──────────────────────────────────────────────────
        "category":              cat,
        "message_type":          "text",
        "message_text":          msg_text,
        "file_id":               None,
        "media_type":            None,
        "buttons":               btns,
        # ── Schedule ─────────────────────────────────────────────────
        "status":                "scheduled",
        "send_at":               send_at,
        "send_at_str":           send_at_str,
        "send_at_formatted":     format_datetime(send_at),
        # ── Delivery stats (zeroed until fired) ───────────────────────
        "sent_count":            0,
        "failed_count":          0,
        "blocked_count":         0,
        "total_attempted":       0,
        "delivery_rate":         None,
        "message_ids":           None,
        "sent_at":               None,
        "sent_at_formatted":     None,
        # ── Timestamps ───────────────────────────────────────────────
        "created_by":            message.from_user.id,
        "created_at":            now_time,
        "created_at_formatted":  format_datetime(now_time),
    })
    
    # Re-sort and re-index sequentially
    _reindex_scheduled_broadcasts()
    
    doc = col_broadcasts.find_one({"broadcast_id": bc_id})
    assigned_idx = doc.get("sched_index", "?") if doc else "?"

    # Directly send confirmation card
    await message.answer(
        f"✅ <b>Broadcast Scheduled Successfully!</b>\n\n"
        f"📍 Index: <b>#{assigned_idx}</b>\n"
        f"🆔 ID: <code>{bc_id}</code>\n"
        f"👥 Category: <b>{cat}</b>\n"
        f"🕐 Sends at: <b>{send_at_str}</b>\n\n"
        f"The system will automatically fire it at the specified time.",
        reply_markup=get_sched_broadcast_menu(),
        parse_mode="HTML"
    )
    log_admin_action(
        message.from_user.id, "SCHEDULE_BROADCAST",
        f"Scheduled #{assigned_idx} ({bc_id}) for {send_at_str}",
        admin_name=message.from_user.first_name or ""
    )


async def _send_scheduled_full_detail(event: types.Message | types.CallbackQuery, doc: dict):
    """Render full detail view for a specific scheduled broadcast with 1-step BACK reply button."""
    s_idx = doc.get("sch_brd_index") if doc.get("sch_brd_index") is not None else doc.get("sched_index", "?")
    bc_id = doc.get("broadcast_id", "?")
    cat = str(doc.get("category", "ALL")).upper()
    send_at = doc.get("send_at")
    time_str = _fmt_12h(send_at)
    created_str = format_datetime(doc.get("created_at")) if doc.get("created_at") else "Unknown"
    full_msg = doc.get("message_text") or doc.get("message") or ""
    media_type = doc.get("media_type")
    buttons = doc.get("buttons", [])

    status_raw = doc.get("status", "scheduled")
    if status_raw in ["completed", "fired"]:
        status_str = "✅ FIRED"
    elif status_raw in ["queued_by_scheduler", "processing"]:
        status_str = "⚙️ FIRING NOW"
    else:
        status_str = "⏳ NOT YET FIRED"

    media_icon_map = {
        "photo": "📷 PHOTO",
        "video": "🎥 VIDEO",
        "document": "📎 DOCUMENT",
        "animation": "🎞️ ANIMATION"
    }
    media_str = f"<b>{media_icon_map.get(media_type, str(media_type).upper())} Attached</b>" if media_type else "⏩ None (Text Only)"
    btn_str = f"<b>{len(buttons)} Inline Button(s):</b> " + ", ".join(f"[{b.get('text')}]" for b in buttons) if buttons else "⏩ None"

    detail_text = (
        f"📋 <b>SCHEDULED BROADCAST DETAILS</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📍 <b>Index Number (sch_brd_index):</b> #{s_idx}\n"
        f"🆔 <b>Broadcast ID:</b> <code>{bc_id}</code>\n"
        f"👥 <b>Target Category:</b> <b>{cat}</b>\n"
        f"🖼️ <b>Media Type:</b> {media_str}\n"
        f"🔘 <b>Interactive Buttons:</b> {btn_str}\n"
        f"🕐 <b>Scheduled Send Time:</b> <b>{time_str}</b>\n"
        f"📊 <b>Status:</b> <b>{status_str}</b>\n"
        f"📅 <b>Created At:</b> {created_str}\n\n"
        f"📝 <b>Full Message Content:</b>\n"
        f"{html.escape(full_msg)}"
    )

    reply_kb = get_sched_back_menu()

    if isinstance(event, types.CallbackQuery):
        await event.message.answer(detail_text, parse_mode="HTML", reply_markup=reply_kb)
        await event.answer()
    else:
        await event.answer(detail_text, parse_mode="HTML", reply_markup=reply_kb)


async def _send_scheduled_view_page(message: types.Message, state: FSMContext, page: int = 0):
    """Render paginated list of scheduled broadcasts sorted by schedule time ascending."""
    scheduled = _reindex_scheduled_broadcasts()
    scheduled = [doc for doc in scheduled if doc.get("is_scheduled")]
    if not scheduled:
        await message.answer(
            "📋 <b>SCHEDULED BROADCASTS LIST</b>\n\n"
            "<i>No scheduled broadcasts found. Use ➕ ADD SCHEDULE to create one.</i>",
            reply_markup=get_sched_broadcast_menu(),
            parse_mode="HTML"
        )
        return

    await state.update_data(in_item_detail=False)

    per_page = 5
    total = len(scheduled)
    total_pages = (total + per_page - 1) // per_page
    page = max(0, min(page, total_pages - 1))
    
    start_idx = page * per_page
    page_items = scheduled[start_idx : start_idx + per_page]

    report = (
        f"📋 <b>SCHEDULED BROADCASTS</b>  ·  <b>Page {page + 1} / {total_pages}</b>\n"
        f"<i>Total Active Schedules: {total} (Sorted by time)</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for doc in page_items:
        s_idx = doc.get("sch_brd_index") if doc.get("sch_brd_index") is not None else doc.get("sched_index", "?")
        bc_id = doc.get("broadcast_id", "?")
        cat = str(doc.get("category", "ALL")).upper()
        send_at = doc.get("send_at")
        time_str = _fmt_12h(send_at)
        media_type = doc.get("media_type")
        buttons = doc.get("buttons", [])
        
        media_tag = f"🖼️ {str(media_type).upper()}" if media_type else "💬 TEXT"
        btn_tag = f" | 🔘 {len(buttons)} btn(s)" if buttons else ""

        status_raw = doc.get("status", "scheduled")
        if status_raw in ["completed", "fired"]:
            status_str = "✅ FIRED"
        elif status_raw in ["queued_by_scheduler", "processing"]:
            status_str = "⚙️ FIRING NOW"
        else:
            status_str = "⏳ NOT YET FIRED"

        report += (
            f"📍 <b>#{s_idx}</b>  |  <code>{bc_id}</code>\n"
            f"   👥 Category: <b>{cat}</b>  |  {media_tag}{btn_tag}\n"
            f"   🕐 Sends: <b>{time_str}</b>\n"
            f"   📊 Status: <b>{status_str}</b>\n\n"
        )

    report += "💡 <i>Type Index Number (e.g. 1) or ID to view full message details!</i>"

    buttons = []
    
    # Add quick item buttons for this page
    item_btns = []
    for doc in page_items:
        s_idx = doc.get("sched_index", "?")
        bc_id = doc.get("broadcast_id", "?")
        item_btns.append(InlineKeyboardButton(text=f"🔍 #{s_idx}", callback_data=f"b2_sched_dtl:{bc_id}"))

    for i in range(0, len(item_btns), 3):
        buttons.append(item_btns[i : i + 3])

    # Navigation row
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b2_sched_view:{page - 1}"))
    nav_row.append(InlineKeyboardButton(text=f"📄 Page {page + 1}/{total_pages}", callback_data="b2_sched_nop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b2_sched_view:{page + 1}"))
    
    buttons.append(nav_row)
    markup = InlineKeyboardMarkup(inline_keyboard=buttons)
    
    # Send list with inline buttons and ensure 1-step back reply keyboard is active
    await message.answer(report, parse_mode="HTML", reply_markup=markup)


@router.message(F.text == "📋 VIEW SCHEDULED")
async def sched_bc_view_handler(message: types.Message, state: FSMContext):
    """View scheduled broadcasts."""
    if not await is_admin(message.from_user.id):
        return
    await state.set_state(PowerStates.sched_bc_view_detail)
    await message.answer("📋 <b>Scheduled Broadcasts List</b>", reply_markup=get_sched_back_menu(), parse_mode="HTML")
    await _send_scheduled_view_page(message, state, page=0)


@router.message(F.text.in_({"⬅️ BACK", "⬅️ BACK TO SCHEDULES LIST", "⬅️ SCHEDULE LIST", "⬅️ SCHEDULES LIST"}))
async def back_to_schedules_list_handler(message: types.Message, state: FSMContext):
    """1-step back navigation handler."""
    data = await state.get_data()
    if data.get("in_item_detail", False):
        await state.set_state(PowerStates.sched_bc_view_detail)
        await state.update_data(in_item_detail=False)
        await _send_scheduled_view_page(message, state, page=0)
    else:
        await state.clear()
        await sched_bc_menu_start(message, state)


@router.message(PowerStates.sched_bc_view_detail, ~F.text.startswith("/"))
async def sched_bc_view_detail_input_handler(message: types.Message, state: FSMContext):
    """Handle typing index number (e.g. 1) or broadcast ID to display full message."""
    text = (message.text or "").strip()
    data = await state.get_data()
    is_in_item_detail = data.get("in_item_detail", False)
    
    # 1-Step Back Navigation
    if text in ["⬅️ BACK", "⬅️ BACK TO SCHEDULES LIST", "⬅️ SCHEDULE LIST", "⬅️ SCHEDULES LIST"]:
        if is_in_item_detail:
            await state.update_data(in_item_detail=False)
            await _send_scheduled_view_page(message, state, page=0)
        else:
            await state.clear()
            await sched_bc_menu_start(message, state)
        return

    # Check for menu navigation buttons
    if text in ["➕ ADD SCHEDULE", "📋 VIEW SCHEDULED", "✏️ EDIT SCHEDULE", "🗑️ DELETE SCHEDULE", "⬅️ BROADCAST MENU", "⬅️ SCHEDULE MENU", "❌ CANCEL"]:
        await state.clear()
        if text == "➕ ADD SCHEDULE":
            await sched_bc_add_start(message, state)
        elif text == "✏️ EDIT SCHEDULE":
            await sched_bc_edit_start(message, state)
        elif text == "🗑️ DELETE SCHEDULE":
            await sched_bc_delete_start(message, state)
        elif text in ["⬅️ BROADCAST MENU"]:
            await broadcast_handler(message, state)
        else:
            await sched_bc_menu_start(message, state)
        return

    # Find by Index Number or Broadcast ID (case-insensitive & status-flexible)
    doc = None
    clean_text = text.strip()
    if clean_text.isdigit():
        doc = col_broadcasts.find_one({"is_scheduled": True, "$or": [{"sch_brd_index": int(clean_text)}, {"sched_index": int(clean_text)}]})
    if not doc:
        import re
        doc = col_broadcasts.find_one({"is_scheduled": True, "broadcast_id": {"$regex": f"^{re.escape(clean_text)}$", "$options": "i"}})

    if doc:
        await state.update_data(in_item_detail=True)
        await _send_scheduled_full_detail(message, doc)
    else:
        await message.answer(
            f"⚠️ Scheduled broadcast <code>{html.escape(text)}</code> not found.\n"
            f"Please send a valid Index Number (e.g. <code>1</code>) or Broadcast ID (e.g. <code>schbrd1</code>).",
            parse_mode="HTML"
        )


@router.callback_query(F.data.startswith("b2_sched_dtl:"))
async def sched_bc_detail_cb(callback: types.CallbackQuery, state: FSMContext):
    """Handle inline button click for scheduled broadcast full details."""
    import re
    bc_id = callback.data.split(":")[1]
    doc = col_broadcasts.find_one({"is_scheduled": True, "broadcast_id": {"$regex": f"^{re.escape(bc_id)}$", "$options": "i"}})
    if doc:
        await state.update_data(in_item_detail=True)
        await _send_scheduled_full_detail(callback, doc)
    else:
        await callback.answer("⚠️ Scheduled broadcast not found.", show_alert=True)


@router.callback_query(F.data.startswith("b2_sched_view:"))
async def sched_bc_view_page_cb(callback: types.CallbackQuery, state: FSMContext):
    """Handle pagination callback for viewing scheduled broadcasts."""
    page = int(callback.data.split(":")[1])
    try:
        await callback.message.delete()
    except Exception:
        pass
    await state.set_state(PowerStates.sched_bc_view_detail)
    await state.update_data(in_item_detail=False)
    await _send_scheduled_view_page(callback.message, state, page=page)
    await callback.answer()


@router.callback_query(F.data == "b2_sched_nop")
async def sched_bc_nop_cb(callback: types.CallbackQuery):
    await callback.answer()


@router.message(F.text == "✏️ EDIT SCHEDULE")
async def sched_bc_edit_start(message: types.Message, state: FSMContext):
    """Start editing a scheduled broadcast."""
    if not await is_admin(message.from_user.id):
        return
    scheduled = _reindex_scheduled_broadcasts()
    if not scheduled:
        await message.answer(
            "⚠️ <b>No scheduled broadcasts available to edit.</b>",
            reply_markup=get_sched_broadcast_menu(),
            parse_mode="HTML"
        )
        return

    await _send_scheduled_view_page(message, state, page=0)
    await state.set_state(PowerStates.sched_bc_edit_select)
    await message.answer(
        "✏️ <b>EDIT SCHEDULED BROADCAST</b>\n\n"
        "Send the <b>Index Number</b> (e.g. <code>1</code>) or <b>Broadcast ID</b> to edit:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_edit_select, ~F.text.startswith("/"))
async def sched_bc_edit_selected(message: types.Message, state: FSMContext):
    """Process selected broadcast for editing."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    doc = None
    clean_text = text.strip()
    if clean_text.isdigit():
        doc = col_broadcasts.find_one({"is_scheduled": True, "$or": [{"sch_brd_index": int(clean_text)}, {"sched_index": int(clean_text)}]})
    if not doc:
        import re
        doc = col_broadcasts.find_one({"is_scheduled": True, "broadcast_id": {"$regex": f"^{re.escape(clean_text)}$", "$options": "i"}})

    if not doc:
        await message.answer("⚠️ Scheduled broadcast not found. Send a valid Index Number (e.g. <code>1</code>) or Broadcast ID (e.g. <code>schbrd1</code>).", parse_mode="HTML")
        return

    await state.update_data(edit_target_id=str(doc["_id"]), edit_bc_id=doc.get("broadcast_id"))
    await state.set_state(PowerStates.sched_bc_edit_choice)
    
    choice_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📝 EDIT TEXT"), KeyboardButton(text="🕐 EDIT TIME")],
            [KeyboardButton(text="👥 EDIT CATEGORY")],
            [KeyboardButton(text="⬅️ BACK")]
        ],
        resize_keyboard=True
    )
    time_str = _fmt_12h(doc.get("send_at"))
    await message.answer(
        f"✏️ <b>Editing Schedule #{doc.get('sched_index', '?')}</b> (<code>{doc.get('broadcast_id')}</code>)\n\n"
        f"Current Time: <b>{time_str}</b>\n"
        f"Current Category: <b>{doc.get('category', 'ALL')}</b>\n\n"
        f"Select what to edit:",
        reply_markup=choice_kb,
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_edit_choice, ~F.text.startswith("/"))
async def sched_bc_edit_choice_selected(message: types.Message, state: FSMContext):
    """Branch edit options."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    if text == "📝 EDIT TEXT":
        await state.set_state(PowerStates.sched_bc_edit_new_text)
        await message.answer("📝 Send the new message text:", reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
    elif text == "🕐 EDIT TIME":
        await state.set_state(PowerStates.sched_bc_edit_new_time)
        await message.answer(
            "🕐 Enter new schedule time in 12-hour format:\n"
            "Example: <code>2026-08-01 09:30 AM</code> or <code>2026-08-01 21:30</code>",
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True),
            parse_mode="HTML"
        )
    elif text == "👥 EDIT CATEGORY":
        data = await state.get_data()
        from bson import ObjectId
        doc = col_broadcasts.find_one({"_id": ObjectId(data["edit_target_id"])})
        if doc:
            cats = ["ALL", "YT", "IG", "IGCC", "YTCODE"]
            curr_cat = str(doc.get("category", "ALL")).upper()
            next_idx = (cats.index(curr_cat) + 1) % len(cats) if curr_cat in cats else 0
            new_cat = cats[next_idx]
            col_broadcasts.update_one({"_id": doc["_id"]}, {"$set": {"category": new_cat}})
            await state.clear()
            await message.answer(f"✅ Category updated to <b>{new_cat}</b>!", reply_markup=get_sched_broadcast_menu(), parse_mode="HTML")
        else:
            await state.clear()
            await message.answer("⚠️ Broadcast not found.", reply_markup=get_sched_broadcast_menu())
    else:
        await message.answer("⚠️ Select a valid edit option.")


@router.message(PowerStates.sched_bc_edit_new_text, ~F.text.startswith("/"))
async def sched_bc_edit_new_text_save(message: types.Message, state: FSMContext):
    """Save new message text."""
    new_text = (message.text or "").strip()
    if new_text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    data = await state.get_data()
    from bson import ObjectId
    col_broadcasts.update_one(
        {"_id": ObjectId(data["edit_target_id"])},
        {"$set": {"message_text": new_text, "message": new_text, "updated_at": now_local()}}
    )
    await state.clear()
    await message.answer("✅ <b>Scheduled broadcast text updated!</b>", reply_markup=get_sched_broadcast_menu(), parse_mode="HTML")


@router.message(PowerStates.sched_bc_edit_new_time, ~F.text.startswith("/"))
async def sched_bc_edit_new_time_save(message: types.Message, state: FSMContext):
    """Save new schedule time and auto re-index."""
    time_input = (message.text or "").strip()
    if time_input in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    send_at = None
    date_formats = [
        "%m/%d/%Y %I:%M %p", "%m/%d/%Y %I:%M%p", "%m/%d/%Y %H:%M",
        "%m-%d-%Y %I:%M %p", "%m-%d-%Y %I:%M%p", "%m-%d-%Y %H:%M",
        "%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M%p", "%Y-%m-%d %H:%M",
    ]
    for fmt in date_formats:
        try:
            send_at = datetime.strptime(time_input, fmt)
            break
        except ValueError:
            pass

    if not send_at:
        await message.answer("⚠️ Invalid format. Use <code>YYYY-MM-DD 09:30 AM</code>", parse_mode="HTML")
        return
        
    if send_at <= now_local():
        await message.answer("⚠️ Time must be in the future. Try again:")
        return

    data = await state.get_data()
    fmt_str = _fmt_12h(send_at)
    from bson import ObjectId
    col_broadcasts.update_one(
        {"_id": ObjectId(data["edit_target_id"])},
        {"$set": {"send_at": send_at, "send_at_str": fmt_str, "updated_at": now_local()}}
    )
    
    _reindex_scheduled_broadcasts()
    await state.clear()
    await message.answer(f"✅ <b>Schedule time updated to {fmt_str}!</b> (Auto-reindexed)", reply_markup=get_sched_broadcast_menu(), parse_mode="HTML")


@router.message(F.text == "🗑️ DELETE SCHEDULE")
async def sched_bc_delete_start(message: types.Message, state: FSMContext):
    """Start deleting a scheduled broadcast."""
    if not await is_admin(message.from_user.id):
        return
    scheduled = _reindex_scheduled_broadcasts()
    if not scheduled:
        await message.answer(
            "⚠️ <b>No scheduled broadcasts available to delete.</b>",
            reply_markup=get_sched_broadcast_menu(),
            parse_mode="HTML"
        )
        return

    await _send_scheduled_view_page(message, state, page=0)
    await state.set_state(PowerStates.sched_bc_delete_select)
    await message.answer(
        "🗑️ <b>DELETE SCHEDULED BROADCAST</b>\n\n"
        "Send the <b>Index Number(s)</b> (e.g. <code>1</code> or <code>1, 2</code>) or <b>Broadcast ID(s)</b> to cancel:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_delete_select, ~F.text.startswith("/"))
async def sched_bc_delete_process(message: types.Message, state: FSMContext):
    """Select scheduled broadcast for permanent deletion with confirmation."""
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "⬅️ BACK", "⬅️ SCHEDULE MENU"]:
        await sched_bc_menu_start(message, state)
        return

    items = [item.strip() for item in text.split(",")]
    matching_docs = []
    matching_info = []

    for item in items:
        doc = None
        clean_item = item.strip()
        if clean_item.isdigit():
            doc = col_broadcasts.find_one({"is_scheduled": True, "$or": [{"sch_brd_index": int(clean_item)}, {"sched_index": int(clean_item)}]})
        if not doc:
            import re
            doc = col_broadcasts.find_one({"is_scheduled": True, "broadcast_id": {"$regex": f"^{re.escape(clean_item)}$", "$options": "i"}})
            
        if doc:
            matching_docs.append(str(doc["_id"]))
            matching_info.append(f"#{doc.get('sched_index', '?')} (<code>{doc.get('broadcast_id')}</code>)")

    if not matching_docs:
        await message.answer("⚠️ No matching scheduled broadcasts found to delete.", parse_mode="HTML")
        return

    await state.update_data(delete_target_ids=matching_docs, delete_info_str=", ".join(matching_info))
    await state.set_state(PowerStates.sched_bc_delete_confirm)

    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM DELETE")],
            [KeyboardButton(text="⬅️ BACK")]
        ],
        resize_keyboard=True
    )

    await message.answer(
        f"⚠️ <b>CONFIRM PERMANENT DELETION</b>\n\n"
        f"Selected Broadcast(s):\n"
        f"• {', '.join(matching_info)}\n\n"
        f"<b>Are you sure you want to permanently delete these broadcast records?</b>\n"
        f"<i>This action cannot be undone.</i>",
        reply_markup=confirm_kb,
        parse_mode="HTML"
    )


@router.message(PowerStates.sched_bc_delete_confirm, ~F.text.startswith("/"))
async def sched_bc_delete_confirm_handler(message: types.Message, state: FSMContext):
    """Execute permanent deletion upon confirmation."""
    text = (message.text or "").strip()
    if text != "✅ CONFIRM DELETE":
        await sched_bc_menu_start(message, state)
        return

    data = await state.get_data()
    target_ids = data.get("delete_target_ids", [])
    info_str = data.get("delete_info_str", "")

    from bson import ObjectId
    deleted_count = 0
    for tid in target_ids:
        try:
            col_broadcasts.delete_one({"_id": ObjectId(tid)})
            deleted_count += 1
        except Exception:
            pass

    _reindex_scheduled_broadcasts()
    await state.clear()

    await message.answer(
        f"✅ <b>Successfully deleted {deleted_count} scheduled broadcast(s)!</b>\n"
        f"Deleted: <b>{info_str}</b>\n\n"
        f"<i>All remaining scheduled blasts have been automatically re-sorted & re-indexed (#1, #2, #3...) with no gaps.</i>",
        reply_markup=get_sched_broadcast_menu(),
        parse_mode="HTML"
    )
    log_admin_action(
        message.from_user.id, "DELETE_SCHEDULED_BROADCAST",
        f"Deleted {deleted_count} scheduled broadcasts: {info_str}",
        admin_name=message.from_user.first_name or ""
    )


@router.message(F.text == "⚡ POWER TOOLS")
async def power_tools_menu(message: types.Message, state: FSMContext):
    """Enter the Power Tools submenu."""
    if not await is_admin(message.from_user.id):
        return
    await state.clear()
    await message.answer(
        "⚡ <b>POWER TOOLS</b>\n\nSelect a tool:",
        reply_markup=get_power_menu(),
        parse_mode="HTML"
    )


async def _build_power_guide_report(page: int = 0) -> tuple:
    """Build paginated Power Tools User Manual with inline navigation buttons."""
    TOTAL_PAGES = 3
    page = max(0, min(page, TOTAL_PAGES - 1))

    if page == 0:
        # Page 1: User Search, Direct DMs & Segmented Blasts
        report = (
            "📖 <b>POWER TOOLS MANUAL — Page 1/3</b>\n"
            "<i>User Search, Direct DMs & Segmented Blasts</i>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "🔍 <b>User Search (`🔍 USER SEARCH`):</b>\n"
            "  • Search users by Name, @username, MSA ID (<code>MSA+042...</code>), or Telegram ID.\n"
            "  • Multi-match lists show exact IDs for precision lookup.\n\n"
            "📨 <b>Send Direct DM (`📨 SEND DM TO USER`):</b>\n"
            "  • Send custom formatted DMs directly to an individual user via Bot 1 token.\n"
            "  • Automatically logs admin name, user ID, and message in audit trail.\n\n"
            "👥 <b>Segmented Blasts (`👥 SEGMENTED BLAST`):</b>\n"
            "  • Target specific audiences: 0-referrers, active referrers (&ge; N), credit holders (&ge; N), new members, or dormant users.\n"
            "  • Shows real-time target audience count preview before sending."
        )
    elif page == 1:
        # Page 2: Broadcasts & Ticket Automation
        report = (
            "📖 <b>POWER TOOLS MANUAL — Page 2/3</b>\n"
            "<i>Scheduled Broadcasts & Ticket Systems</i>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "📅 <b>Scheduled Broadcasts (`📅 SCHEDULE BROADCAST`):</b>\n"
            "  • Compose broadcasts today and time-release them later.\n"
            "  • Pick presets (In 1h, Tomorrow 9 AM, Tonight 9 PM) or custom <code>YYYY-MM-DD HH:MM</code>.\n\n"
            "🎫 <b>Ticket Push Alerts (Automated):</b>\n"
            "  • Background task checks every 5 minutes.\n"
            "  • Automatically sends Telegram DM alerts to support admins when new tickets arrive.\n\n"
            "📋 <b>Export Tickets to CSV (`📋 EXPORT TICKETS`):</b>\n"
            "  • Export up to 500 support tickets into a clean <code>.csv</code> file with status breakdown."
        )
    else:
        # Page 3: Audit Logs, Economy & System Controls
        report = (
            "📖 <b>POWER TOOLS MANUAL — Page 3/3</b>\n"
            "<i>Audit Trail, Credit History & Maintenance Controls</i>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "📋 <b>Admin Audit Log (`📋 AUDIT LOG`):</b>\n"
            "  • Master Admin exclusive inline viewer to inspect recent admin actions (10 items/page).\n\n"
            "💳 <b>Credit Adjustment History:</b>\n"
            "  • Logs all manual credit edits with 365-day TTL index, surfaced in user profiles.\n\n"
            "🌍 <b>Geo & Language Analytics (`🌍 GEO ANALYTICS`):</b>\n"
            "  • Demographical report showing top user languages with flags, Premium %, and traffic entry sources."
        )

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b2_pwr_guide:{page-1}"))
    nav_row.append(InlineKeyboardButton(text=f"📄 {page+1}/{TOTAL_PAGES}", callback_data="b2_pwr_noop"))
    if page < TOTAL_PAGES - 1:
        nav_row.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b2_pwr_guide:{page+1}"))

    markup = InlineKeyboardMarkup(inline_keyboard=[nav_row])
    return report, markup


@router.callback_query(F.data.startswith("b2_pwr_guide:"))
async def b2_power_guide_page_cb(callback: types.CallbackQuery):
    """Navigate pages in Power Tools Manual."""
    try:
        page = int(callback.data.split(":")[1])
        report, markup = await _build_power_guide_report(page)
        await callback.message.edit_text(report, parse_mode="HTML", reply_markup=markup)
    except Exception as _e:
        logger.error(f"[PWR_GUIDE_CB] Error on page navigation: {_e}")
        await callback.answer("Unable to update page", show_alert=True)
    await callback.answer()


@router.callback_query(F.data == "b2_pwr_noop")
async def b2_pwr_noop_cb(callback: types.CallbackQuery):
    await callback.answer()


@router.message(F.text == "📨 SEND DM TO USER")
async def dm_user_start(message: types.Message, state: FSMContext):
    """F5: Send a direct message to any user via bot_1."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "support"):
        return
    await state.set_state(PowerStates.dm_user_id)
    await message.answer(
        "📨 <b>DIRECT MESSAGE TO USER</b>\n\n"
        "Enter the Telegram <b>User ID</b> or <b>MSA ID</b>:\n\n"
        "(Message will be sent from Bot 1)",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.dm_user_id, ~F.text.startswith("/"))
async def dm_user_id_received(message: types.Message, state: FSMContext):
    """F5: Resolve the target user."""
    text = (message.text or "").strip()
    if text in ("❌ CANCEL", "⬅️ BACK"):
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_power_menu())
        return

    loading = await message.answer("🔍 Looking up user...")
    uid, tracking_doc, msa_doc, uv_doc = await _resolve_user_from_query(text)
    await loading.delete()

    if uid == "MULTI":
        # tracking_doc holds the candidate list in this case
        candidates = tracking_doc
        lines = "\n".join(
            f"  • <code>{c['user_id']}</code> — {html.escape(c.get('first_name', '?'))} (@{c.get('username', '?')})"
            for c in candidates
        )
        await message.answer(
            f"⚠️ Multiple users found. Enter an exact User ID:\n\n{lines}",
            parse_mode="HTML"
        )
        return

    if not uid:
        await message.answer("❌ User not found. Check the ID and try again.")
        return

    primary = tracking_doc or msa_doc or uv_doc or {}
    fname   = primary.get("first_name") or f"User {uid}"
    await state.update_data(dm_target_uid=uid, dm_target_name=fname)
    await state.set_state(PowerStates.dm_user_message)
    await message.answer(
        f"👤 Target: <b>{html.escape(str(fname))}</b> (ID: <code>{uid}</code>)\n\n"
        f"✍️ Write the message to send:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.dm_user_message, ~F.text.startswith("/"))
async def dm_user_message_received(message: types.Message, state: FSMContext):
    """F5: Receive DM content — show confirm."""
    text = (message.text or "").strip()
    if text == "❌ CANCEL":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_power_menu())
        return
    data = await state.get_data()
    await state.update_data(dm_message=text)
    await state.set_state(PowerStates.dm_user_confirm)
    await message.answer(
        f"📋 <b>DM PREVIEW</b>\n\n"
        f"To: <b>{html.escape(str(data.get('dm_target_name', '?')))}</b> (ID: <code>{data.get('dm_target_uid')}</code>)\n\n"
        f"<i>{html.escape(text[:500])}</i>\n\n"
        f"Send this message?",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✅ SEND DM")],
                [KeyboardButton(text="❌ CANCEL")],
            ],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(PowerStates.dm_user_confirm, ~F.text.startswith("/"))
async def dm_user_execute(message: types.Message, state: FSMContext):
    """F5: Send the DM via bot_1."""
    text = (message.text or "").strip()
    if text != "✅ SEND DM":
        await state.clear()
        await message.answer("Cancelled.", reply_markup=get_power_menu())
        return

    data     = await state.get_data()
    target   = data.get("dm_target_uid")
    dm_text  = data.get("dm_message", "")
    fname    = data.get("dm_target_name", "")
    await state.clear()

    try:
        await bot_1.send_message(target, dm_text)
        await message.answer(
            f"✅ <b>DM sent</b> to {html.escape(str(fname))} (ID: <code>{target}</code>).",
            reply_markup=get_power_menu(),
            parse_mode="HTML"
        )
        log_admin_action(
            message.from_user.id, "DIRECT_DM",
            f"DM sent to {target} ({fname[:30]})",
            target_user_id=target,
            admin_name=message.from_user.first_name or ""
        )
    except Exception as _dm_err:
        await message.answer(
            f"❌ DM failed: {html.escape(str(_dm_err))}",
            reply_markup=get_power_menu(),
            parse_mode="HTML"
        )


_AUDIT_PAGE_SIZE = 10


def _build_audit_page(entries: list, page: int) -> tuple:
    """Build audit log page text + inline keyboard."""
    total_pages = max(1, (len(entries) + _AUDIT_PAGE_SIZE - 1) // _AUDIT_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start = page * _AUDIT_PAGE_SIZE
    chunk = entries[start: start + _AUDIT_PAGE_SIZE]

    lines = [f"📋 <b>AUDIT LOG</b> — Page {page + 1}/{total_pages}\n━━━━━━━━━━━━━━━━━━━━━━━\n"]
    for entry in chunk:
        ts = entry.get("timestamp")
        ts_str = safe_format_date(ts, "%b %d  %I:%M %p", str(ts))
        admin_name = html.escape(str(entry.get("admin_name") or f"ID:{entry.get('admin_id', '?')}"))
        action     = html.escape(str(entry.get("action", "")))
        details    = html.escape(str(entry.get("details", ""))[:80])
        target     = entry.get("target_user_id")
        target_str = f" → <code>{target}</code>" if target else ""
        lines.append(f"\n🕐 {ts_str}\n👤 {admin_name}{target_str}\n⚡ {action}\n📝 {details}")

    text = "\n".join(lines)

    kb_rows = []
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"audit_pg:{page-1}"))
    nav.append(InlineKeyboardButton(text=f"{page+1}/{total_pages}", callback_data="audit_noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"audit_pg:{page+1}"))
    if nav:
        kb_rows.append(nav)
    kb_rows.append([InlineKeyboardButton(text="🔄 REFRESH", callback_data="audit_pg:0")])
    return text, InlineKeyboardMarkup(inline_keyboard=kb_rows)


@router.message(F.text == "📋 AUDIT LOG")
async def audit_log_handler(message: types.Message, state: FSMContext):
    """F6: Show paginated admin audit log (master admin only)."""
    if message.from_user.id != MASTER_ADMIN_ID:
        await message.answer("🔒 Audit Log is restricted to the master admin.")
        return
    loading = await message.answer("📋 Loading audit log...")
    try:
        entries = list(col_admin_audit_log.find({}, {"_id": 0}).sort("timestamp", -1).limit(100))
        if not entries:
            await loading.edit_text("📋 Audit log is empty. Actions will appear here after admins use the panel.")
            return
        text, kb = _build_audit_page(entries, 0)
        await loading.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception as _e:
        await loading.edit_text(f"❌ Error: {_e}")


@router.callback_query(F.data.startswith("audit_pg:"))
async def audit_log_page_cb(callback: types.CallbackQuery):
    """F6: Navigate audit log pages."""
    if callback.from_user.id != MASTER_ADMIN_ID:
        await callback.answer("Access denied.", show_alert=True)
        return
    try:
        page = int(callback.data.split(":")[1])
        entries = list(col_admin_audit_log.find({}, {"_id": 0}).sort("timestamp", -1).limit(100))
        text, kb = _build_audit_page(entries, page)
        await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception as _e:
        await callback.answer(f"Error: {_e}", show_alert=True)
    await callback.answer()


@router.callback_query(F.data == "audit_noop")
async def audit_noop_cb(callback: types.CallbackQuery):
    await callback.answer()


def _stamp_credit_adjustment(admin_id: int, user_id: int, amount: int, reason: str, admin_name: str = "") -> None:
    """F7: Record a credit adjustment to bot2_credit_adjustments. Call from credit edit handlers."""
    try:
        col_credit_adjustments.insert_one({
            "admin_id":   admin_id,
            "admin_name": admin_name,
            "user_id":    user_id,
            "amount":     amount,
            "reason":     reason,
            "timestamp":  now_local(),
        })
    except Exception:
        pass  # Non-fatal


def _get_credit_history_text(user_id: int) -> str:
    """F7: Return last 5 credit adjustments for a user as formatted HTML string."""
    try:
        entries = list(col_credit_adjustments.find(
            {"user_id": user_id}, {"_id": 0}
        ).sort("timestamp", -1).limit(5))
        if not entries:
            return "\n💳 <b>Credit Adjustments:</b> <i>None recorded</i>"
        lines = ["\n💳 <b>Recent Credit Adjustments (last 5):</b>"]
        for e in entries:
            ts = e.get("timestamp")
            ts_str = ts.strftime("%b %d  %I:%M %p") if hasattr(ts, "strftime") else ""
            amt    = e.get("amount", 0)
            sign   = "+" if amt >= 0 else ""
            adm    = html.escape(str(e.get("admin_name") or f"Admin {e.get('admin_id','?')}"))
            reason = html.escape(str(e.get("reason", ""))[:50])
            lines.append(f"  {ts_str}  <b>{sign}{amt}</b> by {adm} — {reason}")
        return "\n".join(lines)
    except Exception:
        return ""


@router.message(F.text == "📋 EXPORT TICKETS")
async def export_tickets_csv_handler(message: types.Message, state: FSMContext):
    """F9: Generate and send a CSV of support tickets."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "support"):
        return
    loading = await message.answer(
        "⏳ Generating ticket export..."
    )
    try:
        import csv, io as _io

        tickets = list(col_support_tickets.find(
            {},
            {"user_id": 1, "first_name": 1, "username": 1, "status": 1,
             "category": 1, "message": 1, "created_at": 1, "resolved_at": 1, "_id": 1}
        ).sort("created_at", -1).limit(500))

        output = _io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "ticket_id", "user_id", "first_name", "username",
            "status", "category", "created_at", "resolved_at", "message_preview"
        ])
        for t in tickets:
            created_str  = safe_format_date(t.get("created_at"), "%Y-%m-%d %H:%M", "")
            resolved_str = safe_format_date(t.get("resolved_at"), "%Y-%m-%d %H:%M", "")
            preview      = str(t.get("message") or "")[:50].replace("\n", " ")
            writer.writerow([
                str(t["_id"]),
                t.get("user_id", ""),
                t.get("first_name", ""),
                t.get("username", ""),
                t.get("status", ""),
                t.get("category", ""),
                created_str,
                resolved_str,
                preview,
            ])

        csv_bytes = output.getvalue().encode("utf-8")
        now_str   = now_local().strftime("%Y%m%d_%H%M")
        filename  = f"support_tickets_{now_str}.csv"
        open_count     = sum(1 for t in tickets if t.get("status") == "open")
        resolved_count = sum(1 for t in tickets if t.get("status") == "resolved")

        await message.answer_document(
            BufferedInputFile(csv_bytes, filename=filename),
            caption=(
                f"📋 <b>Ticket Export</b>\n\n"
                f"Total: <b>{len(tickets)}</b> tickets\n"
                f"🟡 Open: <b>{open_count}</b>\n"
                f"✅ Resolved: <b>{resolved_count}</b>\n"
                f"📅 Generated: {now_local().strftime('%Y-%m-%d %H:%M')}"
            ),
            parse_mode="HTML"
        )
        await loading.delete()
        log_admin_action(
            message.from_user.id, "EXPORT_TICKETS",
            f"{len(tickets)} tickets exported",
            admin_name=message.from_user.first_name or ""
        )

    except Exception as _e:
        await loading.edit_text(f"❌ Export failed: {html.escape(str(_e))}")


_LANG_FLAG_MAP = {
    "en": "🇬🇧", "ar": "🇸🇦", "ur": "🇵🇰", "hi": "🇮🇳", "fr": "🇫🇷",
    "tr": "🇹🇷", "de": "🇩🇪", "es": "🇪🇸", "pt": "🇧🇷", "ru": "🇷🇺",
    "id": "🇮🇩", "ms": "🇲🇾", "bn": "🇧🇩", "fa": "🇮🇷", "zh": "🇨🇳",
    "ja": "🇯🇵", "ko": "🇰🇷", "nl": "🇳🇱", "it": "🇮🇹", "pl": "🇵🇱",
}


@router.message(F.text == "🌍 GEO ANALYTICS")
async def geo_analytics_handler(message: types.Message, state: FSMContext):
    """F10: Language/geo breakdown + premium %, source distribution, join-time patterns."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "traffic"):
        return
    loading = await message.answer("🌍 Compiling geographic analytics...")

    try:
        # Language codes from user_tracking (has language_code)
        all_tracking = list(col_user_tracking.find({}, {"language_code": 1, "source": 1, "user_id": 1}))
        total_tracked = max(len(all_tracking), 1)

        # Language distribution
        lang_counts: dict = {}
        source_counts: dict = {}
        for doc in all_tracking:
            lc = (doc.get("language_code") or "unknown").lower()[:5]
            lang_counts[lc] = lang_counts.get(lc, 0) + 1
            src = doc.get("source", "DIRECT")
            source_counts[src] = source_counts.get(src, 0) + 1

        # Top 8 languages
        top_langs = sorted(lang_counts.items(), key=lambda x: x[1], reverse=True)[:8]

        lang_lines = []
        for lang, cnt in top_langs:
            flag  = _LANG_FLAG_MAP.get(lang, "🌐")
            pct   = cnt / total_tracked * 100
            bar   = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
            lang_lines.append(f"  {flag} <code>{lang.upper():5}</code>  {cnt:,}  ({pct:.1f}%)\n     {bar}")

        # Premium %
        premium_count = col_user_verification.count_documents({"is_premium": True, "vault_joined": True})
        vault_total   = col_user_verification.count_documents({"vault_joined": True})
        premium_pct   = premium_count / max(vault_total, 1) * 100

        # Source distribution
        src_lines = []
        src_icons = {"IG": "📸", "YT": "📺", "IGCC": "📎", "YTCODE": "🔗", "DIRECT": "🤖"}
        for src, cnt in sorted(source_counts.items(), key=lambda x: x[1], reverse=True):
            icon = src_icons.get(src, "🔷")
            pct  = cnt / total_tracked * 100
            src_lines.append(f"  {icon} {src}: <b>{cnt:,}</b> ({pct:.1f}%)")

        report = (
            f"🌍 <b>GEO &amp; LANGUAGE ANALYTICS</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 <b>Total tracked users:</b> {total_tracked:,}\n"
            f"🏛️ <b>Vault members:</b> {vault_total:,}\n"
            f"💎 <b>Telegram Premium users:</b> {premium_count:,} ({premium_pct:.1f}%)\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🗣️ <b>Top Languages:</b>\n\n" +
            "\n".join(lang_lines) +
            "\n\n━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📥 <b>Entry Source Distribution:</b>\n\n" +
            "\n".join(src_lines) +
            f"\n\n<i>Data from bot2_user_tracking · {total_tracked:,} users</i>"
        )

        await loading.edit_text(report, parse_mode="HTML")

    except Exception as _e:
        await loading.edit_text(f"❌ Error: {html.escape(str(_e))}")


async def bot2_health_monitor():

    """Background health monitor — checks every hour, reports issues instantly"""
    while True:
        try:
            await asyncio.sleep(3600)  # Every hour

            # Check MongoDB
            try:
                t0 = time.time()
                client.admin.command('ping')
                latency_ms = (time.time() - t0) * 1000
                print(f"✅ [HEALTH] DB OK — {latency_ms:.1f}ms")
                if latency_ms > 2000:
                    await notify_master_admin("DB Latency Warning", f"MongoDB latency {latency_ms:.0f}ms (high)", "WARNING", True)
            except Exception as e:
                print(f"❌ [HEALTH] DB FAILED: {e}")
                healed = await bot2_auto_heal("DB Health Check", e)
                if not healed:
                    await notify_master_admin("DB Health Check", str(e), "CRITICAL", False)

            # Check bot connection
            try:
                me = await bot.get_me()
                print(f"✅ [HEALTH] Bot OK — @{me.username}")
            except Exception as e:
                print(f"❌ [HEALTH] Bot connection FAILED: {e}")
                await notify_master_admin("Bot Connection Check", str(e), "CRITICAL", False)

        except asyncio.CancelledError:
            print("💊 [HEALTH] Bot2 health monitor stopping...")
            break
        except Exception as e:
            print(f"❌ [HEALTH MONITOR ERROR] {e}")


_MONTHLY_RESTORE_KEYS = {
    "bot1_user_verification":      "user_id",
    "bot1_msa_ids":                "user_id",
    "bot1_support_tickets":        "user_id",
    "bot1_banned_users":           "user_id",
    "bot1_suspended_features":     "user_id",
    "bot1_permanently_banned_msa": "msa_id",
    "bot2_broadcasts":       "broadcast_id",
    "bot2_admins":           "user_id",
    "bot2_user_tracking":    "user_id",
    "bot1_offline_log":       "_id",
    "bot1_state_persistence": "key",
    "bot2_runtime_state":    "state_key",
    "bot2_backups":          "_id",
    "bot2_access_attempts":  "_id",
    "cleanup_backups":        "_id",
    "cleanup_logs":           "_id",
    "bot2_live_terminal_logs":     "_id",
    "bot1_backups":           "_id",
    "bot1_restore_data":      "_id",
    "bot2_restore_data":     "_id",
}


def _mongo_json_encoder_b2(obj):
    """Serialize MongoDB-specific types (ObjectId, datetime, bytes) for json.dumps."""
    import datetime as _dt
    try:
        from bson import ObjectId
        if isinstance(obj, ObjectId):
            return str(obj)
    except ImportError:
        pass
    if isinstance(obj, (_dt.datetime, _dt.date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.hex()
    return str(obj)


async def _send_col_json_bot2(col_name: str, unique_key: str, now) -> tuple:
    """Dump one collection to gzip JSON and deliver to master admin. Returns (count, bytes)."""
    import json, gzip, io
    from aiogram.types import BufferedInputFile

    period    = "AM" if now.hour < 12 else "PM"
    ts_label  = now.strftime(f"%B %d, %Y \u2014 %I:%M {period}")
    month_str = now.strftime("%B_%Y")
    date_str  = now.strftime("%Y-%m-%d_%I%M")

    records = []
    for doc in db[col_name].find({}):
        doc["_id"] = str(doc.get("_id", ""))
        records.append(doc)

    CHUNK  = 50_000  # split >50k records to stay within Telegram's 50 MB file limit
    chunks = [records[i:i+CHUNK] for i in range(0, len(records), CHUNK)] if records else [[]]
    total_bytes = 0

    for idx, chunk in enumerate(chunks, 1):
        payload = {
            "collection":         col_name,
            "exported_at":        ts_label,
            "month":              now.strftime("%B %Y"),
            "total_records":      len(records),
            "part":               idx,
            "total_parts":        len(chunks),
            "restore_unique_key": unique_key,
            "records":            chunk,
        }
        raw  = json.dumps(payload, default=_mongo_json_encoder_b2, ensure_ascii=False, indent=2).encode()
        buf  = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
            gz.write(raw)
        data   = buf.getvalue()
        suffix = f"_part{idx}of{len(chunks)}" if len(chunks) > 1 else ""
        fname  = f"{col_name}_{month_str}_{date_str}_{period}{suffix}.json.gz"
        cap    = (
            f"\U0001f4e6 <b>{col_name}</b>"
            + (f" [{idx}/{len(chunks)}]" if len(chunks) > 1 else "")
            + f"\n{len(chunk):,} records \u00b7 {len(data)/1024:.1f} KB compressed"
        )
        await bot.send_document(
            MASTER_ADMIN_ID,
            BufferedInputFile(data, filename=fname),
            caption=cap,
            parse_mode="HTML",
        )
        total_bytes += len(data)
        await asyncio.sleep(0.5)

    return len(records), total_bytes


async def monthly_json_delivery_bot2():
    """Background task: 1st of every month, 09:30\u201311:59 AM \u2014 full JSON backup of ALL collections."""
    while True:
        try:
            now = now_local()
            is_window = (
                now.day == 1
                and ((now.hour == 9 and now.minute >= 30) or (10 <= now.hour <= 11))
            )
            if is_window:
                month_key = now.strftime("%Y-%m")
                track_key = f"monthly_json_{month_key}"
                if not db["bot2_runtime_state"].find_one({"state_key": track_key}):
                    db["bot2_runtime_state"].update_one(
                        {"state_key": track_key},
                        {"$set": {"state_key": track_key, "run_at": now.isoformat()}},
                        upsert=True,
                    )
                    # ── Only back up meaningful data collections (not internal/log collections) ──
                    _SKIP_MONTHLY = {
                        "bot2_live_terminal_logs",   # internal logs — not useful in monthly dump
                        "bot2_runtime_state",         # scheduler dedup state — not user data
                        "bot1_pre_reset_backups",     # internal rollback — huge, already on prod
                        "bot2_pre_reset_backups",     # internal rollback — huge, already on prod
                        "bot2_cleanup_backups",       # broadcast rollback snapshots — already on prod
                        "bot2_cleanup_logs",          # internal cleanup event logs
                        "bot1_offline_log",           # bot on/off event log — not critical monthly
                        "bot2_backup_history",         # backup event history — on backup cluster
                    }
                    all_db_cols = sorted(db.list_collection_names())
                    all_cols    = [c for c in all_db_cols if c not in _SKIP_MONTHLY]
                    period   = "AM" if now.hour < 12 else "PM"
                    ts_label = now.strftime(f"%B %d, %Y \u2014 %I:%M {period}")
                    await bot.send_message(
                        MASTER_ADMIN_ID,
                        f"\U0001f4e6 <b>BOT 2 \u2014 MONTHLY FULL JSON BACKUP</b>\n\n"
                        f"\U0001f5d3 <b>{now.strftime('%B %Y')}</b>\n"
                        f"\U0001f558 {ts_label}\n\n"
                        f"Delivering <b>{len(all_cols)}</b> data collections \u2014 MSANodeDB snapshot.\n"
                        f"Internal/log collections excluded. Every file is independently restorable.",
                        parse_mode="HTML",
                    )

                    total_records = 0
                    total_bytes   = 0
                    errors: list  = []
                    for col_name in all_cols:
                        unique_key = _MONTHLY_RESTORE_KEYS.get(col_name, "_id")
                        try:
                            cnt, nb = await _send_col_json_bot2(col_name, unique_key, now)
                            total_records += cnt
                            total_bytes   += nb
                        except Exception as e:
                            errors.append(f"{col_name}: {e}")
                            print(f"\u274c Monthly JSON bot2 \u2014 {col_name}: {e}")
                    summary = (
                        f"\u2705 <b>BOT 2 MONTHLY BACKUP COMPLETE</b>\n\n"
                        f"\U0001f5d3 {now.strftime('%B %Y')}\n"
                        f"\U0001f4ca Total records: <b>{total_records:,}</b>\n"
                        f"\U0001f4be Compressed: <b>{total_bytes/1024:.1f} KB</b>\n"
                        f"\U0001f4c1 Collections: <b>{len(all_cols)-len(errors)}/{len(all_cols)}</b>"
                    )
                    if errors:
                        summary += "\n\n\u26a0\ufe0f Errors:\n" + "\n".join(f"\u2022 {e}" for e in errors)
                    await bot.send_message(MASTER_ADMIN_ID, summary, parse_mode="HTML")
                    print(f"\u2705 Bot 2 monthly JSON backup done \u2014 {total_records:,} records, {total_bytes/1024:.1f} KB")
            await asyncio.sleep(1800)   # check every 30 minutes
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"\u274c monthly_json_delivery_bot2: {e}")
            await asyncio.sleep(300)

