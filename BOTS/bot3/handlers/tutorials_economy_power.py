"""Bot 3 module: `bot3.handlers.tutorials_economy_power`."""
import html as _html
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.filters import Command
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State
from aiogram.fsm.state import StatesGroup
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import datetime
from datetime import timedelta
import asyncio
import os
import psutil
import re
import traceback

from bot3.config import DAILY_REPORT_ENABLED, DAILY_REPORT_TIME_1, DAILY_REPORT_TIME_2, HEALTH_CHECK_INTERVAL, MASTER_ADMIN_ID, OWNER_ID, STATE_BACKUP_ENABLED, STATE_BACKUP_INTERVAL_MINUTES, _html_escape, bot, logger, now_local
from bot3.services.once import claim_once
from bot3.database import col_admins, col_banned_users, col_ig_content, col_pdfs, col_rewards, col_settings, col_store_items, db
from bot3.handlers.content_pdfs import back_to_add_handler
from bot3.services.core_services import PDFActionStates, PDFStates, TutorialPKStates, _get_tutorial_confirm_kb, check_authorization, get_analytics_menu, get_cancel_keyboard, get_main_menu, get_pdf_menu, get_tutorial_pk_menu, health_monitor, state_persistence

router = Router(name="bot3_tutorials_economy_power")

async def generate_daily_report():
    """Generate comprehensive daily report"""
    try:
        logger.info("📊 Generating daily report...")
        
        # Use now_local() so arithmetic with uptime_start (also naive) works correctly
        now = now_local()
        timestamp = now.strftime("%B %d, %Y %I:%M %p")
        
        # Get statistics
        total_pdfs = col_pdfs.count_documents({})
        total_ig_content = col_ig_content.count_documents({})
        total_admins = col_admins.count_documents({})
        total_banned = col_banned_users.count_documents({})
        
        # Get today's activity
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        pdfs_added_today = col_pdfs.count_documents({"created_at": {"$gte": today_start.replace(tzinfo=None)}})
        ig_added_today = col_ig_content.count_documents({"created_at": {"$gte": today_start.replace(tzinfo=None)}})
        
        # Get click statistics (last 24 hours)
        yesterday = now - timedelta(days=1)
        total_clicks_24h = 0
        pdf_clicks_24h = 0
        ig_cc_clicks_24h = 0
        yt_clicks_24h = 0
        
        from dateutil.parser import parse as _parse_date
        def _safe_dt(val):
            if not val:
                return None
            if isinstance(val, str):
                try:
                    return _parse_date(val).replace(tzinfo=None)
                except:
                    return None
            return val.replace(tzinfo=None) if hasattr(val, 'replace') else val

        # Count clicks from PDFs in last 24 hours
        for pdf in col_pdfs.find({}):
            lca = _safe_dt(pdf.get('last_clicked_at'))
            if lca and lca >= yesterday.replace(tzinfo=None):
                total_clicks_24h += pdf.get('clicks', 0)
            
            lac = _safe_dt(pdf.get('last_affiliate_click'))
            if lac and lac >= yesterday.replace(tzinfo=None):
                pdf_clicks_24h += pdf.get('affiliate_clicks', 0)
            
            lyc = _safe_dt(pdf.get('last_yt_click'))
            if lyc and lyc >= yesterday.replace(tzinfo=None):
                yt_clicks_24h += pdf.get('yt_start_clicks', 0)
        
        # Count IG CC clicks in last 24 hours
        for ig in col_ig_content.find({}):
            licc = _safe_dt(ig.get('last_ig_cc_click'))
            if licc and licc >= yesterday.replace(tzinfo=None):
                ig_cc_clicks_24h += ig.get('ig_cc_clicks', 0)
        
        # Get system metrics
        _uptime_start = health_monitor.system_metrics["uptime_start"]
        _uptime_start = _uptime_start.replace(tzinfo=None) if _uptime_start.tzinfo else _uptime_start
        _now_naive = now.replace(tzinfo=None) if now.tzinfo else now
        uptime = _now_naive - _uptime_start
        uptime_str = f"{uptime.days}d {uptime.seconds // 3600}h {(uptime.seconds // 60) % 60}m"
        memory_mb = psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
        cpu_percent = psutil.cpu_percent(interval=1)
        
        # Get top performing content
        top_pdfs = list(col_pdfs.find({}).sort("clicks", -1).limit(5))
        top_ig = list(col_ig_content.find({}).sort("ig_cc_clicks", -1).limit(5))
        
        # Build report
        report = "📊 <b>BOT 3 DAILY REPORT</b>\n"
        report += "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        report += f"📅 <b>Date:</b> {timestamp}\n"
        report += f"⏰ <b>Report Type:</b> {'Morning' if now.hour < 12 else 'Evening'} Report\n\n"
        
        report += "📈 <b>DATABASE OVERVIEW</b>\n"
        report += f"├ Total PDFs: {total_pdfs}\n"
        report += f"├ Total IG Content: {total_ig_content}\n"
        report += f"├ Total Admins: {total_admins}\n"
        report += f"└ Banned Users: {total_banned}\n\n"
        
        report += "🆕 <b>TODAY'S ADDITIONS</b>\n"
        report += f"├ New PDFs: {pdfs_added_today}\n"
        report += f"└ New IG Content: {ig_added_today}\n\n"
        
        report += "📊 <b>LAST 24 HOURS ACTIVITY</b>\n"
        report += f"├ Total Interactions: {total_clicks_24h}\n"
        report += f"├ PDF Affiliate Clicks: {pdf_clicks_24h}\n"
        report += f"├ YT Link Clicks: {yt_clicks_24h}\n"
        report += f"└ IG CC Clicks: {ig_cc_clicks_24h}\n\n"
        
        if top_pdfs:
            report += "🔥 <b>TOP 5 PERFORMING PDFs</b>\n"
            for i, pdf in enumerate(top_pdfs, 1):
                name = pdf.get('name', 'Unnamed')
                if len(name) > 30:
                    name = name[:30] + "..."
                clicks = pdf.get('clicks', 0)
                report += f"{i}. {name} - {clicks} clicks\n"
            report += "\n"
        
        if top_ig:
            report += "📸 <b>TOP 5 PERFORMING IG CONTENT</b>\n"
            for i, ig in enumerate(top_ig, 1):
                name = ig.get('name', 'Unnamed')
                if len(name) > 30:
                    name = name[:30] + "..."
                clicks = ig.get('ig_cc_clicks', 0)
                report += f"{i}. {name} - {clicks} clicks\n"
            report += "\n"
        
        # Backup health
        try:
            bk3 = db["bot3_backups"].find_one(sort=[("backup_date", -1)])
            bk3_str = bk3["backup_date"].strftime("%d %b %I:%M %p") if bk3 and "backup_date" in bk3 else "Status OK"
        except Exception:
            bk3_str = "Status OK"

        report += "🖥️ <b>SYSTEM HEALTH & BACKUPS</b>\n"
        report += f"├ Uptime: {uptime_str}\n"
        report += f"├ Memory Usage: {memory_mb:.2f} MB\n"
        report += f"├ CPU Usage: {cpu_percent}%\n"
        report += f"├ Last Bot 3 Backup: {bk3_str}\n"
        report += f"├ Total Errors (Since Start): {health_monitor.error_count}\n"
        report += f"├ Health Checks Failed: {health_monitor.health_checks_failed}\n"
        report += f"└ Status: {'✅ Healthy' if health_monitor.is_healthy else '⚠️ Degraded'}\n\n"
        
        report += "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        report += "🤖 <b>Bot 3 Enterprise Monitoring System</b>\n"
        _next_lbl = "08:40 PM" if now.hour < 12 else "08:40 AM (tomorrow)"
        report += f"📌 Next report at {_next_lbl}"
        
        # Send report
        await bot.send_message(MASTER_ADMIN_ID, report, parse_mode="HTML")
        logger.info("✅ Daily report sent successfully")
        
    except Exception as e:
        logger.error(f"Failed to generate daily report: {e}")
        await health_monitor.send_error_notification(
            "Daily Report Generation Failed",
            str(e),
            traceback.format_exc()
        )


async def daily_report_task():
    """Background task for scheduled daily reports — sleep-until exact times."""
    if not DAILY_REPORT_ENABLED:
        logger.info("Daily reports disabled")
        return

    # Parse configured time strings into (hour, minute) tuples
    _slots: list = []
    for t_str in [DAILY_REPORT_TIME_1, DAILY_REPORT_TIME_2]:
        try:
            _h, _m = map(int, t_str.split(':'))
            _slots.append((_h, _m))
        except Exception:
            logger.warning(f"Invalid report time '{t_str}' — skipping")
    if not _slots:
        logger.error("No valid daily report times configured")
        return

    logger.info(f"✅ Daily report task started (Times: {DAILY_REPORT_TIME_1}, {DAILY_REPORT_TIME_2})")

    while True:
        try:
            # ── Calculate exact sleep until next slot ──────────────────────
            now = now_local()
            next_fire = None
            for hour, minute in _slots:
                candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate <= now:
                    candidate += timedelta(days=1)
                if next_fire is None or candidate < next_fire:
                    next_fire = candidate

            wait_secs = (next_fire - now_local()).total_seconds()
            h_w = int(wait_secs // 3600)
            m_w = int((wait_secs % 3600) // 60)
            logger.info(f"📊 Next daily report in {h_w}h {m_w}m")
            await asyncio.sleep(max(wait_secs, 1))

            # Exactly one report per slot, even with two instances alive during a redeploy
            if claim_once(f"daily_report:{next_fire:%Y-%m-%d_%H%M}"):
                await generate_daily_report()

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Daily report task error: {e}")
            await asyncio.sleep(60)


async def health_monitoring_task():
    """Background task for continuous health monitoring"""
    logger.info("✅ Health monitoring task started")
    
    while True:
        try:
            await health_monitor.check_system_health()
            await health_monitor.log_system_metrics()
            await asyncio.sleep(HEALTH_CHECK_INTERVAL)
        except Exception as e:
            logger.error(f"Health monitoring task error: {e}")
            await asyncio.sleep(60)


async def state_persistence_task():
    """Background task for periodic state backup"""
    if not STATE_BACKUP_ENABLED:
        logger.info("State persistence disabled")
        return
    
    logger.info(f"✅ State persistence task started (Interval: {STATE_BACKUP_INTERVAL_MINUTES} min)")
    
    while True:
        try:
            await state_persistence.save_state()
            await asyncio.sleep(STATE_BACKUP_INTERVAL_MINUTES * 60)
        except Exception as e:
            logger.error(f"State persistence task error: {e}")
            await asyncio.sleep(60)


@router.message(F.text == "🎬 TUTORIAL")
async def tutorial_pk_menu_handler(message: types.Message, state: FSMContext):
    """Open Tutorial management submenu."""
    if not await check_authorization(message, "Tutorial Menu", "can_add"):
        return
    await state.clear()
    await message.answer(
        "🎬 <b>TUTORIAL</b>\n\n"
        "Manage the <b>universal tutorial link</b> shown to every Bot1 member\n"
        "on their empty start and inside the Agent Guide.\n\n"
        "One link — one message — delivered to every member automatically.",
        reply_markup=get_tutorial_pk_menu(),
        parse_mode="HTML"
    )


async def _route_tutorial_pk_menu_action(message: types.Message, state: FSMContext, text: str) -> bool:
    """Allow fast switching between tutorial submenu actions even during active tutorial states."""
    if text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Cancelled.", reply_markup=get_tutorial_pk_menu(), parse_mode="HTML")
        return True
    if text == "➕ ADD TUTORIAL":
        await state.clear()
        await tutorial_pk_add(message, state)
        return True
    if text == "✏️ EDIT TUTORIAL":
        await state.clear()
        await tutorial_pk_edit(message, state)
        return True
    if text == "🗑️ DELETE TUTORIAL":
        await state.clear()
        await tutorial_pk_delete(message, state)
        return True
    if text == "📋 LIST TUTORIAL":
        await state.clear()
        await tutorial_pk_list(message, state)
        return True
    if text == "⬅️ BACK TO ADD MENU":
        await state.clear()
        await back_to_add_handler(message, state)
        return True
    return False


@router.message(F.text == "➕ ADD TUTORIAL")
async def tutorial_pk_add(message: types.Message, state: FSMContext):
    """Start ADD flow — ask admin for the YouTube tutorial link."""
    if not await check_authorization(message, "Add Tutorial", "can_add"):
        return
    existing = db["bot3_tutorials"].find_one({"type": "PK"})
    if existing and existing.get("link"):
        safe_link = _html.escape(existing["link"])
        await message.answer(
            f"⚠️ <b>A Tutorial link is already set:</b>\n\n"
            f"<code>{safe_link}</code>\n\n"
            "Use <b>✏️ EDIT TUTORIAL</b> to update it, or <b>🗑️ DELETE TUTORIAL</b> to remove it first.",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
        return
    await state.set_state(TutorialPKStates.waiting_for_link)
    await message.answer(
        "🔗 <b>SEND THE YOUTUBE TUTORIAL LINK</b>\n\n"
        "This link will be delivered to <b>all Bot1 users</b> when they start\n"
        "with no referral — as a premium tutorial message with an inline button.\n\n"
        "• Must be a valid URL starting with <code>https://</code>\n"
        "• Shown as a button — never as raw text\n\n"
        "Send the link now.",
        parse_mode="HTML"
    )


@router.message(TutorialPKStates.waiting_for_link, ~F.text.startswith("/"))
async def tutorial_pk_save_link(message: types.Message, state: FSMContext):
    """Validate URL and show confirm keyboard before saving."""
    if not await check_authorization(message, "Save Tutorial PK", "can_add"):
        await state.clear()
        return
    text = message.text.strip()
    if await _route_tutorial_pk_menu_action(message, state, text):
        return
    if not re.match(r"^https?://", text):
        await message.answer(
            "❌ <b>Invalid URL.</b> Please send a valid link starting with <code>https://</code>",
            parse_mode="HTML"
        )
        return
    safe_link = _html.escape(text)
    await state.update_data(pending_link=text)
    await state.set_state(TutorialPKStates.waiting_for_link_confirm)
    await message.answer(
        f"🔗 <b>CONFIRM ADD TUTORIAL</b>\n\n"
        f"<b>Link to save:</b>\n<code>{safe_link}</code>\n\n"
        "Tap <b>✅ CONFIRM ADD</b> to save, or <b>❌ CANCEL</b> to abort.",
        reply_markup=_get_tutorial_confirm_kb("✅ CONFIRM ADD"),
        parse_mode="HTML"
    )


@router.message(TutorialPKStates.waiting_for_link_confirm, ~F.text.startswith("/"))
async def tutorial_pk_confirm_add(message: types.Message, state: FSMContext):
    """Save the tutorial link after admin taps confirm button."""
    if not await check_authorization(message, "Confirm Add Tutorial PK", "can_add"):
        await state.clear()
        return
    text = message.text.strip()
    if await _route_tutorial_pk_menu_action(message, state, text):
        return
    if text == "✅ CONFIRM ADD":
        data = await state.get_data()
        link = data.get("pending_link", "")
        db["bot3_tutorials"].update_one(
            {"type": "PK"},
            {"$set": {"type": "PK", "link": link, "updated_at": datetime.now()}},
            upsert=True
        )
        safe_link = _html.escape(link)
        await state.clear()
        await message.answer(
            f"✅ <b>TUTORIAL SAVED</b>\n\n"
            f"<b>Link:</b> <code>{safe_link}</code>\n\n"
            "All Bot1 users will now see this tutorial on their next empty start and in the Agent Guide.",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
    else:
        await message.answer(
            "⚠️ Tap <b>✅ CONFIRM ADD</b> to save or <b>❌ CANCEL</b> to abort.",
            reply_markup=_get_tutorial_confirm_kb("✅ CONFIRM ADD"),
            parse_mode="HTML"
        )


@router.message(F.text == "✏️ EDIT TUTORIAL")
async def tutorial_pk_edit(message: types.Message, state: FSMContext):
    """Start EDIT flow — shows current link and asks for replacement."""
    if not await check_authorization(message, "Edit Tutorial", "can_add"):
        return
    existing = db["bot3_tutorials"].find_one({"type": "PK"})
    if not existing or not existing.get("link"):
        await message.answer(
            "⚠️ <b>No Tutorial link set yet.</b>\n\nUse <b>➕ ADD TUTORIAL</b> to add one first.",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
        return
    safe_link = _html.escape(existing["link"])
    await state.update_data(old_link=existing["link"])
    await state.set_state(TutorialPKStates.waiting_for_edit_link)
    await message.answer(
        f"✏️ <b>EDIT TUTORIAL LINK</b>\n\n"
        f"<b>Current link:</b>\n<code>{safe_link}</code>\n\n"
        "Send the new YouTube link now.",
        parse_mode="HTML"
    )


@router.message(TutorialPKStates.waiting_for_edit_link, ~F.text.startswith("/"))
async def tutorial_pk_save_edit(message: types.Message, state: FSMContext):
    """Validate new URL and show confirm keyboard before applying."""
    if not await check_authorization(message, "Save Edit Tutorial PK", "can_add"):
        await state.clear()
        return
    text = message.text.strip()
    if await _route_tutorial_pk_menu_action(message, state, text):
        return
    if not re.match(r"^https?://", text):
        await message.answer(
            "❌ <b>Invalid URL.</b> Please send a valid link starting with <code>https://</code>",
            parse_mode="HTML"
        )
        return
    data = await state.get_data()
    old_link = data.get("old_link", "")
    safe_old = _html.escape(old_link)
    safe_new = _html.escape(text)
    await state.update_data(pending_link=text)
    await state.set_state(TutorialPKStates.waiting_for_edit_confirm)
    await message.answer(
        f"✏️ <b>CONFIRM EDIT TUTORIAL</b>\n\n"
        f"<b>Old link:</b>\n<code>{safe_old}</code>\n\n"
        f"<b>New link:</b>\n<code>{safe_new}</code>\n\n"
        "Tap <b>✅ CONFIRM EDIT</b> to apply, or <b>❌ CANCEL</b> to abort.",
        reply_markup=_get_tutorial_confirm_kb("✅ CONFIRM EDIT"),
        parse_mode="HTML"
    )


@router.message(TutorialPKStates.waiting_for_edit_confirm, ~F.text.startswith("/"))
async def tutorial_pk_confirm_edit(message: types.Message, state: FSMContext):
    """Apply the updated tutorial link after admin taps confirm button."""
    if not await check_authorization(message, "Confirm Edit Tutorial PK", "can_add"):
        await state.clear()
        return
    text = message.text.strip()
    if await _route_tutorial_pk_menu_action(message, state, text):
        return
    if text == "✅ CONFIRM EDIT":
        data = await state.get_data()
        link = data.get("pending_link", "")
        db["bot3_tutorials"].update_one(
            {"type": "PK"},
            {"$set": {"link": link, "updated_at": datetime.now()}},
            upsert=True
        )
        safe_link = _html.escape(link)
        await state.clear()
        await message.answer(
            f"✅ <b>TUTORIAL UPDATED</b>\n\n"
            f"<b>New link:</b> <code>{safe_link}</code>\n\n"
            "All Bot1 users will now receive this updated tutorial on their next empty start and in the Agent Guide.",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
    else:
        await message.answer(
            "⚠️ Tap <b>✅ CONFIRM EDIT</b> to apply or <b>❌ CANCEL</b> to abort.",
            reply_markup=_get_tutorial_confirm_kb("✅ CONFIRM EDIT"),
            parse_mode="HTML"
        )


@router.message(F.text == "🗑️ DELETE TUTORIAL")
async def tutorial_pk_delete(message: types.Message, state: FSMContext):
    """Show current link with confirm keyboard to delete."""
    if not await check_authorization(message, "Delete Tutorial", "can_add"):
        return
    existing = db["bot3_tutorials"].find_one({"type": "PK"})
    if not existing or not existing.get("link"):
        await message.answer(
            "⚠️ <b>No Tutorial link to delete.</b>",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
        return
    safe_link = _html.escape(existing["link"])
    await state.set_state(TutorialPKStates.waiting_for_delete_confirm)
    await message.answer(
        f"🗑️ <b>DELETE TUTORIAL?</b>\n\n"
        f"<b>Current link:</b>\n<code>{safe_link}</code>\n\n"
        "Tap <b>✅ CONFIRM DELETE</b> to permanently remove, or <b>❌ CANCEL</b> to abort.",
        reply_markup=_get_tutorial_confirm_kb("✅ CONFIRM DELETE"),
        parse_mode="HTML"
    )


@router.message(TutorialPKStates.waiting_for_delete_confirm, ~F.text.startswith("/"))
async def tutorial_pk_confirm_delete(message: types.Message, state: FSMContext):
    """Execute deletion after admin taps confirm button."""
    if not await check_authorization(message, "Confirm Delete Tutorial PK", "can_add"):
        await state.clear()
        return
    text = message.text.strip()
    if await _route_tutorial_pk_menu_action(message, state, text):
        return
    if text == "✅ CONFIRM DELETE":
        db["bot3_tutorials"].delete_one({"type": "PK"})
        await state.clear()
        await message.answer(
            "✅ <b>TUTORIAL DELETED.</b>\n\n"
            "Bot1 users will now see a professional 'coming soon' message "
            "until a new link is added.",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
    else:
        await message.answer(
            "⚠️ Tap <b>✅ CONFIRM DELETE</b> to delete or <b>❌ CANCEL</b> to abort.",
            reply_markup=_get_tutorial_confirm_kb("✅ CONFIRM DELETE"),
            parse_mode="HTML"
        )


@router.message(F.text == "📋 LIST TUTORIAL")
async def tutorial_pk_list(message: types.Message, state: FSMContext):
    """Display the currently stored tutorial link."""
    if not await check_authorization(message, "List Tutorial", "can_add"):
        return
    await state.clear()
    existing = db["bot3_tutorials"].find_one({"type": "PK"})
    if existing and existing.get("link"):
        safe_link = _html.escape(existing["link"])
        updated = existing.get("updated_at")
        updated_str = updated.strftime("%B %d, %Y — %I:%M %p") if updated else "Unknown"
        await message.answer(
            f"📋 <b>TUTORIAL LINK</b>\n\n"
            f"<b>Status:</b> ✅ Active\n"
            f"<b>Scope:</b> Universal — all Bot1 users (empty start + Agent Guide)\n"
            f"<b>Last updated:</b> {updated_str}\n\n"
            f"<b>Link:</b>\n<code>{safe_link}</code>",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )
    else:
        await message.answer(
            "📋 <b>TUTORIAL STATUS</b>\n\n"
            "❌ <b>No link set yet.</b>\n\n"
            "Use <b>➕ ADD TUTORIAL</b> to add a link — it will be\n"
            "sent to Bot1 users as a premium framed message with a watch button.",
            reply_markup=get_tutorial_pk_menu(),
            parse_mode="HTML"
        )


_PDF_EXCLUDED_BUTTONS = {
    # ── Main menu ─────────────────────────────────────────────────────────────
    "💳 CREDIT MANAGEMENT", "📚 BOT GUIDE", "📋 LIST", "➕ ADD",
    "🔍 SEARCH", "🔗 LINKS", "📊 ANALYTICS", "🩺 DIAGNOSIS",
    "🖥️ TERMINAL", "💾 BACKUP DATA", "👥 ADMINS",
    # ── Economy menu ──────────────────────────────────────────────────────────
    "✏️ EDIT REFERRAL PTS (REFERRER)", "✏️ EDIT BONUS PTS (NEW USER)", "✏️ EDIT IGCC PTS (BOUNTY)",
    "🏆 EDIT LB GOLD", "🏆 EDIT LB SILVER", "🏆 EDIT LB BRONZE",
    # ── Store / Reward menus ───────────────────────────────────────────────────
    "🛒 STORE MANAGER", "➕ ADD STORE ITEM", "✏️ EDIT STORE ITEM",
    "🗑️ DELETE STORE ITEM", "📋 LIST STORE ITEMS",
    "➕ ADD REWARD", "✏️ EDIT REWARD", "🗑️ DELETE REWARD", "📋 LIST REWARD",
    "🎯 MILESTONES", "⬅️ BACK TO REWARD MENU", "⬅️ BACK TO ADD MENU",
    # ── Power Features Analytics buttons ─────────────────────────────────────
    "🔥 TOP CONTENT", "📊 CONTENT PERFORMANCE", "💰 AFFILIATE REPORT",
    "💸 AFFILIATE ANALYTICS", "🏷️ TAG SEARCH",
    # ── Navigation / Cancel ────────────────────────────────────────────────────
    "⬅️ BACK", "❌ CANCEL",
}


@router.message(
    StateFilter(None),  # ONLY fires when no FSM state is active — never swallows FSM input
    lambda m: (
        m.text and
        (m.text.isdigit() or len(m.text) > 2) and
        m.text not in _PDF_EXCLUDED_BUTTONS and
        m.text[0].isascii()
    )
)
async def smart_pdf_selection_handler(message: types.Message, state: FSMContext):
    """Catches text that might be a PDF Index or Name — only runs outside FSM states"""
    # Opens EDIT / DELETE actions → same permission as the PDF manager (read-only roles excluded)
    if not await check_authorization(message, "PDF Quick Select", "can_add"):
        return
    query = message.text
    pdf = None
    
    if query.isdigit():
        pdf = col_pdfs.find_one({"index": int(query)})
    else:
        pdf = col_pdfs.find_one({"name": {"$regex": re.escape(query), "$options": "i"}})
    
    if not pdf:
        # Pass through to debug logger if not found
        # We invoke the debug handler explicitly if we want, or just let it fall through
        # But since we are catching it here, we must decide.
        # If it looks like a command (starts with /), let it pass.
        if message.text.startswith("/"): return 
        # Otherwise, treat as "Unknown Command"
        print(f"⚠️ UNHANDLED MESSAGE: '{message.text}'")
        await message.answer(f"⚠️ Unhandled command: {message.text}\nPlease run /start to update your menu.")
        return

    # PDF Found - Show Actions
    await state.update_data(edit_id=str(pdf["_id"]), current_name=pdf["name"], current_link=pdf["link"])
    await state.set_state(PDFActionStates.waiting_for_action)
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📝 EDIT NAME"), KeyboardButton(text="🔗 EDIT LINK")],
        [KeyboardButton(text="🗑️ DELETE"), KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await message.answer(
        f"📄 <b>SELECTED PDF</b>\n"
        f"🆔 Index: `{pdf['index']}`\n"
        f"📛 Name: {_html_escape(pdf['name'])}\n"
        f"🔗 Link: {_html_escape(pdf['link'])}\n\n"
        "⬇️ <b>Select Action:</b>",
        reply_markup=kb,
        parse_mode="HTML"
    )


@router.message(PDFActionStates.waiting_for_action, ~F.text.startswith("/"))
async def process_pdf_action(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Selection Cancelled.", reply_markup=get_pdf_menu())
    
    if message.text == "📝 EDIT NAME":
        await state.update_data(field="name")
        await state.set_state(PDFStates.waiting_for_edit_value)
        await message.answer("⌨️ <b>Enter New Name:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        
    elif message.text == "🔗 EDIT LINK":
        await state.update_data(field="link")
        await state.set_state(PDFStates.waiting_for_edit_value)
        await message.answer("⌨️ <b>Enter New Link:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        
    elif message.text == "🗑️ DELETE":
        # Transition to delete confirm
        data = await state.get_data()
        await state.update_data(delete_id=data['edit_id']) # Reuse ID
        
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
        ], resize_keyboard=True)
        
        await state.set_state(PDFStates.waiting_for_delete_confirm)
        await message.answer(
            "⚠️ <b>CONFIRM DELETION</b>\n\nAre you sure you want to delete this PDF?",
            reply_markup=kb,
            parse_mode="HTML"
        )
    else:
         await message.answer("⚠️ Invalid Option. Choose from the buttons.", reply_markup=get_cancel_keyboard())


@router.message(F.text == "❌ CANCEL")
async def general_cancel_handler(message: types.Message, state: FSMContext):
    """Handles cancel button clicks when not in a specific state"""
    if not await check_authorization(message, "Cancel button"):
        return
    await state.clear()
    await message.answer("❌ Operation cancelled.", reply_markup=get_main_menu(message.from_user.id))


class EconomyStates(StatesGroup):
    waiting_for_ref_pts    = State()
    waiting_for_bonus_pts  = State()
    waiting_for_igcc_pts   = State()
    waiting_for_join_bonus = State()
    waiting_for_lb_gold    = State()
    waiting_for_lb_silver  = State()
    waiting_for_lb_bronze  = State()
    waiting_for_bc_msg     = State()
    waiting_for_bc_amt     = State()
    confirm_bc             = State()
    waiting_for_info_id    = State()
    waiting_for_target_id  = State()
    waiting_for_target_action_amt = State()
    waiting_for_target_amount_input = State()


def get_economy_settings_doc():
    doc = db["bot1_state_persistence"].find_one({"key": "economy_settings"})
    if not doc:
        doc = {"key": "economy_settings", "referral_pts": 25, "referred_bonus": 20, "igcc_default": 25, "leaderboard_rewards": [50, 40, 30]}
        db["bot1_state_persistence"].insert_one(doc)
    if "leaderboard_rewards" not in doc:
        doc["leaderboard_rewards"] = [50, 40, 30]
    return doc


def get_economy_menu_kb():
    keyboard = [
        [KeyboardButton(text="👥 BROADCAST CREDITS (VAULT)")],
        [KeyboardButton(text="ℹ️ INFO USER"), KeyboardButton(text="🎯 TARGET SPECIFIC USER")],
        [KeyboardButton(text="✏️ EDIT REFERRAL PTS (REFERRER)")],
        [KeyboardButton(text="✏️ EDIT BONUS PTS (NEW USER)")],
        [KeyboardButton(text="✏️ EDIT IGCC PTS (BOUNTY)")],
        [KeyboardButton(text="🏆 EDIT LB GOLD"), KeyboardButton(text="🏆 EDIT LB SILVER")],
        [KeyboardButton(text="🏆 EDIT LB BRONZE")],
        [KeyboardButton(text="⬅️ BACK")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def _econ_text(doc):
    lb_rewards = doc.get("leaderboard_rewards", [50, 40, 30])
    return (
        "💳 *MSA CREDIT MANAGEMENT*\n\n"
        f"🔸 *Referral Bonus (Referrer):* `{doc.get('referral_pts', 25)} pts`\n"
        f"🔸 *Referred Bonus (New User):* `{doc.get('referred_bonus', 20)} pts`\n"
        f"🔸 *IGCC Default Bounty:*        `{doc.get('igcc_default', 25)} pts`\n\n"
        f"🔸 *Weekly Top 1 (Gold):*      `{lb_rewards[0]} pts`\n"
        f"🔸 *Weekly Top 2 (Silver):*    `{lb_rewards[1]} pts`\n"
        f"🔸 *Weekly Top 3 (Bronze):*    `{lb_rewards[2]} pts`\n\n"
        "Select a field to update:"
    )


@router.message(F.text == "💳 CREDIT MANAGEMENT", StateFilter("*"))
async def economy_menu(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    await state.clear()
    doc = get_economy_settings_doc()
    await message.answer(_econ_text(doc), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")


@router.message(F.text == "✏️ EDIT REFERRAL PTS (REFERRER)")
async def econ_edit_ref(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer(
        "Enter the new points to award the *Referrer* per confirmed referral:\n_(e.g. 25)_",
        reply_markup=cancel_kb, parse_mode="Markdown"
    )
    await state.set_state(EconomyStates.waiting_for_ref_pts)


@router.message(EconomyStates.waiting_for_ref_pts, ~F.text.startswith("/"))
async def econ_save_ref(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        doc = get_economy_settings_doc()
        return await message.answer(_econ_text(doc), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number (e.g. 25).")
    pts = int(message.text.strip())
    db["bot1_state_persistence"].update_one(
        {"key": "economy_settings"}, {"$set": {"referral_pts": pts}}, upsert=True
    )
    await state.clear()
    doc = get_economy_settings_doc()
    await message.answer(
        f"✅ Referral Bonus updated to *{pts} pts*\n\n" + _econ_text(doc),
        reply_markup=get_economy_menu_kb(), parse_mode="Markdown"
    )


@router.message(F.text == "✏️ EDIT BONUS PTS (NEW USER)")
async def econ_edit_bonus(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer(
        "Enter the new starter bonus for *New Users* who join via a referral link:\n_(e.g. 20)_",
        reply_markup=cancel_kb, parse_mode="Markdown"
    )
    await state.set_state(EconomyStates.waiting_for_bonus_pts)


@router.message(EconomyStates.waiting_for_bonus_pts, ~F.text.startswith("/"))
async def econ_save_bonus(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        doc = get_economy_settings_doc()
        return await message.answer(_econ_text(doc), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number (e.g. 20).")
    pts = int(message.text.strip())
    db["bot1_state_persistence"].update_one(
        {"key": "economy_settings"}, {"$set": {"referred_bonus": pts}}, upsert=True
    )
    await state.clear()
    doc = get_economy_settings_doc()
    await message.answer(
        f"✅ New User Bonus updated to *{pts} pts*\n\n" + _econ_text(doc),
        reply_markup=get_economy_menu_kb(), parse_mode="Markdown"
    )


@router.message(F.text == "✏️ EDIT IGCC PTS (BOUNTY)")
async def econ_edit_igcc(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer(
        "Enter the new default credits awarded for *IG Bounty* claims:\n_(e.g. 25)_",
        reply_markup=cancel_kb, parse_mode="Markdown"
    )
    await state.set_state(EconomyStates.waiting_for_igcc_pts)


@router.message(EconomyStates.waiting_for_igcc_pts, ~F.text.startswith("/"))
async def econ_save_igcc(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        doc = get_economy_settings_doc()
        return await message.answer(_econ_text(doc), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number (e.g. 25).")
    pts = int(message.text.strip())
    db["bot1_state_persistence"].update_one(
        {"key": "economy_settings"}, {"$set": {"igcc_default": pts}}, upsert=True
    )
    await state.clear()
    doc = get_economy_settings_doc()
    await message.answer(
        f"✅ IGCC Bounty updated to *{pts} pts*\n\n" + _econ_text(doc),
        reply_markup=get_economy_menu_kb(), parse_mode="Markdown"
    )


@router.message(F.text == "🏆 EDIT LB GOLD")
async def econ_edit_lb_gold(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer("Enter the weekly credits awarded to the *1st Place (Gold)* spender:\n_(e.g. 50)_", reply_markup=cancel_kb, parse_mode="Markdown")
    await state.set_state(EconomyStates.waiting_for_lb_gold)


@router.message(EconomyStates.waiting_for_lb_gold, ~F.text.startswith("/"))
async def econ_save_lb_gold(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number.")
    pts = int(message.text.strip())
    doc = get_economy_settings_doc()
    lb = doc.get("leaderboard_rewards", [50, 40, 30])
    lb[0] = pts
    db["bot1_state_persistence"].update_one({"key": "economy_settings"}, {"$set": {"leaderboard_rewards": lb}}, upsert=True)
    await state.clear()
    await message.answer(f"✅ Gold Rank reward updated to *{pts} pts*\n\n" + _econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")


@router.message(F.text == "🏆 EDIT LB SILVER")
async def econ_edit_lb_silver(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer("Enter the weekly credits awarded to the *2nd Place (Silver)* spender:\n_(e.g. 40)_", reply_markup=cancel_kb, parse_mode="Markdown")
    await state.set_state(EconomyStates.waiting_for_lb_silver)


@router.message(EconomyStates.waiting_for_lb_silver, ~F.text.startswith("/"))
async def econ_save_lb_silver(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number.")
    pts = int(message.text.strip())
    doc = get_economy_settings_doc()
    lb = doc.get("leaderboard_rewards", [50, 40, 30])
    lb[1] = pts
    db["bot1_state_persistence"].update_one({"key": "economy_settings"}, {"$set": {"leaderboard_rewards": lb}}, upsert=True)
    await state.clear()
    await message.answer(f"✅ Silver Rank reward updated to *{pts} pts*\n\n" + _econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")


@router.message(F.text == "🏆 EDIT LB BRONZE")
async def econ_edit_lb_bronze(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer("Enter the weekly credits awarded to the *3rd Place (Bronze)* spender:\n_(e.g. 30)_", reply_markup=cancel_kb, parse_mode="Markdown")
    await state.set_state(EconomyStates.waiting_for_lb_bronze)


@router.message(EconomyStates.waiting_for_lb_bronze, ~F.text.startswith("/"))
async def econ_save_lb_bronze(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number.")
    pts = int(message.text.strip())
    doc = get_economy_settings_doc()
    lb = doc.get("leaderboard_rewards", [50, 40, 30])
    lb[2] = pts
    db["bot1_state_persistence"].update_one({"key": "economy_settings"}, {"$set": {"leaderboard_rewards": lb}}, upsert=True)
    await state.clear()
    await message.answer(f"✅ Bronze Rank reward updated to *{pts} pts*\n\n" + _econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")


@router.message(F.text == "✏️ EDIT JOIN BONUS")
async def econ_edit_join_bonus(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "credit_management", "can_credit"): return
    cancel_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer(
        "Enter the credits awarded to a user the *first time they join the Vault*:\n_(e.g. 30)_",
        reply_markup=cancel_kb, parse_mode="Markdown"
    )
    await state.set_state(EconomyStates.waiting_for_join_bonus)


@router.message(EconomyStates.waiting_for_join_bonus, ~F.text.startswith("/"))
async def econ_save_join_bonus(message: types.Message, state: FSMContext):
    if message.text == "⬅️ BACK":
        await state.clear()
        doc = get_economy_settings_doc()
        return await message.answer(_econ_text(doc), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid whole number (e.g. 30).")
    pts = int(message.text.strip())
    db["bot1_state_persistence"].update_one(
        {"key": "economy_settings"}, {"$set": {"vault_join_bonus": pts}}, upsert=True
    )
    await state.clear()
    doc = get_economy_settings_doc()
    await message.answer(
        f"✅ Vault Join Bonus updated to *{pts} pts*\n\n" + _econ_text(doc),
        reply_markup=get_economy_menu_kb(), parse_mode="Markdown"
    )


async def _process_credit_broadcast(msg_text: str, pts: int):
    try:
        from aiogram import Bot
        bot1_token = os.environ.get("BOT_1_TOKEN")
        if not bot1_token:
            logger.error("[BROADCAST] BOT_1_TOKEN not set in bot3 environment.")
            return
        
        b1_bot = Bot(token=bot1_token)
        
        # 1. Fetch all verified vault users
        users = list(db["bot1_user_verification"].find({"vault_joined": True}, {"user_id": 1}))
        if not users:
            await b1_bot.session.close()
            return
            
        success = 0
        failed = 0
        col_credits = db["bot1_msa_credits"]
        
        for u in users:
            uid = u["user_id"]
            # 2. Add credits securely (upsert pattern handles old users perfectly)
            col_credits.update_one(
                {"user_id": uid},
                {"$inc": {"balance": pts}, "$set": {"last_updated": now_local()}},
                upsert=True
            )
            
            # 3. Send message
            try:
                # _html_escape prevents crashing if user sends bad characters in the text
                msg = f"{msg_text}\n\n🎁 <b>+{pts} MSA Credits</b> have been added to your balance!"
                await b1_bot.send_message(chat_id=uid, text=msg, parse_mode="HTML")
                success += 1
            except Exception:
                failed += 1
                
            await asyncio.sleep(0.05) # Rate limit safety
            
        await b1_bot.session.close()
        logger.info(f"[BROADCAST CREDITS] Finished: {success} delivered, {failed} failed.")
        
        # Send confirmation to master admin
        await bot.send_message(
            MASTER_ADMIN_ID, 
            f"✅ <b>BROADCAST COMPLETE</b>\n\n💰 <b>Credits:</b> +{pts}\n👥 <b>Success:</b> {success} users\n❌ <b>Failed:</b> {failed} users",
            parse_mode="HTML"
        )
    except Exception as e:
        logger.error(f"[BROADCAST CREDITS] Error: {e}")


@router.message(F.text == "👥 BROADCAST CREDITS (VAULT)")
async def econ_bc_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "broadcast_credits"): return
    
    # Get active vault members count
    vault_count = db["bot1_user_verification"].count_documents({"vault_joined": True})
    
    await state.set_state(EconomyStates.waiting_for_bc_msg)
    await message.answer(
        f"📣 **BROADCAST CREDITS  —  Step 1 / 2**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 **Active Vault Members:** `{vault_count}` users\n\n"
        f"Enter the message you want to broadcast to these vault members.\n"
        f"_(HTML format is supported)_\n\n"
        f"Type ❌ CANCEL to abort.",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="Markdown"
    )


@router.message(EconomyStates.waiting_for_bc_msg, ~F.text.startswith("/"))
async def econ_bc_msg(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    
    await state.update_data(bc_msg=message.text)
    await state.set_state(EconomyStates.waiting_for_bc_amt)
    await message.answer(
        "💰 **CREDIT AMOUNT  —  Step 2 / 2**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "How many credits should be awarded to each user? (Enter a number)",
        parse_mode="Markdown"
    )


@router.message(EconomyStates.waiting_for_bc_amt, ~F.text.startswith("/"))
async def econ_bc_amt(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
        
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("❌ Please enter a valid positive number.")
        
    pts = int(message.text.strip())
    data = await state.get_data()
    msg_text = data.get("bc_msg", "")
    
    await state.update_data(bc_amt=pts)
    await state.set_state(EconomyStates.confirm_bc)
    
    preview = f"{msg_text}\n\n🎁 <b>+{pts} MSA Credits</b> have been added to your balance!"
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM BROADCAST")], 
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await message.answer(
        f"<b>PREVIEW OF MESSAGE:</b>\n\n{preview}\n\nDo you want to send this to ALL verified Vault users and give them <b>{pts} credits</b>?",
        reply_markup=kb,
        parse_mode="HTML"
    )


@router.message(EconomyStates.confirm_bc, ~F.text.startswith("/"))
async def econ_bc_confirm(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("Broadcast cancelled.", reply_markup=get_economy_menu_kb())
        
    if message.text == "✅ CONFIRM BROADCAST":
        data = await state.get_data()
        pts = data.get("bc_amt", 0)
        msg_text = data.get("bc_msg", "")
        
        await message.answer("🚀 Broadcast started! This runs securely in the background.", reply_markup=get_economy_menu_kb())
        await state.clear()
        
        asyncio.create_task(_process_credit_broadcast(msg_text, pts))


@router.message(F.text == "ℹ️ INFO USER")
async def econ_info_user_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "info_user"): return
    await state.set_state(EconomyStates.waiting_for_info_id)
    await message.answer(
        "ℹ️ **USER INFO**\n\n"
        "Enter the User ID or MSA ID of the user you want to check:\n"
        "Type ❌ CANCEL to abort.",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="Markdown"
    )


@router.message(EconomyStates.waiting_for_info_id, ~F.text.startswith("/"))
async def econ_info_user_id(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    
    uid_str = message.text.strip().upper()
    if uid_str.startswith("MSA"):
        msa_doc = db["bot1_msa_ids"].find_one({"msa_id": uid_str})
        if not msa_doc:
            return await message.answer(f"❌ MSA ID `{uid_str}` not found.")
        uid = msa_doc["user_id"]
        msa_id = uid_str
    else:
        if not uid_str.isdigit():
            return await message.answer("❌ Please enter a valid numerical User ID or MSA ID.")
        uid = int(uid_str)
        msa_doc = db["bot1_msa_ids"].find_one({"user_id": uid})
        msa_id = msa_doc["msa_id"] if msa_doc else "Unknown"
    
    user_doc = db["bot1_user_verification"].find_one({"user_id": uid})
    if not user_doc:
        return await message.answer(f"❌ User `{uid}` not found in the vault.", parse_mode="Markdown")
    
    credits_doc = db["bot1_msa_credits"].find_one({"user_id": uid})
    curr_credits = credits_doc.get("balance", 0) if credits_doc else 0
    
    ledger = credits_doc.get("ledger", []) if credits_doc else []
    
    source_totals = {}
    total_earned = 0
    for entry in ledger:
        pts = entry.get("pts", 0)
        reason = entry.get("reason", "Unknown").strip()
        if pts > 0:
            total_earned += pts
            source_totals[reason] = source_totals.get(reason, 0) + pts
            
    source_text = "\n".join([f"  • {reason}: `{pts}` pts" for reason, pts in source_totals.items()])
    if not source_text:
        source_text = "  • _No earnings recorded_"
        
    purchased = credits_doc.get("purchased_items", []) if credits_doc else []
    
    await state.clear()
    await message.answer(
        f"ℹ️ **USER CREDIT INFO**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 **Name:** `{user_doc.get('first_name', 'Unknown')}`\n"
        f"🆔 **User ID:** `{uid}`\n"
        f"🏷️ **MSA ID:** `{msa_id}`\n\n"
        f"💰 **Current Balance:** `{curr_credits}` pts\n"
        f"📈 **Total Earned:** `{total_earned}` pts\n\n"
        f"**Earnings Breakdown:**\n"
        f"{source_text}\n\n"
        f"🛒 **Purchased Items:** `{len(purchased)}` items\n",
        reply_markup=get_economy_menu_kb(),
        parse_mode="Markdown"
    )


@router.message(F.text == "🎯 TARGET SPECIFIC USER")
async def econ_target_user_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "target_user"): return
    await state.set_state(EconomyStates.waiting_for_target_id)
    await message.answer(
        "🎯 **TARGET SPECIFIC USER**\n\n"
        "Enter the User ID or MSA ID of the user you want to manage:\n"
        "Type ❌ CANCEL to abort.",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
        parse_mode="Markdown"
    )


@router.message(EconomyStates.waiting_for_target_id, ~F.text.startswith("/"))
async def econ_target_user_id(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    
    uid_str = message.text.strip().upper()
    if uid_str.startswith("MSA"):
        msa_doc = db["bot1_msa_ids"].find_one({"msa_id": uid_str})
        if not msa_doc:
            return await message.answer(f"❌ MSA ID `{uid_str}` not found.")
        uid = msa_doc["user_id"]
    else:
        if not uid_str.isdigit():
            return await message.answer("❌ Please enter a valid numerical User ID or MSA ID.")
        uid = int(uid_str)
    
    user_doc = db["bot1_user_verification"].find_one({"user_id": uid})
    if not user_doc:
        return await message.answer(f"❌ User `{uid}` not found in the vault.", parse_mode="Markdown")
    
    credits_doc = db["bot1_msa_credits"].find_one({"user_id": uid})
    curr_credits = credits_doc.get("balance", 0) if credits_doc else 0
    
    await state.update_data(target_uid=uid, curr_credits=curr_credits)
    await state.set_state(EconomyStates.waiting_for_target_action_amt)
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="➕ ADD CREDITS"), KeyboardButton(text="➖ CUT CREDITS")],
        [KeyboardButton(text="✂️ SET CREDITS EXACTLY")],
        [KeyboardButton(text="⬅️ BACK TO ECONOMY")]
    ], resize_keyboard=True)
    
    await message.answer(
        f"👤 **USER TARGETED**\n"
        f"Name: `{user_doc.get('first_name', 'Unknown')}`\n"
        f"ID: `{uid}`\n"
        f"Current Credits: `{curr_credits}`\n\n"
        "Select an action to perform, or tap a button to proceed:",
        reply_markup=kb,
        parse_mode="Markdown"
    )


@router.message(EconomyStates.waiting_for_target_action_amt, ~F.text.startswith("/"))
async def econ_target_action_select(message: types.Message, state: FSMContext):
    text = message.text
    if text == "⬅️ BACK TO ECONOMY":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
    
    data = await state.get_data()
    _ = data["target_uid"]
    
    if text in ["➕ ADD CREDITS", "➖ CUT CREDITS", "✂️ SET CREDITS EXACTLY"]:
        await state.update_data(action_type=text)
        await state.set_state(EconomyStates.waiting_for_target_amount_input)
        
        await message.answer(
            f"Enter the amount for **{text}**:\n"
            "Type ❌ CANCEL to abort.",
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True),
            parse_mode="Markdown"
        )
    else:
        await message.answer("⚠️ Please select an action from the menu.")


@router.message(EconomyStates.waiting_for_target_amount_input, ~F.text.startswith("/"))
async def econ_target_action_amt(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer(_econ_text(get_economy_settings_doc()), reply_markup=get_economy_menu_kb(), parse_mode="Markdown")
        
    amt = message.text.strip()
    if not amt.lstrip('-').isdigit():
        return await message.answer("❌ Please enter a valid number.")
    amt = int(amt)
    
    data = await state.get_data()
    uid = data["target_uid"]
    action_type = data["action_type"]
    
    if action_type == "➕ ADD CREDITS":
        db["bot1_msa_credits"].update_one({"user_id": uid}, {"$inc": {"balance": amt}, "$set": {"last_updated": datetime.now()}}, upsert=True)
    elif action_type == "➖ CUT CREDITS":
        db["bot1_msa_credits"].update_one({"user_id": uid}, {"$inc": {"balance": -amt}, "$set": {"last_updated": datetime.now()}}, upsert=True)
    elif action_type == "✂️ SET CREDITS EXACTLY":
        db["bot1_msa_credits"].update_one({"user_id": uid}, {"$set": {"balance": amt, "last_updated": datetime.now()}}, upsert=True)
        
    new_doc = db["bot1_msa_credits"].find_one({"user_id": uid})
    new_bal = new_doc.get("balance", 0) if new_doc else 0
    
    await state.clear()
    await message.answer(
        f"✅ **USER CREDITS UPDATED**\n\n"
        f"User ID: `{uid}`\n"
        f"Action: `{action_type}` (Amt: {amt})\n"
        f"New Balance: `{new_bal}`",
        reply_markup=get_economy_menu_kb(),
        parse_mode="Markdown"
    )


async def _build_top_content_report(page: int = 0) -> tuple:
    """Build paginated Top Content report page with clean HTML and inline navigation buttons."""
    all_pdfs = list(col_pdfs.find(
        {},
        {"name": 1, "index": 1, "msa_code": 1, "clicks": 1, "ig_start_clicks": 1,
         "yt_start_clicks": 1, "affiliate_clicks": 1, "yt_code_clicks": 1, "last_clicked_at": 1}
    ))
    for p in all_pdfs:
        p["total_clicks"] = (
            p.get("clicks", 0) +
            p.get("ig_start_clicks", 0) +
            p.get("yt_start_clicks", 0) +
            p.get("affiliate_clicks", 0) +
            p.get("yt_code_clicks", 0)
        )
    top_pdfs  = sorted(all_pdfs, key=lambda x: x["total_clicks"], reverse=True)
    zero_pdfs = [p for p in all_pdfs if p["total_clicks"] == 0]

    all_ig = list(col_ig_content.find({}, {"name": 1, "cc_number": 1, "ig_cc_clicks": 1}))
    top_ig = sorted(all_ig, key=lambda x: x.get("ig_cc_clicks", 0), reverse=True)

    grand_total_pdf_clicks = sum(p["total_clicks"] for p in all_pdfs)
    grand_total_ig_clicks  = sum(i.get("ig_cc_clicks", 0) for i in all_ig)

    TOTAL_PAGES = 3
    page = max(0, min(page, TOTAL_PAGES - 1))

    if page == 0:
        # Page 1: Aggregates + Top PDFs
        pdf_lines = []
        for i, p in enumerate(top_pdfs[:5], 1):
            code = p.get("msa_code") or f"PDF#{p.get('index')}"
            last_ts = p.get("last_clicked_at")
            last_str = last_ts.strftime("%b %d") if hasattr(last_ts, "strftime") else "Never"
            name_clean = _html.escape(str(p.get('name', 'PDF'))[:30])
            pdf_lines.append(
                f"{i}. <b>{name_clean}</b> (<code>{code}</code>)\n"
                f"   👆 Clicks: <b>{p['total_clicks']:,}</b> | Active: {last_str}"
            )
        report = (
            f"🔥 <b>CONTENT PERFORMANCE — Page 1/3</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📊 <b>Grand Aggregates:</b>\n"
            f"  • Total PDF Clicks: <b>{grand_total_pdf_clicks:,}</b> ({len(all_pdfs)} PDFs)\n"
            f"  • Total IG Clicks: <b>{grand_total_ig_clicks:,}</b> ({len(all_ig)} items)\n"
            f"  • Dead Content: <b>{len(zero_pdfs)}</b> PDFs with 0 clicks\n\n"
            f"🏆 <b>Top 5 PDFs:</b>\n" +
            ("\n\n".join(pdf_lines) if pdf_lines else "  <i>No PDF activity recorded</i>") +
            "\n\n<i>Live data · MSANodeDB</i>"
        )
    elif page == 1:
        # Page 2: Top IG Content (5 items max, truncated names)
        ig_lines = []
        for i, ig in enumerate(top_ig[:5], 1):
            name_clean = _html.escape(str(ig.get('name', 'IG'))[:30])
            ig_lines.append(
                f"{i}. <b>{name_clean}</b> (CC{ig.get('cc_number')})\n"
                f"   📸 Clicks: <b>{ig.get('ig_cc_clicks', 0):,}</b>"
            )
        report = (
            f"📸 <b>INSTAGRAM CONTENT — Page 2/3</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📊 Total IG Items: <b>{len(all_ig)}</b>\n"
            f"👆 Total IG Clicks: <b>{grand_total_ig_clicks:,}</b>\n\n"
            f"🏆 <b>Top IG Items:</b>\n" +
            ("\n\n".join(ig_lines) if ig_lines else "  <i>No IG activity recorded</i>") +
            "\n\n<i>Live data · MSANodeDB</i>"
        )
    else:
        # Page 3: Dead Content Scanner (5 items max)
        dead_lines = []
        for i, p in enumerate(zero_pdfs[:5], 1):
            code = p.get("msa_code") or f"PDF#{p.get('index')}"
            name_clean = _html.escape(str(p.get('name', 'PDF'))[:30])
            dead_lines.append(f"{i}. <b>{name_clean}</b> (<code>{code}</code>)")
        report = (
            f"⚠️ <b>ZERO-CLICK DEAD CONTENT — Page 3/3</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📉 <b>{len(zero_pdfs)} PDFs</b> have 0 clicks in last 30 days.\n\n" +
            ("\n".join(dead_lines) if dead_lines else "  🎉 <i>No dead content! All PDFs are active.</i>") +
            "\n\n<i>Consider revising or replacing these items.</i>"
        )

    if len(report) > 3500:
        report = report[:3500] + "\n\n<i>... [content truncated]</i>"

    # Build Inline Keyboard
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b3_top_pg:{page-1}"))
    nav_row.append(InlineKeyboardButton(text=f"📄 {page+1}/{TOTAL_PAGES}", callback_data="b3_top_noop"))
    if page < TOTAL_PAGES - 1:
        nav_row.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b3_top_pg:{page+1}"))

    markup = InlineKeyboardMarkup(inline_keyboard=[nav_row])
    return report, markup


@router.message(F.text.in_({"🔥 TOP CONTENT", "📊 CONTENT PERFORMANCE"}))
async def content_performance_dashboard_handler(message: types.Message):
    """F1: Show interactive paginated Top Content Dashboard."""
    if not await check_authorization(message, "Content Performance", "can_analytics"): return
    loading = await message.answer("📊 Compiling content metrics...")
    try:
        report, markup = await _build_top_content_report(0)
        try: await loading.delete()
        except Exception: pass
        await message.answer(report, parse_mode="HTML", reply_markup=markup)
    except Exception as _e:
        await message.answer(f"❌ Error: {_html.escape(str(_e))}", reply_markup=get_analytics_menu(), parse_mode="HTML")


@router.callback_query(F.data.startswith("b3_top_pg:"))
async def b3_top_content_page_cb(callback: types.CallbackQuery):
    """F1 Callback: Navigate pages in Top Content report."""
    try:
        page = int(callback.data.split(":")[1])
        report, markup = await _build_top_content_report(page)
        await callback.message.edit_text(report, parse_mode="HTML", reply_markup=markup)
    except Exception as _e:
        logger.error(f"[TOP_CONTENT_CB] Error on page navigation: {_e}")
        await callback.answer("Unable to update page", show_alert=True)
    await callback.answer()


@router.callback_query(F.data == "b3_top_noop")
async def b3_top_noop_cb(callback: types.CallbackQuery):
    await callback.answer()


_AFF_PAGE_SIZE = 5


async def _build_affiliate_report(page: int = 0) -> tuple:
    """Build paginated Affiliate Analytics report page with inline navigation buttons."""
    pdfs_with_aff = list(col_pdfs.find(
        {"affiliate_link": {"$nin": [None, ""]}},
        {"name": 1, "index": 1, "msa_code": 1, "affiliate_link": 1, "affiliate_clicks": 1, "last_affiliate_click": 1}
    ))
    ig_with_aff = list(col_ig_content.find(
        {"affiliate_link": {"$nin": [None, ""]}},
        {"name": 1, "cc_number": 1, "affiliate_link": 1, "ig_cc_clicks": 1}
    ))

    all_items = []
    for p in pdfs_with_aff:
        all_items.append({
            "type": "PDF",
            "name": p.get("name", "PDF"),
            "code": p.get("msa_code") or f"PDF#{p.get('index')}",
            "url": p.get("affiliate_link", ""),
            "clicks": p.get("affiliate_clicks", 0),
            "last_click": p.get("last_affiliate_click"),
        })
    for i in ig_with_aff:
        all_items.append({
            "type": "IG",
            "name": i.get("name", "IG"),
            "code": f"CC{i.get('cc_number')}",
            "url": i.get("affiliate_link", ""),
            "clicks": i.get("ig_cc_clicks", 0),
            "last_click": None,
        })

    ranked = sorted(all_items, key=lambda x: x["clicks"], reverse=True)
    total_aff_clicks = sum(x["clicks"] for x in ranked)
    total_pages = max(1, (len(ranked) + _AFF_PAGE_SIZE - 1) // _AFF_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    start = page * _AFF_PAGE_SIZE
    chunk = ranked[start: start + _AFF_PAGE_SIZE]

    lines = []
    for idx, item in enumerate(chunk, start + 1):
        ts = item["last_click"]
        ts_str = ts.strftime("%b %d %I:%M %p") if hasattr(ts, "strftime") else "N/A"
        url_raw = str(item.get("url", ""))
        url_short = url_raw[:25] + "..." if len(url_raw) > 25 else url_raw
        name_clean = _html.escape(str(item.get('name', 'Item'))[:25])
        lines.append(
            f"{idx}. [{item['type']}] <b>{name_clean}</b> (<code>{item['code']}</code>)\n"
            f"   💰 Clicks: <b>{item['clicks']:,}</b> | Last: {ts_str}\n"
            f"   🔗 <code>{_html.escape(url_short)}</code>"
        )

    report = (
        f"💰 <b>AFFILIATE ANALYTICS — Page {page + 1}/{total_pages}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📈 Total Clicks: <b>{total_aff_clicks:,}</b> across <b>{len(ranked)}</b> links\n\n" +
        ("\n\n".join(lines) if lines else "<i>No affiliate links configured yet.</i>") +
        "\n\n━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>Ranked by click volume · MSANodeDB</i>"
    )

    if len(report) > 3500:
        report = report[:3500] + "\n\n<i>... [content truncated]</i>"

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b3_aff_pg:{page-1}"))
    nav_row.append(InlineKeyboardButton(text=f"📄 {page+1}/{total_pages}", callback_data="b3_aff_noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b3_aff_pg:{page+1}"))

    markup = InlineKeyboardMarkup(inline_keyboard=[nav_row])
    return report, markup


@router.message(F.text.in_({"💰 AFFILIATE REPORT", "💸 AFFILIATE ANALYTICS"}))
async def affiliate_analytics_dashboard_handler(message: types.Message):
    """F2: Show interactive paginated Affiliate Analytics report."""
    if not await check_authorization(message, "Affiliate Report", "can_analytics"): return
    loading = await message.answer("💰 Compiling affiliate link analytics...")
    try:
        report, markup = await _build_affiliate_report(0)
        try: await loading.delete()
        except Exception: pass
        await message.answer(report, parse_mode="HTML", reply_markup=markup)
    except Exception as _e:
        await message.answer(f"❌ Error: {_html.escape(str(_e))}", reply_markup=get_analytics_menu(), parse_mode="HTML")


@router.callback_query(F.data.startswith("b3_aff_pg:"))
async def b3_aff_report_page_cb(callback: types.CallbackQuery):
    """F2 Callback: Navigate pages in Affiliate Analytics report."""
    try:
        page = int(callback.data.split(":")[1])
        report, markup = await _build_affiliate_report(page)
        await callback.message.edit_text(report, parse_mode="HTML", reply_markup=markup)
    except Exception as _e:
        await callback.answer(f"Error: {_e}", show_alert=True)
    await callback.answer()


@router.callback_query(F.data == "b3_aff_noop")
async def b3_aff_noop_cb(callback: types.CallbackQuery):
    await callback.answer()


async def reward_pool_health_scheduler():
    """
    F3: Checks bot3_rewards pool periodically.
    Only alerts if the reward pool is actively used (0 < count < 5) and enforces a
    MongoDB-persisted 7-day cooldown so restarts NEVER spam the owner.
    """
    from bot3.config import _IS_TEST_ENV
    if _IS_TEST_ENV:
        return
    await asyncio.sleep(300)  # 5 min warm-up after boot
    while True:
        try:
            pool_count = col_rewards.count_documents({})
            if 0 < pool_count < 5:
                last_doc = col_settings.find_one({"key": "reward_pool_last_alert_at"})
                last_at = last_doc.get("value") if last_doc else None
                now = now_local()
                should_alert = True
                if last_at and hasattr(last_at, "year"):
                    if (now - last_at).total_seconds() < 7 * 86400:
                        should_alert = False
                if should_alert:
                    warn_msg = (
                        f"🚨 <b>REWARD POOL RUNNING LOW</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"⚠️ Only <b>{pool_count}</b> referral reward item(s) remain in <code>bot3_rewards</code>!\n\n"
                        f"<b>Action Required:</b> Go to Bot 3 → 🎁 REWARD → Add new rewards when ready.\n"
                        f"<i>(Next reminder in 7 days if still below 5.)</i>"
                    )
                    for admin_target in {MASTER_ADMIN_ID, OWNER_ID}:
                        if admin_target and admin_target != 0:
                            try:
                                await bot.send_message(admin_target, warn_msg, parse_mode="HTML")
                                await asyncio.sleep(0.5)
                            except Exception:
                                pass
                    col_settings.update_one(
                        {"key": "reward_pool_last_alert_at"},
                        {"$set": {"key": "reward_pool_last_alert_at", "value": now}},
                        upsert=True,
                    )
        except asyncio.CancelledError:
            break
        except Exception as _re:
            logger.error(f"[REWARD_HEALTH] Error: {_re}")
        await asyncio.sleep(21600)  # Check every 6 hours (7-day alert cooldown)


def check_store_stock_available(item: dict) -> tuple:
    """
    F4: Check if a store item is in stock.
    Returns (is_available: bool, remaining_stock_str: str).
    """
    max_stock = item.get("max_stock")
    purchases = item.get("purchase_count", 0)
    if max_stock is None or max_stock == 0:
        return True, "∞ Unlimited"
    remaining = max(0, max_stock - purchases)
    if remaining <= 0:
        return False, "0 (SOLD OUT)"
    return True, f"{remaining}/{max_stock} remaining"


def increment_store_item_purchase(item_id: str) -> None:
    """F4: Increment purchase_count for a store item upon confirmed purchase."""
    try:
        col_store_items.update_one({"item_id": item_id}, {"$inc": {"purchase_count": 1}})
    except Exception as _e:
        logger.error(f"[STORE_STOCK] Failed to increment purchase_count for {item_id}: {_e}")


async def content_drop_scheduler():
    """
    F5: Polls bot3_pdfs & bot3_ig_content every 60 seconds.
    Flips active=True when go_live_at <= now() for scheduled items.
    Sends confirmation DM to Master Admin.
    """
    await asyncio.sleep(30)
    while True:
        try:
            now = now_local()

            # Scheduled PDFs
            due_pdfs = list(col_pdfs.find(
                {"is_scheduled": True, "go_live_at": {"$lte": now}},
                {"_id": 1, "name": 1, "msa_code": 1, "index": 1}
            ))
            for pdf in due_pdfs:
                # Conditional flip: only the instance that actually releases it sends the alert
                if col_pdfs.update_one(
                    {"_id": pdf["_id"], "is_scheduled": True},
                    {"$set": {"active": True, "is_scheduled": False, "released_at": now}}
                ).modified_count == 0:
                    continue
                code = pdf.get("msa_code") or f"PDF#{pdf.get('index')}"
                alert_text = (
                    f"🚀 <b>SCHEDULED CONTENT DROP LIVE!</b>\n\n"
                    f"📄 PDF <b>{_html.escape(pdf.get('name', 'PDF'))}</b> (<code>{_html.escape(str(code))}</code>) is now live!\n"
                    f"Users can now access it via Search Code."
                )
                if MASTER_ADMIN_ID:
                    try: await bot.send_message(MASTER_ADMIN_ID, alert_text, parse_mode="HTML")
                    except Exception: pass

            # Scheduled IG Items
            due_ig = list(col_ig_content.find(
                {"is_scheduled": True, "go_live_at": {"$lte": now}},
                {"_id": 1, "name": 1, "cc_number": 1}
            ))
            for ig in due_ig:
                if col_ig_content.update_one(
                    {"_id": ig["_id"], "is_scheduled": True},
                    {"$set": {"active": True, "is_scheduled": False, "released_at": now}}
                ).modified_count == 0:
                    continue
                alert_text = (
                    f"🚀 <b>SCHEDULED IG DROP LIVE!</b>\n\n"
                    f"📸 IG Item <b>{_html.escape(ig.get('name', 'IG'))}</b> (CC{ig.get('cc_number')}) is now live!"
                )
                if MASTER_ADMIN_ID:
                    try: await bot.send_message(MASTER_ADMIN_ID, alert_text, parse_mode="HTML")
                    except Exception: pass

        except asyncio.CancelledError:
            break
        except Exception as _ce:
            logger.error(f"[CONTENT_DROP] Error: {_ce}")
        await asyncio.sleep(60)


async def store_item_cleanup_scheduler():
    """
    F6: Polls bot3_store_items every 1 hour.
    Deactivates store items where expires_at <= now() and active != False.
    Alerts Master Admin on expiration.
    """
    await asyncio.sleep(120)
    while True:
        try:
            now = now_local()
            expired_items = list(col_store_items.find(
                {"expires_at": {"$lte": now}, "active": {"$ne": False}},
                {"_id": 1, "item_id": 1, "name": 1, "expires_at": 1}
            ))
            for item in expired_items:
                if col_store_items.update_one(
                    {"_id": item["_id"], "active": {"$ne": False}},
                    {"$set": {"active": False, "deactivated_reason": "EXPIRED"}}
                ).modified_count == 0:
                    continue
                alert_msg = (
                    f"⏳ <b>STORE ITEM EXPIRED</b>\n\n"
                    f"🛒 Item <b>{_html.escape(item.get('name', 'Item'))}</b> (ID: <code>{item.get('item_id')}</code>) "
                    f"has reached its expiration date and was auto-deactivated from the Vault Shop."
                )
                if MASTER_ADMIN_ID:
                    try: await bot.send_message(MASTER_ADMIN_ID, alert_msg, parse_mode="HTML")
                    except Exception: pass
        except asyncio.CancelledError:
            break
        except Exception as _se:
            logger.error(f"[STORE_CLEANUP] Error: {_se}")
        await asyncio.sleep(3600)


@router.message(Command("tag"))
@router.message(F.text.startswith("🏷️ TAG SEARCH"))
async def tag_search_handler(message: types.Message):
    """
    F7: Search PDFs and IG content by tag (e.g. /tag discord or 🏷️ TAG SEARCH).
    """
    if not await check_authorization(message, "Tag Search", "can_search"): return
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        # Show tag overview
        all_pdfs = list(col_pdfs.find({"tags": {"$exists": True, "$ne": []}}, {"tags": 1}))
        tag_counts = {}
        for p in all_pdfs:
            for t in p.get("tags", []):
                t_clean = t.strip().lower()
                tag_counts[t_clean] = tag_counts.get(t_clean, 0) + 1

        lines = [f"  • <code>{t}</code> ({cnt} PDFs)" for t, cnt in sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)]
        await message.answer(
            "🏷️ <b>CONTENT TAG SEARCH</b>\n\n"
            "Type <code>/tag &lt;tag_name&gt;</code> to filter content by tag.\n\n"
            "<b>Available Tags:</b>\n" +
            ("\n".join(lines) if lines else "  <i>No tagged content yet. Add tags when creating/editing PDFs.</i>"),
            parse_mode="HTML"
        )
        return

    tag_query = args[1].strip().lower()
    matching_pdfs = list(col_pdfs.find(
        {"tags": {"$regex": f"^{re.escape(tag_query)}$", "$options": "i"}},
        {"name": 1, "msa_code": 1, "index": 1, "clicks": 1}
    ).limit(20))

    if not matching_pdfs:
        await message.answer(f"❌ No content found matching tag: <code>{_html.escape(tag_query)}</code>", parse_mode="HTML")
        return

    res_lines = []
    for p in matching_pdfs:
        code = p.get("msa_code") or f"PDF#{p.get('index')}"
        res_lines.append(f"• <b>{_html.escape(p.get('name', 'PDF'))}</b> (<code>{code}</code>)")
    await message.answer(
        f"🏷️ <b>Content Tagged '<code>{_html.escape(tag_query)}</code>'</b> ({len(matching_pdfs)} items):\n\n" +
        "\n".join(res_lines),
        parse_mode="HTML"
    )

