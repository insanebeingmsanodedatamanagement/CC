"""Bot 1 module: `bot1.handlers.admin`."""
from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram import Router
from datetime import timedelta
from aiogram import types

from bot1.config import DEAD_USER_CLEANUP_DAYS, GHOST_USER_CLEANUP_DAYS, OWNER_ID, bot, health_stats, logger, normalize_local_dt, now_local
from bot1.database import client, col_banned_users, col_bot1_settings, col_broadcasts, col_msa_credits, col_msa_ids, col_referrals, col_reviews, col_support_tickets, col_suspended_features, col_user_verification, db
from bot1.keyboards import get_user_menu
from bot1.schedulers.core import TICKET_EXPIRE_DAYS
from bot1.services.anti_spam import rate_limit
from bot1.states import ResetDataStates

router = Router(name="admin")

@router.message(Command("delete"))
@rate_limit(5.0)  # 5 second cooldown for delete command (admin only)
async def cmd_delete_user(message: types.Message):
    """Delete user verification data (Owner only - for testing)"""
    # Only owner can use this command
    if message.from_user.id != OWNER_ID:
        await message.answer("❌ This command is only for the owner.", parse_mode=ParseMode.MARKDOWN)
        return
    
    # Get user ID from command
    try:
        parts = message.text.split()
        if len(parts) < 2:
            await message.answer(
                "**Usage:** `/delete <user_id>`\n\nExample: `/delete 123456789`",
                parse_mode=ParseMode.MARKDOWN
            )
            return
        
        target_user_id = int(parts[1])
        
        # Get MSA+ ID before deletion (for confirmation message)
        msa_record = col_msa_ids.find_one({"user_id": target_user_id})
        deleted_msa_id = msa_record['msa_id'] if msa_record else None
        
        # Delete from both collections
        result_verification = col_user_verification.delete_one({"user_id": target_user_id})
        result_msa = col_msa_ids.delete_one({"user_id": target_user_id})
        
        if result_verification.deleted_count > 0 or result_msa.deleted_count > 0:
            msa_info = f"\n🆔 **MSA+ ID Deleted**: `{deleted_msa_id}`" if deleted_msa_id else ""
            await message.answer(
                f"✅ **User Deleted**\n\n**User ID:** `{target_user_id}`{msa_info}\n\nVerification data has been removed from database.\n\nThis user will be treated as a new user on next /start.\n\n🔄 **Note**: The MSA+ ID `{deleted_msa_id}` is now available for reassignment.",
                parse_mode=ParseMode.MARKDOWN
            )
            logger.info(f"Owner {message.from_user.id} deleted user {target_user_id} (MSA+ ID: {deleted_msa_id}) from database")
        else:
            await message.answer(
                f"❌ **User Not Found**\n\n**User ID:** `{target_user_id}`\n\nNo verification data found in database.",
                parse_mode=ParseMode.MARKDOWN
            )
    except ValueError:
        await message.answer(
            "❌ **Invalid User ID**\n\nPlease provide a valid numeric user ID.",
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception as e:
        await message.answer(f"❌ **Error:** {str(e)}", parse_mode=ParseMode.MARKDOWN)
        logger.error(f"Error in delete command: {e}")


@router.message(Command("ticket_stats"))
@rate_limit(5.0)
async def cmd_ticket_stats(message: types.Message):
    """Display ticket statistics (Admin only command)"""
    # Only owner/admin can use this
    if message.from_user.id != OWNER_ID:
        return
    
    try:
        # Count tickets by status
        open_count = col_support_tickets.count_documents({"status": "open"})
        resolved_count = col_support_tickets.count_documents({"status": "resolved"})
        archived_count = col_support_tickets.count_documents({"status": "archived"})
        total_count = open_count + resolved_count + archived_count
        
        # Get recent tickets (last 24 hours)
        yesterday = now_local() - timedelta(days=1)
        recent_count = col_support_tickets.count_documents({
            "created_at": {"$gte": yesterday}
        })
        
        # Get tickets to be archived soon (resolved > 6 days ago)
        expire_soon_date = now_local() - timedelta(days=TICKET_EXPIRE_DAYS - 1)
        expire_date = now_local() - timedelta(days=TICKET_EXPIRE_DAYS)
        expire_soon_count = col_support_tickets.count_documents({
            "status": "resolved",
            "resolved_at": {"$gte": expire_date, "$lt": expire_soon_date}
        })
        
        await message.answer(
        f"📊 **SUPPORT TICKET STATISTICS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**📋 Overall Status:**\n"
            f"• Total Tickets: `{total_count}`\n"
            f"• 🔴 Open: `{open_count}`\n"
            f"• 🟢 Resolved: `{resolved_count}`\n"
            f"• 🗄️ Archived: `{archived_count}`\n\n"
            f"**📅 Recent Activity:**\n"
            f"• Last 24 Hours: `{recent_count}` new tickets\n\n"
            f"**🗑️ Auto-Archive System:**\n"
            f"• Archive After: `{TICKET_EXPIRE_DAYS} days`\n"
            f"• Expiring Soon: `{expire_soon_count}` tickets\n"
            f"• Status: ✅ Active\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Auto-cleanup runs every 24 hours_",
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"Admin {message.from_user.id} viewed ticket statistics")
        
    except Exception as e:
        await message.answer(f"❌ **Error:** {str(e)}", parse_mode=ParseMode.MARKDOWN)
        logger.error(f"Error in ticket stats: {e}")


@router.message(Command("health"))
@rate_limit(5.0)
async def cmd_bot_health(message: types.Message):
    """Display bot health status (Owner only command)"""
    # Only owner can use this
    if message.from_user.id != OWNER_ID:
        return
    
    try:
        # Calculate uptime (safe against aware vs naive datetimes)
        _start_dt = normalize_local_dt(health_stats["bot_start_time"]) or now_local()
        uptime = now_local() - _start_dt
        days = int(uptime.total_seconds() // 86400)
        hours = int((uptime.total_seconds() % 86400) // 3600)
        minutes = int((uptime.total_seconds() % 3600) // 60)
        
        # Check database status
        db_status = "❌ OFFLINE"
        try:
            client.admin.command('ping')
            db_status = "✅ ONLINE"
        except Exception:
            pass
        
        # Check bot status
        bot_status = "❌ ERROR"
        try:
            me = await bot.get_me()
            bot_status = f"✅ ONLINE (@{me.username})"
        except Exception:
            pass
        
        # Last error info
        last_error_info = "None"
        if health_stats["last_error"]:
            _last_err_dt = normalize_local_dt(health_stats["last_error"]) or now_local()
            time_since = now_local() - _last_err_dt
            mins_ago = int(max(0, time_since.total_seconds()) // 60)
            last_error_info = f"{mins_ago} minutes ago"
        
        # Calculate success rate
        total_errors = health_stats["errors_caught"]
        healed = health_stats["auto_healed"]
        success_rate = (healed / total_errors * 100) if total_errors > 0 else 100
        
        await message.answer(
        f"🏥 **BOT HEALTH STATUS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**⚡ System Status:**\n"
            f"• Bot: {bot_status}\n"
            f"• Database: {db_status}\n"
            f"• Health Monitor: ✅ Active\n"
            f"• Auto-Healer: ✅ Active\n\n"
            f"**⏱️ Uptime:**\n"
            f"• Running: {days}d {hours}h {minutes}m\n"
            f"• Started: {health_stats['bot_start_time'].strftime('%b %d, %I:%M %p')}\n\n"
            f"**📊 Error Statistics:**\n"
            f"• Total Caught: `{total_errors}`\n"
            f"• Auto-Healed: `{healed}`\n"
            f"• Manual Fixes: `{total_errors - healed}`\n"
            f"• Success Rate: `{success_rate:.1f}%`\n"
            f"• Owner Alerts: `{health_stats['owner_notified']}`\n\n"
            f"**🕐 Last Error:**\n"
            f"• {last_error_info}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Health checks run automatically every hour_",
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"Owner {message.from_user.id} checked bot health")
        
    except Exception as e:
        await message.answer(f"❌ **Error:** {str(e)}", parse_mode=ParseMode.MARKDOWN)
        logger.error(f"Error in health command: {e}")


@router.message(Command("dead_users"))
@rate_limit(5.0)
async def cmd_dead_users(message: types.Message):
    """Owner-only: show dead / ghost / inactive user pipeline statistics."""
    if message.from_user.id != OWNER_ID:
        return
    try:
        now = now_local()

        # Active vault members
        active = col_user_verification.count_documents({"vault_joined": True})

        # Phase 1 — left vault, MSA ID still held (0–30 days out)
        phase1 = col_user_verification.count_documents({
            "vault_joined": False,
            "vault_left_at": {"$exists": True}
        })

        # Phase 2 — MSA ID deleted, user_verification record pending cleanup (30–90 days)
        phase2 = col_user_verification.count_documents({
            "msa_cleared_at": {"$exists": True}
        })
        # Breakdown: how many are already past DEAD_USER_CLEANUP_DAYS
        dead_cutoff = now - timedelta(days=DEAD_USER_CLEANUP_DAYS)
        phase2_overdue = col_user_verification.count_documents({
            "msa_cleared_at": {"$exists": True, "$lt": dead_cutoff}
        })

        # Ghost users — /started but never joined vault
        ghost_total = col_user_verification.count_documents({
            "ever_verified": False,
            "vault_joined":  False,
            "vault_left_at":  {"$exists": False},
            "msa_cleared_at": {"$exists": False},
        })
        ghost_cutoff = now - timedelta(days=GHOST_USER_CLEANUP_DAYS)
        ghost_overdue = col_user_verification.count_documents({
            "ever_verified": False,
            "vault_joined":  False,
            "vault_left_at":  {"$exists": False},
            "msa_cleared_at": {"$exists": False},
            "first_start":    {"$lt": ghost_cutoff},
        })

        total_docs = col_user_verification.count_documents({})
        # Exclude retired MSA IDs (from RESET USER DATA) — only count active members
        total_msa  = col_msa_ids.count_documents({"retired": {"$ne": True}})

        bot_blocked_total = col_user_verification.count_documents({"bot_unreachable": True})
        bot_blocked_vault  = col_user_verification.count_documents({"bot_unreachable": True, "vault_joined": True})
        bot_blocked_never  = col_user_verification.count_documents({"bot_unreachable": True, "vault_joined": False})

        await message.answer(
        f"💬 **DEAD USER PIPELINE — /dead\\_users**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📄 **user\\_verification docs:** `{total_docs}`\n"
            f"🆔 **Active MSA IDs:**  `{total_msa}`\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ **Active vault members:** `{active}`\n\n"
            f"⌚ **Phase 1 — Left vault, MSA ID held** _(0–30 days)_\n"
            f"   `{phase1}` users pending reminders / ID release\n\n"
            f"🗑️ **Phase 2 — MSA ID released, record pending purge** _(30–90 days)_\n"
            f"   `{phase2}` total  ·  `{phase2_overdue}` overdue (≥{DEAD_USER_CLEANUP_DAYS}d, next run clears them)\n\n"
            f"👻 **Ghost users** _(registered, never joined vault)_\n"
            f"   `{ghost_total}` total  ·  `{ghost_overdue}` overdue (≥{GHOST_USER_CLEANUP_DAYS}d, next run clears them)\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🚫 **Bot Blocked / Unreachable users:** `{bot_blocked_total}`\n"
            f"   ├ Blocked *while in vault:* `{bot_blocked_vault}`\n"
            f"   └ Blocked *before joining:* `{bot_blocked_never}`\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏱ Phase-1 cleanup: **30 days** after vault leave\n"
            f"⏱ Phase-2 purge:    **{DEAD_USER_CLEANUP_DAYS} days** after MSA-ID release\n"
            f"⏱ Ghost purge:      **{GHOST_USER_CLEANUP_DAYS} days** after first /start\n"
            "_(monitor runs every 6 hours automatically)_",
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"Owner {message.from_user.id} checked dead user stats")
    except Exception as e:
        await message.answer(f"\u274c dead_users error: `{str(e)[:200]}`", parse_mode=ParseMode.MARKDOWN)
        logger.error(f"cmd_dead_users error: {e}")


@router.message(Command("resetdata"))
@rate_limit(10.0)
async def cmd_resetdata(message: types.Message, state: FSMContext):
    """OWNER-ONLY: Full data reset for Bot 1, Bot 2 or Bot 3 — double-confirm required."""
    if message.from_user.id != OWNER_ID:
        return
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🤖 RESET BOT 1 DATA"), KeyboardButton(text="🤖 RESET BOT 2 DATA")],
            [KeyboardButton(text="🤖 RESET BOT 3 DATA")],
            [KeyboardButton(text="❌ CANCEL RESET")]
        ],
        resize_keyboard=True
    )
    await state.set_state(ResetDataStates.selecting_reset_target)
    await message.answer(
        "⚠️ **RESET BOT DATA — OWNER ONLY**\n\n"
        "This will **permanently delete ALL data** for the selected bot.\n"
        "Backup records are always preserved and not affected.\n\n"
        "Select which bot's data to reset:",
        reply_markup=keyboard,
        parse_mode=ParseMode.MARKDOWN
    )


@router.message(ResetDataStates.selecting_reset_target, ~F.text.startswith("/"))
async def reset_select_target(message: types.Message, state: FSMContext):
    """Step 2 — Store target, display scope, request first CONFIRM."""
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return

    text = message.text

    if text == "❌ CANCEL RESET":
        await state.clear()
        await message.answer(
            "✅ Reset cancelled.",
            reply_markup=get_user_menu(message.from_user.id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if text == "🤖 RESET BOT 1 DATA":
        target = "bot1"
        label  = "Bot 1"
        scope  = (
            "• `bot1_user_verification`\n"
            "• `bot1_msa_ids`\n"
            "• `bot1_support_tickets`\n"
            "• `bot1_banned_users`\n"
            "• `bot1_suspended_features`\n"
            "• `bot1_referrals`\n"
            "• `bot1_reviews`\n"
            "• `bot1_msa_credits`\n"
            "• `bot1_settings`\n"
            "• `bot1_permanently_banned_msa`\n"
            "• `bot1_offline_log`\n"
            "• `bot1_state_persistence`\n"
        )
    elif text == "🤖 RESET BOT 2 DATA":
        target = "bot2"
        label  = "Bot 2"
        scope  = (
            "• `bot2_user_tracking`\n"
            "• `bot2_broadcasts`\n"
            "• `bot2_cleanup_logs`\n"
            "• `bot2_access_attempts`\n"
            "• `bot2_live_terminal_logs`\n"
            "• `bot2_admins`\n\n"
        )
    elif text == "🤖 RESET BOT 3 DATA":
        target = "bot3"
        label  = "Bot 3"
        scope  = (
            "• `bot3_pdfs`\n"
            "• `bot3_ig_content`\n"
            "• `bot3_rewards`\n"
            "• `bot3_store_items`\n"
            "• `bot3_milestones`\n"
            "• `bot3_tutorials`\n"
            "• `bot3_logs`\n"
            "• `bot3_settings`\n"
            "• `bot3_admins`\n"
            "• `bot3_banned_users`\n"
            "• `bot3_user_activity`\n"
            "• `bot3_state`\n\n"
        )
    else:
        await message.answer(
            "❌ Invalid choice. Select **BOT 1**, **BOT 2**, **BOT 3** or press **CANCEL RESET**.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    await state.update_data(reset_target=target)
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL RESET")]],
        resize_keyboard=True
    )
    await state.set_state(ResetDataStates.waiting_for_confirm1)
    await message.answer(
        f"⚠️ **CONFIRM RESET — STEP 1 of 2**\n\n"
        f"You are about to permanently delete ALL **{label}** data:\n\n"
        f"{scope}\n"
        f"✅ Backups are **NOT** included and remain intact.\n\n"
        f"🔴 This action **cannot be undone**.\n\n"
        "Type `CONFIRM` to continue, or press ❌ CANCEL RESET:",
        reply_markup=cancel_kb,
        parse_mode=ParseMode.MARKDOWN
    )


@router.message(ResetDataStates.waiting_for_confirm1, ~F.text.startswith("/"))
async def reset_confirm1(message: types.Message, state: FSMContext):
    """Step 3 — Validate CONFIRM then show final DELETE prompt."""
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return

    if message.text == "❌ CANCEL RESET":
        await state.clear()
        await message.answer(
            "✅ Reset cancelled.",
            reply_markup=get_user_menu(message.from_user.id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if message.text != "CONFIRM":
        await message.answer(
            "❌ You must type exactly `CONFIRM` (all caps) to proceed, "
            "or press ❌ CANCEL RESET.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    data  = await state.get_data()
    target = data.get("reset_target")
    label = "Bot 1" if target == "bot1" else ("Bot 2" if target == "bot2" else "Bot 3")
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL RESET")]],
        resize_keyboard=True
    )
    await state.set_state(ResetDataStates.waiting_for_confirm2)
    await message.answer(
        f"🔴 **FINAL WARNING — STEP 2 of 2**\n\n"
        f"You are about to permanently erase ALL **{label}** data.\n\n"
        f"⛔ **THIS CANNOT BE UNDONE.** Every {label} record will be deleted.\n\n"
        f"Backups remain intact. Only {label} data is affected.\n\n"
        f"Type `DELETE` to execute the full {label} data wipe, "
        "or press ❌ CANCEL RESET:",
        reply_markup=cancel_kb,
        parse_mode=ParseMode.MARKDOWN
    )


@router.message(ResetDataStates.waiting_for_confirm2, ~F.text.startswith("/"))
async def reset_confirm2(message: types.Message, state: FSMContext):
    """Step 4 — Validate DELETE then execute targeted delete_many on ONLY the chosen collections."""
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return

    if message.text == "❌ CANCEL RESET":
        await state.clear()
        await message.answer(
            "✅ Reset cancelled.",
            reply_markup=get_user_menu(message.from_user.id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if message.text != "DELETE":
        await message.answer(
            "❌ You must type exactly `DELETE` (all caps) to execute, "
            "or press ❌ CANCEL RESET.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    data   = await state.get_data()
    target = data.get("reset_target")
    if target not in ("bot1", "bot2", "bot3"):
        # Lost/expired selection: never report a fake "reset complete"
        await state.clear()
        await message.answer(
            "⚠️ Reset session expired — nothing was deleted. Run /resetdata again.",
            reply_markup=get_user_menu(message.from_user.id),
        )
        return
    label  = {"bot1": "Bot 1", "bot2": "Bot 2", "bot3": "Bot 3"}[target]

    try:
        results: dict[str, int] = {}

        if target == "bot1":
            results["bot1_user_verification"] = col_user_verification.delete_many({}).deleted_count
            results["bot1_msa_ids"] = col_msa_ids.delete_many({}).deleted_count
            results["bot1_support_tickets"] = col_support_tickets.delete_many({}).deleted_count
            results["bot1_banned_users"] = col_banned_users.delete_many({}).deleted_count
            results["bot1_suspended_features"] = col_suspended_features.delete_many({}).deleted_count
            results["bot1_referrals"] = col_referrals.delete_many({}).deleted_count
            results["bot1_reviews"] = col_reviews.delete_many({}).deleted_count
            results["bot1_msa_credits"] = col_msa_credits.delete_many({}).deleted_count
            results["bot1_settings"] = col_bot1_settings.delete_many({}).deleted_count
            results["bot1_permanently_banned_msa"] = db["bot1_permanently_banned_msa"].delete_many({}).deleted_count
            results["bot1_offline_log"] = db["bot1_offline_log"].delete_many({}).deleted_count
            results["bot1_state_persistence"] = db["bot1_state_persistence"].delete_many({}).deleted_count

        elif target == "bot2":
            results["bot2_user_tracking"] = db["bot2_user_tracking"].delete_many({}).deleted_count
            results["bot2_broadcasts"] = col_broadcasts.delete_many({}).deleted_count
            results["bot2_cleanup_logs"] = db["bot2_cleanup_logs"].delete_many({}).deleted_count
            results["bot2_access_attempts"] = db["bot2_access_attempts"].delete_many({}).deleted_count
            results["bot2_live_terminal_logs"] = db["bot2_live_terminal_logs"].delete_many({}).deleted_count
            results["bot2_admins"] = db["bot2_admins"].delete_many({}).deleted_count

        elif target == "bot3":
            results["bot3_pdfs"] = db["bot3_pdfs"].delete_many({}).deleted_count
            results["bot3_ig_content"] = db["bot3_ig_content"].delete_many({}).deleted_count
            results["bot3_rewards"] = db["bot3_rewards"].delete_many({}).deleted_count
            results["bot3_store_items"] = db["bot3_store_items"].delete_many({}).deleted_count
            results["bot3_milestones"] = db["bot3_milestones"].delete_many({}).deleted_count
            results["bot3_tutorials"] = db["bot3_tutorials"].delete_many({}).deleted_count
            results["bot3_logs"] = db["bot3_logs"].delete_many({}).deleted_count
            results["bot3_settings"] = db["bot3_settings"].delete_many({}).deleted_count
            results["bot3_admins"] = db["bot3_admins"].delete_many({}).deleted_count
            results["bot3_banned_users"] = db["bot3_banned_users"].delete_many({}).deleted_count
            results["bot3_user_activity"] = db["bot3_user_activity"].delete_many({}).deleted_count
            results["bot3_state"] = db["bot3_state"].delete_many({}).deleted_count

        total     = sum(results.values())
        breakdown = "\n".join(f"  • `{k}`: {v:,}" for k, v in results.items())

        await state.clear()
        await message.answer(
        f"✅ **{label.upper()} DATA RESET COMPLETE**\n\n"
        f"🗑️ Total records deleted: **{total:,}**\n\n"
        f"**Breakdown:**\n{breakdown}\n\n"
            f"✅ Backups remain intact.\n"
            f"✅ Only {label} data was affected.",
            reply_markup=get_user_menu(message.from_user.id),
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"OWNER {message.from_user.id} executed full {label} data reset — {total} records deleted.")

    except Exception as e:
        await state.clear()
        await message.answer(
        f"❌ **RESET FAILED**\n\n{str(e)}\n\nPartial deletion may have occurred.",
        reply_markup=get_user_menu(message.from_user.id),
        parse_mode=ParseMode.MARKDOWN
        )
