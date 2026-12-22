"""Bot 2 module: `bot2.handlers.admins`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
import os

from bot2.config import MASTER_ADMIN_ID, _escape_md, bot, format_datetime, now_local
from bot2.database import col_admins, col_banned_users, col_bot1_settings
from bot2.services.core_services import AdminStates, Bot1SettingsStates, GuideStates, _PERM_LABELS, _ROLE_DESCRIPTIONS, _ROLE_PERMISSION_TEMPLATES, _admin_btn, _parse_admin_uid, _push_instant_user_menu_refresh, get_admin_menu, get_bot1_settings_menu, get_main_menu, has_permission, log_action

router = Router(name="bot2_admins")

@router.message(F.text == "➕ NEW ADMIN")
async def new_admin_handler(message: types.Message, state: FSMContext):
    """Add new admin"""
    log_action("➕ NEW ADMIN", message.from_user.id, "Starting new admin creation")
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "➕ **ADD NEW ADMIN**\n\n"
        "Please send the **User ID** of the new admin:\n\n"
        "💡 Tip: Ask the user to send /start to any bot to get their ID",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_for_new_admin_id)


@router.message(AdminStates.waiting_for_new_admin_id, ~F.text.startswith("/"))
async def process_new_admin_id(message: types.Message, state: FSMContext):
    """Process new admin user ID"""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "/cancel"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Validate user ID
    try:
        user_id = int(message.text.strip())
    except ValueError:
        await message.answer(
            "⚠️ Invalid User ID. Please send a valid numeric User ID.\n\n"
            "Example: `123456789`",
            parse_mode="Markdown"
        )
        return
    
    # Check if already admin
    existing = col_admins.find_one({"user_id": user_id})
    if existing:
        await message.answer(
            f"⚠️ User `{user_id}` is already an admin!\n\n"
            f"👔 Current Role: **{existing.get('role', 'Admin')}**\n"
            f"📅 Added: {format_datetime(existing.get('added_at'))}",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return

    # ─── Ban check: banned users cannot be added as admins ───
    ban_doc = col_banned_users.find_one({"user_id": user_id})
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        banned_by = ban_doc.get("banned_by", "Unknown")
        banned_at_raw = ban_doc.get("banned_at")
        scope = ban_doc.get("scope", "")
        is_auto = banned_by == "SYSTEM"
        banned_at_str = banned_at_raw.strftime('%b %d, %Y at %I:%M %p') if banned_at_raw else "Unknown"
        scope_label = " (Bot 2 auto-ban only)" if scope == "bot2" else ""
        await message.answer(
            f"🚫 **CANNOT ADD AS ADMIN — USER IS BANNED**\n\n"
            f"👤 User ID: `{user_id}`\n\n"
            f"⚠️ **Ban Status:**\n"
            f"  • Source: {'SYSTEM (Auto spam-detection)' if is_auto else f'Manually by Admin ({banned_by})'}{scope_label}\n"
            f"  • Type: {ban_type.capitalize()}\n"
            f"  • Banned At: {banned_at_str}\n\n"
            f"❌ Banned users **cannot** be added as admins.\n\n"
            f"💡 To add this user as admin:\n"
            f"  1️⃣ Go to **🔫 SHOOT → ✅ UNBAN USER** and unban them\n"
            f"  2️⃣ Then return here to add them as admin",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return

    
    # Prefer @username, then full_name so the admin list shows readable labels
    try:
        chat = await bot.get_chat(user_id)
        uname = getattr(chat, 'username', None)
        if uname:
            admin_name = f"@{uname}"
        elif getattr(chat, 'full_name', None):
            admin_name = chat.full_name
        else:
            admin_name = str(user_id)
    except Exception:
        admin_name = str(user_id)

    # Create admin record with default Admin role (LOCKED by default)
    admin_doc = {
        "user_id": user_id,
        "name": admin_name,
        "role": "Admin",
        "permissions": ["broadcast", "support"],  # Safe defaults - use PERMISSIONS menu to add more
        "added_by": message.from_user.id,
        "added_at": now_local(),
        "status": "active",
        "locked": True  # LOCKED by default - must be unlocked to activate
    }
    
    try:
        col_admins.insert_one(admin_doc)
        log_action("➕ ADMIN ADDED", message.from_user.id, 
                  f"New Admin: {user_id}")
        
        await message.answer(
            f"✅ ADMIN ADDED SUCCESSFULLY!\n\n"
            f"👤 Name: {admin_name}\n"
            f"🆔 User ID: `{user_id}`\n"
            f"👔 Role: Admin\n"
            f"🔐 Default Permissions: Broadcast, Support\n"
            f"🔒 Status: LOCKED (Inactive)\n"
            f"📅 Added: {now_local().strftime('%b %d, %Y %I:%M %p')}\n\n"
            f"⚠️ This admin is LOCKED and cannot access Bot 2 yet!\n"
            f"💡 Use 🔒 LOCK/UNLOCK USER to activate them\n"
            f"💡 Use 🔐 PERMISSIONS to add more permissions\n"
            f"💡 Use 👔 MANAGE ROLES to change role",
            reply_markup=get_admin_menu()
        )
        await state.clear()
        
    except Exception as e:
        await message.answer(
            f"❌ **ERROR ADDING ADMIN**\n\n"
            f"Error: {str(e)}",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()


@router.message(F.text == "➖ REMOVE ADMIN")
async def remove_admin_handler(message: types.Message, state: FSMContext):
    """Remove an admin"""
    log_action("➖ REMOVE ADMIN", message.from_user.id, "Starting admin removal")
    
    # List current admins excluding MASTER_ADMIN_ID and anyone with "Owner" role
    admins = list(col_admins.find({
        "user_id": {"$ne": MASTER_ADMIN_ID},
        "role": {"$ne": "Owner"}
    }))
    if not admins:
        await message.answer(
            "⚠️ No other admins found in the system.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Store page in state (default to page 0)
    page = 0
    await state.update_data(admin_remove_page=page)
    
    # Pagination: 10 admins per page
    ITEMS_PER_PAGE = 10
    total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    start_idx = page * ITEMS_PER_PAGE
    end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
    page_admins = admins[start_idx:end_idx]
    
    # Create buttons for current page
    admin_buttons = []
    for admin in page_admins:
        admin_buttons.append([KeyboardButton(text=_admin_btn(admin))])

    # Add navigation buttons if needed
    nav_buttons = []
    if page > 0:
        nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
    if page < total_pages - 1:
        nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))

    if nav_buttons:
        admin_buttons.append(nav_buttons)

    # Add back button
    admin_buttons.append([KeyboardButton(text="🔙 BACK")])

    select_kb = ReplyKeyboardMarkup(
        keyboard=admin_buttons,
        resize_keyboard=True
    )

    await message.answer(
        f"➖ **REMOVE ADMIN**\n\n"
        f"📋 **Select admin to remove:**\n"
        f"Showing {start_idx + 1}-{end_idx} of {len(admins)} admins"
        f"{f' (Page {page + 1}/{total_pages})' if total_pages > 1 else ''}",
        reply_markup=select_kb,
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_for_remove_admin_id)


@router.message(AdminStates.waiting_for_remove_admin_id, ~F.text.startswith("/"))
async def process_remove_admin_id(message: types.Message, state: FSMContext):
    """Process admin removal ID"""
    # Handle special buttons
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Handle pagination
    if message.text in ["⬅️ PREV ADMINS", "➡️ NEXT ADMINS"]:
        data = await state.get_data()
        current_page = data.get("admin_remove_page", 0)
        
        if message.text == "⬅️ PREV ADMINS":
            new_page = max(0, current_page - 1)
        else:  # NEXT
            new_page = current_page + 1
        
        await state.update_data(admin_remove_page=new_page)
        
        # Reload admin list with new page, excluding Owner / MASTER_ADMIN_ID
        admins = list(col_admins.find({
            "user_id": {"$ne": MASTER_ADMIN_ID},
            "role": {"$ne": "Owner"}
        }))
        ITEMS_PER_PAGE = 10
        total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        
        # Cap new_page just in case
        new_page = min(new_page, max(0, total_pages - 1))
        
        start_idx = new_page * ITEMS_PER_PAGE
        end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
        page_admins = admins[start_idx:end_idx]
        
        # Create buttons
        admin_buttons = []
        for admin in page_admins:
            admin_buttons.append([KeyboardButton(text=_admin_btn(admin))])

        # Navigation
        nav_buttons = []
        if new_page > 0:
            nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
        if new_page < total_pages - 1:
            nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))

        if nav_buttons:
            admin_buttons.append(nav_buttons)
        admin_buttons.append([KeyboardButton(text="🔙 BACK")])

        select_kb = ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)

        await message.answer(
            f"➖ **REMOVE ADMIN**\n\n"
            f"📋 **Select admin to remove:**\n"
            f"Showing {start_idx + 1}-{end_idx} of {len(admins)} admins"
            f"{f' (Page {new_page + 1}/{total_pages})' if total_pages > 1 else ''}",
            reply_markup=select_kb,
            parse_mode="Markdown"
        )
        return
    
    # Parse user ID from button text
    try:
        user_id = _parse_admin_uid(message.text)
    except (ValueError, IndexError):
        await message.answer(
            "⚠️ Invalid selection. Please select an admin from the buttons.",
            parse_mode="Markdown"
        )
        return
    # Non-master admins may never modify themselves or the master admin
    # (an 'admins' permission holder could otherwise grant itself 'all').
    if message.from_user.id != MASTER_ADMIN_ID and user_id in (message.from_user.id, MASTER_ADMIN_ID):
        await message.answer("⛔ Only the master admin can change this admin.")
        return
    
    # Check if admin exists
    admin_doc = col_admins.find_one({"user_id": user_id})
    if not admin_doc:
        await message.answer(
            f"⚠️ User `{user_id}` is not an admin.",
            parse_mode="Markdown"
        )
        return
    
    # Prevent removing master admin
    if user_id == MASTER_ADMIN_ID:
        await message.answer(
            "🚫 **CANNOT REMOVE MASTER ADMIN**\n\n"
            "The master admin cannot be removed from the system.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return
    
    # Store for confirmation
    await state.update_data(remove_admin_id=user_id)
    
    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ YES, REMOVE"), KeyboardButton(text="❌ NO, CANCEL")]
        ],
        resize_keyboard=True
    )
    
    await message.answer(
        f"⚠️ **CONFIRM REMOVAL**\n\n"
        f"👤 User ID: `{user_id}`\n"
        f"👔 Role: **{admin_doc.get('role', 'Admin')}**\n"
        f"📅 Added: {format_datetime(admin_doc.get('added_at'))}\n\n"
        "Are you sure you want to remove this admin?",
        reply_markup=confirm_kb,
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_for_remove_confirm)


@router.message(AdminStates.waiting_for_remove_confirm, ~F.text.startswith("/"))
async def process_remove_confirm(message: types.Message, state: FSMContext):
    """Process admin removal confirmation"""
    if message.text not in ["✅ YES, REMOVE", "❌ NO, CANCEL"]:
        await message.answer("⚠️ Please select YES or NO from the buttons.")
        return
    
    if message.text == "❌ NO, CANCEL":
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        return
    
    data = await state.get_data()
    user_id = data.get("remove_admin_id")
    
    try:
        result = col_admins.delete_one({"user_id": user_id})
        
        if result.deleted_count > 0:
            log_action("➖ ADMIN REMOVED", message.from_user.id, f"Removed admin: {user_id}")
            
            await message.answer(
                f"✅ **ADMIN REMOVED**\n\n"
                f"👤 User ID: `{user_id}`\n"
                f"📅 Removed: {now_local().strftime('%b %d, %Y %I:%M %p')}",
                reply_markup=get_admin_menu(),
                parse_mode="Markdown"
            )
        else:
            await message.answer(
                "⚠️ Admin not found or already removed.",
                reply_markup=get_admin_menu(),
                parse_mode="Markdown"
            )
        
        await state.clear()
        
    except Exception as e:
        await message.answer(
            f"❌ **ERROR REMOVING ADMIN**\n\n"
            f"Error: {str(e)}",
            parse_mode="Markdown"
        )


@router.message(F.text == "🔐 PERMISSIONS")
async def permissions_handler(message: types.Message, state: FSMContext):
    """Manage admin permissions - show admin list"""
    log_action("🔐 PERMISSIONS", message.from_user.id, "Managing admin permissions")
    
    # Get all admins excluding Master Admin
    admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}))
    if not admins:
        await message.answer(
            "⚠️ No other admins found.",
            reply_markup=get_admin_menu()
        )
        return
    
    # Pagination: 5 admins per page
    page = 0
    await state.update_data(permission_page=page)
    
    ITEMS_PER_PAGE = 5
    total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    start_idx = page * ITEMS_PER_PAGE
    end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
    page_admins = admins[start_idx:end_idx]
    
    # Create buttons for current page
    admin_buttons = []
    for admin in page_admins:
        admin_buttons.append([KeyboardButton(text=_admin_btn(admin))])

    # Add navigation buttons if needed
    nav_buttons = []
    if page > 0:
        nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
    if page < total_pages - 1:
        nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))

    if nav_buttons:
        admin_buttons.append(nav_buttons)

    # Add back button
    admin_buttons.append([KeyboardButton(text="🔙 BACK")])

    select_kb = ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)

    await message.answer(
        f"🔐 MANAGE PERMISSIONS\n\n"
        f"Select admin to manage:\n"
        f"Showing {start_idx + 1}-{end_idx} of {len(admins)} admins"
        f"{f' (Page {page + 1}/{total_pages})' if total_pages > 1 else ''}",
        reply_markup=select_kb
    )
    await state.set_state(AdminStates.waiting_for_permission_admin_id)


@router.message(AdminStates.waiting_for_permission_admin_id, ~F.text.startswith("/"))
async def process_permission_admin_id(message: types.Message, state: FSMContext):
    """Process permission admin ID"""
    # Handle special buttons
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu()
        )
        return
    
    # Handle pagination
    if message.text in ["⬅️ PREV ADMINS", "➡️ NEXT ADMINS"]:
        data = await state.get_data()
        current_page = data.get("permission_page", 0)
        
        if message.text == "⬅️ PREV ADMINS":
            new_page = max(0, current_page - 1)
        else:  # NEXT
            new_page = current_page + 1
        
        await state.update_data(permission_page=new_page)
        
        # Reload admin list with new page
        admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}))
        ITEMS_PER_PAGE = 5
        total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        
        # Cap new_page just in case
        new_page = min(new_page, max(0, total_pages - 1))
        
        start_idx = new_page * ITEMS_PER_PAGE
        end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
        page_admins = admins[start_idx:end_idx]
        
        # Create buttons
        admin_buttons = []
        for admin in page_admins:
            admin_buttons.append([KeyboardButton(text=_admin_btn(admin))])

        # Navigation
        nav_buttons = []
        if new_page > 0:
            nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
        if new_page < total_pages - 1:
            nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))

        if nav_buttons:
            admin_buttons.append(nav_buttons)
        admin_buttons.append([KeyboardButton(text="🔙 BACK")])

        select_kb = ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)

        await message.answer(
            f"🔐 MANAGE PERMISSIONS\n\n"
            f"Select admin to manage:\n"
            f"Showing {start_idx + 1}-{end_idx} of {len(admins)} admins"
            f"{f' (Page {new_page + 1}/{total_pages})' if total_pages > 1 else ''}",
            reply_markup=select_kb
        )
        return
    
    # Parse user ID from button text
    try:
        user_id = _parse_admin_uid(message.text)
    except (ValueError, IndexError):
        await message.answer("⚠️ Invalid User ID.")
        return
    # Non-master admins may never modify themselves or the master admin
    # (an 'admins' permission holder could otherwise grant itself 'all').
    if message.from_user.id != MASTER_ADMIN_ID and user_id in (message.from_user.id, MASTER_ADMIN_ID):
        await message.answer("⛔ Only the master admin can change this admin.")
        return

    admin_doc = col_admins.find_one({"user_id": user_id})
    if not admin_doc:
        await message.answer(f"⚠️ User {user_id} is not an admin.")
        return

    await state.update_data(
        permission_admin_id=user_id,
        permission_admin_name=admin_doc.get('name', str(user_id))
    )
    
    # Get current permissions
    current_perms = admin_doc.get('permissions', [])
    
    # Store initial permissions in state
    await state.update_data(current_permissions=current_perms.copy())
    
    # Define all available permissions (10 Bot 2 features)
    all_permissions = {
        'broadcast': '📢 BROADCAST',
        'find': '🔍 FIND',
        'traffic': '📊 TRAFFIC',
        'diagnosis': '🩺 DIAGNOSIS',
        'shoot': '📸 SHOOT',
        'support': '💬 SUPPORT',
        'backup': '💾 BACKUP',
        'terminal': '🖥️ TERMINAL',
        'admins': '👥 ADMINS',
        'bot1': '🤖 BOT 1 SETTINGS'
    }
    
    # Create toggle buttons for each permission
    perm_buttons = []
    for perm_key, perm_label in all_permissions.items():
        # Check if this permission is currently enabled
        if 'all' in current_perms or perm_key in current_perms:
            button_text = f"✅ {perm_label}"
        else:
            button_text = f"❌ {perm_label}"
        perm_buttons.append([KeyboardButton(text=button_text)])
    
    # Add quick action buttons
    perm_buttons.append([
        KeyboardButton(text="✅ GRANT ALL"),
        KeyboardButton(text="❌ REVOKE ALL")
    ])
    
    # Add Save and Cancel buttons
    perm_buttons.append([KeyboardButton(text="💾 SAVE CHANGES")])
    perm_buttons.append([KeyboardButton(text="🔙 BACK")])
    
    perm_kb = ReplyKeyboardMarkup(keyboard=perm_buttons, resize_keyboard=True)
    
    await message.answer(
        f"🔐 MANAGE PERMISSIONS\n\n"
        f"👤 Admin: {admin_doc.get('name', str(user_id))} (`{user_id}`)\n"
        f"👔 Role: {admin_doc.get('role', 'Admin')}\n\n"
        f"Toggle permissions below:\n"
        f"✅ = Enabled | ❌ = Disabled\n\n"
        f"Click permissions to toggle, then SAVE CHANGES",
        reply_markup=perm_kb
    )
    await state.set_state(AdminStates.toggling_permissions)


@router.message(AdminStates.toggling_permissions, ~F.text.startswith("/"))
async def process_permission_toggle(message: types.Message, state: FSMContext):
    """Process permission toggle actions"""
    # Handle cancel/back
    if message.text in ["❌ CANCEL", "🔙 BACK"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu()
        )
        return
    
    # Get current data
    data = await state.get_data()
    user_id = data.get("permission_admin_id")
    admin_name = data.get("permission_admin_name", str(user_id))
    current_perms = data.get("current_permissions", [])
    
    # Permission mapping
    perm_map = {
        '📢 BROADCAST': 'broadcast',
        '🔍 FIND': 'find',
        '📊 TRAFFIC': 'traffic',
        '🩺 DIAGNOSIS': 'diagnosis',
        '📸 SHOOT': 'shoot',
        '💬 SUPPORT': 'support',
        '💾 BACKUP': 'backup',
        '🖥️ TERMINAL': 'terminal',
        '👥 ADMINS': 'admins',
        '🤖 BOT 1 SETTINGS': 'bot1'
    }
    
    # Handle SAVE CHANGES — permissions can always be saved, even while locked.
    # Locked admins won't have these active until unlocked.
    if message.text == "💾 SAVE CHANGES":
        admin_doc = col_admins.find_one({"user_id": user_id})
        is_locked = admin_doc.get("locked", False) if admin_doc else False
        try:
            col_admins.update_one(
                {"user_id": user_id},
                {"$set": {"permissions": current_perms, "updated_at": now_local()}}
            )
            log_action("🔐 PERMISSIONS UPDATED", message.from_user.id,
                      f"Updated permissions for {user_id} (locked={is_locked})")
            _perm_labels = {
                'broadcast': '📢 Broadcast', 'find': '🔍 Find',
                'traffic': '📊 Traffic', 'diagnosis': '🩺 Diagnosis',
                'shoot': '📸 Shoot', 'support': '💬 Support',
                'backup': '💾 Backup', 'terminal': '🖥️ Terminal',
                'admins': '👥 Admins', 'bot1': '🤖 Bot 1 Settings'
            }
            perm_display = ", ".join(_perm_labels.get(p, p) for p in current_perms) if current_perms else "None"
            _lock_note = (
                "\n\n⚠️ **Admin is currently LOCKED.**\n"
                "These permissions are saved and **will activate automatically once unlocked**."
            ) if is_locked else ""
            await message.answer(
                f"✅ **PERMISSIONS SAVED**\n\n"
                f"👤 Admin: {admin_name} (`{user_id}`)\n"
                f"🔐 Permissions set: {perm_display}{_lock_note}",
                reply_markup=get_admin_menu(),
                parse_mode="Markdown"
            )

            # Instant button/feature refresh for active admins
            if not is_locked:
                await _push_instant_user_menu_refresh(user_id, context="permissions updated")

            await state.clear()
        except Exception as e:
            await message.answer(
                f"❌ Error saving permissions: {str(e)}",
                reply_markup=get_admin_menu()
            )
            await state.clear()
        return

    # Handle GRANT ALL
    if message.text == "✅ GRANT ALL":
        current_perms = list(perm_map.values())
        await state.update_data(current_permissions=current_perms)

    # Handle REVOKE ALL
    elif message.text == "❌ REVOKE ALL":
        current_perms = []
        await state.update_data(current_permissions=current_perms)

    # Handle individual permission toggle
    else:
        button_text = message.text.replace("✅ ", "").replace("❌ ", "")
        if button_text in perm_map:
            perm_key = perm_map[button_text]
            if perm_key in current_perms:
                current_perms.remove(perm_key)
            else:
                current_perms.append(perm_key)
            if 'all' in current_perms:
                current_perms.remove('all')
            await state.update_data(current_permissions=current_perms)

    # Rebuild permission UI with updated state
    all_permissions = {
        'broadcast': '📢 BROADCAST',
        'find': '🔍 FIND',
        'traffic': '📊 TRAFFIC',
        'diagnosis': '🩺 DIAGNOSIS',
        'shoot': '📸 SHOOT',
        'support': '💬 SUPPORT',
        'backup': '💾 BACKUP',
        'terminal': '🖥️ TERMINAL',
        'admins': '👥 ADMINS',
        'bot1': '🤖 BOT 1 SETTINGS'
    }
    
    perm_buttons = []
    for perm_key, perm_label in all_permissions.items():
        if perm_key in current_perms:
            button_text = f"✅ {perm_label}"
        else:
            button_text = f"❌ {perm_label}"
        perm_buttons.append([KeyboardButton(text=button_text)])
    
    perm_buttons.append([
        KeyboardButton(text="✅ GRANT ALL"),
        KeyboardButton(text="❌ REVOKE ALL")
    ])
    perm_buttons.append([KeyboardButton(text="💾 SAVE CHANGES")])
    perm_buttons.append([KeyboardButton(text="🔙 BACK")])
    
    perm_kb = ReplyKeyboardMarkup(keyboard=perm_buttons, resize_keyboard=True)
    
    await message.answer(
        f"🔐 MANAGE PERMISSIONS\n\n"
        f"👤 Admin: {admin_name} (`{user_id}`)\n\n"
        f"Toggle permissions below:\n"
        f"✅ = Enabled | ❌ = Disabled\n\n"
        f"Click permissions to toggle, then SAVE CHANGES\n\n"
        f"Current: {', '.join(current_perms) if current_perms else 'None'}",
        reply_markup=perm_kb
    )


@router.message(F.text == "👔 MANAGE ROLES")
async def manage_roles_handler(message: types.Message, state: FSMContext):
    """Change admin roles - with pagination"""
    log_action("👔 MANAGE ROLES", message.from_user.id, "Managing admin roles")
    
    # Exclude Master Admin and Owners from the list
    admins = list(col_admins.find({
        "user_id": {"$ne": MASTER_ADMIN_ID},
        "role": {"$ne": "Owner"}
    }))
    if not admins:
        await message.answer(
            "⚠️ No other admins found.",
            reply_markup=get_admin_menu()
        )
        return
    
    # Pagination: 10 admins per page
    page = 0
    await state.update_data(role_page=page, admins_list=admins)
    
    ITEMS_PER_PAGE = 10
    total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    start_idx = page * ITEMS_PER_PAGE
    end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
    page_admins = admins[start_idx:end_idx]
    
    # Create admin buttons — show lock status + current role
    admin_buttons = []
    for admin in page_admins:
        uid  = admin['user_id']
        name = admin.get('name', str(uid))
        role = admin.get('role', 'Admin')
        is_locked = admin.get('locked', False)
        lock_icon = "🔒" if is_locked else "🔓"
        role_icon = _ROLE_DESCRIPTIONS.get(role, ("", ""))[0]
        if name != str(uid):
            label = f"{lock_icon} {name} ({uid}) — {role_icon}{role}"
        else:
            label = f"{lock_icon} ({uid}) — {role_icon}{role}"
        admin_buttons.append([KeyboardButton(text=label)])
    
    # Navigation buttons
    nav_buttons = []
    if page > 0:
        nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
    if page < total_pages - 1:
        nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))
    
    if nav_buttons:
        admin_buttons.append(nav_buttons)
    admin_buttons.append([KeyboardButton(text="🔙 BACK")])
    
    select_kb = ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)
    
    await message.answer(
        f"👔 MANAGE ROLES\n\n"
        f"🔒 = LOCKED (Inactive)  🔓 = UNLOCKED (Active)\n\n"
        f"Select admin to change role:\n"
        f"Showing {start_idx + 1}-{end_idx} of {len(admins)} admins"
        f"{f' (Page {page + 1}/{total_pages})' if total_pages > 1 else ''}",
        reply_markup=select_kb
    )
    await state.set_state(AdminStates.waiting_for_role_admin_id)


@router.message(AdminStates.waiting_for_role_admin_id, ~F.text.startswith("/"))
async def process_role_admin_id(message: types.Message, state: FSMContext):
    """Process role change admin ID - with pagination and role selection.
    Also handles BANNED LIST pagination (⬅️ PREV PAGE / NEXT PAGE ➡️)."""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu()
        )
        return
    
    data = await state.get_data()

    # ── Banned list pagination (uses different nav buttons to avoid conflict) ──
    if message.text in ["⬅️ PREV PAGE", "NEXT PAGE ➡️"]:
        current_page = data.get("banned_list_page", 0)
        new_page = max(0, current_page - 1) if message.text == "⬅️ PREV PAGE" else current_page + 1
        await state.update_data(banned_list_page=new_page)
        
        all_admins = list(col_admins.find({}))
        banned_admins = []
        for admin in all_admins:
            if col_banned_users.find_one({"user_id": admin['user_id']}):
                ban_doc = col_banned_users.find_one({"user_id": admin['user_id']})
                admin['ban_info'] = ban_doc
                banned_admins.append(admin)
        
        per_page = 10
        total_pages = (len(banned_admins) + per_page - 1) // per_page
        start_idx = new_page * per_page
        end_idx = min(start_idx + per_page, len(banned_admins))
        page_admins = banned_admins[start_idx:end_idx]
        
        msg = "📋 BANNED ADMINS LIST\n\n"
        msg += f"Total Banned: {len(banned_admins)}\n"
        msg += f"Showing {start_idx + 1}-{end_idx}\n"
        msg += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        for admin in page_admins:
            uid = admin['user_id']
            name = admin.get('name', str(uid))
            role = admin.get('role', 'Admin')
            ban_info = admin.get('ban_info', {})
            
            if name != str(uid):
                msg += f"👤 **{_escape_md(name)}** (`{uid}`)\n"
            else:
                msg += f"👤 **{uid}**\n"
                
            msg += f"👔 Role: {role}\n"
            msg += f"📅 Banned: {format_datetime(ban_info.get('banned_at'))}\n"
            msg += f"👨‍💼 By: {ban_info.get('banned_by', 'Unknown')}\n"
            msg += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        
        nav_buttons = []
        if total_pages > 1:
            if new_page > 0:
                nav_buttons.append(KeyboardButton(text="⬅️ PREV PAGE"))
            if new_page < total_pages - 1:
                nav_buttons.append(KeyboardButton(text="NEXT PAGE ➡️"))
        list_kb_buttons = [nav_buttons] if nav_buttons else []
        list_kb_buttons.append([KeyboardButton(text="🔙 BACK")])
        await message.answer(msg, reply_markup=ReplyKeyboardMarkup(keyboard=list_kb_buttons, resize_keyboard=True))
        return

    # ── Role selection pagination (uses ⬅️ PREV ADMINS / ➡️ NEXT ADMINS) ──
    admins_list = data.get('admins_list', [])
    
    if message.text in ["⬅️ PREV ADMINS", "➡️ NEXT ADMINS"]:
        current_page = data.get("role_page", 0)
        new_page = max(0, current_page - 1) if message.text == "⬅️ PREV ADMINS" else current_page + 1
        await state.update_data(role_page=new_page)
        
        ITEMS_PER_PAGE = 10
        total_pages = max(1, (len(admins_list) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        
        # Cap new_page just in case
        new_page = min(new_page, max(0, total_pages - 1))
        
        start_idx = new_page * ITEMS_PER_PAGE
        end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins_list))
        page_admins = admins_list[start_idx:end_idx]
        
        admin_buttons = []
        for admin in page_admins:
            uid  = admin['user_id']
            name = admin.get('name', str(uid))
            role = admin.get('role', 'Admin')
            is_locked = admin.get('locked', False)
            lock_icon = "🔒" if is_locked else "🔓"
            role_icon = _ROLE_DESCRIPTIONS.get(role, ("", ""))[0]
            if name != str(uid):
                lbl = f"{lock_icon} {name} ({uid}) — {role_icon}{role}"
            else:
                lbl = f"{lock_icon} ({uid}) — {role_icon}{role}"
            admin_buttons.append([KeyboardButton(text=lbl)])
        
        nav_buttons = []
        if new_page > 0:
            nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
        if new_page < total_pages - 1:
            nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))
        if nav_buttons:
            admin_buttons.append(nav_buttons)
        admin_buttons.append([KeyboardButton(text="🔙 BACK")])
        
        await message.answer(
            f"👔 MANAGE ROLES\n\n"
            f"🔒 = LOCKED  🔓 = UNLOCKED\n\n"
            f"Select admin to change role:\n"
            f"Showing {start_idx + 1}-{end_idx} of {len(admins_list)} admins"
            f"{f' (Page {new_page + 1}/{total_pages})' if total_pages > 1 else ''}",
            reply_markup=ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)
        )
        return
    
    # ── Parse user ID from button text ──
    try:
        user_id = _parse_admin_uid(message.text)
    except (ValueError, IndexError):
        await message.answer("⚠️ Invalid selection.")
        return
    # Non-master admins may never modify themselves or the master admin
    # (an 'admins' permission holder could otherwise grant itself 'all').
    if message.from_user.id != MASTER_ADMIN_ID and user_id in (message.from_user.id, MASTER_ADMIN_ID):
        await message.answer("⛔ Only the master admin can change this admin.")
        return

    admin_doc = col_admins.find_one({"user_id": user_id})
    if not admin_doc:
        await message.answer(f"⚠️ User {user_id} is not an admin.")
        return

    await state.update_data(role_admin_id=user_id)

    # Build profile snapshot for the master admin to review
    current_role = admin_doc.get('role', 'Admin')
    current_perms = admin_doc.get('permissions', [])
    is_locked = admin_doc.get('locked', False)
    role_icon, role_desc = _ROLE_DESCRIPTIONS.get(current_role, ("", ""))
    lock_badge = "🔒 LOCKED — changes save as PENDING" if is_locked else "🔓 UNLOCKED — changes activate immediately"
    perms_display = ", ".join(_PERM_LABELS.get(p, p) for p in current_perms) if current_perms else "None"

    type_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔵 AUTO ROLES")],
            [KeyboardButton(text="⚙️ CUSTOM ROLE")],
            [KeyboardButton(text="🔙 BACK")]
        ],
        resize_keyboard=True
    )

    await message.answer(
        f"👔 **CHANGE ROLE**\n\n"
        f"👤 Admin: {admin_doc.get('name', str(user_id))} (`{user_id}`)\n"
        f"📋 Current Role: {role_icon} **{current_role}** — _{role_desc}_\n"
        f"🔑 Permissions: {perms_display}\n"
        f"Status: {lock_badge}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**🔵 AUTO ROLES** — Select a role template.\n"
        f"Permissions are automatically assigned based on the role.\n\n"
        f"**⚙️ CUSTOM ROLE** — Select a role label only.\n"
        f"Permissions remain unchanged (edit manually via 🔐 PERMISSIONS).",
        reply_markup=type_kb,
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_for_role_type)


@router.message(AdminStates.waiting_for_role_type, ~F.text.startswith("/"))
async def process_role_type(message: types.Message, state: FSMContext):
    """Handle AUTO ROLES vs CUSTOM ROLE choice, then show role buttons."""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_admin_menu())
        return

    if message.text not in ["🔵 AUTO ROLES", "⚙️ CUSTOM ROLE"]:
        await message.answer("⚠️ Please select 🔵 AUTO ROLES or ⚙️ CUSTOM ROLE.")
        return

    is_auto = message.text == "🔵 AUTO ROLES"
    await state.update_data(role_type="auto" if is_auto else "custom")

    role_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="👑 OWNER")],
            [KeyboardButton(text="🔴 MANAGER"), KeyboardButton(text="🟡 ADMIN")],
            [KeyboardButton(text="🟢 MODERATOR"), KeyboardButton(text="🔵 SUPPORT")],
            [KeyboardButton(text="🔙 BACK")]
        ],
        resize_keyboard=True
    )

    if is_auto:
        info = (
            "👔 **AUTO ROLE ASSIGNMENT**\n\n"
            "Select a role — permissions will be auto-applied:\n\n"
            "👑 **OWNER** — All 10 permissions\n"
            "🔴 **MANAGER** — All 10 permissions\n"
            "🟡 **ADMIN** — Broadcast · Find · Traffic · Support · Backup\n"
            "🟢 **MODERATOR** — Support · Find · Traffic\n"
            "🔵 **SUPPORT** — Support only\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚡ Role + permissions applied automatically on selection."
        )
    else:
        info = (
            "⚙️ **CUSTOM ROLE ASSIGNMENT**\n\n"
            "Select a role label — permissions will **NOT** change.\n"
            "Manage permissions manually via 🔐 PERMISSIONS.\n\n"
            "👑 **OWNER**  🔴 **MANAGER**\n"
            "🟡 **ADMIN**  🟢 **MODERATOR**\n"
            "🔵 **SUPPORT**"
        )

    await message.answer(info, reply_markup=role_kb, parse_mode="Markdown")
    await state.set_state(AdminStates.selecting_role)


@router.message(AdminStates.selecting_role, ~F.text.startswith("/"))
async def process_role_selection(message: types.Message, state: FSMContext):
    """Process role selection OR ban/unban admin selection (shared state)"""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu()
        )
        return

    data = await state.get_data()
    ban_action = data.get("ban_action")  # Set only when coming from BAN CONFIG flow

    # ── BAN/UNBAN FLOW ──
    if ban_action:
        admins_list = data.get("admins_list", [])

        # Handle pagination
        if message.text in ["⬅️ PREV", "NEXT ➡️"]:
            current_page = data.get("ban_page", 0)
            new_page = max(0, current_page - 1) if message.text == "⬅️ PREV" else current_page + 1
            await state.update_data(ban_page=new_page)

            per_page = 10
            total_pages = (len(admins_list) + per_page - 1) // per_page
            start_idx = new_page * per_page
            end_idx = min(start_idx + per_page, len(admins_list))
            page_admins = admins_list[start_idx:end_idx]

            admin_buttons = []
            for admin in page_admins:
                admin_buttons.append([KeyboardButton(text=_admin_btn(admin))])

            nav_buttons = []
            if total_pages > 1:
                if new_page > 0:
                    nav_buttons.append(KeyboardButton(text="⬅️ PREV"))
                if new_page < total_pages - 1:
                    nav_buttons.append(KeyboardButton(text="NEXT ➡️"))
            if nav_buttons:
                admin_buttons.append(nav_buttons)
            admin_buttons.append([KeyboardButton(text="🔙 BACK")])

            action_text = "BAN" if ban_action == "ban" else "UNBAN"
            target_label = "admin" if ban_action == "ban" else "user"
            status_text = "unbanned admins" if ban_action == "ban" else "banned users"
            await message.answer(
                f"{'🚫' if ban_action == 'ban' else '✅'} {action_text} {target_label.upper()}\n\n"
                f"Select {target_label} to {action_text}:\n"
                f"Showing {start_idx + 1}-{end_idx} of {len(admins_list)} {status_text}"
                f"{f' (Page {new_page + 1}/{total_pages})' if total_pages > 1 else ''}",
                reply_markup=ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)
            )
            return

        # Parse user ID from button text
        try:
            user_id = _parse_admin_uid(message.text)
        except (ValueError, IndexError):
            await message.answer("⚠️ Invalid selection.")
            return
        # Non-master admins may never modify themselves or the master admin
        # (an 'admins' permission holder could otherwise grant itself 'all').
        if message.from_user.id != MASTER_ADMIN_ID and user_id in (message.from_user.id, MASTER_ADMIN_ID):
            await message.answer("⛔ Only the master admin can change this admin.")
            return

        if ban_action == "ban":
            admin_doc = col_admins.find_one({"user_id": user_id})
            if not admin_doc:
                await message.answer(f"⚠️ User {user_id} is not an admin.")
                return

            # ── BLOCK: must remove admin first ──
            is_still_admin = col_admins.find_one({"user_id": user_id}) is not None
            if is_still_admin and user_id != MASTER_ADMIN_ID:
                await message.answer(
                    f"🚫 **CANNOT BAN AN ACTIVE ADMIN**\n\n"
                    f"👤 User ID: `{user_id}`\n"
                    f"👔 Role: **{admin_doc.get('role', 'Admin')}**\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"**Protocol requires:**\n"
                    f"1️⃣ First use **➖ REMOVE ADMIN** to strip their admin status\n"
                    f"2️⃣ Then use **🚫 BAN ADMIN** to ban them\n\n"
                    f"This prevents partial-access vulnerabilities.\n\n"
                    f"_Remove admin role first, then proceed with ban._",
                    reply_markup=get_admin_menu(),
                    parse_mode="Markdown"
                )
                await state.clear()
                return

            ban_doc = {
                "user_id": user_id,
                "banned_by": message.from_user.id,
                "banned_at": now_local(),
                "reason": "Banned by master admin",
                "status": "banned",
                "scope": "bot2"  # Only blocks Bot 2 admin access, NOT Bot 1
            }
            try:
                col_banned_users.update_one(
                    {"user_id": user_id, "scope": "bot2"},
                    {"$setOnInsert": ban_doc},
                    upsert=True
                )
                log_action("🚫 ADMIN BANNED (BOT2)", message.from_user.id, f"Banned admin from Bot 2: {user_id}")
                await message.answer(
                    f"🚫 **ADMIN BANNED FROM BOT 2**\n\n"
                    f"👤 User ID: `{user_id}`\n"
                    f"📅 Banned: {now_local().strftime('%B %d, %Y — %I:%M %p')}\n\n"
                    f"This user can no longer access Bot 2 admin panel.\n"
                    f"Their Bot 1 access is **NOT affected**.",
                    reply_markup=get_admin_menu(),
                    parse_mode="Markdown"
                )
            except Exception as e:
                await message.answer(f"❌ Error banning: {str(e)}", reply_markup=get_admin_menu())

        elif ban_action == "unban":
            try:
                result = col_banned_users.delete_many({"user_id": user_id, "scope": "bot2"})
                if result.deleted_count == 0:
                    await message.answer(
                        f"⚠️ User `{user_id}` is not currently banned in Bot 2.",
                        reply_markup=get_admin_menu(),
                        parse_mode="Markdown"
                    )
                else:
                    extra = f"\n🧹 Removed duplicate ban records: {result.deleted_count - 1}" if result.deleted_count > 1 else ""
                    log_action("✅ USER UNBANNED (BOT2)", message.from_user.id, f"Unbanned user from Bot 2: {user_id}")
                    await message.answer(
                        f"✅ **USER UNBANNED (BOT 2)**\n\n"
                        f"👤 User ID: `{user_id}`\n"
                        f"📅 Unbanned: {now_local().strftime('%B %d, %Y — %I:%M %p')}"
                        f"{extra}\n\n"
                        f"This user can now access Bot 2 admin panel again.",
                        reply_markup=get_admin_menu(),
                        parse_mode="Markdown"
                    )
            except Exception as e:
                await message.answer(f"❌ Error unbanning: {str(e)}", reply_markup=get_admin_menu())
        await state.clear()
        return

    # ── ROLE CHANGE FLOW ──
    role_map = {
        "👑 OWNER":    "Owner",
        "🔴 MANAGER":  "Manager",
        "🟡 ADMIN":    "Admin",
        "🟢 MODERATOR": "Moderator",
        "🔵 SUPPORT":  "Support",
    }

    if message.text not in role_map:
        await message.answer("⚠️ Please select a valid role from the buttons.")
        return

    new_role = role_map[message.text]
    user_id = data.get("role_admin_id")

    if not user_id:
        await message.answer("⚠️ Session expired. Please try again.")
        await state.clear()
        return

    # ── OWNER TRANSFER: requires triple confirmation + password ──
    if new_role == "Owner":
        await state.update_data(owner_transfer_target=user_id)
        cancel_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "👑 **OWNERSHIP TRANSFER — STEP 1 OF 3**\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "⚠️ **CRITICAL ACTION: PERMANENT**\n\n"
            "Transferring ownership is **irreversible**.\n"
            "The target user will receive full Owner-level authority.\n\n"
            "To proceed, type exactly:\n"
            "`CONFIRM`",
            reply_markup=cancel_kb,
            parse_mode="Markdown"
        )
        await state.set_state(AdminStates.owner_transfer_first_confirm)
        return

    # ── REGULAR ROLE UPDATE ──
    admin_doc = col_admins.find_one({"user_id": user_id})
    if not admin_doc:
        await message.answer("⚠️ Admin not found. Session expired.", reply_markup=get_admin_menu())
        await state.clear()
        return

    is_locked  = admin_doc.get('locked', False)
    admin_name = admin_doc.get('name', str(user_id))
    role_type  = data.get("role_type", "custom")  # "auto" or "custom"

    # Build the DB update dict
    update_dict = {"role": new_role, "updated_at": now_local()}
    if role_type == "auto":
        update_dict["permissions"] = _ROLE_PERMISSION_TEMPLATES.get(new_role, [])

    col_admins.update_one({"user_id": user_id}, {"$set": update_dict})
    log_action("👔 ROLE CHANGED", message.from_user.id, f"Changed {user_id} to {new_role} (mode={role_type})")

    # ── If admin is LOCKED — save silently, show pending note ──
    if is_locked:
        if role_type == "auto":
            saved_perms = _ROLE_PERMISSION_TEMPLATES.get(new_role, [])
            perm_str = ", ".join(_PERM_LABELS.get(p, p) for p in saved_perms) if saved_perms else "None"
            perm_note = f"\n🔑 Permissions saved: {perm_str}"
        else:
            perm_note = "\n🔑 Permissions: unchanged (custom mode)"

        await message.answer(
            f"📋 **ROLE SAVED (PENDING)**\n\n"
            f"👤 Admin: {admin_name} (`{user_id}`)\n"
            f"👔 New Role: **{new_role}** ({'AUTO' if role_type == 'auto' else 'CUSTOM'}){perm_note}\n\n"
            f"⚠️ This admin is currently **LOCKED**.\n"
            f"The role{'and permissions' if role_type == 'auto' else ''} will activate once unlocked.\n\n"
            f"Use 🔒 LOCK/UNLOCK USER to activate.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return

    # ── Admin is UNLOCKED — apply immediately + notify ──

    # ── NOTIFY UNLOCKED ADMIN OF NEW ROLE ──
    _ROLE_NOTIFY = {
        "Manager": (
            "🔴 **ROLE ASSIGNMENT: MANAGER**\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "You have been appointed as **Manager** of the MSA NODE system.\n\n"
            "**Your Authority:**\n"
            "• Full oversight of administrative operations\n"
            "• Management of broadcasts, support teams & junior admins\n"
            "• Enforcement of system integrity and security protocols\n"
            "• Access to all Bot 2 management features\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "⚡ This is a position of significant trust.\n"
            "Execute your responsibilities with precision and discipline.\n\n"
            "_— MSA NODE Systems_"
        ),
        "Admin": (
            "🟡 **ROLE ASSIGNMENT: ADMIN**\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "You have been appointed as **Admin** of the MSA NODE system.\n\n"
            "**Your Responsibilities:**\n"
            "• Execute broadcasts and manage user traffic\n"
            "• Handle escalated support tickets\n"
            "• Monitor system diagnostics and report anomalies\n"
            "• Uphold community standards and guidelines\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "📋 Adhere to operational protocols at all times.\n\n"
            "_— MSA NODE Systems_"
        ),
        "Moderator": (
            "🟢 **ROLE ASSIGNMENT: MODERATOR**\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "You have been appointed as **Moderator** of the MSA NODE system.\n\n"
            "**Your Responsibilities:**\n"
            "• Verify user authenticity and content compliance\n"
            "• Assist with support ticket resolution\n"
            "• Monitor community interactions\n"
            "• Escalate issues to Admin tier when required\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "🎯 Maintain professional standards in all interactions.\n\n"
            "_— MSA NODE Systems_"
        ),
        "Support": (
            "🔵 **ROLE ASSIGNMENT: SUPPORT**\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "You have been appointed as **Support Staff** of the MSA NODE system.\n\n"
            "**Your Responsibilities:**\n"
            "• Provide timely assistance to user inquiries\n"
            "• Resolve routine support tickets efficiently\n"
            "• Escalate complex issues to Moderators/Admins\n"
            "• Maintain a helpful, professional tone at all times\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "💬 User satisfaction is your top priority.\n\n"
            "_— MSA NODE Systems_"
        ),
    }

    notification = _ROLE_NOTIFY.get(new_role)
    if notification:
        try:
            await bot.send_message(user_id, notification, parse_mode="Markdown")
            log_action("📨 ROLE NOTIFICATION SENT", user_id, f"Notified: {new_role}")
        except Exception as e:
            log_action("⚠️ ROLE NOTIFY FAILED", user_id, str(e))

    # Push updated keyboard instantly so features/buttons match new effective permissions
    await _push_instant_user_menu_refresh(user_id, context="role/permissions updated")

    mode_badge = "AUTO (permissions applied)" if role_type == "auto" else "CUSTOM (permissions unchanged)"
    if role_type == "auto":
        saved_perms = _ROLE_PERMISSION_TEMPLATES.get(new_role, [])
        mode_detail = f"\n🔑 Permissions set: {', '.join(_PERM_LABELS.get(p, p) for p in saved_perms) or 'None'}"
    else:
        mode_detail = ""

    await message.answer(
        f"✅ **ROLE UPDATED**\n\n"
        f"👤 Admin: {admin_name} (`{user_id}`)\n"
        f"👔 New Role: **{new_role}**\n"
        f"⚙️ Mode: {mode_badge}{mode_detail}\n\n"
        f"📨 Notification sent to admin.",
        reply_markup=get_admin_menu(),
        parse_mode="Markdown"
    )
    await state.clear()


_OWNER_TRANSFER_PASSWORD = os.getenv("OWNER_TRANSFER_PW", "")  # Set OWNER_TRANSFER_PW on Render; never hardcode here


@router.message(AdminStates.owner_transfer_first_confirm, ~F.text.startswith("/"))
async def owner_transfer_step1(message: types.Message, state: FSMContext):
    """Ownership transfer — step 1: type CONFIRM"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Ownership transfer cancelled.", reply_markup=get_admin_menu())
        return
    if message.text.strip() != "CONFIRM":
        await message.answer(
            "⚠️ Incorrect. Type exactly: `CONFIRM`\n\nOr press ❌ CANCEL to abort.",
            parse_mode="Markdown"
        )
        return
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await message.answer(
        "👑 **OWNERSHIP TRANSFER — STEP 2 OF 3**\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "This action cannot be undone.\n\n"
        "To proceed, type exactly:\n"
        "`TRANSFER`",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.owner_transfer_second_confirm)


@router.message(AdminStates.owner_transfer_second_confirm, ~F.text.startswith("/"))
async def owner_transfer_step2(message: types.Message, state: FSMContext):
    """Ownership transfer — step 2: type TRANSFER"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Ownership transfer cancelled.", reply_markup=get_admin_menu())
        return
    if message.text.strip() != "TRANSFER":
        await message.answer(
            "⚠️ Incorrect. Type exactly: `TRANSFER`\n\nOr press ❌ CANCEL to abort.",
            parse_mode="Markdown"
        )
        return
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await message.answer(
        "👑 **OWNERSHIP TRANSFER — STEP 3 OF 3**\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🔐 Enter the **transfer password** to finalise:",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.owner_transfer_password)


@router.message(AdminStates.owner_transfer_password, ~F.text.startswith("/"))
async def owner_transfer_step3(message: types.Message, state: FSMContext):
    """Ownership transfer — step 3: enter password"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Ownership transfer cancelled.", reply_markup=get_admin_menu())
        return
    if message.text.strip() != _OWNER_TRANSFER_PASSWORD:
        await message.answer(
            "🚫 **INCORRECT PASSWORD**\n\nOwnership transfer aborted for security.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return

    data = await state.get_data()
    target_id = data.get("owner_transfer_target")

    col_admins.update_one(
        {"user_id": target_id},
        {"$set": {"role": "Owner", "updated_at": now_local()}}
    )
    log_action("👑 OWNERSHIP TRANSFERRED", message.from_user.id, f"Transferred ownership to {target_id}")

    try:
        await bot.send_message(
            target_id,
            "👑 **OWNERSHIP TRANSFERRED TO YOU**\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "You are now the **Owner** of the MSA NODE system.\n\n"
            "**Full authority has been granted:**\n"
            "• Complete control over all system operations\n"
            "• Management of all admin tiers\n"
            "• Unrestricted access to every feature\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "⚡ This transfer is **permanent and irreversible**.\n\n"
            "_— MSA NODE Systems_",
            parse_mode="Markdown"
        )
    except Exception as e:
        log_action("⚠️ OWNER NOTIFY FAILED", target_id, str(e))

    await message.answer(
        f"👑 **OWNERSHIP TRANSFERRED**\n\n"
        f"👤 New Owner: `{target_id}`\n"
        f"📅 {now_local().strftime('%B %d, %Y — %I:%M %p')}\n\n"
        f"This action is permanent.",
        reply_markup=get_admin_menu(),
        parse_mode="Markdown"
    )
    await state.clear()


async def _send_lock_unlock_page(message: types.Message, state: FSMContext, page: int = 0):
    """Helper to send the lock/unlock paginated keyboard"""
    # Exclude Master Admin and Owners from the list
    admins = list(col_admins.find({
        "user_id": {"$ne": MASTER_ADMIN_ID},
        "role": {"$ne": "Owner"}
    }))
    if not admins:
        await message.answer("⚠️ No other admins found.", reply_markup=get_admin_menu())
        return

    ITEMS_PER_PAGE = 10
    total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    
    # Keep page within bounds
    page = max(0, min(page, total_pages - 1))
    await state.update_data(lock_page=page, lock_admins_list=admins)

    start_idx = page * ITEMS_PER_PAGE
    end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
    page_admins = admins[start_idx:end_idx]

    admin_buttons = []
    for admin in page_admins:
        uid = admin['user_id']
        name = admin.get('name', str(uid))
        is_locked = admin.get('locked', False)
        lock_icon = "🔒" if is_locked else "🔓"
        if name != str(uid):
            admin_buttons.append([KeyboardButton(text=f"{lock_icon} {name} ({uid})")])
        else:
            admin_buttons.append([KeyboardButton(text=f"{lock_icon} ({uid})")])

    nav_buttons = []
    if page > 0:
        nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
    if page < total_pages - 1:
        nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))

    if nav_buttons:
        admin_buttons.append(nav_buttons)
    admin_buttons.append([KeyboardButton(text="🔙 BACK")])

    select_kb = ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)

    await message.answer(
        f"🔒 LOCK/UNLOCK ADMIN\n\n"
        f"🔒 = LOCKED (Inactive - Cannot access Bot 2)\n"
        f"🔓 = UNLOCKED (Active - Full access)\n\n"
        f"Select admin to toggle lock status:\n"
        f"Showing {start_idx + 1}-{end_idx} of {len(admins)} admins"
        f"{f' (Page {page + 1}/{total_pages})' if total_pages > 1 else ''}",
        reply_markup=select_kb
    )
    await state.set_state(AdminStates.waiting_for_lock_user_id)


@router.message(F.text == "🔒 LOCK/UNLOCK USER")
async def lock_unlock_user_handler(message: types.Message, state: FSMContext):
    """Lock/unlock admin activation - with pagination"""
    log_action("🔒 LOCK/UNLOCK USER", message.from_user.id, "Managing admin lock status")
    await _send_lock_unlock_page(message, state, 0)


@router.message(AdminStates.waiting_for_lock_user_id, ~F.text.startswith("/"))
async def process_lock_admin_selection(message: types.Message, state: FSMContext):
    """Admin selected from pagination for lock/unlock. Show the action menu."""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_admin_menu())
        return
    
    data = await state.get_data()
    current_page = data.get("lock_page", 0)
    
    # Handle pagination
    if message.text in ["⬅️ PREV ADMINS", "➡️ NEXT ADMINS"]:
        new_page = max(0, current_page - 1) if message.text == "⬅️ PREV ADMINS" else current_page + 1
        await _send_lock_unlock_page(message, state, new_page)
        return
    
    # Parse user ID from lock button text
    try:
        user_id = _parse_admin_uid(message.text)
    except (ValueError, IndexError):
        await message.answer("⚠️ Invalid selection.")
        return
    # Non-master admins may never modify themselves or the master admin
    # (an 'admins' permission holder could otherwise grant itself 'all').
    if message.from_user.id != MASTER_ADMIN_ID and user_id in (message.from_user.id, MASTER_ADMIN_ID):
        await message.answer("⛔ Only the master admin can change this admin.")
        return
    
    # Prevent modifying Master Admin
    if user_id == MASTER_ADMIN_ID:
        await message.answer("🚫 You cannot lock or unlock the Master Admin.")
        return
    
    admin_doc = col_admins.find_one({"user_id": user_id})
    if not admin_doc:
        await message.answer(f"⚠️ User {user_id} is not an admin.")
        return
    
    admin_name = admin_doc.get('name', str(user_id))
    is_locked = admin_doc.get('locked', False)
    
    # Store target
    await state.update_data(target_lock_admin_id=user_id, target_lock_admin_name=admin_name)
    await state.set_state(AdminStates.waiting_for_lock_action)
    
    status_text = "🔒 LOCKED" if is_locked else "🔓 UNLOCKED"
    toggle_text = "🔓 UNLOCK" if is_locked else "🔒 LOCK"
    
    action_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=toggle_text)],
            [KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    await message.answer(
        f"🔒 **LOCK MANAGEMENT**\n\n"
        f"👤 Admin: {admin_name} (`{user_id}`)\n"
        f"Current Status: **{status_text}**\n\n"
        f"Select action below:",
        reply_markup=action_kb,
        parse_mode="Markdown"
    )


@router.message(AdminStates.waiting_for_lock_action, ~F.text.startswith("/"))
async def execute_lock_action(message: types.Message, state: FSMContext):
    """Execute the lock/unlock action and return to pagination list."""
    if message.text == "❌ CANCEL":
        data = await state.get_data()
        current_page = data.get("lock_page", 0)
        # Return to the paginated lock/unlock view
        await _send_lock_unlock_page(message, state, current_page)
        return
    
    data = await state.get_data()
    user_id = data.get("target_lock_admin_id")
    _ = data.get("target_lock_admin_name", str(user_id))
    
    if not user_id:
        await message.answer("⚠️ Session expired.", reply_markup=get_admin_menu())
        await state.clear()
        return
        
    admin_doc = col_admins.find_one({"user_id": user_id})
    if not admin_doc:
        await message.answer(f"⚠️ User {user_id} is no longer an admin.")
        return
        
    current_lock = admin_doc.get('locked', False)
    
    if message.text == "🔒 LOCK":
        if current_lock:
            await message.answer("⚠️ Admin is already locked.")
            await _send_lock_unlock_page(message, state, data.get("lock_page", 0))
            return
        new_lock = True
    elif message.text == "🔓 UNLOCK":
        if not current_lock:
            await message.answer("⚠️ Admin is already unlocked.")
            await _send_lock_unlock_page(message, state, data.get("lock_page", 0))
            return
        new_lock = False
    else:
        await message.answer("⚠️ Invalid action. Use 🔒 LOCK or 🔓 UNLOCK.")
        return
    
    # Toggle lock status in DB
    col_admins.update_one(
        {"user_id": user_id},
        {"$set": {"locked": new_lock, "updated_at": now_local()}}
    )
    
    status_text = "LOCKED (Inactive)" if new_lock else "UNLOCKED (Active)"
    icon = "🔒" if new_lock else "🔓"
    
    log_action(f"{icon} ADMIN STATUS CHANGED", message.from_user.id, 
              f"Set {user_id} to {status_text}")

    # ── LOCKED: immediately strip menu from the target user ──
    if new_lock:
        try:
            await bot.send_message(
                user_id,
                "🔒 **YOUR ACCOUNT HAS BEEN LOCKED**\n\n"
                "Your access to Bot 2 has been suspended by the master admin.\n"
                "Your menu has been removed. Contact the owner to be unlocked.\n\n"
                "_— MSA NODE Systems_",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="Markdown"
            )
            log_action("📨 LOCK NOTIFICATION", user_id, "Sent lock notification + removed menu")
        except Exception as e:
            log_action("⚠️ LOCK NOTIFY FAILED", user_id, str(e))

    # ── UNLOCKED: restore role notification + menu ──
    elif not new_lock:
        admin_role = admin_doc.get('role', 'Admin')
        _ROLE_NOTIFY_LOCK = {
            "Owner": (
                "👑 **WELCOME BACK, OWNER**\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Your **Owner** account has been unlocked.\n"
                "You have full, unrestricted authority over the MSA NODE system.\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "⚡ Use /start to access your command menu.\n\n"
                "_— MSA NODE Systems_"
            ),
            "Manager": (
                "🔴 **ACCOUNT UNLOCKED — MANAGER**\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Your **Manager** account has been restored to active status.\n\n"
                "**Your Authority:**\n"
                "• Full oversight of administrative operations\n"
                "• Management of broadcasts, support teams & junior admins\n"
                "• Access to all Bot 2 management features\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "⚡ Use /start to access your command menu.\n\n"
                "_— MSA NODE Systems_"
            ),
            "Admin": (
                "🟡 **ACCOUNT UNLOCKED — ADMIN**\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Your **Admin** account has been restored to active status.\n\n"
                "**Your Responsibilities:**\n"
                "• Execute broadcasts and manage user traffic\n"
                "• Handle escalated support tickets\n"
                "• Monitor system diagnostics\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "⚡ Use /start to access your command menu.\n\n"
                "_— MSA NODE Systems_"
            ),
            "Moderator": (
                "🟢 **ACCOUNT UNLOCKED — MODERATOR**\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Your **Moderator** account has been restored to active status.\n\n"
                "**Your Responsibilities:**\n"
                "• Verify user authenticity and content compliance\n"
                "• Assist with support ticket resolution\n"
                "• Escalate issues to Admin tier when required\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "⚡ Use /start to access your command menu.\n\n"
                "_— MSA NODE Systems_"
            ),
            "Support": (
                "🔵 **ACCOUNT UNLOCKED — SUPPORT**\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Your **Support** account has been restored to active status.\n\n"
                "**Your Responsibilities:**\n"
                "• Respond to first-tier user inquiries\n"
                "• Process and route support tickets\n"
                "• Maintain professional communication standards\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "⚡ Use /start to access your command menu.\n\n"
                "_— MSA NODE Systems_"
            ),
        }
        notify_text = _ROLE_NOTIFY_LOCK.get(
            admin_role,
            f"🔓 **ACCOUNT UNLOCKED**\n\nYour admin account is now active.\nRole: **{admin_role}**\n\nUse /start to access your menu.\n\n_— MSA NODE Systems_"
        )
        try:
            await bot.send_message(user_id, notify_text, parse_mode="Markdown")
            # Send personal dynamic menu immediately after notification
            admin_menu_kb = await get_main_menu(user_id)
            await bot.send_message(
                user_id,
                "📋 Your menu has been restored:",
                reply_markup=admin_menu_kb
            )
            log_action("📨 UNLOCK NOTIFICATION", user_id, f"Sent unlock notification (role: {admin_role})")
        except Exception as e:
            log_action("⚠️ UNLOCK NOTIFY FAILED", user_id, str(e))
    
    await message.answer(
        f"✅ STATUS UPDATED\n\n"
        f"👤 User: {user_id}\n"
        f"{icon} Status: {status_text}\n\n"
        f"{'⚠️ This admin CANNOT access Bot 2 until unlocked!' if new_lock else '✅ This admin can now access Bot 2!'}"
    )
    
    # Stay on the same paginated keyboard to allow continuous toggling
    await _send_lock_unlock_page(message, state, data.get("lock_page", 0))


@router.message(F.text == "🚫 BAN CONFIG")
async def ban_config_handler(message: types.Message, state: FSMContext):
    """Ban/Unban configuration - show choice"""
    log_action("🚫 BAN CONFIG", message.from_user.id, "Opened ban configuration")
    
    choice_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚫 BAN ADMIN")],
            [KeyboardButton(text="✅ UNBAN ADMIN")],
            [KeyboardButton(text="📋 BANNED LIST")],
            [KeyboardButton(text="🔙 BACK")]
        ],
        resize_keyboard=True
    )
    
    await message.answer(
        "🚫 BAN/UNBAN CONFIGURATION\n\n"
        "Choose an action:\n"
        "• 🚫 BAN ADMIN - Ban any user by User ID (Bot 2 scope)\n"
        "• ✅ UNBAN ADMIN - Remove Bot 2 ban by selecting user\n"
        "• 📋 BANNED LIST - View all Bot 2 banned users",
        reply_markup=choice_kb
    )
    await state.set_state(AdminStates.waiting_for_ban_user_id)


@router.message(AdminStates.waiting_for_ban_user_id, ~F.text.startswith("/"))
async def process_ban_choice(message: types.Message, state: FSMContext):
    """Process BAN or UNBAN choice"""
    # Handle back/cancel
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer(
            "✅ Cancelled.",
            reply_markup=get_admin_menu()
        )
        return

    def _get_unique_bot2_banned_user_ids() -> list[int]:
        """Return bot2-scoped banned user IDs (deduplicated, newest first)."""
        seen = set()
        ordered = []
        for d in col_banned_users.find({"scope": "bot2"}).sort("banned_at", -1):
            uid = d.get("user_id")
            if not isinstance(uid, int):
                continue
            if uid == MASTER_ADMIN_ID:
                continue
            if uid in seen:
                continue
            seen.add(uid)
            ordered.append(uid)
        return ordered

    # BANNED LIST pagination
    if message.text in ["⬅️ PREV PAGE", "NEXT PAGE ➡️"]:
        data = await state.get_data()
        banned_user_ids = data.get("bot2_banned_user_ids", [])
        if not banned_user_ids:
            await message.answer("⚠️ No Bot 2 banned users found.", reply_markup=get_admin_menu())
            await state.clear()
            return

        current_page = data.get("banned_list_page", 0)
        page = max(0, current_page - 1) if message.text == "⬅️ PREV PAGE" else current_page + 1

        per_page = 10
        total_pages = max(1, (len(banned_user_ids) + per_page - 1) // per_page)
        page = min(page, total_pages - 1)
        await state.update_data(banned_list_page=page)

        start_idx = page * per_page
        end_idx = min(start_idx + per_page, len(banned_user_ids))
        page_user_ids = banned_user_ids[start_idx:end_idx]

        msg = "📋 BANNED USERS LIST (BOT 2)\n\n"
        msg += f"Total Banned: {len(banned_user_ids)}\n"
        msg += f"Showing {start_idx + 1}-{end_idx} (Page {page + 1}/{total_pages})\n"
        msg += "━━━━━━━━━━━━━━━━━━━━━━\n\n"

        for uid in page_user_ids:
            ban_doc = col_banned_users.find_one(
                {"user_id": uid, "scope": "bot2"},
                sort=[("banned_at", -1)]
            ) or {}
            admin_doc = col_admins.find_one({"user_id": uid}) or {}
            name = admin_doc.get("name", str(uid))
            role = admin_doc.get("role", "User")
            banned_at = ban_doc.get("banned_at")
            banned_by = ban_doc.get("banned_by", "Unknown")

            if name != str(uid):
                msg += f"👤 {name} (`{uid}`)\n"
            else:
                msg += f"👤 ID: `{uid}`\n"
            msg += f"👔 Role: {role}\n"
            msg += f"📅 Banned: {format_datetime(banned_at)}\n"
            msg += f"👨💼 By: {banned_by}\n"
            msg += "━━━━━━━━━━━━━━━━━━━━━━\n\n"

        nav_buttons = []
        if total_pages > 1:
            if page > 0:
                nav_buttons.append(KeyboardButton(text="⬅️ PREV PAGE"))
            if page < total_pages - 1:
                nav_buttons.append(KeyboardButton(text="NEXT PAGE ➡️"))

        list_kb_buttons = []
        if nav_buttons:
            list_kb_buttons.append(nav_buttons)
        list_kb_buttons.append([KeyboardButton(text="🔙 BACK")])

        list_kb = ReplyKeyboardMarkup(keyboard=list_kb_buttons, resize_keyboard=True)
        await message.answer(msg, reply_markup=list_kb, parse_mode="Markdown")
        await state.set_state(AdminStates.waiting_for_ban_user_id)
        return
    
    # Store choice in state
    if message.text == "🚫 BAN ADMIN":
        back_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "🚫 **BAN USER**\n\n"
            "Enter the **User ID** of the person you want to ban from Bot 2:\n\n"
            "💡 This bans any user by ID.\n"
            "  • If the user is an active admin, you must remove them from admin first.\n"
            "  • If they are not an admin, ban will proceed after confirmation.",
            reply_markup=back_kb,
            parse_mode="Markdown"
        )
        await state.set_state(AdminStates.waiting_for_ban_config_id)
        
    elif message.text == "✅ UNBAN ADMIN":
        await state.update_data(ban_action="unban")

        # Get unique bot2-scoped banned users (not only admins)
        banned_user_ids = _get_unique_bot2_banned_user_ids()
        if not banned_user_ids:
            await message.answer(
                "⚠️ No Bot 2 banned users to unban!",
                reply_markup=get_admin_menu()
            )
            await state.clear()
            return

        # Build selection list (name from admin record when available)
        unban_items = []
        for uid in banned_user_ids:
            admin_doc = col_admins.find_one({"user_id": uid})
            name = admin_doc.get("name", str(uid)) if admin_doc else str(uid)
            unban_items.append({"user_id": uid, "name": name})

        # Show first page
        page = 0
        await state.update_data(ban_page=page, admins_list=unban_items)
        
        per_page = 10
        total_pages = max(1, (len(unban_items) + per_page - 1) // per_page)
        start_idx = page * per_page
        end_idx = min(start_idx + per_page, len(unban_items))
        page_admins = unban_items[start_idx:end_idx]
        
        # Create buttons
        admin_buttons = []
        for admin in page_admins:
            admin_buttons.append([KeyboardButton(text=_admin_btn(admin))])

        # Navigation
        nav_buttons = []
        if total_pages > 1:
            if page > 0:
                nav_buttons.append(KeyboardButton(text="⬅️ PREV"))
            if page < total_pages - 1:
                nav_buttons.append(KeyboardButton(text="NEXT ➡️"))

        if nav_buttons:
            admin_buttons.append(nav_buttons)
        admin_buttons.append([KeyboardButton(text="🔙 BACK")])

        select_kb = ReplyKeyboardMarkup(keyboard=admin_buttons, resize_keyboard=True)

        await message.answer(
            f"✅ UNBAN USER\n\n"
            f"Select user to UNBAN from Bot 2:\n"
            f"Showing {start_idx + 1}-{end_idx} of {len(unban_items)} banned users"
            f"{f' (Page {page + 1}/{total_pages})' if total_pages > 1 else ''}",
            reply_markup=select_kb
        )
        await state.set_state(AdminStates.selecting_role)  # Reuse state
    
    elif message.text == "📋 BANNED LIST":
        # Show list of bot2-scoped banned users (deduplicated)
        banned_user_ids = _get_unique_bot2_banned_user_ids()

        if not banned_user_ids:
            await message.answer(
                "✅ No Bot 2 banned users found!",
                reply_markup=get_admin_menu()
            )
            await state.clear()
            return
        
        # Pagination: 10 per page
        page = 0
        await state.update_data(banned_list_page=page, bot2_banned_user_ids=banned_user_ids)
        
        per_page = 10
        total_pages = max(1, (len(banned_user_ids) + per_page - 1) // per_page)
        start_idx = page * per_page
        end_idx = min(start_idx + per_page, len(banned_user_ids))
        page_user_ids = banned_user_ids[start_idx:end_idx]
        
        # Build message
        msg = "📋 BANNED USERS LIST (BOT 2)\n\n"
        msg += f"Total Banned: {len(banned_user_ids)}\n"
        msg += f"Showing {start_idx + 1}-{end_idx} (Page {page + 1}/{total_pages})\n"
        msg += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        
        for user_id in page_user_ids:
            ban_doc = col_banned_users.find_one(
                {"user_id": user_id, "scope": "bot2"},
                sort=[("banned_at", -1)]
            ) or {}
            admin_doc = col_admins.find_one({"user_id": user_id}) or {}
            name = admin_doc.get("name", str(user_id))
            role = admin_doc.get("role", "User")
            banned_at = ban_doc.get("banned_at")
            banned_by = ban_doc.get("banned_by", "Unknown")

            if name != str(user_id):
                msg += f"👤 {name} (`{user_id}`)\n"
            else:
                msg += f"👤 ID: `{user_id}`\n"
            msg += f"👔 Role: {role}\n"
            msg += f"📅 Banned: {format_datetime(banned_at)}\n"
            msg += f"👨💼 By: {banned_by}\n"
            msg += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        
        # Navigation buttons
        nav_buttons = []
        if total_pages > 1:
            if page > 0:
                nav_buttons.append(KeyboardButton(text="⬅️ PREV PAGE"))
            if page < total_pages - 1:
                nav_buttons.append(KeyboardButton(text="NEXT PAGE ➡️"))
        
        list_kb_buttons = []
        if nav_buttons:
            list_kb_buttons.append(nav_buttons)
        list_kb_buttons.append([KeyboardButton(text="🔙 BACK")])
        
        list_kb = ReplyKeyboardMarkup(keyboard=list_kb_buttons, resize_keyboard=True)
        
        await message.answer(msg, reply_markup=list_kb, parse_mode="Markdown")
        await state.set_state(AdminStates.waiting_for_ban_user_id)  # Keep in ban flow for pagination
    
    else:
        await message.answer("⚠️ Please select from the buttons.")


@router.message(AdminStates.waiting_for_ban_config_id, ~F.text.startswith("/"))
async def process_ban_config_id(message: types.Message, state: FSMContext):
    """Accept a user ID for ban-config ban, validate, and ask for confirmation."""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_admin_menu())
        return

    text = (message.text or "").strip()
    try:
        user_id = int(text)
    except ValueError:
        await message.answer(
            "⚠️ Invalid input. Please enter a numeric **User ID** only.\n\nExample: `987654321`",
            parse_mode="Markdown"
        )
        return

    # Master admin cannot be banned
    if user_id == MASTER_ADMIN_ID:
        await message.answer(
            "⛔ The master admin (MSA) cannot be banned.",
            reply_markup=get_admin_menu()
        )
        await state.clear()
        return

    # Already banned in Bot 2 scope?
    existing_ban = col_banned_users.find_one({"user_id": user_id, "scope": "bot2"})
    if existing_ban:
        banned_at = existing_ban.get("banned_at")
        banned_at_str = banned_at.strftime("%b %d, %Y at %I:%M %p") if banned_at else "Unknown"
        await message.answer(
            f"⚠️ **ALREADY BANNED**\n\n"
            f"👤 User ID: `{user_id}`\n"
            f"📅 Banned since: {banned_at_str}\n\n"
            f"This user is already banned.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return

    # Is this user an active admin?
    admin_doc = col_admins.find_one({"user_id": user_id})
    if admin_doc:
        admin_role = admin_doc.get("role", "Admin")
        admin_locked = admin_doc.get("locked", False)
        await message.answer(
            f"⚠️ **CANNOT BAN — USER IS AN ACTIVE ADMIN**\n\n"
            f"👤 User ID: `{user_id}`\n"
            f"👔 Role: **{admin_role}**\n"
            f"{'🔒' if admin_locked else '🔓'} Status: **{'Locked' if admin_locked else 'Unlocked'}**\n\n"
            f"❌ You must remove this user from admin first.\n\n"
            f"💡 Steps:\n"
            f"  1️⃣ Go to **👥 ADMINS → ➖ REMOVE ADMIN**\n"
            f"  2️⃣ Remove user `{user_id}`\n"
            f"  3️⃣ Then return here to ban them",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return

    # Not an admin, not banned — ask for confirmation
    await state.update_data(ban_config_user_id=user_id)
    await state.set_state(AdminStates.waiting_for_ban_config_confirm)

    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM BAN"), KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    await message.answer(
        f"🚫 **CONFIRM BAN**\n\n"
        f"👤 User ID: `{user_id}`\n\n"
        f"⚠️ This will ban the user from Bot 2 admin panel access.\n\n"
        f"Type **✅ CONFIRM BAN** to proceed or **❌ CANCEL** to abort.",
        reply_markup=confirm_kb,
        parse_mode="Markdown"
    )


@router.message(AdminStates.waiting_for_ban_config_confirm, ~F.text.startswith("/"))
async def process_ban_config_confirm(message: types.Message, state: FSMContext):
    """Perform the ban after confirmation."""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer("✅ Ban cancelled.", reply_markup=get_admin_menu())
        return

    if message.text != "✅ CONFIRM BAN":
        await message.answer("⚠️ Please click **✅ CONFIRM BAN** or **❌ CANCEL**.", parse_mode="Markdown")
        return

    data = await state.get_data()
    user_id = data.get("ban_config_user_id")

    # Double-check not already banned in Bot 2 scope (race guard)
    if col_banned_users.find_one({"user_id": user_id, "scope": "bot2"}):
        await message.answer("⚠️ This user is already banned in Bot 2.", reply_markup=get_admin_menu())
        await state.clear()
        return

    try:
        col_banned_users.update_one(
            {"user_id": user_id, "scope": "bot2"},
            {"$set": {
                "user_id": user_id,
                "banned_by": message.from_user.id,
                "banned_at": now_local(),
                "reason": "Banned via Ban Config by admin",
                "status": "banned",
                "scope": "bot2"
            }},
            upsert=True
        )
        log_action("🚫 USER BANNED (BAN CONFIG)", message.from_user.id, f"Banned user from Bot 2: {user_id}")
        await message.answer(
            f"✅ **USER BANNED**\n\n"
            f"👤 User ID: `{user_id}`\n"
            f"📅 Banned: {now_local().strftime('%b %d, %Y at %I:%M %p')}\n\n"
            f"This user can no longer access Bot 2 admin panel.\n"
            f"Their Bot 1 access is **NOT affected**.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
    except Exception as e:
        await message.answer(f"❌ Error banning: {str(e)}", reply_markup=get_admin_menu())
    await state.clear()


@router.message(F.text == "📋 LIST ADMINS")
async def list_admins_handler(message: types.Message, state: FSMContext):
    """Paginated admin list using ReplyKeyboardMarkup."""
    log_action("📋 LIST ADMINS", message.from_user.id, "Viewing admin list")
    
    # Store page in state (default to page 0)
    await state.update_data(admin_list_page=0)
    await _send_admin_list_page(message, state, 0)


async def _send_admin_list_page(message: types.Message, state: FSMContext, page: int):
    """Build and send a paginated admin list page with ReplyKeyboardMarkup."""
    # List current admins excluding anyone with "Owner" role
    admins = list(col_admins.find({
        "role": {"$ne": "Owner"}
    }).sort("added_at", -1))
    
    if not admins:
        await message.answer(
            "⚠️ No admins found in the system.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
        return

    # Pagination: 10 admins per page
    ITEMS_PER_PAGE = 10
    total_pages = max(1, (len(admins) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    
    # Cap page just in case
    page = min(page, max(0, total_pages - 1))
    await state.update_data(admin_list_page=page)
    
    start_idx = page * ITEMS_PER_PAGE
    end_idx = min(start_idx + ITEMS_PER_PAGE, len(admins))
    page_admins = admins[start_idx:end_idx]

    # ── Text header ──────────────────────────────────────────────────
    role_icons = {"Super Admin": "🔴", "Manager": "🟣",
                  "Admin": "🟡", "Moderator": "🟢", "Support": "🔵"}
    lines = [
        "👥 **ADMIN MANAGEMENT**",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"📊 Total Admins: {len(admins)}  |  Page {page+1}/{total_pages}\n"
    ]
    
    for a in page_admins:
        uid    = a['user_id']
        name   = a.get('name', str(uid))
        role   = a.get('role', 'Admin')
        locked = a.get('locked', False)
        perms  = a.get('permissions', [])
        added_raw = a.get('added_at')
        
        icon   = role_icons.get(role, "👤")
        lock_status = "🔒 **LOCKED** (Inactive)" if locked else "🔓 **UNLOCKED** (Active)"
        # Permissions format
        perm_text = ", ".join(perms) if perms else "None"

        # Date format (12-hour AM/PM)
        if added_raw:
            try:
                date_text = added_raw.strftime('%b %d, %Y — %I:%M %p')
            except AttributeError:
                # Fallback if it's already a string
                date_text = str(added_raw)
        else:
            date_text = "Unknown"
            
        if name != str(uid):
            lines.append(f"{icon} **{_escape_md(name)}** ({uid})")
        else:
            lines.append(f"{icon} **{uid}**")
        lines.append(f"👔 Role: **{role}**")
        lines.append(f"⚡ Status: {lock_status}")
        lines.append(f"🔐 Perms: {perm_text}")
        lines.append(f"📅 Added: {date_text}")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")

    text = "\n".join(lines)

    # ── ReplyKeyboard Pagination ────────────────────────────────────
    nav_buttons = []
    if page > 0:
        nav_buttons.append(KeyboardButton(text="⬅️ PREV LIST"))
    if page < total_pages - 1:
        nav_buttons.append(KeyboardButton(text="NEXT LIST ➡️"))
        
    kb_buttons = []
    if nav_buttons:
        kb_buttons.append(nav_buttons)
    kb_buttons.append([KeyboardButton(text="🔙 BACK")])

    list_kb = ReplyKeyboardMarkup(keyboard=kb_buttons, resize_keyboard=True)

    await message.answer(text, reply_markup=list_kb, parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_for_admin_search)


@router.message(AdminStates.waiting_for_admin_search, ~F.text.startswith("/"))
async def process_admin_list_nav(message: types.Message, state: FSMContext):
    """Handle pagination for the admin list."""
    if message.text in ["❌ CANCEL", "⬅️ BACK", "🔙 BACK", "/cancel"]:
        await state.clear()
        await message.answer("✅ Returned to menu.", reply_markup=get_admin_menu())
        return
        
    data = await state.get_data()
    current_page = data.get("admin_list_page", 0)
    
    if message.text == "⬅️ PREV LIST":
        await _send_admin_list_page(message, state, current_page - 1)
    elif message.text == "NEXT LIST ➡️":
        await _send_admin_list_page(message, state, current_page + 1)
    else:
        await message.answer("⚠️ Please use the buttons provided.")


_BOT2_GUIDE_PAGES = [
    # Page 1 / 4 — Main Menu & Traffic Analytics
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  🖥️  <b>BOT 2 MASTER MANUAL</b>  ·  <b>Page 1 / 4</b>\n"
        "  <i>Main Menu, Traffic Analytics & Diagnosis</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "📢  <b>BROADCAST</b> [Manual & Automated]\n"
        "  • <b>Manual:</b> Send rich media blasts, schedule future blasts, or segment users.\n"
        "  • <b>Automated:</b> Background workers process the queue without blocking the bot. Auto-heals failed sends.\n\n"
        "🔍  <b>FIND</b> / <b>USER SEARCH</b> [Manual]\n"
        "  • <b>Manual:</b> Search any user by Name, @username, MSA ID (<code>MSA+...</code>), or Telegram ID. Multi-match list resolves ambiguous queries instantly.\n\n"
        "📊  <b>TRAFFIC ANALYTICS</b> [Automated Reporting]\n"
        "  • <b>Manual:</b> Click to see live stats.\n"
        "  • <b>Automated:</b> The system constantly tracks incoming referrers, calculates conversion ratios from click to registration, and maps Vault vs Non-Vault retention.\n"
        "  └─ 📖 <b>TRAFFIC GUIDE:</b> Complete traffic & analytics manual.\n\n"
        "🩺  <b>DIAGNOSIS</b> [Automated Health Checks]\n"
        "  • <b>Manual:</b> Run an on-demand system health monitor.\n"
        "  • <b>Automated:</b> Bot continually monitors DB connectivity, state persistence, and cluster health.\n\n"
        "🖥️  <b>TERMINAL</b> [Manual]\n"
        "  • <b>Manual:</b> View live console stdout from Bot 1 or Bot 2 right inside Telegram without SSH."
    ),
    # Page 2 / 4 — Broadcasts & Support Desk
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  🖥️  <b>BOT 2 MASTER MANUAL</b>  ·  <b>Page 2 / 4</b>\n"
        "  <i>Broadcast Engine & Support Desk</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "📢  <b>BROADCAST SUBMENU</b>\n"
        "  ├─ 📤 <b>SEND BROADCAST:</b> Instant blast.\n"
        "  ├─ 📅 <b>SCHEDULE BROADCAST:</b> Background automated time-release blasts.\n"
        "  ├─ 👥 <b>SEGMENTED BLAST:</b> Target users dynamically.\n"
        "  └─ 📖 <b>BROADCAST GUIDE:</b> Detailed broadcast manual.\n\n"
        "💬  <b>SUPPORT DESK SUBMENU</b> [Manual + Automated Alerts]\n"
        "  ├─ 📩 <b>PENDING TICKETS:</b> Reply to open user tickets.\n"
        "  ├─ 📋 <b>ALL TICKETS:</b> Paginated full history.\n"
        "  ├─ 🎫 <b>AUTO PUSH ALERTS (Automated):</b> Background DMs notify admins instantly when a new ticket is opened by a user.\n"
        "  └─ 📖 <b>SUPPORT GUIDE:</b> Full ticket management manual."
    ),
    # Page 3 / 4 — Bot 1 Settings & Database Backups
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  🖥️  <b>BOT 2 MASTER MANUAL</b>  ·  <b>Page 3 / 4</b>\n"
        "  <i>Bot 1 Economy Settings & Cloud Backups</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🤖  <b>BOT 1 SETTINGS</b> [Manual Overrides]\n"
        "  ├─ Turn Bot 1 ON/OFF (Maintenance mode).\n"
        "  ├─ Edit referral points & IGCC bounties.\n"
        "  └─ 📖 <b>SETTINGS GUIDE:</b> Complete variables manual.\n\n"
        "💾  <b>DATABASE BACKUP SUBMENU</b> [Automated GDrive Sync]\n"
        "  ├─ 💾 <b>DOWNLOAD BACKUP:</b> Manual trigger.\n"
        "  ├─ ☁️ <b>GDRIVE SYSTEM (Automated):</b> System strictly automatically builds Year > Month > Week > Date nested folders in Google Drive at 8:40 AM/PM.\n"
        "  ├─ ⏳ <b>ACTIVATE TTL (Automated):</b> Cloud DB auto-purges old records automatically.\n"
        "  └─ 📖 <b>BACKUP GUIDE:</b> Cloud sync and restore manual."
    ),
    # Page 4 / 4 — Power Tools & Admin Control
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  🖥️  <b>BOT 2 MASTER MANUAL</b>  ·  <b>Page 4 / 4</b>\n"
        "  <i>Power Tools & Shoot Controls</i>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "⚡  <b>POWER TOOLS SUBMENU</b> [Manual Tools]\n"
        "  ├─ 📨 <b>SEND DM TO USER:</b> Direct formatted DM via Bot 1.\n"
        "  ├─ 🌍 <b>GEO ANALYTICS:</b> Computes geographical demographic data dynamically.\n"
        "  └─ 📖 <b>POWER GUIDE:</b> Advanced power features manual.\n\n"
        "📸  <b>SHOOT (ADMIN CONTROL)</b> [Manual Enforcement]\n"
        "  ├─ 🚫 <b>BAN OPTIONS:</b> Permanent ban enforcement.\n"
        "  ├─ ⏸️ <b>SUSPEND OPTIONS:</b> Temporary feature lockouts.\n"
        "  └─ 📖 <b>SHOOT GUIDE:</b> Disciplinary system manual.\n\n"
        "👥  <b>ADMINS SUBMENU</b>\n"
        "  ├─ ➕ <b>NEW ADMIN / PERMISSIONS:</b> Modular role-based access control.\n"
        "  └─ 📖 <b>ADMINS GUIDE:</b> Access control manual."
    )
]


_BOT1_GUIDE_FOR_BOT2 = (
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    "  📱  BOT 1 USER GUIDE  (Reference)\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "📊 <b>DASHBOARD</b> — MSA+ ID, member since, status,\n"
    "       live announcements from Bot 2 broadcasts.\n\n"
    "🔍 <b>SEARCH CODE</b> — Enter an MSA CODE to unlock\n"
    "       exclusive content from YouTube/Instagram.\n\n"
    "📜 <b>RULES</b>  — Community guidelines &amp; policies.\n\n"
    "📚 <b>GUIDE</b>  — User manual (this reference + personal).\n\n"
    "📞 <b>SUPPORT</b> — Open a support ticket to contact admin.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "🔐  <b>OWNER-ONLY COMMANDS</b>  (via Bot 1 directly)\n\n"
    "  /start          — Launch bot &amp; regenerate main menu\n"
    "  /menu           — Show the reply keyboard\n"
    "  /resolve &lt;uid&gt;  — Resolve a user's support ticket\n"
    "  /delete  &lt;uid&gt;  — Delete user's verification data\n"
    "  /ticket_stats   — View full ticket statistics\n"
    "  /health         — Bot health &amp; uptime report\n\n"
    "  ⚡ Regular users get no response — owner-exclusive.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    "<i>For full user guide details, check Bot 1's 📚 GUIDE.</i>"
)


def _generate_status_report(now, h, m, db_ok, db_status, bkp_status, bot2_health, b1_msa_total, b1_new_users_today, b1_verified, b1_unverified, b1_banned, b1_perm_banned, b1_suspended, b1_open_tickets, b1_new_tickets, b1_resolved_today, b1_total_tickets, b2_tracked, b2_ig, b2_yt, b2_igcc, b2_ytcode, b2_broadcasts, last_bcast_str, b2_admins, b2_locked_admins, b2_banned_own, b3_pdfs, b3_ig, b3_total_clicks, b3_pdf_clicks, b3_aff_clicks, b3_igcc_clicks, b3_yt_clicks, b3_ig_clicks, b3_ytc_clicks, bk1_count, bk1_str, bk2_count, bk2_str, col_support_tickets, _st) -> str:
    def _pct(val, total): return f"{(val/total)*100:.1f}%" if total > 0 else "0%"
    
    period = "🌅 MORNING" if now.hour < 12 else "🌆 EVENING"
    report_time = now.strftime("%B %d, %Y  %I:%M %p")

    report = (
        f"📊 **DAILY {period} REPORT**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🗓 **{report_time}**\n\n"

        f"⚡ **BOT 2 — SYSTEM STATUS**\n"
        f"• Status: ✅ Online\n"
        f"• Uptime: `{h}h {m}m`\n"
        f"• Main DB (`MSANodeDB`): {'✅' if db_ok else '❌'} {db_status}\n"
        f"• Backup DB (`MSANodeBackups`): {bkp_status}\n"
        f"• Auto-Healer: ✅ Active | Watchdog: ✅ Hourly\n"
        f"• Errors Caught: `{bot2_health['errors_caught']}` | Auto-Healed: `{bot2_health['auto_healed']}` | Alerts Sent: `{bot2_health['owner_notified']}`\n\n"

        f"🤖 **BOT 1 — USER DATA**\n"
        f"• MSA IDs: `{b1_msa_total:,}` | 🆕 New Today: `{b1_new_users_today}`\n"
        f"• Verified: `{b1_verified:,}` | Unverified: `{b1_unverified:,}`\n"
        f"• Banned: `{b1_banned:,}` | Perm Banned MSA: `{b1_perm_banned:,}` | Suspended: `{b1_suspended:,}`\n"
        f"• Open Tickets: `{b1_open_tickets}` | New Today: `{b1_new_tickets}` | Resolved Today: `{b1_resolved_today}`\n"
        f"• Total Tickets: `{b1_total_tickets:,}` | Resolution Rate: `{_pct(col_support_tickets.count_documents({'status': 'resolved'}), b1_total_tickets) if b1_total_tickets else 'N/A'}`\n\n"

        f"🎛 **BOT 2 — TRAFFIC & ADMIN**\n"
        f"• Total Tracked Users: `{b2_tracked:,}`\n"
        f"• 📸 IG Start: `{b2_ig}` ({_pct(b2_ig, b2_tracked)}) | ▶️ YT Start: `{b2_yt}` ({_pct(b2_yt, b2_tracked)})\n"
        f"• 📸 IG CC: `{b2_igcc}` ({_pct(b2_igcc, b2_tracked)}) | 🔑 YT Code: `{b2_ytcode}` ({_pct(b2_ytcode, b2_tracked)})\n"
        f"• Broadcasts: `{b2_broadcasts}` | Last: {last_bcast_str}\n"
        f"• Admins: `{b2_admins}` | Locked: `{b2_locked_admins}` | Bot2 Bans: `{b2_banned_own}`\n\n"

        f"📚 **BOT 3 — CONTENT & CLICKS**\n"
        f"• PDFs: `{b3_pdfs}` | IG Content: `{b3_ig}`\n"
        f"• Total Clicks (All-Time): `{b3_total_clicks:,}`\n"
        f"• 📄 PDF: `{b3_pdf_clicks:,}` | 💸 Affiliate: `{b3_aff_clicks:,}` | 📸 IG CC: `{b3_igcc_clicks:,}`\n"
        f"• ▶️ YT Start: `{b3_yt_clicks:,}` | 📸 IG Start: `{b3_ig_clicks:,}` | 🔑 YT Code: `{b3_ytc_clicks:,}`\n\n"

        f"💾 **BACKUP CLUSTER (MSANodeBackups)**\n"
        f"• Bot 1 — Snapshots: `{bk1_count}` | Last: {bk1_str}\n"
        f"• Bot 2 — Snapshots: `{bk2_count}` | Last: {bk2_str}\n\n"
    )

    if _st["ok"]:
        report += (
            f"🗄 **MONGODB STORAGE**\n"
            f"• Used: `{_st['used_mb']:.1f}MB` / `{_st['cap_mb']:.0f}MB` ({_st['pct']:.1f}%)\n"
            f"• [{_st['bar']}] {_st['risk_icon']} {_st['risk_label']}\n"
        )
        if _st["pct"] >= 75:
            report += f"• ⚠️ Storage at {_st['pct']:.0f}% — plan upgrade soon\n"
        report += "\n"

    report += (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "_Auto-report · Next in 12h_"
    )
    return report


def _guide_selector_kb() -> ReplyKeyboardMarkup:
    """Keyboard shown on guide selector screen."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 BOT 1 USER GUIDE")],
            [KeyboardButton(text="🖥️ BOT 2 ADMIN GUIDE")],
            [KeyboardButton(text="⬅️ MAIN MENU")],
        ],
        resize_keyboard=True,
    )


def _guide_bot2_kb(page: int, total: int) -> ReplyKeyboardMarkup:
    """Navigation keyboard for the paginated Bot 2 guide."""
    row_nav = []
    if page > 1:
        row_nav.append(KeyboardButton(text="⬅️ PREV"))
    if page < total:
        row_nav.append(KeyboardButton(text="NEXT ➡️"))
    rows = []
    if row_nav:
        rows.append(row_nav)
    rows.append([KeyboardButton(text="📖 GUIDE MENU"), KeyboardButton(text="⬅️ MAIN MENU")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


@router.message(F.text == "📖 GUIDE")
async def guide_handler(message: types.Message, state: FSMContext):
    """Show guide selector — Bot 1 Guide or Bot 2 Admin Guide."""
    log_action("📖 GUIDE", message.from_user.id, "Accessed guide selector")
    await state.set_state(GuideStates.selecting)
    await message.answer(
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  <b>📖 GUIDE — SELECT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Which guide would you like to view?\n\n"
        "📱 <b>BOT 1 USER GUIDE</b>\n"
        "   Full user manual for Bot 1 — features,\n"
        "   MSA CODE search, owner commands &amp; more.\n\n"
        "🖥️ <b>BOT 2 ADMIN GUIDE</b>\n"
        "   Complete admin reference — every feature,\n"
        "   button, and system explained (3 pages).",
        parse_mode="HTML",
        reply_markup=_guide_selector_kb(),
    )


@router.message(GuideStates.selecting, F.text == "📱 BOT 1 USER GUIDE")
async def guide_show_bot1_from_bot2(message: types.Message, state: FSMContext):
    """Show Bot 1 user guide from inside Bot 2."""
    await state.set_state(GuideStates.viewing_bot1)
    await message.answer(
        _BOT1_GUIDE_FOR_BOT2,
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📖 GUIDE MENU"), KeyboardButton(text="⬅️ MAIN MENU")]],
            resize_keyboard=True,
        ),
    )


@router.message(GuideStates.selecting, F.text == "🖥️ BOT 2 ADMIN GUIDE")
async def guide_show_bot2_page1(message: types.Message, state: FSMContext):
    """Start paginated Bot 2 admin guide at page 1."""
    page = 1
    await state.set_state(GuideStates.viewing_bot2)
    await state.update_data(guide_page=page)
    await message.answer(
        _BOT2_GUIDE_PAGES[page - 1],
        parse_mode="HTML",
        reply_markup=_guide_bot2_kb(page, len(_BOT2_GUIDE_PAGES)),
    )


@router.message(GuideStates.viewing_bot2, F.text == "NEXT ➡️")
async def guide_bot2_next(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = data.get("guide_page", 1) + 1
    page = min(page, len(_BOT2_GUIDE_PAGES))
    await state.update_data(guide_page=page)
    await message.answer(
        _BOT2_GUIDE_PAGES[page - 1],
        parse_mode="HTML",
        reply_markup=_guide_bot2_kb(page, len(_BOT2_GUIDE_PAGES)),
    )


@router.message(GuideStates.viewing_bot2, F.text == "⬅️ PREV")
async def guide_bot2_prev(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = max(data.get("guide_page", 1) - 1, 1)
    await state.update_data(guide_page=page)
    await message.answer(
        _BOT2_GUIDE_PAGES[page - 1],
        parse_mode="HTML",
        reply_markup=_guide_bot2_kb(page, len(_BOT2_GUIDE_PAGES)),
    )


@router.message(F.text == "📖 GUIDE MENU")
async def guide_back_to_menu(message: types.Message, state: FSMContext):
    """Return to guide selector from any guide page."""
    await state.set_state(GuideStates.selecting)
    await message.answer(
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  <b>📖 GUIDE — SELECT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Which guide would you like to view?\n\n"
        "📱 <b>BOT 1 USER GUIDE</b>\n"
        "   Full user manual for Bot 1 — features,\n"
        "   MSA CODE search, owner commands &amp; more.\n\n"
        "🖥️ <b>BOT 2 ADMIN GUIDE</b>\n"
        "   Complete admin reference — every feature,\n"
        "   button, and system explained (3 pages).",
        parse_mode="HTML",
        reply_markup=_guide_selector_kb(),
    )


@router.message(F.text.in_({"🧪 ENABLE TESTING MODE", "🔴 DISABLE TESTING MODE"}))
async def toggle_testing_mode_handler(message: types.Message):
    """Toggle testing mode ON/OFF."""
    if not await has_permission(message.from_user.id, "bot1"):
        await message.answer("⛔ Access Denied: You don't have permission to manage Bot 1 settings.")
        return
    settings = col_bot1_settings.find_one({"setting": "maintenance_mode"}) or {}
    current = settings.get("testing_mode", False)
    new_val = not current
    col_bot1_settings.update_one(
        {"setting": "maintenance_mode"},
        {"$set": {"testing_mode": new_val}},
        upsert=True
    )
    status = "ENABLED" if new_val else "DISABLED"
    await message.answer(f"🧪 Testing Mode is now **{status}**.\n\nWhitelisted testers can now access Bot 1 even while it is offline.", parse_mode="Markdown", reply_markup=get_bot1_settings_menu())


@router.message(F.text == "➕ ADD TESTER")
async def add_tester_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "bot1"):
        await message.answer("⛔ Access Denied: You don't have permission to manage Bot 1 settings.")
        return
    await state.set_state(Bot1SettingsStates.adding_tester)
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True)
    await message.answer("🧪 **ADD TESTER**\n\nEnter the Telegram ID of the user you want to whitelist for Testing Mode:", parse_mode="Markdown", reply_markup=kb)


@router.message(Bot1SettingsStates.adding_tester, F.text == "❌ CANCEL")
async def add_tester_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.", reply_markup=get_bot1_settings_menu())


@router.message(Bot1SettingsStates.adding_tester, ~F.text.startswith("/"))
async def add_tester_process(message: types.Message, state: FSMContext):
    try:
        tid = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Invalid Telegram ID. Must be a number.")
        return
    col_bot1_settings.update_one(
        {"setting": "maintenance_mode"},
        {"$addToSet": {"test_ids": tid}},
        upsert=True
    )
    await state.clear()
    await message.answer(f"✅ User `{tid}` added to Testing Mode whitelist.", parse_mode="Markdown", reply_markup=get_bot1_settings_menu())


@router.message(F.text == "➖ REMOVE TESTER")
async def remove_tester_start(message: types.Message, state: FSMContext):
    if not await has_permission(message.from_user.id, "bot1"):
        await message.answer("⛔ Access Denied: You don't have permission to manage Bot 1 settings.")
        return
    await state.set_state(Bot1SettingsStates.removing_tester)
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True)
    
    settings = col_bot1_settings.find_one({"setting": "maintenance_mode"}) or {}
    test_ids = settings.get("test_ids", [])
    if not test_ids:
        await message.answer("No testers are currently whitelisted.", reply_markup=get_bot1_settings_menu())
        await state.clear()
        return
        
    ids_str = "\n".join([f"• `{uid}`" for uid in test_ids])
    await message.answer(f"🧪 **REMOVE TESTER**\n\nCurrent Whitelist:\n{ids_str}\n\nEnter the Telegram ID to remove:", parse_mode="Markdown", reply_markup=kb)


@router.message(Bot1SettingsStates.removing_tester, F.text == "❌ CANCEL")
async def remove_tester_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.", reply_markup=get_bot1_settings_menu())


@router.message(Bot1SettingsStates.removing_tester, ~F.text.startswith("/"))
async def remove_tester_process(message: types.Message, state: FSMContext):
    try:
        tid = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Invalid Telegram ID. Must be a number.")
        return
    col_bot1_settings.update_one(
        {"setting": "maintenance_mode"},
        {"$pull": {"test_ids": tid}}
    )
    await state.clear()
    await message.answer(f"✅ User `{tid}` removed from Testing Mode whitelist.", parse_mode="Markdown", reply_markup=get_bot1_settings_menu())

