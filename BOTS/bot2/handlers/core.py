"""Bot 2 module: `bot2.handlers.core`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
from datetime import timedelta
import asyncio
import time

from bot2.config import ADMIN_PASSWORD, MASTER_ADMIN_ID, _admin_authenticated, bot_1, now_local
from bot2.database import client, col_access_attempts, col_admins, col_banned_users, col_bot1_settings, col_offline_log, col_user_tracking
from bot2.handlers.reports_guides import generate_daily_report
from bot2.services.core_services import AdminStates, Bot1SettingsStates, _BOT1_MAIN_MENU_KB, _OFFLINE_TEMPLATES, _ONLINE_TEMPLATES, _build_template_kb, bot2_health, get_bot1_settings_menu, get_broadcast_menu, get_main_menu, get_send_broadcast_submenu, has_permission, is_admin, log_action, notify_owner_unauthorized_access

router = Router(name="bot2_core")

@router.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    """Start command - shows main menu (ADMIN ONLY)"""
    user_id = message.from_user.id
    user_name = message.from_user.full_name
    username = message.from_user.username
    
    # 1. Check if user is Bot 2-banned - complete silent ignore
    if col_banned_users.find_one({"user_id": user_id, "scope": "bot2"}):
        log_action("🚫 BANNED ACCESS BLOCKED", user_id, "Bot2-banned user tried /start", user_name=user_name)
        return  # Complete silence

    # Password gate removed. Telegram's user_id verification is sufficient.
    
    # 2. Check if user is admin
    if await is_admin(user_id):
        # Admin access granted
        log_action("✅ ADMIN ACCESS", user_id, f"{user_name} started bot", user_name=user_name)
        menu = await get_main_menu(user_id)  # Pass user_id for permission filtering
        await message.answer(
            "👋 Welcome to Bot 2!\n\n"
            "Select an option from the menu below:",
            reply_markup=menu
        )
        return
    
    # 3. Unauthorized /start attempt (non-admin OR locked admin)
    admin_doc = col_admins.find_one({"user_id": user_id})
    is_locked_admin = bool(admin_doc and admin_doc.get("locked", False))
    attempt_type = "LOCKED ADMIN" if is_locked_admin else "NON-ADMIN"

    log_action("❌ UNAUTHORIZED START", user_id, f"{attempt_type} tried /start", user_name=user_name)

    # Record this attempt (used for anti-spam auto-ban)
    col_access_attempts.insert_one({
        "user_id": user_id,
        "user_name": user_name,
        "username": username,
        "attempt_type": attempt_type,
        "attempted_at": now_local(),
    })

    # Spam policy: 3+ unauthorized /start attempts in 5 minutes => auto-ban
    five_min_ago = now_local() - timedelta(minutes=5)
    recent_attempts = col_access_attempts.count_documents({
        "user_id": user_id,
        "attempted_at": {"$gte": five_min_ago}
    })

    if recent_attempts >= 3:
        ban_doc = {
            "user_id": user_id,
            "banned_by": "SYSTEM",
            "banned_at": now_local(),
            "reason": "Automated: 3+ unauthorized /start attempts in 5 minutes",
            "status": "banned",
            "scope": "bot2",
        }
        col_banned_users.update_one(
            {"user_id": user_id, "scope": "bot2"},
            {"$setOnInsert": ban_doc},
            upsert=True,
        )
        log_action("🚫 AUTO-BAN", user_id, f"Auto-banned for spam unauthorized /start ({recent_attempts}/5m)")
        await notify_owner_unauthorized_access(
            user_id, user_name, username, recent_attempts, was_banned=True, attempt_type=attempt_type
        )
    else:
        await notify_owner_unauthorized_access(
            user_id, user_name, username, recent_attempts, was_banned=False, attempt_type=attempt_type
        )

    # Silent reject — no response to user
    return


@router.message(AdminStates.waiting_for_admin_pw_1, ~F.text.startswith("/"))
async def admin_pw_first(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    # Cancel = skip auth this session (owner ID already verified by /start gate)
    if message.text and message.text.strip() == "❌ Cancel":
        _admin_authenticated.add(user_id)
        await state.clear()
        await cmd_start(message, state)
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
        await state.set_state(AdminStates.waiting_for_admin_pw_2)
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


@router.message(AdminStates.waiting_for_admin_pw_2, ~F.text.startswith("/"))
async def admin_pw_second(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    # Cancel = skip auth this session (owner ID already verified by /start gate)
    if message.text and message.text.strip() == "❌ Cancel":
        _admin_authenticated.add(user_id)
        await state.clear()
        await cmd_start(message, state)
        return

    try:
        await message.delete()
    except Exception:
        pass

    data = await state.get_data()
    attempts = data.get("pw_attempts_2", 0)

    if not ADMIN_PASSWORD:
        _admin_authenticated.add(user_id)
        await state.clear()
        await cmd_start(message, state)
        return

    if message.text == ADMIN_PASSWORD and data.get("pw_first_ok"):
        _admin_authenticated.add(user_id)
        await state.clear()
        await message.answer("✅ Authentication complete.", parse_mode="HTML")
        await cmd_start(message, state)
        return

    attempts += 1
    remaining = 3 - attempts
    if remaining <= 0:
        await state.clear()
        await message.answer(
            "❌ Authentication failed. Use /start to try again.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return

    await state.update_data(pw_attempts_2=attempts)
    await message.answer(
        f"❌ Incorrect confirmation password. <b>{remaining}</b> attempt(s) remaining.",
        parse_mode="HTML",
    )


@router.message(Command("report"))
async def cmd_report(message: types.Message):
    """/report — On-demand full daily report (owner only)"""
    if message.from_user.id != MASTER_ADMIN_ID:
        return
    generating_msg = await message.answer("📊 Generating report...")
    try:
        report_text = await generate_daily_report()
        await generating_msg.delete()
        await message.answer(report_text, parse_mode="Markdown")
    except Exception as e:
        await generating_msg.edit_text(f"❌ Report generation failed: {str(e)[:100]}")


@router.message(Command("health"))
async def cmd_health(message: types.Message):
    """/health — Show bot2 auto-healer health stats (owner only)"""
    if message.from_user.id != MASTER_ADMIN_ID:
        return
    uptime = now_local() - bot2_health["bot_start_time"]
    h = int(uptime.total_seconds() // 3600)
    m = int((uptime.total_seconds() % 3600) // 60)

    try:
        t0 = time.time()
        client.admin.command('ping')
        db_ms = (time.time() - t0) * 1000
        db_status = f"✅ Online ({db_ms:.0f}ms)"
    except Exception:
        db_status = "❌ OFFLINE"

    healed = bot2_health["auto_healed"]
    errors = bot2_health["errors_caught"]
    success_rate = (healed / errors * 100) if errors > 0 else 100.0

    await message.answer(
        f"🏥 **BOT 2 HEALTH STATUS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"⚡ **System:**\n"
        f"• Bot 2: ✅ Running\n"
        f"• Database: {db_status}\n"
        f"• Auto-Healer: ✅ Active\n"
        f"• Health Monitor: ✅ Running\n\n"
        f"⏱️ **Uptime:** {h}h {m}m\n"
        f"**Started:** {bot2_health['bot_start_time'].strftime('%b %d, %I:%M %p')}\n\n"
        f"📊 **Error Stats:**\n"
        f"• Total Caught: `{errors}`\n"
        f"• Auto-Healed: `{healed}`\n"
        f"• Success Rate: `{success_rate:.1f}%`\n"
        f"• Owner Alerts: `{bot2_health['owner_notified']}`\n"
        f"• Consecutive Fails: `{bot2_health['consecutive_failures']}`\n\n"
        f"🕐 **Last Error:** {bot2_health['last_error'].strftime('%b %d %I:%M %p') if bot2_health['last_error'] else 'None'}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"_Health checks every hour | Reports at 8:40 AM & PM_",
        parse_mode="Markdown"
    )


@router.message(F.text.in_({"📢 BROADCAST", "⬅️ BROADCAST MENU"}))
async def broadcast_handler(message: types.Message, state: FSMContext):
    """Show top-level 3-button broadcast management menu"""
    await state.clear()
    log_action("📢 BROADCAST MENU", message.from_user.id, "Opened broadcast management")
    await message.answer(
        "📢 <b>BROADCAST MANAGEMENT</b>\n\n"
        "Select an option:\n"
        "• 📤 <b>SEND BROADCAST</b> — Immediate blast & history tools\n"
        "• 📅 <b>SCHEDULE BROADCAST</b> — Add & manage scheduled blasts\n"
        "• 👥 <b>SEGMENTED BLAST</b> — Targeted audience blasts",
        reply_markup=get_broadcast_menu(),
        parse_mode="HTML"
    )


@router.message(F.text.in_({"📤 SEND BROADCAST", "⬅️ SEND BROADCAST MENU"}))
async def send_broadcast_submenu_handler(message: types.Message, state: FSMContext):
    """Submenu inside SEND BROADCAST — Immediate Blast, List, Edit, Delete."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "broadcast"):
        return
    await state.clear()
    await message.answer(
        "📤 <b>SEND BROADCAST SYSTEM</b>\n\n"
        "Select an action:\n"
        "• 📢 <b>IMMEDIATE BLAST</b> — Send a broadcast right now\n"
        "• 📋 <b>LIST BROADCASTS</b> — View broadcast history\n"
        "• ✏️ <b>EDIT BROADCAST</b> — Edit previous broadcast text\n"
        "• 🗑️ <b>DELETE BROADCAST</b> — Delete broadcast records",
        reply_markup=get_send_broadcast_submenu(),
        parse_mode="HTML"
    )


@router.message(F.text == "📢 IMMEDIATE BLAST")
async def immediate_blast_start_handler(message: types.Message, state: FSMContext):
    """Start immediate broadcast flow."""
    if not await is_admin(message.from_user.id) or not await has_permission(message.from_user.id, "broadcast"):
        return
    from bot2.handlers.broadcasts import select_broadcast_type
    await select_broadcast_type(message, state)


@router.message(F.text == "⬅️ MAIN MENU")
async def back_to_main(message: types.Message, state: FSMContext):
    """Return to main menu"""
    await state.clear()
    await message.answer(
        "📋 **Main Menu**",
        reply_markup=await get_main_menu(message.from_user.id),
        parse_mode="Markdown"
    )


@router.message(F.text == "🤖 BOT 1 SETTINGS")
async def bot1_settings_handler(message: types.Message, state: FSMContext):
    """Show Bot 1 Settings menu — TURN ON/OFF, Stats, Log."""
    if not await has_permission(message.from_user.id, "bot1"):
        await message.answer("⛔ Access Denied: You don't have permission to manage Bot 1 settings.")
        return

    await state.clear()
    log_action("🤖 BOT 1 SETTINGS", message.from_user.id, "Opened Bot 1 settings")

    settings       = col_bot1_settings.find_one({"setting": "maintenance_mode"})
    is_maintenance = settings.get("value", False) if settings else False
    status_icon    = "🔴 OFFLINE (Maintenance)" if is_maintenance else "🟢 ONLINE"
    updated_at     = settings.get("updated_at", None) if settings else None
    if hasattr(updated_at, "strftime"):
        updated_str = updated_at.strftime("%b %d, %Y %I:%M %p")
    elif updated_at:
        updated_str = str(updated_at)
    else:
        updated_str = "Never"

    await message.answer(
        f"🤖 **BOT 1 SETTINGS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📡 **Current Status:** {status_icon}\n"
        f"🕐 **Last Changed:** {updated_str}\n\n"
        f"Use the buttons below to manage Bot 1:",
        reply_markup=get_bot1_settings_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text.in_({"🔴 TURN BOT OFF", "🟢 TURN BOT ON"}))
async def bot1_toggle_handler(message: types.Message, state: FSMContext):
    """Handle TURN BOT OFF / TURN BOT ON → drive broadcast method selection."""
    if not await has_permission(message.from_user.id, "bot1"):
        await message.answer("⛔ Access Denied: You don't have permission to manage Bot 1 settings.")
        return

    # Determine direction from the button text that was actually pressed
    direction = "OFF" if "OFF" in message.text else "ON"
    await state.update_data(b8_direction=direction)

    templates   = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
    action_word = "going OFFLINE" if direction == "OFF" else "coming ONLINE"

    method_kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🤖 AUTO BROADCAST")],
        [KeyboardButton(text="📋 SELECT TEMPLATE")],
        [KeyboardButton(text="✏️ CUSTOM MESSAGE")],
        [KeyboardButton(text="❌ CANCEL")],
    ], resize_keyboard=True)

    log_action(f"🤖 BOT 1 TOGGLE ({direction})", message.from_user.id, f"Bot is {action_word}")

    await message.answer(
        f"🤖 **BOT IS {action_word}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"How would you like to notify users?\n\n"
        f"**🤖 AUTO** — Use default template instantly\n"
        f"**📋 TEMPLATES** — Pick from {len(templates)} curated professional templates\n"
        f"**✏️ CUSTOM** — Write your own message\n\n"
        f"Or **❌ CANCEL** to abort.",
        reply_markup=method_kb,
        parse_mode="Markdown"
    )
    await state.set_state(Bot1SettingsStates.choosing_method)


@router.message(Bot1SettingsStates.choosing_method, ~F.text.startswith("/"))
async def b1_method_handler(message: types.Message, state: FSMContext):
    """Handle method choice for Bot 1 on/off notification."""
    if not await has_permission(message.from_user.id, "bot1"):
        await state.clear()
        return

    text = message.text
    data = await state.get_data()
    direction = data.get("b8_direction", "OFF")

    if text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Cancelled.", reply_markup=get_bot1_settings_menu())
        return

    if text == "🤖 AUTO BROADCAST":
        # Use first / default template immediately
        templates = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
        broadcast_text = templates[0]["text"]
        await _b8_execute_toggle(message, state, direction, broadcast_text)
        return

    if text == "📋 SELECT TEMPLATE":
        templates = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
        kb = _build_template_kb(templates, 0, direction)
        await message.answer(
            f"📋 **SELECT TEMPLATE**\n\n"
            f"Choose a template for the {'OFFLINE' if direction=='OFF' else 'ONLINE'} broadcast:\n\n"
            f"_(Tap a template name to preview & confirm)_",
            reply_markup=kb,
            parse_mode="Markdown"
        )
        # Stay in choosing_method state so we can still cancel via keyboard
        return

    if text == "✏️ CUSTOM MESSAGE":
        cancel_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            f"✏️ **CUSTOM MESSAGE**\n\n"
            f"Type the message you want to broadcast to all users.\n\n"
            f"_This will be sent when the bot is turned {'OFF' if direction=='OFF' else 'ON'}._",
            reply_markup=cancel_kb,
            parse_mode="Markdown"
        )
        await state.set_state(Bot1SettingsStates.entering_custom)
        return

    # Unexpected input — re-offer choice silently
    await message.answer("⚠️ Please use the buttons provided.", parse_mode="Markdown")


@router.message(Bot1SettingsStates.entering_custom, ~F.text.startswith("/"))
async def b1_custom_input_handler(message: types.Message, state: FSMContext):
    """Receive custom broadcast text → show preview + confirm inline keyboard."""
    if not await has_permission(message.from_user.id, "bot1"):
        await state.clear()
        return

    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer("❌ Cancelled.", reply_markup=get_bot1_settings_menu())
        return

    custom_text = (message.text or "").strip()
    if len(custom_text) < 10:
        await message.answer("⚠️ Message too short (minimum 10 characters). Please try again.")
        return

    data = await state.get_data()
    direction = data.get("b8_direction", "OFF")
    await state.update_data(b8_custom_text=custom_text)

    preview = custom_text[:300] + ("…" if len(custom_text) > 300 else "")
    confirm_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ CONFIRM & SEND", callback_data=f"b8c_confirm:{direction}"),
        InlineKeyboardButton(text="❌ CANCEL",         callback_data="b8c_cancel"),
    ]])
    await message.answer(
        f"📋 **PREVIEW — CUSTOM MESSAGE**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{preview}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👉 Confirm to broadcast this to all users and turn bot {'OFF' if direction=='OFF' else 'ON'}.",
        reply_markup=confirm_kb,
        parse_mode="Markdown"
    )


@router.callback_query(F.data.startswith("b8t_pg:"))
async def b8_template_page_callback(callback: types.CallbackQuery):
    """Navigate template pages."""
    _, direction, page_str = callback.data.split(":")
    page      = int(page_str)
    templates = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
    kb        = _build_template_kb(templates, page, direction)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("b8t_sel:"))
async def b8_template_select_callback(callback: types.CallbackQuery, state: FSMContext):
    """User selected a template — show preview + confirm."""
    _, direction, idx_str = callback.data.split(":")
    idx       = int(idx_str)
    templates = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
    tpl       = templates[idx]

    # Store selection in state
    await state.update_data(b8_direction=direction, b8_tpl_idx=idx)

    preview = tpl["text"][:400] + ("…" if len(tpl["text"]) > 400 else "")
    confirm_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ CONFIRM & SEND", callback_data=f"b8t_conf:{direction}:{idx}"),
        InlineKeyboardButton(text="◀️ BACK",           callback_data=f"b8t_back:{direction}"),
    ]])
    await callback.message.edit_text(
        f"📋 **TEMPLATE PREVIEW**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**{tpl['title']}**\n\n"
        f"{preview}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Tap ✅ to broadcast this and turn bot {'OFF' if direction=='OFF' else 'ON'}.",
        reply_markup=confirm_kb,
        parse_mode="Markdown"
    )
    await callback.answer()


@router.callback_query(F.data.startswith("b8t_back:"))
async def b8_template_back_callback(callback: types.CallbackQuery):
    """Go back to template page 0."""
    direction = callback.data.split(":")[1]
    templates = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
    kb        = _build_template_kb(templates, 0, direction)
    await callback.message.edit_text(
        f"📋 **SELECT TEMPLATE**\n\n"
        f"Choose a template for the {'OFFLINE' if direction=='OFF' else 'ONLINE'} broadcast:",
        reply_markup=kb,
        parse_mode="Markdown"
    )
    await callback.answer()


@router.callback_query(F.data.startswith("b8t_conf:"))
async def b8_template_confirm_callback(callback: types.CallbackQuery, state: FSMContext):
    """Execute broadcast + toggle after template confirmation."""
    parts     = callback.data.split(":")
    direction = parts[1]
    idx       = int(parts[2])
    templates = _OFFLINE_TEMPLATES if direction == "OFF" else _ONLINE_TEMPLATES
    text      = templates[idx]["text"]

    await callback.message.edit_text("📡 Executing broadcast…")
    await callback.answer()
    await _b8_execute_toggle_from_callback(callback, state, direction, text)


@router.callback_query(F.data.startswith("b8c_confirm:"))
async def b8_custom_confirm_callback(callback: types.CallbackQuery, state: FSMContext):
    """Execute broadcast + toggle after custom message confirmation."""
    direction = callback.data.split(":")[1]
    data      = await state.get_data()
    text      = data.get("b8_custom_text", "")
    if not text:
        await callback.answer("⚠️ No message found. Please try again.", show_alert=True)
        return
    await callback.message.edit_text("📡 Executing broadcast…")
    await callback.answer()
    await _b8_execute_toggle_from_callback(callback, state, direction, text)


@router.callback_query(F.data == "b8c_cancel")
async def b8_custom_cancel_callback(callback: types.CallbackQuery, state: FSMContext):
    """Cancel custom message confirmation."""
    await state.clear()
    await callback.message.edit_text("❌ Broadcast cancelled.")
    await callback.answer()


@router.callback_query(F.data == "b8t_cancel")
async def b8_template_cancel_callback(callback: types.CallbackQuery, state: FSMContext):
    """Cancel template selection."""
    await state.clear()
    await callback.message.edit_text("❌ Template selection cancelled.")
    await callback.answer()


@router.callback_query(F.data == "b8t_noop")
async def b8_template_noop_callback(callback: types.CallbackQuery):
    await callback.answer()


@router.callback_query(F.data.startswith("b8t_custom:"))
async def b8_template_custom_callback(callback: types.CallbackQuery, state: FSMContext):
    """Switch from template list to custom message input."""
    direction = callback.data.split(":")[1]
    await state.update_data(b8_direction=direction)
    await state.set_state(Bot1SettingsStates.entering_custom)
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await callback.message.edit_text("✏️ **Type your custom message below:**", parse_mode="Markdown")
    await callback.message.answer("✏️ Go ahead — type your broadcast message:", reply_markup=cancel_kb)
    await callback.answer()


def _strip_formatting_chars(text: str) -> str:
    """Strip Markdown and HTML formatting tags for plain-text fallback delivery."""
    if not text:
        return ""
    clean = text
    for ch in ['*', '_', '`', '[', ']', '(', ')', '#', '+', '-', '=', '|', '{', '}', '.', '!']:
        clean = clean.replace(ch, '')
    return clean


async def _safe_send_b1_broadcast(uid: int, text: str, reply_markup=None) -> bool:
    """
    Safely send a message via Bot 1 with multi-stage parse mode fallback and 4000-char capping.
    Prevents Telegram entity parsing errors or character overflow from failing broadcasts.
    """
    safe_text = (text or "").strip()
    if len(safe_text) > 4000:
        safe_text = safe_text[:3990] + "\n\n[...truncated]"

    for parse_mode in ["Markdown", "HTML", None]:
        try:
            content = safe_text if parse_mode else _strip_formatting_chars(safe_text)
            await bot_1.send_message(uid, content, parse_mode=parse_mode, reply_markup=reply_markup)
            return True
        except TelegramRetryAfter as rafe:
            await asyncio.sleep(rafe.retry_after + 1)
            try:
                content = safe_text if parse_mode else _strip_formatting_chars(safe_text)
                await bot_1.send_message(uid, content, parse_mode=parse_mode, reply_markup=reply_markup)
                return True
            except Exception:
                pass
        except Exception:
            if parse_mode is None:
                return False
            continue
    return False


async def _b8_execute_toggle(message: types.Message, state: FSMContext, direction: str, broadcast_text: str):
    """Toggle maintenance mode and broadcast to all users with safe delivery guarantees."""
    turn_on = (direction == "OFF")  # "OFF" means turn maintenance ON

    col_bot1_settings.update_one(
        {"setting": "maintenance_mode"},
        {"$set": {"setting": "maintenance_mode", "key": "maintenance_mode", "value": turn_on, "updated_at": now_local(), "updated_by": message.from_user.id}},
        upsert=True
    )
    col_offline_log.insert_one({
        "direction": direction,
        "message": broadcast_text[:200],
        "triggered_by": message.from_user.id,
        "triggered_at": now_local(),
    })

    status = "ENABLED" if turn_on else "DISABLED"
    log_action(f"🛠 MAINTENANCE {status}", message.from_user.id, f"Bot turned {'OFF' if turn_on else 'ON'}")

    all_users  = list(col_user_tracking.find({}, {"user_id": 1}))
    sent, fail = 0, 0
    progress   = await message.answer(f"📡 Broadcasting to {len(all_users)} users…")
    _broadcast_kb = ReplyKeyboardRemove() if turn_on else _BOT1_MAIN_MENU_KB

    for i, doc in enumerate(all_users, 1):
        uid = doc.get("user_id")
        if not uid:
            continue
        ok = await _safe_send_b1_broadcast(uid, broadcast_text, reply_markup=_broadcast_kb)
        if ok:
            sent += 1
        else:
            fail += 1
        
        await asyncio.sleep(0.04)  # Rate limiting ~25 msgs/sec

        if i % 50 == 0 or i == len(all_users):
            try:
                await progress.edit_text(
                    f"📡 Broadcasting… {i}/{len(all_users)} — ✅ {sent} sent / ❌ {fail} failed"
                )
            except Exception:
                pass

    try:
        await progress.delete()
    except Exception:
        pass

    await state.clear()
    await message.answer(
        f"{'🔴 BOT OFFLINE' if turn_on else '🟢 BOT ONLINE'}\n\n"
        f"✅ Maintenance mode **{'ENABLED' if turn_on else 'DISABLED'}**.\n\n"
        f"📊 **Broadcast Result:**\n• ✅ Sent: {sent} users\n• ❌ Failed: {fail} users",
        reply_markup=get_bot1_settings_menu(),
        parse_mode="Markdown"
    )


async def _b8_execute_toggle_from_callback(callback: types.CallbackQuery, state: FSMContext, direction: str, broadcast_text: str):
    """Same as _b8_execute_toggle but starts from a callback query context."""
    turn_on = (direction == "OFF")

    col_bot1_settings.update_one(
        {"setting": "maintenance_mode"},
        {"$set": {"setting": "maintenance_mode", "key": "maintenance_mode", "value": turn_on, "updated_at": now_local(), "updated_by": callback.from_user.id}},
        upsert=True
    )
    col_offline_log.insert_one({
        "direction": direction,
        "message": broadcast_text[:200],
        "triggered_by": callback.from_user.id,
        "triggered_at": now_local(),
    })

    status = "ENABLED" if turn_on else "DISABLED"
    log_action(f"🛠 MAINTENANCE {status}", callback.from_user.id, f"Bot turned {'OFF' if turn_on else 'ON'} via template")

    all_users  = list(col_user_tracking.find({}, {"user_id": 1}))
    sent, fail = 0, 0
    _broadcast_kb = ReplyKeyboardRemove() if turn_on else _BOT1_MAIN_MENU_KB
    progress = await callback.message.answer(f"📡 Broadcasting to {len(all_users)} users…")

    for i, doc in enumerate(all_users, 1):
        uid = doc.get("user_id")
        if not uid:
            continue
        ok = await _safe_send_b1_broadcast(uid, broadcast_text, reply_markup=_broadcast_kb)
        if ok:
            sent += 1
        else:
            fail += 1

        await asyncio.sleep(0.04)

        if i % 50 == 0 or i == len(all_users):
            try:
                await progress.edit_text(
                    f"📡 Broadcasting… {i}/{len(all_users)} — ✅ {sent} sent / ❌ {fail} failed"
                )
            except Exception:
                pass

    try:
        await progress.delete()
    except Exception:
        pass

    await state.clear()
    await callback.message.answer(
        f"{'🔴 BOT OFFLINE' if turn_on else '🟢 BOT ONLINE'}\n\n"
        f"✅ Maintenance mode **{'ENABLED' if turn_on else 'DISABLED'}**.\n\n"
        f"📊 **Broadcast Result:**\n• ✅ Sent: {sent} users\n• ❌ Failed: {fail} users",
        reply_markup=get_bot1_settings_menu(),
        parse_mode="Markdown"
    )

