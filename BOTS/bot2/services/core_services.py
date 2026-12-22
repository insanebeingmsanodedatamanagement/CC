"""Bot 2 module: `bot2.services.core_services`."""
import asyncio

from aiogram.exceptions import TelegramRetryAfter
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State
from aiogram.fsm.state import StatesGroup
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
from datetime import datetime
import html

from bot2.config import MASTER_ADMIN_ID, bot, logger, now_local
from bot2.database import col_admins, col_banned_users, col_bot1_settings, col_bot2_settings, col_broadcasts, col_referrals, col_suspended_features, col_user_tracking, col_user_verification, db

bot2_health = {
    "errors_caught": 0,
    "auto_healed": 0,
    "owner_notified": 0,
    "last_error": None,
    "last_error_type": None,
    "bot_start_time": now_local(),
    "consecutive_failures": 0,
}


def format_datetime(dt):
    """Format datetime to 12-hour AM/PM format in local timezone"""
    if not dt:
        return "N/A"
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except:
            return dt
    # If naive, assume it was stored in local time (consistent with now_local())
    return dt.strftime("%b %d, %Y %I:%M %p")


def format_full_broadcast_details(doc: dict) -> str:
    """Format full MongoDB broadcast document into clean HTML key-value output with zero parse crashes."""
    is_sched = doc.get("is_scheduled", False)
    br_idx = doc.get("br_index") if doc.get("br_index") is not None else doc.get("index", "?")
    sch_idx = doc.get("sch_brd_index") if doc.get("sch_brd_index") is not None else doc.get("sched_index", "?")
    _ = sch_idx if is_sched else br_idx

    bc_id = doc.get("broadcast_id", "?")
    cat = doc.get("category", "ALL")
    msg_type = str(doc.get("message_type", "text")).title()
    raw_status = str(doc.get("status", "sent")).strip().lower()
    if raw_status in {"sent", "completed", "fired"}:
        status = "✅ FIRED / SENT"
    elif raw_status == "scheduled":
        status = "⏳ SCHEDULED (PENDING)"
    elif raw_status in {"sending", "processing", "queued_by_scheduler"}:
        status = "⚙️ FIRING NOW"
    else:
        status = raw_status.title()
    
    created_at_val = doc.get("created_at_formatted") or format_datetime(doc.get("created_at"))
    sent_at_val = doc.get("sent_at_formatted") or format_datetime(doc.get("sent_at")) if doc.get("sent_at") else "N/A"
    sent_count = doc.get("sent_count", 0)
    failed_count = doc.get("failed_count", 0)
    blocked_count = doc.get("blocked_count", 0)
    total_attempted = doc.get("total_attempted", doc.get("total_target", sent_count + failed_count + blocked_count))
    delivery_rate = doc.get("delivery_rate")
    if delivery_rate is None and total_attempted > 0:
        delivery_rate = round((sent_count / total_attempted) * 100, 1)

    has_buttons = doc.get("has_buttons", False)
    buttons = doc.get("buttons", [])
    msg_ids_dict = doc.get("message_ids") or {}
    msg_ids_count = len(msg_ids_dict) if isinstance(msg_ids_dict, dict) else (len(doc.get("sent_logs", [])) if isinstance(doc.get("sent_logs"), list) else 0)

    lines = [
        "📋 <b>BROADCAST DETAILS</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"🆔 <b>Broadcast ID:</b> <code>{bc_id}</code>",
        f"📍 <b>Normal Index (br_index):</b> <code>{br_idx if not is_sched else 'N/A'}</code>",
        f"📍 <b>Sched Index (sch_brd_index):</b> <code>{sch_idx if is_sched else 'N/A'}</code>",
        f"📅 <b>Is Scheduled:</b> <code>{is_sched}</code>",
        f"👥 <b>Target Category:</b> <b>{cat}</b>",
        f"📝 <b>Type:</b> {msg_type}",
        f"📊 <b>Status:</b> {status}",
        f"🔘 <b>Has Buttons:</b> <code>{has_buttons}</code>",
        f"🕐 <b>Created Time:</b> <code>{created_at_val}</code>",
    ]

    if is_sched or doc.get("send_at"):
        send_at_val = doc.get("send_at_formatted") or doc.get("send_at_str") or format_datetime(doc.get("send_at"))
        lines.append(f"⏰ <b>Scheduled Time:</b> <code>{send_at_val}</code>")

    if raw_status in ["sent", "completed", "fired"]:
        lines.extend([
            f"🕐 <b>Sent Time:</b> <code>{sent_at_val}</code>",
            f"✅ <b>Sent Count:</b> <b>{sent_count:,} users</b>",
            f"❌ <b>Failed Count:</b> <b>{failed_count:,} users</b>",
            f"🚫 <b>Blocked Count:</b> <b>{blocked_count:,} users</b>",
            f"🎯 <b>Total Attempted:</b> <b>{total_attempted:,} users</b>",
            f"💯 <b>Delivery Rate:</b> <b>{delivery_rate if delivery_rate is not None else 100.0}%</b>",
            f"📨 <b>Tracked Message IDs:</b> <b>{msg_ids_count:,} chats</b>",
        ])

    if has_buttons or buttons:
        lines.append(f"🔘 <b>Inline Buttons ({len(buttons)}):</b>")
        for btn in buttons:
            btn_txt = html.escape(btn.get("text", "Button"))
            btn_url = html.escape(btn.get("url", "#"))
            lines.append(f"   • <a href=\"{btn_url}\">{btn_txt}</a> (<code>{btn_url[:35]}</code>)")

    full_text = (doc.get("message_text") or doc.get("message") or "").strip()
    escaped_msg = html.escape(full_text)
    if len(escaped_msg) > 2500:
        escaped_msg = escaped_msg[:2500] + "\n\n<i>[Content truncated for display length]</i>"

    lines.extend([
        "",
        "📝 <b>Full Message Content:</b>",
        escaped_msg if escaped_msg else "<i>[Media only / No text content]</i>"
    ])

    return "\n".join(lines)


class BroadcastStates(StatesGroup):
    selecting_category = State()
    waiting_for_message = State()
    confirming_send = State()
    waiting_for_edit_id = State()
    waiting_for_edit_content = State()
    waiting_for_edit_confirm = State()
    waiting_for_delete_id = State()
    waiting_for_delete_confirm = State()
    waiting_for_list_search = State()
    waiting_for_test_target = State()


class SupportStates(StatesGroup):
    waiting_for_ticket_search = State()
    waiting_for_resolve_id = State()
    waiting_for_reply_id = State()
    waiting_for_reply_message = State()
    waiting_for_delete_ticket_id = State()
    waiting_for_user_search = State()
    waiting_for_priority_id = State()
    waiting_for_priority_level = State()
    waiting_for_view_channel_id = State()
    selecting_autoclose_timeframe = State()


class FindStates(StatesGroup):
    waiting_for_search = State()   # Waiting for MSA ID, User ID, @username, or Name input
    selecting_candidate = State()  # Waiting for candidate index selection from multi-match list


class ShootStates(StatesGroup):
    waiting_for_ban_id = State()
    waiting_for_ban_confirm = State()
    waiting_for_unban_id = State()
    waiting_for_unban_confirm = State()
    waiting_for_delete_id = State()
    waiting_for_delete_confirm = State()
    waiting_for_suspend_id = State()
    selecting_suspend_features = State()
    waiting_for_unsuspend_id = State()
    waiting_for_reset_id = State()
    waiting_for_reset_confirm = State()
    waiting_for_shoot_search_id = State()
    waiting_for_temp_ban_id = State()
    selecting_temp_ban_duration = State()
    waiting_for_temp_ban_confirm = State()
    waiting_for_warning_target = State()
    waiting_for_warning_text = State()
    waiting_for_warning_confirm = State()


class BroadcastWithButtonsStates(StatesGroup):
    selecting_category = State()
    waiting_for_message = State()
    waiting_for_button_text = State()
    waiting_for_button_url = State()
    confirming_buttons = State()


class BackupStates(StatesGroup):
    viewing_menu              = State()
    # Legacy states — kept for compat with older inline keyboard callbacks
    selecting_clear_target    = State()
    waiting_for_clear_confirm1= State()
    waiting_for_clear_confirm2= State()
    upload_awaiting_db_choice = State()
    upload_awaiting_file      = State()
    download_selecting_bot    = State()
    download_awaiting_index   = State()
    download_backup_bot        = State()
    download_backup_target_select = State()
    download_backup_format    = State()
    cluster_dl_bot            = State()
    cluster_dl_month_page     = State()
    cluster_dl_format         = State()
    history_bot_select        = State()
    db_conn_bot_select        = State()
    gdrive_flow_start         = State()
    gdrive_bot_select         = State()
    gdrive_monthly_select     = State()
    gdrive_ttl_confirm        = State()
    report_selecting_bot      = State()
    restore_bot_select        = State()
    restore_confirm1          = State()
    restore_confirm2          = State()
    waiting_for_json_file     = State()


class TerminalStates(StatesGroup):
    viewing_bot1 = State()
    viewing_bot2 = State()


class AdminStates(StatesGroup):
    waiting_for_new_admin_id = State()
    waiting_for_admin_role = State()
    waiting_for_remove_admin_id = State()
    waiting_for_remove_confirm = State()
    waiting_for_permission_admin_id = State()
    selecting_permissions = State()
    toggling_permissions = State()
    waiting_for_role_admin_id = State()
    waiting_for_role_type = State()
    selecting_role = State()
    waiting_for_lock_user_id = State()
    waiting_for_lock_action = State()
    waiting_for_unlock_user_id = State()
    waiting_for_ban_user_id = State()
    waiting_for_ban_config_id = State()
    waiting_for_ban_config_confirm = State()
    waiting_for_admin_search = State()
    # Owner transfer flow
    owner_transfer_first_confirm = State()   # Step 1: "type CONFIRM"
    owner_transfer_second_confirm = State()  # Step 2: "type TRANSFER"
    owner_transfer_password = State()        # Step 3: enter secret password
    # Admin session authentication (password gate on /start)
    waiting_for_admin_pw_1 = State()
    waiting_for_admin_pw_2 = State()


class Bot1SettingsStates(StatesGroup):
    viewing_menu    = State()
    choosing_method = State()   # Auto / Templates / Custom choice
    entering_custom = State()   # Typing custom broadcast message
    adding_tester   = State()   # Adding user to testing mode whitelist
    removing_tester = State()   # Removing user from testing mode whitelist


class GuideStates(StatesGroup):
    selecting         = State()   # user is on the guide selector screen
    viewing_bot2     = State()   # paginated Bot 2 admin guide
    viewing_bot1      = State()   # Bot 1 user guide (from inside bot2)


class PowerStates(StatesGroup):
    """FSM states for all 10 new power features."""
    # F2: Segmented Broadcast
    seg_bc_choose_filter = State()
    seg_bc_threshold     = State()
    seg_bc_message       = State()
    seg_bc_confirm       = State()
    # F4: Scheduled Broadcast UI & Submenu (Rich Media + Interactive Buttons)
    sched_bc_add_mode       = State()
    sched_bc_message        = State()
    sched_bc_media          = State()
    sched_bc_buttons        = State()
    sched_bc_category       = State()
    sched_bc_when            = State()
    sched_bc_custom_date    = State()
    sched_bc_confirm        = State()
    sched_bc_edit_select    = State()
    sched_bc_edit_choice    = State()
    sched_bc_edit_new_text  = State()
    sched_bc_edit_new_time  = State()
    sched_bc_edit_new_media = State()
    sched_bc_edit_new_btns  = State()
    sched_bc_delete_select  = State()
    sched_bc_delete_confirm = State()
    sched_bc_view_detail    = State()
    # F5: Admin → User Direct DM
    dm_user_id           = State()
    dm_user_message      = State()
    dm_user_confirm      = State()
    # F6: Audit Log Viewer
    audit_log_page       = State()


_OFFLINE_TEMPLATES = [
    {"title": "🔧 System Upgrade",        "text": "👤 **Dear Valued Member,**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n🔧 **MSA NODE AGENT V2 — SYSTEM UPGRADE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nYour MSA Node Agent V2 is currently undergoing a **premium infrastructure upgrade** to deliver you an even more powerful experience.\n\n🚫 **During Upgrade:**\n• Start links are not active\n• All bot features are temporarily paused\n• No new sessions can begin\n\n⏳ **Status:** Coming back online very soon.\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nThank you for your patience. The upgrade ensures you receive the **best possible service**.\n\n_— MSA Node Systems_"},
    {"title": "🛠 Maintenance Window",     "text": "🛠 **SCHEDULED MAINTENANCE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n**MSA NODE is currently in a scheduled maintenance window.**\n\nOur team is performing essential updates to keep the system running at peak performance.\n\n⏸ **Services on hold:**\n• Content access temporarily unavailable\n• All start links paused\n• Support queue on standby\n\n🔄 **We'll be back shortly.** Thank you for your understanding.\n\n_— MSA NODE Operations Team_"},
    {"title": "⚠️ Emergency Maintenance",  "text": "⚠️ **EMERGENCY MAINTENANCE IN PROGRESS**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nWe have detected a critical issue requiring **immediate attention**.\n\nOur engineering team is working around the clock to resolve this as quickly as possible.\n\n🚫 **All bot features are temporarily offline.**\n\n⏳ **Estimated downtime:** Minimal. We're moving fast.\n\nWe apologize for any inconvenience and appreciate your patience.\n\n_— MSA NODE Emergency Response_"},
    {"title": "📅 Scheduled Downtime",     "text": "📅 **SCHEDULED DOWNTIME NOTICE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nAs part of our **regular system maintenance schedule**, MSA NODE Agent V2 is currently offline.\n\nThis downtime was planned to ensure:\n• System stability\n• Performance improvements\n• Database optimization\n\n✅ **All your data and access are safe.** We'll notify you the moment we're back.\n\n_— MSA NODE Systems_"},
    {"title": "🏗 Infrastructure Update",  "text": "🏗 **INFRASTRUCTURE UPDATE IN PROGRESS**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nWe are upgrading the **core infrastructure** behind MSA NODE to bring you:\n\n⚡ Faster response times\n🔒 Enhanced security\n📈 Better reliability\n🌐 Improved global access\n\n⏳ **The agent will return shortly with a significantly improved experience.**\n\n_— MSA NODE Engineering_"},
    {"title": "🔴 Critical Fix In Progress","text": "🔴 **CRITICAL FIX IN PROGRESS**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nOur team has identified and is actively resolving a **critical issue** in the MSA NODE system.\n\nTo maintain integrity and protect your experience, the agent has been **temporarily suspended**.\n\n🛡 **Your data and access remain fully protected.**\n\nWe will notify you immediately once the fix is deployed and the agent is restored.\n\n_— MSA NODE Tech Support_"},
    {"title": "🚀 Premium Feature Update", "text": "🚀 **PREMIUM FEATURE UPDATE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nExciting things are happening behind the scenes!\n\nWe are currently deploying a **major premium feature update** to your MSA NODE Agent V2.\n\nNew capabilities and improvements are being integrated right now.\n\n⏳ **The agent will return with even more power. Stay tuned.**\n\n_— MSA NODE Development Team_"},
    {"title": "🔒 Security Maintenance",   "text": "🔒 **SECURITY MAINTENANCE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nWe are performing **critical security hardening** on the MSA NODE system.\n\nDuring this process, all services are temporarily suspended to ensure:\n• Complete system integrity\n• Protection of all member data\n• Zero-tolerance security standards\n\n🛡 **Your account and data are fully secure.**\n\nWe'll be back online shortly.\n\n_— MSA NODE Security Team_"},
    {"title": "💾 Database Optimization",  "text": "💾 **DATABASE OPTIMIZATION IN PROGRESS**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nWe are currently **optimizing our database architecture** to ensure:\n\n📊 Faster data retrieval\n🔄 Smoother user experience\n📈 Higher throughput for all members\n🗂 Better organization of your content\n\n⏳ **This optimization will be complete shortly.**\n\n_— MSA NODE Database Team_"},
    {"title": "📦 New Updates in Agent",   "text": "📦 **NEW UPDATES INCOMING — AGENT OFFLINE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n🚧 **We are installing new updates to your MSA NODE Agent V2.**\n\nFresh features, improved workflows, and enhanced content delivery are being prepared for you.\n\n🔧 **What's being updated:**\n• New agent capabilities\n• Enhanced search features\n• Improved dashboard\n• Backend performance boosts\n\n⏳ **Stand by — the new version launches soon.**\n\n_— MSA NODE Development_"},
]


_ONLINE_TEMPLATES = [
    {"title": "✅ Back Online",            "text": "✅ **MSA NODE AGENT V2 — BACK ONLINE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n🟢 Your MSA Node Agent V2 has completed its upgrade and is now **fully operational**.\n\n**All features are now available:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📺 Tutorial\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n• All start links are active\n\nThank you for your patience during the upgrade.\n\n_— MSA Node Systems_"},
    {"title": "🔧 System Restored",        "text": "🔧 **SYSTEM FULLY RESTORED**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n✅ The MSA NODE system has been fully restored after maintenance.\n\n**Your full access has been reinstated:**\n• 📊 Dashboard — Active\n• 🔍 Search Code — Active\n• 📺 Tutorial — Active\n• 📜 Rules — Active\n• 📖 Agent Guide — Active\n• 📞 Support — Active\n\nWe appreciate your patience and look forward to serving you.\n\n_— MSA NODE Operations_"},
    {"title": "🟢 All Systems Green",      "text": "🟢 **ALL SYSTEMS GREEN**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n**MSA NODE Agent V2 status: FULLY OPERATIONAL**\n\nEvery system has been verified and cleared for full operation.\n\n🚦 **System Status:**\n• 📊 Dashboard .................. ✅ Online\n• 🔍 Search ..................... ✅ Online\n• 📺 Tutorial ................... ✅ Online\n• 📜 Rules ...................... ✅ Online\n• 📖 Guide ...................... ✅ Online\n• 📞 Support .................... ✅ Online\n\nWelcome back!\n\n_— MSA NODE Systems_"},
    {"title": "✨ Premium Upgrade Complete","text": "✨ **PREMIUM UPGRADE COMPLETE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nThe premium upgrade to your MSA NODE Agent V2 has been **successfully completed**.\n\nYour experience has been enhanced with improved speed, reliability, and features.\n\n**Everything you need is ready:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n\nThank you for being a valued MSA NODE member.\n\n_— MSA NODE Development_"},
    {"title": "🆕 New Features Available", "text": "🆕 **NEW FEATURES AVAILABLE NOW**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n🎉 MSA NODE Agent V2 is back online with **exciting new features and improvements!**\n\nWe've been working hard to make your experience better. Explore everything that's new and improved.\n\n**All services restored:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n\n_— MSA NODE Development Team_"},
    {"title": "⚡ Agent Update Deployed",  "text": "⚡ **AGENT UPDATE SUCCESSFULLY DEPLOYED**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nYour MSA NODE Agent V2 update has been **deployed and verified**.\n\nThe agent is now running at peak performance with all enhancements active.\n\n**Resume your activities:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n\n_— MSA NODE Engineering_"},
    {"title": "💎 Enhanced Experience",    "text": "💎 **ENHANCED EXPERIENCE READY**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nYour **enhanced MSA NODE experience** is now live!\n\nWe've upgraded performance, security, and features to give you the best possible agent experience.\n\n**Full access restored:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n\n_— MSA NODE Premium Division_"},
    {"title": "🌐 MSA NODE Next Level",    "text": "🌐 **MSA NODE — NEXT LEVEL ONLINE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n🟢 MSA NODE has been elevated to its **next performance tier**.\n\nFaster. More powerful. Smarter.\n\n**Your access:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n\nUse /start to begin.\n\n_— MSA NODE Systems_"},
    {"title": "🔓 Elite Access Restored",  "text": "🔓 **ELITE ACCESS RESTORED**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nYour **elite MSA NODE membership** has been fully restored.\n\nAll premium tools and features are available to you again.\n\n**Available now:**\n• 📊 Dashboard\n• 🔍 Search Code\n• 📜 Rules\n• 📖 Agent Guide\n• 📞 Support\n\nWelcome back to the elite tier.\n\n_— MSA NODE Elite Division_"},
    {"title": "📦 Agent Session Unlocked", "text": "📦 **AGENT SESSION UNLOCKED — UPDATES LIVE**\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n🎯 **Your MSA NODE Agent V2 has been updated and unlocked.**\n\nAll the new features from our latest session are now **live and ready** for you.\n\n**Explore what's new:**\n• 📊 Dashboard — Enhanced\n• 🔍 Search Code — Faster\n• 📜 Rules — Updated\n• 📖 Agent Guide — Expanded\n• 📞 Support — Improved\n\nUse /start to get started.\n\n_— MSA NODE Development_"},
]


_TPLS_PER_PAGE = 5   # templates shown per InlineKeyboard page


def _build_template_kb(templates: list, page: int, direction: str) -> InlineKeyboardMarkup:
    """Build paginated template selection InlineKeyboard."""
    total   = len(templates)
    total_p = (total + _TPLS_PER_PAGE - 1) // _TPLS_PER_PAGE
    start   = page * _TPLS_PER_PAGE
    end     = min(start + _TPLS_PER_PAGE, total)

    rows = []
    for idx in range(start, end):
        rows.append([InlineKeyboardButton(
            text=templates[idx]["title"],
            callback_data=f"b8t_sel:{direction}:{idx}"
        )])

    # Navigation row
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b8t_pg:{direction}:{page-1}"))
    nav.append(InlineKeyboardButton(text=f"📄 {page+1}/{total_p}", callback_data="b8t_noop"))
    if page < total_p - 1:
        nav.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b8t_pg:{direction}:{page+1}"))
    rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="✏️ CUSTOM MESSAGE", callback_data=f"b8t_custom:{direction}"),
        InlineKeyboardButton(text="❌ CANCEL",          callback_data="b8t_cancel"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


MAX_LOGS = 50  # Keep last 50 logs per bot


col_live_logs = db["bot2_live_terminal_logs"]


start_time = now_local().strftime('%I:%M:%S %p')


bot1_logs = [{
    "timestamp": start_time,
    "action": "SYSTEM",
    "user_id": 0,
    "details": "Bot 1 log tracking initialized",
    "full_text": f"[{start_time}] SYSTEM > Bot 1 log tracking initialized"
}]


bot2_logs = [{
    "timestamp": start_time,
    "action": "SYSTEM",
    "user_id": 0,
    "details": "Bot 2 log tracking initialized",
    "full_text": f"[{start_time}] SYSTEM > Bot 2 log tracking initialized"
}]


def get_mongo_storage_stats() -> dict:
    """
    Get MongoDB storage usage. Works on Atlas M0 (free 512MB) and paid tiers.
    Returns a dict with all fields needed to display a storage bar + alert.
    """
    try:
        stats      = db.command("dbStats")
        data_mb    = stats.get("dataSize",    0) / 1_048_576
        storage_mb = stats.get("storageSize", 0) / 1_048_576
        index_mb   = stats.get("indexSize",   0) / 1_048_576
        _   = stats.get("totalSize",   0) / 1_048_576
        fs_total   = stats.get("fsTotalSize", 0) / 1_048_576
        fs_used    = stats.get("fsUsedSize",  0) / 1_048_576

        if fs_total > 0:
            # Dedicated/paid tier — use real filesystem values
            used_mb   = fs_used
            cap_mb    = fs_total
            cap_label = f"{cap_mb:.0f}MB filesystem"
        else:
            # Atlas M0 free tier — totalSize is always 0 on M0.
            # Use dataSize + indexSize which Atlas DOES populate correctly.
            used_mb   = data_mb + index_mb
            cap_mb    = 512.0
            cap_label = "512MB Atlas M0 free tier"

        pct    = min(used_mb / cap_mb * 100, 100) if cap_mb > 0 else 0.0
        filled = round(pct / 5)
        empty  = 20 - filled
        bar    = "█" * filled + "░" * empty

        if pct >= 90:
            risk_icon  = "🔴"
            risk_label = "CRITICAL — upgrade NOW"
        elif pct >= 75:
            risk_icon  = "🟠"
            risk_label = "HIGH — plan upgrade soon"
        elif pct >= 60:
            risk_icon  = "🟡"
            risk_label = "MODERATE — monitor"
        else:
            risk_icon  = "🟢"
            risk_label = "HEALTHY"

        return {
            "ok":        True,
            "used_mb":   used_mb,
            "cap_mb":    cap_mb,
            "pct":       pct,
            "bar":       bar,
            "risk_icon": risk_icon,
            "risk_label": risk_label,
            "cap_label": cap_label,
            "data_mb":   data_mb,
            "index_mb":  index_mb,
            "storage_mb": storage_mb,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)[:100]}


def log_action(action_type, user_id, details="", bot="bot2", user_name="", channel=""):
    """Log actions to console, memory, AND MongoDB for live terminal display (works on Render)"""
    _now = now_local()
    timestamp = _now.strftime('%b %d  %I:%M:%S %p')  # e.g. Apr 27  01:23:45 PM

    # Color codes for console terminal
    CYAN = '\033[96m'
    _ = '\033[92m'
    RESET = '\033[0m'
    BOLD = '\033[1m'

    # Console output with colors — include user info if available
    user_tag = f" [{user_name} | {user_id}]" if user_name else (f" [ID:{user_id}]" if user_id else "")
    print(f"{CYAN}[{timestamp}]{user_tag}{RESET} {BOLD}{action_type}{RESET}")
    if details:
        print(f"  📋 {details}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    # Build log entry
    log_entry = {
        "timestamp": timestamp,
        "created_at": now_local(),
        "bot": bot,
        "action": action_type,
        "user_id": user_id,
        "user_name": user_name,
        "channel": channel,
        "details": details,
        "full_text": f"[{timestamp}]{user_tag} {action_type}" + (f" &gt; {details}" if details else "")
    }

    # Add to in-memory list
    if bot == "bot1":
        bot1_logs.append(log_entry)
        if len(bot1_logs) > MAX_LOGS:
            bot1_logs.pop(0)
    else:
        bot2_logs.append(log_entry)
        if len(bot2_logs) > MAX_LOGS:
            bot2_logs.pop(0)
 
    # Persist to MongoDB (for Render cross-process live view)
    try:
        col_live_logs.insert_one(log_entry)
        # Keep collection trimmed — delete oldest beyond MAX_LOGS*2 per bot
        count = col_live_logs.count_documents({"bot": bot})
        if count > MAX_LOGS * 2:
            oldest = list(col_live_logs.find({"bot": bot}, {"_id": 1}).sort("created_at", 1).limit(count - MAX_LOGS))
            if oldest:
                col_live_logs.delete_many({"_id": {"$in": [d["_id"] for d in oldest]}})
    except Exception:
        pass  # Never let logging break the bot


def get_terminal_logs(bot="bot2", limit=50):
    """Get raw terminal logs — reads from MongoDB first (Render-safe), falls back to memory.
    Shows 12-hour AM/PM with full date, user ID, name, and channel."""
    try:
        # Read from MongoDB for cross-process / Render support (newest first!)
        docs = list(col_live_logs.find({"bot": bot}, {"_id": 0}).sort("created_at", -1).limit(limit))
        if docs:
            log_lines = []
            MAX_CHARS = 3300  # safe buffer below Telegram 4096 after header + <pre>
            current_length = 0
            # Accumulate from NEWEST -> OLDEST so the latest events are NEVER dropped!
            for doc in docs:
                raw_ca = doc.get("created_at")
                if raw_ca and hasattr(raw_ca, "strftime"):
                    ts = raw_ca.strftime('%b %d  %I:%M:%S %p')
                else:
                    ts = doc.get("timestamp", "??:??:?? ?M")

                action  = doc.get("action", "")
                detail  = doc.get("details", "")
                uid     = doc.get("user_id", "")
                uname   = doc.get("user_name", "")
                chan    = doc.get("channel", "")

                parts = []
                if uname:
                    parts.append(str(uname))
                if uid:
                    parts.append(f"ID:{uid}")
                if chan:
                    parts.append(f"ch:{chan}")
                user_tag = (" [" + " | ".join(parts) + "]") if parts else ""

                line = f"[{ts}]{user_tag} {_html_escape(action)}" + (f" &gt; {_html_escape(str(detail))}" if detail else "")
                if current_length + len(line) + 1 > MAX_CHARS:
                    break
                log_lines.append(line)
                current_length += len(line) + 1
            log_lines.reverse()  # Render oldest -> newest at the bottom (true terminal style)
            return "\n".join(log_lines) if log_lines else ">> NO LOGS YET..."
    except Exception:
        pass

    # Fallback to in-memory
    logs = bot1_logs if bot == "bot1" else bot2_logs
    if not logs:
        return ">> SYSTEM INITIALIZED. WAITING FOR EVENTS..."
    recent_logs = logs[-limit:]
    MAX_CHARS = 3500
    final_lines = []
    current_length = 0
    for log in reversed(recent_logs):
        uid     = log.get("user_id", "")
        uname   = log.get("user_name", "")
        if uname and uid:
            user_tag = f" [{uname} | {uid}]"
        elif uid:
            user_tag = f" [ID:{uid}]"
        else:
            user_tag = ""
        line = f"[{log['timestamp']}]{user_tag} {_html_escape(log['action'])} &gt; {_html_escape(log.get('details', ''))}"
        if current_length + len(line) + 1 > MAX_CHARS:
            break
        final_lines.insert(0, line)
        current_length += len(line) + 1
    return "\n".join(final_lines)


async def is_admin(user_id: int) -> bool:
    """Check if user is an admin or the master admin AND is unlocked"""
    if user_id == MASTER_ADMIN_ID:
        return True
    
    admin = col_admins.find_one({"user_id": user_id})
    if not admin:
        return False
    
    # Check if admin is locked (inactive)
    if admin.get('locked', False):
        return False  # Locked admins cannot access Bot 2
    
    return True  # Admin exists and is unlocked


async def notify_owner_unauthorized_access(
    user_id: int,
    user_name: str,
    username: str,
    attempt_count: int,
    was_banned: bool = False,
    attempt_type: str = "NON-ADMIN",
):
    """Notify owner about unauthorized /start attempts with strict 12-hour timestamp."""
    timestamp = now_local().strftime('%B %d, %Y — %I:%M:%S %p')
    uname = f"@{username}" if username else "N/A"

    msg = (
        f"🚨 **UNAUTHORIZED /START ATTEMPT**\n\n"
        f"👤 User ID: `{user_id}`\n"
        f"📝 Name: {user_name or 'Unknown'}\n"
        f"🔗 Username: {uname}\n"
        f"📌 Type: **{attempt_type}**\n"
        f"🕐 Time (12h): {timestamp}\n"
        f"🔢 Attempts (5m window): **{attempt_count}**"
    )

    if was_banned:
        msg += "\n\n🚫 **AUTO-BANNED (BOT 2)**\nReason: 3+ unauthorized /start attempts within 5 minutes."

    try:
        await bot.send_message(MASTER_ADMIN_ID, msg, parse_mode="Markdown")
        log_action("🚨 UNAUTHORIZED ACCESS", user_id, f"Owner notified ({attempt_type}) - Attempt #{attempt_count}")
    except Exception as e:
        print(f"❌ Failed to notify owner: {e}")


async def has_permission(user_id: int, permission: str) -> bool:
    """Check if admin has specific permission"""
    # Master admin always has all permissions
    if user_id == MASTER_ADMIN_ID:
        return True
    
    admin = col_admins.find_one({"user_id": user_id})
    if not admin:
        return False

    # Locked admins have NO permissions — even if they manually type a command
    if admin.get('locked', False):
        return False

    perms = admin.get('permissions', [])
    return 'all' in perms or permission in perms


async def get_main_menu(user_id: int = None):
    """Main menu keyboard - shows only permitted features.
    Power Tools row added (F6/F8/F9/F10) — master admin sees all,
    sub-admins see only buttons matching their permissions.
    """
    # Master admin — full menu including power tools
    if user_id is None or user_id == MASTER_ADMIN_ID:
        keyboard = [
            [KeyboardButton(text="📢 BROADCAST"), KeyboardButton(text="🔍 FIND")],
            [KeyboardButton(text="📊 TRAFFIC"),   KeyboardButton(text="🩺 DIAGNOSIS")],
            [KeyboardButton(text="📸 SHOOT"),     KeyboardButton(text="💬 SUPPORT")],
            [KeyboardButton(text="💾 BACKUP"),    KeyboardButton(text="🖥️ TERMINAL")],
            [KeyboardButton(text="🤖 BOT 1 SETTINGS"), KeyboardButton(text="👥 ADMINS")],
            [KeyboardButton(text="⚡ POWER TOOLS"), KeyboardButton(text="📖 GUIDE")],
        ]
        return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

    admin = col_admins.find_one({"user_id": user_id})
    if not admin or admin.get('locked', False):
        keyboard = [[KeyboardButton(text="📖 GUIDE")]]
        return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

    perms   = admin.get('permissions', [])
    has_all = 'all' in perms

    perm_buttons = {
        'broadcast': "📢 BROADCAST",
        'find':      "🔍 FIND",
        'traffic':   "📊 TRAFFIC",
        'diagnosis': "🩺 DIAGNOSIS",
        'shoot':     "📸 SHOOT",
        'support':   "💬 SUPPORT",
        'backup':    "💾 BACKUP",
        'terminal':  "🖥️ TERMINAL",
        'admins':    "👥 ADMINS",
        'bot1':      "🤖 BOT 1 SETTINGS",
    }

    available_buttons = [
        btn for perm, btn in perm_buttons.items()
        if has_all or perm in perms
    ]
    # Power tools: show if admin has any of support/traffic/bot1 perms
    if has_all or any(p in perms for p in ('support', 'traffic', 'bot1')):
        available_buttons.append("⚡ POWER TOOLS")

    available_buttons.append("📖 GUIDE")

    keyboard = []
    for i in range(0, len(available_buttons), 2):
        keyboard.append([KeyboardButton(text=b) for b in available_buttons[i:i+2]])

    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


async def _push_instant_user_menu_refresh(user_id: int, context: str = "updated"):
    """Push the current effective menu to a user immediately after role/permission/lock changes."""
    try:
        admin_doc = col_admins.find_one({"user_id": user_id})
        if not admin_doc or admin_doc.get("locked", False):
            await bot.send_message(
                user_id,
                "🔒 Access is currently inactive. Your menu remains restricted until unlock.",
                reply_markup=ReplyKeyboardRemove()
            )
            return

        refreshed_menu = await get_main_menu(user_id)
        await bot.send_message(
            user_id,
            f"📋 Your Bot 2 menu was {context} instantly.",
            reply_markup=refreshed_menu
        )
    except Exception as e:
        log_action("⚠️ INSTANT MENU REFRESH FAILED", user_id, str(e))


def get_backup_menu():
    """Backup management submenu — 6 clean rows with Force Backup & Restore Data on top."""
    keyboard = [
        [KeyboardButton(text="🔥 FORCE BACKUP NOW"),  KeyboardButton(text="🔄 RESTORE DATA")],
        [KeyboardButton(text="💾 DOWNLOAD BACKUP"),   KeyboardButton(text="📤 UPLOAD BACKUP")],
        [KeyboardButton(text="☁️ GDRIVE SYSTEM"),     KeyboardButton(text="📊 BACKUP STATUS")],
        [KeyboardButton(text="📜 HISTORY"),            KeyboardButton(text="⏳ ACTIVATE TTL")],
        [KeyboardButton(text="🔄 REORGANISE GDRIVE"), KeyboardButton(text="🗑️ RESET BACKUP DATA")],
        [KeyboardButton(text="📖 BACKUP GUIDE"),      KeyboardButton(text="⬅️ MAIN MENU")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def is_broadcast_test_mode_on() -> bool:
    """Return True if Broadcast Test Mode is enabled in bot2_settings."""
    try:
        doc = col_bot2_settings.find_one({"setting": "broadcast_test_mode"})
        return doc.get("value", False) if doc else False
    except Exception:
        return False


def set_broadcast_test_mode(enabled: bool):
    """Enable or disable Broadcast Test Mode in bot2_settings."""
    try:
        col_bot2_settings.update_one(
            {"setting": "broadcast_test_mode"},
            {"$set": {"setting": "broadcast_test_mode", "value": enabled, "updated_at": now_local()}},
            upsert=True
        )
    except Exception as e:
        logger.error(f"[TEST_MODE] Failed to save test mode state: {e}")


def get_locked_test_target() -> int:
    """Return the locked test target User ID if set, else MASTER_ADMIN_ID."""
    try:
        doc = col_bot2_settings.find_one({"setting": "broadcast_test_target"})
        if doc and doc.get("value"):
            return int(doc["value"])
    except Exception:
        pass
    return MASTER_ADMIN_ID


def set_locked_test_target(target_id: int):
    """Save locked test target User ID in bot2_settings."""
    try:
        col_bot2_settings.update_one(
            {"setting": "broadcast_test_target"},
            {"$set": {"setting": "broadcast_test_target", "value": int(target_id), "updated_at": now_local()}},
            upsert=True
        )
    except Exception as e:
        logger.error(f"[TEST_MODE] Failed to save test target: {e}")


def get_broadcast_menu():
    """Main Broadcast Management menu — Clean, streamlined broadcast hub."""
    keyboard = [
        [KeyboardButton(text="📤 SEND BROADCAST"), KeyboardButton(text="📅 SCHEDULE BROADCAST")],
        [KeyboardButton(text="📖 BROADCAST GUIDE"), KeyboardButton(text="⬅️ MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_send_broadcast_submenu():
    """Submenu inside SEND BROADCAST — Immediate Blast, List, Edit, Delete."""
    keyboard = [
        [KeyboardButton(text="📢 IMMEDIATE BLAST"), KeyboardButton(text="📋 LIST BROADCASTS")],
        [KeyboardButton(text="✏️ EDIT BROADCAST"), KeyboardButton(text="🗑️ DELETE BROADCAST")],
        [KeyboardButton(text="⬅️ BROADCAST MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_sched_broadcast_menu():
    """Schedule Broadcast Submenu — 4 main actions (ADD, VIEW, EDIT, DELETE) + Back."""
    keyboard = [
        [KeyboardButton(text="➕ ADD SCHEDULE"), KeyboardButton(text="📋 VIEW SCHEDULED")],
        [KeyboardButton(text="✏️ EDIT SCHEDULE"), KeyboardButton(text="🗑️ DELETE SCHEDULE")],
        [KeyboardButton(text="⬅️ BROADCAST MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_sched_type_menu():
    """Selection menu for Normal Scheduled Broadcast vs Scheduled Broadcast with Buttons."""
    keyboard = [
        [KeyboardButton(text="📝 NORMAL SCHEDULED BROADCAST")],
        [KeyboardButton(text="🔗 SCHEDULED BROADCAST WITH BUTTONS")],
        [KeyboardButton(text="⬅️ SCHEDULE MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_sched_back_menu():
    """Simple 1-button reply keyboard for 1-step back navigation."""
    keyboard = [[KeyboardButton(text="⬅️ BACK")]]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_power_menu():
    """Power Tools submenu — F5/F6/F9/F10 + Power Guide."""
    keyboard = [
        [KeyboardButton(text="📨 SEND DM TO USER")],
        [KeyboardButton(text="📋 AUDIT LOG"),      KeyboardButton(text="🌍 GEO ANALYTICS")],
        [KeyboardButton(text="📋 EXPORT TICKETS"), KeyboardButton(text="🔍 USER SEARCH")],
        [KeyboardButton(text="📖 POWER GUIDE")],
        [KeyboardButton(text="⬅️ MAIN MENU")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def _format_broadcast_msg(text: str, is_caption: bool = False) -> str:
    """
    Wrap a broadcast message in MSA NODE official formatting.
    is_caption=True  →  lightweight footer only (Telegram caption ≤ 1024 chars).
    is_caption=False →  full header + footer for text-only broadcasts.
    """
    try:
        dt = now_local().strftime("%b %d, %Y  ·  %I:%M %p")
    except Exception:
        dt = "MSA NODE"

    body = (text or "").strip()

    if is_caption:
        footer = (
            "\n\n──────────────────────────────"
            "\n📢  MSA NODE  ·  Official"
            f"\n🕐  {dt}"
        )
        # No truncation — if caption > 1024, caller handles split (send text separately)
        return body + footer
    else:
        header = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "  📢  MSA NODE  ·  BROADCAST\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
        footer = (
            "\n\n──────────────────────────────"
            "\n🌐  MSA NODE Ecosystem  ·  Official"
            f"\n🕐  {dt}"
        )
        return header + body + footer


def _esc_md(text: str) -> str:
    """Escape Telegram Markdown v1 special chars in dynamic content (exception msgs, DB values)."""
    for ch in ('*', '_', '`', '['):
        text = text.replace(ch, f'\\{ch}')
    return text


def _html_escape(text) -> str:
    """Escape HTML special chars so raw log/user data doesn't break parse_mode=HTML."""
    if not text:
        return ""
    text = str(text)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    return text


_chk_links_pages: dict[int, list[str]] = {}


def _paginate_report(text: str, max_len: int = 3800) -> list[str]:
    """
    Split a report string into pages of at most max_len chars,
    breaking only at newline boundaries to preserve formatting.
    """
    if len(text) <= max_len:
        return [text]
    pages: list[str] = []
    lines = text.split("\n")
    current: list[str] = []
    current_len = 0
    for line in lines:
        # +1 for the '\n' we'll rejoin with
        needed = len(line) + 1
        if current and current_len + needed > max_len:
            pages.append("\n".join(current))
            current = [line]
            current_len = needed
        else:
            current.append(line)
            current_len += needed
    if current:
        pages.append("\n".join(current))
    return pages


def _preview_cap(text: str, limit: int = 3700) -> str:
    """Truncate broadcast text for safe display inside a Telegram message (≤4096 chars total)."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    return t[:limit].rsplit(" ", 1)[0] + "… _(truncated for preview)_"


def _split_text(text: str, max_len: int = 4000) -> list:
    """Split long text into chunks at newline boundaries (max max_len chars each)."""
    if len(text) <= max_len:
        return [text]
    chunks = []
    lines = text.split("\n")
    current: list = []
    current_len = 0
    for line in lines:
        needed = len(line) + 1
        if current and current_len + needed > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = needed
        else:
            current.append(line)
            current_len += needed
    if current:
        chunks.append("\n".join(current))
    return chunks


def get_broadcast_type_menu():
    """Broadcast type selection menu"""
    keyboard = [
        [KeyboardButton(text="📝 NORMAL BROADCAST")],
        [KeyboardButton(text="🔗 BROADCAST WITH BUTTONS")],
        [KeyboardButton(text="⬅️ BACK")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_support_management_menu():
    """Support ticket management submenu"""
    keyboard = [
        [KeyboardButton(text="🎫 PENDING TICKETS"), KeyboardButton(text="📋 ALL TICKETS")],
        [KeyboardButton(text="✅ RESOLVE TICKET"), KeyboardButton(text="📨 REPLY")],
        [KeyboardButton(text="🔍 SEARCH TICKETS"), KeyboardButton(text="🗑️ DELETE")],
        [KeyboardButton(text="👁 VIEW CHANNEL"), KeyboardButton(text="📊 MORE OPTIONS")],
        [KeyboardButton(text="📖 SUPPORT GUIDE"), KeyboardButton(text="⬅️ MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_support_more_menu():
    """Support advanced options submenu"""
    keyboard = [
        [KeyboardButton(text="📈 STATISTICS"), KeyboardButton(text="🚨 PRIORITY")],
        [KeyboardButton(text="⏰ AUTO-CLOSE"), KeyboardButton(text="📤 EXPORT")],
        [KeyboardButton(text="⬅️ BACK TO SUPPORT")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_category_menu():
    """Unified, clean category selection menu for all broadcast types (Normal, Buttons, Scheduled)."""
    keyboard = [
        [KeyboardButton(text="🌐 ALL"), KeyboardButton(text="📺 YT")],
        [KeyboardButton(text="📸 IG"), KeyboardButton(text="💬 IG CC")],
        [KeyboardButton(text="🎟️ YTCODE"), KeyboardButton(text="👥 REFERRAL")],
        [KeyboardButton(text="❓ UNKNOWN")],
        [KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_category_prompt_text(title: str = "BROADCAST") -> str:
    """Build standardized category selection prompt with live user counts."""
    all_count = col_user_verification.count_documents({"vault_joined": True})
    yt_count = col_user_tracking.count_documents({"source": "YT"})
    ig_count = col_user_tracking.count_documents({"source": "IG"})
    igcc_count = col_user_tracking.count_documents({"source": "IGCC"})
    ytcode_count = col_user_tracking.count_documents({"source": "YTCODE"})
    ref_count = col_user_tracking.count_documents({"source": "REFERRAL"})
    unknown_count = col_user_tracking.count_documents({"source": "UNKNOWN"})

    return (
        f"📢 <b>{title}</b>\n\n"
        f"Select broadcast target category:\n\n"
        f"🌐 <b>ALL</b> — All active vault members ({all_count:,} users)\n"
        f"📺 <b>YT</b> — Users from YouTube links ({yt_count:,} users)\n"
        f"📸 <b>IG</b> — Users from Instagram links ({ig_count:,} users)\n"
        f"💬 <b>IG CC</b> — Users from IG CC links ({igcc_count:,} users)\n"
        f"🎟️ <b>YTCODE</b> — Users from YTCODE links ({ytcode_count:,} users)\n"
        f"👥 <b>REFERRAL</b> — Users via referral links ({ref_count:,} users)\n"
        f"❓ <b>UNKNOWN</b> — Direct starts without link ({unknown_count:,} users)\n\n"
        f"<i>Type /cancel to abort.</i>"
    )


CATEGORY_MAP = {
    "🌐 ALL": "ALL",
    "👥 ALL": "ALL",
    "ALL": "ALL",
    "📺 YT": "YT",
    "YT": "YT",
    "📸 IG": "IG",
    "IG": "IG",
    "💬 IG CC": "IGCC",
    "📎 IG CC": "IGCC",
    "IGCC": "IGCC",
    "🎟️ YTCODE": "YTCODE",
    "🔗 YTCODE": "YTCODE",
    "YTCODE": "YTCODE",
    "👥 REFERRAL": "REFERRAL",
    "REFERRAL": "REFERRAL",
    "❓ UNKNOWN": "UNKNOWN",
    "👤 UNKNOWN": "UNKNOWN",
    "UNKNOWN": "UNKNOWN"
}


def get_target_users_for_category(category: str) -> list:
    """
    THE single resolver for every broadcast path (immediate, scheduled, resend).
    Returns [{"user_id": uid}, ...] — always restricted to active, reachable vault
    members, and always excluding banned and suspended users.

    Categories: ALL, VAULT (FOMO DROP), REFERRAL, HIGH_CREDIT, AT_RISK, NEW_THIS_WEEK,
    and first-touch sources (YT, IG, IGCC, YTCODE, UNKNOWN).
    """
    from datetime import timedelta as _td
    active = {u["user_id"] for u in col_user_verification.find(
        {"vault_joined": True, "bot_unreachable": {"$ne": True}}, {"user_id": 1}
    )}

    cat = (category or "").upper().strip()
    if cat in ("ALL", "VAULT (FOMO DROP)"):
        ids = set(active)
    elif cat == "REFERRAL":
        ids = {u["user_id"] for u in col_user_tracking.find({"source": "REFERRAL"}, {"user_id": 1})}
        try:
            ids.update(col_referrals.distinct("referrer_id"))
        except Exception:
            pass
    elif cat == "HIGH_CREDIT":
        ids = {u["user_id"] for u in db["bot1_msa_credits"].find({"balance": {"$gte": 100}}, {"user_id": 1})}
    elif cat == "AT_RISK":
        cutoff = now_local() - _td(days=14)
        ids = {u["user_id"] for u in col_user_verification.find(
            {"vault_joined": True, "last_content_access_at": {"$lt": cutoff}}, {"user_id": 1})}
    elif cat == "NEW_THIS_WEEK":
        week_ago = now_local() - _td(days=7)
        ids = {u["user_id"] for u in db["bot1_msa_ids"].find({"allocated_at": {"$gte": week_ago}}, {"user_id": 1})}
    else:  # YT, IG, IGCC, YTCODE, UNKNOWN
        ids = {u["user_id"] for u in col_user_tracking.find({"source": cat}, {"user_id": 1})}

    # Bot-2-gate bans (scope "bot2") only lock someone out of the admin bot — they are
    # still Bot 1 members and keep receiving broadcasts.
    excluded = {b.get("user_id") for b in col_banned_users.find({"scope": {"$ne": "bot2"}}, {"user_id": 1})}
    excluded |= {x.get("user_id") for x in col_suspended_features.find({}, {"user_id": 1})}
    return [{"user_id": uid} for uid in ids if uid and uid in active and uid not in excluded]


def get_admin_menu():
    """Admin management submenu"""
    keyboard = [
        [KeyboardButton(text="➕ NEW ADMIN"), KeyboardButton(text="➖ REMOVE ADMIN")],
        [KeyboardButton(text="🔐 PERMISSIONS"), KeyboardButton(text="👔 MANAGE ROLES")],
        [KeyboardButton(text="🔒 LOCK/UNLOCK USER"), KeyboardButton(text="🚫 BAN CONFIG")],
        [KeyboardButton(text="📋 LIST ADMINS")],
        [KeyboardButton(text="📖 ADMINS GUIDE"), KeyboardButton(text="⬅️ MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


_ADMIN_OV_PREV = "⬅️ PREV OVERVIEW"


_ADMIN_OV_NEXT = "NEXT OVERVIEW ➡️"


_ADMIN_OV_MAX_CHARS = 2800


def _get_admin_overview_keyboard(page: int, total_pages: int) -> ReplyKeyboardMarkup:
    """Admin menu + optional overview pagination controls."""
    rows = []
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(KeyboardButton(text=_ADMIN_OV_PREV))
        if page < total_pages - 1:
            nav.append(KeyboardButton(text=_ADMIN_OV_NEXT))
        if nav:
            rows.append(nav)

    rows.extend([
        [KeyboardButton(text="➕ NEW ADMIN"), KeyboardButton(text="➖ REMOVE ADMIN")],
        [KeyboardButton(text="🔐 PERMISSIONS"), KeyboardButton(text="👔 MANAGE ROLES")],
        [KeyboardButton(text="🔒 LOCK/UNLOCK USER"), KeyboardButton(text="🚫 BAN CONFIG")],
        [KeyboardButton(text="📋 LIST ADMINS"), KeyboardButton(text="⬅️ MAIN MENU")]
    ])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def _build_admin_overview_pages(admins: list[dict]) -> list[str]:
    """Build character-safe admin overview pages with status/role/permissions."""
    role_icons = {
        "Owner": "👑", "Manager": "🔴", "Admin": "🟡", "Moderator": "🟢", "Support": "🔵"
    }

    entries = []
    for idx, a in enumerate(admins, start=1):
        uid = a.get("user_id")
        name = a.get("name", str(uid))
        role = a.get("role", "Admin")
        role_icon = role_icons.get(role, "👤")
        locked = bool(a.get("locked", False))
        status_line = "🔒 LOCKED (Inactive)" if locked else "🔓 UNLOCKED (Active)"

        perms = a.get("permissions", []) or []
        if "all" in perms:
            perms_text = "ALL"
        else:
            labels = [_PERM_LABELS.get(p, p) for p in perms]
            perms_text = ", ".join(labels) if labels else "None"

        if name == str(uid):
            title = f"{idx}. {status_line} — {role_icon} {role}"
            user_line = f"   👤 ID: {uid}"
        else:
            title = f"{idx}. {status_line} — {role_icon} {role}"
            user_line = f"   👤 {name} ({uid})"

        entries.append(
            f"{title}\n"
            f"{user_line}\n"
            f"   🔐 Permissions: {perms_text}\n"
        )

    pages = []
    current = ""
    for entry in entries:
        if current and (len(current) + len(entry) + 1) > _ADMIN_OV_MAX_CHARS:
            pages.append(current.rstrip())
            current = entry
        else:
            current += ("\n" + entry) if current else entry

    if current:
        pages.append(current.rstrip())
    return pages or ["_No sub-admins found._"]


async def _send_admin_overview_page(message: types.Message, state: FSMContext, page: int = 0):
    """Render one page of admin overview with clean details and pagination."""
    admins = list(col_admins.find({}).sort("added_at", -1))
    admin_count = len(admins)

    pages = _build_admin_overview_pages(admins) if admins else ["_No sub-admins found._"]
    total_pages = len(pages)
    page = max(0, min(page, total_pages - 1))

    await state.update_data(admin_overview_pages=pages, admin_overview_page=page)

    body = pages[page]
    header = (
        f"👥 ADMIN MANAGEMENT\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👑 Owner: MSA ({MASTER_ADMIN_ID})\n"
        f"📊 Sub-admins: {admin_count}\n"
        f"📄 Page: {page + 1}/{total_pages}\n\n"
    )

    await message.answer(
        header + body + "\n\nSelect an option:",
        reply_markup=_get_admin_overview_keyboard(page, total_pages)
    )


_ROLE_PERMISSION_TEMPLATES = {
    "Owner":     ["broadcast", "find", "traffic", "diagnosis", "shoot", "support", "backup", "terminal", "admins", "bot1"],
    "Manager":   ["broadcast", "find", "traffic", "diagnosis", "shoot", "support", "backup", "terminal", "admins", "bot1"],
    "Admin":     ["broadcast", "find", "traffic", "support", "backup"],
    "Moderator": ["support", "find", "traffic"],
    "Support":   ["support"],
}


_ROLE_DESCRIPTIONS = {
    "Owner":     ("👑", "All 10 permissions — full control"),
    "Manager":   ("🔴", "All 10 permissions — full management"),
    "Admin":     ("🟡", "Broadcast · Find · Traffic · Support · Backup"),
    "Moderator": ("🟢", "Support · Find · Traffic"),
    "Support":   ("🔵", "Support only"),
}


_PERM_LABELS = {
    'broadcast': '📢 Broadcast', 'find': '🔍 Find',
    'traffic': '📊 Traffic',    'diagnosis': '🩺 Diagnosis',
    'shoot': '📸 Shoot',        'support': '💬 Support',
    'backup': '💾 Backup',      'terminal': '🖥️ Terminal',
    'admins': '👥 Admins',      'bot1': '🤖 Bot 1',
}


def _admin_btn(admin: dict) -> str:
    """Build admin selection button label: '👤 @username (user_id)' or '👤 Name (user_id)'"""
    uid  = admin['user_id']
    name = admin.get('name', str(uid))
    # Avoid showing 'uid (uid)' when name == uid fallback
    if name == str(uid):
        return f"👤 ({uid})"
    return f"👤 {name} ({uid})"


def _parse_admin_uid(text: str) -> int:
    """Parse user_id from '👤 Name (user_id)' or '🔒 Name (user_id) — Role' button text."""
    if '(' in text and ')' in text:
        start = text.index('(') + 1
        end   = text.index(')', start)
        return int(text[start:end].strip())
    if '[' in text and ']' in text:
        return int(text.split('[')[-1].rstrip(']'))
    if ' - ' in text:
        return int(text.split(' - ')[0].strip())
    return int(text.strip())


_BOT1_MAIN_MENU_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 DASHBOARD")],
        [KeyboardButton(text="🔍 SEARCH CODE")],
        [KeyboardButton(text="📺 WATCH TUTORIAL")],
        [KeyboardButton(text="📖 AGENT GUIDE")],
        [KeyboardButton(text="📜 RULES")],
        [KeyboardButton(text="📞 SUPPORT")],
    ],
    resize_keyboard=True,
)


def get_bot1_settings_menu():
    """Bot 1 Settings Menu — TURN ON/OFF, Stats, Log."""
    settings = col_bot1_settings.find_one({"setting": "maintenance_mode"})
    is_maintenance = settings.get("value", False) if settings else False
    testing_mode = settings.get("testing_mode", False) if settings else False

    if is_maintenance:
        toggle_btn = "🟢 TURN BOT ON"
        test_toggle_btn = "🔴 DISABLE TESTING MODE" if testing_mode else "🧪 ENABLE TESTING MODE"
        keyboard = [
            [KeyboardButton(text=toggle_btn)],
            [KeyboardButton(text=test_toggle_btn)],
            [KeyboardButton(text="➕ ADD TESTER"), KeyboardButton(text="➖ REMOVE TESTER")],
            [KeyboardButton(text="📊 BOT STATS"), KeyboardButton(text="📜 OFFLINE LOG")],
            [KeyboardButton(text="📖 SETTINGS GUIDE"), KeyboardButton(text="⬅️ MAIN MENU")],
        ]
    else:
        toggle_btn = "🔴 TURN BOT OFF"
        keyboard = [
            [KeyboardButton(text=toggle_btn)],
            [KeyboardButton(text="📊 BOT STATS"), KeyboardButton(text="📜 OFFLINE LOG")],
            [KeyboardButton(text="📖 SETTINGS GUIDE"), KeyboardButton(text="⬅️ MAIN MENU")],
        ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def reindex_broadcasts():
    """Re-number all immediate/sent broadcasts sequentially (1, 2, 3, ...) with no gaps.
    Excludes scheduled broadcasts (is_scheduled=True). Updates both br_index and index."""
    try:
        normal_filter = {"$or": [{"is_scheduled": False}, {"is_scheduled": {"$exists": False}}]}
        col_broadcasts.update_many(normal_filter, {"$unset": {"br_index": "", "index": ""}})
        all_brd = list(col_broadcasts.find(normal_filter, {"_id": 1}).sort("_id", 1))
        # Pass 1: Assign negative temporary index & unique ID to prevent index collisions
        for idx_temp, doc in enumerate(all_brd, start=1):
            col_broadcasts.update_one(
                {"_id": doc["_id"]},
                {"$set": {"br_index": -idx_temp, "index": -idx_temp, "broadcast_id": f"temp_{doc['_id']}", "is_scheduled": False}}
            )
        # Pass 2: Assign final sequential 1, 2, 3... and brd1, brd2, brd3...
        for new_idx, doc in enumerate(all_brd, start=1):
            col_broadcasts.update_one(
                {"_id": doc["_id"]},
                {"$set": {"br_index": new_idx, "index": new_idx, "broadcast_id": f"brd{new_idx}", "is_scheduled": False}}
            )
        print(f"🔄 Reindexed {len(all_brd)} immediate broadcasts sequentially (br_index: 1..{len(all_brd)}).")
    except Exception as e:
        logger.error(f"[REINDEX] Error during broadcast reindex: {e}")


def get_next_broadcast_id():
    """Get next sequential broadcast ID (brd1, brd2, etc.) guaranteed unique for immediate blasts."""
    filter_norm = {"$or": [{"is_scheduled": False}, {"is_scheduled": {"$exists": False}}]}
    existing_ids = set(doc.get("broadcast_id") for doc in col_broadcasts.find(filter_norm, {"broadcast_id": 1}) if doc.get("broadcast_id"))
    
    max_idx = 0
    for doc in col_broadcasts.find(filter_norm, {"br_index": 1, "index": 1}):
        try:
            idx = int(doc.get("br_index") if doc.get("br_index") is not None else doc.get("index", 0))
            if idx > max_idx:
                max_idx = idx
        except Exception:
            pass

    candidate_idx = max(len(existing_ids) + 1, max_idx + 1)
    while f"brd{candidate_idx}" in existing_ids:
        candidate_idx += 1
        
    return f"brd{candidate_idx}", candidate_idx


def normalize_scheduled_broadcast_ids() -> int:
    """Restore scheduled broadcast IDs to schbrdN and remove any stray normal index field."""
    fixed = 0
    try:
        for doc in col_broadcasts.find({"is_scheduled": True, "sched_index": {"$exists": True}}):
            sched_idx = doc.get("sched_index")
            if sched_idx is None:
                continue
            desired_id = f"schbrd{int(sched_idx)}"
            update_doc = {"$unset": {"index": ""}}
            if doc.get("broadcast_id") != desired_id:
                update_doc["$set"] = {"broadcast_id": desired_id}
            col_broadcasts.update_one({"_id": doc["_id"]}, update_doc)
            fixed += 1
        if fixed:
            print(f"🔧 Normalized {fixed} scheduled broadcast id(s) to schbrdN format.")
    except Exception as e:
        logger.error(f"[BROADCAST_ID_NORMALIZE] Error normalizing scheduled IDs: {e}")
    return fixed


def _build_inline_keyboard(buttons_data: list) -> InlineKeyboardMarkup | None:
    """Build InlineKeyboardMarkup from buttons list in DB."""
    if not buttons_data or not isinstance(buttons_data, list):
        return None
    keyboard = []
    for btn in buttons_data:
        if isinstance(btn, dict):
            text = btn.get("text", "Click Here")
            url = btn.get("url")
            cb = btn.get("callback_data")
            if url:
                keyboard.append([InlineKeyboardButton(text=text, url=url)])
            elif cb:
                keyboard.append([InlineKeyboardButton(text=text, callback_data=cb)])
    return InlineKeyboardMarkup(inline_keyboard=keyboard) if keyboard else None


_CAPTION_MAX = 1024  # Telegram hard limit for media captions


async def _send_broadcast_item(bot_instance, uid: int, text: str, media_type: str = None, media_file_id: str = None, reply_markup=None):
    """
    Send text or rich media (photo, video, document, animation) with caption & inline keyboard.
    - Captions over Telegram's 1024-char limit: media is sent bare, then the full text
      (previously the send failed for EVERY recipient).
    - Telegram flood control (RetryAfter): waits the requested time and retries (up to 2x)
      instead of silently dropping that user.
    """
    safe_text = str(text).strip() if text is not None else ""
    senders = {
        "photo": ("send_photo", "photo"),
        "video": ("send_video", "video"),
        "document": ("send_document", "document"),
        "animation": ("send_animation", "animation"),
    }

    async def _once():
        if media_type in senders and media_file_id:
            meth, arg = senders[media_type]
            if len(safe_text) <= _CAPTION_MAX:
                return await getattr(bot_instance, meth)(
                    uid, **{arg: media_file_id}, caption=safe_text or None,
                    parse_mode="HTML", reply_markup=reply_markup)
            await getattr(bot_instance, meth)(uid, **{arg: media_file_id})
            return await bot_instance.send_message(uid, safe_text, parse_mode="HTML", reply_markup=reply_markup)
        return await bot_instance.send_message(
            uid, safe_text or "📢 <b>MSA NODE Announcement</b>", parse_mode="HTML", reply_markup=reply_markup)

    for attempt in range(3):
        try:
            return await _once()
        except TelegramRetryAfter as e:
            if attempt == 2:
                raise
            await asyncio.sleep(e.retry_after + 1)


def _parse_custom_buttons(text_input: str) -> list:
    """Parse custom button input like 'Claim Offer | https://link.com' or preset text."""
    buttons = []
    if not text_input or text_input in ["⏩ SKIP BUTTONS", "NONE"]:
        return []
    for line in text_input.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        if "|" in line:
            parts = line.split("|", 1)
            buttons.append({"text": parts[0].strip(), "url": parts[1].strip()})
        elif line == "🎁 CLAIM OFFER":
            buttons.append({"text": "🎁 Claim Special Offer", "url": "https://t.me/msanode"})
        elif line == "📖 VIEW GUIDE":
            buttons.append({"text": "📖 View Guide & Tutorials", "url": "https://t.me/msanode"})
        elif line == "💬 CONTACT SUPPORT":
            buttons.append({"text": "💬 Contact Live Support", "url": "https://t.me/msanode"})
        else:
            buttons.append({"text": line, "url": "https://t.me/msanode"})
    return buttons

