"""Bot 2 module: `bot2.app`."""
from aiogram.webhook.aiohttp_server import SimpleRequestHandler
from aiogram.webhook.aiohttp_server import setup_application
from aiohttp import web as aiohttp_web
import asyncio
import html
import os
import sys

from bot2.config import BACKUP_MONGO_DB_NAME, BACKUP_MONGO_URI, DISABLE_GDRIVE_IN_TEST, MASTER_ADMIN_ID, MONGO_DB_NAME, MONGO_URI, OWNER_ID, PORT, WEBHOOK_SECRET_TOKEN, _WEBHOOK_PATH, _WEBHOOK_URL, bot, bot_1, dp, format_datetime, logger, now_local
from bot2.database import _build_mongo_client, col_banned_users, col_broadcasts, col_suspended_features, col_user_tracking, col_user_verification
from bot2.handlers import register_all_handlers
from bot2.middlewares.ban_gate import Bot2BanBlockMiddleware
from bot2.handlers.backup import ttl_background_safety_auditor
from bot2.handlers.power_tools import _reindex_scheduled_broadcasts, anomaly_detection_scheduler, bot2_global_error_handler, bot2_health_monitor, notify_master_admin, schedule_daily_cleanup, smart_auto_engage_scheduler, ticket_push_scheduler
from bot2.handlers.reports_guides import load_bot2_state, save_bot2_state, schedule_daily_reports, schedule_storage_alerts, schedule_weekly_growth_report, state_auto_save_loop
from bot2.services.backup_engine import _gdrive_resolve_folder_ids, _get_gdrive_service, monthly_export_scheduler, weekly_backup_scheduler
from bot2.services.core_services import _build_inline_keyboard, _send_broadcast_item, bot2_health, get_target_users_for_category, is_broadcast_test_mode_on, normalize_scheduled_broadcast_ids, reindex_broadcasts

async def _health_handler_bot2(request: aiohttp_web.Request) -> aiohttp_web.Response:
    """Health check endpoint for Render — confirms Bot 2 is alive."""
    uptime = now_local() - bot2_health["bot_start_time"]
    h = int(uptime.total_seconds() // 3600)
    m = int((uptime.total_seconds() % 3600) // 60)
    return aiohttp_web.json_response({
        "status": "ok",
        "bot": "MSA NODE Bot 2",
        "uptime": f"{h}h {m}m",
        "errors_caught": bot2_health["errors_caught"],
        "auto_healed": bot2_health["auto_healed"],
    })


async def start_health_server_bot2():
    """Start the lightweight aiohttp web server for Render health checks + webhook."""
    if "PORT" not in os.environ:
        print("🌐 Health server skipped (PORT not set — local dev mode)")
        return None
    app = aiohttp_web.Application()
    app.router.add_get("/health", _health_handler_bot2)
    app.router.add_get("/", _health_handler_bot2)  # Render also checks root

    if _WEBHOOK_URL:
        # Register secret-validated Telegram webhook route onto the same aiohttp app
        SimpleRequestHandler(
            dispatcher=dp,
            bot=bot,
            secret_token=WEBHOOK_SECRET_TOKEN,
        ).register(app, path=_WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)
        print(f"✅ Webhook route registered: {_WEBHOOK_PATH} (secret-token auth enabled)")

    runner = aiohttp_web.AppRunner(app)
    await runner.setup()
    site = aiohttp_web.TCPSite(runner, "0.0.0.0", PORT)
    try:
        await site.start()
        print(f"🌐 Web server running on port {PORT}")
        return runner
    except OSError as e:
        _is_render = bool(os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL"))
        if _is_render:
            raise  # Fatal on Render — PORT collision should never happen there
        print(
            f"⚠️ Health server could not bind to port {PORT}: {e}\n"
            f"   Bot 2 running WITHOUT health endpoint (local dev only — safe to ignore)."
        )
        await runner.cleanup()
        return None


async def schedule_backup_cluster_ping():
    """Ping MSANodeBackups cluster every 6h — alert owner on failure or storage pressure."""
    _PING_INTERVAL = 6 * 3600
    _last_ok = True
    while True:
        try:
            await asyncio.sleep(_PING_INTERVAL)
            if not BACKUP_MONGO_URI:
                continue
            loop = asyncio.get_event_loop()
            def _ping_sync():
                c = _build_mongo_client(BACKUP_MONGO_URI, max_pool=5, min_pool=1)
                try:
                    c.admin.command("ping")
                    try:
                        st = c[BACKUP_MONGO_DB_NAME or "MSANodeBackups"].command("dbStats")
                        return {"ok": True, "used_mb": round(st.get("dataSize", 0) / 1_048_576, 2)}
                    except Exception:
                        return {"ok": True, "used_mb": None}
                finally:
                    c.close()
            res = await loop.run_in_executor(None, _ping_sync)
            if not _last_ok:
                await bot.send_message(
                    MASTER_ADMIN_ID,
                    "✅ <b>Backup Cluster RECOVERED</b>\n\n"
                    "<code>MSANodeBackups</code> is reachable again.\n"
                    "Backup writes have resumed normally.",
                    parse_mode="HTML"
                )
            _last_ok = True
            used_mb = res.get("used_mb")
            if used_mb and used_mb > 400:
                pct = round(used_mb / 512 * 100, 1)
                await bot.send_message(
                    MASTER_ADMIN_ID,
                    f"⚠️ <b>Backup Cluster Storage Alert</b>\n\n"
                    f"📊 Used: <b>{used_mb:.1f} MB / 512 MB ({pct}%)</b>\n\n"
                    "Consider clearing old snapshots:\n"
                    "💾 BACKUP → 🗑️ RESET BACKUP DATA",
                    parse_mode="HTML"
                )
        except asyncio.CancelledError:
            break
        except Exception as _ping_err:
            if _last_ok:
                try:
                    await bot.send_message(
                        MASTER_ADMIN_ID,
                        f"🚨 <b>Backup Cluster UNREACHABLE (6h check)</b>\n\n"
                        f"⚠️ <code>MSANodeBackups</code> did not respond.\n"
                        f"Error: <code>{str(_ping_err)[:200]}</code>\n\n"
                        "Daily/weekly backup writes will fail until resolved.",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
            _last_ok = False
            await asyncio.sleep(300)


async def _check_gdrive_token_startup():
    """Check GDrive token validity 20s after startup — alert owner if expired/missing."""
    await asyncio.sleep(20)
    try:
        loop = asyncio.get_event_loop()
        def _check():

            _get_gdrive_service()
        await loop.run_in_executor(None, _check)
        print("✅ GDrive token valid — ☁️ GDRIVE SYSTEM ready")
    except Exception as _gdrive_err:
        print(f"⚠️ GDrive token invalid/expired: {_gdrive_err}")
        try:
            await bot.send_message(
                MASTER_ADMIN_ID,
                "⚠️ <b>Google Drive Token Expired / Missing</b>\n\n"
                "☁️ GDRIVE SYSTEM uploads will fail until this is fixed.\n\n"
                "<b>Fix steps:</b>\n"
                "1. Run <code>python bot2.py</code> locally\n"
                "2. Complete Google OAuth in browser\n"
                "3. Fresh <code>token.json</code> is created\n"
                "4. Restart Bot 2",
                parse_mode="HTML"
            )
        except Exception:
            pass


async def scheduled_broadcast_runner():
    """
    Background worker loop — runs every 30 seconds.

    Responsibility:
      Finds all scheduled broadcasts whose send_at <= now and status == 'scheduled'.
      Uses an atomic MongoDB $set lock (scheduled → sending) so that multiple bot
      instances or quick restarts NEVER double-fire the same broadcast.

    Delivery:
      Sends via Bot 1 token (bot_1) using _send_broadcast_item().
      Supports: plain text, photos, videos, animations, documents, voice,
                and optional custom inline buttons.

    After delivery:
      - Updates DB: status='sent', sent_count, failed_count, total_target,
        sent_logs (per-user message_id), sent_at, completed_at.
      - Notifies Bot 2 owner with a detailed success/fail report
        including per-failure reason breakdown.
      - Re-indexes remaining scheduled broadcasts (sched_index).
      - Re-indexes sent broadcasts (index).

    Rate safety:
      Sleeps 0.5s every 25 users to avoid Telegram flood bans.
    """
    logger.info("[SCHED_RUNNER] Scheduled broadcast worker loop started (Rich Media + Interactive Buttons Enabled)")

    # Auto-heal on boot: reset any orphaned 'sending' tasks from prior process crash back to 'scheduled'
    try:
        col_broadcasts.update_many(
            {"status": {"$in": ["sending", "queued_by_scheduler", "processing"]}, "is_scheduled": True},
            {"$set": {"status": "scheduled"}}
        )
    except Exception as _heal_err:
        logger.error(f"[SCHED_RUNNER] Auto-heal on boot error: {_heal_err}")

    while True:
        try:
            now = now_local()
            # Find scheduled blasts whose send_at is due
            due_broadcasts = list(col_broadcasts.find(
                {"is_scheduled": True, "status": {"$in": ["scheduled", "sending", "queued_by_scheduler", "processing"]}, "send_at": {"$lte": now}}
            ).sort("send_at", 1))

            for doc in due_broadcasts:
                doc_id = doc["_id"]
                # Atomic lock: update status from 'scheduled'/'sending' -> 'sending'
                res = col_broadcasts.update_one(
                    {"_id": doc_id, "is_scheduled": True, "status": {"$in": ["scheduled", "sending", "queued_by_scheduler", "processing"]}},
                    {"$set": {"status": "sending", "sending_started_at": now}}
                )
                if res.modified_count == 0:
                    # Another process/worker locked it or status changed; skip
                    continue

                category = doc.get("category", "ALL").upper()
                msg_text = doc.get("message_text") or doc.get("message") or ""
                bc_id = doc.get("broadcast_id", "SCHED")
                media_type = doc.get("media_type")
                media_file_id = doc.get("media_file_id") or doc.get("file_id")
                buttons_data = doc.get("buttons", [])
                inline_kb = _build_inline_keyboard(buttons_data)

                # Resolve target user IDs based on category (respecting Test Mode)
                target_uids = []
                if is_broadcast_test_mode_on():
                    target_uids = [MASTER_ADMIN_ID]
                    if OWNER_ID and OWNER_ID != MASTER_ADMIN_ID:
                        target_uids.append(OWNER_ID)
                    msg_text = f"🧪 [TEST MODE BROADCAST PREVIEW]\n━━━━━━━━━━━━━━━━━━━━━━\n{msg_text}"
                    logger.info(f"[SCHED_RUNNER] 🧪 TEST MODE ACTIVE: Scheduled blast '{bc_id}' targeting TEST USERS {target_uids}")
                else:
                    target_user_docs = get_target_users_for_category(category)
                    target_uids = [u["user_id"] for u in target_user_docs if "user_id" in u]
                    if not target_uids:
                        # Fallback: query tracking & verification collections if vault filter returned 0 in test environment
                        all_uids = set(u.get("user_id") for u in col_user_tracking.find({}, {"user_id": 1}) if u.get("user_id"))
                        all_uids.update(u.get("user_id") for u in col_user_verification.find({}, {"user_id": 1}) if u.get("user_id"))
                        banned_uids = set(b.get("user_id") for b in col_banned_users.find({}, {"user_id": 1}))
                        suspended_uids = set(s.get("user_id") for s in col_suspended_features.find({}, {"user_id": 1}))
                        target_uids = [uid for uid in all_uids if uid and uid not in banned_uids and uid not in suspended_uids]

                logger.info(f"[SCHED_RUNNER] Delivering scheduled blast '{bc_id}' ({category}, media={media_type or 'text'}, btns={len(buttons_data)}) to {len(target_uids)} users via Bot 1...")

                # Notify owner that delivery is starting
                trigger_msg = None
                try:
                    trigger_msg = await bot.send_message(
                        MASTER_ADMIN_ID,
                        f"⏳ <b>Scheduled Broadcast Triggered & Sending...</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"🆔 <b>Broadcast ID:</b> <code>{bc_id}</code>\n"
                        f"🎯 <b>Category:</b> <b>{category}</b>\n"
                        f"👥 <b>Target Audience:</b> <b>{len(target_uids):,}</b>\n\n"
                        f"<i>Delivering via Bot 1... Please wait 🔄</i>",
                        parse_mode="HTML"
                    )
                except Exception as _trigger_err:
                    logger.warning(f"[SCHED_RUNNER] Owner trigger notice failed: {_trigger_err}")
                    trigger_msg = None

                sent = 0
                failed = 0
                sent_logs = []
                fail_reasons: dict = {}   # {reason_str: count} for owner report

                # ── Deliver to each user ─────────────────────────────────────
                for uid in target_uids:
                    try:
                        res_msg = await _send_broadcast_item(
                            bot_1, uid, msg_text,
                            media_type=media_type,
                            media_file_id=media_file_id,
                            reply_markup=inline_kb
                        )
                        sent += 1
                        if res_msg and hasattr(res_msg, "message_id"):
                            sent_logs.append({"user_id": uid, "msg_id": res_msg.message_id})
                    except Exception as _ex:
                        failed += 1
                        # Categorise failure reason
                        _em = str(_ex).lower()
                        if "bot was blocked" in _em or "user is deactivated" in _em:
                            reason = "Bot blocked / User deactivated"
                        elif "chat not found" in _em or "not found" in _em:
                            reason = "User account deleted"
                        elif "forbidden" in _em or "unauthorized" in _em:
                            reason = "Never started Bot 1"
                        elif "flood" in _em or "retry" in _em:
                            reason = "Flood / rate limit"
                        elif "restricted" in _em:
                            reason = "Account restricted"
                        else:
                            reason = str(_ex)[:60]
                        fail_reasons[reason] = fail_reasons.get(reason, 0) + 1
                    # Rate limit guard: pause every 25 users
                    if (sent + failed) % 25 == 0:
                        await asyncio.sleep(0.5)

                finish_time = now_local()
                total_attempted = len(target_uids)
                d_rate = round((sent / total_attempted * 100), 1) if total_attempted > 0 else 0.0

                # ── Update DB with final delivery stats ──────────────────────
                col_broadcasts.update_one(
                    {"_id": doc_id},
                    {
                        "$set": {
                            "status": "sent",
                            "sent_count": sent,
                            "failed_count": failed,
                            "total_target": total_attempted,
                            "total_attempted": total_attempted,
                            "delivery_rate": d_rate,
                            "sent_logs": sent_logs,
                            "sent_at": finish_time,
                            "sent_at_formatted": format_datetime(finish_time),
                            "completed_at": finish_time
                        }
                    }
                )

                # ── Re-index both immediate and scheduled lists ──────────────
                try:
                    reindex_broadcasts()
                    _reindex_scheduled_broadcasts()
                except Exception as _re_err:
                    logger.error(f"[SCHED_RUNNER] Error reindexing after execution: {_re_err}")

                # ── Build detailed owner notification ─────────────────────
                try:
                    media_str = f" | 🖨️ {media_type.upper()}" if media_type else ""
                    btn_str = f" | 🔘 {len(buttons_data)} Button(s)" if buttons_data else ""

                    # Build failure breakdown for the report
                    if fail_reasons:
                        fail_breakdown = "\n\n⚠️ <b>Failure Breakdown:</b>\n"
                        for reason_txt, cnt in sorted(fail_reasons.items(), key=lambda x: -x[1]):
                            fail_breakdown += f"  • {html.escape(reason_txt)}: <b>{cnt:,}</b>\n"
                    else:
                        fail_breakdown = ""

                    report_text = (
                        f"📢 <b>SCHEDULED BROADCAST — EXECUTED</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"🆔 <b>Broadcast ID:</b> <code>{bc_id}</code>{media_str}{btn_str}\n"
                        f"🎯 <b>Category:</b> <b>{category}</b>\n"
                        f"👥 <b>Target Audience:</b> <b>{total_attempted:,}</b>\n\n"
                        f"✅ <b>Delivered:</b> <b>{sent:,}</b>\n"
                        f"❌ <b>Failed:</b> <b>{failed:,}</b>\n"
                        f"📊 <b>Delivery Rate:</b> <b>{d_rate:.1f}%</b>\n"
                        f"🕐 <b>Executed At:</b> <b>{finish_time.strftime('%b %d, %Y — %I:%M %p')}</b>"
                        f"{fail_breakdown}"
                    )

                    if trigger_msg:
                        try:
                            await trigger_msg.edit_text(report_text, parse_mode="HTML")
                        except Exception as _edit_err:
                            logger.warning(f"[SCHED_RUNNER] Owner report edit failed; sending new message: {_edit_err}")
                            await bot.send_message(MASTER_ADMIN_ID, report_text, parse_mode="HTML")
                    else:
                        await bot.send_message(MASTER_ADMIN_ID, report_text, parse_mode="HTML")
                except Exception as _e:
                    logger.error(f"[SCHED_RUNNER] Owner notification failed: {_e}")
                    try:
                        await notify_master_admin(
                            "Scheduled Broadcast Report Failure",
                            f"Broadcast {bc_id} finished but report delivery failed: {str(_e)[:300]}",
                            "WARNING",
                            False
                        )
                    except Exception:
                        pass

                # ── Final re-index of scheduled list ─────────────────────
                _reindex_scheduled_broadcasts()

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[SCHED_RUNNER] Error in worker loop: {e}")

        await asyncio.sleep(30)  # Check every 30 seconds


async def main():
    """Enterprise-grade bot2 startup with full resilience"""
    web_runner = None

    print("\n🚀 ═══════════════════════════════════════")
    print("🚀  BOT 2 — ENTERPRISE STARTUP")
    print("🚀 ═══════════════════════════════════════\n")

    # ── 1. Load previous state for continuity ──
    previous_state = load_bot2_state()
    if previous_state:
        print(f"♻️ Resuming from previous session (last seen: {previous_state.get('last_shutdown', 'unknown')})")

    # ── 2. Auto-discover GDrive folder IDs if any are missing from env ──
    if not DISABLE_GDRIVE_IN_TEST:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _gdrive_resolve_folder_ids)
    else:
        print("🧪 Test mode: Google Drive startup discovery disabled (DISABLE_GDRIVE_IN_TEST=true)")

    # ── 2b. Check backup storage status ──
    pass  # backup storage check retired — new hierarchical system handles this

    # ── 2b. Migrate old bot2-triggered bans to have scope="bot2" ──
    # This ensures auto-bans and admin-panel bans don't block Bot 1 users
    try:
        migrated = col_banned_users.update_many(
            {
                "scope": {"$exists": False},
                "$or": [
                    {"banned_by": "SYSTEM"},
                    {"reason": "Banned by master admin"}
                ]
            },
            {"$set": {"scope": "bot2"}}
        )
        if migrated.modified_count > 0:
            print(f"🔧 Ban migration: {migrated.modified_count} bot2-scoped ban(s) patched (no longer affect Bot 1)")
    except Exception as _e:
        print(f"⚠️ Ban migration skipped: {_e}")

    # ── 3. Register ban-gate middleware (message + callback_query), handlers & global error handler ──
    ban_gate = Bot2BanBlockMiddleware()
    dp.message.middleware(ban_gate)
    dp.callback_query.middleware(ban_gate)
    register_all_handlers(dp)
    dp.errors.register(bot2_global_error_handler)
    print("🏥 Auto-healer + BanGateMiddleware (message + callback) + 11 domain routers registered")

    bg_tasks: list[tuple[str, asyncio.Task]] = []
    web_runner = None
    try:
        # ── 3b. Start Render health check web server ──
        web_runner = await start_health_server_bot2()

        # ── 4. Start all background tasks (tracked for clean shutdown!) ──
        def _spawn(name: str, coro):
            t = asyncio.create_task(coro, name=name)
            bg_tasks.append((name, t))
            return t

        _spawn("Health Monitor", bot2_health_monitor())
        _spawn("Daily Cleanup", schedule_daily_cleanup())
        _spawn("Daily Reports", schedule_daily_reports())
        _spawn("Weekly Growth Report", schedule_weekly_growth_report())
        _spawn("Storage Alerts", schedule_storage_alerts())
        _spawn("State Save", state_auto_save_loop())
        _spawn("Backup Cluster Ping", schedule_backup_cluster_ping())
        _spawn("Anomaly Detection", anomaly_detection_scheduler())
        _spawn("Scheduled Broadcasts", scheduled_broadcast_runner())
        _spawn("Ticket Push Alerts", ticket_push_scheduler())
        _spawn("Smart Auto-Engage", smart_auto_engage_scheduler())
        if not DISABLE_GDRIVE_IN_TEST:
            _spawn("GDrive Startup Check", _check_gdrive_token_startup())
            _spawn("TTL Safety Auditor", ttl_background_safety_auditor())

        if weekly_backup_scheduler:
            _spawn(
                "weekly_backup_bot2",
                weekly_backup_scheduler(
                    bot_instance=bot,
                    bot_name="bot2",
                    owner_id=OWNER_ID,
                    mongo_uri=MONGO_URI,
                    db_name=MONGO_DB_NAME,
                    backup_mongo_uri=BACKUP_MONGO_URI,
                    backup_db_name=BACKUP_MONGO_DB_NAME,
                ),
            )
            _spawn(
                "weekly_backup_bot1",
                weekly_backup_scheduler(
                    bot_instance=bot,
                    bot_name="bot1",
                    owner_id=OWNER_ID,
                    mongo_uri=MONGO_URI,
                    db_name=MONGO_DB_NAME,
                    backup_mongo_uri=BACKUP_MONGO_URI,
                    backup_db_name=BACKUP_MONGO_DB_NAME,
                ),
            )

        if monthly_export_scheduler:
            _spawn(
                "monthly_export_bot2",
                monthly_export_scheduler(
                    bot_instance=bot,
                    bot_name="bot2",
                    owner_id=OWNER_ID,
                    mongo_uri=MONGO_URI,
                    db_name=MONGO_DB_NAME,
                    backup_mongo_uri=BACKUP_MONGO_URI,
                    backup_db_name=BACKUP_MONGO_DB_NAME,
                ),
            )
            _spawn(
                "monthly_export_bot1",
                monthly_export_scheduler(
                    bot_instance=bot,
                    bot_name="bot1",
                    owner_id=OWNER_ID,
                    mongo_uri=MONGO_URI,
                    db_name=MONGO_DB_NAME,
                    backup_mongo_uri=BACKUP_MONGO_URI,
                    backup_db_name=BACKUP_MONGO_DB_NAME,
                ),
            )
        print(f"✅ {len(bg_tasks)} background tasks started: {[n for n, _ in bg_tasks]}")

        # ⚠️ Old 12h / monthly schedulers deprecated — replaced above


        # ── 5. Notify owner of successful startup ──
        try:
            prev_info = ""
            if previous_state:
                prev_shutdown = previous_state.get("last_shutdown", "Unknown")
                prev_info = f"\n♻️ <b>Resumed from:</b> {prev_shutdown}"

            await bot.send_message(
                MASTER_ADMIN_ID,
                f"✅ <b>BOT 2 STARTED SUCCESSFULLY</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🏥 Auto-Healer: ✅ Active\n"
                f"💊 Health Monitor: ✅ Running\n"
                f"📊 Daily Reports: ✅ 8:40 AM &amp; 8:40 PM\n"
                f"💾 State Persistence: ✅ Active\n"
                f"🧹 Auto-Cleanup: ✅ 3 AM daily\n"
                f"💿 Auto-Backup: ✅ Daily 23:59 UTC + Weekly Sunday → Backup Cluster\n"
                f"🩺 Backup Cluster Monitor: ✅ Every 6h (alerts on failure/storage)\n"
                f"☁️ GDrive Token: ✅ Validated at startup\n"
                f"🔄 Restore UI: ✅ Live (💾 BACKUP → 🔄 RESTORE DATA)\n"
                f"🗄️ Storage Alerts: ✅ Every 6h (alerts at 60/75/85/95%)\n"
                f"{prev_info}\n\n"
                f"<b>Started:</b> {now_local().strftime('%B %d, %Y — %I:%M:%S %p')}\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"<i>Bot 2 Enterprise — All systems operational</i>",
                parse_mode="HTML"
            )
        except Exception as e:
            print(f"⚠️ Could not send startup notification: {e}")

        # ── 6. Reindex broadcasts to fix any gaps from previous data ──
        try:
            # Preserve completed delivery history; only recover broadcasts that were mid-send during a crash.
            col_broadcasts.update_many(
                {"status": {"$exists": False}, "is_scheduled": True},
                {"$set": {"status": "scheduled"}}
            )
            col_broadcasts.update_many(
                {"status": {"$exists": False}, "is_scheduled": False},
                {"$set": {"status": "sent"}}
            )
            normalize_scheduled_broadcast_ids()
            col_broadcasts.update_many(
                {"status": "sending", "is_scheduled": True, "send_at": {"$exists": True}},
                {"$set": {"status": "scheduled"}}
            )

            due_pending = col_broadcasts.count_documents(
                {"is_scheduled": True, "status": "scheduled", "send_at": {"$lte": now_local()}}
            )
            if due_pending:
                print(f"⏰ Broadcast catch-up on startup: {due_pending} scheduled broadcast(s) are already due and will be picked up immediately.")

            reindex_broadcasts()
            _reindex_scheduled_broadcasts()
            print("🔄 Broadcasts reindexed on startup — all indices are sequential.")
        except Exception as e:
            print(f"⚠️ Broadcast reindex on startup failed: {e}")

        # ── 7. Start webhook or polling ──────────────────────────────────────────
        print("\n✅ All systems started...\n")
        if _WEBHOOK_URL:
            # ── WEBHOOK MODE (production) ───────────────────────────────────
            print("🔄 Starting in WEBHOOK mode...")
            await bot.delete_webhook(drop_pending_updates=True)
            await bot.set_webhook(_WEBHOOK_URL, secret_token=WEBHOOK_SECRET_TOKEN)
            print(f"✅ Webhook set: {_WEBHOOK_URL} (secret-token authenticated)")
            # Webhook handler registered in start_health_server_bot2()
            await asyncio.Event().wait()
        else:
            # ── POLLING MODE (local dev fallback) ───────────────────────────
            print("ℹ️ Using polling (local dev mode)")
            await bot.delete_webhook(drop_pending_updates=True)
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())

    except Exception as e:
        print(f"❌ FATAL ERROR during startup: {e}")
        try:
            await notify_master_admin("Bot Startup Failure", str(e), "CRITICAL", False)
        except Exception:
            pass
        raise

    finally:
        # ── 7. Graceful shutdown ──
        print("\n🛑 Bot 2 shutting down gracefully...")

        # Save final state
        save_bot2_state()

        # Cancel ALL tracked background tasks cleanly
        for task_name, task in bg_tasks:
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    print(f"✅ {task_name} stopped cleanly")

        # Notify owner of shutdown
        try:
            uptime = now_local() - bot2_health["bot_start_time"]
            h = int(uptime.total_seconds() // 3600)
            m = int((uptime.total_seconds() % 3600) // 60)

            await bot.send_message(
                MASTER_ADMIN_ID,
                f"🛑 **BOT 2 SHUTDOWN**\n\n"
                f"**Uptime:** {h}h {m}m\n"
                f"**Errors Caught:** {bot2_health['errors_caught']}\n"
                f"**Auto-Healed:** {bot2_health['auto_healed']}\n"
                f"**Alerts Sent:** {bot2_health['owner_notified']}\n\n"
                f"**Shutdown:** {now_local().strftime('%B %d, %Y — %I:%M:%S %p')}\n\n"
                f"_State saved. Bot will resume when restarted._",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        try:
            await bot.session.close()
            await bot_1.session.close()
        except Exception:
            pass

        # ── Stop health check web server ──
        if web_runner:
            try:
                await web_runner.cleanup()
                print("🌐 Health check server stopped")
            except Exception:
                pass

        print("✅ Bot 2 shutdown complete")


def run_forever() -> None:
    """Entrypoint invoked by root `bot2.py` launcher."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⚠️ Bot 2 stopped by user (Ctrl+C)")
    except Exception as e:
        print(f"\n💥 Critical error: {e}")
        sys.exit(1)

