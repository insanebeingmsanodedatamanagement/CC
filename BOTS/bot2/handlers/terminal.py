"""Bot 2 module: `bot2.handlers.terminal`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup

from bot2.config import MONGO_DB_NAME, now_local
from bot2.database import col_banned_users, col_bot2_backups, col_broadcasts, col_cleanup_backups, col_cleanup_logs, col_msa_ids, col_support_tickets, col_suspended_features, col_user_tracking, col_user_verification
from bot2.services.core_services import MAX_LOGS, _ADMIN_OV_NEXT, _ADMIN_OV_PREV, _html_escape, _send_admin_overview_page, bot2_health, col_live_logs, get_main_menu, get_mongo_storage_stats, get_terminal_logs, has_permission, log_action

router = Router(name="bot2_terminal")

@router.message(F.text == "🖥️ TERMINAL")
async def terminal_handler(message: types.Message, state: FSMContext):
    """Terminal - Shows live logs with Bot 1/10 selection"""
    # Log to console and memory
    log_action("🖥️ TERMINAL ACCESS", message.from_user.id, "Admin opened live terminal", "bot2")
    
    try:
        # Show view selection with reply keyboard
        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🖥️ BOT 1 LOGS"), KeyboardButton(text="🖥️ BOT 2 LOGS")],
                [KeyboardButton(text="⬅️ MAIN MENU")]
            ],
            resize_keyboard=True
        )
        
        await message.answer(
            "<b>🖥️ LIVE TERMINAL</b>\n\n"
            "Select which bot logs to view:\n\n"
            "🖥️ <b>Bot 1 Logs</b> - User interactions & content\n"
            "🖥️ <b>Bot 2 Logs</b> - Admin actions & management\n\n"
            f"<i>💡 Tracking last {MAX_LOGS} actions per bot</i>",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        
    except Exception as e:
        error_msg = str(e).replace('<', '&lt;').replace('>', '&gt;')
        await message.answer(
            f"<b>❌ TERMINAL ERROR</b>\n\n{error_msg}",
            parse_mode="HTML"
        )


@router.message(F.text.in_({"🖥️ BOT 1 LOGS", "🔄 REFRESH BOT 1"}))
async def view_bot1_logs(message: types.Message, state: FSMContext):
    """Show Bot 1 live logs — 12h AM/PM with date, user ID, name, channel"""
    log_action("CMD", message.from_user.id, "Opened Bot 1 Terminal", "bot2",
               user_name=message.from_user.full_name or "")
    try:
        logs_text = get_terminal_logs(bot="bot1", limit=50)
        now_str     = now_local().strftime("%b %d, %Y  %I:%M:%S %p")
        user        = message.from_user
        user_name   = user.full_name or str(user.id)
        username    = f"@{user.username}" if user.username else f"ID:{user.id}"
        uptime_b2   = now_local() - bot2_health["bot_start_time"]
        h2, m2      = int(uptime_b2.total_seconds() // 3600), int((uptime_b2.total_seconds() % 3600) // 60)
        started_str = bot2_health["bot_start_time"].strftime("%b %d, %Y  %I:%M:%S %p")
        log_count   = col_live_logs.count_documents({"bot": "bot1"}) if col_live_logs is not None else 0

        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔄 REFRESH BOT 1"), KeyboardButton(text="⬅️ RETURN TO MENU")]
            ],
            resize_keyboard=True
        )
        header = (
            f"<b>🖥️ BOT 1 — LIVE TERMINAL</b>\n"
            f"<code>"
            f"Refreshed by : {_html_escape(user_name)} ({_html_escape(username)})\n"
            f"User ID      : {user.id}\n"
            f"Time         : {now_str}\n"
            f"Bot 2 Started: {started_str}\n"
            f"Bot 2 Uptime : {h2}h {m2}m\n"
            f"DB Log Count : {log_count} entries\n"
            f"Format       : [Date  Time] [Name|ID|Channel] Action &gt; Detail\n"
            f"{'━'*42}\n"
            f"</code>"
        )
        await message.answer(
            header + f"<pre>{logs_text}</pre>",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception as e:
        await message.answer(f"Error: {e}")


@router.message(F.text.in_({"🖥️ BOT 2 LOGS", "🔄 REFRESH BOT 2"}))
async def view_bot2_logs(message: types.Message, state: FSMContext):
    """Show Bot 2 live logs — 12h AM/PM with date, user ID, name, channel"""
    log_action("CMD", message.from_user.id, "Opened Bot 2 Terminal", "bot2",
               user_name=message.from_user.full_name or "")
    try:
        logs_text   = get_terminal_logs(bot="bot2", limit=50)
        now_str     = now_local().strftime("%b %d, %Y  %I:%M:%S %p")
        user        = message.from_user
        user_name   = user.full_name or str(user.id)
        username    = f"@{user.username}" if user.username else f"ID:{user.id}"
        uptime_b2   = now_local() - bot2_health["bot_start_time"]
        h2, m2      = int(uptime_b2.total_seconds() // 3600), int((uptime_b2.total_seconds() % 3600) // 60)
        started_str = bot2_health["bot_start_time"].strftime("%b %d, %Y  %I:%M:%S %p")
        log_count   = col_live_logs.count_documents({"bot": "bot2"}) if col_live_logs is not None else 0

        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔄 REFRESH BOT 2"), KeyboardButton(text="⬅️ RETURN TO MENU")]
            ],
            resize_keyboard=True
        )
        header = (
            f"<b>🖥️ BOT 2 — LIVE TERMINAL</b>\n"
            f"<code>"
            f"Refreshed by : {_html_escape(user_name)} ({_html_escape(username)})\n"
            f"User ID      : {user.id}\n"
            f"Time         : {now_str}\n"
            f"Bot 2 Started: {started_str}\n"
            f"Bot 2 Uptime : {h2}h {m2}m\n"
            f"DB Log Count : {log_count} entries\n"
            f"Format       : [Date  Time] [Name|ID|Channel] Action &gt; Detail\n"
            f"{'━'*42}\n"
            f"</code>"
        )
        await message.answer(
            header + f"<pre>{logs_text}</pre>",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception as e:
        await message.answer(f"Error: {e}")


@router.message(F.text.in_({"📚 BOT 3 LOGS", "🔄 REFRESH BOT 3"}))
async def view_bot3_logs_redirect(message: types.Message, state: FSMContext):
    """Bot 3 logs are in Bot 3's own terminal — redirect notice."""
    await message.answer(
        "<b>📚 BOT 3 LOGS</b>\n\n"
        "Bot 3 has its own terminal inside the Bot 3 admin panel.\n"
        "Open Bot 3 and go to <b>🖥️ TERMINAL</b> to view its live logs.\n\n"
        "<i>Bot 2 terminal shows only Bot 1 &amp; Bot 2 actions.</i>",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ RETURN TO MENU")]],
            resize_keyboard=True
        )
    )


@router.message(F.text == "⬅️ RETURN TO MENU")
async def back_to_terminal_menu(message: types.Message, state: FSMContext):
    """Return to main terminal menu"""
    # Call the original terminal handler
    await terminal_handler(message, state)


@router.callback_query(F.data == "terminal_bot1")
async def terminal_bot1_view(callback: types.CallbackQuery, state: FSMContext):
    """Show Bot 1 terminal view"""
    log_action("📱 BOT 1 TERMINAL", callback.from_user.id, "Viewing Bot 1 statistics")
    
    try:
        await callback.message.edit_text(
            "<b>📱 BOT 1 TERMINAL</b>\n\n"
            "⏳ Fetching live Bot 1 data...\n"
            "📊 Analyzing collections...",
            parse_mode="HTML"
        )
        
        # Get counts from all Bot 1 collections
        user_verification_count = col_user_verification.count_documents({})
        msa_ids_count = col_msa_ids.count_documents({})
        support_tickets_count = col_support_tickets.count_documents({})
        banned_users_count = col_banned_users.count_documents({})
        suspended_features_count = col_suspended_features.count_documents({})

        # MongoDB storage stats for both terminal views
        _st = get_mongo_storage_stats()
        if _st["ok"]:
            _storage_line = (
                f"$ mongodb_storage --live\n"
                f"Atlas Storage        : [{_st['bar']}]\n"
                f"Used / Cap           : {_st['used_mb']:.1f}MB / {_st['cap_mb']:.0f}MB  ({_st['pct']:.1f}%)\n"
                f"Status               : {_st['risk_icon']} {_st['risk_label']}\n"
                f"Breakdown            : data={_st['data_mb']:.1f}MB  idx={_st['index_mb']:.1f}MB\n"
            )
        else:
            _storage_line = f"$ mongodb_storage --live\nStorage check: unavailable ({_st.get('error','')})\n"
        suspended_features_count = col_suspended_features.count_documents({})
        
        # Calculate total
        total_records = (
            banned_users_count + suspended_features_count
        )
        
        # Get Bot 2 collections stats
        bot2_broadcasts_count = col_broadcasts.count_documents({})
        bot2_user_tracking_count = col_user_tracking.count_documents({})
        bot2_backups_count = col_bot2_backups.count_documents({})
        cleanup_backups_count = col_cleanup_backups.count_documents({})
        cleanup_logs_count = col_cleanup_logs.count_documents({})
        
        # Get support ticket stats
        open_tickets = col_support_tickets.count_documents({"status": "open"})
        resolved_tickets = col_support_tickets.count_documents({"status": "resolved"})
        
        # Viewer info
        _viewer      = callback.from_user
        _viewer_name = _viewer.full_name or str(_viewer.id)
        _viewer_un   = f"@{_viewer.username}" if _viewer.username else f"ID:{_viewer.id}"
        _started_str = bot2_health["bot_start_time"].strftime("%b %d, %Y  %I:%M:%S %p")
        _uptime_b2   = now_local() - bot2_health["bot_start_time"]
        _h2, _m2     = int(_uptime_b2.total_seconds() // 3600), int((_uptime_b2.total_seconds() % 3600) // 60)
        # Build terminal-style output
        _ = (
            "<b>🖥️ MSA NODE - SYSTEM TERMINAL</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"<code>$ system_info --status\n"
            f"System       : {MONGO_DB_NAME}\n"
            f"Status       : ONLINE ✅\n"
            f"Viewed by    : {_viewer_name} ({_viewer_un})\n"
            f"User ID      : {_viewer.id}\n"
            f"Timestamp    : {now_local().strftime('%b %d, %Y  %I:%M:%S %p')}\n"
            f"Bot 2 Started: {_started_str}\n"
            f"Bot 2 Uptime : {_h2}h {_m2}m\n"
            f"Admin Panel  : Bot 2 Control Panel\n\n"
            
            f"$ bot2_features --list\n\n"
            f"BOT 2 AVAILABLE ACTIONS:\n"
            f"├─ 📢 BROADCAST         : Send messages to all Bot 1 users\n"
            f"│  ├─ Send Broadcast    : Create & send new broadcast\n"
            f"│  ├─ Delete Broadcast  : Remove broadcast by ID\n"
            f"│  ├─ Edit Broadcast    : Modify existing broadcast\n"
            f"│  └─ List Broadcasts   : View all broadcasts\n"
            f"│\n"
            f"├─  FIND              : Search user by ID/username\n"
            f"│  └─ User lookup       : Get detailed user info\n"
            f"│\n"
            f"├─ 📊 TRAFFIC           : User traffic sources\n"
            f"│  └─ Analytics         : See how users found Bot 1\n"
            f"│\n"
            f"├─ 🩺 DIAGNOSIS         : User management tools\n"
            f"│  ├─ Ban User          : Permanent ban with reason\n"
            f"│  ├─ Temporary Ban     : Time-limited ban (hours/days)\n"
            f"│  ├─ Unban User        : Remove ban\n"
            f"│  ├─ Delete User       : Remove from database\n"
            f"│  ├─ Suspend Features  : Limit specific features\n"
            f"│  ├─ Unsuspend         : Restore all features\n"
            f"│  └─ Reset User        : Clear user verification\n"
            f"│\n"
            f"├─ 📸 SHOOT             : User control panel\n"
            f"│  └─ Actions           : Ban / Unban / Suspend / Delete\n"
            f"│\n"
            f"├─ 💬 SUPPORT           : Support ticket system\n"
            f"│  ├─ Reply to ticket   : Respond to user tickets\n"
            f"│  ├─ Mark resolved     : Close ticket\n"
            f"│  └─ View all tickets  : Browse open/resolved\n"
            f"│\n"
            f"├─ 💾 BACKUP            : Enterprise backup system\n"
            f"│  ├─ Backup Now        : Manual backup (MongoDB + JSON)\n"
            f"│  ├─ View Backups      : List all backups\n"
            f"│  ├─ Monthly Status    : Backup statistics\n"
            f"│  ├─ Auto-Backup       : Schedule info\n"
            f"│  └─ Scalability       : Handles 10M+ users\n"
            f"│\n"
            f"├─ 🖥️ TERMINAL          : System statistics (current)\n"
            f"│  ├─ Database stats    : Collection counts\n"
            f"│  ├─ Bot 1 data        : User verification, MSA IDs\n"
            f"│  ├─ Bot 2 data       : Broadcasts, backups\n"
            f"│  └─ Security status   : Bans, suspensions\n"
            f"│\n"
            f"├─ 👥 ADMINS            : Admin management [COMING SOON]\n"
            f"│  └─ Multi-admin       : Add/remove admin access\n"
            f"│\n"
            
            f"$ bot1_stats --collections\n\n"
            f"BOT 1 DATA COLLECTIONS:\n"
            f"├─ user_verification     : {user_verification_count:,} records\n"
            f"├─ msa_ids              : {msa_ids_count:,} records\n"
            f"├─ support_tickets      : {support_tickets_count:,} records\n"
            f"│  ├─ Open              : {open_tickets:,} tickets\n"
            f"│  └─ Resolved          : {resolved_tickets:,} tickets\n"
            f"├─ banned_users         : {banned_users_count:,} records\n"
            f"└─ suspended_features   : {suspended_features_count:,} records\n\n"
            f"TOTAL BOT 1 RECORDS     : {total_records:,}\n\n"
            
            f"$ bot2_stats --collections\n\n"
            f"BOT 2 DATA COLLECTIONS:\n"
            f"├─ bot2_broadcasts     : {bot2_broadcasts_count:,} records\n"
            f"├─ bot2_user_tracking  : {bot2_user_tracking_count:,} records\n"
            f"├─ bot2_backups        : {bot2_backups_count:,} records\n"
            f"├─ cleanup_backups      : {cleanup_backups_count:,} records\n"
            f"└─ cleanup_logs         : {cleanup_logs_count:,} records\n\n"
            
            f"$ disk_usage --total\n"
            f"Total Database Records  : {total_records + bot2_broadcasts_count + bot2_user_tracking_count + bot2_backups_count + cleanup_backups_count + cleanup_logs_count:,}\n\n"
            f"{_storage_line}\n"
            f"$ security_status\n"
            f"Banned Users           : {banned_users_count:,}\n"
            f"Suspended Features     : {suspended_features_count:,}\n"
            f"Open Support Tickets   : {open_tickets:,}\n\n"
            f"$ automation_status\n"
            f"Daily Cleanup          : ACTIVE ✅ (3 AM daily)\n"
            f"Monthly Backup         : ACTIVE ✅ (1st of month, 3 AM)\n"
            f"Backup Retention       : Last 30 backups\n"
            f"Cleanup History        : Last 30 logs</code>\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>System Status:</b> All systems operational ✅\n"
            f"<b>Features:</b> 10 Core Actions + Auto-Cleanup + Auto-Backup\n"
            f"<b>Memory:</b> MongoDB Cloud Atlas\n"
            f"<b>Hosting:</b> Cloud-Safe (Render/Heroku Compatible)\n"
            f"<b>Scalability:</b> Enterprise-grade (10M+ users)\n\n"
            "<i>💡 Terminal displays all Bot 2 features & system stats</i>"
        )
        bot1_terminal = (
            "<b>📱 BOT 1 LIVE TERMINAL</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"<code>$ bot1_info --status\n"
            f"Bot          : MSA Node Bot (Bot 1)\n"
            f"Status       : ONLINE ✅\n"
            f"Viewed by    : {_viewer_name} ({_viewer_un})\n"
            f"User ID      : {_viewer.id}\n"
            f"Timestamp    : {now_local().strftime('%b %d, %Y  %I:%M:%S %p')}\n"
            f"Bot 2 Started: {_started_str}\n"
            f"Bot 2 Uptime : {_h2}h {_m2}m\n"
            f"Live Updates : ENABLED ✅\n\n"
            
            f"$ user_data --collections\n\n"
            f"USER DATA COLLECTIONS:\n"
            f"├─ user_verification     : {user_verification_count:,} users\n"
            f"├─ msa_ids              : {msa_ids_count:,} MSA+ IDs\n"
            
            f"$ support_system --status\n\n"
            f"SUPPORT TICKETS:\n"
            f"├─ Total Tickets        : {support_tickets_count:,}\n"
            f"├─ Open                 : {open_tickets:,} 🟢\n"
            f"└─ Resolved             : {resolved_tickets:,} ✅\n\n"
            
            f"$ security_status\n\n"
            f"SECURITY & MODERATION:\n"
            f"├─ Banned Users         : {banned_users_count:,} 🚫\n"
            f"└─ Suspended Features   : {suspended_features_count:,} ⚠️\n\n"
            
            f"$ total_bot1_records\n"
            f"Total Bot 1 Records     : {total_records:,}\n\n"
            f"{_storage_line}</code>\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Live Monitoring:</b> Active ✅\n"
            f"<b>Console Logging:</b> All actions logged\n"
            f"<b>Last Updated:</b> {now_local().strftime('%H:%M:%S')}\n\n"
            "<i>💡 Bot 1 serves end users with content & support</i>"
        )
        
        # Add buttons
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎛️ BOT 2 TERMINAL", callback_data="terminal_bot2")],
            [InlineKeyboardButton(text="🔄 REFRESH", callback_data="terminal_bot1")]
        ])
        
        await callback.message.edit_text(bot1_terminal, reply_markup=keyboard, parse_mode="HTML")
        await callback.answer("📱 Bot 1 Terminal loaded")
        
    except Exception as e:
        error_msg = str(e).replace('<', '&lt;').replace('>', '&gt;')
        await callback.message.edit_text(
            f"<b>❌ TERMINAL ERROR</b>\n\n{error_msg}",
            parse_mode="HTML"
        )
        await callback.answer("Error loading terminal", show_alert=True)


@router.callback_query(F.data == "terminal_bot2")
async def terminal_bot2_view(callback: types.CallbackQuery, state: FSMContext):
    """Show Bot 2 terminal view"""
    log_action("🎛️ BOT 2 TERMINAL", callback.from_user.id, "Viewing Bot 2 admin actions")
    
    try:
        # Get counts
        _ = col_user_verification.count_documents({})
        _ = col_msa_ids.count_documents({})
        support_tickets_count = col_support_tickets.count_documents({})
        banned_users_count = col_banned_users.count_documents({})
        suspended_features_count = col_suspended_features.count_documents({})
        open_tickets = col_support_tickets.count_documents({"status": "open"})
        _ = col_support_tickets.count_documents({"status": "resolved"})

        # MongoDB storage stats
        _st = get_mongo_storage_stats()
        if _st["ok"]:
            _storage_line = (
                f"$ mongodb_storage --live\n"
                f"Atlas Storage        : [{_st['bar']}]\n"
                f"Used / Cap           : {_st['used_mb']:.1f}MB / {_st['cap_mb']:.0f}MB  ({_st['pct']:.1f}%)\n"
                f"Status               : {_st['risk_icon']} {_st['risk_label']}\n"
                f"Breakdown            : data={_st['data_mb']:.1f}MB  idx={_st['index_mb']:.1f}MB\n"
            )
        else:
            _storage_line = f"$ mongodb_storage --live\nStorage check: unavailable ({_st.get('error','')})\n"

        bot2_broadcasts_count = col_broadcasts.count_documents({})
        bot2_user_tracking_count = col_user_tracking.count_documents({})
        bot2_backups_count = col_bot2_backups.count_documents({})
        cleanup_backups_count = col_cleanup_backups.count_documents({})
        cleanup_logs_count = col_cleanup_logs.count_documents({})
        
        total_records = (
            banned_users_count + suspended_features_count
        )
        
        # Build Bot 2 terminal output
        # Viewer info for bot2 terminal
        _viewer2      = callback.from_user
        _viewer2_name = _viewer2.full_name or str(_viewer2.id)
        _viewer2_un   = f"@{_viewer2.username}" if _viewer2.username else f"ID:{_viewer2.id}"
        _started2_str = bot2_health["bot_start_time"].strftime("%b %d, %Y  %I:%M:%S %p")
        _uptime2      = now_local() - bot2_health["bot_start_time"]
        _h2b, _m2b    = int(_uptime2.total_seconds() // 3600), int((_uptime2.total_seconds() % 3600) // 60)
        bot2_terminal = (
            "<b>🎛️ BOT 2 LIVE TERMINAL</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"<code>$ bot2_info --status\n"
            f"Bot          : Admin Control Panel (Bot 2)\n"
            f"Status       : ONLINE ✅\n"
            f"Viewed by    : {_viewer2_name} ({_viewer2_un})\n"
            f"User ID      : {_viewer2.id}\n"
            f"Timestamp    : {now_local().strftime('%b %d, %Y  %I:%M:%S %p')}\n"
            f"Bot 2 Started: {_started2_str}\n"
            f"Bot 2 Uptime : {_h2b}h {_m2b}m\n"
            f"Live Updates : ENABLED ✅\n"
            f"Console Log  : ACTIVE ✅\n\n"
            
            f"$ admin_actions --available\n\n"
            f"AVAILABLE ADMIN ACTIONS:\n"
            f"├─ 📢 BROADCAST         : {bot2_broadcasts_count:,} sent\n"
            f"├─ 🔍 FIND              : Search users\n"
            f"├─ 📊 TRAFFIC           : {bot2_user_tracking_count:,} tracked\n"
            f"├─ 🩺 DIAGNOSIS         : System health checks\n"
            f"├─ 📸 SHOOT             : User management\n"
            f"├─ 💬 SUPPORT           : {support_tickets_count:,} tickets\n"
            f"├─ 💾 BACKUP            : {bot2_backups_count:,} backups\n"
            f"├─ 🖥️ TERMINAL          : Live view (current)\n"
            
            f"$ bot2_collections --stats\n\n"
            f"BOT 2 DATA:\n"
            f"├─ bot2_broadcasts     : {bot2_broadcasts_count:,} records\n"
            f"├─ bot2_user_tracking  : {bot2_user_tracking_count:,} records\n"
            f"├─ bot2_backups        : {bot2_backups_count:,} records\n"
            f"├─ cleanup_backups      : {cleanup_backups_count:,} records\n"
            f"└─ cleanup_logs         : {cleanup_logs_count:,} records\n\n"
            
            f"$ automation_systems\n\n"
            f"AUTOMATED PROCESSES:\n"
            f"├─ Daily Cleanup        : ACTIVE ✅ (3 AM)\n"
            f"├─ Monthly Backup       : ACTIVE ✅ (1st, 3 AM)\n"
            f"├─ Backup Retention     : Last 30 backups\n"
            f"└─ Log Retention        : Last 30 logs\n\n"
            
            f"$ security_overview\n\n"
            f"SECURITY STATUS:\n"
            f"├─ Banned Users         : {banned_users_count:,}\n"
            f"├─ Suspended Features   : {suspended_features_count:,}\n"
            f"└─ Open Tickets         : {open_tickets:,}\n\n"
            
            f"$ total_database_records\n"
            f"Total Records           : {total_records + bot2_broadcasts_count + bot2_user_tracking_count + bot2_backups_count + cleanup_backups_count + cleanup_logs_count:,}\n\n"
            f"{_st['ok'] and _storage_line or 'Storage check unavailable'}\n</code>\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Admin Panel:</b> Fully operational ✅\n"
            f"<b>Live Logging:</b> All actions → Console\n"
            f"<b>Last Updated:</b> {now_local().strftime('%H:%M:%S')}\n\n"
            "<i>💡 Bot 2 manages Bot 1 with admin tools</i>"
        )
        
        # Add buttons
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📱 BOT 1 TERMINAL", callback_data="terminal_bot1")],
            [InlineKeyboardButton(text="🔄 REFRESH", callback_data="terminal_bot2")]
        ])
        
        await callback.message.edit_text(bot2_terminal, reply_markup=keyboard, parse_mode="HTML")
        await callback.answer("🎛️ Bot 2 Terminal loaded")
        
    except Exception as e:
        error_msg = str(e).replace('<', '&lt;').replace('>', '&gt;')
        await callback.message.edit_text(
            f"<b>❌ TERMINAL ERROR</b>\n\n{error_msg}",
            parse_mode="HTML"
        )
        await callback.answer("Error loading terminal", show_alert=True)


@router.callback_query(F.data == "terminal_refresh")
async def terminal_refresh(callback: types.CallbackQuery):
    """Refresh terminal view"""
    await callback.answer("🔄 Refreshing terminal...")
    await terminal_handler(callback.message, None)


@router.message(F.text == "👥 ADMINS")
async def admins_handler(message: types.Message, state: FSMContext):
    """Show admin management menu"""
    if not await has_permission(message.from_user.id, "admins"):
        log_action("🚫 UNAUTHORIZED ACCESS", message.from_user.id, f"{message.from_user.full_name} tried to access ADMINS")
        await message.answer("⛔ **ACCESS DENIED**\n\nYou don't have permission to manage admins.", reply_markup=await get_main_menu(message.from_user.id))
        return

    await state.clear()
    log_action("👥 ADMINS MENU", message.from_user.id, "Opened admin management")

    await _send_admin_overview_page(message, state, 0)


@router.message(F.text == _ADMIN_OV_PREV)
async def admins_overview_prev(message: types.Message, state: FSMContext):
    """Previous page for admin overview."""
    if not await has_permission(message.from_user.id, "admins"):
        return
    data = await state.get_data()
    pages = data.get("admin_overview_pages") or []
    if not pages:
        await _send_admin_overview_page(message, state, 0)
        return
    page = max(0, int(data.get("admin_overview_page", 0)) - 1)
    await _send_admin_overview_page(message, state, page)


@router.message(F.text == _ADMIN_OV_NEXT)
async def admins_overview_next(message: types.Message, state: FSMContext):
    """Next page for admin overview."""
    if not await has_permission(message.from_user.id, "admins"):
        return
    data = await state.get_data()
    pages = data.get("admin_overview_pages") or []
    if not pages:
        await _send_admin_overview_page(message, state, 0)
        return
    total_pages = len(pages)
    page = min(total_pages - 1, int(data.get("admin_overview_page", 0)) + 1)
    await _send_admin_overview_page(message, state, page)

