"""Bot 3 module: `bot3.app`."""
from aiogram.webhook.aiohttp_server import SimpleRequestHandler
from aiogram.webhook.aiohttp_server import setup_application
from aiohttp import web
import asyncio
import os
import sys
import psutil

from bot3.config import ACTIVE_ENV_FILE, AUTO_RESUME_ON_STARTUP, BACKUP_MONGO_DB_NAME, BACKUP_MONGO_URI, DAILY_REPORT_TIME_1, DAILY_REPORT_TIME_2, HEALTH_CHECK_INTERVAL, MASTER_ADMIN_ID, MONGO_DB_NAME, MONGO_URI, STATE_BACKUP_ENABLED, STATE_BACKUP_INTERVAL_MINUTES, WEBHOOK_SECRET_TOKEN, _WEBHOOK_PATH, _WEBHOOK_URL, bot, dp, health_server_runner, logger, now_local
from bot3.database import _build_mongo_client, col_backups, col_ig_content, col_pdfs
from bot3.handlers import register_all_handlers
from bot3.middlewares.admin_gate import Bot3AdminGateMiddleware
from bot3.handlers.diagnosis_analytics import weekly_click_reset_scheduler, zero_click_content_scanner
from bot3.handlers.tutorials_economy_power import content_drop_scheduler, daily_report_task, health_monitoring_task, reward_pool_health_scheduler, state_persistence_task, store_item_cleanup_scheduler
from bot3.services.backup_engine import monthly_export_scheduler, weekly_backup_scheduler
from bot3.services.core_services import ensure_unique_msa_code_index, find_latest_backup_file, health_monitor, reindex_all_ig_cc, repair_missing_duplicate_msa_codes, state_persistence

async def health_check_endpoint(request):
    """Health check endpoint for uptime monitoring and hosting platforms"""
    try:
        uptime = now_local() - health_monitor.system_metrics["uptime_start"]
        memory_mb = psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
        
        return web.json_response({
            "status": "healthy",
            "bot": "Bot 3 Enterprise",
            "timestamp": now_local().isoformat(),
            "uptime_seconds": int(uptime.total_seconds()),
            "uptime_formatted": str(uptime),
            "memory_mb": round(memory_mb, 2),
            "total_requests": health_monitor.system_metrics["total_requests"],
            "total_errors": health_monitor.system_metrics["total_errors"],
            "is_healthy": health_monitor.is_healthy
        })
    except Exception as e:
        logger.error(f"Health check endpoint error: {e}")
        return web.json_response({
            "status": "error",
            "error": str(e)
        }, status=500)


async def start_health_server():
    """Start health check web server for Render/Railway + optional webhook"""
    global health_server_runner
    try:
        app = web.Application()
        app.router.add_get('/health', health_check_endpoint)
        app.router.add_get('/', health_check_endpoint)  # Root also works

        if _WEBHOOK_URL:
            # Register secret-validated Telegram webhook route onto the same aiohttp app
            SimpleRequestHandler(
                dispatcher=dp,
                bot=bot,
                secret_token=WEBHOOK_SECRET_TOKEN,
            ).register(app, path=_WEBHOOK_PATH)
            setup_application(app, dp, bot=bot)
            logger.info(f"✅ Webhook route registered: {_WEBHOOK_PATH} (secret-token auth enabled)")

        runner = web.AppRunner(app)
        await runner.setup()
        health_server_runner = runner  # Store for cleanup

        # Use PORT from environment (Render/Railway provide this)
        port = int(os.environ.get('PORT', 8080))
        site = web.TCPSite(runner, '0.0.0.0', port)
        await site.start()

        logger.info(f"✅ Web server started on port {port}")
        print(f"  ✅ Health endpoint: http://0.0.0.0:{port}/health")

    except Exception as e:
        logger.error(f"Failed to start health server: {e}")
        print(f"  ⚠️ Health server failed: {e}")


_BG_TASKS: list[asyncio.Task] = []


async def cleanup_on_shutdown():
    """Cancel background tasks, save state, notify owner, THEN close bot.session cleanly."""
    print("\n🔄 Shutting down gracefully...")

    for t in _BG_TASKS:
        if t and not t.done():
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
    _BG_TASKS.clear()

    try:
        if STATE_BACKUP_ENABLED:
            await state_persistence.save_state()
            print("✅ Final state saved")
    except Exception as e:
        logger.error(f"Error saving final state: {e}")

    # 🔴 Send shutdown notification BEFORE closing bot.session!
    try:
        if MASTER_ADMIN_ID and MASTER_ADMIN_ID != 0:
            uptime = now_local() - health_monitor.system_metrics["uptime_start"]
            h = int(uptime.total_seconds() // 3600)
            m = int((uptime.total_seconds() % 3600) // 60)
            await bot.send_message(
                MASTER_ADMIN_ID,
                f"🔴 <b>BOT 3 — OFFLINE</b>\n\n"
                f"<b>Status:</b> Shutting down\n"
                f"<b>Uptime:</b> {h}h {m}m\n"
                f"<b>Errors:</b> {health_monitor.error_count}\n"
                f"<b>Warnings:</b> {health_monitor.warning_count}\n\n"
                f"<b>Time:</b> {now_local().strftime('%B %d, %Y — %I:%M:%S %p')}\n\n"
                f"<i>Bot 3 has stopped. It will resume when restarted.</i>",
                parse_mode="HTML",
            )
    except Exception as e:
        logger.error(f"Failed to send shutdown notification: {e}")

    try:
        await bot.session.close()
        print("✅ Bot session closed")
    except Exception as e:
        logger.error(f"Error closing bot session: {e}")

    try:
        if health_server_runner:
            await health_server_runner.cleanup()
            print("✅ Health server closed")
    except Exception as e:
        logger.error(f"Error closing health server: {e}")

    print("👋 Shutdown complete!\n")


async def main():
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("🚀 BOT 3 ENTERPRISE EDITION STARTING...")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    admin_gate = Bot3AdminGateMiddleware()
    dp.message.middleware(admin_gate)
    dp.callback_query.middleware(admin_gate)
    register_all_handlers(dp)
    _BG_TASKS.clear()

    def _spawn(coro, name=None):
        t = asyncio.create_task(coro, name=name)
        _BG_TASKS.append(t)
        return t

    # Start health check server (for hosting platforms and UptimeRobot)
    _spawn(start_health_server(), name="health_server")
    
    # Load previous state if enabled
    if AUTO_RESUME_ON_STARTUP:
        print("📂 Loading previous state...")
        state_data = await state_persistence.load_state()
        if state_data:
            print(f"✅ State restored from {state_data['timestamp']}")
        else:
            print("ℹ️ No previous state found (fresh start)")

    # ── Auto-detect bot username if not set in env ────────────────────────────────
    import bot3.config as _b3_cfg
    if not _b3_cfg.BOT_USERNAME:
        try:
            _me = await bot.get_me()
            _b3_cfg.BOT_USERNAME = _me.username or ""
            print(f"  🤖 Bot username auto-detected: @{_b3_cfg.BOT_USERNAME}")
        except Exception as _gu_err:
            print(f"  ⚠️ Could not auto-detect bot username: {_gu_err}")
    else:
        print(f"  ✅ Bot username from env: @{_b3_cfg.BOT_USERNAME}")

    print("\n\U0001f511 Verifying MSA code integrity...")
    try:
        repaired_count = await asyncio.to_thread(repair_missing_duplicate_msa_codes)
        await asyncio.to_thread(ensure_unique_msa_code_index)
        print(f"  ✅ MSA integrity ready (repaired: {repaired_count})")
    except Exception as msa_err:
        logger.error(f"MSA integrity check failed: {msa_err}")
        print(f"  ⚠️ MSA integrity warning: {msa_err}")
    
    # Start background tasks
    print("\n🔧 Starting background services...")
    
    _spawn(health_monitoring_task())
    print(f"  ✅ Health monitoring ({HEALTH_CHECK_INTERVAL}s interval)")
    
    _spawn(daily_report_task())
    print(f"  ✅ Daily reports ({DAILY_REPORT_TIME_1} & {DAILY_REPORT_TIME_2})")
    
    _spawn(state_persistence_task())
    print(f"  ✅ State persistence ({STATE_BACKUP_INTERVAL_MINUTES} min interval)")
    
    # ── Unified backup schedulers (reads PROD → writes to BACKUP cluster) ──────
    _backup_uri = os.environ.get("BACKUP_MONGO_URI") or MONGO_URI
    _backup_db  = os.environ.get("BACKUP_MONGO_DB_NAME", "MSANodeBackups")
    if _backup_uri == MONGO_URI:
        print("  ⚠️ BACKUP_MONGO_URI not set — bot3 backups fallback to prod cluster")

    if weekly_backup_scheduler:
        _spawn(
            weekly_backup_scheduler(
                bot_instance=bot,
                bot_name="bot3",
                owner_id=MASTER_ADMIN_ID,  # Bot3 uses MASTER_ADMIN_ID; OWNER_ID is 0
                mongo_uri=MONGO_URI,
                db_name=MONGO_DB_NAME,
                backup_mongo_uri=_backup_uri,
                backup_db_name=_backup_db
            ),
            name="weekly_backup_bot3"
        )
        print("  ✅ Weekly backup → Backup Cluster (daily 23:59 UTC, month-end → GDrive, TTL 90 days)")

    if monthly_export_scheduler:
        _spawn(
            monthly_export_scheduler(
                bot_instance=bot,
                bot_name="bot3",
                owner_id=MASTER_ADMIN_ID,  # Bot3 uses MASTER_ADMIN_ID
                mongo_uri=MONGO_URI,
                db_name=MONGO_DB_NAME,
                backup_mongo_uri=_backup_uri,
                backup_db_name=_backup_db
            ),
            name="monthly_export_bot3"
        )
        print("  ✅ Monthly export → GDrive (triggered by weekly_backup_scheduler on last day of month)")

    # ⚠️ DEPRECATED: Old monthly backup (auto_backup_task) is disabled and replaced
    # Startup backup check disabled — auto-backup runs on schedule (1st of month at 2 AM)
    
    # ── Bot3 backup cluster health ping (every 6h) ──────────────────────────
    async def _bot3_backup_cluster_ping():
        """Ping MSANodeBackups every 6h — alert MASTER_ADMIN if down."""
        _last_ok = True
        while True:
            try:
                await asyncio.sleep(6 * 3600)
                if not BACKUP_MONGO_URI:
                    continue
                loop = asyncio.get_event_loop()
                def _ping():
                    c = _build_mongo_client(BACKUP_MONGO_URI, max_pool=5, min_pool=1)
                    try:
                        c.admin.command("ping")
                        try:
                            st = c[BACKUP_MONGO_DB_NAME or "MSANodeBackups"].command("dbStats")
                            # Use dataSize+indexSize (both real on Atlas M0; totalSize is always 0)
                            _used = (st.get("dataSize", 0) + st.get("indexSize", 0)) / 1_048_576
                            return {"ok": True, "used_mb": round(_used, 2)}
                        except Exception:
                            return {"ok": True, "used_mb": None}
                    finally:
                        c.close()
                res = await loop.run_in_executor(None, _ping)
                if not _last_ok:
                    await bot.send_message(MASTER_ADMIN_ID, "✅ <b>Bot3 Backup Cluster RECOVERED</b>\n\n<code>MSANodeBackups</code> is reachable again.", parse_mode="HTML")
                _last_ok = True
                used_mb = res.get("used_mb")
                if used_mb and used_mb > 400:
                    pct = round(used_mb / 512 * 100, 1)
                    await bot.send_message(MASTER_ADMIN_ID, f"⚠️ <b>Bot3 Backup Storage Alert</b>\n\n📊 {used_mb:.1f} MB / 512 MB ({pct}%)\n\nConsider clearing: 💾 BACKUP DATA → 🗑️ RESET BACKUP DATA", parse_mode="HTML")
            except asyncio.CancelledError:
                break
            except Exception as _pe:
                if _last_ok:
                    try:
                        await bot.send_message(MASTER_ADMIN_ID, f"🚨 <b>Bot3 Backup Cluster UNREACHABLE</b>\n\n<code>MSANodeBackups</code> did not respond.\n<code>{str(_pe)[:150]}</code>", parse_mode="HTML")
                    except Exception:
                        pass
                _last_ok = False
    _spawn(_bot3_backup_cluster_ping())
    print("  ✅ Bot3 backup cluster health ping started (every 6h)")

    _spawn(weekly_click_reset_scheduler())
    print("  ✅ Weekly click heatmap reset scheduler started (rotates clicks_this_week every Monday)")

    _spawn(zero_click_content_scanner())
    print("  ✅ Zero-click content scanner started (flags stale PDFs every Sunday)")

    _spawn(reward_pool_health_scheduler())
    print("  🎁 Reward pool health monitor started (alerts if rewards < 5, checks every 6h)")

    _spawn(content_drop_scheduler())
    print("  🚀 Scheduled content drop runner started (checks every 60s for due drops)")

    _spawn(store_item_cleanup_scheduler())
    print("  ⏳ Store item expiration cleanup started (auto-deactivates expired items every 1h)")

    # ── Auto-heal IG CC codes on every startup (fill gaps from past deletions) ──

    print("\n🔄 Reindexing IG CC codes...")
    ig_count = await reindex_all_ig_cc()
    print(f"  ✅ IG CC codes reindexed: {ig_count} items now CC1–CC{ig_count}")

    # ── STARTUP DATA INTEGRITY CHECK ──────────────────────────────────────────
    # Distinguishes FRESH INSTALL (no backup history → first run, expected empty)
    # from REAL DATA LOSS (backup history exists → something wiped the data).
    # Each case gets its own message. Never deletes or modifies any data.
    try:
        startup_pdf_count = col_pdfs.count_documents({})
        startup_ig_count  = col_ig_content.count_documents({})
        if startup_pdf_count == 0 and startup_ig_count == 0:
            logger.warning("⚠️ STARTUP: Both PDF and IG collections are EMPTY.")
            if MASTER_ADMIN_ID and MASTER_ADMIN_ID != 0:
                try:
                    # Extract cluster hostname for diagnostics (never exposes password)
                    try:
                        from urllib.parse import urlparse as _urlparse
                        _cluster_host = _urlparse(MONGO_URI).hostname or "unknown"
                    except Exception:
                        _cluster_host = "unknown"

                    # Check backup history to distinguish fresh install from data loss
                    _last_backup = col_backups.find_one(sort=[("created_at", -1)])

                    if _last_backup is None:
                        # No backup records at all → brand-new deployment
                        logger.info("ℹ️ STARTUP: No backup history found — fresh install.")
                        
                        # Check if local backup files exist anyway
                        _local_backup_path, _local_backup_time = await find_latest_backup_file()
                        if _local_backup_path:
                            await bot.send_message(
                                MASTER_ADMIN_ID,
                                "ℹ️ <b>FRESH INSTALL DETECTED</b> (but local backup found)\n\n"
                                "Both collections are empty and <b>no backup history in MongoDB</b>.\n\n"
                                "✅ <b>GOOD NEWS:</b> I found a local ZIP backup file!\n"
                                f"• Path: <code>{_local_backup_path}</code>\n"
                                f"• Created: {_local_backup_time}\n\n"
                                "You can restore from this backup using:\n"
                                "→ 🔒 ADMIN PANEL → 💾 BACKUP → 📤 JSON RESTORE\n\n"
                                f"📡 Cluster: <code>{_cluster_host}</code>\n"
                                f"🗄 Database: <code>{MONGO_DB_NAME}</code>",
                                parse_mode="HTML"
                            )
                        else:
                            await bot.send_message(
                                MASTER_ADMIN_ID,
                                "ℹ️ <b>FRESH INSTALL DETECTED</b>\n\n"
                                "Both collections are empty and <b>no backup history exists</b> — "
                                "this is a brand-new deployment.\n\n"
                                "Start adding PDFs and IG content via the admin panel!\n\n"
                                f"📡 Cluster: <code>{_cluster_host}</code>\n"
                                f"🗄 Database: <code>{MONGO_DB_NAME}</code>",
                                parse_mode="HTML"
                            )
                    else:
                        # Backup history found → data existed before but is now gone
                        _last_bk_filename = _last_backup.get("filename", "unknown")
                        _last_bk_pdfs     = _last_backup.get("pdfs_count", "?")
                        _last_bk_ig       = _last_backup.get("ig_count", "?")
                        _last_bk_date     = _last_backup.get("created_at", "")
                        if hasattr(_last_bk_date, "strftime"):
                            _last_bk_date = _last_bk_date.strftime("%B %d, %Y")
                        
                        # Also check for local backups
                        _local_backup_path, _local_backup_time = await find_latest_backup_file()
                        _recovery_hint = ""
                        if _local_backup_path:
                            _recovery_hint = (
                                "\n✅ <b>RECOVERY AVAILABLE:</b>\n"
                                f"Found local ZIP backup: <code>{_local_backup_path.split('/')[-1]}</code>\n"
                                "Use → 🔒 ADMIN PANEL → 💾 BACKUP DATA → 📤 UPLOAD DATA to recover\n"
                            )
                        
                        await bot.send_message(
                            MASTER_ADMIN_ID,
                            "🚨 <b>DATA INTEGRITY ALERT</b>\n\n"
                            "⚠️ The bot started up and found <b>0 PDFs</b> and <b>0 IG items</b> "
                            "in the database — but backup history exists, meaning data was here before!\n\n"
                            "<b>Last known good backup:</b>\n"
                            f"• File: <code>{_last_bk_filename}</code>\n"
                            f"• PDFs: {_last_bk_pdfs}  |  IG items: {_last_bk_ig}\n"
                            f"• Date: {_last_bk_date}\n\n"
                            "<b>Possible causes:</b>\n"
                            "• ⚠️ RESET command was executed (check logs)\n"
                            "• Wrong MongoDB connection string\n"
                            "• Connected to a different Atlas cluster\n"
                            f"{_recovery_hint}\n"
                            f"📡 Cluster: <code>{_cluster_host}</code>\n"
                            f"🗄 Database: <code>{MONGO_DB_NAME}</code>\n\n"
                            "<b>ACTION REQUIRED:</b> Check logs and restore from backup if needed.",
                            parse_mode="HTML"
                        )
                except Exception:
                    pass
        else:
            logger.info(f"✅ Startup integrity check passed: {startup_pdf_count} PDFs, {startup_ig_count} IG items")
    except Exception as _ic_err:
        logger.error(f"Startup integrity check failed: {_ic_err}")
    # ── END INTEGRITY CHECK ───────────────────────────────────────────────────
    
    # Send startup notification
    if MASTER_ADMIN_ID and MASTER_ADMIN_ID != 0:
        try:
            startup_msg = (
                "🚀 <b>BOT 3 ENTERPRISE EDITION</b>\n\n"
                "✅ <b>Status:</b> ONLINE\n"
                f"📅 <b>Started:</b> {now_local().strftime('%B %d, %Y %I:%M %p')}\n\n"
                "🔧 <b>Active Systems:</b>\n"
                "├ Auto-Healer: ✅ Active\n"
                "├ Health Monitor: ✅ Active\n"
                "├ Daily Reports: ✅ Active\n"
                "├ State Persistence: ✅ Active\n"
                "└ Auto Backup: ✅ Active\n\n"
                "🛡️ <b>Security:</b> Enterprise Level\n"
                "⚡ <b>Ready to Handle:</b> Millions of Requests\n\n"
                "All systems operational! 🎯"
            )
            await bot.send_message(MASTER_ADMIN_ID, startup_msg, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Failed to send startup notification: {e}")
    else:
        print(f"⚠️  WARNING: MASTER_ADMIN_ID is 0 - update {ACTIVE_ENV_FILE} with your Telegram user ID")
        print("   Get your ID from: @userinfobot on Telegram")
    
    print("\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("✅ BOT 3 IS NOW ONLINE AND READY!")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n")
    
    # Start bot (webhook or polling)
    try:
        if _WEBHOOK_URL:
            # ── WEBHOOK MODE (production) ───────────────────────────────────
            logger.info("🔄 Starting in WEBHOOK mode...")
            await bot.delete_webhook(drop_pending_updates=True)
            await bot.set_webhook(_WEBHOOK_URL, secret_token=WEBHOOK_SECRET_TOKEN)
            logger.info(f"✅ Webhook set: {_WEBHOOK_URL} (secret-token authenticated)")
            # Health server (with webhook route) started above via create_task
            await asyncio.Event().wait()
        else:
            # ── POLLING MODE (local dev fallback) ──────────────────────────
            logger.info("ℹ️ No RENDER_EXTERNAL_URL — using polling (local dev mode)")
            await bot.delete_webhook(drop_pending_updates=True)
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        # Cleanup on shutdown
        await cleanup_on_shutdown()


def run_forever() -> None:
    """Entrypoint invoked by root `bot3.py` launcher."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⚠️ Bot 3 stopped by user (Ctrl+C)")
    except Exception as e:
        print(f"\n💥 Critical error: {e}")
        sys.exit(1)

