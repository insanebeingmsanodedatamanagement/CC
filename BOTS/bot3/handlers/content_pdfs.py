"""Bot 3 module: `bot3.handlers.content_pdfs`."""
import html as _html
from pymongo.errors import DuplicateKeyError
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
from bson.objectid import ObjectId
import os
import re
from datetime import datetime, timedelta

from bot3.config import ADMIN_PASSWORD, BOT_USERNAME, MASTER_ADMIN_ID, _admin_authenticated, _html_escape, bot, logger, now_local, safe_format_date
from bot3.database import col_admins, col_ig_content, col_pdfs, db
from bot3.services.core_services import AdminAuthStates, AdminManagementStates, AffiliateDeleteStates, AffiliateStates, IGDeleteStates, IGEditStates, IGLinkStates, IGListStates, IGStates, MSACodeDeleteStates, MSACodeEditStates, MSACodeStates, PDFStates, ScheduleStates, YTDeleteStates, YTEditStates, YTStates, attempt_db_recovery, check_authorization, check_spam_and_ban, ensure_ig_cc_code, ensure_pdf_codes, ensure_pdf_msa_code, generate_unique_msa_code, get_add_menu, get_admin_config_menu, get_affiliate_menu, get_cancel_keyboard, get_code_menu, get_home_yt_code, get_ig_menu, get_links_menu, get_main_menu, get_next_cc_code, get_next_pdf_index, get_pdf_menu, get_schedule_menu, get_yt_menu, is_admin, is_banned, is_ig_name_duplicate, is_msa_code_duplicate, log_unauthorized_access, log_user_action, parse_multi_selection_tokens, reindex_all_ig_cc, reindex_all_pdfs, send_ig_list_view, send_pdf_list_view, validate_msa_code

router = Router(name="bot3_content_pdfs")

@router.message(F.text == "⬅️ RETURN BACK")
@router.message(F.text.contains("BACK TO ADMIN MENU"))
async def global_return_back(message: types.Message, state: FSMContext):
    """Global handler for Return Back button to bypass any state issues"""
    # Authorization check
    if not await check_authorization(message, "Global Return Back", "can_manage_admins"):
        return
        
    await state.clear()
    await message.answer(
        "🔐 <b>Admin Management</b>\nSelect an option below:",
        reply_markup=get_admin_config_menu(),
        parse_mode="HTML"
    )


@router.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    """Start command handler - ADMIN ONLY"""
    user_id = message.from_user.id
    
    # 1. Check ban status - SILENT ignore
    if is_banned(user_id):
        return  # No response at all

    # 2. Check if user is admin
    if not is_admin(user_id):
        # Non-admin attempting to access bot3
        was_banned, attempt_count = await check_spam_and_ban(
            user_id,
            message.from_user.full_name,
            message.from_user.username,
            "/start command"
        )
        if was_banned:
            return  # Silent ban, no response
        
        # Log unauthorized access attempt
        await log_unauthorized_access(
            message.from_user,
            "/start command",
            attempt_count
        )
        return  # BLOCK - No access for non-admins
    
    # 3. Admin verified - Continue with normal handler logic
    log_user_action(message.from_user, "Started Bot")
    
    await message.answer(
        "🤖 <b>BOT 3 ONLINE</b>\n"
        "System Authorized. Accessing Mainframe...",
        reply_markup=get_main_menu(message.from_user.id),
        parse_mode="HTML"
    )


@router.message(AdminAuthStates.pw_first, ~F.text.startswith("/"))
async def admin_pw_first(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    if message.text and message.text.strip() in ("❌ CANCEL", "❌ Cancel"):
        await state.clear()
        await message.answer("❌ Authentication cancelled.", reply_markup=ReplyKeyboardRemove())
        return
    try: await message.delete()
    except: pass
    data = await state.get_data()
    attempts = data.get("pw_attempts", 0)
    if not ADMIN_PASSWORD:
        _admin_authenticated.add(user_id)
        await state.clear()
        await cmd_start(message, state)
        return
    if message.text == ADMIN_PASSWORD:
        await state.update_data(pw_first_ok=True, pw_attempts=0)
        await state.set_state(AdminAuthStates.pw_second)
        await message.answer("✅ Password accepted.\n\nEnter password again to confirm:", parse_mode="HTML")
    else:
        attempts += 1
        remaining = 3 - attempts
        if remaining <= 0:
            await state.clear()
            await message.answer(
                "❌ Too many failed attempts. Use /start to try again.",
                reply_markup=ReplyKeyboardRemove(),
            )
        else:
            await state.update_data(pw_attempts=attempts)
            await message.answer(
                f"❌ Incorrect password. <b>{remaining}</b> attempt(s) remaining.",
                parse_mode="HTML",
            )


@router.message(AdminAuthStates.pw_second, ~F.text.startswith("/"))
async def admin_pw_second(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    if message.text and message.text.strip() in ("❌ CANCEL", "❌ Cancel"):
        # Cancel = skip auth for this session (owner ID already verified)
        _admin_authenticated.add(user_id)
        await state.clear()
        await cmd_start(message, state)
        return
    try: await message.delete()
    except: pass
    if message.text == ADMIN_PASSWORD:
        _admin_authenticated.add(user_id)
        await state.clear()
        await cmd_start(message, state)
    else:
        await state.clear()
        await message.answer(
            "❌ Passwords did not match. Authentication failed.\n\nUse /start to try again.",
            reply_markup=ReplyKeyboardRemove(),
        )


@router.message(F.text == "⬅️ BACK TO MAIN MENU")
async def back_to_main_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Back to Main Menu"):
        return
    await state.clear()
    await message.answer("🏠 Main Menu", reply_markup=get_main_menu(message.from_user.id))


@router.message(F.text == "🏠 MAIN MENU")
async def main_menu_from_admin_handler(message: types.Message, state: FSMContext):
    """Return to Main Menu (globally available for admins)"""
    if not await check_authorization(message, "Main Menu"):
        return
    await state.clear()
    await message.answer(
        "👋 <b>Welcome Back!</b>\nSelect an option from the menu below:",
        reply_markup=get_main_menu(message.from_user.id),
        parse_mode="HTML"
    )


@router.message(F.text == "⬅️ MAIN MENU")
async def backup_main_menu_handler(message: types.Message, state: FSMContext):
    """Global handler for the ⬅️ MAIN MENU button (used in backup menu & others)"""
    if not await check_authorization(message, "Main Menu"):
        return
    await state.clear()
    await message.answer(
        "🏠 <b>Main Menu</b>\nSelect an option from the menu below:",
        reply_markup=get_main_menu(message.from_user.id),
        parse_mode="HTML"
    )


@router.message(F.text == "➕ NEW ADMIN")
async def new_admin_handler(message: types.Message, state: FSMContext):
    """Ask for new admin's user ID"""
    if not await check_authorization(message, "New Admin"):
        return
    await state.set_state(AdminManagementStates.waiting_for_new_admin_id)
    await message.answer(
        "➕ <b>ADD NEW ADMIN</b>\n\n"
        "Please send the <b>Telegram User ID</b> of the user you want to add as admin.\n\n"
        "Example: `123456789`",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="⬅️ RETURN BACK"), KeyboardButton(text="🏠 MAIN MENU")]
            ],
            resize_keyboard=True
        ),
        parse_mode="HTML"
    )


@router.message(AdminManagementStates.waiting_for_new_admin_id, ~F.text.startswith("/"))
async def process_new_admin_id(message: types.Message, state: FSMContext):
    """Process and save new admin ID"""
    if message.text == "🏠 MAIN MENU":
        await state.clear()
        await message.answer("🏠 Main Menu", reply_markup=get_main_menu(message.from_user.id))
        return
    
    # Validate input
    if not message.text.isdigit():
        await message.answer(
            "⚠️ <b>Invalid Input</b>\n\n"
            "Please send a valid numeric Telegram User ID.",
            parse_mode="HTML"
        )
        return
    
    new_admin_id = int(message.text)
    
    # Check if Banned
    if is_banned(new_admin_id):
        await message.answer(
            f"⛔ <b>ACTION DENIED</b>\n\n"
            f"User `{new_admin_id}` is currently <b>BANNED</b>.\n"
            f"You cannot add a banned user as an Admin.\n\n"
            f"<i>Please unban them first from the Ban Config menu.</i>",
            reply_markup=get_admin_config_menu(),
            parse_mode="HTML"
        )
        await state.clear()
        return
    
    # Check for duplicates
    existing = col_admins.find_one({"user_id": new_admin_id})
    if existing:
        await message.answer(
            f"⚠️ <b>Admin Already Exists</b>\n\n"
            f"User ID `{new_admin_id}` is already an admin.",
            parse_mode="HTML"
        )
        return
    
    # Save to database
    # Try to fetch user info
    admin_name = "Unknown"
    admin_username = "Unknown"
    
    try:
        user_chat = await bot.get_chat(new_admin_id)
        admin_name = user_chat.full_name or "Unknown"
        admin_username = user_chat.username or "Unknown"
    except Exception:
        logger.warning(f"Could not fetch info for new admin {new_admin_id}")

    col_admins.insert_one({
        "user_id": new_admin_id,
        "added_by": message.from_user.id,
        "added_at": now_local(),
        "permissions": [],      # LOCKED by default — NO permissions until unlocked by owner
        "full_name": admin_name,
        "username": admin_username,
        "is_locked": True       # Must be explicitly unlocked before they can use bot
    })
    
    await state.clear()
    await message.answer(
        f"✅ <b>Admin Added Successfully!</b>\n\n"
        f"User ID: `{new_admin_id}`\n"
        f"Added by: {message.from_user.id}\n\n"
        f"⚠️ <b>NOTE: New Admins are LOCKED by default.</b>\n"
        f"Use the Lock Menu to unlock them.",
        reply_markup=get_admin_config_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "➖ REMOVE ADMIN")
async def remove_admin_handler(message: types.Message, state: FSMContext):
    """Show list of admins with pagination"""
    if not await check_authorization(message, "Remove Admin"):
        return
    # Exclude Master Admin
    admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}))
    
    if not admins:
        await message.answer(
            "⚠️ <b>No Other Admins Found</b>\n\n"
            "There are no admins to remove.\n"
            "Use <b>➕ NEW ADMIN</b> to add administrators.",
            parse_mode="HTML"
        )
        return
    
    # Store current page in state
    await state.set_state(AdminManagementStates.viewing_admin_list)
    await state.update_data(page=0)
    
    # Show first page
    await show_admin_list_page(message, admins, page=0)


async def show_admin_list_page(message: types.Message, admins: list, page: int):
    """Display admin list with pagination"""
    ADMINS_PER_PAGE = 5
    total_pages = max(1, (len(admins) + ADMINS_PER_PAGE - 1) // ADMINS_PER_PAGE)
    
    # Cap page just in case
    page = min(page, max(0, total_pages - 1))
    
    start_idx = page * ADMINS_PER_PAGE
    end_idx = min(start_idx + ADMINS_PER_PAGE, len(admins))
    
    # Create list text and buttons
    admin_list_text = ""
    keyboard = []
    
    for i in range(start_idx, end_idx):
        admin = admins[i]
        user_id = admin.get("user_id")
        name = admin.get("full_name", "Unknown")
        is_locked = admin.get("is_locked", False)
        status_icon = "🔒" if is_locked else "🔓"
        
        # Add to text list
        admin_list_text += f"{i+1}. <b>{_html_escape(name)}</b> (`{user_id}`) [{status_icon}]\n"
        
        # Add button
        btn_text = f"❌ Remove: {name} ({user_id})"
        keyboard.append([KeyboardButton(text=btn_text)])
    
    # Add navigation buttons if needed
    nav_buttons = []
    if page > 0:
        nav_buttons.append(KeyboardButton(text="⬅️ PREV ADMINS"))
    if page < total_pages - 1:
        nav_buttons.append(KeyboardButton(text="➡️ NEXT ADMINS"))
    
    if nav_buttons:
        keyboard.append(nav_buttons)
    
    keyboard.append([KeyboardButton(text="⬅️ RETURN BACK"), KeyboardButton(text="🏠 MAIN MENU")])
    
    await message.answer(
        f"➖ <b>REMOVE ADMIN</b>\n\n"
        f"Click on an admin to remove them:\n\n"
        f"{admin_list_text}\n"
        f"📊 Page {page + 1}/{total_pages} | Total: {len(admins)} admins",
        reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True),
        parse_mode="HTML"
    )


@router.message(AdminManagementStates.viewing_admin_list, ~F.text.startswith("/"))
async def process_admin_removal(message: types.Message, state: FSMContext):
    """Handle admin removal or pagination"""
    if message.text == "🏠 MAIN MENU":
        await state.clear()
        await message.answer("🏠 Main Menu", reply_markup=get_main_menu(message.from_user.id))
        return
    elif message.text in ["⬅️ RETURN BACK", "⬅️ BACK TO ADMIN MENU", "/cancel"]:
        await state.clear()
        await message.answer("⚙️ <b>Admin Management Menu</b>", reply_markup=get_admin_config_menu(), parse_mode="HTML")
        return
        
    data = await state.get_data()
    current_page = data.get("page", 0)
    admins = list(col_admins.find({"user_id": {"$ne": MASTER_ADMIN_ID}}))
    
    # Handle pagination
    if message.text == "➡️ NEXT ADMINS":
        await state.update_data(page=current_page + 1)
        await show_admin_list_page(message, admins, current_page + 1)
        return
    elif message.text == "⬅️ PREV ADMINS":
        await state.update_data(page=current_page - 1)
        await show_admin_list_page(message, admins, current_page - 1)
        return
    
    # Handle admin removal
    target_id = None
    
    # Regex to extract ID from "❌ Remove: Name (ID)"
    import re
    match = re.search(r"Remove: .* \((\d+)\)$", message.text)
    
    if match: # New format
        target_id = int(match.group(1))
    elif message.text.startswith("❌ Remove Admin: "): # Old/Fallback format
        try:
            target_id = int(message.text.split(":")[-1].strip())
        except ValueError:
            target_id = None
            
    if target_id:
        # Extra safety check to prevent removing Master Admin
        if target_id == MASTER_ADMIN_ID:
            await message.answer("🚫 <b>You cannot remove the Master Admin.</b>", parse_mode="HTML")
            return
            
        try:
            # Remove from database
            result = col_admins.delete_one({"user_id": target_id})
            
            if result.deleted_count > 0:
                await state.clear()
                await message.answer(
                    f"✅ <b>Admin Removed</b>\n\n"
                    f"User ID `{target_id}` is no longer an admin.\n"
                    f"They cannot access Bot 3 anymore.",
                    reply_markup=get_admin_config_menu(),
                    parse_mode="HTML"
                )
            else:
                await message.answer("⚠️ Admin not found in database.")
        except Exception as e:
            logger.error(f"Error removing admin: {e}")
            await message.answer("❌ Error removing admin.")
    else:
        await message.answer("⚠️ Invalid selection.")


@router.message(F.text == "⬅️ BACK TO ADD MENU")
async def back_to_add_handler(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("➕ <b>SELECT ADD COMPONENT:</b>", reply_markup=get_add_menu(), parse_mode="HTML")


@router.message(F.text == "➕ ADD")
async def add_menu_handler(message: types.Message):
    """Show Add Submenu"""
    if not await check_authorization(message, "Access Add Menu", "can_add"):
        return
    await message.answer(
        "➕ <b>SELECT ADD COMPONENT:</b>",
        reply_markup=get_add_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "📄 PDF")
async def pdf_menu_handler(message: types.Message):
    if not await check_authorization(message, "PDF Menu", "can_add"):
        return
    await message.answer("📄 <b>PDF MANAGEMENT</b>", reply_markup=get_pdf_menu(), parse_mode="HTML")


def is_pdf_name_duplicate(name, exclude_id=None):
    """Check if PDF name already exists (case-insensitive). Returns conflicting PDF or None"""
    query = {"name": {"$regex": f"^{re.escape(name)}$", "$options": "i"}}
    if exclude_id:
        query["_id"] = {"$ne": ObjectId(exclude_id)}
    return col_pdfs.find_one(query)


def is_pdf_link_duplicate(link, exclude_id=None):
    """Check if PDF link already exists. Returns conflicting PDFw or None"""
    query = {"link": link}
    if exclude_id:
        query["_id"] = {"$ne": ObjectId(exclude_id)}
    return col_pdfs.find_one(query)


def is_affiliate_link_duplicate(link, exclude_id=None):
    """Check if Affiliate link already exists. Returns conflicting PDF or None"""
    query = {"affiliate_link": link}
    if exclude_id:
        query["_id"] = {"$ne": ObjectId(exclude_id)}
    return col_pdfs.find_one(query)


def is_yt_link_duplicate(link, exclude_id=None):
    """Check if YT link already exists. Returns conflicting PDF or None"""
    query = {"yt_link": link}
    if exclude_id:
        query["_id"] = {"$ne": ObjectId(exclude_id)}
    return col_pdfs.find_one(query)


def is_yt_title_duplicate(title, exclude_id=None):
    """Check if YT title already exists. Returns conflicting PDF or None"""
    query = {"yt_title": {"$regex": f"^{re.escape(title)}$", "$options": "i"}}
    if exclude_id:
        query["_id"] = {"$ne": ObjectId(exclude_id)}
    return col_pdfs.find_one(query)


@router.message(F.text == "➕ ADD PDF")
async def start_add_pdf(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Add PDF", "can_add"):
        return
    await state.set_state(PDFStates.waiting_for_add_name)
    await message.answer(
        "📄 <b>ADD PDF</b>\n\n"
        "<b>Options:</b>\n"
        "1. Enter a <b>single PDF name</b>.\n"
        "   OR\n"
        "2. Paste a <b>Bot 4 File List</b> to add multiple PDFs at once!\n\n"
        "<i>(Send ❌ CANCEL anytime to exit)</i>", 
        reply_markup=get_cancel_keyboard(), 
        parse_mode="HTML"
    )


@router.message(PDFStates.waiting_for_add_name, ~F.text.startswith("/"))
async def process_add_pdf_name(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("📄 <b>PDF MANAGEMENT</b>", reply_markup=get_pdf_menu(), parse_mode="HTML")
    
    text = message.text.strip()
    
    # Auto-detect Bot 4 format list
    # Regex designed to robustly match Bot 4 file list style
    pattern = r"(?m)^\d+\.\s*(.*?)\s*(?:\[R\])?\s*$(?:\n(?:(?!\d+\.).)*)*?\n🔗\s*(http\S+)"
    matches = re.findall(pattern, text)
    
    if matches:
        added = 0
        skipped = 0
        errors = []
        
        for name, link in matches:
            name = name.strip()
            link = link.strip()
            
            if is_pdf_name_duplicate(name) or is_pdf_link_duplicate(link):
                skipped += 1
                continue
                
            try:
                idx = await get_next_pdf_index()
                base_doc = {
                    "index": idx,
                    "name": name,
                    "link": link,
                    "created_at": now_local(),
                    "clicks": 0, "affiliate_clicks": 0, "ig_start_clicks": 0, "yt_start_clicks": 0, "yt_code_clicks": 0,
                    "last_clicked_at": None, "last_affiliate_click": None, "last_ig_click": None, "last_yt_click": None, "last_yt_code_click": None,
                }
                
                assigned_msa_code = None
                for _ in range(20):
                    candidate_code = generate_unique_msa_code()
                    try:
                        doc = {**base_doc, "msa_code": candidate_code}
                        col_pdfs.insert_one(doc)
                        assigned_msa_code = candidate_code
                        break
                    except DuplicateKeyError:
                        continue
                        
                if assigned_msa_code:
                    added += 1
                else:
                    errors.append(f"Failed to allocate code for {name}")
            except Exception as e:
                errors.append(str(e))
                skipped += 1
                
        msg = "✅ <b>BULK ADD COMPLETE</b>\n\n"
        msg += f"📥 Added: <b>{added}</b>\n"
        msg += f"⏭ Skipped (Duplicates): <b>{skipped}</b>\n\n"
        if errors:
            msg += f"⚠️ Errors: {len(errors)}\n\n"
        msg += "📄 Enter another PDF Name, paste another list, or click ❌ CANCEL to exit:"
        
        return await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")

    # If not a list, process as single add (Name)
    name = text
    
    # Validation: Check duplicate name
    conflict_pdf = is_pdf_name_duplicate(name)
    if conflict_pdf:
        await message.answer(f"⚠️ <b>Name Already Exists!</b>\nUsed by:\n🆔 Index: `{conflict_pdf['index']}`\n📄 Name: `{conflict_pdf['name']}`\n\nPlease enter a different name:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
        
    await state.update_data(name=name)
    await state.set_state(PDFStates.waiting_for_add_link)
    await message.answer(f"✅ Name set to: <b>{name}</b>\n\n🔗 <b>Enter PDF Link:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(PDFStates.waiting_for_add_link, ~F.text.startswith("/"))
async def process_add_pdf_link(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("📄 <b>PDF MANAGEMENT</b>", reply_markup=get_pdf_menu(), parse_mode="HTML")
    
    link = message.text.strip()
    
    # Validation: Check duplicate link
    conflict_pdf = is_pdf_link_duplicate(link)
    if conflict_pdf:
        await message.answer(f"⚠️ <b>Link Already Exists!</b>\nUsed by:\n🆔 Index: `{conflict_pdf['index']}`\n📄 Name: `{conflict_pdf['name']}`\n\nPlease enter a different link:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return

    data = await state.get_data()
    name = data['name']
    
    # Validation (Basic)
    if "http" not in link and "t.me" not in link:
        await message.answer("⚠️ Invalid Link. Please enter a valid URL.", reply_markup=get_cancel_keyboard())
        return

    # Save to DB (MSA code is generated immediately and guaranteed unique)
    idx = await get_next_pdf_index()
    base_doc = {
        "index": idx,
        "name": name,
        "link": link,
        "created_at": now_local(),
        # Initialize click tracking fields
        "clicks": 0,
        "affiliate_clicks": 0,
        "ig_start_clicks": 0,
        "yt_start_clicks": 0,
        "yt_code_clicks": 0,
        # Last clicked timestamps
        "last_clicked_at": None,
        "last_affiliate_click": None,
        "last_ig_click": None,
        "last_yt_click": None,
        "last_yt_code_click": None,
    }

    assigned_msa_code = None
    for _ in range(20):
        candidate_code = generate_unique_msa_code()
        try:
            doc = {**base_doc, "msa_code": candidate_code}
            col_pdfs.insert_one(doc)
            assigned_msa_code = candidate_code
            break
        except DuplicateKeyError:
            continue

    if not assigned_msa_code:
        await state.clear()
        await message.answer(
            "❌ <b>Failed to allocate unique MSA code.</b>\nPlease try again.",
            reply_markup=get_pdf_menu(),
            parse_mode="HTML"
        )
        return
    
    # Log Action
    log_user_action(message.from_user, "Added PDF", f"Name: {name}, Index: {idx}, MSA: {assigned_msa_code}")

    # Set state back to adding name to loop
    await state.set_state(PDFStates.waiting_for_add_name)
    await message.answer(
        f"✅ <b>PDF Added!</b>\n\n"
        f"🆔 Index: `{idx}`\n"
        f"📄 Name: `{name}`\n"
        f"🔗 Link: `{link}`\n"
        "🔑 MSA Code: `Generated` (locked until assigned)\n\n"
        "📄 <b>Enter another PDF Name</b>, paste a list, or click ❌ CANCEL to exit:",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(F.text == "📋 LIST PDF")
async def list_pdfs(message: types.Message, state: FSMContext, page=0):
    if not await check_authorization(message, "List PDF", "can_list"):
        return
    await state.set_state(PDFStates.viewing_list)
    await send_pdf_list_view(message, page=page, mode="list")


@router.message(F.text == "⬅️ BACK TO PDF MENU")
async def back_to_pdf_menu(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("📄 <b>PDF MANAGEMENT</b>", reply_markup=get_pdf_menu(), parse_mode="HTML")


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV ") or m.text.startswith("➡️ NEXT ")))
async def pdf_pagination_handler(message: types.Message, state: FSMContext):
    # Determine mode based on state
    current_state = await state.get_state()
    mode = "list"
    if current_state == PDFStates.waiting_for_edit_search:
        mode = "edit"
    elif current_state == PDFStates.waiting_for_delete_search:
        mode = "delete"
    elif current_state == AffiliateStates.waiting_for_pdf_selection:
        mode = "affiliate_select"
    elif current_state == AffiliateDeleteStates.waiting_for_selection:
        mode = "affiliate_delete"
    elif current_state == MSACodeStates.waiting_for_pdf_selection:
        # Check selection_mode from state data
        data = await state.get_data()
        mode = data.get('selection_mode', 'msa_add_select')
    elif current_state == MSACodeEditStates.waiting_for_selection:
        mode = "msa_edit_select"
    elif current_state == MSACodeDeleteStates.waiting_for_selection:
        mode = "msa_delete"
    elif current_state == YTStates.waiting_for_pdf_selection:
        mode = "yt_add_select"
    elif current_state == YTEditStates.waiting_for_selection:
        mode = "yt_edit_select"
    elif current_state == YTDeleteStates.waiting_for_selection:
        mode = "yt_delete"

    try:
        page_str = message.text.split()[-1]
        page = int(page_str) - 1
        await send_pdf_list_view(message, page=page, mode=mode)
    except:
        await send_pdf_list_view(message, page=0, mode=mode)


@router.message(F.text == "✏️ EDIT PDF")
async def start_edit_pdf(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Edit PDF", "can_add"):
        return
    await state.set_state(PDFStates.waiting_for_edit_search)
    await send_pdf_list_view(message, page=0, mode="edit")


@router.message(PDFStates.waiting_for_edit_search, ~F.text.startswith("/"))
async def process_edit_search(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_pdf_menu())
    
    # Handle Pagination Interaction within Edit State
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        return await pdf_pagination_handler(message, state)
    
    query = message.text
    # Try Search by Index
    if query.isdigit():
        pdf = col_pdfs.find_one({"index": int(query)})
    else:
        # Search by Name (Text)
        pdf = col_pdfs.find_one({"name": {"$regex": re.escape(query), "$options": "i"}})
    
    if not pdf:
        await message.answer("❌ PDF Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return

    await state.update_data(edit_id=str(pdf["_id"]), current_name=pdf["name"], current_link=pdf["link"])
    
    # Show Edit Options
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📝 EDIT NAME"), KeyboardButton(text="🔗 EDIT LINK")],
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await state.set_state(PDFStates.waiting_for_edit_field)
    clean_name = pdf['name'].replace('<', '&lt;').replace('>', '&gt;')
    await message.answer(
        f"📄 <b>PDF FOUND</b>\n"
        f"🆔 Index: <code>{pdf['index']}</code>\n"
        f"📛 Name: {clean_name}\n"
        f"🔗 Link: {pdf['link']}\n\n"
        "⬇️ <b>Select what to edit:</b>",
        reply_markup=kb,
        parse_mode="HTML",
        disable_web_page_preview=True
    )


@router.message(PDFStates.waiting_for_edit_field, ~F.text.startswith("/"))
async def process_edit_field(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_pdf_menu())
    
    if message.text == "📝 EDIT NAME":
        await state.update_data(field="name")
        await state.set_state(PDFStates.waiting_for_edit_value)
        await message.answer("⌨️ <b>Enter New Name:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    elif message.text == "🔗 EDIT LINK":
        await state.update_data(field="link")
        await state.set_state(PDFStates.waiting_for_edit_value)
        await message.answer("⌨️ <b>Enter New Link:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    else:
        await message.answer("⚠️ Invalid Option.")


@router.message(PDFStates.waiting_for_edit_value, ~F.text.startswith("/"))
async def process_edit_value(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_pdf_menu())
    
    data = await state.get_data()
    from bson.objectid import ObjectId
    
    field = data['field']
    new_value = message.text.strip()
    
    if field == "name":
        # Check if same as current
        if new_value.lower() == data['current_name'].lower():
            await message.answer("⚠️ <b>Same Name!</b>\nYou entered the exact same name.\nPlease enter a different name:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            return

        # Check duplicate name (exclude current PDF)
        conflict_pdf = is_pdf_name_duplicate(new_value, exclude_id=data['edit_id'])
        if conflict_pdf:
            clean_name = conflict_pdf['name'].replace('<', '&lt;').replace('>', '&gt;')
            await message.answer(f"⚠️ <b>Name Already Exists!</b>\nUsed by:\n🆔 Index: <code>{conflict_pdf['index']}</code>\n📄 Name: <code>{clean_name}</code>\n\nTry another name:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            return
            
        col_pdfs.update_one({"_id": ObjectId(data['edit_id'])}, {"$set": {"name": new_value}})
        msg = f"✅ <b>PDF Name Updated!</b>\nOld: {data['current_name']}\nNew: {new_value}"
        log_user_action(message.from_user, "Edited PDF Name", f"ID: {data['edit_id']}, New: {new_value}")
    
    elif field == "link":
        # Check if same as current
        if new_value == data['current_link']:
            await message.answer("⚠️ <b>Same Link!</b>\nYou entered the exact same link.\nPlease enter a different link:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            return

        # Check duplicate link (exclude current PDF)
        conflict_pdf = is_pdf_link_duplicate(new_value, exclude_id=data['edit_id'])
        if conflict_pdf:
            clean_name = conflict_pdf['name'].replace('<', '&lt;').replace('>', '&gt;')
            await message.answer(f"⚠️ <b>Link Already Exists!</b>\nUsed by:\n🆔 Index: <code>{conflict_pdf['index']}</code>\n📄 Name: <code>{clean_name}</code>\n\nTry another link:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            return
            
        # Basic Validation
        if "http" not in new_value and "t.me" not in new_value:
            await message.answer("⚠️ Invalid Link. Please enter a valid URL.", reply_markup=get_cancel_keyboard())
            return

        col_pdfs.update_one({"_id": ObjectId(data['edit_id'])}, {"$set": {"link": new_value}})
        msg = f"✅ <b>PDF Link Updated!</b>\nOld: {data['current_link']}\nNew: {new_value}"
        log_user_action(message.from_user, "Edited PDF Link", f"ID: {data['edit_id']}, New: {new_value}")
    else:
        msg = "⚠️ An unexpected error occurred."

    await state.clear()
    await message.answer(msg, reply_markup=get_pdf_menu(), parse_mode="HTML")


@router.message(F.text == "🗑️ DELETE PDF")
async def start_delete_pdf(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete PDF", "can_add"):
        return
    await state.set_state(PDFStates.waiting_for_delete_search)
    await send_pdf_list_view(message, page=0, mode="delete")


@router.message(PDFStates.waiting_for_delete_search, ~F.text.startswith("/"))
async def process_delete_search(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_pdf_menu())
    
    # Handle Pagination Interaction within Delete State
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        return await pdf_pagination_handler(message, state)
    
    # Parse input - support comma-separated values
    raw_input = message.text.strip()
    queries = [q.strip() for q in raw_input.split(",")]
    
    # Find all matching PDFs and remove duplicates
    found_pdfs = []
    seen_ids = set()
    not_found = []
    
    for query in queries:
        if not query:  # Skip empty strings
            continue
            
        pdf = None
        if query.isdigit():
            pdf = col_pdfs.find_one({"index": int(query)})
        else:
            # Try exact name match first, then regex
            pdf = col_pdfs.find_one({"name": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
        
        if pdf:
            # Check for duplicates using _id
            pdf_id = str(pdf["_id"])
            if pdf_id not in seen_ids:
                seen_ids.add(pdf_id)
                found_pdfs.append(pdf)
        else:
            not_found.append(query)
    
    # Handle no results
    if not found_pdfs:
        msg = "❌ <b>No PDFs Found</b>\n\n"
        if not_found:
            msg += "Not found:\n" + "\n".join(f"• `{q}`" for q in not_found)
        await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    
    # Store delete IDs
    delete_ids = [str(pdf["_id"]) for pdf in found_pdfs]
    await state.update_data(delete_ids=delete_ids)
    
    # Build confirmation message
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await state.set_state(PDFStates.waiting_for_delete_confirm)
    
    # Show what will be deleted
    msg = "⚠️ <b>CONFIRM BULK DELETION</b>\n\n"
    msg += f"📊 <b>Total to delete: {len(found_pdfs)} PDF(s)</b>\n\n"
    
    for idx, pdf in enumerate(found_pdfs, 1):
        clean_name = pdf['name'].replace('<', '&lt;').replace('>', '&gt;')
        msg += f"{idx}. <code>{pdf['index']}</code> - {clean_name}\n"
    
    if not_found:
        msg += f"\n⚠️ <b>Not Found ({len(not_found)}):</b>\n"
        msg += "\n".join(f"• <code>{q}</code>" for q in not_found[:5])  # Limit to 5
        if len(not_found) > 5:
            msg += f"\n...and {len(not_found) - 5} more"
    
    msg += "\n\n❓ Confirm deletion?"
    
    await message.answer(
        msg,
        reply_markup=kb,
        parse_mode="HTML",
        disable_web_page_preview=True
    )


@router.message(PDFStates.waiting_for_delete_confirm, ~F.text.startswith("/"))
async def process_delete_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ CONFIRM DELETE":
        data = await state.get_data()
        from bson.objectid import ObjectId
        
        # Check if bulk delete (list of IDs) or single delete (single ID)
        delete_ids = data.get('delete_ids')
        
        if delete_ids:
            # Bulk delete
            object_ids = [ObjectId(id_str) for id_str in delete_ids]
            result = col_pdfs.delete_many({"_id": {"$in": object_ids}})
            deleted_count = result.deleted_count
            
            # Auto re-index remaining PDFs
            await reindex_all_pdfs()
            
            await state.clear()
            await message.answer(
                f"🗑️ <b>Bulk Deletion Complete</b>\n\n"
                f"✅ Successfully deleted <b>{deleted_count} PDF(s)</b>\n"
                f"📊 Indices automatically reorganized",
                reply_markup=get_pdf_menu(),
                parse_mode="HTML"
            )
            
            # Log action
            log_user_action(message.from_user, "Bulk Delete PDFs", f"Deleted {deleted_count} PDFs")
        else:
            # Single delete (fallback for compatibility)
            delete_id = data.get('delete_id')
            if delete_id:
                col_pdfs.delete_one({"_id": ObjectId(delete_id)})
                
                # Auto re-index remaining PDFs
                await reindex_all_pdfs()
                
                await state.clear()
                await message.answer(
                    "🗑️ <b>PDF Deleted Successfully.</b>\n"
                    "📊 Indices automatically reorganized",
                    reply_markup=get_pdf_menu(),
                    parse_mode="HTML"
                )
                log_user_action(message.from_user, "Delete PDF", f"ID: {delete_id}")
            else:
                await state.clear()
                await message.answer("❌ Error: No PDFs to delete.", reply_markup=get_pdf_menu())
    else:
        await state.clear()
        await message.answer("❌ Cancelled.", reply_markup=get_pdf_menu())


@router.message(F.text == "💸 AFFILIATE")
async def affiliate_menu_handler(message: types.Message):
    if not await check_authorization(message, "affiliate_menu_handler", "can_add"):
        return
    await message.answer("💸 <b>AFFILIATE MANAGEMENT</b>", reply_markup=get_affiliate_menu(), parse_mode="HTML")


@router.message(F.text == "➕ ADD AFFILIATE")
async def start_add_affiliate(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "start_add_affiliate", "can_add"):
        return
    await state.set_state(AffiliateStates.waiting_for_pdf_selection)
    # Mode ensures we only show PDFs WITHOUT links
    await state.update_data(selection_mode="affiliate_add_select")
    await send_pdf_list_view(message, page=0, mode="affiliate_add_select")


@router.message(F.text == "✏️ EDIT AFFILIATE")
async def start_edit_affiliate(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "start_edit_affiliate", "can_add"):
        return
    await state.set_state(AffiliateStates.waiting_for_pdf_selection)
    # Mode ensures we only show PDFs WITH links
    await state.update_data(selection_mode="affiliate_edit_select")
    await send_pdf_list_view(message, page=0, mode="affiliate_edit_select")


@router.message(AffiliateStates.waiting_for_pdf_selection, ~F.text.startswith("/"))
async def process_affiliate_pdf_selection(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_affiliate_menu())
    
    # Catch Back Button Here too just in case state is active
    if message.text == "⬅️ BACK TO AFFILIATE MENU":
        await state.clear()
        return await message.answer("💸 <b>AFFILIATE MANAGEMENT</b>", reply_markup=get_affiliate_menu(), parse_mode="HTML")

    # Handle Pagination
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
         try:
            page = int(message.text.split()[-1]) - 1
            data = await state.get_data()
            mode = data.get('selection_mode', 'affiliate_add_select')
            await send_pdf_list_view(message, page=page, mode=mode)
            return
         except: pass

    # Parse input - support comma-separated values for bulk selection
    raw_input = message.text.strip()
    queries = [q.strip() for q in raw_input.split(",")]
    
    # Get current mode to determine selection method
    current_data = await state.get_data()
    selection_mode = current_data.get('selection_mode', 'affiliate_add_select')
    use_sequential = selection_mode == 'affiliate_edit_select'  # Edit uses sequential numbering
    
    # For sequential selection (edit mode), get all PDFs matching the filter first
    all_filtered_pdfs = []
    if use_sequential:
        query_filter = {"affiliate_link": {"$exists": True, "$ne": ""}}
        all_filtered_pdfs = list(col_pdfs.find(query_filter).sort("index", 1))
    
    # Find all matching PDFs and remove duplicates
    found_pdfs = []
    seen_ids = set()
    not_found = []
    
    for query in queries:
        if not query:
            continue
            
        pdf = None
        if query.isdigit():
            if use_sequential:
                # Sequential selection - 1 means first item in the filtered list
                idx = int(query) - 1
                if 0 <= idx < len(all_filtered_pdfs):
                    pdf = all_filtered_pdfs[idx]
            else:
                # Direct index selection
                pdf = col_pdfs.find_one({"index": int(query)})
        else:
            pdf = col_pdfs.find_one({"name": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
        
        if pdf:
            # Check for duplicates
            pdf_id = str(pdf["_id"])
            if pdf_id not in seen_ids:
                seen_ids.add(pdf_id)
                found_pdfs.append(pdf)
        else:
            not_found.append(query)
    
    # Handle no results
    if not found_pdfs:
        msg = "❌ <b>No PDFs Found</b>\n\n"
        if not_found:
            msg += "Not found:\n" + "\n".join(f"• `{q}`" for q in not_found)
        await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    
    # Store selected PDF IDs and names for bulk operation
    pdf_ids = [str(pdf["_id"]) for pdf in found_pdfs]
    pdf_names = [pdf["name"] for pdf in found_pdfs]
    
    # For single selection, also store singular fields for compatibility
    if len(found_pdfs) == 1:
        await state.update_data(
            pdf_id=pdf_ids[0],
            pdf_name=pdf_names[0],
            pdf_ids=pdf_ids,
            pdf_names=pdf_names,
            is_bulk=False,
            current_aff=found_pdfs[0].get("affiliate_link", "None")
        )
    else:
        await state.update_data(
            pdf_ids=pdf_ids,
            pdf_names=pdf_names,
            is_bulk=True
        )
    
    await state.set_state(AffiliateStates.waiting_for_link)
    
    # Build confirmation message
    if len(found_pdfs) > 1:
        msg = f"💸 <b>MULTIPLE PDFs SELECTED ({len(found_pdfs)})</b>\n\n"
        for idx, pdf in enumerate(found_pdfs, 1):
            msg += f"{idx}. `{pdf['index']}` - {pdf['name']}\n"
        
        if not_found:
            msg += f"\n⚠️ <b>Not Found ({len(not_found)}):</b>\n"
            msg += "\n".join(f"• `{q}`" for q in not_found[:5])
            if len(not_found) > 5:
                msg += f"\n...and {len(not_found) - 5} more"
        
        msg += "\n\n📝 <b>Enter affiliate link to apply to ALL selected PDFs:</b>"
    else:
        # Single selection
        pdf = found_pdfs[0]
        current_aff = pdf.get("affiliate_link", "None")
        msg = (
            f"💸 <b>SELECTED PDF:</b>\n`{pdf['index']}`. {pdf['name']}\n"
            f"Current Affiliate Link: `{current_aff}`\n\n"
            "📝 <b>Enter new affiliate link:</b>"
        )
    
    await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(AffiliateStates.waiting_for_link, ~F.text.startswith("/"))
async def process_affiliate_link(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_affiliate_menu())
    
    link = message.text.strip()
    data = await state.get_data()
    
    # Basic Validation
    if "http" not in link and "t.me" not in link:
        await message.answer("⚠️ Invalid Link. Please enter a valid URL.", reply_markup=get_cancel_keyboard())
        return
    
    from bson.objectid import ObjectId
    
    # Check if bulk operation
    is_bulk = data.get('is_bulk', False)
    pdf_ids = data.get('pdf_ids', [])
    
    if is_bulk and pdf_ids:
        # Bulk assignment - apply same link to all PDFs
        object_ids = [ObjectId(id_str) for id_str in pdf_ids]
        result = col_pdfs.update_many(
            {"_id": {"$in": object_ids}},
            {"$set": {"affiliate_link": link}}
        )
        
        updated_count = result.modified_count
        _ = data.get('pdf_names', [])
        
        await state.clear()
        await message.answer(
            f"✅ <b>Bulk Affiliate Link Assignment Complete!</b>\n\n"
            f"📊 Successfully set affiliate link for <b>{updated_count} PDF(s)</b>\n"
            f"🔗 Link: `{link}`",
            reply_markup=get_affiliate_menu(),
            parse_mode="HTML"
        )
        
        # Log action
        log_user_action(message.from_user, "Bulk Add Affiliate", f"Set link for {updated_count} PDFs")
    else:
        # Single PDF assignment
        pdf_id = data.get('pdf_id')
        pdf_name = data.get('pdf_name', 'Unknown')
        
        # Check if same as current (only for single)
        current_aff = data.get('current_aff')
        if current_aff and link == current_aff:
            await message.answer(
                "⚠️ <b>Same Link!</b>\nYou entered the exact same affiliate link.\nPlease enter a different link:",
                reply_markup=get_cancel_keyboard(),
                parse_mode="HTML"
            )
            return
        
        col_pdfs.update_one(
            {"_id": ObjectId(pdf_id)},
            {"$set": {"affiliate_link": link}}
        )
        
        await state.clear()
        await message.answer(
            f"✅ <b>Affiliate Link Set for {pdf_name}!</b>",
            reply_markup=get_affiliate_menu(),
            parse_mode="HTML"
        )


@router.message(F.text == "📋 LIST AFFILIATE")
async def list_affiliates_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "List Affiliates", "can_list"):
        return
    await state.set_state(AffiliateStates.viewing_list)
    await send_pdf_list_view(message, page=0, mode="list_affiliate")


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_AFF") or m.text.startswith("➡️ NEXT_AFF")))
async def affiliate_pagination_handler(message: types.Message):
    try:
        page_str = message.text.split()[-1]
        page = int(page_str) - 1
        await send_pdf_list_view(message, page=page, mode="list_affiliate")
    except:
        await send_pdf_list_view(message, page=0, mode="list_affiliate")


@router.message(F.text == "⬅️ BACK TO AFFILIATE MENU")
async def back_to_affiliate_menu(message: types.Message, state: FSMContext):
    await state.clear() # Clear any lingering state
    await message.answer("💸 <b>AFFILIATE MANAGEMENT</b>", reply_markup=get_affiliate_menu(), parse_mode="HTML")


@router.message(F.text == "🗑️ DELETE AFFILIATE")
async def start_delete_aff(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete Affiliate", "can_add"):
        return
    await state.set_state(AffiliateDeleteStates.waiting_for_selection)
    await send_pdf_list_view(message, page=0, mode="affiliate_delete")


@router.message(AffiliateDeleteStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_aff_delete_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_affiliate_menu())
        
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
         try:
            page = int(message.text.split()[-1]) - 1
            await send_pdf_list_view(message, page=page, mode="affiliate_delete")
            return
         except: pass

    # Parse input - support comma-separated values for bulk deletion
    raw_input = message.text.strip()
    queries = [q.strip() for q in raw_input.split(",")]
    
    # Get all PDFs with affiliate links for sequential selection
    query_filter = {"affiliate_link": {"$exists": True, "$ne": ""}}
    all_filtered_pdfs = list(col_pdfs.find(query_filter).sort("index", 1))
    
    # Find all matching PDFs and remove duplicates
    found_pdfs = []
    seen_ids = set()
    not_found = []
    
    for query in queries:
        if not query:
            continue
            
        pdf = None
        if query.isdigit():
            # Sequential selection - 1 means first item in the filtered list
            idx = int(query) - 1
            if 0 <= idx < len(all_filtered_pdfs):
                pdf = all_filtered_pdfs[idx]
        else:
            pdf = col_pdfs.find_one({"name": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
        
        if pdf and pdf.get("affiliate_link"):
            # Check for duplicates
            pdf_id = str(pdf["_id"])
            if pdf_id not in seen_ids:
                seen_ids.add(pdf_id)
                found_pdfs.append(pdf)
        else:
            not_found.append(query)
    
    # Handle no results
    if not found_pdfs:
        msg = "❌ <b>No PDFs Found</b>\n\n"
        if not_found:
            msg += "Not found or no affiliate link:\n" + "\n".join(f"• `{q}`" for q in not_found)
        await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    
    # Store selected PDF IDs and names
    pdf_ids = [str(pdf["_id"]) for pdf in found_pdfs]
    pdf_names = [pdf["name"] for pdf in found_pdfs]
    
    # Store for both bulk and single
    if len(found_pdfs) == 1:
        await state.update_data(
            pdf_id=pdf_ids[0],
            pdf_name=pdf_names[0],
            pdf_ids=pdf_ids,
            pdf_names=pdf_names,
            is_bulk=False
        )
    else:
        await state.update_data(
            pdf_ids=pdf_ids,
            pdf_names=pdf_names,
            is_bulk=True
        )
    
    # Build confirmation message
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    await state.set_state(AffiliateDeleteStates.waiting_for_confirm)
    
    if len(found_pdfs) > 1:
        msg = "⚠️ <b>CONFIRM BULK AFFILIATE DELETE</b>\n\n"
        msg += f"📊 <b>Total to delete: {len(found_pdfs)} affiliate link(s)</b>\n\n"
        for idx, pdf in enumerate(found_pdfs, 1):
            msg += f"{idx}. `{pdf['index']}` - {pdf['name']}\n"
        
        if not_found:
            msg += f"\n⚠️ <b>Not Found ({len(not_found)}):</b>\n"
            msg += "\n".join(f"• `{q}`" for q in not_found[:5])
            if len(not_found) > 5:
                msg += f"\n...and {len(not_found) - 5} more"
        
        msg += "\n\n❓ Remove affiliate links from all selected PDFs?"
    else:
        pdf = found_pdfs[0]
        msg = f"⚠️ Remove Affiliate Link from <b>{_html.escape(str(pdf['name']))}</b>?"
    
    await message.answer(msg, reply_markup=kb, parse_mode="HTML")


@router.message(AffiliateDeleteStates.waiting_for_confirm, ~F.text.startswith("/"))
async def process_aff_delete_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ CONFIRM DELETE":
        data = await state.get_data()
        from bson.objectid import ObjectId
        
        # Check if bulk delete
        is_bulk = data.get('is_bulk', False)
        pdf_ids = data.get('pdf_ids', [])
        
        if is_bulk and pdf_ids:
            # Bulk delete - remove affiliate links from multiple PDFs
            object_ids = [ObjectId(id_str) for id_str in pdf_ids]
            result = col_pdfs.update_many(
                {"_id": {"$in": object_ids}},
                {"$unset": {"affiliate_link": ""}}
            )
            
            deleted_count = result.modified_count
            
            await state.clear()
            await message.answer(
                f"🗑️ <b>Bulk Affiliate Delete Complete!</b>\n\n"
                f"✅ Removed affiliate links from <b>{deleted_count} PDF(s)</b>",
                reply_markup=get_affiliate_menu(),
                parse_mode="HTML"
            )
            
            # Log action
            log_user_action(message.from_user, "Bulk Delete Affiliate", f"Removed {deleted_count} affiliate links")
        else:
            # Single delete
            pdf_id = data.get('pdf_id')
            pdf_name = data.get('pdf_name', 'PDF')
            
            col_pdfs.update_one(
                {"_id": ObjectId(pdf_id)},
                {"$unset": {"affiliate_link": ""}}
            )
            
            await state.clear()
            await message.answer(
                f"🗑️ Affiliate Link Removed from <b>{pdf_name}</b>.",
                reply_markup=get_affiliate_menu(),
                parse_mode="HTML"
            )
    else:
        await state.clear()
        await message.answer("❌ Cancelled", reply_markup=get_affiliate_menu())


@router.message(F.text == "🔑 CODE")
async def code_menu_handler(message: types.Message):
    if not await check_authorization(message, "Code Menu", "can_add"):
        return
    await message.answer("🔑 <b>CODE MANAGEMENT</b>", reply_markup=get_code_menu(), parse_mode="HTML")


@router.message(F.text == "✏️ EDIT CODE")
async def start_edit_msa_code(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Edit Code", "can_add"):
        return
    await state.set_state(MSACodeEditStates.waiting_for_selection)
    await send_pdf_list_view(message, page=0, mode="msa_edit_select")


@router.message(MSACodeEditStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_msa_edit_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_code_menu())
        
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_pdf_list_view(message, page=page, mode="msa_edit_select")
            return
        except: pass

    query = message.text
    pdf = None
    if query.isdigit():
        pdf = col_pdfs.find_one({"index": int(query)})
    else:
        pdf = col_pdfs.find_one({"name": {"$regex": re.escape(query), "$options": "i"}})
    
    if not pdf:
        await message.answer("❌ PDF Not Found.", reply_markup=get_cancel_keyboard())
        return

    # Ensure it has an MSA code
    if not pdf.get("msa_code"):
        await message.answer("⚠️ This PDF does not have an MSA Code.\nUse Add instead.", reply_markup=get_cancel_keyboard())
        return

    await state.update_data(pdf_id=str(pdf["_id"]), pdf_name=pdf["name"], old_code=pdf["msa_code"])
    
    await state.set_state(MSACodeEditStates.waiting_for_new_code)
    await message.answer(
        f"✏️ <b>EDITING MSA CODE</b>\n"
        f"📄 PDF: {pdf['name']}\n"
        f"🔑 Current Code: `{pdf['msa_code']}`\n\n"
        "⌨️ <b>Enter New MSA Code</b> (Format: MSA1234):",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(MSACodeEditStates.waiting_for_new_code, ~F.text.startswith("/"))
async def process_msa_edit_new_code(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_code_menu())
    
    code = message.text.strip().upper()
    
    # Validate format
    is_valid, error_msg = validate_msa_code(code)
    if not is_valid:
        await message.answer(error_msg, reply_markup=get_cancel_keyboard())
        return
    
    # Check if same as current
    data = await state.get_data()
    if code == data['old_code']:
        await message.answer("⚠️ <b>Same Code!</b>\nYou entered the exact same MSA code.\nPlease enter a different code:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return

    # Check for duplicates (exclude current PDF)
    conflict_pdf = is_msa_code_duplicate(code, exclude_pdf_id=data['pdf_id'])
    if conflict_pdf:
        clean_name = conflict_pdf['name'].replace('<', '&lt;').replace('>', '&gt;')
        await message.answer(f"⚠️ <b>MSA Code Already Exists!</b>\nUsed by:\n🆔 Index: <code>{conflict_pdf['index']}</code>\n📄 Name: <code>{clean_name}</code>\n\nPlease enter a unique code.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return

    from bson.objectid import ObjectId
    
    try:
        col_pdfs.update_one(
            {"_id": ObjectId(data['pdf_id'])},
            {"$set": {"msa_code": code}}
        )
    except DuplicateKeyError:
        await message.answer(
            "⚠️ <b>MSA Code Already Exists.</b> Please enter a different code.",
            reply_markup=get_cancel_keyboard(),
            parse_mode="HTML"
        )
        return
    
    old_code = data['old_code']
    pdf_name = data['pdf_name']
    
    await state.clear()
    await message.answer(
        f"✅ <b>MSA Code Updated for {pdf_name}!</b>\n\n"
        f"🔴 Old Code: `{old_code}`\n"
        f"🟢 New Code: `{code}`",
        reply_markup=get_code_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🗑️ DELETE CODE")
async def start_delete_msa_code(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete Code", "can_add"):
        return
    await state.set_state(MSACodeDeleteStates.waiting_for_selection)
    await send_pdf_list_view(message, page=0, mode="msa_delete")


@router.message(MSACodeDeleteStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_msa_delete_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_code_menu())
        
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_pdf_list_view(message, page=page, mode="msa_delete")
            return
        except: pass

    query = message.text.strip()
    
    # Handle Bulk Selection (comma separated)
    queries = [q.strip() for q in query.split(",") if q.strip()]
    
    found_pdfs = []
    not_found = []
    no_code = []
    
    for q in queries:
        pdf_item = None
        if q.isdigit():
            pdf_item = col_pdfs.find_one({"index": int(q)})
        else:
            pdf_item = col_pdfs.find_one({"name": {"$regex": re.escape(q), "$options": "i"}})
            
        if not pdf_item:
            not_found.append(q)
            continue
            
        if not pdf_item.get("msa_code"):
            no_code.append(pdf_item['name'])
            continue
            
        # Check for duplicates in selection
        if not any(p['_id'] == pdf_item['_id'] for p in found_pdfs):
            found_pdfs.append(pdf_item)
    
    if not found_pdfs:
        error_msg = "❌ No valid PDFs with MSA Codes found."
        if not_found: error_msg += f"\nNot Found: {', '.join(not_found)}"
        if no_code: error_msg += f"\nNo Code: {', '.join(no_code)}"
        await message.answer(error_msg, reply_markup=get_cancel_keyboard())
        return

    # Store for confirmation
    pdf_ids = [str(p["_id"]) for p in found_pdfs]
    
    await state.update_data(
        pdf_ids=pdf_ids,
        is_bulk=len(pdf_ids) > 1
    )
    
    # Build Confirmation Message
    msg = "⚠️ <b>CONFIRM BULK DELETION</b> ⚠️\n\n" if len(pdf_ids) > 1 else "⚠️ <b>CONFIRM DELETION</b>\n\n"
    msg += "You are about to remove MSA Codes from:\n"
    
    for p in found_pdfs:
        msg += f"• `{p['index']}`. <b>{_html.escape(str(p['name']))}</b> (Code: `{p.get('msa_code', 'N/A')}`)\n"
        
    if not_found or no_code:
        msg += "\n⚠️ <b>SKIPPED ITEMS (Ignored):</b>\n"
        for q in not_found:
            msg += f"• `{q}`: Not Found\n"
        for name in no_code:
            msg += f"• `{name}`: No MSA Code assigned\n"
        
    msg += "\n<b>Are you sure?</b>"
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await state.set_state(MSACodeDeleteStates.waiting_for_confirm)
    await message.answer(msg, reply_markup=kb, parse_mode="HTML")


@router.message(MSACodeDeleteStates.waiting_for_confirm, ~F.text.startswith("/"))
async def process_msa_delete_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ CONFIRM DELETE":
        data = await state.get_data()
        pdf_ids = data.get('pdf_ids', [])
        _ = data.get('is_bulk', False)
        
        from bson.objectid import ObjectId
        
        # Perform Deletion
        if pdf_ids:
            object_ids = [ObjectId(pid) for pid in pdf_ids]
            result = col_pdfs.update_many(
                {"_id": {"$in": object_ids}},
                {"$unset": {"msa_code": ""}}
            )
            
            count = result.modified_count
            await state.clear()
            await message.answer(
                f"🗑️ <b>Deletion Complete</b>\nRemoved MSA Codes from {count} PDF(s).",
                reply_markup=get_code_menu(),
                parse_mode="HTML"
            )
        else:
            await state.clear()
            await message.answer("⚠️ No PDFs selected.", reply_markup=get_code_menu())
    else:
        await state.clear()
        await message.answer("❌ Cancelled", reply_markup=get_code_menu())


@router.message(F.text == "📋 LIST CODE")
async def list_msa_codes_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "List Code", "can_list"):
        return
    await state.set_state(MSACodeStates.viewing_list)
    await send_pdf_list_view(message, page=0, mode="list_msa")


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_MSA") or m.text.startswith("➡️ NEXT_MSA")))
async def msa_pagination_handler(message: types.Message):
    try:
        page_str = message.text.split()[-1]
        page = int(page_str) - 1
        await send_pdf_list_view(message, page=page, mode="list_msa")
    except:
        await send_pdf_list_view(message, page=0, mode="list_msa")


@router.message(F.text == "⬅️ BACK TO CODE MENU")
async def back_to_code_menu(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("🔑 <b>CODE MANAGEMENT</b>", reply_markup=get_code_menu(), parse_mode="HTML")


@router.message(F.text == "▶️ YT")
async def yt_menu_handler(message: types.Message):
    if not await check_authorization(message, "YT Menu", "can_add"):
        return
    await message.answer("▶️ <b>YT MANAGEMENT</b>", reply_markup=get_yt_menu(), parse_mode="HTML")


@router.message(F.text == "➕ ADD YT LINK")
async def start_add_yt(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Add YT", "can_add"):
        return
    await state.set_state(YTStates.waiting_for_pdf_selection)
    await send_pdf_list_view(message, page=0, mode="yt_add_select")


@router.message(YTStates.waiting_for_pdf_selection, ~F.text.startswith("/"))
async def process_yt_pdf_selection(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
    
    # Handle Pagination
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_pdf_list_view(message, page=page, mode="yt_add_select")
            return
        except: pass

    query = message.text
    pdf = None
    if query.isdigit():
        pdf = col_pdfs.find_one({"index": int(query)})
    else:
        pdf = col_pdfs.find_one({"name": {"$regex": re.escape(query), "$options": "i"}})
    
    if not pdf:
        await message.answer("❌ PDF Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return
    
    # Check if PDF already has YT data
    if pdf.get("yt_title") or pdf.get("yt_link"):
        await message.answer("⚠️ This PDF already has YT data.\nPlease add a new PDF first, or use Edit to modify.", reply_markup=get_cancel_keyboard())
        return

    # Store PDF info and ask for title
    await state.update_data(pdf_id=str(pdf["_id"]), pdf_name=pdf["name"])
    await state.set_state(YTStates.waiting_for_title)
    await message.answer(
        f"▶️ <b>Selected PDF:</b> {pdf['name']}\n\n"
        "⌨️ <b>Enter YouTube Video Title:</b>",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(YTStates.waiting_for_title, ~F.text.startswith("/"))
async def process_yt_title(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
    
    await state.update_data(yt_title=message.text.strip())
    
    # Check duplicate title
    conflict_pdf = is_yt_title_duplicate(message.text.strip())
    if conflict_pdf:
         await message.answer(f"⚠️ <b>YT Title Already Exists!</b>\nUsed by:\n🆔 Index: `{conflict_pdf['index']}`\n📄 Name: `{conflict_pdf['name']}`\n\nPlease enter a different title:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
         return

    await state.set_state(YTStates.waiting_for_link)
    await message.answer("🔗 <b>Enter YouTube Short Link:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(YTStates.waiting_for_link, ~F.text.startswith("/"))
async def process_yt_link(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
    
    # Basic validation
    link = message.text.strip()
    
    # Validation: Check duplicate YT link
    conflict_pdf = is_yt_link_duplicate(link)
    if conflict_pdf:
        await message.answer(f"⚠️ <b>YT Link Already Exists!</b>\nUsed by:\n🆔 Index: `{conflict_pdf['index']}`\n📄 Name: `{conflict_pdf['name']}`\n\nPlease enter a different link:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return

    if "http" not in link and "youtu" not in link:
        await message.answer("⚠️ <b>Invalid YouTube Link.</b> Try again:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
        
    data = await state.get_data()
    from bson.objectid import ObjectId
    
    col_pdfs.update_one(
        {"_id": ObjectId(data['pdf_id'])},
        {"$set": {"yt_title": data['yt_title'], "yt_link": link}}
    )
    
    await state.clear()
    await message.answer(
        f"✅ <b>YT Link added to {data['pdf_name']}!</b>\n\n"
        f"▶️ Title: {data['yt_title']}\n"
        f"🔗 Link: {link}",
        reply_markup=get_yt_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "✏️ EDIT YT LINK")
async def start_edit_yt(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Edit YT", "can_add"):
        return
    await state.set_state(YTEditStates.waiting_for_selection)
    await send_pdf_list_view(message, page=0, mode="yt_edit_select")


@router.message(YTEditStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_yt_edit_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
        
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_pdf_list_view(message, page=page, mode="yt_edit_select")
            return
        except: pass

    query = message.text
    pdf = None
    if query.isdigit():
        pdf = col_pdfs.find_one({"index": int(query)})
    else:
        pdf = col_pdfs.find_one({"name": {"$regex": re.escape(query), "$options": "i"}})
    
    if not pdf:
        await message.answer("❌ PDF Not Found.", reply_markup=get_cancel_keyboard())
        return

    # Ensure it has YT data
    if not pdf.get("yt_title"):
        await message.answer("⚠️ This PDF does not have YT data.\nUse Add instead.", reply_markup=get_cancel_keyboard())
        return

    await state.update_data(pdf_id=str(pdf["_id"]), pdf_name=pdf["name"])
    
    # Show Edit Options
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="▶️ EDIT TITLE"), KeyboardButton(text="🔗 EDIT LINK")],
        [KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await state.set_state(YTEditStates.waiting_for_field)
    current_title = pdf.get('yt_title', 'Not Set')
    current_link = pdf.get('yt_link', 'Not Set')
    await state.update_data(current_yt_title=current_title, current_yt_link=current_link) # Store for comparison

    await state.set_state(YTEditStates.waiting_for_field)
    await message.answer(
        f"▶️ <b>YT DATA FOR: {pdf['name']}</b>\n"
        f"Title: {current_title}\n"
        f"Link: {current_link}\n\n"
        "⬇️ <b>Select what to edit:</b>",
        reply_markup=kb,
        parse_mode="HTML",
        disable_web_page_preview=True
    )


@router.message(YTEditStates.waiting_for_field, ~F.text.startswith("/"))
async def process_yt_edit_field(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
    
    if message.text == "▶️ EDIT TITLE":
        await state.update_data(field="yt_title")
        await state.set_state(YTEditStates.waiting_for_value)
        await message.answer("⌨️ <b>Enter New Title:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    elif message.text == "🔗 EDIT LINK":
        await state.update_data(field="yt_link")
        await state.set_state(YTEditStates.waiting_for_value)
        await message.answer("⌨️ <b>Enter New Link:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    else:
        await message.answer("⚠️ Invalid Option.")


@router.message(YTEditStates.waiting_for_value, ~F.text.startswith("/"))
async def process_yt_edit_value(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
    
    data = await state.get_data()
    from bson.objectid import ObjectId
    new_value = message.text.strip()
    
    if data['field'] == "yt_link":
        pass # Allow same value update

        # Validation: Check duplicate YT link (exclude current PDF)
        conflict_pdf = is_yt_link_duplicate(new_value, exclude_id=data['pdf_id'])
        if conflict_pdf:
            await message.answer(f"⚠️ <b>YT Link Already Exists!</b>\nUsed by:\n🆔 Index: `{conflict_pdf['index']}`\n📄 Name: `{conflict_pdf['name']}`\n\nPlease enter a different link:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            return
            
        if "http" not in new_value and "youtu" not in new_value:
             await message.answer("⚠️ <b>Invalid YouTube Link.</b> Try again:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
             return

    elif data['field'] == "yt_title":
        pass # Allow same value update (no-op but good UX)

        # Validation: Check duplicate YT title (exclude current PDF)
        conflict_pdf = is_yt_title_duplicate(new_value, exclude_id=data['pdf_id'])
        if conflict_pdf:
            await message.answer(f"⚠️ <b>YT Title Already Exists!</b>\nUsed by:\n🆔 Index: `{conflict_pdf['index']}`\n📄 Name: `{conflict_pdf['name']}`\n\nPlease enter a different title:", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            return

    col_pdfs.update_one(
        {"_id": ObjectId(data['pdf_id'])},
        {"$set": {data['field']: new_value}}
    )
    
    await state.clear()
    field_name = "Title" if data['field'] == "yt_title" else "Link"
    await message.answer(f"✅ <b>YT {field_name} Updated for {data['pdf_name']}!</b>", reply_markup=get_yt_menu(), parse_mode="HTML")


@router.message(F.text == "🗑️ DELETE YT LINK")
async def start_delete_yt(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "start_delete_yt", "can_add"):
        return
    await state.set_state(YTDeleteStates.waiting_for_selection)
    await send_pdf_list_view(message, page=0, mode="yt_delete")


@router.message(YTDeleteStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_yt_delete_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_yt_menu())
        
    if message.text.startswith("⬅️ PREV") or message.text.startswith("➡️ NEXT"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_pdf_list_view(message, page=page, mode="yt_delete")
            return
        except: pass

    query = message.text.strip()
    
    # Handle Bulk Selection (comma separated)
    # RESOLVE SEQUENTIAL IDs (1, 2, 3...) to Actual PDFs in the "YT List"
    
    # 1. Fetch ALL PDFs that have YT data, sorted by index (same order as the view)
    yt_pdfs = list(col_pdfs.find({"yt_title": {"$exists": True, "$ne": ""}}).sort("index", 1))
    
    queries = [q.strip() for q in query.split(",") if q.strip()]
    
    found_pdfs = []
    not_found = []
    
    for q in queries:
        if q.isdigit():
            # Treat as SEQUENTIAL ID (1-based index in the list)
            seq_idx = int(q) - 1
            if 0 <= seq_idx < len(yt_pdfs):
                found_pdfs.append(yt_pdfs[seq_idx])
            else:
                not_found.append(q)
        else:
            # Fallback: Try regex search by name if not a digit? 
            # Or strict sequential? User asked for "1, 2, 3" which implies sequential.
            # Let's keep name match as backup but prioritize sequential
            matched_by_name = [p for p in yt_pdfs if q.lower() in p['name'].lower()]
            if matched_by_name:
                found_pdfs.extend(matched_by_name)
            else:
                not_found.append(q)

    # Remove duplicates
    unique_found = []
    seen_ids = set()
    for p in found_pdfs:
        if p['_id'] not in seen_ids:
            unique_found.append(p)
            seen_ids.add(p['_id'])
    found_pdfs = unique_found
    
    if not found_pdfs:
        error_msg = "❌ No valid PDFs selected."
        if not_found: error_msg += f"\nNot Found (in YT list): {', '.join(not_found)}"
        await message.answer(error_msg, reply_markup=get_cancel_keyboard())
        return

    # Store for confirmation
    pdf_ids = [str(p["_id"]) for p in found_pdfs]
    
    await state.update_data(
        pdf_ids=pdf_ids,
        is_bulk=len(pdf_ids) > 1
    )
    
    # Build Confirmation Message
    msg = "⚠️ <b>CONFIRM BULK DELETION</b> ⚠️\n\n" if len(pdf_ids) > 1 else "⚠️ <b>CONFIRM DELETION</b>\n\n"
    msg += "You are about to remove YT Data from:\n"
    
    for p in found_pdfs:
        # Show both sequential position? No, show actual Name and Title
        msg += f"• <b>{_html.escape(str(p['name']))}</b> (YT: {p.get('yt_title', 'N/A')})\n"
        
    if not_found:
        msg += "\n⚠️ <b>SKIPPED ITEMS (Ignored):</b>\n"
        for q in not_found:
            msg += f"• `{q}`: Not valid sequential ID\n"
        
    msg += "\n<b>Are you sure?</b>"
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    
    await state.set_state(YTDeleteStates.waiting_for_confirm)
    await message.answer(msg, reply_markup=kb, parse_mode="HTML")


@router.message(YTDeleteStates.waiting_for_confirm, ~F.text.startswith("/"))
async def process_yt_delete_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ CONFIRM DELETE":
        data = await state.get_data()
        pdf_ids = data.get('pdf_ids', [])
        
        from bson.objectid import ObjectId
        
        # Perform Deletion
        if pdf_ids:
            object_ids = [ObjectId(pid) for pid in pdf_ids]
            result = col_pdfs.update_many(
                {"_id": {"$in": object_ids}},
                {"$unset": {"yt_title": "", "yt_link": ""}}
            )
            
            count = result.modified_count
            await state.clear()
            await message.answer(
                f"🗑️ <b>Deletion Complete</b>\nRemoved YT Data from {count} PDF(s).",
                reply_markup=get_yt_menu(),
                parse_mode="HTML"
            )
        else:
            await state.clear()
            await message.answer("⚠️ No PDFs selected.", reply_markup=get_yt_menu())
    else:
        await state.clear()
        await message.answer("❌ Cancelled", reply_markup=get_yt_menu())


@router.message(F.text == "📋 LIST YT LINK")
async def list_yt_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "list_yt_handler", "can_list"):
        return
    await state.set_state(YTStates.viewing_list)
    await send_pdf_list_view(message, page=0, mode="list_yt")


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_YT") or m.text.startswith("➡️ NEXT_YT")))
async def yt_pagination_handler(message: types.Message):
    try:
        page_str = message.text.split()[-1]
        page = int(page_str) - 1
        await send_pdf_list_view(message, page=page, mode="list_yt")
    except:
        await send_pdf_list_view(message, page=0, mode="list_yt")


@router.message(F.text == "⬅️ BACK TO YT MENU")
async def back_to_yt_menu(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("▶️ <b>YT MANAGEMENT</b>", reply_markup=get_yt_menu(), parse_mode="HTML")


@router.message(F.text == "🔗 LINKS")
async def links_menu_handler(message: types.Message):
    if not await check_authorization(message, "Links Menu", "can_list"):
        return
    await message.answer("🔗 <b>DEEP LINKS MANAGER</b>\nSelect a category to generate links:", reply_markup=get_links_menu(), parse_mode="HTML")


@router.message(F.text == "🏠 HOME YT")
async def home_yt_handler(message: types.Message):
    if not await check_authorization(message, "Home YT Link", "can_list"):
        return
    code = await get_home_yt_code()
    username = BOT_USERNAME
    
    dash_url = os.getenv("DASHBOARD_URL", "https://cc-svu3.onrender.com")
    base_link = f"{dash_url.rstrip('/')}/tg?start=" if dash_url else f"https://t.me/{username}?start="
    link = f"{base_link}{code}_YTCODE"
    
    text = (
        "🏠 <b>HOME YT LINK</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🔗 Link: <code>{link}</code>\n"
        f"🔑 Code: <code>{code}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        " This link is permanent and unique."
    )
    await message.answer(text, parse_mode="HTML")


@router.message(F.text == "📸 IG CC")
async def ig_cc_links_handler(message: types.Message, state: FSMContext = None, page=0):
    if not await check_authorization(message, "IG CC Links", "can_list"):
        return
    limit = 5
    skip = page * limit
    
    if state:
        await state.set_state(IGLinkStates.viewing)
        await state.update_data(ig_page=page)

    try:
        total = col_ig_content.count_documents({})
    except Exception as db_err:
        logger.error(f"Database query failed in IG CC links: {db_err}")
        await message.answer(
            f"⚠️ Database error: {str(db_err)[:100]}\n\nPlease try again.",
            reply_markup=get_links_menu()
        )
        return
    
    if total == 0:
        # 🔍 DIAGNOSTIC: Check if data exists
        debug_msg = "⚠️ No IG CC Content found.\n\n"
        debug_msg += f"📊 Database: {db.name}\n"
        debug_msg += "📋 Collection: bot3_ig_content\n"
        debug_msg += f"🔢 Count: {total}\n\n"
        debug_msg += "🔧 Attempting recovery...\n"
        logger.warning(f"[BOT3] IG CC collection empty: {debug_msg}")
        
        # Attempt recovery
        success, _, recovered_ig_count = await attempt_db_recovery()
        if success and recovered_ig_count > 0:
            debug_msg += f"✅ Recovery successful! {recovered_ig_count} IG items available.\n"
            debug_msg += "Please try the command again."
            await message.answer(debug_msg, reply_markup=get_links_menu())
            return
        else:
            debug_msg += "❌ Recovery failed or no data found.\n"
            debug_msg += "Please contact support or restart the bot."
            await message.answer(debug_msg, reply_markup=get_links_menu())
            return
    
    contents = list(col_ig_content.find().sort("cc_number", 1).skip(skip).limit(limit))
    total_pages = max(1, ((total - 1) // limit) + 1)

    text = f"📸 <b>IG CC LINKS</b> (Page {page+1} / {total_pages})\n"
    text += "━━━━━━━━━━━━━━━━━━━━\n"
    text += f"💡 <i>Type any Index (1-{total}), CC Code (e.g. CC1), or Keyword to get that specific link instantly!</i>\n"
    text += "━━━━━━━━━━━━━━━━━━━━\n\n"
    username = BOT_USERNAME
    
    for idx, content in enumerate(contents, start=1):
        display_num = skip + idx
        # Ensure Code
        content = await ensure_ig_cc_code(content)
        code = content['start_code']
        cc_code = content['cc_code']
        raw_name = content.get('name', 'Unnamed')
        title_snippet = raw_name.split('\n')[0][:35]
        
        dash_url = os.getenv("DASHBOARD_URL", "https://cc-svu3.onrender.com")
        base_link = f"{dash_url.rstrip('/')}/tg?start=" if dash_url else f"https://t.me/{username}?start="
        link = f"{base_link}{code}_igcc_{cc_code}"
        
        text += (
            f"🆔 <b>#{display_num} • {cc_code}</b> — {_html.escape(title_snippet)}\n"
            f"🔗 <code>{link}</code>\n"
            f"🔑 Start Code: <code>{code}</code>\n"
            "────────────────────\n"
        )
    
    # Pagination Buttons
    buttons = []
    if page > 0: buttons.append(KeyboardButton(text=f"⬅️ PREV_IGLINK {page}"))
    if (skip + limit) < total: buttons.append(KeyboardButton(text=f"➡️ NEXT_IGLINK {page+2}"))
    
    keyboard = []
    if buttons: keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="⬅️ BACK TO LINKS MENU")])
    
    await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML", disable_web_page_preview=True)


@router.message(F.text == "⬅️ BACK TO LINKS MENU")
async def back_to_links_menu(message: types.Message, state: FSMContext = None):
    if state:
        await state.clear()
    await message.answer("🔗 <b>DEEP LINKS MANAGER</b>", reply_markup=get_links_menu(), parse_mode="HTML")


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_IGLINK") or m.text.startswith("➡️ NEXT_IGLINK")))
async def ig_link_pagination(message: types.Message, state: FSMContext = None):
    try:
        page = int(message.text.split()[-1]) - 1
        await ig_cc_links_handler(message, state=state, page=page)
    except:
        await message.answer("❌ Error navigating.")


@router.message(IGLinkStates.viewing, ~F.text.startswith("/"))
async def process_ig_link_search(message: types.Message, state: FSMContext):
    """Handler for typing a specific link, CC code, index, or keyword while browsing IG deep links."""
    raw_text = (message.text or "").strip()
    if raw_text in ("⬅️ BACK TO LINKS MENU", "❌ CANCEL", "⬅️ BACK"):
        await state.clear()
        return await message.answer("🔗 <b>DEEP LINKS MANAGER</b>", reply_markup=get_links_menu(), parse_mode="HTML")

    if raw_text.startswith("⬅️ PREV_IGLINK") or raw_text.startswith("➡️ NEXT_IGLINK"):
        try:
            page = int(raw_text.split()[-1]) - 1
            return await ig_cc_links_handler(message, state=state, page=page)
        except Exception:
            return await ig_cc_links_handler(message, state=state, page=0)

    all_contents = list(col_ig_content.find().sort("cc_number", 1))
    total = len(all_contents)

    # Current page for keyboard retention
    data = await state.get_data()
    page = data.get("ig_page", 0)
    skip = page * 5
    buttons = []
    if page > 0: buttons.append(KeyboardButton(text=f"⬅️ PREV_IGLINK {page}"))
    if (skip + 5) < total: buttons.append(KeyboardButton(text=f"➡️ NEXT_IGLINK {page+2}"))
    keyboard = []
    if buttons: keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="⬅️ BACK TO LINKS MENU")])
    reply_kb = ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

    tokens = parse_multi_selection_tokens(raw_text, max_items=15)
    matched: list[tuple[int, dict]] = []
    not_found: list[str] = []

    for query in tokens:
        content = None
        if query.isdigit():
            val = int(query)
            content = next((c for c in all_contents if c.get("cc_number") == val), None)
            if not content and 0 < val <= total:
                content = all_contents[val - 1]
        if not content:
            m = re.match(r"^CC0*(\d+)$", query, re.IGNORECASE)
            if m:
                num = int(m.group(1))
                content = next((c for c in all_contents if c.get("cc_number") == num or c.get("cc_code", "").upper() == f"CC{num}"), None)
            if not content:
                content = col_ig_content.find_one({"cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
        if not content:
            clean_code = query
            if "_igcc_" in query:
                clean_code = query.split("_igcc_")[0].split("start=")[-1]
            content = col_ig_content.find_one({"start_code": clean_code})
        if not content:
            content = col_ig_content.find_one({"name": {"$regex": re.escape(query), "$options": "i"}})

        if content:
            display_index = next((i + 1 for i, c in enumerate(all_contents) if c.get("_id") == content.get("_id")), content.get("cc_number", "?"))
            matched.append((display_index, content))
        else:
            not_found.append(query)

    if not matched:
        await message.answer(
            f"❌ <b>No IG content found for:</b> <code>{_html.escape(raw_text)}</code>\n\n"
            f"💡 <i>Tip: Type one or multiple indexes (e.g. <code>1, 2, 3</code> or <code>1-3</code>), CC Codes (<code>CC1, CC2</code>), or a title keyword.</i>",
            reply_markup=reply_kb,
            parse_mode="HTML"
        )
        return

    dash_url = os.getenv("DASHBOARD_URL", "https://cc-svu3.onrender.com")
    username = BOT_USERNAME
    base_link = f"{dash_url.rstrip('/')}/tg?start=" if dash_url else f"https://t.me/{username}?start="

    for idx_i, (display_index, content) in enumerate(matched):
        content = await ensure_ig_cc_code(content)
        code = content.get("start_code", "")
        cc_code = content.get("cc_code", "")
        raw_name = content.get("name", "Unnamed")
        first_line = raw_name.split("\n")[0][:80]
        link = f"{base_link}{code}_igcc_{cc_code}"
        aff_line = f"\n💸 <b>Affiliate Link:</b> {content.get('affiliate_link')}" if content.get("affiliate_link") else ""
        created_str = safe_format_date(content.get("created_at"), "%b %d, %Y  %I:%M %p", "Unknown")

        resp = (
            f"📸 <b>SPECIFIC IG LINK FOUND</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 <b>#{display_index} • {cc_code}</b>\n"
            f"📝 <b>Title:</b> {_html.escape(first_line)}\n\n"
            f"🔗 <b>Deep Link (Click to Copy):</b>\n"
            f"<code>{link}</code>\n\n"
            f"🔑 Start Code: <code>{code}</code>\n"
            f"📊 Clicks: <code>{content.get('ig_cc_clicks', 0)}</code>"
            f"{aff_line}\n"
            f"📅 Added: <code>{created_str}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━"
        )
        if idx_i == len(matched) - 1:
            resp += "\n💡 <i>Type one or more indexes (e.g. 1, 2, 3) or CC codes anytime:</i>"
        await message.answer(resp, reply_markup=reply_kb, parse_mode="HTML", disable_web_page_preview=True)

    if not_found:
        await message.answer(f"⚠️ Not found: <code>{_html.escape(', '.join(not_found))}</code>", reply_markup=reply_kb, parse_mode="HTML")


@router.message(F.text == "📑 ALL PDF")
async def all_pdf_links_handler(message: types.Message, page=0):
    # Check authorization - must send response before returning
    if not await check_authorization(message, "All PDF Links", "can_list"):
        return  # check_authorization sends error message itself
    
    limit = 8
    skip = page * limit

    # Verify database connection before querying
    try:
        total = col_pdfs.count_documents({})
    except Exception as db_err:
        logger.error(f"Database query failed in all_pdf_links_handler: {db_err}")
        await message.answer(
            f"⚠️ Database error: {str(db_err)[:100]}\n\nPlease try again.",
            reply_markup=get_links_menu()
        )
        return
        
    if total == 0:
        # 🔍 DIAGNOSTIC: Check if data exists at all
        debug_msg = "⚠️ No PDFs found in collection.\n\n"
        debug_msg += f"📊 Database: {db.name}\n"
        debug_msg += "📋 Collection: bot3_pdfs\n"
        debug_msg += f"🔢 Count: {total}\n\n"
        debug_msg += "🔧 Attempting recovery...\n"
        logger.warning(f"[BOT3] PDF collection empty: {debug_msg}")
        
        # Attempt recovery
        success, recovered_pdf_count, _ = await attempt_db_recovery()
        if success and recovered_pdf_count > 0:
            debug_msg += f"✅ Recovery successful! {recovered_pdf_count} PDFs available.\n"
            debug_msg += "Please try the command again."
            await message.answer(debug_msg, reply_markup=get_links_menu())
            return
        else:
            debug_msg += "❌ Recovery failed or no data found.\n"
            debug_msg += "Please contact support or restart the bot."
            await message.answer(debug_msg, reply_markup=get_links_menu())
            return

    pdfs = list(col_pdfs.find().sort("index", 1).skip(skip).limit(limit))

    if not pdfs and page > 0:
        await message.answer("⚠️ End of list.", reply_markup=get_links_menu())
        return

    username = BOT_USERNAME

    entries = []
    ready_count = 0
    for pdf in pdfs:
        idx = pdf.get("index", "?")
        raw_name = pdf.get("name") or "Unnamed"
        safe_name = _html.escape(raw_name)

        has_pdf_link = bool((pdf.get("link") or "").strip())
        has_affiliate = bool((pdf.get("affiliate_link") or "").strip())

        msa_code = ""
        msa_ready = False
        try:
            msa_code = await ensure_pdf_msa_code(pdf)
            msa_ready = bool(msa_code)
        except Exception:
            msa_ready = False

        block = f"🆔 <b>{idx}.</b> <b>{safe_name}</b>\n"

        if has_pdf_link and has_affiliate and msa_ready:
            # Generate deep links only for fully configured PDFs.
            pdf = await ensure_pdf_codes(pdf)

            sanitized_name = re.sub(r'[^a-zA-Z0-9]', '_', raw_name or "unknown")
            sanitized_name = re.sub(r'_+', '_', sanitized_name).strip('_') or "unknown"

            ig_code = pdf["ig_start_code"]
            yt_code = pdf["yt_start_code"]

            dash_url = os.getenv("DASHBOARD_URL", "https://cc-svu3.onrender.com")
            base_link = f"{dash_url.rstrip('/')}/tg?start=" if dash_url else f"https://t.me/{username}?start="
            ig_link = f"{base_link}{ig_code}_ig_{sanitized_name}"
            yt_link = f"{base_link}{yt_code}_yt_{sanitized_name}"

            block += (
                f"📸 <b>IG Link</b>: <code>{ig_link}</code>\n"
                f"   └ 🎟️ <code>{ig_code}</code>\n"
                f"▶️ <b>YT Link</b>: <code>{yt_link}</code>\n"
                f"   └ 🎟️ <code>{yt_code}</code>\n"
                f"🔑 <b>MSA Code</b>: <code>{_html.escape(msa_code)}</code>\n"
            )
            ready_count += 1
        else:
            missing = []
            if not has_pdf_link:
                missing.append("PDF link")
            if not has_affiliate:
                missing.append("Affiliate link")
            if not msa_ready:
                missing.append("MSA code")

            block += "⚠️ <b>Link generation blocked</b>\n"
            block += "🧩 <b>Missing:</b>\n"
            for item in missing:
                block += f"• {item}\n"

            block += "✅ <b>Needed to generate this PDF link:</b>\n"
            if not has_pdf_link:
                block += "• Add PDF link in ➕ ADD → ➕ ADD PDF\n"
            if not has_affiliate:
                block += "• Add affiliate in ➕ ADD → 💸 AFFILIATE → ➕ ADD AFFILIATE\n"
            if not msa_ready:
                block += "• Retry add/edit flow so system can allocate a valid MSA code\n"

            if msa_ready and not has_affiliate:
                block += "🔒 <b>MSA Code Status:</b> Generated and locked until affiliate link is added.\n"
            elif msa_ready:
                block += "🔒 <b>MSA Code Status:</b> Generated (hidden while link requirements are incomplete).\n"
            else:
                block += "ℹ️ <b>MSA Code Status:</b> Allocation pending/fix required.\n"

        block += "────────────────────\n"
        entries.append(block)

    page_total = len(pdfs)
    blocked_count = page_total - ready_count
    header = (
        f"📑 <b>ALL PDF LINKS</b> (Page {page+1} / {((total-1)//limit)+1})\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ Ready: <b>{ready_count}</b> | ⚠️ Blocked: <b>{blocked_count}</b>\n\n"
    )

    # Pagination nav keyboard
    buttons = []
    if page > 0:
        buttons.append(KeyboardButton(text=f"⬅️ PREV_PDFLINK {page}"))
    if (skip + limit) < total:
        buttons.append(KeyboardButton(text=f"➡️ NEXT_PDFLINK {page+2}"))
    nav_keyboard = []
    if buttons:
        nav_keyboard.append(buttons)
    nav_keyboard.append([KeyboardButton(text="⬅️ BACK TO LINKS MENU")])
    reply_kb = ReplyKeyboardMarkup(keyboard=nav_keyboard, resize_keyboard=True)

    # Build pages — auto-split if a batch overflows Telegram's 4096-char limit
    MAX_CHARS = 3800
    pages_out = []
    current_text = header
    for entry in entries:
        if len(current_text) + len(entry) > MAX_CHARS:
            pages_out.append(current_text)
            current_text = entry
        else:
            current_text += entry
    pages_out.append(current_text)

    for i, part in enumerate(pages_out):
        kb = reply_kb if i == len(pages_out) - 1 else None
        await message.answer(part, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_PDFLINK") or m.text.startswith("➡️ NEXT_PDFLINK")))
async def pdf_link_pagination(message: types.Message):
    try:
        page = int(message.text.split()[-1]) - 1
        await all_pdf_links_handler(message, page=page)
    except Exception:
        await message.answer("❌ Error navigating.")


@router.message(F.text == "📸 IGCC")
@router.message(F.text == "📸 IG")
async def ig_menu_handler(message: types.Message):
    if not await check_authorization(message, "IG Menu", "can_add"):
        return
    await message.answer("📸 <b>IG MANAGEMENT</b>", reply_markup=get_ig_menu(), parse_mode="HTML")


@router.message(F.text == "➕ ADD IG")
async def start_add_ig(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Add IG", "can_add"):
        return
    await state.set_state(IGStates.waiting_for_content_name)
    await message.answer("📝 <b>Enter IG Content:</b>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(IGStates.waiting_for_content_name, ~F.text.startswith("/"))
async def process_ig_content_name(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_menu())
    
    content_name = message.text.strip()
    
    # Check for duplicate name
    if is_ig_name_duplicate(content_name):
        await message.answer("⚠️ <b>Content name already exists!</b>\nPlease use a different name.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    
    # Auto-generate CC code
    cc_code, cc_number = get_next_cc_code()
    
    # Save to database
    doc = {
        "cc_code": cc_code,
        "cc_number": cc_number,
        "name": content_name,
        "created_at": now_local(),
        # Initialize click tracking field
        "ig_cc_clicks": 0,
        "last_ig_cc_click": None,
        "credit_points": 25  # MSA Credits awarded to vault members on first claim
    }
    col_ig_content.insert_one(doc)
    
    await state.clear()
    await message.answer(
        f"✅ <b>IG Content Added!</b>\n\n"
        f"🆔 Code: <b>{cc_code}</b>\n"
        f"📝 Name: {content_name}",
        reply_markup=get_ig_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "✏️ EDIT IG")
async def start_edit_ig(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Edit IG", "can_add"):
        return
    await state.set_state(IGEditStates.waiting_for_selection)
    await send_ig_list_view(message, page=0, mode="edit")


@router.message(IGEditStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_ig_edit_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_menu())
    
    # Handle Pagination
    if message.text.startswith("⬅️ PREV_IGEDIT") or message.text.startswith("➡️ NEXT_IGEDIT"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_ig_list_view(message, page=page, mode="edit")
            return
        except: pass
    
    query = message.text.strip()
    content = None
    display_index = None
    
    # Try by index (display index)
    if query.isdigit():
        idx = int(query) - 1  # Convert to 0-based
        all_contents = list(col_ig_content.find().sort("cc_number", 1))
        if 0 <= idx < len(all_contents):
            content = all_contents[idx]
            display_index = int(query)
    # Try by CC code
    elif query.upper().startswith("CC"):
        content = col_ig_content.find_one({"cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
        if content:
            # Find display index
            all_contents = list(col_ig_content.find().sort("cc_number", 1))
            for idx, c in enumerate(all_contents, start=1):
                if c['_id'] == content['_id']:
                    display_index = idx
                    break
    
    if not content:
        await message.answer("❌ Content Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return
    
    await state.update_data(content_id=str(content["_id"]), old_name=content["name"], cc_code=content["cc_code"])
    
    # Display ONLY the selected item with FULL content
    text = "✅ <b>SELECTED IG CONTENT</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    text += f"`{display_index}`. <b>{content['cc_code']}</b>\n"
    text += f"📝 Full Content:\n{content['name']}\n"
    
    await state.set_state(IGEditStates.waiting_for_new_name)
    await message.answer(
        text + "\n━━━━━━━━━━━━━━━━━━━━\n⌨️ <b>Enter New Content:</b>",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(IGEditStates.waiting_for_new_name, ~F.text.startswith("/"))
async def process_ig_edit_new_name(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_menu())
    
    new_name = message.text.strip()
    data = await state.get_data()
    
    # Check for duplicate name (excluding current content)
    if is_ig_name_duplicate(new_name, exclude_id=data['content_id']):
        await message.answer("⚠️ <b>Content name already exists!</b>\nPlease use a different name.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    
    from bson.objectid import ObjectId
    col_ig_content.update_one(
        {"_id": ObjectId(data['content_id'])},
        {"$set": {"name": new_name}}
    )
    
    await state.clear()
    await message.answer(
        f"✅ <b>IG Content Updated!</b>\n\n"
        f"🆔 Code: {data['cc_code']}\n"
        f"📝 New Name: {new_name}",
        reply_markup=get_ig_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🗑️ DELETE IG")
async def start_delete_ig(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete IG", "can_add"):
        return
    await state.set_state(IGDeleteStates.waiting_for_selection)
    await send_ig_list_view(message, page=0, mode="delete")


@router.message(IGDeleteStates.waiting_for_selection, ~F.text.startswith("/"))
async def process_ig_delete_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_ig_menu())
    
    # Handle Pagination
    if message.text.startswith("⬅️ PREV_IGDEL") or message.text.startswith("➡️ NEXT_IGDEL"):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_ig_list_view(message, page=page, mode="delete")
            return
        except: pass
    
    raw_input = message.text.strip()
    
    # Get all contents sorted by cc_number for sequential resolution
    all_contents = list(col_ig_content.find().sort("cc_number", 1))
    
    found_contents = []
    seen_ids = set()
    not_found = []
    
    # ── Token parser: supports ranges (1-5), singles (3), CC codes (CC2), any comma-separated mix ──
    tokens = [t.strip() for t in raw_input.split(",") if t.strip()]
    
    for token in tokens:
        # Range like "1-5"
        if "-" in token and not token.upper().startswith("CC"):
            parts = token.split("-", 1)
            if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
                start = int(parts[0].strip())
                end   = int(parts[1].strip())
                if start > end:
                    start, end = end, start  # swap if reversed (e.g. 5-1)
                for n in range(start, end + 1):
                    idx = n - 1
                    if 0 <= idx < len(all_contents):
                        c = all_contents[idx]
                        cid = str(c["_id"])
                        if cid not in seen_ids:
                            seen_ids.add(cid)
                            found_contents.append(c)
                    else:
                        not_found.append(str(n))
                continue
        
        # CC code like "CC5"
        if token.upper().startswith("CC"):
            content = next((c for c in all_contents if c['cc_code'].upper() == token.upper()), None)
        # Single index number
        elif token.isdigit():
            idx = int(token) - 1
            content = all_contents[idx] if 0 <= idx < len(all_contents) else None
        else:
            content = None
        
        if content:
            cid = str(content["_id"])
            if cid not in seen_ids:
                seen_ids.add(cid)
                found_contents.append(content)
        else:
            not_found.append(token)
            
    if not found_contents:
        msg = "❌ <b>No Content Found</b>"
        if not_found:
             msg += "\nNot found: " + ", ".join(not_found)
        await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
        
    # Store IDs
    delete_ids = [str(c["_id"]) for c in found_contents]
    await state.update_data(delete_ids=delete_ids)
    
    # Confirmation Message — safe length-capped to avoid Telegram 4096-char limit
    count = len(found_contents)
    msg = f"⚠️ <b>CONFIRM DELETION ({count} item{'s' if count > 1 else ''})</b> ⚠️\n\n"
    lines = [
        f"• <b>{c['cc_code']}</b> - {c['name'][:40]}{'\u2026' if len(c['name']) > 40 else ''}"
        for c in found_contents
    ]
    MAX_BODY = 3600
    list_text = "\n".join(lines)
    if len(list_text) > MAX_BODY:
        trimmed = []
        running = 0
        for line in lines:
            if running + len(line) + 1 > MAX_BODY - 60:
                trimmed.append(f"  \u2026 and {len(lines) - len(trimmed)} more")
                break
            trimmed.append(line)
            running += len(line) + 1
        list_text = "\n".join(trimmed)
    msg += list_text
    
    if not_found:
        msg += f"\n\n⚠️ Skipped (not found): {', '.join(not_found)}"
    
    msg += "\n\n<b>Are you sure?</b>"
    
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
    ], resize_keyboard=True)
    await state.set_state(IGDeleteStates.waiting_for_confirm)
    await message.answer(msg, reply_markup=kb, parse_mode="HTML")


@router.message(IGDeleteStates.waiting_for_confirm, ~F.text.startswith("/"))
async def process_ig_delete_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ CONFIRM DELETE":
        data = await state.get_data()
        delete_ids = data.get('delete_ids', [])
        
        from bson.objectid import ObjectId
        if delete_ids:
            object_ids = [ObjectId(uid) for uid in delete_ids]
            result = col_ig_content.delete_many({"_id": {"$in": object_ids}})
            count = result.deleted_count
            
            # ── Auto-reindex: renumber all remaining CC codes with no gaps ──
            remaining = await reindex_all_ig_cc()
            
            await state.clear()
            await message.answer(
                f"🗑️ <b>Deleted {count} IG Content(s)!</b>\n"
                f"🔄 CC codes auto-renumbered — {remaining} items now CC1–CC{remaining}",
                reply_markup=get_ig_menu(),
                parse_mode="HTML"
            )
        else:
             await state.clear()
             await message.answer("❌ Error: No content selected.", reply_markup=get_ig_menu())
    else:
        await state.clear()
        await message.answer("❌ Cancelled", reply_markup=get_ig_menu())


@router.message(F.text == "📋 LIST IG")
async def list_ig_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "List IG", "can_list"):
        return
    await state.set_state(IGListStates.viewing)
    await send_ig_list_view(message, page=0, mode="list")


@router.message(IGListStates.viewing, ~F.text.startswith("/"))
async def process_ig_list_view(message: types.Message, state: FSMContext):
    # Handle BACK buttons first
    if message.text == "⬅️ BACK TO IG MENU":
        await state.clear()
        return await message.answer("📸 <b>IG MANAGEMENT</b>", reply_markup=get_ig_menu(), parse_mode="HTML")
    
    if message.text == "⬅️ BACK TO LIST":
        await send_ig_list_view(message, page=0, mode="list")
        return
    
    # Handle Pagination
    if message.text and (message.text.startswith("⬅️ PREV_IG") or message.text.startswith("➡️ NEXT_IG")):
        try:
            page_str = message.text.split()[-1]
            page = int(page_str) - 1
            await send_ig_list_view(message, page=page, mode="list")
            return
        except:
            await send_ig_list_view(message, page=0, mode="list")
            return
    
    tokens = parse_multi_selection_tokens(message.text or "", max_items=15)
    all_contents = list(col_ig_content.find().sort("cc_number", 1))
    matched: list[tuple[int, dict]] = []
    not_found: list[str] = []

    for query in tokens:
        content = None
        display_index = None
        if query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(all_contents):
                content = all_contents[idx]
                display_index = int(query)
        elif query.upper().startswith("CC"):
            content = col_ig_content.find_one({"cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
            if content:
                for idx, c in enumerate(all_contents, start=1):
                    if c["_id"] == content["_id"]:
                        display_index = idx
                        break
        if content:
            matched.append((display_index, content))
        else:
            not_found.append(query)

    if not matched:
        await message.answer(
            "❌ Not Found. Send one or more numbers (e.g. <code>1, 2, 3</code> or <code>1-3</code>) or CC codes.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK TO IG MENU")]], resize_keyboard=True),
        )
        return

    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="⬅️ BACK TO LIST")],
        [KeyboardButton(text="⬅️ BACK TO IG MENU")]
    ], resize_keyboard=True)

    for display_index, content in matched:
        text = "✅ <b>VIEWING IG CONTENT</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        text += f"{display_index}. {content['cc_code']}\n\n"
        text += f"📝 <b>Full Content:</b>\n{_html.escape(str(content.get('name', '')))}\n"
        text += "━━━━━━━━━━━━━━━━━━━━"
        await message.answer(text, reply_markup=kb, parse_mode="HTML")

    if not_found:
        await message.answer(f"⚠️ Not found: <code>{_html.escape(', '.join(not_found))}</code>", reply_markup=kb, parse_mode="HTML")


@router.message(F.text == "⬅️ BACK TO LIST")
async def back_to_ig_list(message: types.Message, state: FSMContext):
    await state.set_state(IGListStates.viewing)
    await send_ig_list_view(message, page=0, mode="list")


@router.message(lambda m: m.text and (m.text.startswith("⬅️ PREV_IG ") or m.text.startswith("➡️ NEXT_IG ")))
async def ig_pagination_handler(message: types.Message, state: FSMContext):
    # Check if we're in list viewing state
    current_state = await state.get_state()
    if current_state == IGListStates.viewing:
        try:
            page_str = message.text.split()[-1]
            page = int(page_str) - 1
            await send_ig_list_view(message, page=page, mode="list")
        except:
            await send_ig_list_view(message, page=0, mode="list")
    else:
        # Fallback for non-state pagination (shouldn't happen now)
        try:
            page_str = message.text.split()[-1]
            page = int(page_str) - 1
            await send_ig_list_view(message, page=page, mode="list")
        except:
            await send_ig_list_view(message, page=0, mode="list")


@router.message(F.text == "⬅️ BACK TO IG MENU")
async def back_to_ig_menu(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("📸 <b>IG MANAGEMENT</b>", reply_markup=get_ig_menu(), parse_mode="HTML")


# ==========================================
# ⏰ SCHEDULED CONTENT DROPS
# A scheduled PDF / IG item is hidden from every Bot 1 lookup (search, IG/YT start links,
# IGCC links, vault-join reward picks) until `content_drop_scheduler` releases it at go_live_at.
# ==========================================
_SCHEDULE_MAX_DAYS = 365
_SCHEDULE_TIME_HELP = (
    "Send the <b>go-live time</b> (your local bot time):\n"
    "• <code>2026-12-31 18:00</code>\n"
    "• <code>31-12-2026 6:00 PM</code>\n"
    "• or relative: <code>+30m</code>, <code>+6h</code>, <code>+2d</code>"
)


def parse_go_live_time(text: str, now: datetime):
    """Parse an admin-entered go-live time. Returns a naive local datetime, or None if unreadable."""
    t = " ".join((text or "").strip().split())
    m = re.fullmatch(r"\+\s*(\d{1,4})\s*([mhdMHD])", t)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]
        return (now + delta).replace(second=0, microsecond=0)
    for fmt in ("%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M",
                "%Y-%m-%d %I:%M %p", "%d-%m-%Y %I:%M %p", "%d/%m/%Y %I:%M %p"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    return None


def _scheduled_items() -> list:
    """All scheduled (not yet live) PDFs + IG items, soonest first."""
    items = []
    for d in col_pdfs.find({"is_scheduled": True}, {"name": 1, "msa_code": 1, "index": 1, "go_live_at": 1}):
        items.append(("pdf", d, f"📄 {d.get('name', 'PDF')} ({d.get('msa_code') or 'PDF#' + str(d.get('index'))})"))
    for d in col_ig_content.find({"is_scheduled": True}, {"name": 1, "cc_code": 1, "go_live_at": 1}):
        items.append(("ig", d, f"📸 {d.get('name', 'IG')} ({d.get('cc_code', '?')})"))
    items.sort(key=lambda x: x[1].get("go_live_at") or datetime.max)
    return items


@router.message(F.text == "⏰ SCHEDULED DROPS")
async def schedule_menu_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Scheduled Drops", "can_add"):
        return
    await state.clear()
    count = len(_scheduled_items())
    await message.answer(
        "⏰ <b>SCHEDULED CONTENT DROPS</b>\n────────────────────\n"
        "Schedule a PDF or IG item to go live later. Until then it is <b>hidden in Bot 1</b> "
        "(search, links and rewards). It is released automatically within a minute of its time, "
        "and you get a DM when it goes live.\n\n"
        f"📋 Currently scheduled: <b>{count}</b>",
        reply_markup=get_schedule_menu(), parse_mode="HTML",
    )


@router.message(F.text == "⏰ SCHEDULE PDF")
async def schedule_pdf_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Schedule PDF", "can_add"):
        return
    await state.set_state(ScheduleStates.waiting_for_pdf)
    await message.answer(
        "⏰ <b>SCHEDULE PDF</b>\n\nSend the PDF <b>index number</b> or <b>MSA code</b>.",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML",
    )


@router.message(F.text == "⏰ SCHEDULE IG")
async def schedule_ig_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Schedule IG", "can_add"):
        return
    await state.set_state(ScheduleStates.waiting_for_ig)
    await message.answer(
        "⏰ <b>SCHEDULE IG CONTENT</b>\n\nSend the IG <b>CC code</b> (e.g. <code>CC5</code>) or its number.",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML",
    )


@router.message(ScheduleStates.waiting_for_pdf, ~F.text.startswith("/"))
async def schedule_pdf_pick(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Schedule PDF", "can_add"):
        return
    q = (message.text or "").strip()
    if q == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_schedule_menu())
    doc = col_pdfs.find_one({"index": int(q)}) if q.isdigit() else None
    if not doc:
        doc = col_pdfs.find_one({"msa_code": {"$regex": f"^{re.escape(q)}$", "$options": "i"}})
    if not doc:
        return await message.answer("❌ No PDF with that index or MSA code. Try again or tap ❌ CANCEL.",
                                    reply_markup=get_cancel_keyboard())
    label = f"📄 {doc.get('name', 'PDF')} ({doc.get('msa_code') or 'PDF#' + str(doc.get('index'))})"
    await state.update_data(sched_kind="pdf", sched_oid=str(doc["_id"]), sched_label=label)
    await state.set_state(ScheduleStates.waiting_for_time)
    await message.answer(f"<b>{_html.escape(label)}</b>\n\n{_SCHEDULE_TIME_HELP}",
                         reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(ScheduleStates.waiting_for_ig, ~F.text.startswith("/"))
async def schedule_ig_pick(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Schedule IG", "can_add"):
        return
    q = (message.text or "").strip()
    if q == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_schedule_menu())
    doc = col_ig_content.find_one({"cc_number": int(q)}) if q.isdigit() else None
    if not doc:
        doc = col_ig_content.find_one({"cc_code": {"$regex": f"^{re.escape(q)}$", "$options": "i"}})
    if not doc:
        return await message.answer("❌ No IG content with that CC code. Try again or tap ❌ CANCEL.",
                                    reply_markup=get_cancel_keyboard())
    label = f"📸 {doc.get('name', 'IG')} ({doc.get('cc_code', '?')})"
    await state.update_data(sched_kind="ig", sched_oid=str(doc["_id"]), sched_label=label)
    await state.set_state(ScheduleStates.waiting_for_time)
    await message.answer(f"<b>{_html.escape(label)}</b>\n\n{_SCHEDULE_TIME_HELP}",
                         reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(ScheduleStates.waiting_for_time, ~F.text.startswith("/"))
async def schedule_set_time(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Schedule Drop", "can_add"):
        return
    if (message.text or "").strip() == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_schedule_menu())
    now = now_local()
    go_live = parse_go_live_time(message.text, now)
    if not go_live:
        return await message.answer(f"⚠️ I couldn't read that time.\n\n{_SCHEDULE_TIME_HELP}",
                                    reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    if go_live <= now + timedelta(minutes=1):
        return await message.answer("⚠️ That time is in the past (or under a minute away). Send a future time.",
                                    reply_markup=get_cancel_keyboard())
    if go_live > now + timedelta(days=_SCHEDULE_MAX_DAYS):
        return await message.answer(f"⚠️ Schedule at most {_SCHEDULE_MAX_DAYS} days ahead.",
                                    reply_markup=get_cancel_keyboard())
    data = await state.get_data()
    col = col_pdfs if data.get("sched_kind") == "pdf" else col_ig_content
    res = col.update_one(
        {"_id": ObjectId(data["sched_oid"])},
        {"$set": {"is_scheduled": True, "go_live_at": go_live,
                  "scheduled_by": message.from_user.id, "scheduled_at": now},
         "$unset": {"released_at": ""}},
    )
    await state.clear()
    if res.matched_count == 0:
        return await message.answer("❌ That item no longer exists.", reply_markup=get_schedule_menu())
    log_user_action(message.from_user, "SCHEDULE_DROP", f"{data.get('sched_label')} → {go_live:%Y-%m-%d %H:%M}")
    await message.answer(
        f"✅ <b>Scheduled!</b>\n\n<b>{_html.escape(data.get('sched_label', ''))}</b>\n"
        f"🚀 Goes live: <b>{go_live:%a, %d %b %Y  %I:%M %p}</b>\n\n"
        "It is hidden in Bot 1 until then. Use 📋 VIEW SCHEDULED to release it early.",
        reply_markup=get_schedule_menu(), parse_mode="HTML",
    )


@router.message(F.text == "📋 VIEW SCHEDULED")
async def schedule_view(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "View Scheduled", "can_add"):
        return
    items = _scheduled_items()
    if not items:
        await state.clear()
        return await message.answer("📭 Nothing is scheduled right now.", reply_markup=get_schedule_menu())
    lines = ["⏰ <b>SCHEDULED DROPS</b>\n────────────────────"]
    for i, (_kind, doc, label) in enumerate(items, 1):
        when = doc.get("go_live_at")
        when_s = when.strftime("%d %b %Y  %I:%M %p") if hasattr(when, "strftime") else "—"
        lines.append(f"<b>{i}.</b> {_html.escape(label)}\n    🚀 {when_s}")
    lines.append("\n👉 Type a number to <b>release it now</b>, or tap ❌ CANCEL.")
    await state.update_data(sched_list=[[k, str(d["_id"])] for k, d, _ in items])
    await state.set_state(ScheduleStates.release_select)
    await message.answer("\n".join(lines), reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(ScheduleStates.release_select, ~F.text.startswith("/"))
async def schedule_release_now(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Release Scheduled", "can_add"):
        return
    q = (message.text or "").strip()
    if q == "❌ CANCEL":
        await state.clear()
        return await message.answer("⬅️ Back to Scheduled Drops.", reply_markup=get_schedule_menu())
    data = await state.get_data()
    lst = data.get("sched_list", [])
    if not q.isdigit() or not (1 <= int(q) <= len(lst)):
        return await message.answer("⚠️ Type a number from the list, or tap ❌ CANCEL.", reply_markup=get_cancel_keyboard())
    kind, oid = lst[int(q) - 1]
    col = col_pdfs if kind == "pdf" else col_ig_content
    res = col.update_one(
        {"_id": ObjectId(oid), "is_scheduled": True},
        {"$set": {"is_scheduled": False, "active": True, "released_at": now_local()}},
    )
    await state.clear()
    if res.modified_count == 0:
        return await message.answer("ℹ️ That item was already released.", reply_markup=get_schedule_menu())
    log_user_action(message.from_user, "RELEASE_DROP", f"{kind}:{oid}")
    await message.answer("🚀 <b>Released!</b> It is now live in Bot 1.", reply_markup=get_schedule_menu(), parse_mode="HTML")
