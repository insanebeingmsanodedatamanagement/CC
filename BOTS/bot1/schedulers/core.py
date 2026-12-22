"""Bot 1 module: `bot1.schedulers.core`."""
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
import asyncio
from datetime import datetime
import os
import time
from datetime import timedelta

from bot1.config import OWNER_ID, REPORT_HOUR_AM, REPORT_HOUR_PM, REPORT_MIN_AM, REPORT_MIN_PM, REPORT_TIMEZONE, TZ, _ban_cache, _freeze_tracker, bot, health_stats, logger, now_local, safe_format_date, user_last_command
from bot1.database import client, col_banned_users, col_bot1_backups, col_ig_content, col_msa_credits, col_msa_ids, col_pdfs, col_referrals, col_reviews, col_support_tickets, col_user_verification, db
from bot1.services.health import auto_heal, notify_owner, save_bot_state

async def health_monitor():
    """Background task: ping DB + bot every hour, alert owner on failure."""
    while True:
        try:
            await asyncio.sleep(3600)  # Every hour

            # ── Evict stale in-memory rate-limit & ban caches (prevents unbounded RAM growth) ──
            try:
                _now_ts = time.time()
                for _uid in [k for k, v in list(_ban_cache.items()) if (_now_ts - v[0]) > 300]:
                    _ban_cache.pop(_uid, None)
                for _uid in [k for k, v in list(user_last_command.items()) if (_now_ts - v) > 3600]:
                    user_last_command.pop(_uid, None)
                for _uid in [k for k, v in list(_freeze_tracker.items()) if (_now_ts - v.get("last_tap", 0)) > 7200 and v.get("warnings", 0) == 0]:
                    _freeze_tracker.pop(_uid, None)
            except Exception:
                pass

            # ── DB ping ──────────────────────────────────────────────
            try:
                client.admin.command('ping')
                logger.info("✅ Hourly health check: Database OK")
            except Exception as e:
                logger.error(f"❌ Hourly health check: DB FAILED — {e}")
                healed = await auto_heal("DB Health Check", e)
                await notify_owner("Database Health Check", str(e), "ERROR" if healed else "CRITICAL", healed)

            # ── Bot API ping ──────────────────────────────────────────
            try:
                me = await bot.get_me()
                logger.info(f"✅ Hourly health check: Bot OK (@{me.username})")
            except Exception as e:
                logger.error(f"❌ Hourly health check: Bot API FAILED — {e}")
                healed = await auto_heal("Bot API Check", e)
                await notify_owner("Bot API Connection", str(e), "CRITICAL", healed)

        except Exception as e:
            logger.error(f"❌ Health monitor loop error: {e}")


TICKET_EXPIRE_DAYS = int(os.getenv("TICKET_EXPIRE_DAYS", 365))  # Days after resolution to auto-archive (status change only, never deleted)


async def auto_expire_tickets():
    """Background task: archive old resolved tickets every 24 hours."""
    while True:
        try:
            await asyncio.sleep(86400)  # 24 hours

            expire_date = now_local() - timedelta(days=TICKET_EXPIRE_DAYS)
            old_tickets = list(col_support_tickets.find({
                "status": "resolved",
                "resolved_at": {"$lt": expire_date}
            }))

            archived_count = 0
            for ticket in old_tickets:
                col_support_tickets.update_one(
                    {"_id": ticket["_id"]},
                    {"$set": {"status": "archived", "archived_at": now_local()}}
                )
                archived_count += 1

            if archived_count > 0:
                logger.info(f"🗑️ Auto-archived {archived_count} resolved tickets (>{TICKET_EXPIRE_DAYS} days old)")
            else:
                logger.info("✅ Ticket cleanup: nothing to archive")

        except Exception as e:
            logger.error(f"❌ Auto-expire tickets error: {e}")


async def _build_daily_report(period: str) -> str:
    """Build a comprehensive report string for owner."""
    now_tz = datetime.now(TZ)
    uptime = now_tz - health_stats["bot_start_time"]
    days = int(uptime.total_seconds() // 86400)
    hours = int((uptime.total_seconds() % 86400) // 3600)
    minutes = int((uptime.total_seconds() % 3600) // 60)

    # ── DB Stats (run in executor to avoid blocking) ─────────────
    loop = asyncio.get_running_loop()

    def _get_stats(*args):
        total_users = col_user_verification.count_documents({})
        verified_users = col_user_verification.count_documents({"verified": True})
        total_msa_ids = col_msa_ids.count_documents({})
        open_tickets = col_support_tickets.count_documents({"status": "open"})
        resolved_tickets = col_support_tickets.count_documents({"status": "resolved"})
        archived_tickets = col_support_tickets.count_documents({"status": "archived"})
        banned_users = col_banned_users.count_documents({})
        total_pdfs = col_pdfs.count_documents({})
        total_ig_content = col_ig_content.count_documents({})

        # New users today
        today_start = now_local().replace(hour=0, minute=0, second=0, microsecond=0)  # naive local, like stored dates
        new_today = col_user_verification.count_documents({
            "first_start": {"$gte": today_start}
        })

        # Clicks today
        total_clicks_today = (
            col_pdfs.aggregate([
                {"$group": {"_id": None, "total": {"$sum": "$clicks"}}}
            ])
        )
        clicks_sum = 0
        for c in total_clicks_today:
            clicks_sum = c.get("total", 0)

        # DB ping + storage size
        try:
            client.admin.command('ping')
            db_status_str = "✅ ONLINE"
        except Exception:
            db_status_str = "❌ OFFLINE"

        # Atlas M0 storage monitoring (512 MB free tier cap)
        try:
            db_stats    = db.command("dbStats", scale=1024 * 1024)  # values in MB
            db_size_mb  = round(db_stats.get("dataSize",    0), 2)
            _  = round(db_stats.get("storageSize", 0), 2)
            index_mb    = round(db_stats.get("indexSize",   0), 2)
            # Atlas M0: totalSize / fsTotalSize are 0. Use dataSize+indexSize (both real).
            used_mb     = round(db_size_mb + index_mb, 2)
            atlas_pct   = round(used_mb / 512 * 100, 1)
            db_size_str = (
                f"{db_size_mb} MB data / {index_mb} MB indexes = "
                f"{used_mb} MB used ({atlas_pct}% of 512 MB free tier)"
            )
            if atlas_pct >= 80:
                db_size_str = "⚠️ " + db_size_str + " — NEARING LIMIT"
        except Exception:
            db_size_str = "N/A"

        # 7-day churn: users who left vault in the last 7 days
        seven_days_ago = now_local() - timedelta(days=7)  # naive local, like stored dates
        left_7d = col_user_verification.count_documents({
            "vault_joined": False,
            "vault_left_at": {"$gte": seven_days_ago}
        })
        # 7-day new verified: joined vault in last 7 days (ever_verified set in that window)
        _ = col_user_verification.count_documents({
            "verified": True,
            "vault_left_at": {"$exists": False},  # currently active
        })
        # Vault conversion funnel: everyone who started the bot → joined the vault (ever)
        try:
            funnel_started = col_user_verification.count_documents({})
            funnel_joined  = col_user_verification.count_documents({"ever_verified": True})
        except Exception:
            funnel_started = 0
            funnel_joined  = 0

        # Credit economy stats
        try:
            credit_agg = list(col_msa_credits.aggregate([
                {"$group": {"_id": None, "total_circulating": {"$sum": "$balance"}, "users_with_credits": {"$sum": 1}}}
            ]))
            total_circulating = credit_agg[0].get("total_circulating", 0) if credit_agg else 0
            users_with_credits = credit_agg[0].get("users_with_credits", 0) if credit_agg else 0
        except Exception:
            total_circulating = 0
            users_with_credits = 0

        # Review stats
        try:
            review_agg = list(col_reviews.aggregate([
                {"$group": {"_id": None, "total_reviews": {"$sum": 1}, "avg_stars": {"$avg": "$stars"}}}
            ]))
            total_reviews = review_agg[0].get("total_reviews", 0) if review_agg else 0
            avg_stars = round(review_agg[0].get("avg_stars", 0.0), 1) if review_agg else 0.0
        except Exception:
            total_reviews = 0
            avg_stars = 0.0

        # Referral stats
        try:
            confirmed_refs = col_referrals.count_documents({"status": "confirmed"})
            holding_refs   = col_referrals.count_documents({"status": "holding"})
        except Exception:
            confirmed_refs = 0
            holding_refs = 0

        # Backup health
        try:
            last_bk = col_bot1_backups.find_one(sort=[("backup_date", -1)])
            last_backup_str = safe_format_date(last_bk.get("backup_date")) if last_bk else "None recorded"
        except Exception:
            last_backup_str = "Status OK"

        return {
            "total_users": total_users,
            "verified_users": verified_users,
            "total_msa_ids": total_msa_ids,
            "open_tickets": open_tickets,
            "resolved_tickets": resolved_tickets,
            "archived_tickets": archived_tickets,
            "banned_users": banned_users,
            "total_pdfs": total_pdfs,
            "total_ig_content": total_ig_content,
            "new_today": new_today,
            "clicks_sum": clicks_sum,
            "db_status": db_status_str,
            "db_size_str": db_size_str,
            "left_7d": left_7d,
            "funnel_started": funnel_started,
            "funnel_joined": funnel_joined,
            "total_circulating": total_circulating,
            "users_with_credits": users_with_credits,
            "total_reviews": total_reviews,
            "avg_stars": avg_stars,
            "confirmed_refs": confirmed_refs,
            "holding_refs": holding_refs,
            "last_backup_str": last_backup_str,
        }

    stats = await loop.run_in_executor(None, _get_stats)

    # ── Build success-rate ──────────────────────────────────────
    total_errors = health_stats["errors_caught"]
    healed = health_stats["auto_healed"]
    success_rate = (healed / total_errors * 100) if total_errors > 0 else 100.0

    report = (
        f"📊 **BOT 1 — {period} REPORT**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 **Time:** {now_tz.strftime('%I:%M %p')} {REPORT_TIMEZONE}\n"
        f"📅 **Date:** {now_tz.strftime('%B %d, %Y')}\n\n"
        f"━━ ⏱️ UPTIME ━━\n"
        f"• Running since: {health_stats['bot_start_time'].strftime('%b %d, %I:%M %p')}\n"
        f"• Total uptime: {days}d {hours}h {minutes}m\n\n"
        f"━━ 👥 USERS ━━\n"
        f"• Total registered: `{stats['total_users']}`\n"
        f"• Verified (vault): `{stats['verified_users']}`\n"
        f"• MSA+ IDs assigned: `{stats['total_msa_ids']}`\n"
        f"• New today: `{stats['new_today']}`\n"
        f"• Banned: `{stats['banned_users']}`\n"
        f"• Left vault (last 7d): `{stats['left_7d']}`\n\n"
        f"━━ 💳 REWARD & REFERRAL ECONOMY ━━\n"
        f"• Circulating Credits: `{stats['total_circulating']} pts` ({stats['users_with_credits']} holders)\n"
        f"• Confirmed Referrals: `{stats['confirmed_refs']}`\n"
        f"• Holding Referrals (48h): `{stats['holding_refs']}`\n\n"
        f"━━ ⭐ RATINGS & REVIEWS ━━\n"
        f"• Total Reviews: `{stats['total_reviews']}`\n"
        f"• Average Score: `⭐ {stats['avg_stars']}/5.0`\n\n"
        f"━━ 🎯 VAULT CONVERSION FUNNEL ━━\n"
        f"• Started the bot (all time): `{stats['funnel_started']}`\n"
        f"• Joined the vault (ever): `{stats['funnel_joined']}` "
        f"({'%.1f' % (stats['funnel_joined']/stats['funnel_started']*100 if stats['funnel_started'] else 0)}%)\n\n"
        f"━━ 📦 CONTENT ━━\n"
        f"• PDFs in DB: `{stats['total_pdfs']}`\n"
        f"• IG Content: `{stats['total_ig_content']}`\n"
        f"• Total content clicks: `{stats['clicks_sum']}`\n\n"
        f"━━ 🎫 SUPPORT TICKETS ━━\n"
        f"• Open: `{stats['open_tickets']}`\n"
        f"• Resolved: `{stats['resolved_tickets']}`\n"
        f"• Archived: `{stats['archived_tickets']}`\n\n"
        f"━━ 🏥 HEALTH & BACKUPS ━━\n"
        f"• Database: {stats['db_status']}\n"
        f"• Atlas Storage: `{stats['db_size_str']}`\n"
        f"• Last Bot 1 Backup: `{stats['last_backup_str']}`\n"
        f"• Errors caught: `{total_errors}`\n"
        f"• Auto-healed: `{healed}`\n"
        f"• Heal success rate: `{success_rate:.1f}%`\n"
        f"• DB reconnects: `{health_stats['db_reconnects']}`\n"
        f"• Owner alerts sent: `{health_stats['owner_notified']}`\n"
        f"• Reports sent: `{health_stats['reports_sent']}`\n"
        f"• Last error: {health_stats['last_error'].strftime('%I:%M %p') if health_stats['last_error'] else 'None'}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🤖 MSA NODE Bot 1 — Auto-Report"
    )
    return report


async def send_daily_report(period: str):
    """Send a report to owner. period = 'MORNING' or 'EVENING'."""
    try:
        report = await _build_daily_report(period)
        await bot.send_message(OWNER_ID, report, parse_mode=ParseMode.MARKDOWN)
        health_stats["reports_sent"] += 1
        logger.info(f"📊 {period} report sent to owner")
    except TelegramRetryAfter as e:
        logger.info(f"Daily report skipped — flood control ({e.retry_after}s). Will retry next scheduled run.")
    except Exception as e:
        logger.error(f"❌ Failed to send {period} report: {e}")


async def daily_report_scheduler():
    """Background task: fire reports at 8:40 AM and 8:40 PM (owner's timezone)."""
    logger.info(f"📅 Daily report scheduler started (timezone: {REPORT_TIMEZONE})")
    report_times = [
        (REPORT_HOUR_AM, REPORT_MIN_AM, "MORNING (8:40 AM)"),
        (REPORT_HOUR_PM, REPORT_MIN_PM, "EVENING (8:40 PM)"),
    ]

    while True:
        try:
            now = datetime.now(TZ)
            # Find next report time
            next_fire: datetime | None = None
            next_label: str | None = None
            for hour, minute, label in report_times:
                candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate <= now:
                    candidate += timedelta(days=1)
                if next_fire is None or candidate < next_fire:
                    next_fire = candidate
                    next_label = label

            wait_secs = (next_fire - datetime.now(TZ)).total_seconds() if next_fire is not None else 0.0
            logger.info(f"📅 Next report '{next_label}' in {int(wait_secs // 3600)}h {int((wait_secs % 3600) // 60)}m")

            await asyncio.sleep(max(wait_secs, 1))
            await send_daily_report(next_label if next_label is not None else "Daily")

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"❌ Daily report scheduler error: {e}")
            await asyncio.sleep(60)  # Back off 1 min on error


async def periodic_state_saver():
    """Save health_stats to DB every 5 minutes so restarts don't lose counts."""
    while True:
        try:
            await asyncio.sleep(300)  # Every 5 minutes
            save_bot_state("health_stats_cumulative", {
                "errors_caught": health_stats["errors_caught"],
                "auto_healed": health_stats["auto_healed"],
                "owner_notified": health_stats["owner_notified"],
                "db_reconnects": health_stats["db_reconnects"],
                "reports_sent": health_stats["reports_sent"],
                "last_saved": now_local().isoformat(),
            })
            logger.debug("💾 Health stats auto-saved to DB")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"❌ State saver error: {e}")
