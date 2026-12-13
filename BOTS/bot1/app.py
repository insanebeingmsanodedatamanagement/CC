"""Bot 1 module: `bot1.app`."""
from aiogram.enums import ParseMode
from aiogram.webhook.aiohttp_server import SimpleRequestHandler
from aiogram.exceptions import TelegramUnauthorizedError
from aiohttp import web as aiohttp_web
import asyncio
from datetime import datetime
import os
from aiogram.webhook.aiohttp_server import setup_application
import sys
import time
import traceback
from aiogram import types

from bot1.config import BACKUP_MONGO_DB_NAME, BACKUP_MONGO_URI, MONGO_DB_NAME, MONGO_URI, OWNER_ID, PORT, REPORT_TIMEZONE, TZ, _WEBHOOK_PATH, _WEBHOOK_SECRET, _WEBHOOK_URL, bot, dp, health_stats, logger, monthly_export_scheduler, now_local, set_runtime_bot_identity, weekly_backup_scheduler
from bot1.handlers import register_all_handlers
from bot1.middlewares.anti_flood import AntiFloodMiddleware
from bot1.middlewares.ban_gate import BanGateMiddleware
from bot1.middlewares.terminal_log import Bot1TerminalMiddleware, log_to_terminal
from bot1.schedulers.core import auto_expire_tickets, daily_report_scheduler, health_monitor, periodic_state_saver
from bot1.schedulers.engagement import credit_expiry_warning_scheduler, flash_drop_alert_scheduler, leaderboard_motivator_scheduler, referral_nudge_scheduler, review_nudge_scheduler, store_promo_scheduler, vault_anniversary_scheduler, weekly_leaderboard_scheduler
from bot1.schedulers.lifecycle import blocked_user_reengagement_scheduler, blueprint_link_checker, broadcast_live_sync, content_streak_monitor, inactive_member_monitor, instant_onboarding_nudge_scheduler, onboarding_sequence_scheduler, referral_payout_scheduler, vault_member_reengagement_scheduler
from bot1.services.health import global_error_handler, load_bot_state, notify_owner, restore_health_stats_from_db, save_bot_state

async def _health_handler(request: aiohttp_web.Request) -> aiohttp_web.Response:
    """Health check endpoint — Render pings this to confirm the service is alive."""
    uptime = datetime.now(TZ) - health_stats["bot_start_time"]
    h = int(uptime.total_seconds() // 3600)
    m = int((uptime.total_seconds() % 3600) // 60)
    return aiohttp_web.json_response({
        "status": "ok",
        "bot": "MSA NODE Agent V2",
        "uptime": f"{h}h {m}m",
        "errors_caught": health_stats["errors_caught"],
        "auto_healed": health_stats["auto_healed"],
    })


async def start_health_server():
    """Start the lightweight aiohttp web server for Render health checks + webhook."""
    if "PORT" not in os.environ:
        logger.info("🌐 Health server skipped (PORT not set — local dev mode)")
        return None
    app = aiohttp_web.Application()
    app.router.add_get("/health", _health_handler)
    app.router.add_get("/", _health_handler)  # Render also checks root

    if _WEBHOOK_URL:
        # Register Telegram webhook route with secret_token validation onto the same aiohttp app
        SimpleRequestHandler(
            dispatcher=dp,
            bot=bot,
            secret_token=_WEBHOOK_SECRET
        ).register(app, path=_WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)
        logger.info(f"✅ Webhook route registered: {_WEBHOOK_PATH} (secret_token enforced)")

    runner = aiohttp_web.AppRunner(app)
    await runner.setup()
    site = aiohttp_web.TCPSite(runner, "0.0.0.0", PORT)
    try:
        await site.start()
        logger.info(f"🌐 Web server running on port {PORT}")
        return runner
    except OSError as e:
        # Port already in use — non-fatal on local dev, fatal on Render (PORT is unique there)
        _is_render = bool(os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL"))
        if _is_render:
            # On Render this should never happen — propagate so the service restarts
            raise
        logger.warning(
            f"⚠️ Health server could not bind to port {PORT}: {e}\n"
            "   Bot will run WITHOUT health endpoint (local dev only — safe to ignore)."
        )
        await runner.cleanup()
        return None


async def main():
    """Start Bot 1 with all enterprise background tasks."""
    tasks = []
    health_runner = None

    try:
        register_all_handlers(dp)
        logger.info("🚀 MSA NODE AGENT V2 Bot 1 — Enterprise startup...")

        # ── Restore persisted state ──────────────────────────────
        health_stats["bot_start_time"] = datetime.now(TZ)
        restore_health_stats_from_db()

        # ── Register global error handler ────────────────────────
        @dp.errors()
        async def _error_router(event: types.ErrorEvent):
            return await global_error_handler(event.update, event.exception)
        logger.info("🏥 Global error handler + auto-healer registered")

        # ── Register permanent-ban gate (FIRST — outermost middleware) ──
        # Drops ALL messages and callback queries from permanently banned users.
        # Temp-banned users are passed through to their per-handler SUPPORT-only flow.
        _ban_gate = BanGateMiddleware()
        dp.message.middleware(_ban_gate)
        dp.callback_query.middleware(_ban_gate)
        logger.info("🚫 BanGateMiddleware registered (message + callback_query)")

        _anti_flood = AntiFloodMiddleware()
        dp.message.middleware(_anti_flood)
        dp.callback_query.middleware(_anti_flood)
        logger.info("🧊 AntiFloodMiddleware registered (message + callback_query)")

        # ── Register live terminal middleware ────────────────────
        dp.message.middleware(Bot1TerminalMiddleware())
        log_to_terminal("STARTUP", 0, "Bot 1 online — live terminal active")
        logger.info("🖥️ Live terminal middleware registered (logs visible in Bot 2)")

        # ─── Fail fast if BOT_1_TOKEN is invalid/revoked — also populates username cache ──
        try:
            me = await bot.get_me()
            # Populate the runtime bot username cache used by make_bot_link()
            # Priority: BOT_USERNAME env var > Telegram API username
            resolved_uname = set_runtime_bot_identity(me.username or "")
            logger.info(f"\U0001f916 Telegram auth OK: @{resolved_uname} | Links will use: t.me/{resolved_uname}?start=...")
        except TelegramUnauthorizedError:
            logger.critical(
                "\u274c BOT_1_TOKEN is unauthorized. Update BOT_1_TOKEN in bot1.env and restart."
            )
            raise


        # ── Start Render health check web server ─────────────────
        health_runner = await start_health_server()

        # ── Start background tasks ───────────────────────────────
        tasks = [
            asyncio.create_task(health_monitor(),          name="health_monitor"),
            asyncio.create_task(auto_expire_tickets(),     name="ticket_archiver"),
            asyncio.create_task(daily_report_scheduler(),  name="daily_reports"),
            asyncio.create_task(periodic_state_saver(),    name="state_saver"),
            asyncio.create_task(inactive_member_monitor(),    name="inactive_member_monitor"),
            asyncio.create_task(broadcast_live_sync(),        name="broadcast_live_sync"),
            asyncio.create_task(blueprint_link_checker(),     name="blueprint_link_checker"),
            asyncio.create_task(weekly_leaderboard_scheduler(),        name="weekly_leaderboard"),
            asyncio.create_task(instant_onboarding_nudge_scheduler(), name="instant_onboarding"),
            asyncio.create_task(onboarding_sequence_scheduler(),      name="onboarding_scheduler"),
            asyncio.create_task(content_streak_monitor(),             name="streak_monitor"),
            asyncio.create_task(blocked_user_reengagement_scheduler(), name="block_reengagement"),
            asyncio.create_task(vault_member_reengagement_scheduler(), name="vault_reengagement"),
            asyncio.create_task(referral_payout_scheduler(),           name="referral_payout"),
            asyncio.create_task(credit_expiry_warning_scheduler(),     name="credit_expiry"),       # Feature #1
            asyncio.create_task(vault_anniversary_scheduler(),         name="vault_anniversary"),   # Feature #4
            # ── Smart Engagement System ─────────────────────────────────────────
            asyncio.create_task(store_promo_scheduler(),               name="store_promo"),         # Store credit nudges
            asyncio.create_task(referral_nudge_scheduler(),            name="referral_nudge"),      # One-time referral reminder
            asyncio.create_task(leaderboard_motivator_scheduler(),     name="leaderboard_motive"),  # Weekly FOMO leaderboard
            asyncio.create_task(review_nudge_scheduler(),               name="review_nudge"),          # ⭐ Rating automation — 4-wave escalating DM system
            # vault channel leaderboard disabled — replaced by DM-only FOMO engine above
            # asyncio.create_task(weekly_referral_channel_leaderboard_scheduler(), name="ref_channel_leaderboard"),
            # ── New Strategies (S2, S3) ──────────────────────────────────────────
            asyncio.create_task(flash_drop_alert_scheduler(),          name="flash_drop_alert"),    # S2: Instant blast when new item added
            # S3 (behavior wins) fires via check_and_fire_behavior_wins() — event-driven, no background task needed
        ]
        
        # ── NEW: Unified weekly backup (reads PROD → writes to BACKUP cluster) ──
        _b1_backup_uri = BACKUP_MONGO_URI or MONGO_URI
        _b1_backup_db  = BACKUP_MONGO_DB_NAME or "MSANodeBackups"
        if not BACKUP_MONGO_URI:
            logger.warning("⚠️ BACKUP_MONGO_URI not set — bot1 weekly backup falling back to PROD cluster!")
        if weekly_backup_scheduler:
            tasks.append(asyncio.create_task(
                weekly_backup_scheduler(
                    bot_instance=bot,
                    bot_name="bot1",
                    owner_id=OWNER_ID,
                    mongo_uri=MONGO_URI,
                    db_name=MONGO_DB_NAME,
                    backup_mongo_uri=_b1_backup_uri,
                    backup_db_name=_b1_backup_db
                ),
                name="weekly_backup_bot1"
            ))
        
        # ── NEW: Month-end auto-export (last day of month → GDrive upload) ──
        if monthly_export_scheduler:
            tasks.append(asyncio.create_task(
                monthly_export_scheduler(
                    bot_instance=bot,
                    bot_name="bot1",
                    owner_id=OWNER_ID,
                    mongo_uri=MONGO_URI,
                    db_name=MONGO_DB_NAME,
                    backup_mongo_uri=_b1_backup_uri,
                    backup_db_name=_b1_backup_db
                ),
                name="monthly_export_bot1"
            ))
        
        # ⚠️ DEPRECATED: Old 12h backups (auto_backup_bot1, monthly_json_delivery_bot1) are disabled
        # They are replaced by the unified weekly+monthly-end system above
        
        logger.info(f"✅ {len(tasks)} background tasks started: {[t.get_name() for t in tasks]}")

        # ── Startup notification to owner ────────────────────────
        try:
            now_tz = datetime.now(TZ)
            saved = load_bot_state("health_stats_cumulative")
            continued_from = saved.get("last_saved", "N/A")
            await bot.send_message(
                OWNER_ID,
                f"✅ <b>BOT 1 — ONLINE &amp; READY</b>\n\n"
                f"🏥 Auto-Healer: ✅ Active\n"
                f"💊 Health Monitor: ✅ Running (hourly)\n"
                f"📊 Daily Reports: ✅ Scheduled (8:40 AM &amp; PM {REPORT_TIMEZONE})\n"
                f"🗑️ Ticket Archiver: ✅ Active\n"
                f"💾 State Persistence: ✅ Enabled\n"
                f"🗄️ Auto-Backup: ✅ Daily 23:59 UTC + Month-End GDrive ZIP\n\n"
                f"<b>Started:</b> {now_tz.strftime('%B %d, %Y — %I:%M:%S %p %Z')}\n"
                f"<b>Continued from save:</b> {continued_from}\n\n"
                "<i>All systems operational — Scaling ready</i>",
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.warning(f"Could not send startup notification: {e}")

        # ── Start polling or webhook ──────────────────────────────────────
        if _WEBHOOK_URL:
            # ── WEBHOOK MODE (production) ───────────────────────────────────
            logger.info("🔄 Starting in WEBHOOK mode...")
            await bot.delete_webhook(drop_pending_updates=True)
            await bot.set_webhook(
                url=_WEBHOOK_URL,
                secret_token=_WEBHOOK_SECRET,
                allowed_updates=["message", "edited_message", "callback_query", "chat_member", "my_chat_member"]
            )
            logger.info(f"✅ Webhook set: {_WEBHOOK_URL} (secret_token enforced)")
            # Webhook handler is registered in start_health_server()
            # Just keep alive — aiohttp serves incoming Telegram updates
            await asyncio.Event().wait()
        else:
            # ── POLLING MODE (local dev fallback) ──────────────────────────
            logger.info("ℹ️ No RENDER_EXTERNAL_URL — using polling (local dev mode)")
            await bot.delete_webhook(drop_pending_updates=True)
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())

    except TelegramUnauthorizedError as e:
        logger.critical(f"💥 Fatal startup error: {e}")
        raise

    except Exception as e:
        logger.critical(f"💥 Fatal startup error: {e}\n{traceback.format_exc()}")
        try:
            await notify_owner("Bot 1 Startup FATAL", f"{e}\n{str(traceback.format_exc())[:500]}", "CRITICAL", False)
        except Exception:
            pass
        raise

    finally:
        # ── Save final state before exit ─────────────────────────
        try:
            save_bot_state("health_stats_cumulative", {
                "errors_caught": health_stats["errors_caught"],
                "auto_healed": health_stats["auto_healed"],
                "owner_notified": health_stats["owner_notified"],
                "db_reconnects": health_stats["db_reconnects"],
                "reports_sent": health_stats["reports_sent"],
                "last_saved": now_local().isoformat(),
            })
            logger.info("💾 Final state saved to DB")
        except Exception:
            pass

        # ── Cancel all background tasks ──────────────────────────
        for task in tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                logger.info(f"🛑 Task '{task.get_name()}' stopped")

        # ── Shutdown notification ────────────────────────────────
        try:
            now_tz = datetime.now(TZ)
            uptime = now_tz - health_stats["bot_start_time"]
            h = int(uptime.total_seconds() // 3600)
            m = int((uptime.total_seconds() % 3600) // 60)
            await bot.send_message(
                OWNER_ID,
                f"🛑 **BOT 1 — SHUTDOWN**\n\n"
                f"**Uptime this session:** {h}h {m}m\n"
                f"**Errors Caught:** {health_stats['errors_caught']}\n"
                f"**Auto-Healed:** {health_stats['auto_healed']}\n"
                f"**Owner Alerts:** {health_stats['owner_notified']}\n"
                f"**Reports Sent:** {health_stats['reports_sent']}\n\n"
                f"**Shutdown at:** {now_tz.strftime('%B %d, %Y — %I:%M:%S %p %Z')}\n\n"
                "_State persisted. Will resume counts on restart._",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception:
            pass

        try:
            await bot.session.close()
        except Exception:
            pass

        # ── Stop health check web server ─────────────────────────
        if health_runner and hasattr(health_runner, "cleanup") and callable(getattr(health_runner, "cleanup", None)):
            try:
                _cleanup = getattr(health_runner, "cleanup")
                await _cleanup()
                logger.info("🌐 Health check server stopped")
            except Exception:
                pass

        logger.info("✅ Bot 1 shutdown complete")



def run_forever():
    """Production & dev entrypoint with exponential-backoff crash recovery."""
    register_all_handlers(dp)
    _restart_delay = 5
    _script_path = os.path.abspath(sys.argv[0])
    while True:
        try:
            asyncio.run(main())
            logger.info("✅ Clean shutdown. Exiting.")
            break
        except KeyboardInterrupt:
            logger.info("⚠️ Bot stopped by user (Ctrl+C)")
            break
        except SystemExit:
            logger.info("⚠️ SystemExit received. Stopping.")
            break
        except TelegramUnauthorizedError:
            logger.critical("🛑 Restart disabled: Telegram Unauthorized. Fix BOT_1_TOKEN in bot1.env, then start again.")
            break
        except Exception as e:
            logger.critical(f"💥 Unhandled top-level crash: {e}\n{traceback.format_exc()}")
            logger.info(f"♻️ Auto-restarting in {_restart_delay} seconds...")
            time.sleep(_restart_delay)
            _restart_delay = min(_restart_delay * 2, 60)
            os.execv(sys.executable, [sys.executable, _script_path])
