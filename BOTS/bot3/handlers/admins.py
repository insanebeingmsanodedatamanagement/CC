"""Bot 3 module: `bot3.handlers.admins`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import datetime
import re

from bot3.config import ACTIVE_ENV_FILE, MASTER_ADMIN_ID, OWNER_ID, OWNER_PASSWORD, _html_escape, bot, logger
from bot3.database import col_admins, col_backups, col_banned_users, col_ig_content, col_pdfs
from bot3.services.backup_engine import create_backup_file, get_month_year_name
from bot3.services.core_services import AdminManagementStates, AdminPermissionStates, AdminRoleStates, DEFAULT_SAFE_PERMISSIONS, PERMISSIONS, ROLES, ban_user, check_authorization, get_admin_config_menu, get_ban_config_menu, get_cancel_keyboard, get_main_menu, get_roles_menu, is_admin, is_banned, log_user_action

router = Router(name="bot3_admins")

@router.message(F.text == "👥 ADMINS")
async def admin_menu_handler(message: types.Message):
    """Show Admin Management Menu"""
    if not await check_authorization(message, "Access Admin Menu", "can_manage_admins"):
        return
    
    await message.answer("🔐 <b>Admin Management</b>\nSelect an option below:", reply_markup=get_admin_config_menu(), parse_mode="HTML")


@router.message(F.text == "📋 LIST ADMINS")
async def list_admins_handler(message: types.Message, state: FSMContext):
    """List all admins from database with pagination"""
    if not await check_authorization(message, "List Admins", "can_manage_admins"):
        return
    
    # Reset page to 0
    await state.update_data(admin_page=0)
    await state.set_state(AdminManagementStates.viewing_admin_list)
    await send_admin_list_view(message, page=0)


async def send_admin_list_view(message: types.Message, page: int = 0):
    """Display paginated list of admins"""
    ADMINS_PER_PAGE = 5
    skip = page * ADMINS_PER_PAGE

    try:
        total_admins = col_admins.count_documents({"user_id": {"$ne": MASTER_ADMIN_ID}})
        admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}).skip(skip).limit(ADMINS_PER_PAGE))

        if not admins and page == 0:
            # Build keyboard with just back button
            kb = ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="⬅️ BACK TO ADMIN MENU")]],
                resize_keyboard=True
            )
            await message.answer("📋 <b>Admin List</b>\n\nNo other admins found in the database.", reply_markup=kb, parse_mode="HTML")
            return

        # Build message
        total_pages = max(1, (total_admins + ADMINS_PER_PAGE - 1) // ADMINS_PER_PAGE)
        text = f"📋 <b>Admin List</b> — Page {page + 1}/{total_pages} ({total_admins} total)\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"

        for i, admin in enumerate(admins, start=skip + 1):
            uid = admin.get("user_id", "?")
            name = admin.get("full_name", "Unknown")
            username = admin.get("username", "")
            perms = admin.get("permissions", [])
            perm_count = len(perms) if perms else 0
            is_locked = admin.get("is_locked", False)
            status_str = "[🔒 LOCKED]" if is_locked else "[🔓 ACTIVE]"

            username_str = f"@{username}" if username and username != "Unknown" else "No username"
            
            # Use same format but separate lines carefully
            text += f"<b>{i}.</b> `{uid}` — {name} {status_str}\n"
            text += f"   {username_str} | 🔑 {perm_count} permissions\n\n"

        text += "━━━━━━━━━━━━━━━━━━━━━━━━"

        # Build navigation keyboard
        nav_buttons = []
        if page > 0:
            nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
        if (skip + ADMINS_PER_PAGE) < total_admins:
            nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))

        keyboard_rows = []
        if nav_buttons:
            keyboard_rows.append(nav_buttons)

        keyboard_rows.append([KeyboardButton(text="⬅️ RETURN BACK"), KeyboardButton(text="🏠 MAIN MENU")])

        kb = ReplyKeyboardMarkup(keyboard=keyboard_rows, resize_keyboard=True)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")

    except Exception as e:
        logger.error(f"Error in send_admin_list_view: {e}")
        await message.answer(f"❌ Error loading admin list: {e}")


@router.message(AdminManagementStates.viewing_admin_list, F.text == "➡️ NEXT ADMINS")
async def next_admin_page(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = data.get("admin_page", 0) + 1
    await state.update_data(admin_page=page)
    await send_admin_list_view(message, page)


@router.message(AdminManagementStates.viewing_admin_list, F.text == "⬅️ PREV ADMINS")
async def prev_admin_page(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = max(0, data.get("admin_page", 0) - 1)
    await state.update_data(admin_page=page)
    await send_admin_list_view(message, page)


@router.message(F.text.in_({"⬅️ RETURN BACK", "🔙 BACK", "⬅️ BACK TO ADMIN MENU", "⬅️ BACK"}))
async def admin_list_back(message: types.Message, state: FSMContext):
    """Return to Admin Management menu from list view"""
    if not await check_authorization(message, "Admin Menu", "can_manage_admins"):
        return
    await state.clear()
    await message.answer(
        "🔐 <b>Admin Management</b>\nSelect an option below:",
        reply_markup=get_admin_config_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🚫 BAN CONFIG")
async def ban_config_menu_handler(message: types.Message):
    """Show Ban Configuration Menu"""
    if not await check_authorization(message, "Access Ban Config", "can_manage_admins"):
        return
    await message.answer("🚫 <b>BAN CONFIGURATION</b>\nSelect an option below:", reply_markup=get_ban_config_menu(), parse_mode="HTML")


@router.message(F.text == "⬅️ BACK TO ADMIN MENU")
async def back_to_admin_menu_handler(message: types.Message):
    """Return to Admin Menu"""
    if not await check_authorization(message, "Back to Admin Menu", "can_manage_admins"):
        return
    await message.answer("👥 <b>ADMIN CONFIGURATION</b>", reply_markup=get_admin_config_menu(), parse_mode="HTML")


@router.message(F.text == "🚫 BAN USER")
async def ban_user_start(message: types.Message, state: FSMContext):
    """Start ban user flow"""
    if not await check_authorization(message, "Ban User", "can_manage_admins"):
        return
    await state.set_state(AdminManagementStates.waiting_for_ban_user_id)
    await message.answer(
        "🚫 <b>BAN USER</b>\n\n"
        "Please enter the <b>Telegram User ID</b> of the user to ban.\n"
        "They will be blocked from accessing the bot.",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(AdminManagementStates.waiting_for_ban_user_id, ~F.text.startswith("/"))
async def ban_user_process_id(message: types.Message, state: FSMContext):
    """Process ban user ID"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_ban_config_menu())
        return

    try:
        if not message.text.isdigit():
            await message.answer("⚠️ Invalid ID. Please enter a numeric User ID.", reply_markup=get_cancel_keyboard())
            return
            
        ban_id = int(message.text)
        
        # Prevent banning Admins
        if is_admin(ban_id):
            await message.answer(
                "⛔ <b>ACTION DENIED</b>\n\n"
                "You cannot ban an active Admin!\n"
                "<i>Please remove them from the Admin list first.</i>", 
                reply_markup=get_ban_config_menu(),
                parse_mode="HTML"
            )
            await state.clear()
            return
            
        # Check if already banned
        if is_banned(ban_id):
            await message.answer(
                f"⚠️ <b>User `{ban_id}` is already banned!</b>", 
                reply_markup=get_ban_config_menu(),
                parse_mode="HTML"
            )
            await state.clear()
            return
            
        # Ban User
        reason = f"Manual Ban by Admin {message.from_user.id}"
        ban_user(ban_id, "Unknown", "Unknown", reason) # Helper function handles logging
        
        await state.clear()
        await message.answer(
            f"✅ <b>SUCCESS!</b>\n\nUser `{ban_id}` has been BANNED.",
            reply_markup=get_ban_config_menu(),
            parse_mode="HTML"
        )
        
    except Exception as e:
        logger.error(f"Error banning user: {e}")
        await message.answer(f"❌ Error banning user: {e}", reply_markup=get_ban_config_menu())
        await state.clear()


@router.message(F.text == "✅ UNBAN USER")
async def unban_user_start(message: types.Message, state: FSMContext):
    """Start unban user flow"""
    if not await check_authorization(message, "Unban User", "can_manage_admins"):
        return
    await state.set_state(AdminManagementStates.waiting_for_unban_user_id)
    await message.answer(
        "✅ <b>UNBAN USER</b>\n\n"
        "Please enter the <b>Telegram User ID</b> of the user to unban.",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(AdminManagementStates.waiting_for_unban_user_id, ~F.text.startswith("/"))
async def unban_user_process_id(message: types.Message, state: FSMContext):
    """Process unban user ID"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_ban_config_menu())
        return

    try:
        if not message.text.isdigit():
            await message.answer("⚠️ Invalid ID. Please enter a numeric User ID.", reply_markup=get_cancel_keyboard())
            return
            
        unban_id = int(message.text)
        
        # Check if banned (Check DB directly to allow unbanning Exempt users too)
        banned_doc = col_banned_users.find_one({"user_id": unban_id})
        if not banned_doc:
            await message.answer(
                f"⚠️ <b>User {unban_id} is NOT found in ban list.</b>", 
                reply_markup=get_ban_config_menu(),
                parse_mode="HTML"
            )
            await state.clear()
            return
            
        # Unban User
        col_banned_users.delete_one({"user_id": unban_id})
        logger.info(f"User {unban_id} unbanned by Admin {message.from_user.id}")
        
        await state.clear()
        await message.answer(
            f"✅ <b>SUCCESS!</b>\n\nUser `{unban_id}` has been UNBANNED.",
            reply_markup=get_ban_config_menu(),
            parse_mode="HTML"
        )
        
    except Exception as e:
        logger.error(f"Error unbanning user: {e}")
        await message.answer(f"❌ Error unbanning user: {e}", reply_markup=get_ban_config_menu())
        await state.clear()


@router.message(F.text == "📋 LIST BANNED")
async def list_banned_handler(message: types.Message):
    """List all banned users with details"""
    if not await check_authorization(message, "List Banned", "can_manage_admins"):
        return
    
    banned_users = list(col_banned_users.find({}))
    
    if not banned_users:
        await message.answer("⚠️ <b>No banned users found.</b>", reply_markup=get_ban_config_menu(), parse_mode="HTML")
        return
        
    msg = "🚫 <b>BANNED USERS LIST</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    count = 0
    for user in banned_users:
        count += 1
        uid = user.get("user_id")
        reason = user.get("reason", "No reason provided")
        
        # Format Date
        date_val = user.get("banned_at", "Unknown")
        date_str = "Unknown"
        if isinstance(date_val, datetime):
            date_str = date_val.strftime("%Y-%m-%d %I:%M %p") # Date + Time (AM/PM)
        elif isinstance(date_val, str):
            date_str = date_val
            
        # Get Name (if saved)
        name = user.get("full_name", "Unknown")
        
        msg += (
            f"{count}. <b>{name}</b> (`{uid}`)\n"
            f"   📝 Reason: {reason}\n"
            f"   📅 Time: {date_str}\n\n"
        )
        
    if len(msg) > 4000:
        msg = msg[:4000] + "\n...(truncated)"
        
    await message.answer(msg, reply_markup=get_ban_config_menu(), parse_mode="HTML")


@router.message(F.text == "👔 ROLES")
@router.message(F.text == "🔒 LOCK/UNLOCK")
async def roles_menu_handler(message: types.Message, state: FSMContext):
    """Show list of admins to select for Role Assignment or Lock/Unlock"""
    if not await check_authorization(message, "Manage Roles", "can_manage_admins"):
        return
        
    # Check if admins exist excluding Master Admin
    if col_admins.count_documents({"user_id": {"$ne": MASTER_ADMIN_ID}}) == 0:
        await message.answer("⚠️ No other admins found.", reply_markup=get_admin_config_menu())
        return

    # Determine Mode
    mode = "roles"
    if message.text == "🔒 LOCK/UNLOCK":
        mode = "lock"
    
    await state.update_data(role_menu_mode=mode)
        
    await state.set_state(AdminRoleStates.waiting_for_admin_selection)
    await state.update_data(role_admin_page=0)
    await send_role_admin_list(message, 0, mode)


async def send_role_admin_list(message: types.Message, page: int, mode: str = "roles"):
    """Helper to send paginated admin list for role selection or lock/unlock"""
    ITEMS_PER_PAGE = 10
    admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}).sort("added_at", 1))
    total_admins = len(admins)
    total_pages = max(1, (total_admins + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    
    # Cap page just in case
    page = min(page, max(0, total_pages - 1))
    
    start = page * ITEMS_PER_PAGE
    end = min(start + ITEMS_PER_PAGE, total_admins)
    current_admins = admins[start:end]
    
    # Build Keyboard & Text List
    keyboard = []
    admin_list_text = ""
    
    # Admin Buttons (2 per row)
    row = []
    for i, admin in enumerate(current_admins):
        user_id = admin.get("user_id")
        
        # Smartly extract Name, fallback to Username, then User ID
        name = admin.get("full_name")
        if not name or name == str(user_id):
            name = admin.get("username")
            if not name:
                name = "Admin"
                
        is_locked = admin.get("is_locked", False)
        status_str = "[🔒 LOCKED]" if is_locked else "[🔓 ACTIVE]"
        
        # Add to text list
        global_idx = start + i + 1
        admin_list_text += f"{global_idx}. <b>{_html_escape(name)}</b> (`{user_id}`) {status_str}\n"
        
        # Button Format changes based on mode
        if mode == "lock":
            icon = "🔒" if is_locked else "🔓"
            btn_text = f"{icon} {name} [{user_id}]"
        else:
            btn_text = f"👤 {name} [{user_id}]"
            
        row.append(KeyboardButton(text=btn_text))
        if len(row) == 2:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
        
    # Pagination Buttons
    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text="⬅️ PREV ROLES"))
    if page < total_pages - 1:
        nav_row.append(KeyboardButton(text="➡️ NEXT ROLES"))
    if nav_row:
        keyboard.append(nav_row)
        
    # Standard Controls
    keyboard.append([KeyboardButton(text="⬅️ RETURN BACK"), KeyboardButton(text="🏠 MAIN MENU")])
    
    header = "LOCK/UNLOCK" if mode == "lock" else "MODIFY ROLE"
    action = "toggle lock status" if mode == "lock" else "modify their role"
    
    await message.answer(
        f"👔 <b>SELECT ADMIN TO {header}</b>\n\n"
        f"Select an admin from the list below to {action}:\n\n"
        f"{admin_list_text}\n"
        f"Page {page + 1}/{total_pages}",
        reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True),
        parse_mode="HTML"
    )


@router.message(AdminRoleStates.waiting_for_admin_selection, F.text == "➡️ NEXT ROLES")
async def next_role_page(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = data.get("role_admin_page", 0) + 1
    mode = data.get("role_menu_mode", "roles")
    await state.update_data(role_admin_page=page)
    await send_role_admin_list(message, page, mode)


@router.message(AdminRoleStates.waiting_for_admin_selection, F.text == "⬅️ PREV ROLES")
async def prev_role_page(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = max(0, data.get("role_admin_page", 0) - 1)
    mode = data.get("role_menu_mode", "roles")
    await state.update_data(role_admin_page=page)
    await send_role_admin_list(message, page, mode)


@router.message(AdminRoleStates.waiting_for_admin_selection, ~F.text.startswith("/"))
async def role_admin_selected(message: types.Message, state: FSMContext):
    """Admin selected for role or lock toggle"""
    text = message.text
    
    if text == "❌ CANCEL" or text == "⬅️ RETURN BACK":
        await state.clear()
        await message.answer("↩️ Returned to Admin menu.", reply_markup=get_admin_config_menu())
        return

    # Try to extract ID from button text "Name [ID]" or "(ID)" for legacy
    import re
    match = re.search(r"\[(\d+)\]$", text)
    if not match:
        match = re.search(r"\((\d+)\)$", text)
        
    target_admin_id = None
    if match:
        target_admin_id = int(match.group(1))
    elif text.isdigit():
        target_admin_id = int(text)
    else:
        await message.answer("⚠️ Invalid selection. Please click a user button.", reply_markup=get_cancel_keyboard())
        return
        
    # Verify admin exists (Direct DB check to allow managing locked admins)
    admin_doc = col_admins.find_one({"user_id": target_admin_id})
    if not admin_doc and target_admin_id != MASTER_ADMIN_ID:
        await message.answer(f"⚠️ User {target_admin_id} is not an admin.", reply_markup=get_admin_config_menu())
        await state.clear()
        return
        
    # Prevent modifying Master Admin
    if target_admin_id == MASTER_ADMIN_ID:
        await message.answer("⛔ You cannot modify the Master Admin.", reply_markup=get_admin_config_menu())
        await state.clear()
        return
    # A manager must never change their OWN role (self-escalation to full access)
    if target_admin_id == message.from_user.id and message.from_user.id not in (MASTER_ADMIN_ID, OWNER_ID):
        await message.answer("⛔ You can't change your own role — ask the owner.", reply_markup=get_admin_config_menu())
        await state.clear()
        return

    admin_name = admin_doc.get("full_name", "Admin")
    is_locked = admin_doc.get("is_locked", False)
    
    # Determine Menu based on Mode
    data = await state.get_data()
    mode = data.get("role_menu_mode", "roles")
    current_page = data.get("role_admin_page", 0)
    
    if mode == "lock":
        # Instantly toggle lock status and stay on the same paginated keyboard
        new_lock_state = not is_locked
        col_admins.update_one({"user_id": target_admin_id}, {"$set": {"is_locked": new_lock_state}})
        
        status_text = "LOCKED (Inactive)" if new_lock_state else "UNLOCKED (Active)"
        icon = "🔒" if new_lock_state else "🔓"
        
        log_user_action(message.from_user, f"{icon} ADMIN STATUS CHANGED", f"Set {target_admin_id} to {status_text}")
        
        await message.answer(
            f"✅ <b>STATUS UPDATED</b>\n\n"
            f"👤 Admin: {admin_name} (`{target_admin_id}`)\n"
            f"{icon} Status: <b>{status_text}</b>",
            parse_mode="HTML"
        )
        
        # Refresh the active page
        await send_role_admin_list(message, current_page, mode)
        return
        
    # Standard role assignment flow (mode == "roles")
    await state.update_data(target_admin_id=target_admin_id)
    await state.set_state(AdminRoleStates.waiting_for_role_selection)
    
    target_menu = get_roles_menu()
    msg_text = f"👔 <b>SELECT ROLE FOR {_html_escape(admin_name)}</b> (`{target_admin_id}`)\n\nChoose a role to apply permissions:"
    
    await message.answer(
        msg_text,
        reply_markup=target_menu,
        parse_mode="HTML"
    )


@router.message(AdminRoleStates.waiting_for_role_selection, ~F.text.startswith("/"))
async def role_selected_process(message: types.Message, state: FSMContext):
    """Apply selected role"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_admin_config_menu())
        return

    selected_role = message.text
    
    data = await state.get_data()
    target_admin_id = data.get("target_admin_id")
    
    role_key = None
    if "OWNER" in selected_role: 
        # Trigger Ownership Transfer Flow
        await state.update_data(target_role="OWNER")
        await state.set_state(AdminRoleStates.waiting_for_owner_password)
        await message.answer(
            "🔐 <b>SECURITY CHECK</b>\n\n"
            "Resetting Ownership requires a password.\n"
            "Please enter the <b>Owner Password</b>:",
            reply_markup=get_cancel_keyboard(),
            parse_mode="HTML"
        )
        return

    elif "MANAGER" in selected_role: role_key = "MANAGER"
    elif "ADMIN" in selected_role: role_key = "ADMIN"
    elif "MODERATOR" in selected_role: role_key = "MODERATOR"
    elif "SUPPORT" in selected_role: role_key = "SUPPORT"
    
    # Handle Lock/Unlock
    elif "🔒 LOCK" in selected_role:
        # Check if already locked
        admin_doc = col_admins.find_one({"user_id": target_admin_id})
        if admin_doc and admin_doc.get("is_locked", False):
            await message.answer(f"⚠️ <b>Admin {target_admin_id} is ALREADY LOCKED.</b>", reply_markup=get_admin_config_menu(), parse_mode="HTML")
            await state.clear()
            return

        col_admins.update_one({"user_id": target_admin_id}, {"$set": {"is_locked": True}})
        log_user_action(message.from_user, "ADMIN LOCKED", f"Locked {target_admin_id}")
        await state.clear()
        await message.answer(
            f"🔒 <b>ADMIN LOCKED</b>\n\nUser `{target_admin_id}` has been locked.\nThey have NO access.",
            reply_markup=get_admin_config_menu(), parse_mode="HTML"
        )
        return
        
    elif "🔓 UNLOCK" in selected_role:
        # Check if already unlocked
        admin_doc = col_admins.find_one({"user_id": target_admin_id})
        if admin_doc and not admin_doc.get("is_locked", False):
            await message.answer(f"⚠️ <b>Admin {target_admin_id} is ALREADY UNLOCKED.</b>", reply_markup=get_admin_config_menu(), parse_mode="HTML")
            await state.clear()
            return

        col_admins.update_one({"user_id": target_admin_id}, {"$set": {"is_locked": False}})
        log_user_action(message.from_user, "ADMIN UNLOCKED", f"Unlocked {target_admin_id}")
        
        # Send Role Message on Unlock
        if admin_doc:
            perms = admin_doc.get("permissions", [])
            # Determine role from perms
            detected_role = "SUPPORT"
            for r_name, r_perms in ROLES.items():
                if set(r_perms) == set(perms):
                    detected_role = r_name
                    break
            
            try:
                caps_list = []
                if detected_role == "OWNER": caps_list = ["• Absolute Power", "• Manage Everything"]
                elif detected_role == "MANAGER": caps_list = ["• Manage Admins", "• Manage Content", "• View Analytics"]
                elif detected_role == "ADMIN": caps_list = ["• Manage Content", "• Manage Links", "• View Analytics"]
                elif detected_role == "MODERATOR": caps_list = ["• Add/Edit Content", "• Search Database"]
                elif detected_role == "SUPPORT": caps_list = ["• View Content", "• Search Only"]
                
                caps_str = "\n".join(caps_list)
                
                await bot.send_message(
                    target_admin_id,
                    f"🌟 <b>ACCESS RESTORED</b>\n"
                    f"━━━━━━━━━━━━━━━━━━\n\n"
                    f"<b>Dear Administrator,</b>\n\n"
                    f"Your account status has been officially <b>UNLOCKED</b>.\n\n"
                    f"You are currently designated as a <b>{detected_role}</b>. "
                    f"Your authorized system capabilities are outlined below:\n\n"
                    f"{caps_str}\n\n"
                    f"<i>Access restored and authorized by {message.from_user.full_name}.</i>",
                    parse_mode="HTML"
                )
            except Exception as e:
                logger.error(f"Failed to notify admin {target_admin_id} of unlock: {e}")

        await state.clear()
        await message.answer(
            f"🔓 <b>ADMIN UNLOCKED</b>\n\nUser `{target_admin_id}` has been unlocked.\nPermissions restored.",
            reply_markup=get_admin_config_menu(), parse_mode="HTML"
        )
        return
    
    if not role_key:
        await message.answer("⚠️ Invalid Role. Please select from keyboard.", reply_markup=get_roles_menu())
        return
        
    data = await state.get_data()
    target_admin_id = data.get("target_admin_id")
    
    # Get Permissions
    new_perms = ROLES.get(role_key)
    
    # Update DB
    col_admins.update_one(
        {"user_id": target_admin_id},
        {"$set": {"permissions": new_perms}}
    )
    
    # LOG
    log_user_action(message.from_user, "ROLE UPDATE", f"Set {target_admin_id} to {role_key}")
    
    # Notify Target Admin (Premium Message) ONLY if not locked
    admin_doc = col_admins.find_one({"user_id": target_admin_id})
    if admin_doc and not admin_doc.get("is_locked", False) and "UNLOCK" not in selected_role:
        try:
            caps_list = []
            if role_key == "MANAGER": caps_list = ["• Manage Admins", "• Manage Content", "• View Analytics"]
            elif role_key == "ADMIN": caps_list = ["• Manage Content", "• Manage Links", "• View Analytics"]
            elif role_key == "MODERATOR": caps_list = ["• Add/Edit Content", "• Search Database"]
            elif role_key == "SUPPORT": caps_list = ["• View Content", "• Search Only"]
            
            caps_str = "\n".join(caps_list)
            
            await bot.send_message(
                target_admin_id,
                f"🌟 <b>PROMOTION GRANTED</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n\n"
                f"<b>Dear Administrator,</b>\n\n"
                f"Your account has been officially elevated to <b>{role_key}</b> status.\n\n"
                f"Your new authorized system capabilities are outlined below:\n\n"
                f"{caps_str}\n\n"
                f"<i>Access granted and authorized by {message.from_user.full_name}.</i>",
                parse_mode="HTML"
            )
        except Exception as e:
            logger.error(f"Failed to notify admin {target_admin_id} of role change: {e}")
        
    await state.clear()
    await message.answer(
        f"✅ <b>SUCCESS!</b>\n\n"
        f"User `{target_admin_id}` is now <b>{role_key}</b>.\n"
        f"Permissions updated.",
        reply_markup=get_admin_config_menu(),
        parse_mode="HTML"
    )


@router.message(AdminRoleStates.waiting_for_owner_password, ~F.text.startswith("/"))
async def process_owner_password(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        # Return to Role Selection state instead of clearing
        await state.set_state(AdminRoleStates.waiting_for_role_selection)
        await message.answer("❌ Cancelled.", reply_markup=get_roles_menu())
        return

    try:
        await message.delete()  # never leave the owner password visible in the chat
    except Exception:
        pass
    if message.from_user.id not in (MASTER_ADMIN_ID, OWNER_ID):
        await state.clear()
        await message.answer("⛔ Only the current owner can transfer ownership.", reply_markup=get_roles_menu())
        return
    if not OWNER_PASSWORD or OWNER_PASSWORD == "change_this_password_immediately":
        await state.clear()
        await message.answer(
            "⛔ Ownership transfer is disabled until a private <code>OWNER_PASSWORD</code> is set in the env file.",
            reply_markup=get_roles_menu(), parse_mode="HTML")
        return

    password = message.text.strip()
    if password == OWNER_PASSWORD:
        # Check permissions — only the owner (who knows OWNER_PASSWORD) can confirm ownership transfer
        await state.set_state(AdminRoleStates.waiting_for_owner_confirm)
        
        data = await state.get_data()
        target_admin_id = data.get("target_admin_id")
        
        await message.answer(
            f"⚠️ <b>CRITICAL WARNING</b> ⚠️\n\n"
            f"You are about to transfer <b>OWNERSHIP</b> to `{target_admin_id}`.\n"
            f"This action is <b>IRREVERSIBLE</b> via the bot.\n"
            f"You will lose your Owner privileges.\n\n"
            f"Are you sure?",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="✅ YES, TRANSFER OWNERSHIP"), KeyboardButton(text="❌ CANCEL")]],
                resize_keyboard=True
            ),
            parse_mode="HTML"
        )
    else:
        await message.answer("⛔ <b>Incorrect Password.</b> Access Denied.", reply_markup=get_roles_menu(), parse_mode="HTML")
        await state.clear()


@router.message(AdminRoleStates.waiting_for_owner_confirm, ~F.text.startswith("/"))
async def process_owner_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ YES, TRANSFER OWNERSHIP":
        await state.set_state(AdminRoleStates.waiting_for_owner_second_confirm)
        await message.answer(
            "⚠️ <b>FINAL CONFIRMATION</b> ⚠️\n\n"
            "This is your last warning! Transferring ownership is permanent and you will become a manager.\n"
            "Are you ABSOLUTELY sure?",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="✅ YES, I AM SURE"), KeyboardButton(text="❌ CANCEL")]],
                resize_keyboard=True
            ),
            parse_mode="HTML"
        )
    else:
        # Return to Role Selection state
        await state.set_state(AdminRoleStates.waiting_for_role_selection)
        await message.answer("❌ Transfer Cancelled.", reply_markup=get_roles_menu())


@router.message(AdminRoleStates.waiting_for_owner_second_confirm, ~F.text.startswith("/"))
async def process_owner_second_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ YES, I AM SURE":
        data = await state.get_data()
        target_admin_id = data.get("target_admin_id")
        current_owner_id = message.from_user.id
        
        global MASTER_ADMIN_ID
        
        # 1. Promote New Owner
        col_admins.update_one(
            {"user_id": target_admin_id},
            {"$set": {
                "permissions": list(PERMISSIONS.keys()),
                "is_owner": True # Persistent Flag
            }}
        )
        
        # 2. Demote Old Owner (to Manager)
        if current_owner_id != target_admin_id: # Self-promotion check
            col_admins.update_one(
                {"user_id": current_owner_id},
                {"$set": {
                    "permissions": ROLES["MANAGER"],
                    "is_owner": False
                }}
            )
        
        # 3. Update Global Cache & env file permanently
        MASTER_ADMIN_ID = target_admin_id
        try:
            with open(ACTIVE_ENV_FILE, "r", encoding="utf-8") as f:
                env_data = f.read()
            # Replace MASTER_ADMIN_ID correctly
            if "MASTER_ADMIN_ID=" in env_data:
                env_data = re.sub(r"MASTER_ADMIN_ID=.*", f"MASTER_ADMIN_ID={target_admin_id}", env_data)
            else:
                env_data += f"\nMASTER_ADMIN_ID={target_admin_id}\n"
            with open(ACTIVE_ENV_FILE, "w", encoding="utf-8") as f:
                f.write(env_data)
        except Exception as e:
            logger.error(f"Failed to update {ACTIVE_ENV_FILE}: {e}")
            
        # Log
        log_user_action(message.from_user, "OWNERSHIP TRANSFER", f"New Owner: {target_admin_id}")
        
        # Notify Steps
        try:
             await bot.send_message(
                target_admin_id,
                "👑 <b>ALL HAIL THE NEW OWNER!</b>\n\n"
                "You have been granted <b>OWNERSHIP</b> of this bot.\n"
                "You now have absolute power.\n\n"
                "*Transfer authorized by previous owner.*",
                parse_mode="HTML"
            )
        except: pass
        
        await state.clear()
        await message.answer(
            "✅ <b>OWNERSHIP TRANSFERRED!</b>\n\n"
            f"New Owner: `{target_admin_id}`\n"
            "You are now a <b>MANAGER</b>.\n"
            "Please restart the bot for full effect.",
            reply_markup=get_main_menu(current_owner_id),
            parse_mode="HTML"
        )
        
    else:
        # Return to Role Selection state
        await state.set_state(AdminRoleStates.waiting_for_role_selection)
        await message.answer("❌ Transfer Cancelled.", reply_markup=get_roles_menu())


@router.message(F.text == "🔐 PERMISSIONS")
async def permissions_menu_handler(message: types.Message, state: FSMContext):
    """Show Permission Management - Select Admin"""
    if not await check_authorization(message, "Access Permissions"):
        return
    
    # Check if Master Admin (Only Master can manage permissions)
    if message.from_user.id != MASTER_ADMIN_ID:
        await message.answer("⛔ <b>ACCESS DENIED</b>\n\nOnly the Master Admin can manage permissions.", parse_mode="HTML")
        return

    # List admins to select (EXCLUDE MASTER ADMIN)
    admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}).sort("added_at", 1))
    
    if not admins:
        await message.answer("⚠️ <b>No additional admins found.</b>\nAdd admins first to configure permissions.", reply_markup=get_admin_config_menu(), parse_mode="HTML")
        return
        
    await state.set_state(AdminPermissionStates.waiting_for_admin_selection)
    
    msg = "🔐 <b>MANAGE PERMISSIONS</b>\n\nSelect an admin to configure:\n"
    keyboard = []
    
    for admin in admins:
        user_id = admin['user_id']
        name = admin.get('full_name', 'Unknown')
        username = f"(@{admin.get('username')})" if admin.get('username') else ""
        keyboard.append([KeyboardButton(text=str(user_id))]) # Send ID as text
        msg += f"• `{user_id}`: {name} {username}\n"
        
    keyboard.append([KeyboardButton(text="❌ CANCEL")])
    
    await message.answer(msg, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


@router.message(AdminPermissionStates.waiting_for_admin_selection, ~F.text.startswith("/"))
async def permission_admin_selected(message: types.Message, state: FSMContext):
    """Admin Selected - Show Permission Toggles"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_admin_config_menu())
        return
        
    if not message.text.isdigit():
        await message.answer("⚠️ Invalid ID. Please select a valid User ID.", reply_markup=get_cancel_keyboard())
        return
        
    target_id = int(message.text)
    # Owner-only: your own permissions and the master admin's can't be edited by managers
    if message.from_user.id not in (MASTER_ADMIN_ID, OWNER_ID) and target_id in (message.from_user.id, MASTER_ADMIN_ID):
        await message.answer("⛔ Only the owner can change this admin's permissions.", reply_markup=get_admin_config_menu())
        await state.clear()
        return
    admin = col_admins.find_one({"user_id": target_id})
    
    if not admin:
        await message.answer("⚠️ Admin not found.", reply_markup=get_admin_config_menu())
        await state.clear()
        return
        
    # Get current permissions (Default to None so we can initialize to empty as requested)
    current_perms = admin.get("permissions")
    if current_perms is None:
        current_perms = [] # Start blank so you explicitly grant what is needed
        
    # Save partial state
    await state.update_data(target_admin_id=target_id, current_perms=current_perms)
    await state.set_state(AdminPermissionStates.configuring_permissions)
    
    # Show toggles via Inline Keyboard (better for toggling)
    await send_permission_toggles(message, target_id, current_perms, admin.get("full_name", "Admin"))


async def send_permission_toggles(message: types.Message, target_id: int, current_perms: list, admin_name: str):
    """Helper to send/update permission toggle UI (Reply Keyboard)"""
    
    text = f"🔐 <b>CONFIGURING: {_html_escape(admin_name)}</b> (`{target_id}`)\n\n"
    text += "Use the buttons below to toggle permissions.\n"
    text += "✅ = Allowed | ❌ = Denied\n\n"
    text += "Click <b>💾 SAVE CHANGES</b> to save and exit."
    
    # Build Reply Keyboard
    keyboard = []
    
    # Permission Buttons (2 per row)
    row = []
    for perm_key, btn_text in PERMISSIONS.items():
        is_allowed = perm_key in current_perms
        status_icon = "✅" if is_allowed else "❌"
        # Button Text: "✅ 👥 ADMINS"
        row.append(KeyboardButton(text=f"{status_icon} {btn_text}"))
        if len(row) == 2:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
        
    # Actions
    keyboard.append([KeyboardButton(text="✅ SELECT ALL"), KeyboardButton(text="❌ REVOKE ALL")])
    keyboard.append([KeyboardButton(text="💾 SAVE CHANGES"), KeyboardButton(text="❌ CANCEL")])
    
    # Send message with ReplyKeyboard
    # Note: We rely on ReplyKeyboardMarkup to persistent the buttons until state is cleared
    await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


@router.message(AdminPermissionStates.configuring_permissions, ~F.text.startswith("/"))
async def permission_message_handler(message: types.Message, state: FSMContext):
    """Handle permission toggles via Text Messages"""
    data = await state.get_data()
    current_perms = data.get("current_perms", [])
    target_id = data.get("target_admin_id")
    
    text = message.text
    
    if text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_admin_config_menu())
        return

    elif text == "💾 SAVE CHANGES":
        col_admins.update_one(
            {"user_id": target_id},
            {"$set": {"permissions": current_perms}}
        )
        await state.clear()
        await message.answer(f"✅ <b>PERMISSIONS SAVED</b> for Admin `{target_id}`", reply_markup=get_admin_config_menu(), parse_mode="HTML")
        return

    elif text == "✅ SELECT ALL":
        current_perms = [p for p in DEFAULT_SAFE_PERMISSIONS] # Only Select Safe ones
        # Feedback message
        await message.answer("✅ <b>Safe permissions selected.</b>\n(Dangerous features must be toggled manually)", parse_mode="HTML")

    elif text == "❌ REVOKE ALL":
        current_perms = []
        # Feedback message
        await message.answer("❌ <b>All permissions revoked.</b>", parse_mode="HTML")

    else:
        # Check if it's a toggle button
        # Format: "✅ [NAME]" or "❌ [NAME]"
        # We need to find which permission key matches
        found_key = None
        for key, name in PERMISSIONS.items():
            if name in text: # "👥 ADMINS" in "✅ 👥 ADMINS"
                found_key = key
                break
        
        if found_key:
            if found_key in current_perms:
                current_perms.remove(found_key)
            else:
                current_perms.append(found_key)
        else:
            # Unknown input - ignore or show error
            await message.answer("⚠️ Invalid option. Please use the buttons.")
            return 

    # Update state
    await state.update_data(current_perms=current_perms)
    
    # Re-send menu to update button states
    admin = col_admins.find_one({"user_id": target_id})
    admin_name = admin.get("full_name", "Admin") if admin else "Admin"
    await send_permission_toggles(message, target_id, current_perms, admin_name)


async def check_and_create_missed_backup():
    """Check if current month's backup exists, create it if missing"""
    try:
        month_year = get_month_year_name()
        filename = f"Backup_{month_year}.zip"
        
        # Check if backup exists in database
        existing_backup = col_backups.find_one({"filename": filename})
        
        if not existing_backup:
            # Safety guard: never create a backup when BOTH collections are empty.
            # Empty data means either a fresh install or a data-loss event; creating
            # a backup now would insert a 0-count record that masks the real loss.
            _guard_pdf = col_pdfs.count_documents({})
            _guard_ig  = col_ig_content.count_documents({})
            if _guard_pdf == 0 and _guard_ig == 0:
                logger.warning(
                    "⚠️ Skipping startup backup — both collections are empty "
                    "(fresh install or data-loss event — see integrity alert)"
                )
                return
            logger.info(f"⚠️ No backup found for {month_year}, creating now...")
            success, filepath, metadata = await create_backup_file(auto=True)

            if success and metadata:
                logger.info(f"✅ Startup backup created: {metadata['filename']}")
                try:
                    caption = (
                        f"📦 <b>STARTUP BACKUP CREATED</b>\n\n"
                        f"No backup existed for {month_year}.\n"
                        f"✅ Created: <code>{metadata['filename']}</code>\n"
                        f"💾 Size: {metadata['file_size_mb']:.2f} MB\n"
                        f"📄 PDFs: {metadata['pdfs_count']} | 📸 IG: {metadata['ig_count']}\n\n"
                        f"This ensures no monthly backup is missed!"
                    )
                    await bot.send_document(
                        MASTER_ADMIN_ID,
                        types.FSInputFile(filepath),
                        caption=caption,
                        parse_mode="HTML"
                    )
                except Exception as send_err:
                    logger.warning(f"Could not send startup backup file: {send_err}")
                    try:
                        await bot.send_message(
                            MASTER_ADMIN_ID,
                            f"📦 <b>STARTUP BACKUP CREATED</b>\n\n"
                            f"✅ Created: <code>{metadata['filename']}</code>\n"
                            f"(File could not be delivered: {send_err})",
                            parse_mode="HTML"
                        )
                    except:
                        pass
            else:
                logger.error(f"❌ Failed to create startup backup for {month_year}")
        else:
            logger.info(f"✅ Backup for {month_year} already exists")
            
    except Exception as e:
        logger.error(f"❌ Startup backup check failed: {e}")

