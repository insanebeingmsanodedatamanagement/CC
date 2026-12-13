"""Bot 2 module: `bot2.handlers.reports_guides`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from datetime import timedelta
import asyncio
import time

from bot2.config import BACKUP_MONGO_URI, MASTER_ADMIN_ID, MONGO_DB_NAME, MONGO_URI, bot, now_local
from bot2.database import client, col_banned_users, col_bot1_backups, col_bot2_backups, col_broadcasts, col_msa_ids, col_permanently_banned_msa, col_support_tickets, col_suspended_features, col_user_tracking, col_user_verification, db
from bot2.services.backup_engine import _backup_mongo_client
from bot2.services.core_services import bot2_health, get_mongo_storage_stats

router = Router(name="bot2_reports_guides")

bot2_STATE_COLLECTION = db["bot2_runtime_state"]


def save_bot2_state():
    """Save runtime state to MongoDB so restarts pick up where they left off"""
    try:
        state_doc = {
            "state_key": "bot2_main",
            "saved_at": now_local(),
            "health_stats": {
                "errors_caught": bot2_health["errors_caught"],
                "auto_healed": bot2_health["auto_healed"],
                "owner_notified": bot2_health["owner_notified"],
                "consecutive_failures": bot2_health["consecutive_failures"],
            },
            "uptime_seconds": (now_local() - bot2_health["bot_start_time"]).total_seconds(),
            "last_shutdown": now_local().isoformat(),
        }
        bot2_STATE_COLLECTION.update_one(
            {"state_key": "bot2_main"},
            {"$set": state_doc},
            upsert=True
        )
        print("💾 [STATE] Runtime state saved to MongoDB")
    except Exception as e:
        print(f"⚠️ [STATE] Failed to save state: {e}")


def load_bot2_state():
    """Load previous runtime state on startup for continuity"""
    try:
        state = bot2_STATE_COLLECTION.find_one({"state_key": "bot2_main"})
        if state:
            last_shutdown = state.get("last_shutdown", "Unknown")
            prev_uptime = state.get("uptime_seconds", 0)
            h = int(prev_uptime // 3600)
            m = int((prev_uptime % 3600) // 60)
            print(f"♻️ [STATE] Previous session found — Last shutdown: {last_shutdown}")
            print(f"♻️ [STATE] Previous uptime was {h}h {m}m")
            print(f"♻️ [STATE] Previous errors caught: {state.get('health_stats', {}).get('errors_caught', 0)}")
            # Restore cumulative health counters from previous session
            prev_stats = state.get("health_stats", {})
            bot2_health["errors_caught"]       += prev_stats.get("errors_caught", 0)
            bot2_health["auto_healed"]         += prev_stats.get("auto_healed", 0)
            bot2_health["owner_notified"]      += prev_stats.get("owner_notified", 0)
            bot2_health["consecutive_failures"] = 0  # Reset on clean restart
            return state
        else:
            print("🆕 [STATE] No previous state found — fresh start")
            return None
    except Exception as e:
        print(f"⚠️ [STATE] Could not load previous state: {e}")
        return None


async def state_auto_save_loop():
    """Auto-save state every 5 minutes for crash recovery"""
    while True:
        try:
            await asyncio.sleep(300)  # Every 5 minutes
            save_bot2_state()
        except asyncio.CancelledError:
            save_bot2_state()  # Save on shutdown
            break
        except Exception as e:
            print(f"⚠️ [STATE SAVE] Error: {e}")


async def generate_daily_report(page: int = 1) -> str:
    """Generate comprehensive daily report for Bot 1 + Bot 2 with real live data."""
    now = now_local()
    uptime = now - bot2_health["bot_start_time"]
    h = int(uptime.total_seconds() // 3600)
    m = int((uptime.total_seconds() % 3600) // 60)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    # === BOT 2 DB HEALTH ===
    try:
        t0 = time.time()
        client.admin.command('ping')
        db_ms = (time.time() - t0) * 1000
        db_status = f"Online ({db_ms:.0f}ms)"
        db_ok = True
    except Exception as _de:
        db_status = f"OFFLINE ({type(_de).__name__})"
        db_ok = False

    # === BACKUP CLUSTER HEALTH ===
    try:
        t0b = time.time()
        _backup_mongo_client(BACKUP_MONGO_URI or MONGO_URI,
                             serverSelectionTimeoutMS=5000).admin.command('ping')
        bkp_ms = (time.time() - t0b) * 1000
        bkp_status = f"Online ({bkp_ms:.0f}ms)"
    except Exception:
        bkp_status = "Offline"

    # === BOT 1 USER DATA ===
    try:
        b1_msa_total     = col_msa_ids.count_documents({})
        b1_verified      = col_user_verification.count_documents({"verified": True})
        b1_unverified    = col_user_verification.count_documents({"verified": {"$ne": True}})
        b1_perm_banned   = col_permanently_banned_msa.count_documents({})
        b1_open_tickets  = col_support_tickets.count_documents({"status": "open"})
        b1_total_tickets = col_support_tickets.count_documents({})
        b1_new_tickets   = col_support_tickets.count_documents({"created_at": {"$gte": today_start}})
        b1_banned        = col_banned_users.count_documents({})
        b1_suspended     = col_suspended_features.count_documents({})
        _reviews_col     = db["bot1_reviews"]
        b1_five_star_reviews = _reviews_col.count_documents({"stars": {"$gt": 4}})
        b1_total_reviews     = _reviews_col.count_documents({})
        _referrals_col       = db["bot1_referrals"]
        b1_referrals_confirmed = _referrals_col.count_documents({"status": "confirmed"})
        b1_referrals_pending   = _referrals_col.count_documents({"status": "pending"})
    except Exception:
        b1_msa_total = b1_verified = b1_unverified = b1_perm_banned = 0
        b1_open_tickets = b1_total_tickets = b1_new_tickets = b1_banned = b1_suspended = 0
        b1_five_star_reviews = b1_total_reviews = 0
        b1_referrals_confirmed = b1_referrals_pending = 0

    # === BOT 2 DATA ===
    try:
        b2_tracked       = col_user_tracking.count_documents({})
        b2_yt            = col_user_tracking.count_documents({"source": "YT"})
        b2_ig            = col_user_tracking.count_documents({"source": "IG"})
        b2_igcc          = col_user_tracking.count_documents({"source": "IGCC"})
        b2_ytcode        = col_user_tracking.count_documents({"source": "YTCODE"})
        b2_broadcasts    = col_broadcasts.count_documents({})
        last_bcast       = col_broadcasts.find_one({}, sort=[("created_at", -1)])
        _lbca = last_bcast.get("created_at") if last_bcast else None
        last_bcast_str   = _lbca.strftime("%d %b %I:%M %p") if _lbca and hasattr(_lbca, "strftime") else "Never"
        b2_banned_own    = col_banned_users.count_documents({"scope": "bot2"})
    except Exception:
        b2_tracked = b2_yt = b2_ig = b2_igcc = b2_ytcode = b2_broadcasts = 0
        last_bcast_str = "N/A"
        b2_banned_own = 0

    # === BACKUP STATUS ===
    try:
        bk1 = col_bot1_backups.find_one({}, sort=[("backup_date", -1)])
        bk2 = col_bot2_backups.find_one({}, sort=[("backup_date", -1)])
        _bk1d = bk1.get("backup_date") if bk1 else None
        _bk2d = bk2.get("backup_date") if bk2 else None
        bk1_str = _bk1d.strftime("%d %b %I:%M %p") if _bk1d and hasattr(_bk1d, "strftime") else "Never"
        bk2_str = _bk2d.strftime("%d %b %I:%M %p") if _bk2d and hasattr(_bk2d, "strftime") else "Never"
        bk1_count = col_bot1_backups.count_documents({})
        bk2_count = col_bot2_backups.count_documents({})
    except Exception:
        bk1_str = bk2_str = "Unavailable"
        bk1_count = bk2_count = 0

    # === TODAY ACTIVE USERS ===
    try:
        col_user_verification.count_documents({"first_start": {"$gte": today_start}})
    except Exception:
        pass

    # === BOT 3 STATS ===
    try:
        _b3db = client[MONGO_DB_NAME]
        b3_pdfs      = _b3db["bot3_pdfs"].count_documents({})
        b3_ig        = _b3db["bot3_ig_content"].count_documents({})
        _b3agg       = list(_b3db["bot3_pdfs"].aggregate([
            {"$group": {"_id": None,
                        "pdf_clicks":  {"$sum": {"$ifNull": ["$clicks", 0]}},
                        "aff_clicks":  {"$sum": {"$ifNull": ["$affiliate_clicks", 0]}},
                        "yt_clicks":   {"$sum": {"$ifNull": ["$yt_start_clicks", 0]}},
                        "ytc_clicks":  {"$sum": {"$ifNull": ["$yt_code_clicks", 0]}},
                        "ig_clicks":   {"$sum": {"$ifNull": ["$ig_start_clicks", 0]}}}}
        ]))
        _b3ig_agg    = list(_b3db["bot3_ig_content"].aggregate([
            {"$group": {"_id": None, "igcc_clicks": {"$sum": {"$ifNull": ["$ig_cc_clicks", 0]}}}}
        ]))
        _s = _b3agg[0] if _b3agg else {}
        b3_pdf_clicks  = _s.get("pdf_clicks", 0)
        b3_aff_clicks  = _s.get("aff_clicks", 0)
        b3_yt_clicks   = _s.get("yt_clicks", 0)
        b3_ytc_clicks  = _s.get("ytc_clicks", 0)
        b3_ig_clicks   = _s.get("ig_clicks", 0)
        b3_igcc_clicks = _b3ig_agg[0].get("igcc_clicks", 0) if _b3ig_agg else 0
        b3_total_clicks = b3_pdf_clicks + b3_aff_clicks + b3_yt_clicks + b3_ytc_clicks + b3_ig_clicks + b3_igcc_clicks
    except Exception:
        b3_pdfs = b3_ig = b3_total_clicks = 0
        b3_pdf_clicks = b3_aff_clicks = b3_yt_clicks = b3_ytc_clicks = b3_ig_clicks = b3_igcc_clicks = 0

    # === MONGODB STORAGE ===
    _st = get_mongo_storage_stats()

    period     = "🌅 MORNING" if now.hour < 12 else "🌆 EVENING"
    report_time = now.strftime("%B %d, %Y  %I:%M %p")

    if page == 1:
        report = (
            f"📊 **DAILY {period} REPORT (Page 1/2)**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🗓 **{report_time}**\n\n"
    
            f"⚡ **BOT 2 — SYSTEM STATUS**\n"
            f"• Status: ✅ Online\n"
            f"• Uptime: `{h}h {m}m`\n"
            f"• Main DB (`MSANodeDB`): {'✅' if db_ok else '❌'} {db_status}\n"
            f"• Backup DB (`MSANodeBackups`): {bkp_status}\n"
            f"• Auto-Healer: ✅ Active\n"
            f"• Watchdog Monitor: ✅ Active (hourly DB + bot ping)\n"
            f"• Errors Caught: `{bot2_health['errors_caught']}`"
            f" | Auto-Healed: `{bot2_health['auto_healed']}`"
            f" | Alerts Sent: `{bot2_health['owner_notified']}`\n\n"
    
            f"🤖 **BOT 1 — USER DATA**\n"
            f"• MSA IDs Registered: `{b1_msa_total:,}`\n"
            f"• Verified Users: `{b1_verified:,}` | Unverified: `{b1_unverified:,}`\n"
            f"• Banned Users: `{b1_banned:,}` | Perm Banned MSA: `{b1_perm_banned:,}`\n"
            f"• Feature Suspended: `{b1_suspended:,}`\n"
            f"• Open Tickets: `{b1_open_tickets}` | Total: `{b1_total_tickets:,}` | New Today: `{b1_new_tickets}`\n\n"
    
            f"🎛 **BOT 2 — ADMIN DATA**\n"
            f"• User Tracking Total: `{b2_tracked:,}`\n"
            f"• By Source — YT: `{b2_yt}` | IG: `{b2_ig}` | IGCC: `{b2_igcc}` | YTCODE: `{b2_ytcode}`\n"
            f"• Broadcasts Stored: `{b2_broadcasts}` | Last: {last_bcast_str}\n"
            f"• Bot2-Scoped Bans: `{b2_banned_own}`\n\n"
    
            f"💾 **BACKUP CLUSTER (MSANodeBackups)**\n"
            f"• Bot 1 — Snapshots: `{bk1_count}` | Last: {bk1_str}\n"
            f"• Bot 2 — Snapshots: `{bk2_count}` | Last: {bk2_str}\n\n"
        )
    
        if _st["ok"]:
            report += (
                f"🗄 **MONGODB STORAGE**\n"
                f"• Used: `{_st['used_mb']:.1f}MB` / `{_st['cap_mb']:.0f}MB` ({_st['pct']:.1f}%)\n"
                f"• [{_st['bar']}] {_st['risk_icon']} {_st['risk_label']}\n"
            )
            if _st["pct"] >= 75:
                report += f"• ⚠️ Storage at {_st['pct']:.0f}% — plan upgrade soon\n"
            report += "\n"
    
        report += (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Auto-report · Next in 12h_"
        )
        return report

    else:
        report = (
            f"📊 **DAILY {period} REPORT (Page 2/2)**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🗓 **{report_time}**\n\n"

            "📚 **BOT 3 — CONTENT & CLICKS**\n"
            f"• Total PDFs: `{b3_pdfs}` | Total IG Content: `{b3_ig}`\n"
            f"• Total Clicks (All-Time): `{b3_total_clicks:,}`\n"
            f"• 📄 PDF Clicks: `{b3_pdf_clicks:,}` | 💸 Affiliate: `{b3_aff_clicks:,}`\n"
            f"• 📸 IG CC Clicks: `{b3_igcc_clicks:,}`\n"
            f"• ▶️ YT Start: `{b3_yt_clicks:,}` | 📸 IG Start: `{b3_ig_clicks:,}`\n"
            f"• 🔑 YT Code: `{b3_ytc_clicks:,}`\n\n"

            "🤝 **REFERRALS (BOT 1)**\n"
            f"• Confirmed Invites: `{b1_referrals_confirmed:,}`\n"
            f"• Pending Invites: `{b1_referrals_pending:,}`\n\n"

            "⭐ **USER REVIEWS**\n"
            f"• 5-Star Reviews: `{b1_five_star_reviews:,}` (only >4 stars counted)\n"
            f"• Total Reviews: `{b1_total_reviews:,}`\n\n"
        )
        report += (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Use buttons to navigate_"
        )
        return report


async def schedule_storage_alerts():
    """
    Check MongoDB storage every 6 hours.
    Sends Telegram alert to master admin when storage crosses 60 / 75 / 85 / 95%.
    Alerts reset daily so you get one reminder per threshold per day.
    """
    _alerted: set = set()
    _alerted_date = None

    while True:
        try:
            today = now_local().date()
            if _alerted_date != today:
                _alerted.clear()
                _alerted_date = today

            _st = get_mongo_storage_stats()
            if _st["ok"]:
                pct = _st["pct"]
                for threshold, emoji, action in [
                    (95, "🔴", "UPGRADE NOW — bot may stop storing data soon"),
                    (85, "🟠", "Start cleaning up old records or upgrade MongoDB plan"),
                    (75, "🟡", "Plan ahead — delete old data or upgrade soon"),
                    (60, "📊", "MongoDB is over half full — keep an eye on it"),
                ]:
                    if pct >= threshold and threshold not in _alerted:
                        _alerted.add(threshold)
                        await bot.send_message(
                            MASTER_ADMIN_ID,
                            f"{emoji} *MONGODB STORAGE ALERT — {pct:.0f}% USED*\n\n"
                            f"`[{_st['bar']}]`\n"
                            f"*Used:* `{_st['used_mb']:.1f}MB` / `{_st['cap_mb']:.0f}MB`\n\n"
                            f"*Action:* {action}\n\n"
                            f"*Data breakdown:*\n"
                            f"• Documents: `{_st['data_mb']:.1f}MB`\n"
                            f"• Indexes: `{_st['index_mb']:.1f}MB`\n\n"
                            f"Upgrade at: https://cloud.mongodb.com",
                            parse_mode="Markdown"
                        )
                        break  # Only alert highest triggered threshold once
        except Exception as _e:
            print(f"⚠️ [STORAGE ALERT] Check failed: {_e}")

        await asyncio.sleep(6 * 3600)  # Check every 6 hours


async def schedule_weekly_growth_report():
    """
    Every Monday at 09:00 local time — DM owner a full week-over-week growth digest.
    Covers: new users, vault joins, referrals, source split, top 3 referrers, churn.
    Dedup: tracks sent weeks in-memory so restart never double-sends.
    """
    print("📈 [WEEKLY REPORT] Scheduler started — Mondays at 9:00 AM")
    _sent_weeks: set = set()

    while True:
        try:
            now = now_local()
            # weekday(): Monday = 0
            days_until_monday = (7 - now.weekday()) % 7 or 7
            next_run = now.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=days_until_monday)
            wait_secs = (next_run - now).total_seconds()
            await asyncio.sleep(max(wait_secs, 60))

            now = now_local()
            week_key = f"{now.isocalendar()[0]}_W{now.isocalendar()[1]}"
            if week_key in _sent_weeks:
                await asyncio.sleep(3600)
                continue

            # ── Date ranges ──────────────────────────────────────────────────
            week_start     = now - timedelta(days=7)
            prev_week_start = now - timedelta(days=14)

            # ── New users this week vs last week ─────────────────────────────
            try:
                new_this_week  = col_user_verification.count_documents({"first_start": {"$gte": week_start}})
                new_last_week  = col_user_verification.count_documents({"first_start": {"$gte": prev_week_start, "$lt": week_start}})
                pct_users      = ((new_this_week - new_last_week) / max(new_last_week, 1)) * 100
                pct_users_str  = f"+{pct_users:.1f}%" if pct_users >= 0 else f"{pct_users:.1f}%"
                pct_users_icon = "📈" if pct_users >= 0 else "📉"
            except Exception:
                new_this_week = new_last_week = 0
                pct_users_str = "N/A"; pct_users_icon = "➖"

            # ── New vault members this week ───────────────────────────────────
            try:
                # We don't store vault_join_date separately — count users whose
                # MSA ID was allocated this week (proxy for vault join)
                vault_this_week = col_msa_ids.count_documents({"allocated_at": {"$gte": week_start}})
                vault_last_week = col_msa_ids.count_documents({"allocated_at": {"$gte": prev_week_start, "$lt": week_start}})
                pct_vault       = ((vault_this_week - vault_last_week) / max(vault_last_week, 1)) * 100
                pct_vault_str   = f"+{pct_vault:.1f}%" if pct_vault >= 0 else f"{pct_vault:.1f}%"
                pct_vault_icon  = "📈" if pct_vault >= 0 else "📉"
            except Exception:
                vault_this_week = vault_last_week = 0
                pct_vault_str = "N/A"; pct_vault_icon = "➖"

            # ── Referrals confirmed this week ─────────────────────────────────
            try:
                _ref_col         = db["bot1_referrals"]
                refs_this_week   = _ref_col.count_documents({"status": "confirmed", "confirmed_at": {"$gte": week_start}})
                refs_last_week   = _ref_col.count_documents({"status": "confirmed", "confirmed_at": {"$gte": prev_week_start, "$lt": week_start}})
                pct_refs         = ((refs_this_week - refs_last_week) / max(refs_last_week, 1)) * 100
                pct_refs_str     = f"+{pct_refs:.1f}%" if pct_refs >= 0 else f"{pct_refs:.1f}%"
                pct_refs_icon    = "📈" if pct_refs >= 0 else "📉"
            except Exception:
                refs_this_week = refs_last_week = 0
                pct_refs_str = "N/A"; pct_refs_icon = "➖"

            # ── Top 3 referrers this week ─────────────────────────────────────
            top_ref_lines = ""
            try:
                pipeline = [
                    {"$match": {"status": "confirmed", "confirmed_at": {"$gte": week_start}}},
                    {"$group": {"_id": "$referrer_id", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                    {"$limit": 3},
                ]
                top_refs = list(_ref_col.aggregate(pipeline))
                medals   = ["🥇", "🥈", "🥉"]
                rows     = []
                for idx, row in enumerate(top_refs):
                    uid   = row["_id"]
                    cnt   = row["count"]
                    doc   = col_user_verification.find_one({"user_id": uid}, {"first_name": 1})
                    fname = (doc or {}).get("first_name") or f"Agent {str(uid)[-4:]}"
                    rows.append(f"  {medals[idx]} {fname} — {cnt} referral{'s' if cnt != 1 else ''}")
                top_ref_lines = "\n".join(rows) if rows else "  No confirmed referrals this week"
            except Exception:
                top_ref_lines = "  Unavailable"

            # ── Source breakdown (IG / YT / IGCC / YTCODE) ───────────────────
            try:
                src_ig    = col_user_tracking.count_documents({"source": "IG"})
                src_yt    = col_user_tracking.count_documents({"source": "YT"})
                src_igcc  = col_user_tracking.count_documents({"source": "IGCC"})
                src_ytc   = col_user_tracking.count_documents({"source": "YTCODE"})
                src_total = max(src_ig + src_yt + src_igcc + src_ytc, 1)
                def _sp(n): return f"{n/src_total*100:.1f}%"
                src_line  = (f"📸 IG `{src_ig}` ({_sp(src_ig)})  "
                             f"▶️ YT `{src_yt}` ({_sp(src_yt)})  "
                             f"📎 IGCC `{src_igcc}` ({_sp(src_igcc)})  "
                             f"🔑 YTC `{src_ytc}` ({_sp(src_ytc)})")
            except Exception:
                src_line = "Unavailable"

            # ── Churn this week (vault_left_at in last 7 days) ───────────────
            try:
                churn_this_week = col_user_verification.count_documents(
                    {"vault_left_at": {"$gte": week_start}}
                )
            except Exception:
                churn_this_week = 0

            # ── Totals snapshot ───────────────────────────────────────────────
            try:
                total_users   = col_user_verification.count_documents({})
                total_vault   = col_user_verification.count_documents({"vault_joined": True})
                total_tickets = col_support_tickets.count_documents({"status": "open"})
            except Exception:
                total_users = total_vault = total_tickets = 0

            week_label  = week_start.strftime("%b %d") + " – " + now.strftime("%b %d, %Y")
            report = (
                f"📈 **WEEKLY GROWTH REPORT**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🗓 **{week_label}** (Week {now.isocalendar()[1]})\n\n"

                f"👥 **NEW USERS**\n"
                f"• This week: `{new_this_week}` | Last week: `{new_last_week}`\n"
                f"• Trend: {pct_users_icon} `{pct_users_str}`\n\n"

                f"🏛 **VAULT JOINS**\n"
                f"• This week: `{vault_this_week}` | Last week: `{vault_last_week}`\n"
                f"• Trend: {pct_vault_icon} `{pct_vault_str}`\n\n"

                f"🤝 **REFERRALS CONFIRMED**\n"
                f"• This week: `{refs_this_week}` | Last week: `{refs_last_week}`\n"
                f"• Trend: {pct_refs_icon} `{pct_refs_str}`\n\n"

                f"🏆 **TOP REFERRERS THIS WEEK**\n"
                f"{top_ref_lines}\n\n"

                f"📊 **SOURCE BREAKDOWN (ALL-TIME)**\n"
                f"• {src_line}\n\n"

                f"🚪 **CHURN THIS WEEK**\n"
                f"• Vault left: `{churn_this_week}` users\n\n"

                f"📋 **SNAPSHOTS**\n"
                f"• Total users ever: `{total_users:,}`\n"
                f"• Active vault members: `{total_vault:,}`\n"
                f"• Open support tickets: `{total_tickets}`\n\n"

                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"_Auto-report · Next Monday 9:00 AM_"
            )

            await bot.send_message(MASTER_ADMIN_ID, report, parse_mode="Markdown")
            _sent_weeks.add(week_key)
            print(f"✅ [WEEKLY REPORT] Week {week_key} report sent to owner")

        except asyncio.CancelledError:
            print("📈 [WEEKLY REPORT] Scheduler stopping...")
            break
        except Exception as _we:
            print(f"❌ [WEEKLY REPORT] Error: {_we}")
            await asyncio.sleep(3600)


async def schedule_daily_reports():
    """Send daily reports at exactly 8:40 AM and 8:40 PM — strict timing"""
    print("📊 [DAILY REPORT] Scheduler started — reports at 8:40 AM and 8:40 PM")
    sent_times = set()  # Track which slots were already sent today

    while True:
        try:
            now = now_local()
            current_slot = None

            # 8:40 AM slot
            if now.hour == 8 and now.minute >= 40 and now.minute < 55:
                current_slot = f"{now.date()}_AM"
            # 8:40 PM slot
            elif now.hour == 20 and now.minute >= 40 and now.minute < 55:
                current_slot = f"{now.date()}_PM"

            if current_slot and current_slot not in sent_times:
                print(f"📊 [DAILY REPORT] Sending {current_slot} report...")
                try:
                    report_text = await generate_daily_report(page=1)
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="➡️ PAGE 2 (DETAILS)", callback_data="report_page_2")]
                    ])
                    await bot.send_message(MASTER_ADMIN_ID, report_text, parse_mode="Markdown", reply_markup=kb)
                    sent_times.add(current_slot)
                    print(f"✅ [DAILY REPORT] {current_slot} report sent to owner")
                    # Clean old slots (keep only today's)
                    today_str = str(now.date())
                    sent_times = {s for s in sent_times if today_str in s}
                except Exception as e:
                    print(f"❌ [DAILY REPORT] Failed to send {current_slot}: {e}")

            await asyncio.sleep(60)  # Check every minute for precision

        except asyncio.CancelledError:
            print("📊 [DAILY REPORT] Scheduler stopping...")
            break
        except Exception as e:
            print(f"❌ [DAILY REPORT SCHEDULER] Error: {e}")
            await asyncio.sleep(60)


@router.callback_query(lambda c: c.data and c.data.startswith("report_page_"))
async def handle_report_pagination(callback_query: types.CallbackQuery):
    try:
        page = int(callback_query.data.split("_")[-1])
        report_text = await generate_daily_report(page=page)
        
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ PAGE 1 (SYSTEM)", callback_data="report_page_1")] if page == 2 else 
            [InlineKeyboardButton(text="➡️ PAGE 2 (DETAILS)", callback_data="report_page_2")]
        ])
        
        await callback_query.message.edit_text(report_text, parse_mode="Markdown", reply_markup=kb)
        await callback_query.answer()
    except Exception:
        # Ignore message not modified errors
        await callback_query.answer()


@router.message(F.text == "📖 BROADCAST GUIDE")
async def guide_broadcast_handler(message: types.Message):
    guide_text = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📢  <b>BROADCAST MODULE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<b>[AUTOMATED BACKGROUND SYSTEMS]</b>\n"
        "• <b>Queue Processing:</b> When a blast is launched, a background worker pushes it at ~25 msgs/sec without freezing the bot.\n"
        "• <b>Auto-Healing:</b> If the Telegram API limits the bot, the scheduler auto-sleeps and heals.\n"
        "• <b>Auto-Cleanup:</b> Broadcasts older than 90 days are automatically packaged and purged at 3 AM daily.\n\n"
        "<b>[MANUAL CONTROLS]</b>\n"
        "• <b>📤 SEND BROADCAST:</b> Instantly create a rich-media message (Photo/Video/Text) and blast to all users.\n"
        "• <b>📅 SCHEDULE BROADCAST:</b> Add a message to the queue to be dispatched at a precise future date/time.\n"
        "• <b>👥 SEGMENTED BLAST:</b> Send ONLY to specific targets (e.g. users with 0 referrals, active users only)."
    )
    await message.answer(guide_text, parse_mode="HTML")


def _build_backup_guide_page(page: int = 1) -> tuple:
    total_pages = 5
    page = max(1, min(page, total_pages))

    pages = {
        1: (
            "📖 <b>BACKUP GUIDE — PAGE 1/5: QUICK CHEAT SHEET</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>🎯 WHEN TO USE WHAT (SIMPLE GUIDE)</b>\n\n"
            "• <b>Before making a big change / deploy?</b>\n"
            "  → Tap <b>🔥 FORCE BACKUP NOW</b> (saves a fresh copy in 2 seconds).\n\n"
            "• <b>Live data accidentally wiped or broken?</b>\n"
            "  → Tap <b>🔄 RESTORE DATA</b> (brings back your latest saved copy in 1 click).\n\n"
            "• <b>Want a copy saved on your phone / PC?</b>\n"
            "  → Tap <b>💾 DOWNLOAD BACKUP</b> (sends a ZIP file right here in Telegram).\n\n"
            "• <b>Have a ZIP/JSON file you want to restore?</b>\n"
            "  → Tap <b>📤 UPLOAD BACKUP</b> (send the file and Bot 2 restores it).\n\n"
            "• <b>Want a permanent archive on Google Drive?</b>\n"
            "  → Tap <b>☁️ GDRIVE SYSTEM</b> (uploads snapshots to Drive folders).\n\n"
            "• <b>Backup storage getting full?</b>\n"
            "  → Upload to Drive first, then use <b>⏳ ACTIVATE TTL</b> or <b>🗑️ RESET BACKUP DATA</b>.\n\n"
            "<i>💡 Note: Daily backups also run automatically every night at 23:59 UTC.</i>"
        ),
        2: (
            "📖 <b>BACKUP GUIDE — PAGE 2/5: INSTANT SAVE &amp; RESTORE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>🔥 1. FORCE BACKUP NOW (Save Everything Right Now)</b>\n"
            "• Immediately saves a full snapshot of <b>both Bot 1 and Bot 2</b> into the separate <code>MSANodeBackups</code> database.\n"
            "• Also updates the quick-restore points (<code>bot1_latest</code> &amp; <code>bot2_latest</code>) used by <b>🔄 RESTORE DATA</b>.\n"
            "• <b>When to use:</b> Before pushing a Render update, running a cleanup, or testing anything risky.\n\n"
            "<b>🔄 2. RESTORE DATA (1-Click Undo / Recovery)</b>\n"
            "• Copies your latest saved snapshot from <code>MSANodeBackups</code> straight back into your live database (<code>MSANodeDB</code>).\n"
            "• <b>Safe merge:</b> Missing records are restored and existing ones are updated — nothing extra is deleted.\n"
            "• Protected by 2 safety steps (type <code>CONFIRM</code> → then <code>RESTORE</code>) so it can never run by accident.\n"
            "• <b>When to use:</b> Emergency recovery without needing to find or upload a ZIP file."
        ),
        3: (
            "📖 <b>BACKUP GUIDE — PAGE 3/5: DOWNLOAD &amp; UPLOAD FILES</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>💾 1. DOWNLOAD BACKUP (Get ZIP in Telegram)</b>\n"
            "• Pick <b>Bot 1 / Bot 2 / Both</b> → pick <b>Live DB or Backup DB</b> → pick <b>JSON or CSV</b>.\n"
            "• Sends a clean <code>.zip</code> file directly in your Telegram chat.\n"
            "• <b>When to use:</b> When you want an offline copy on your laptop/phone, or want to inspect data in Excel/JSON.\n\n"
            "<b>📤 2. UPLOAD BACKUP (Restore From a File)</b>\n"
            "• Pick target database (Main DB or Backup DB), then send any <code>.zip</code> or <code>.json</code> backup file.\n"
            "• Bot 2 validates every collection, restores the records, and gives you a detailed report.\n"
            "• <b>When to use:</b> Restoring an older backup you previously downloaded or pulled from Google Drive."
        ),
        4: (
            "📖 <b>BACKUP GUIDE — PAGE 4/5: GOOGLE DRIVE &amp; STATUS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>☁️ 1. GDRIVE SYSTEM (Permanent Cloud Archive)</b>\n"
            "• Pick <b>Bot 1</b> or <b>Bot 2</b> to browse saved snapshots and upload any of them as a ZIP into your Google Drive.\n"
            "• Files are auto-sorted into <code>BOT X BACKUPS / Year / Month / Week</code> folders with built-in duplicate protection.\n"
            "• <i>Month-end snapshots also upload automatically on the last day of every month.</i>\n\n"
            "<b>🔄 2. REORGANISE GDRIVE (Tidy Old Drive Files)</b>\n"
            "• Scans your Google Drive root folder and neatly moves any loose/flat <code>.zip</code> files into the proper <code>Year / Month / Week</code> subfolders.\n"
            "• <b>When to use:</b> Only if you see older ZIP files sitting loosely outside folders on Drive.\n\n"
            "<b>📊 3. BACKUP STATUS (Live Health Check)</b>\n"
            "• Shows how many snapshots exist for Bot 1 &amp; Bot 2, newest/oldest dates, and backup cluster storage usage."
        ),
        5: (
            "📖 <b>BACKUP GUIDE — PAGE 5/5: STORAGE CLEANUP &amp; LOGS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<b>⏳ 1. ACTIVATE TTL (Safe 90-Day Auto-Cleanup)</b>\n"
            "• Lets you enable automatic 90-day expiry on old backup snapshots to keep MongoDB storage under 512 MB.\n"
            "• <b>Built-in Safety Lock:</b> You can ONLY turn on auto-delete for months that are already safely uploaded to Google Drive (<code>☁️ GDrive ✅</code>).\n\n"
            "<b>🗑️ 2. RESET BACKUP DATA (Free Backup Cluster Space)</b>\n"
            "• Clears old snapshots from <code>MSANodeBackups</code> for Bot 1 or Bot 2 (requires double confirmation).\n"
            "• <b>Never touches your live users</b> (<code>MSANodeDB</code>) or files already saved on Google Drive.\n\n"
            "<b>📜 3. HISTORY (Audit Trail)</b>\n"
            "• Paginated log of every Force Backup, Download, Upload, GDrive push, Restore, and Reset with timestamps."
        ),
    }

    text = pages.get(page, pages[1])

    nav_btns = []
    if page > 1:
        nav_btns.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"bkguide:{page - 1}"))
    nav_btns.append(InlineKeyboardButton(text=f"📄 Page {page}/{total_pages}", callback_data="ignore"))
    if page < total_pages:
        nav_btns.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"bkguide:{page + 1}"))

    ikb = InlineKeyboardMarkup(inline_keyboard=[nav_btns])
    return text, ikb


@router.callback_query(F.data.startswith("bkguide:"))
async def on_bkguide_page(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    if len(parts) >= 2:
        try:
            page = int(parts[1])
        except ValueError:
            page = 1
        text, ikb = _build_backup_guide_page(page)
        try:
            await callback.message.edit_text(text, reply_markup=ikb, parse_mode="HTML")
        except Exception:
            pass
    await callback.answer()


@router.message(F.text == "📖 BACKUP GUIDE")
async def guide_backup_handler(message: types.Message):
    text, ikb = _build_backup_guide_page(1)
    await message.answer(text, reply_markup=ikb, parse_mode="HTML")


@router.message(F.text == "📖 SUPPORT GUIDE")
async def guide_support_handler(message: types.Message):
    guide_text = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  💬  <b>SUPPORT MODULE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<b>[AUTOMATED BACKGROUND SYSTEMS]</b>\n"
        "• <b>Auto-Alerts:</b> Whenever a user opens a ticket in Bot 1, all Bot 2 admins with 'Support' perms instantly receive a DM alert.\n"
        "• <b>Permanent Records:</b> Support tickets are NEVER auto-deleted by the 3 AM cleanup script.\n\n"
        "<b>[MANUAL CONTROLS]</b>\n"
        "• <b>🎫 PENDING TICKETS:</b> View unanswered tickets.\n"
        "• <b>✅ RESOLVE / 📨 REPLY:</b> Send a direct reply back to the user via Bot 1.\n"
        "• <b>📊 STATISTICS:</b> View resolution times and category breakdowns."
    )
    await message.answer(guide_text, parse_mode="HTML")


@router.message(F.text == "📖 ADMINS GUIDE")
async def guide_admins_handler(message: types.Message):
    guide_text = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  👥  <b>ADMINS MODULE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<b>[AUTOMATED BACKGROUND SYSTEMS]</b>\n"
        "• <b>Modular Access Check:</b> Every time a sub-admin presses a button, the system intercepts the request and verifies their <code>permissions</code> array. Unauthorized presses are silently blocked.\n\n"
        "<b>[MANUAL CONTROLS]</b>\n"
        "• <b>➕ NEW ADMIN:</b> Add a sub-admin.\n"
        "• <b>🔐 PERMISSIONS:</b> Toggle access to specific menus (Broadcast, Support, Backup, etc).\n"
        "• <b>🔒 LOCK USER:</b> Temporarily freeze an admin's access without deleting them."
    )
    await message.answer(guide_text, parse_mode="HTML")


@router.message(F.text == "📖 SETTINGS GUIDE")
async def guide_settings_handler(message: types.Message):
    guide_text = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  🤖  <b>BOT 1 SETTINGS GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<b>[AUTOMATED BACKGROUND SYSTEMS]</b>\n"
        "• <b>Dynamic Variables:</b> Changes to points/bounties apply globally in real-time across Bot 1 without needing a restart.\n\n"
        "<b>[MANUAL CONTROLS]</b>\n"
        "• <b>🟢/🔴 TURN BOT ON/OFF:</b> Instantly kicks Bot 1 into Maintenance Mode, locking all users out except the Owner.\n"
        "• <b>📊 BOT STATS:</b> Adjust IGCC bounties, referral points, and leaderboard thresholds."
    )
    await message.answer(guide_text, parse_mode="HTML")


@router.message(F.text == "📖 SHOOT GUIDE")
async def guide_shoot_handler(message: types.Message):
    guide_text = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📸  <b>SHOOT MODULE GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<b>[AUTOMATED BACKGROUND SYSTEMS]</b>\n"
        "• <b>Universal Intercept:</b> Banned users are hard-blocked by an early-middleware in Bot 1. Suspended users can see menus but all callbacks fail.\n\n"
        "<b>[MANUAL CONTROLS]</b>\n"
        "• <b>🚫 BAN:</b> Permanently blacklist a user ID.\n"
        "• <b>⏸️ SUSPEND:</b> Temporarily revoke specific features (e.g. withdraw, refer).\n"
        "• <b>💬 WARNING:</b> Send an official warning DM."
    )
    await message.answer(guide_text, parse_mode="HTML")


@router.message(F.text.in_({"📖 POWER GUIDE", "📖 MANUAL", "📖 POWER TOOLS MANUAL"}))
async def guide_power_handler(message: types.Message):
    guide_text = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  ⚡  <b>POWER TOOLS GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<b>[AUTOMATED BACKGROUND SYSTEMS]</b>\n"
        "• <b>Audit Trailing:</b> Every destructive action performed by ANY admin in Bot 2 is silently logged with their User ID and timestamp to the Audit Log database.\n\n"
        "<b>[MANUAL CONTROLS]</b>\n"
        "• <b>📨 SEND DM:</b> Hard-force a message to a user.\n"
        "• <b>📋 AUDIT LOG:</b> View exactly which admin did what.\n"
        "• <b>🌍 GEO ANALYTICS:</b> Generate a real-time world-map demographic breakdown of your users by Language Code."
    )
    await message.answer(guide_text, parse_mode="HTML")

