"""Bot 2 module: `bot2.handlers.shoot`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
from datetime import datetime
from datetime import timedelta
import asyncio

from bot2.config import MASTER_ADMIN_ID, OWNER_ID, bot, bot_1, logger, now_local, safe_format_date
from bot2.database import col_admins, col_banned_users, col_msa_ids, col_permanently_banned_msa, col_referrals, col_reviews, col_support_tickets, col_suspended_features, col_user_tracking, col_user_verification, db
from bot2.services.core_services import ShootStates, _esc_md, has_permission, log_action

router = Router(name="bot2_shoot")

def _resolve_user(search_input: str):
    """
    Cross-collection multi-field user lookup for all SHOOT action handlers.
    Supports: MSA ID (exact or prefix), User ID, @username, and First Name starting letters.
    Checks col_user_tracking, col_msa_ids, and col_user_verification.
    Returns a merged dict or None if not found.
    """
    s = search_input.strip()
    if not s:
        return None

    import re
    clean_uname = s.lstrip("@").strip()

    tracking_doc = None
    msa_doc = None
    verif_doc = None

    # 1. MSA ID search (e.g. MSA001 or MSA)
    if s.upper().startswith("MSA"):
        msa_code = s.upper()
        msa_rx = re.compile(f"^{re.escape(msa_code)}", re.IGNORECASE)
        msa_doc = col_msa_ids.find_one({"msa_id": msa_rx})
        tracking_doc = col_user_tracking.find_one({"msa_id": msa_rx})

    # 2. Exact numeric User ID search
    elif s.isdigit():
        uid = int(s)
        tracking_doc = col_user_tracking.find_one({"user_id": uid})
        msa_doc = col_msa_ids.find_one({"user_id": uid})
        verif_doc = col_user_verification.find_one({"user_id": uid})

    # 3. Username / Name search
    if not tracking_doc and not msa_doc and clean_uname:
        prefix_rx = re.compile(f"^{re.escape(clean_uname)}", re.IGNORECASE)
        at_prefix_rx = re.compile(f"^@{re.escape(clean_uname)}", re.IGNORECASE)

        # Search username first
        tracking_doc = col_user_tracking.find_one({"$or": [{"username": prefix_rx}, {"username": at_prefix_rx}]})
        if not tracking_doc:
            msa_doc = col_msa_ids.find_one({"$or": [{"username": prefix_rx}, {"username": at_prefix_rx}]})

        # Search first_name if username not found
        if not tracking_doc and not msa_doc:
            tracking_doc = col_user_tracking.find_one({"first_name": prefix_rx})
        if not tracking_doc and not msa_doc:
            msa_doc = col_msa_ids.find_one({"first_name": prefix_rx})
        if not tracking_doc and not msa_doc:
            verif_doc = col_user_verification.find_one({"first_name": prefix_rx})

    if not tracking_doc and not msa_doc and not verif_doc:
        return None

    # Cross-link missing records by user_id
    target_uid = (tracking_doc or msa_doc or verif_doc).get("user_id")
    if target_uid:
        if not tracking_doc:
            tracking_doc = col_user_tracking.find_one({"user_id": target_uid})
        if not msa_doc:
            msa_doc = col_msa_ids.find_one({"user_id": target_uid})
        if not verif_doc:
            verif_doc = col_user_verification.find_one({"user_id": target_uid})

    return {
        "user_id":     target_uid,
        "msa_id":      (msa_doc or {}).get("msa_id") or (tracking_doc or {}).get("msa_id", "N/A"),
        "first_name":  (tracking_doc or {}).get("first_name") or (msa_doc or {}).get("first_name") or (verif_doc or {}).get("first_name", "Unknown"),
        "username":    (tracking_doc or {}).get("username") or (msa_doc or {}).get("username", "N/A"),
        "source":      (tracking_doc or {}).get("source", "N/A"),
        "first_start": (tracking_doc or {}).get("first_start"),
        "last_start":  (tracking_doc or {}).get("last_start"),
        "assigned_at": (msa_doc or {}).get("assigned_at"),
    }


def get_ban_menu():
    """Ban Management submenu"""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚫 BAN USER"), KeyboardButton(text="⏰ TEMPORARY BAN")],
            [KeyboardButton(text="✅ UNBAN USER"), KeyboardButton(text="📜 BANNED LIST")],
            [KeyboardButton(text="⬅️ SHOOT MENU")]
        ],
        resize_keyboard=True
    )


def get_suspend_menu():
    """Feature Suspension submenu"""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⏸️ SUSPEND FEATURES"), KeyboardButton(text="▶️ UNSUSPEND")],
            [KeyboardButton(text="📜 SUSPENDED LIST")],
            [KeyboardButton(text="⬅️ SHOOT MENU")]
        ],
        resize_keyboard=True
    )


def get_shoot_menu():
    """Shoot (Admin Control) main menu"""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚫 BAN OPTIONS"), KeyboardButton(text="⏸️ SUSPEND OPTIONS")],
            [KeyboardButton(text="🔍 SEARCH USER"), KeyboardButton(text="💬 DIRECT WARNING")],
            [KeyboardButton(text="🗑️ DELETE USER"), KeyboardButton(text="🔄 RESET USER DATA")],
            [KeyboardButton(text="📖 SHOOT GUIDE"), KeyboardButton(text="⬅️ MAIN MENU")]
        ],
        resize_keyboard=True
    )


@router.message(F.text == "📸 SHOOT")
async def shoot_handler(message: types.Message, state: FSMContext):
    """Shoot (Admin Control) feature - User management"""
    if not await has_permission(message.from_user.id, "shoot"):
        await message.answer("⛔ You don't have permission to use SHOOT.", parse_mode="Markdown")
        return
    await state.clear()
    await message.answer(
        "📸 **SHOOT - ADMIN CONTROL**\n\n"
        "Manage users and their access:\n\n"
        "🚫 **BAN OPTIONS** - Permanent ban, temporary ban, unban & ban list\n"
        "⏸️ **SUSPEND OPTIONS** - Feature suspension & unsuspend management\n"
        "🔍 **SEARCH USER** - View detailed user info\n"
        "💬 **DIRECT WARNING** - Send direct warning message\n"
        "🗑️ **DELETE USER** - Permanently remove user\n"
        "🔄 **RESET USER DATA** - Reset user status\n\n"
        "⚠️ **Warning:** These actions directly affect Bot 1 users.",
        reply_markup=get_shoot_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text.in_({"🚫 BAN OPTIONS", "🚫 BAN MENU", "🚫 BAN MANAGEMENT"}))
async def ban_options_handler(message: types.Message, state: FSMContext):
    """Ban options submenu"""
    if not await has_permission(message.from_user.id, "shoot"):
        await message.answer("⛔ You don't have permission to use SHOOT.", parse_mode="Markdown")
        return
    await state.clear()
    await message.answer(
        "🚫 **BAN MANAGEMENT**\n\n"
        "Select a ban operation:\n\n"
        "• 🚫 **BAN USER** - Block all bot access permanently\n"
        "• ⏰ **TEMPORARY BAN** - Ban user for set duration (1h, 24h, etc.)\n"
        "• ✅ **UNBAN USER** - Restore bot access\n"
        "• 📜 **BANNED LIST** - View active bans & timers",
        reply_markup=get_ban_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text.in_({"⏸️ SUSPEND OPTIONS", "⏸️ SUSPEND MENU", "⏸️ SUSPEND MANAGEMENT"}))
async def suspend_options_handler(message: types.Message, state: FSMContext):
    """Suspend options submenu"""
    if not await has_permission(message.from_user.id, "shoot"):
        await message.answer("⛔ You don't have permission to use SHOOT.", parse_mode="Markdown")
        return
    await state.clear()
    await message.answer(
        "⏸️ **FEATURE SUSPENSION MANAGEMENT**\n\n"
        "Select a feature suspension action:\n\n"
        "• ⏸️ **SUSPEND FEATURES** - Disable specific features for a user\n"
        "• ▶️ **UNSUSPEND** - Remove feature suspensions\n"
        "• 📜 **SUSPENDED LIST** - View active feature suspensions",
        reply_markup=get_suspend_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "⬅️ SHOOT MENU")
async def shoot_menu_back_handler(message: types.Message, state: FSMContext):
    """Return to main SHOOT menu"""
    await shoot_handler(message, state)


@router.message(F.text == "📜 SUSPENDED LIST")
async def suspended_list_handler(message: types.Message, state: FSMContext):
    """Show list of feature-suspended users"""
    if not await has_permission(message.from_user.id, "shoot"):
        await message.answer("⛔ You don't have permission to use SHOOT.", parse_mode="Markdown")
        return
    
    suspended_docs = list(col_suspended_features.find({}))
    if not suspended_docs:
        await message.answer(
            "✅ **NO SUSPENDED USERS**\n\n"
            "There are currently no users with feature suspensions.",
            reply_markup=get_suspend_menu(),
            parse_mode="Markdown"
        )
        return

    msg = f"📜 **FEATURE SUSPENDED USERS ({len(suspended_docs)})**\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    
    for idx, doc in enumerate(suspended_docs[:20], 1):
        uid = doc.get("user_id")
        msa_id = doc.get("msa_id", "N/A")
        features = doc.get("bot1_suspended_features", [])
        feat_str = ", ".join([f.replace("_", " ") for f in features]) if features else "None"
        msg += f"{idx}. 👤 User ID: `{uid}` (MSA: `{msa_id}`)\n"
        msg += f"   ⏸️ Suspended: {feat_str}\n\n"
        
    if len(suspended_docs) > 20:
        msg += f"_Showing top 20 of {len(suspended_docs)} suspended accounts._"

    await message.answer(msg, reply_markup=get_suspend_menu(), parse_mode="Markdown")


@router.message(F.text == "🚫 BAN USER")
async def ban_user_start(message: types.Message, state: FSMContext):
    """Start ban user flow"""
    await state.set_state(ShootStates.waiting_for_ban_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🚫 **BAN USER**\n\n"
        "Enter the user's **MSA ID** or **User ID** to ban:\n\n"
        "⚠️ Banned users will:\n"
        "  • Lose all Bot 1 access\n"
        "  • See only SUPPORT button\n"
        "  • Receive ban notification\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_ban_id, ~F.text.startswith("/"))
async def process_ban_id(message: types.Message, state: FSMContext):
    """Process ban user ID input"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`\n\n"
                f"Please try again with a valid MSA ID or User ID.",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        if user_id in (MASTER_ADMIN_ID, OWNER_ID, message.from_user.id):
            await loading_msg.delete()
            await message.answer("⛔ You can't ban the owner, the master admin, or yourself.")
            return
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        username = user_doc.get("username", "N/A")
        
        # Check if already banned
        is_banned = col_banned_users.find_one({"user_id": user_id, "scope": {"$ne": "bot2"}})
        if is_banned:
            await loading_msg.delete()
            await message.answer(
                f"⚠️ **ALREADY BANNED**\n\n"
                f"User {first_name} (`{msa_id}`) is already banned.\n\n"
                f"Banned on: {safe_format_date(is_banned.get('banned_at'), '%b %d, %Y at %I:%M:%S %p', 'Unknown')}",
                parse_mode="Markdown"
            )
            return

        # Check if user is an admin — warn but still allow ban (admin record auto-removed on confirm)
        admin_doc = col_admins.find_one({"user_id": user_id})
        is_admin_user = bool(admin_doc)
        admin_role = admin_doc.get('role', 'Admin') if admin_doc else None

        # Store user data for confirmation
        await state.update_data(
            user_id=user_id,
            msa_id=msa_id,
            first_name=first_name,
            username=username,
            is_admin_user=is_admin_user,
            admin_role=admin_role
        )
        await state.set_state(ShootStates.waiting_for_ban_confirm)
        
        confirm_keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✅ CONFIRM BAN"), KeyboardButton(text="❌ CANCEL")]
            ],
            resize_keyboard=True
        )
        
        admin_note = (
            f"\n⚠️ **Note:** This user is a **{admin_role}** admin — "
            f"their admin record will be removed automatically.\n"
        ) if is_admin_user else ""

        await loading_msg.delete()
        await message.answer(
            f"🚫 **CONFIRM BAN**\n\n"
            f"👤 **Name:** {first_name}\n"
            f"🆔 **MSA ID:** `{msa_id}`\n"
            f"👁️ **User ID:** `{user_id}`\n"
            f"📱 **Username:** @{username if username != 'N/A' else 'None'}\n"
            f"{admin_note}\n"
            f"⚠️ **This will:**\n"
            f"  • Ban user from all Bot 1 functions\n"
            f"  • Hide all menus and buttons\n"
            f"  • Show only SUPPORT option\n"
            f"  • Send ban notification to user\n\n"
            f"Type **✅ CONFIRM BAN** to proceed or **❌ CANCEL** to abort.",
            reply_markup=confirm_keyboard,
            parse_mode="Markdown"
        )
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


@router.message(ShootStates.waiting_for_ban_confirm, ~F.text.startswith("/"))
async def process_ban_confirm(message: types.Message, state: FSMContext):
    """Process ban confirmation"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Ban cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    if message.text and "CONFIRM BAN" in message.text:
        data = await state.get_data()
        user_id = data.get("user_id")
        msa_id = data.get("msa_id")
        first_name = data.get("first_name")
        is_admin_user = data.get("is_admin_user", False)
        admin_role = data.get("admin_role", "Admin")
        
        try:
            # If target is an admin, remove their admin record first
            if is_admin_user:
                col_admins.delete_one({"user_id": user_id})

            # Add to banned_users collection
            # Upsert: one ban record per user (insert crashed if a Bot-2-gate record existed)
            col_banned_users.update_one({"user_id": user_id}, {"$set": {
                "user_id": user_id,
                "msa_id": msa_id,
                "first_name": first_name,
                "username": data.get("username"),
                "banned_at": now_local(),
                "banned_by": message.from_user.id,
                "reason": "Admin action — Permanent ban",
                "ban_type": "permanent",
                "scope": "all",
            }, "$unset": {"ban_expires": "", "ban_duration_hours": ""}}, upsert=True)

            # ── SOFT-ARCHIVE: preserve all records, just flag them as permanently banned ──
            # We NEVER delete MSA IDs or user data on permanent ban.
            # Reasons:
            #   1. If records are deleted, the system forgets them and they could re-register.
            #   2. Keeping data ensures a permanent, tamper-proof audit trail.
            #   3. The bot1_permanently_banned_msa collection acts as a dedicated banned registry.
            msa_record = col_msa_ids.find_one({"user_id": user_id})
            archived_msa_id = msa_id
            if msa_record:
                archived_msa_id = msa_record.get("msa_id", msa_id)

            # 1. Upsert a full snapshot into the permanent ban archive
            col_permanently_banned_msa.update_one(
                {"user_id": user_id},
                {"$set": {
                    "user_id":       user_id,
                    "msa_id":        archived_msa_id,
                    "first_name":    first_name,
                    "username":      data.get("username"),
                    "banned_at":     now_local(),
                    "banned_by":     message.from_user.id,
                    "reason":        "Permanent ban",
                    "status":        "permanently_banned",
                }},
                upsert=True
            )

            # 2. Flag the MSA ID record as permanently banned (DO NOT DELETE)
            if msa_record:
                col_msa_ids.update_one(
                    {"user_id": user_id},
                    {"$set": {
                        "is_permanently_banned": True,
                        "banned_at":             now_local(),
                        "banned_by":             message.from_user.id,
                    }}
                )

            # 3. Flag the user_verification record as permanently banned (DO NOT DELETE or unset msa_id)
            col_user_verification.update_one(
                {"user_id": user_id},
                {"$set": {
                    "is_permanently_banned": True,
                    "msa_revoked":           True,
                    "msa_revoked_at":        now_local(),
                    "banned_by":             message.from_user.id,
                }}
            )
            
            # Notify user and immediately clear their keyboard (permanent ban)
            try:
                ban_message = (
                    "🚫 **ACCOUNT PERMANENTLY BANNED**\n\n"
                    "Your account has been permanently restricted.\n\n"
                    "⚠️ All features and buttons are disabled.\n"
                    "This action is permanent."
                )
                # ReplyKeyboardRemove clears their keyboard right away — no buttons at all
                await bot_1.send_message(
                    user_id, ban_message,
                    reply_markup=ReplyKeyboardRemove(),
                    parse_mode="Markdown"
                )
            except Exception:
                pass  # User might have blocked bot
            
            admin_removed_note = f"\n🔓 Admin record ({admin_role}) removed automatically." if is_admin_user else ""
            await state.clear()
            await message.answer(
                f"✅ **USER BANNED**\n\n"
                f"👤 {first_name} (`{msa_id}`) has been banned from Bot 1.\n"
                f"{admin_removed_note}\n"
                f"🕐 Banned at: {now_local().strftime('%I:%M:%S %p')}\n\n"
                f"User will see ban notification on next interaction.",
                reply_markup=get_ban_menu(),
                parse_mode="Markdown"
            )
            print(f"🚫 User {user_id} ({msa_id}) banned by admin {message.from_user.id}{'  [admin record removed]' if is_admin_user else ''}")
        
        except Exception as e:
            await message.answer(f"❌ **BAN FAILED:** {str(e)[:100]}", parse_mode="Markdown")
    else:
        await message.answer("⚠️ Please click **✅ CONFIRM BAN** or **❌ CANCEL**", parse_mode="Markdown")


@router.message(F.text == "⏰ TEMPORARY BAN")
async def temp_ban_user_start(message: types.Message, state: FSMContext):
    """Start temporary ban user flow"""
    await state.set_state(ShootStates.waiting_for_temp_ban_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "⏰ **TEMPORARY BAN**\n\n"
        "Enter the user's **MSA ID** or **User ID** to temporarily ban:\n\n"
        "⚠️ Temporary ban will:\n"
        "  • Block all Bot 1 access for selected duration\n"
        "  • Show countdown timer to user\n"
        "  • Auto-unban when time expires\n"
        "  • Allow user to appeal via support\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_temp_ban_id, ~F.text.startswith("/"))
async def process_temp_ban_id(message: types.Message, state: FSMContext):
    """Process temporary ban user ID input"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`\n\n"
                f"Please try again with a valid MSA ID or User ID.",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        if user_id in (MASTER_ADMIN_ID, OWNER_ID, message.from_user.id):
            await loading_msg.delete()
            await message.answer("⛔ You can't ban the owner, the master admin, or yourself.")
            return
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        username = user_doc.get("username", "N/A")
        
        # Check if already banned
        is_banned = col_banned_users.find_one({"user_id": user_id, "scope": {"$ne": "bot2"}})
        if is_banned:
            ban_type = "temporary" if is_banned.get('ban_expires') else "permanent"
            await loading_msg.delete()
            await message.answer(
                f"⚠️ **ALREADY BANNED**\n\n"
                f"User {first_name} (`{msa_id}`) is already {ban_type} banned.\n\n"
                f"Banned on: {safe_format_date(is_banned.get('banned_at'), '%b %d, %Y at %I:%M:%S %p', 'Unknown')}",
                parse_mode="Markdown"
            )
            return
        
        # Store user data and show duration menu
        await state.update_data(
            user_id=user_id,
            msa_id=msa_id,
            first_name=first_name,
            username=username
        )
        await state.set_state(ShootStates.selecting_temp_ban_duration)
        
        duration_keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="⏱️ 1 HOUR"), KeyboardButton(text="⏱️ 6 HOURS")],
                [KeyboardButton(text="⏱️ 12 HOURS"), KeyboardButton(text="⏱️ 1 DAY")],
                [KeyboardButton(text="⏱️ 3 DAYS"), KeyboardButton(text="⏱️ 7 DAYS")],
                [KeyboardButton(text="❌ CANCEL")]
            ],
            resize_keyboard=True
        )
        
        await loading_msg.delete()
        await message.answer(
            f"⏰ **SELECT BAN DURATION**\n\n"
            f"👤 **User:** {first_name} (`{msa_id}`)\n\n"
            f"Select how long to ban this user:\n\n"
            f"⏱️ **1 HOUR** - Short timeout\n"
            f"⏱️ **6 HOURS** - Medium restriction\n"
            f"⏱️ **12 HOURS** - Half day\n"
            f"⏱️ **1 DAY** - Full day\n"
            f"⏱️ **3 DAYS** - Extended period\n"
            f"⏱️ **7 DAYS** - One week\n\n"
            f"User will be auto-unbanned after duration expires.",
            reply_markup=duration_keyboard,
            parse_mode="Markdown"
        )
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


@router.message(ShootStates.selecting_temp_ban_duration, ~F.text.startswith("/"))
async def process_temp_ban_duration(message: types.Message, state: FSMContext):
    """Process temporary ban duration selection"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    # Map duration buttons to hours
    duration_map = {
        "⏱️ 1 HOUR": 1,
        "⏱️ 6 HOURS": 6,
        "⏱️ 12 HOURS": 12,
        "⏱️ 1 DAY": 24,
        "⏱️ 3 DAYS": 72,
        "⏱️ 7 DAYS": 168
    }
    
    if message.text not in duration_map:
        await message.answer("⚠️ Please select a duration from the menu.", parse_mode="Markdown")
        return
    
    hours = duration_map[message.text]
    data = await state.get_data()
    
    # Calculate expiry time
    ban_expires = now_local() + timedelta(hours=hours)
    
    # Store duration info
    await state.update_data(
        ban_duration_hours=hours,
        ban_expires=ban_expires,
        ban_duration_text=message.text.replace("⏱️ ", "")
    )
    await state.set_state(ShootStates.waiting_for_temp_ban_confirm)
    
    confirm_keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM TEMP BAN"), KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    first_name = data.get("first_name")
    msa_id = data.get("msa_id")
    user_id = data.get("user_id")
    
    await message.answer(
        f"⏰ **CONFIRM TEMPORARY BAN**\n\n"
        f"👤 **Name:** {first_name}\n"
        f"🆔 **MSA ID:** `{msa_id}`\n"
        f"👁️ **User ID:** `{user_id}`\n\n"
        f"⏱️ **Duration:** {message.text.replace('⏱️ ', '')}\n"
        f"🕐 **Ban Until:** {ban_expires.strftime('%b %d, %Y at %I:%M:%S %p')}\n\n"
        f"⚠️ **This will:**\n"
        f"  • Block user from all Bot 1 functions\n"
        f"  • Show countdown timer to user\n"
        f"  • Auto-unban on {ban_expires.strftime('%b %d at %I:%M %p')}\n"
        f"  • Send notification with countdown\n\n"
        f"Type **✅ CONFIRM TEMP BAN** to proceed or **❌ CANCEL** to abort.",
        reply_markup=confirm_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_temp_ban_confirm, ~F.text.startswith("/"))
async def process_temp_ban_confirm(message: types.Message, state: FSMContext):
    """Process temporary ban confirmation"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Temporary ban cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    if message.text and "CONFIRM TEMP BAN" in message.text:
        data = await state.get_data()
        user_id = data.get("user_id")
        msa_id = data.get("msa_id")
        first_name = data.get("first_name")
        ban_expires = data.get("ban_expires")
        ban_duration_text = data.get("ban_duration_text")
        ban_duration_hours = data.get("ban_duration_hours")
        
        try:
            # Add to banned_users collection with expiry
            col_banned_users.update_one({"user_id": user_id}, {"$set": {
                "user_id": user_id,
                "msa_id": msa_id,
                "first_name": first_name,
                "username": data.get("username"),
                "banned_at": now_local(),
                "banned_by": message.from_user.id,
                "reason": f"Temporary ban - {ban_duration_text}",
                "ban_type": "temporary",
                "scope": "all",
                "ban_expires": ban_expires,
                "ban_duration_hours": ban_duration_hours
            }}, upsert=True)
            
            # Calculate time remaining for display
            time_diff = ban_expires - now_local()
            total_seconds = (ban_duration_hours or 0) * 3600
            if total_seconds > 0:
                elapsed_seconds = total_seconds - time_diff.total_seconds()
                progress_percentage = min(100.0, max(0.0, (elapsed_seconds / total_seconds) * 100))
            else:
                elapsed_seconds = 0
                progress_percentage = 0.0
            
            days = time_diff.days
            hours = time_diff.seconds // 3600
            minutes = (time_diff.seconds % 3600) // 60
            
            time_remaining = ""
            if days > 0:
                time_remaining = f"{days} day{'s' if days > 1 else ''}, {hours} hour{'s' if hours != 1 else ''}"
            elif hours > 0:
                time_remaining = f"{hours} hour{'s' if hours != 1 else ''}, {minutes} minute{'s' if minutes != 1 else ''}"
            else:
                time_remaining = f"{minutes} minute{'s' if minutes != 1 else ''}"
            
            # Generate progress bar (20 blocks)
            filled = int((progress_percentage / 100) * 20)
            empty = 20 - filled
            progress_bar = "▰" * filled + "▱" * empty
            
            # Try to notify user via Bot 1
            try:
                ban_message = (
                    "⏰ **TEMPORARY RESTRICTION**\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Your account access has been temporarily limited due to policy violations.\n\n"
                    f"⏱️ **Ban Duration:** {ban_duration_text}\n"
                    f"🕐 **Ban Start:** {now_local().strftime('%b %d at %I:%M %p')}\n"
                    f"🕐 **Ban Expires:** {ban_expires.strftime('%b %d at %I:%M %p')}\n"
                    f"⏳ **Time Remaining:** {time_remaining}\n\n"
                    f"**Ban Progress**\n"
                    f"`[{progress_bar}]` {progress_percentage:.0f}%\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"✅ **Auto-Unban:** Your access will be automatically restored when the timer expires.\n\n"
                    f"⚠️ **Support Access:** You can still use the **📞 SUPPORT** button to contact us if needed.\n\n"
                    f"📋 **Note:** Please review our community guidelines to avoid future restrictions."
                )
                
                # Push the restricted keyboard immediately so user sees SUPPORT only — no /start needed
                support_kb = ReplyKeyboardMarkup(
                    keyboard=[[KeyboardButton(text="📞 SUPPORT")]],
                    resize_keyboard=True
                )
                await bot_1.send_message(
                    user_id, ban_message,
                    reply_markup=support_kb,
                    parse_mode="Markdown"
                )
            except Exception:
                pass  # User might have blocked bot

            # Schedule auto-unban
            asyncio.create_task(schedule_auto_unban(user_id, msa_id, ban_duration_hours))
            
            await state.clear()
            await message.answer(
                f"✅ **TEMPORARY BAN APPLIED**\n\n"
                f"👤 {first_name} (`{msa_id}`)\n\n"
                f"⏱️ **Duration:** {ban_duration_text}\n"
                f"🕐 **Until:** {ban_expires.strftime('%b %d, %Y at %I:%M:%S %p')}\n"
                f"⏳ **Auto-unban in:** {time_remaining}\n\n"
                f"User has been notified with countdown.",
                reply_markup=get_ban_menu(),
                parse_mode="Markdown"
            )
            print(f"⏰ User {user_id} ({msa_id}) temp banned for {ban_duration_hours}h by admin {message.from_user.id}")
        
        except Exception as e:
            await message.answer(f"❌ **TEMP BAN FAILED:** {str(e)[:100]}", parse_mode="Markdown")
    else:
        await message.answer("⚠️ Please click **✅ CONFIRM TEMP BAN** or **❌ CANCEL**", parse_mode="Markdown")


async def schedule_auto_unban(user_id: int, msa_id: str, hours: int):
    """Schedule auto-unban after specified hours"""
    try:
        # Wait for the ban duration
        await asyncio.sleep(hours * 3600)
        
        # Check if still banned (user might have been manually unbanned)
        ban_doc = col_banned_users.find_one({"user_id": user_id})
        if ban_doc and ban_doc.get('ban_type') == 'temporary':
            # Remove from banned_users
            col_banned_users.delete_one({"user_id": user_id})
            
            # Notify user of auto-unban with menu restoration
            try:
                from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
                
                unban_message = (
                    "✅ **ACCOUNT RESTRICTION LIFTED**\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "Your temporary ban has expired.\n\n"
                    "🎉 **Full Access Restored**\n"
                    "All bot features are now available to you.\n\n"
                    "⚠️ **Important Reminder:**\n"
                    "Please follow community guidelines to avoid future restrictions.\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "Your menu has been automatically restored below. 👇\n\n"
                    "Thank you for your patience! 🙏"
                )
                
                # Create full menu keyboard
                menu_keyboard = ReplyKeyboardMarkup(
                    keyboard=[
                        [KeyboardButton(text="📊 DASHBOARD")],
                        [KeyboardButton(text="🔍 SEARCH CODE")],
                        [KeyboardButton(text="📜 RULES")],
                        [KeyboardButton(text="📚 GUIDE")],
                        [KeyboardButton(text="📞 SUPPORT")]
                    ],
                    resize_keyboard=True
                )
                
                await bot_1.send_message(user_id, unban_message, reply_markup=menu_keyboard, parse_mode="Markdown")
            except:
                pass
            
            print(f"✅ Auto-unbanned user {user_id} ({msa_id}) after {hours}h temp ban")
    
    except Exception as e:
        print(f"❌ Auto-unban error for user {user_id}: {str(e)}")


def _get_all_banned_users() -> list[dict]:
    """
    Fetch and deduplicate all active banned users (temporary and permanent) across:
      1. col_banned_users (bot1 bans)
      2. col_permanently_banned_msa (permanent ban archive)
      3. col_msa_ids (is_permanently_banned=True)
    Deduplicates by user_id, ensuring no duplicate entries or missing records.
    Returns a list of dicts sorted newest-banned-first.
    """
    banned_map = {}

    # 1. Fetch from col_banned_users
    try:
        for doc in col_banned_users.find({"scope": {"$ne": "bot2"}}):
            uid = doc.get("user_id")
            if not uid:
                continue
            banned_map[uid] = {
                "user_id": uid,
                "msa_id": doc.get("msa_id", "N/A"),
                "first_name": doc.get("first_name", "Unknown"),
                "username": doc.get("username", "N/A"),
                "ban_type": doc.get("ban_type", "permanent"),
                "banned_at": doc.get("banned_at"),
                "banned_by": doc.get("banned_by", "Admin"),
                "reason": doc.get("reason", "Banned by admin"),
                "ban_expires": doc.get("ban_expires"),
            }
    except Exception as _e:
        logger.error(f"[BANNED_LIST] Error querying col_banned_users: {_e}")

    # 2. Fetch from col_permanently_banned_msa
    try:
        for doc in col_permanently_banned_msa.find({}):
            uid = doc.get("user_id")
            if not uid:
                continue
            if uid in banned_map:
                banned_map[uid]["ban_type"] = "permanent"
            else:
                banned_map[uid] = {
                    "user_id": uid,
                    "msa_id": doc.get("msa_id", "N/A"),
                    "first_name": doc.get("first_name", "Unknown"),
                    "username": doc.get("username", "N/A"),
                    "ban_type": "permanent",
                    "banned_at": doc.get("banned_at"),
                    "banned_by": doc.get("banned_by", "Admin"),
                    "reason": doc.get("reason", "Permanent ban"),
                    "ban_expires": None,
                }
    except Exception as _e:
        logger.error(f"[BANNED_LIST] Error querying col_permanently_banned_msa: {_e}")

    # 3. Fetch from col_msa_ids
    try:
        for doc in col_msa_ids.find({"is_permanently_banned": True}):
            uid = doc.get("user_id")
            if not uid:
                continue
            if uid in banned_map:
                banned_map[uid]["ban_type"] = "permanent"
            else:
                banned_map[uid] = {
                    "user_id": uid,
                    "msa_id": doc.get("msa_id", "N/A"),
                    "first_name": doc.get("first_name", "Unknown"),
                    "username": doc.get("username", "N/A"),
                    "ban_type": "permanent",
                    "banned_at": doc.get("banned_at"),
                    "banned_by": doc.get("banned_by", "Admin"),
                    "reason": doc.get("reason", "Permanent ban"),
                    "ban_expires": None,
                }
    except Exception as _e:
        logger.error(f"[BANNED_LIST] Error querying col_msa_ids: {_e}")

    result = list(banned_map.values())
    result.sort(key=lambda x: x.get("banned_at") or datetime.min, reverse=True)
    return result


async def show_unban_list(message: types.Message, state: FSMContext, page: int = 0):
    """Show paginated list of all banned users with distinct tags (TEMP / PERMANENT) and clean index formatting."""
    PER_PAGE = 5
    all_banned = _get_all_banned_users()
    total = len(all_banned)

    if total == 0:
        await state.clear()
        await message.answer(
            "ℹ️ **NO BANNED USERS**\n\nThere are no currently banned users.",
            reply_markup=get_ban_menu(), parse_mode="Markdown"
        )
        return

    page = max(0, page)
    skip = page * PER_PAGE
    docs = list(col_banned_users.find({}).skip(skip).limit(PER_PAGE))
    total_pages = (total + PER_PAGE - 1) // PER_PAGE

    report = f"🚫 **BANNED USERS** (Page {page + 1}/{total_pages}) — Total: {total}\n"
    report += "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"

    for i, doc in enumerate(docs, skip + 1):
        name = _esc_md(doc.get("first_name", "Unknown"))
        msa = doc.get("msa_id", "N/A")
        ban_type = doc.get("ban_type", "permanent")
        banned_at = doc.get("banned_at")
        dt_str = banned_at.strftime("%b %d") if banned_at else "N/A"

        if ban_type == "temporary":
            expires = doc.get("ban_expires")
            if expires:
                diff = expires - now_local()
                if diff.total_seconds() > 0:
                    hrs = diff.seconds // 3600
                    mins = (diff.seconds % 3600) // 60
                    exp_str = f"{diff.days}d {hrs}h {mins}m" if diff.days else f"{hrs}h {mins}m"
                else:
                    exp_str = "expired"
            else:
                exp_str = "?"
            type_label = f"⏰ TEMP (expires: {exp_str})"
        else:
            type_label = "🔴 PERMANENT"

        report += f"*{i}. {name}*  (`{msa}`)\n"
        report += f"   {type_label}  ·  📅 {dt_str}\n\n"

    report += "━━━━━━━━━━━━━━━━━━━━━━━━\n"
    report += "📝 Enter MSA ID or User ID to unban:"

    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text="⬅️ PREV PAGE"))
    if (page + 1) < total_pages:
        nav_row.append(KeyboardButton(text="➡️ NEXT PAGE"))
    keyboard = [nav_row] if nav_row else []
    keyboard.append([KeyboardButton(text="❌ CANCEL")])

    await state.set_state(ShootStates.waiting_for_unban_id)
    await state.update_data(unban_page=page)
    await message.answer(report, parse_mode="Markdown",
                         reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True))


@router.message(F.text.in_({"✅ UNBAN USER", "📜 BANNED LIST"}))
async def unban_user_start(message: types.Message, state: FSMContext):
    """Show paginated banned users list then prompt for unban"""
    await show_unban_list(message, state, page=0)


@router.message(F.text == "💬 DIRECT WARNING")
async def direct_warning_start(message: types.Message, state: FSMContext):
    """Start direct user warning message flow"""
    if not await has_permission(message.from_user.id, "shoot"):
        await message.answer("⛔ You don't have permission to use SHOOT.", parse_mode="Markdown")
        return

    await state.set_state(ShootStates.waiting_for_warning_target)
    back_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await message.answer(
        "💬 <b>DIRECT USER WARNING / MESSAGE</b>\n\n"
        "Enter target user's **MSA ID**, **User ID**, **@username**, or **Name**:\n\n"
        "• <code>MSA001</code>\n"
        "• <code>123456789</code>\n"
        "• <code>@username</code>\n"
        "• <code>Alex</code>\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_kb,
        parse_mode="HTML"
    )


@router.message(ShootStates.waiting_for_warning_target, ~F.text.startswith("/"))
async def process_warning_target(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return

    user_info = _resolve_user(text)
    if not user_info:
        await message.answer(
            f"❌ <b>User Not Found</b>\n\nNo user matching <code>{_esc_md(text)}</code>.",
            parse_mode="HTML"
        )
        return

    await state.update_data(target_user=user_info)
    await state.set_state(ShootStates.waiting_for_warning_text)
    
    back_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await message.answer(
        f"👤 <b>TARGET USER SELECTED</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 MSA: <code>{user_info['msa_id']}</code> | 👁️ ID: <code>{user_info['user_id']}</code>\n"
        f"👤 Name: {_esc_md(user_info['first_name'])} (@{user_info['username']})\n\n"
        f"👇 <b>Type the warning / notice message to send directly to this user:</b>",
        reply_markup=back_kb,
        parse_mode="HTML"
    )


@router.message(ShootStates.waiting_for_warning_text, ~F.text.startswith("/"))
async def process_warning_text(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return

    data = await state.get_data()
    target_user = data.get("target_user", {})
    await state.update_data(warning_text=text)

    await state.set_state(ShootStates.waiting_for_warning_confirm)
    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="✅ SEND WARNING NOW"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await message.answer(
        f"⚠️ <b>CONFIRM DIRECT WARNING DELIVERY</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Target: {_esc_md(target_user['first_name'])} (ID: <code>{target_user['user_id']}</code>)\n"
        f"📝 Message:\n<i>{_esc_md(text)}</i>\n\n"
        f"Send this message directly via Bot 1?",
        reply_markup=confirm_kb,
        parse_mode="HTML"
    )


@router.message(ShootStates.waiting_for_warning_confirm, ~F.text.startswith("/"))
async def process_warning_send(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return

    if text == "✅ SEND WARNING NOW":
        data = await state.get_data()
        target_user = data.get("target_user", {})
        msg_text = data.get("warning_text", "")
        uid = target_user.get("user_id")

        full_msg = (
            "⚠️ <b>OFFICIAL ADMIN NOTICE / WARNING</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{_esc_md(msg_text)}\n\n"
            "<i>Please adhere to system policies. Contact support if you have questions.</i>"
        )
        sent_ok = False
        err_detail = ""

        # Try Bot 1 first
        try:
            await bot_1.send_message(uid, full_msg, parse_mode="HTML")
            sent_ok = True
        except Exception as e1:
            err_detail = str(e1)
            # Dual-bot fallback to Bot 2 if Bot 1 token is revoked/unauthorized
            try:
                await bot.send_message(uid, full_msg, parse_mode="HTML")
                sent_ok = True
            except Exception as e2:
                err_detail = f"Bot 1 ({str(e1)[:50]}) | Bot 2 ({str(e2)[:50]})"

        if sent_ok:
            await message.answer(
                f"✅ <b>WARNING SENT SUCCESSFULLY</b>\n\nDirect message delivered to user <code>{uid}</code>.",
                reply_markup=get_shoot_menu(),
                parse_mode="HTML"
            )
            log_action("DIRECT_WARNING", message.from_user.id, f"Sent warning to {uid}: {msg_text[:50]}", "bot2")
        else:
            await message.answer(
                f"❌ <b>FAILED TO DELIVER MESSAGE:</b> {_esc_md(err_detail)}",
                reply_markup=get_shoot_menu(),
                parse_mode="HTML"
            )
        await state.clear()


@router.message(ShootStates.waiting_for_unban_id, ~F.text.startswith("/"))
async def process_unban_id(message: types.Message, state: FSMContext):
    """Process unban user ID input or list pagination"""
    # Pagination navigation for the banned list
    if message.text and message.text.strip() in ["⬅️ PREV PAGE", "➡️ NEXT PAGE"]:
        data = await state.get_data()
        page = data.get("unban_page", 0)
        page = max(0, page - 1) if "PREV" in message.text else page + 1
        await show_unban_list(message, state, page=page)
        return

    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find banned user
        ban_doc = None
        if search_input.upper().startswith("MSA"):
            ban_doc = col_banned_users.find_one({"msa_id": search_input.upper()})
        elif search_input.isdigit():
            ban_doc = col_banned_users.find_one({"user_id": int(search_input)})
        
        if not ban_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT BANNED**\n\n"
                f"No banned user found with ID: `{search_input}`\n\n"
                f"User may not be banned or ID is incorrect.",
                parse_mode="Markdown"
            )
            return
        
        user_id = ban_doc.get("user_id")
        msa_id = ban_doc.get("msa_id", "N/A")
        first_name = ban_doc.get("first_name", "Unknown")
        banned_at = ban_doc.get("banned_at", now_local())
        ban_type = ban_doc.get("ban_type", "permanent")
        
        # Store data for confirmation
        await state.update_data(
            user_id=user_id,
            msa_id=msa_id,
            first_name=first_name,
            ban_type=ban_type
        )
        await state.set_state(ShootStates.waiting_for_unban_confirm)
        
        confirm_keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✅ CONFIRM UNBAN"), KeyboardButton(text="❌ CANCEL")]
            ],
            resize_keyboard=True
        )
        
        _perm_warning = (
            "\n⚠️ **PERMANENT BAN — DATA WIPE ON UNBAN:**\n"
            "All user records (tracking, verification, MSA ID) will be erased.\n"
            "User must /start again as a brand-new member.\n"
        ) if ban_type == "permanent" else "\nThis will restore full bot access.\n"
        
        await loading_msg.delete()
        await message.answer(
            f"✅ **CONFIRM UNBAN**\n\n"
            f"👤 **Name:** {first_name}\n"
            f"🆔 **MSA ID:** `{msa_id}`\n"
            f"👁️ **User ID:** `{user_id}`\n"
            f"🚫 **Banned:** {banned_at.strftime('%b %d, %Y at %I:%M:%S %p')}\n"
            f"📌 **Ban type:** {ban_type.capitalize()}{_perm_warning}\n"
            f"Type **✅ CONFIRM UNBAN** to proceed or **❌ CANCEL** to abort.",
            reply_markup=confirm_keyboard,
            parse_mode="Markdown"
        )
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


@router.message(ShootStates.waiting_for_unban_confirm, ~F.text.startswith("/"))
async def process_unban_confirm(message: types.Message, state: FSMContext):
    """Process unban confirmation"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Unban cancelled.", reply_markup=get_ban_menu(), parse_mode="Markdown")
        return
    
    if message.text and "CONFIRM UNBAN" in message.text:
        data = await state.get_data()
        user_id = data.get("user_id")
        msa_id = data.get("msa_id")
        first_name = data.get("first_name")
        ban_type = data.get("ban_type", "permanent")
        
        try:
            # Remove from banned_users collection
            result = col_banned_users.delete_one({"user_id": user_id})
            
            if result.deleted_count > 0:
                records_cleared = 0

                # For permanent bans: wipe ALL user records so they start completely fresh
                if ban_type == "permanent":
                    r1 = col_user_tracking.delete_one({"user_id": user_id})
                    r2 = col_user_verification.delete_one({"user_id": user_id})
                    r3 = col_msa_ids.delete_one({"user_id": user_id})
                    # Also clear any suspended features left over
                    col_suspended_features.delete_one({"user_id": user_id})
                    # ── Wipe referral, credits, and review history so they start fresh ──
                    db["bot1_referrals"].delete_many({"referred_id": user_id})
                    db["bot1_referrals"].delete_many({"referrer_id": user_id})
                    db["bot1_msa_credits"].delete_many({"user_id": user_id})
                    db["bot1_reviews"].delete_many({"user_id": user_id})
                    records_cleared = r1.deleted_count + r2.deleted_count + r3.deleted_count
                    print(f"🗑️ Permanent-ban data wipe for user {user_id}: tracking={r1.deleted_count}, verification={r2.deleted_count}, msa_ids={r3.deleted_count}, referrals/credits/reviews cleared")

                # Notify user with appropriate message
                try:
                    if ban_type == "permanent":
                        unban_message = (
                            "✅ **ACCOUNT UNBANNED**\n"
                            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            "Your permanent ban has been lifted by an administrator.\n\n"
                            "🆕 **Fresh Start**\n"
                            "Your previous data has been fully cleared.\n"
                            "Use /start to register as a brand-new member.\n\n"
                            "⚠️ **Warning:**\n"
                            "Please follow community guidelines to avoid future restrictions.\n\n"
                            "━━━━━━━━━━━━━━━━━━━━━━━━"
                        )
                        await bot_1.send_message(
                            user_id, unban_message,
                            reply_markup=ReplyKeyboardRemove(), parse_mode="Markdown"
                        )
                    else:
                        unban_message = (
                            "✅ **ACCOUNT UNBANNED**\n"
                            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            "Your account has been unbanned by an administrator.\n\n"
                            "🎉 **Full Access Restored**\n"
                            "All bot features are now available to you.\n\n"
                            "⚠️ **Warning:**\n"
                            "Please follow community guidelines to avoid future restrictions.\n\n"
                            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            "Your menu has been automatically restored below. 👇"
                        )
                        menu_keyboard = ReplyKeyboardMarkup(
                            keyboard=[
                                [KeyboardButton(text="📊 DASHBOARD")],
                                [KeyboardButton(text="🔍 SEARCH CODE")],
                                [KeyboardButton(text="📜 RULES")],
                                [KeyboardButton(text="📚 GUIDE")],
                                [KeyboardButton(text="📞 SUPPORT")]
                            ],
                            resize_keyboard=True
                        )
                        await bot_1.send_message(
                            user_id, unban_message,
                            reply_markup=menu_keyboard, parse_mode="Markdown"
                        )
                except Exception:
                    pass  # User might have blocked bot
                
                _cleared_note = f"\n🗑️ **Records cleared:** {records_cleared} (fresh start — user must /start again)" if ban_type == "permanent" else ""
                await state.clear()
                await message.answer(
                    f"✅ **USER UNBANNED**\n\n"
                    f"👤 {first_name} (`{msa_id}`) has been unbanned.\n"
                    f"📌 **Ban type was:** {'Permanent (all data wiped)' if ban_type == 'permanent' else 'Temporary'}"
                    f"{_cleared_note}\n"
                    f"🕐 Unbanned at: {now_local().strftime('%I:%M:%S %p')}\n\n"
                    f"{'User must /start again to register as a new member.' if ban_type == 'permanent' else 'User now has full bot access with warning notification sent.'}",
                    reply_markup=get_ban_menu(),
                    parse_mode="Markdown"
                )
                print(f"✅ User {user_id} ({msa_id}) unbanned by admin {message.from_user.id} (ban_type={ban_type}, records_cleared={records_cleared})")
            else:
                await message.answer("❌ Failed to unban user. Please try again.", parse_mode="Markdown")
        
        except Exception as e:
            await message.answer(f"❌ **UNBAN FAILED:** {str(e)[:100]}", parse_mode="Markdown")
    else:
        await message.answer("⚠️ Please click **✅ CONFIRM UNBAN** or **❌ CANCEL**", parse_mode="Markdown")


@router.message(F.text == "🗑️ DELETE USER")
async def delete_user_start(message: types.Message, state: FSMContext):
    """Start delete user flow"""
    await state.set_state(ShootStates.waiting_for_delete_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🗑️ **DELETE USER**\n\n"
        "⚠️ **WARNING:** This permanently removes ALL user data:\n"
        "  • User tracking records\n"
        "  • Ban records\n"
        "  • Suspended features\n"
        "  • Support tickets\n\n"
        "Enter the user's **MSA ID** or **User ID** to delete:\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_delete_id, ~F.text.startswith("/"))
async def process_delete_id(message: types.Message, state: FSMContext):
    """Process delete user ID input"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        if user_id in (MASTER_ADMIN_ID, OWNER_ID, message.from_user.id):
            await loading_msg.delete()
            await message.answer("⛔ This action can't target the owner, the master admin, or yourself.")
            return
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        
        # Count related data
        ban_count = col_banned_users.count_documents({"user_id": user_id})
        ticket_count = col_support_tickets.count_documents({"user_id": user_id})
        suspend_count = col_suspended_features.count_documents({"user_id": user_id})
        
        # Store data for confirmation
        await state.update_data(
            user_id=user_id,
            msa_id=msa_id,
            first_name=first_name
        )
        await state.set_state(ShootStates.waiting_for_delete_confirm)
        
        confirm_keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="⚠️ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
            ],
            resize_keyboard=True
        )
        
        await loading_msg.delete()
        await message.answer(
            f"🗑️ **CONFIRM DELETION**\n\n"
            f"👤 **Name:** {first_name}\n"
            f"🆔 **MSA ID:** `{msa_id}`\n"
            f"👁️ **User ID:** `{user_id}`\n\n"
            f"📊 **Data to delete:**\n"
            f"  • User tracking: 1 record\n"
            f"  • Ban records: {ban_count}\n"
            f"  • Support tickets: {ticket_count}\n"
            f"  • Suspended features: {suspend_count}\n\n"
            f"⚠️ **THIS ACTION CANNOT BE UNDONE!**\n\n"
            f"Type **⚠️ CONFIRM DELETE** to proceed or **❌ CANCEL** to abort.",
            reply_markup=confirm_keyboard,
            parse_mode="Markdown"
        )
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


@router.message(ShootStates.waiting_for_delete_confirm, ~F.text.startswith("/"))
async def process_delete_confirm(message: types.Message, state: FSMContext):
    """Process delete confirmation"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Deletion cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return
    
    if message.text and "CONFIRM DELETE" in message.text:
        data = await state.get_data()
        user_id = data.get("user_id")
        msa_id = data.get("msa_id")
        first_name = data.get("first_name")
        
        try:
            # Delete from all collections (including MSA ID — permanent wipe)
            del1 = col_user_tracking.delete_many({"user_id": user_id})
            del2 = col_banned_users.delete_many({"user_id": user_id})
            del3 = col_support_tickets.delete_many({"user_id": user_id})
            del4 = col_suspended_features.delete_many({"user_id": user_id})
            del5 = col_msa_ids.delete_many({"user_id": user_id})           # Destroy MSA ID forever
            del6 = col_user_verification.delete_many({"user_id": user_id}) # Remove verification
            # ── Wipe referral, credits, and review history so they start completely fresh ──
            db["bot1_referrals"].delete_many({"referred_id": user_id})
            db["bot1_referrals"].delete_many({"referrer_id": user_id})
            db["bot1_msa_credits"].delete_many({"user_id": user_id})
            db["bot1_reviews"].delete_many({"user_id": user_id})
            
            total_deleted = (del1.deleted_count + del2.deleted_count + del3.deleted_count
                            + del4.deleted_count + del5.deleted_count + del6.deleted_count)
            
            await state.clear()
            await message.answer(
                f"✅ **USER DELETED**\n\n"
                f"👤 {first_name} (`{msa_id}`) has been permanently removed.\n\n"
                f"🗑️ Records deleted: {total_deleted}\n"
                f"🕐 Deleted at: {now_local().strftime('%I:%M:%S %p')}\n\n"
                f"All user data has been permanently erased.",
                reply_markup=get_shoot_menu(),
                parse_mode="Markdown"
            )
            print(f"🗑️ User {user_id} ({msa_id}) deleted by admin {message.from_user.id}")
        
        except Exception as e:
            await message.answer(f"❌ **DELETE FAILED:** {str(e)[:100]}", parse_mode="Markdown")
    else:
        await message.answer("⚠️ Please click **⚠️ CONFIRM DELETE** or **❌ CANCEL**", parse_mode="Markdown")


@router.message(F.text == "🔄 RESET USER DATA")
async def reset_user_start(message: types.Message, state: FSMContext):
    """Start reset user data flow"""
    await state.set_state(ShootStates.waiting_for_reset_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🔄 **RESET USER DATA**\n\n"
        "This will reset user's tracking data (keeps MSA ID but resets timestamps).\n\n"
        "Enter the user's **MSA ID** or **User ID** to reset:\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_reset_id, ~F.text.startswith("/"))
async def process_reset_id(message: types.Message, state: FSMContext):
    """Process reset user ID input"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        if user_id in (MASTER_ADMIN_ID, OWNER_ID, message.from_user.id):
            await loading_msg.delete()
            await message.answer("⛔ This action can't target the owner, the master admin, or yourself.")
            return
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        
        # Store data for confirmation
        await state.update_data(
            user_id=user_id,
            msa_id=msa_id,
            first_name=first_name
        )
        await state.set_state(ShootStates.waiting_for_reset_confirm)
        
        confirm_keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✅ CONFIRM RESET"), KeyboardButton(text="❌ CANCEL")]
            ],
            resize_keyboard=True
        )
        
        await loading_msg.delete()
        await message.answer(
            f"🔄 **CONFIRM RESET**\n\n"
            f"👤 **Name:** {first_name}\n"
            f"🆔 **MSA ID:** `{msa_id}`\n"
            f"👁️ **User ID:** `{user_id}`\n\n"
            f"This will reset:\n"
            f"  • First/Last start timestamps\n"
            f"  • Source tracking\n"
            f"  • Username/name data\n\n"
            f"MSA ID will be preserved.\n\n"
            f"Type **✅ CONFIRM RESET** to proceed or **❌ CANCEL** to abort.",
            reply_markup=confirm_keyboard,
            parse_mode="Markdown"
        )
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


@router.message(ShootStates.waiting_for_reset_confirm, ~F.text.startswith("/"))
async def process_reset_confirm(message: types.Message, state: FSMContext):
    """Process reset confirmation"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Reset cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return
    
    if message.text and "CONFIRM RESET" in message.text:
        data = await state.get_data()
        user_id = data.get("user_id")
        msa_id = data.get("msa_id")
        first_name = data.get("first_name")
        
        try:
            # ── Step 1: DELETE MSA ID permanently — number returned to pool, can be reallocated ──
            msa_doc = col_msa_ids.find_one({"msa_id": msa_id})
            if not msa_doc and user_id:
                msa_doc = col_msa_ids.find_one({"user_id": user_id})
            deleted_msa_id = msa_id
            if msa_doc:
                deleted_msa_id = msa_doc.get("msa_id", msa_id)
                col_msa_ids.delete_one({"_id": msa_doc["_id"]})

            # ── Step 2: Delete verification record — bot1 treats user as brand-new ──
            col_user_verification.delete_one({"user_id": user_id})

            # ── Step 3: Delete tracking record ──
            col_user_tracking.delete_one({"user_id": user_id})

            # ── Step 4: Clear any bans / suspensions ──
            col_banned_users.delete_one({"user_id": user_id})
            col_suspended_features.delete_one({"user_id": user_id})

            # ── Step 5: Delete all support tickets for this user ──
            col_support_tickets.delete_many({"user_id": user_id})

            # ── Step 6: Wipe referral, credits, and review history — they start completely fresh ──
            #    referred_id:  removes them as a referred user (so they can be referred again)
            #    referrer_id:  removes their pending referrals they created (clean slate)
            db["bot1_referrals"].delete_many({"referred_id": user_id})
            db["bot1_referrals"].delete_many({"referrer_id": user_id})
            db["bot1_msa_credits"].delete_many({"user_id": user_id})
            db["bot1_reviews"].delete_many({"user_id": user_id})

            await state.clear()
            await message.answer(
                f"✅ **USER PERMANENTLY ERASED**\n\n"
                f"👤 {first_name} (`{deleted_msa_id}`) has been fully removed.\n\n"
                f"🗑️ **Deleted:** MSA ID, verification, tracking, tickets, bans\n"
                f"♻️ **Economy Wiped:** Referrals, credits, and reviews erased\n"
                f"🆓 **MSA ID `{deleted_msa_id}` deleted** — number freed back to allocation pool\n\n"
                f"🆕 If this user starts Bot 1 again they will receive a **brand-new MSA ID**.\n\n"
                f"🕒 Erased at: {now_local().strftime('%I:%M:%S %p')}",
                reply_markup=get_shoot_menu(),
                parse_mode="Markdown"
            )
            print(f"🗑️ User {user_id} ({deleted_msa_id}) permanently erased (MSA deleted) by admin {message.from_user.id}")
        
        except Exception as e:
            await message.answer(f"❌ **RESET FAILED:** {str(e)[:100]}", parse_mode="Markdown")
    else:
        await message.answer("⚠️ Please click **✅ CONFIRM RESET** or **❌ CANCEL**", parse_mode="Markdown")


@router.message(F.text == "⏸️ SUSPEND FEATURES")
async def suspend_features_start(message: types.Message, state: FSMContext):
    """Start suspend features flow"""
    await state.set_state(ShootStates.waiting_for_suspend_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "⏸️ **SUSPEND FEATURES**\n\n"
        "Enter the user's **MSA ID** or **User ID** to suspend specific features:\n\n"
        "You can disable:\n"
        "  • Search Code access\n"
        "  • IG Content viewing\n"
        "  • YT Content viewing\n"
        "  • Menu buttons\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_suspend_id, ~F.text.startswith("/"))
async def process_suspend_id(message: types.Message, state: FSMContext):
    """Process suspend features ID input"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_suspend_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        
        # Store data
        await state.update_data(
            user_id=user_id,
            msa_id=msa_id,
            first_name=first_name
        )
        await state.set_state(ShootStates.selecting_suspend_features)
        
        # ── Pre-load any features ALREADY suspended for this user ────
        # This ensures the keyboard shows pre-ticked items when reopening
        existing_doc = col_suspended_features.find_one({"user_id": user_id})
        current_suspended = list((existing_doc or {}).get("bot1_suspended_features", []))

        await state.update_data(suspended_features=current_suspended)
        await loading_msg.delete()

        _prev_note = ""
        if current_suspended:
            _prev_names = ", ".join([f.replace("_", " ") for f in current_suspended])
            _prev_note = f"\n\n⚠️ Already suspended: **{_prev_names}**\nToggle OFF to unsuspend."

        await message.answer(
            f"⏸️ **SELECT FEATURES TO SUSPEND**\n\n"
            f"👤 **User:** {first_name} (`{msa_id}`){_prev_note}\n\n"
            f"Tap a feature to toggle it on/off.\n"
            f"**✅** = suspended  **☐** = active\n\n"
            f"  • 🔍 SEARCH CODE — Hide search button\n"
            f"  • 📊 DASHBOARD — Hide dashboard button\n"
            f"  • 📺 TUTORIAL — Hide tutorial button\n"
            f"  • 📜 RULES — Hide rules button\n"
            f"  • 📖 GUIDE — Hide agent guide button\n\n"
            f"📞 **Note:** SUPPORT always stays accessible.\n\n"
            f"Tap **✅ DONE** when finished or **❌ CANCEL** to abort.",
            reply_markup=_build_suspend_keyboard(current_suspended),
            parse_mode="Markdown"
        )
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


def _build_suspend_keyboard(selected: list) -> ReplyKeyboardMarkup:
    """Rebuild suspend-feature keyboard with tick(✅)/cross(☐) on each feature button."""
    def _lbl(code, emoji, name):
        tick = "✅ " if code in selected else "☐ "
        return KeyboardButton(text=f"{tick}{emoji} {name}")

    return ReplyKeyboardMarkup(
        keyboard=[
            [_lbl("DASHBOARD", "📊", "DASHBOARD"), _lbl("REFERRAL", "🤝", "REFERRAL")],
            [_lbl("REWARD_STORE", "🛍️", "REWARD STORE"), _lbl("SEARCH_CODE", "🔍", "SEARCH CODE")],
            [_lbl("GUIDE", "📖", "GUIDE"), _lbl("RATE_AGENT", "⭐", "RATE AGENT")],
            [_lbl("TUTORIAL", "📺", "WATCH TUTORIAL"), _lbl("RULES", "📜", "RULES")],
            [KeyboardButton(text="📎 SELECT ALL"), KeyboardButton(text="🚫 DESELECT ALL")],
            [KeyboardButton(text="✅ DONE"), KeyboardButton(text="❌ CANCEL")],
        ],
        resize_keyboard=True,
    )


_FEATURE_MAP = {
    "SEARCH CODE":    "SEARCH_CODE",
    "DASHBOARD":      "DASHBOARD",
    "WATCH TUTORIAL": "TUTORIAL",
    "RULES":          "RULES",
    "GUIDE":          "GUIDE",
    "RATE AGENT":     "RATE_AGENT",
    "REWARD STORE":   "REWARD_STORE",
    "REFERRAL":       "REFERRAL",
}


def _resolve_feature(text: str):
    """Strip leading tick/emoji prefix and return the canonical feature key, or None."""
    # Remove leading ✅/☐ and strip
    clean = text.lstrip("✅☐ ").strip()
    # Remove leading emoji (any non-alpha character sequence before the first letter)
    import re as _re
    clean = _re.sub(r'^[^A-Za-z]+', '', clean).strip()
    return _FEATURE_MAP.get(clean.upper())


@router.message(ShootStates.selecting_suspend_features, ~F.text.startswith("/"))
async def process_suspend_features(message: types.Message, state: FSMContext):
    """Process feature suspension selection — accumulates toggles, saves only on DONE."""
    txt = (message.text or "").strip()

    # ── CANCEL ──────────────────────────────────────────────────────
    if "CANCEL" in txt:
        await state.clear()
        await message.answer("✅ Suspension cancelled.", reply_markup=get_suspend_menu(), parse_mode="Markdown")
        return

    # Read current selection — always from the SAME key: 'suspended_features'
    data = await state.get_data()
    selected: list = list(data.get("suspended_features", []))

    # ── DONE ────────────────────────────────────────────────────────
    if "DONE" in txt:
        if not selected:
            await message.answer(
                "⚠️ **No features selected.**\n\nTap at least one feature button to suspend it, then tap ✅ DONE.",
                reply_markup=_build_suspend_keyboard(selected),
                parse_mode="Markdown"
            )
            return

        user_id    = data.get("user_id")
        msa_id     = data.get("msa_id")
        first_name = data.get("first_name")

        try:
            # ── Save to DB ──────────────────────────────────────────
            col_suspended_features.update_one(
                {"user_id": user_id},
                {"$set": {
                    "msa_id":                  msa_id,
                    "first_name":              first_name,
                    "bot1_suspended_features": selected,
                    "suspended_at":            now_local(),
                    "suspended_by":            message.from_user.id,
                }},
                upsert=True
            )

            # ── Notify user via Bot 1 ────────────────────────────────
            try:
                notification_text = (
                    "⚠️ **ACCOUNT RESTRICTION**\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "Some features have been temporarily suspended from your account.\n\n"
                    "**Suspended Features:**\n" +
                    "\n".join([f"  • {f.replace('_', ' ')}" for f in selected]) +
                    "\n\n━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "📞 **Support Access:** The SUPPORT button remains available.\n"
                    "💬 **Contact:** If you believe this is an error, please contact support.\n\n"
                    "Thank you for your understanding."
                )
                # Push restricted keyboard to user immediately
                restr_btns = []
                for feat, lbl in [
                    ("DASHBOARD",   "📊 DASHBOARD"),
                    ("REFERRAL",    "🤝 REFERRAL"),
                    ("REWARD_STORE","🛍️ REWARD STORE"),
                    ("SEARCH_CODE", "🔍 SEARCH CODE"),
                    ("GUIDE",       "📖 AGENT GUIDE"),
                    ("RATE_AGENT",  "⭐ RATE AGENT"),
                    ("TUTORIAL",    "📺 WATCH TUTORIAL"),
                    ("RULES",       "📜 RULES"),
                ]:
                    if feat not in selected:
                        restr_btns.append([KeyboardButton(text=lbl)])
                restr_btns.append([KeyboardButton(text="📞 SUPPORT")])
                await bot_1.send_message(
                    user_id, notification_text,
                    reply_markup=ReplyKeyboardMarkup(keyboard=restr_btns, resize_keyboard=True),
                    parse_mode="Markdown"
                )
            except Exception as notify_err:
                print(f"Failed to send suspension notification: {notify_err}")

            await state.clear()
            feature_lines = "\n".join([f"  • {f.replace('_', ' ')}" for f in selected])
            await message.answer(
                f"✅ **FEATURES SUSPENDED**\n\n"
                f"👤 {first_name} (`{msa_id}`)\n\n"
                f"⏸️ Suspended features:\n{feature_lines}\n\n"
                f"🕐 Suspended at: {now_local().strftime('%I:%M:%S %p')}\n\n"
                f"✉️ User has been notified via Bot 1.",
                reply_markup=get_suspend_menu(),
                parse_mode="Markdown"
            )
            print(f"⏸️ Features suspended for {user_id} ({msa_id}) by admin {message.from_user.id}: {selected}")

        except Exception as e:
            await message.answer(f"❌ **SUSPEND FAILED:** {str(e)[:100]}", parse_mode="Markdown")
        return

    # ── SELECT ALL ──────────────────────────────────────────────────
    if "SELECT ALL" in txt:
        selected = ["SEARCH_CODE", "DASHBOARD", "TUTORIAL", "RULES", "GUIDE", "RATE_AGENT", "REWARD_STORE", "REFERRAL"]
        await state.update_data(suspended_features=selected)
        feature_lines = "\n".join([f"  ✅ {f.replace('_', ' ')}" for f in selected])
        await message.answer(
            f"✅ **All features selected!**\n\n"
            f"**Currently Selected:**\n{feature_lines}\n\n"
            f"Tap ✅ DONE to confirm or ❌ CANCEL to abort.",
            reply_markup=_build_suspend_keyboard(selected),
            parse_mode="Markdown"
        )
        return

    # ── DESELECT ALL ────────────────────────────────────────────────
    if "DESELECT ALL" in txt:
        selected = []
        await state.update_data(suspended_features=selected)
        await message.answer(
            "🚫 **All features deselected.**\n\n"
            "**Currently Selected:** _(none)_\n\n"
            "Tap features to add them, then tap ✅ DONE.",
            reply_markup=_build_suspend_keyboard(selected),
            parse_mode="Markdown"
        )
        return

    # ── FEATURE TOGGLE ──────────────────────────────────────────────
    feature_key = _resolve_feature(txt)
    if feature_key:
        if feature_key in selected:
            selected.remove(feature_key)
            action = "☐ Removed"
        else:
            selected.append(feature_key)
            action = "✅ Added"

        # Save back under the SAME consistent key
        await state.update_data(suspended_features=selected)

        if selected:
            sel_lines = "\n".join([f"  ✅ {f.replace('_', ' ')}" for f in selected])
        else:
            sel_lines = "  _(none yet)_"

        await message.answer(
            f"{action}: **{feature_key.replace('_', ' ')}**\n\n"
            f"**Currently Selected:**\n{sel_lines}\n\n"
            f"Keep tapping to toggle. Tap ✅ DONE when ready.",
            reply_markup=_build_suspend_keyboard(selected),
            parse_mode="Markdown"
        )
        return

    # ── Unknown input — show current state ──────────────────────────
    await message.answer(
        "ℹ️ Tap the feature buttons above to toggle them on/off.\n"
        "Tap **✅ DONE** when finished or **❌ CANCEL** to abort.",
        reply_markup=_build_suspend_keyboard(selected),
        parse_mode="Markdown"
    )


@router.message(F.text == "▶️ UNSUSPEND")
async def unsuspend_features_start(message: types.Message, state: FSMContext):
    """Start unsuspend features flow"""
    await state.set_state(ShootStates.waiting_for_unsuspend_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🔓 **UNSUSPEND FEATURES**\n\n"
        "Enter the user's **MSA ID** or **User ID** to remove all suspended features:\n\n"
        "This will restore full access to all Bot 1 features.\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_unsuspend_id, ~F.text.startswith("/"))
async def process_unsuspend_id(message: types.Message, state: FSMContext):
    """Process unsuspend features ID input"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_suspend_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching user...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        
        # Check if user has any suspended features
        suspend_doc = col_suspended_features.find_one({"user_id": user_id})
        
        if not suspend_doc:
            await loading_msg.delete()
            await message.answer(
                f"ℹ️ **NO SUSPENDED FEATURES**\n\n"
                f"👤 {first_name} (`{msa_id}`)\n\n"
                f"This user has no suspended features.",
                reply_markup=get_suspend_menu(),
                parse_mode="Markdown"
            )
            return
        
        suspended_features = suspend_doc.get("bot1_suspended_features", [])
        
        # Remove all suspended features
        try:
            col_suspended_features.delete_one({"user_id": user_id})
            
            # Send notification via Bot 1 to user
            try:
                notification_text = (
                    "✅ **FEATURES RESTORED**\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "All suspended features have been removed from your account.\n\n"
                    "🎉 **Full Access Restored**\n"
                    "You now have access to all Bot 1 features.\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "Your menu has been automatically restored below. 👇"
                )
                
                # Create full menu keyboard
                from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
                menu_keyboard = ReplyKeyboardMarkup(
                    keyboard=[
                        [KeyboardButton(text="📊 DASHBOARD")],
                        [KeyboardButton(text="🔍 SEARCH CODE")],
                        [KeyboardButton(text="📜 RULES")],
                        [KeyboardButton(text="📚 GUIDE")],
                        [KeyboardButton(text="📞 SUPPORT")]
                    ],
                    resize_keyboard=True
                )
                
                await bot_1.send_message(user_id, notification_text, reply_markup=menu_keyboard, parse_mode="Markdown")
            except Exception as e:
                print(f"Failed to send unsuspend notification: {e}")
            
            await loading_msg.delete()
            await state.clear()
            await message.answer(
                f"✅ **FEATURES UNSUSPENDED**\n\n"
                f"👤 {first_name} (`{msa_id}`)\n\n"
                f"🔓 Previously suspended features:\n" + "\n".join([f"  • {f.replace('_', ' ')}" for f in suspended_features]) +
                f"\n\n🕐 Unsuspended at: {now_local().strftime('%I:%M:%S %p')}\n\n"
                f"✉️ User has been notified and menu restored via Bot 1.",
                reply_markup=get_suspend_menu(),
                parse_mode="Markdown"
            )
            print(f"🔓 All features unsuspended for user {user_id} ({msa_id}) by admin {message.from_user.id}")
        
        except Exception as e:
            await loading_msg.delete()
            await message.answer(f"❌ **UNSUSPEND FAILED:** {str(e)[:100]}", parse_mode="Markdown")
    
    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


@router.message(F.text == "🔍 SEARCH USER")
async def shoot_search_user_start(message: types.Message, state: FSMContext):
    """Start shoot search user flow"""
    await state.set_state(ShootStates.waiting_for_shoot_search_id)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🔍 **SEARCH USER - DETAILED VIEW**\n\n"
        "Enter the user's **MSA ID** or **User ID** for complete details:\n\n"
        "This will show:\n"
        "  • Ban status\n"
        "  • Suspended features\n"
        "  • Support tickets\n"
        "  • Activity history\n\n"
        "Type ⬅️ BACK or ❌ CANCEL to abort.",
        reply_markup=back_keyboard,
        parse_mode="Markdown"
    )


@router.message(ShootStates.waiting_for_shoot_search_id, ~F.text.startswith("/"))
async def process_shoot_search(message: types.Message, state: FSMContext):
    """Process shoot search user"""
    if message.text and message.text.strip() in ["⬅️ BACK", "❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_shoot_menu(), parse_mode="Markdown")
        return
    
    search_input = message.text.strip()
    loading_msg = await message.answer("⏳ Searching database...", parse_mode="Markdown")
    
    try:
        # Find user — cross-collection: checks col_user_tracking AND col_msa_ids
        user_doc = _resolve_user(search_input)
        
        if not user_doc:
            await loading_msg.delete()
            await message.answer(
                f"❌ **USER NOT FOUND**\n\n"
                f"No user found with ID: `{search_input}`",
                parse_mode="Markdown"
            )
            return
        
        user_id = user_doc.get("user_id")
        msa_id = user_doc.get("msa_id", "N/A")
        first_name = user_doc.get("first_name", "Unknown")
        username = user_doc.get("username", "N/A")
        source = user_doc.get("source", "N/A")
        first_start = user_doc.get("first_start")
        last_start = user_doc.get("last_start")
        
        # Check ban status
        ban_doc = col_banned_users.find_one({"user_id": user_id})
        ban_status = "🟢 Active" if not ban_doc else "🔴 Banned"
        
        ban_date = "N/A"
        if ban_doc and ban_doc.get("banned_at"):
            b_at = ban_doc.get("banned_at")
            ban_date = b_at.strftime("%b %d, %Y at %I:%M:%S %p") if hasattr(b_at, 'strftime') else str(b_at)
        
        # Count suspended features
        suspend_count = col_suspended_features.count_documents({"user_id": user_id})
        
        # Count support tickets
        ticket_count = col_support_tickets.count_documents({"user_id": user_id})
        open_tickets = col_support_tickets.count_documents({"user_id": user_id, "status": "open"})
        
        # Format timestamps
        first_start_str = first_start.strftime("%b %d, %Y at %I:%M:%S %p") if hasattr(first_start, 'strftime') else str(first_start) if first_start else "N/A"
        last_start_str = last_start.strftime("%b %d, %Y at %I:%M:%S %p") if hasattr(last_start, 'strftime') else str(last_start) if last_start else "N/A"
        
        # Build detailed report
        credit_doc = db['bot1_msa_credits'].find_one({'user_id': user_id}) if user_id else None
        credits_total = credit_doc.get('balance', 0) if credit_doc else 0
        credits_breakdown = ""
        if credit_doc and credit_doc.get("ledger"):
            src_totals = {}
            for entry in credit_doc["ledger"]:
                pts = entry.get("pts", 0)
                reason = entry.get("reason", "Unknown").replace("—", "-").strip()
                if pts > 0:
                    src_totals[reason] = src_totals.get(reason, 0) + pts
            if src_totals:
                credits_breakdown = "".join([f"\n   └─ {k}: +{v}" for k, v in src_totals.items()])

        report = (
            f"🔍 **DETAILED USER REPORT**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
            
            f"👤 **BASIC INFO**\n"
            f"🆔 MSA ID: `{msa_id}`\n"
            f"👁️ User ID: `{user_id}`\n"
            f"👤 Name: {first_name}\n"
            f"📱 Username: @{username if username != 'N/A' else 'None'}\n\n"
            
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 **STATUS**\n"
            f"🔒 Account: {ban_status}\n"
            f"⏸️ Suspended Features: {suspend_count}\n"
            f"🎫 Support Tickets: {ticket_count} ({open_tickets} open)\n"
            f"👥 Referrals: {col_referrals.count_documents({'referrer_id': user_id}) if user_id else 0}\n"
            f"💳 Credits: {credits_total}{credits_breakdown}\n"
            f"⭐ Review: {str(col_reviews.find_one({'user_id': user_id})['stars']) + '⭐' if user_id and col_reviews.find_one({'user_id': user_id}) else 'None'}\n\n"
            
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 **ACTIVITY**\n"
            f"🔗 Entry Source: {source}\n"
            f"📅 First Joined: {first_start_str}\n"
            f"⏰ Last Active: {last_start_str}\n"
        )
        
        if ban_doc:
            ban_type_s = "⏰ TEMPORARY" if ban_doc.get("ban_type") == "temporary" else "🔴 PERMANENT"
            ban_exp_s = ""
            if ban_doc.get("ban_expires"):
                b_exp = ban_doc["ban_expires"]
                b_exp_str = b_exp.strftime('%b %d at %I:%M %p') if hasattr(b_exp, 'strftime') else str(b_exp)
                ban_exp_s = f"\n  └─ Expires: {b_exp_str}"
            report += (
                f"\n🚫 **Ban Details:**\n"
                f"  └─ Type: {ban_type_s}\n"
                f"  └─ Banned: {ban_date}\n"
                f"  └─ Reason: {_esc_md(ban_doc.get('reason', 'N/A'))}{ban_exp_s}\n"
            )

        # MSA allocation date from msa_ids collection
        msa_alloc = col_msa_ids.find_one({"user_id": user_id})
        if msa_alloc and msa_alloc.get("assigned_at"):
            a_at = msa_alloc["assigned_at"]
            a_at_str = a_at.strftime('%b %d, %Y at %I:%M:%S %p') if hasattr(a_at, 'strftime') else str(a_at)
            report += f"\n🆔 **MSA Allocated:** {a_at_str}\n"

        await loading_msg.delete()
        await state.clear()
        await message.answer(report, reply_markup=get_shoot_menu(), parse_mode="Markdown")
        print(f"🔍 Admin {message.from_user.id} searched user {msa_id}")

    except Exception as e:
        await loading_msg.delete()
        await message.answer(f"❌ **ERROR:** {str(e)[:100]}", parse_mode="Markdown")


def _get_ticket_category(issue_text: str) -> str:
    """Auto-classify ticket category based on keywords in issue_text"""
    txt = (issue_text or "").lower()
    if any(k in txt for k in ["login", "auth", "password", "code", "msa", "verification", "verify", "account"]):
        return "🔐 AUTH"
    elif any(k in txt for k in ["credit", "pay", "buy", "point", "token", "sub", "deposit", "money", "claim"]):
        return "💳 CREDITS"
    elif any(k in txt for k in ["error", "bug", "broken", "fail", "crash", "stuck", "issue", "not working", "help"]):
        return "🐞 BUG"
    elif any(k in txt for k in ["ban", "block", "suspend", "warn", "restrict"]):
        return "🚫 RESTRICTION"
    return "❓ GENERAL"


def _get_priority_badge(priority: str) -> str:
    """Return colored emoji badge for ticket priority"""
    p = (priority or "normal").lower()
    if p == "urgent":
        return "🔴 URGENT"
    elif p == "high":
        return "🟠 HIGH"
    elif p == "low":
        return "🟢 LOW"
    return "🟡 NORMAL"

