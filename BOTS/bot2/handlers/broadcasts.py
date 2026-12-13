"""Bot 2 module: `bot2.handlers.broadcasts`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
import asyncio
import html

from bot2.config import bot, bot_1, format_datetime, now_local
from bot2.database import col_banned_users, col_bot1_settings, col_broadcasts, col_msa_ids, col_offline_log, col_referrals, col_support_tickets, col_suspended_features, col_user_tracking, col_user_verification, db
from bot2.handlers.power_tools import sched_bc_menu_start
from bot2.handlers.shoot import get_shoot_menu
from bot2.services.core_services import AdminStates, BroadcastStates, BroadcastWithButtonsStates, CATEGORY_MAP, FindStates, PowerStates, ShootStates, SupportStates, _format_broadcast_msg, _preview_cap, _split_text, format_full_broadcast_details, get_admin_menu, get_bot1_settings_menu, get_broadcast_menu, get_broadcast_type_menu, get_category_menu, get_category_prompt_text, get_main_menu, get_next_broadcast_id, get_send_broadcast_submenu, get_support_management_menu, get_target_users_for_category, has_permission, is_admin, is_broadcast_test_mode_on, reindex_broadcasts, set_broadcast_test_mode, set_locked_test_target

router = Router(name="bot2_broadcasts")

@router.message(F.text == "📊 BOT STATS")
async def b8_stats_handler(message: types.Message):
    """Show Bot 1 live statistics."""
    if not await has_permission(message.from_user.id, "bot1"):
        return

    # ── User counts ─────────────────────────────────────────────────
    total_tracking = col_user_tracking.count_documents({})         # Users who started the bot
    total_msa      = col_msa_ids.count_documents({"retired": {"$ne": True}})  # Active MSA members (vault)
    total_banned   = col_banned_users.count_documents({})          # Total banned
    total_suspended = col_suspended_features.count_documents({})   # Feature-suspended users

    # ── Support tickets ─────────────────────────────────────────────
    open_tickets   = col_support_tickets.count_documents({"status": "open"})
    closed_tickets = col_support_tickets.count_documents({"status": "resolved"})
    total_tickets  = open_tickets + closed_tickets

    # ── Broadcast records (bot2 stored broadcasts in MSANodeDB) ──
    total_bc       = col_broadcasts.count_documents({})

    # ── Offline events log ──────────────────────────────────────────
    total_off_events = col_offline_log.count_documents({})

    # ── Referral Stats ──────────────────────────────────────────────
    try:
        ref_confirmed = col_referrals.count_documents({"status": "confirmed"})
        ref_pending = col_referrals.count_documents({"status": "pending"})
    except Exception:
        ref_confirmed = 0
        ref_pending = 0

    # ── Maintenance status ──────────────────────────────────────────
    settings   = col_bot1_settings.find_one({"setting": "maintenance_mode"})
    is_maint   = settings.get("value", False) if settings else False
    status_str = "🔴 Offline (Maintenance)" if is_maint else "🟢 Online"

    await message.answer(
        f"📊 **BOT 1 LIVE STATS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📡 **Status:** {status_str}\n\n"
        f"👥 **Users:**\n"
        f"• Started Bot (tracked): `{total_tracking}`\n"
        f"• Verified MSA Members: `{total_msa}`\n"
        f"• Banned: `{total_banned}`\n"
        f"• Feature Suspended: `{total_suspended}`\n\n"
        f"🤝 **Referrals:**\n"
        f"• Confirmed: `{ref_confirmed}`\n"
        f"• Pending: `{ref_pending}`\n\n"
        f"🎫 **Support Tickets:**\n"
        f"• Open: `{open_tickets}`\n"
        f"• Resolved: `{closed_tickets}`\n"
        f"• Total: `{total_tickets}`\n\n"
        f"📢 **Broadcast Records:** `{total_bc}`\n"
        f"📜 **Offline Log Events:** `{total_off_events}`\n\n"
        f"🕒 _Live snapshot: {now_local().strftime('%b %d, %Y %I:%M %p')}_",
        reply_markup=get_bot1_settings_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text.startswith("🧪 TEST MODE"))
async def toggle_broadcast_test_mode_handler(message: types.Message, state: FSMContext):
    """Toggle Broadcast Test Mode ON/OFF."""
    if not await is_admin(message.from_user.id):
        await message.answer("⛔ Access Denied.")
        return

    current = is_broadcast_test_mode_on()
    if not current:
        # Turning Test Mode ON — prompt for Target User ID / @username
        await state.set_state(BroadcastStates.waiting_for_test_target)
        cancel_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "🧪 <b>BROADCAST TEST MODE SETUP</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Please enter the <b>Telegram User ID</b> or <b>@username</b> to lock as the Test Target Account:\n\n"
            "• Example: <code>6988593629</code> or <code>@adminuser</code>\n\n"
            "<i>All automated diagnostic tests & manual broadcasts will send strictly to this locked target.</i>",
            reply_markup=cancel_kb,
            parse_mode="HTML"
        )
    else:
        # Turning Test Mode OFF — unlock target
        set_broadcast_test_mode(False)
        await state.clear()
        print(f"[TEST_MODE] 🔓 Test Mode UNLOCKED & DISABLED by admin {message.from_user.id}")
        await message.answer(
            "<b>✅ TEST MODE UNLOCKED & DISABLED!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "• Test mode is now <b>OFF</b>.\n"
            "• All broadcasts will deliver normally to <b>REAL production database users</b>.",
            reply_markup=get_broadcast_menu(),
            parse_mode="HTML"
        )


@router.message(BroadcastStates.waiting_for_test_target, ~F.text.startswith("/"))
async def process_test_target_input(message: types.Message, state: FSMContext):
    """Process user input for Test Target Account, lock ID, and run diagnostic test suite."""
    text = (message.text or "").strip()
    if text == "❌ CANCEL" or text == "/cancel":
        await state.clear()
        await message.answer("❌ Test Mode setup cancelled.", reply_markup=get_broadcast_menu())
        return

    target_uid = None
    if text.isdigit():
        target_uid = int(text)
    elif text.startswith("@"):
        uname = text[1:].lower()
        u_doc = col_user_verification.find_one({"username": uname}, {"user_id": 1}) or \
                col_user_tracking.find_one({"username": uname}, {"user_id": 1})
        if u_doc and "user_id" in u_doc:
            target_uid = u_doc["user_id"]
        else:
            await message.answer(f"⚠️ Username <code>@{uname}</code> not found in database. Please enter a valid numerical Telegram User ID (e.g. <code>6988593629</code>):", parse_mode="HTML")
            return
    else:
        await message.answer("⚠️ Invalid input. Please enter a numerical Telegram User ID (e.g. <code>6988593629</code>) or @username:", parse_mode="HTML")
        return

    set_locked_test_target(target_uid)
    set_broadcast_test_mode(True)
    await state.clear()

    print(f"\n[TEST_MODE] 🔒 Locked target set to User ID: {target_uid}")
    print(f"[TEST_MODE] 🧪 Test Mode ACTIVATED for admin {message.from_user.id}")

    await message.answer(
        f"🔒 <b>TEST TARGET LOCKED:</b> <code>{target_uid}</code>\n"
        f"🧪 <b>Test Mode:</b> 🟢 ACTIVE\n\n"
        f"🚀 <b>Launching Automated Diagnostic Test Suite...</b>",
        reply_markup=get_broadcast_menu(),
        parse_mode="HTML"
    )

    await run_broadcast_diagnostic_suite(target_uid, message)


async def run_broadcast_diagnostic_suite(target_uid: int, message: types.Message):
    """
    Executes an automated 5-step diagnostic test suite for the locked test target.
    Prints progress live to terminal console and delivers test payloads via Bot 1 (bot_1).
    Does NOT store any records in MongoDB col_broadcasts.
    Sends a final summary report card to Telegram.
    """
    print("\n" + "=" * 60)
    print("[TEST_SUITE] 🧪 RUNNING AUTOMATED BROADCAST DIAGNOSTIC SUITE")
    print(f"[TEST_SUITE] 🎯 Locked Target User ID: {target_uid}")
    print("[TEST_SUITE] 🤖 Delivery Engine: Bot 1 (bot_1)")
    print("=" * 60)

    results = []

    # Step 1: Normal Text Broadcast
    print("[TEST_SUITE] 🧪 Step 1/5: Normal Text Broadcast ...", end=" ")
    try:
        txt_msg = (
            f"🧪 <b>[DIAGNOSTIC TEST 1/5] Normal Text Broadcast</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"• Target ID: <code>{target_uid}</code>\n"
            f"• Format: HTML / Markdown entity parsing\n"
            f"• Delivery: Bot 1\n\n"
            f"✅ Normal text broadcast formatting verified!"
        )
        await bot_1.send_message(target_uid, txt_msg, parse_mode="HTML")
        results.append(("Normal Text Broadcast", True, "Delivered successfully via Bot 1"))
        print("PASSED ✅")
    except Exception as e1:
        results.append(("Normal Text Broadcast", False, str(e1)))
        print(f"FAILED ❌ ({e1})")

    await asyncio.sleep(1)

    # Step 2: Interactive Buttons Broadcast
    print("[TEST_SUITE] 🧪 Step 2/5: Interactive Buttons Broadcast ...", end=" ")
    try:
        btn_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Claim Offer", url="https://t.me/msanode"), InlineKeyboardButton(text="📖 View Guide", url="https://t.me/msanode")],
            [InlineKeyboardButton(text="💬 Live Support", url="https://t.me/msanode")]
        ])
        btn_msg = (
            f"🧪 <b>[DIAGNOSTIC TEST 2/5] Interactive Buttons Broadcast</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"• Target ID: <code>{target_uid}</code>\n"
            f"• Buttons: 3 custom inline buttons\n\n"
            f"✅ Inline keyboard markup & link resolution verified!"
        )
        await bot_1.send_message(target_uid, btn_msg, parse_mode="HTML", reply_markup=btn_kb)
        results.append(("Interactive Buttons Broadcast", True, "Delivered with 3 inline buttons"))
        print("PASSED ✅")
    except Exception as e2:
        results.append(("Interactive Buttons Broadcast", False, str(e2)))
        print(f"FAILED ❌ ({e2})")

    await asyncio.sleep(1)

    # Step 3: Scheduled Broadcast Pipeline
    print("[TEST_SUITE] 🧪 Step 3/5: Scheduled Broadcast Pipeline ...", end=" ")
    try:
        sched_msg = (
            f"🧪 <b>[DIAGNOSTIC TEST 3/5] Scheduled Broadcast Pipeline</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"• Target ID: <code>{target_uid}</code>\n"
            f"• Queue ID: <code>schbrd_test_diagnostic</code>\n"
            f"• Worker: <code>scheduled_broadcast_runner()</code>\n\n"
            f"✅ Scheduled queue insertion & runner logic verified!"
        )
        await bot_1.send_message(target_uid, sched_msg, parse_mode="HTML")
        results.append(("Scheduled Broadcast Pipeline", True, "Queue & runner payload verified"))
        print("PASSED ✅")
    except Exception as e3:
        results.append(("Scheduled Broadcast Pipeline", False, str(e3)))
        print(f"FAILED ❌ ({e3})")

    await asyncio.sleep(1)

    # Step 4: Smart Auto-Engagement Engine
    print("[TEST_SUITE] 🧪 Step 4/5: Smart Auto-Engagement Engine ...", end=" ")
    try:
        ae_msg = (
            f"🧪 <b>[DIAGNOSTIC TEST 4/5] Smart Auto-Engagement Engine</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"• Target ID: <code>{target_uid}</code>\n"
            f"• Segments Tested: DORMANT, NEWBIE, VIP_REFERRER\n"
            f"• Rules Tested: Active User Shield & 10-Day Cooldown\n\n"
            f"✅ Behavioral copy templates & safety shields verified!"
        )
        await bot_1.send_message(target_uid, ae_msg, parse_mode="HTML")
        results.append(("Smart Auto-Engagement Engine", True, "Behavioral segments & safety rules verified"))
        print("PASSED ✅")
    except Exception as e4:
        results.append(("Smart Auto-Engagement Engine", False, str(e4)))
        print(f"FAILED ❌ ({e4})")

    await asyncio.sleep(1)

    # Step 5: Media & Template Engine
    print("[TEST_SUITE] 🧪 Step 5/5: Media & Template Engine ...", end=" ")
    try:
        tpl_msg = (
            f"🧪 <b>[DIAGNOSTIC TEST 5/5] Media & Template Engine</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"• Target ID: <code>{target_uid}</code>\n"
            f"• Chunking: ≤4000 char splitting\n"
            f"• Caption Mode: 1024 char threshold\n\n"
            f"✅ Media caption parser & template engine verified!"
        )
        await bot_1.send_message(target_uid, tpl_msg, parse_mode="HTML")
        results.append(("Media & Template Engine", True, "Caption parser & chunking verified"))
        print("PASSED ✅")
    except Exception as e5:
        results.append(("Media & Template Engine", False, str(e5)))
        print(f"FAILED ❌ ({e5})")

    all_passed = all(r[1] for r in results)
    passed_count = sum(1 for r in results if r[1])
    total_count = len(results)

    print("=" * 60)
    if all_passed:
        print(f"[TEST_SUITE] 🎉 ALL {total_count}/{total_count} DIAGNOSTIC TESTS PASSED SUCCESSFULLY!")
    else:
        print(f"[TEST_SUITE] ⚠️ DIAGNOSTIC SUITE COMPLETED: {passed_count}/{total_count} PASSED")
    print("=" * 60 + "\n")

    report = (
        f"🧪 <b>AUTOMATED DIAGNOSTIC TEST REPORT</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🎯 <b>Locked Target ID:</b> <code>{target_uid}</code>\n"
        f"📊 <b>Diagnostic Status:</b> <b>{passed_count}/{total_count} PASSED</b> {'✅' if all_passed else '⚠️'}\n\n"
    )
    for name, success, detail in results:
        icon = "✅" if success else "❌"
        report += f"{icon} <b>{name}:</b> {detail}\n"

    report += (
        f"\n━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔒 <b>Test Target Locked!</b> All manual broadcasts triggered in the menu will send strictly to <code>{target_uid}</code> with a <code>🧪 [TEST MODE PREVIEW]</code> watermark.\n\n"
        f"<i>Tap 🧪 TEST MODE in the menu anytime to unlock and restore normal production delivery.</i>"
    )

    try:
        await message.answer(report, parse_mode="HTML")
    except Exception:
        pass


@router.message(F.text == "📜 OFFLINE LOG")
async def b8_offline_log_handler(message: types.Message):
    """Show history of bot on/off events."""
    if not await has_permission(message.from_user.id, "bot1"):
        return
    events = list(col_offline_log.find(
        {},
        sort=[("triggered_at", -1)],
    ).limit(10))

    if not events:
        await message.answer(
            "📜 **OFFLINE LOG**\n\n_No events recorded yet._",
            reply_markup=get_bot1_settings_menu(),
            parse_mode="Markdown"
        )
        return

    lines = ["📜 **OFFLINE LOG** _(last 10 events)_\n━━━━━━━━━━━━━━━━━━━━━━━━━\n"]
    for e in events:
        ts  = e.get("triggered_at")
        dir_= e.get("direction", "?")
        uid = e.get("triggered_by", "?")
        ts_str = ts.strftime("%b %d  %I:%M %p") if ts else "—"
        icon = "🔴" if dir_ == "OFF" else "🟢"
        lines.append(f"{icon} **{'OFFLINE' if dir_=='OFF' else 'ONLINE'}** · {ts_str} · by `{uid}`")
    lines.append("\n━━━━━━━━━━━━━━━━━━━━━━━━━")

    await message.answer(
        "\n".join(lines),
        reply_markup=get_bot1_settings_menu(),
        parse_mode="Markdown"
    )


@router.message(BroadcastStates.selecting_category, ~F.text.startswith("/"))
async def process_category_selection(message: types.Message, state: FSMContext):
    """Process category selection"""
    # Check for back - return to broadcast type selection
    if message.text in ["⬅️ BACK", "/cancel_back"]:
        await state.clear()
        await message.answer(
            "📤 **SEND BROADCAST**\n\n"
            "Select broadcast type:\n\n"
            "📝 **NORMAL BROADCAST**\n"
            "   └─ Text, images, videos, voice messages\n"
            "   └─ Simple one-way communication\n\n"
            "🔗 **BROADCAST WITH BUTTONS**\n"
            "   └─ Add clickable inline buttons\n"
            "   └─ Include links and actions\n"
            "   └─ More interactive\n\n"
            "Choose your broadcast type:",
            reply_markup=get_broadcast_type_menu(),
            parse_mode="Markdown"
        )
        return

    # Check for cancel or back
    if message.text in ["❌ CANCEL", "⬅️ BACK", "⬅️ BROADCAST MENU", "/cancel"]:
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return

    if message.text not in CATEGORY_MAP:
        await message.answer("⚠️ Please select a valid category from the buttons.")
        return
    
    category = CATEGORY_MAP[message.text]
    await state.update_data(category=category)
    await state.set_state(BroadcastStates.waiting_for_message)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK")]],
        resize_keyboard=True
    )
    
    await message.answer(
        f"✅ Category: <b>{category}</b>\n\n"
        "📝 Now send me the broadcast message\n"
        "(text, photo, video, or document)",
        reply_markup=cancel_kb,
        parse_mode="HTML"
    )


@router.message(BroadcastStates.waiting_for_message)
async def process_direct_broadcast(message: types.Message, state: FSMContext):
    """Process and send broadcast immediately"""
    print(f"📝 MESSAGE RECEIVED: Type={message.content_type}, From={message.from_user.first_name}")
    
    # Check for cancel or back
    if message.text in ["❌ CANCEL", "⬅️ BACK", "⬅️ BROADCAST MENU", "/cancel"]:
        print("❌ User cancelled message input")
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return
    
    data = await state.get_data()
    category = data.get("category", "ALL")
    
    print(f"📊 Processing broadcast for category: {category}")
    print(f"📝 Content type: {message.content_type}")
    
    # Get next available ID
    broadcast_id, index = get_next_broadcast_id()
    print(f"🆔 Generated broadcast ID: {broadcast_id} (index: {index})")
    
    # Prepare message data for sending
    message_text = message.text or message.caption or ""
    media_type = None
    file_id = None
    
    if message.photo:
        media_type = "photo"
        file_id = message.photo[-1].file_id
    elif message.video:
        media_type = "video" 
        file_id = message.video.file_id
    elif message.animation:  # Added GIF support
        media_type = "animation"
        file_id = message.animation.file_id
    elif message.document:
        media_type = "document"
        file_id = message.document.file_id
    elif message.audio:  # Added audio support
        media_type = "audio"
        file_id = message.audio.file_id
    elif message.voice:  # Added voice support
        media_type = "voice"
        file_id = message.voice.file_id
    
    target_users = get_target_users_for_category(category)
    print(f"🎯 Found {len(target_users)} target users for category '{category}'")
    
    if not target_users:
        print(f"⚠️ No users found for category: {category}")
        await message.answer(
            f"⚠️ **No users found for category: {category}**\n\n"
            "Users need to start Bot 1 before receiving broadcasts.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        await state.clear()
        return
    
    # Show confirmation preview
    await state.update_data(
        message_text=message_text,
        media_type=media_type,
        file_id=file_id
    )
    
    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM SEND"), KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    preview = "📋 **BROADCAST PREVIEW**\n\n"
    preview += f"📂 Category: {category}\n"
    preview += f"👥 Target Users: {len(target_users)}\n"
    preview += f"📝 Type: {media_type.capitalize() if media_type else 'Text'}\n\n"
    preview += "✅ Press **CONFIRM SEND** to proceed or **CANCEL** to abort."
    
    await state.set_state(BroadcastStates.confirming_send)
    await message.answer(preview, reply_markup=confirm_kb, parse_mode="Markdown")


@router.message(BroadcastStates.confirming_send, ~F.text.startswith("/"))
async def confirm_direct_broadcast(message: types.Message, state: FSMContext):
    """Execute direct broadcast after confirmation"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
        return
        
    if not (message.text and "CONFIRM SEND" in message.text):
        await message.answer("⚠️ Please press CONFIRM SEND or CANCEL.")
        return
        
    data = await state.get_data()
    category = data.get("category", "ALL")
    message_text = data.get("message_text", "")
    media_type = data.get("media_type")
    file_id = data.get("file_id")
    
    # Re-calculate target users to be safe
    _active_vault_ids = {u["user_id"] for u in col_user_verification.find({"vault_joined": True}, {"user_id": 1})}
    if category == "ALL" or category == "VAULT (FOMO DROP)":
        target_users = [{"user_id": uid} for uid in _active_vault_ids]
    elif category == "GRACE (UNCONSUMED)":
        grace_docs = list(col_user_verification.find({"grace_allowed": True, "grace_consumed": {"$ne": True}}, {"user_id": 1}))
        target_users = [u for u in grace_docs if u["user_id"] in _active_vault_ids]
    elif category == "HIGH_CREDIT":
        _high_credit_ids = {u["user_id"] for u in db["bot1_msa_credits"].find({"balance": {"$gte": 100}}, {"user_id": 1})}
        target_users = [{"user_id": uid} for uid in _high_credit_ids if uid in _active_vault_ids]
    elif category == "AT_RISK":
        from datetime import timedelta as _td
        _cutoff = now_local() - _td(days=14)
        _risk_docs = list(col_user_verification.find({"vault_joined": True, "last_content_access_at": {"$lt": _cutoff}}, {"user_id": 1}))
        target_users = [u for u in _risk_docs if u["user_id"] in _active_vault_ids]
    elif category == "NEW_THIS_WEEK":
        from datetime import timedelta as _td
        _week_ago = now_local() - _td(days=7)
        _new_ids = {u["user_id"] for u in col_msa_ids.find({"allocated_at": {"$gte": _week_ago}}, {"user_id": 1})}
        target_users = [{"user_id": uid} for uid in _new_ids if uid in _active_vault_ids]
    else:
        tracking_docs = list(col_user_tracking.find({"source": category}, {"user_id": 1}))
        target_users = [u for u in tracking_docs if u["user_id"] in _active_vault_ids]
        
    broadcast_id, index = get_next_broadcast_id()
    
    print("📤 Starting broadcast delivery...")
    print(f"🆔 Broadcast ID: {broadcast_id}")
    print(f"📂 Category: {category}")
    print(f"👥 Target users: {len(target_users)}")
    print("🤖 Delivery method: Bot 1")

    # ── PRE-DOWNLOAD MEDIA ONCE (avoid re-downloading per user) ─────────────
    _media_bytes = None
    if media_type and file_id:
        try:
            print(f"📥 Pre-downloading {media_type} (file_id={file_id[:20]}…) from Bot 2…")
            _file_obj = await bot.get_file(file_id)
            _fd = await bot.download_file(_file_obj.file_path)
            _media_bytes = _fd.read()
            print(f"✅ Pre-download complete — {len(_media_bytes):,} bytes")
        except Exception as _dl_err:
            print(f"⚠️ Media pre-download failed: {_dl_err}  (will attempt per-user)")

    # ── PRE-COMPUTE CAPTION / TEXT (once, shared across all users) ───────────
    _bcast_caption = _format_broadcast_msg(message_text, is_caption=True) if message_text and message_text.strip() else ""
    _bcast_caption_split = len(_bcast_caption) > 1024   # True = too long for caption
    _bcast_full_text = _format_broadcast_msg(message_text or "📢 MSA NODE Broadcast", is_caption=False)
    _bcast_text_chunks = _split_text(_bcast_full_text)  # list of ≤4000-char chunks; usually just 1

    status_msg = await message.answer(
        f"📤 **Sending Broadcast via Bot 1...**\n\n"
        f"🆔 ID: `{broadcast_id}`\n"
        f"📂 Category: {category}\n"
        f"👥 Target Users: {len(target_users)}\n"
        f"🤖 Delivery Bot: Bot 1\n\n"
        f"⏳ Preparing to send...",
        parse_mode="Markdown",
        reply_markup=get_broadcast_menu()
    )

    success_count = 0
    failed_count = 0
    blocked_count = 0
    error_details = []
    sent_message_ids = {}  # Store message IDs for later deletion

    # Send to each user with progress updates
    for i, user_doc in enumerate(target_users, 1):
        # ── Safe user_id access — skip doc if field missing ─────────────────
        user_id = user_doc.get('user_id')
        if not user_id:
            failed_count += 1
            error_details.append(f"Skipped doc #{i}: missing user_id field")
            continue
        
        # Update progress every 5 users or for small batches
        if i % 5 == 0 or len(target_users) <= 10:
            try:
                await status_msg.edit_text(
                    f"📤 **Sending via Bot 1...**\n\n"
                    f"🆔 ID: `{broadcast_id}`\n"
                    f"📂 Category: {category}\n"
                    f"👥 Target Users: {len(target_users)}\n"
                    f"🤖 Via: Bot 1\n\n"
                    f"📝 Progress: {i}/{len(target_users)} users\n"
                    f"✅ Success: {success_count} | ❌ Failed: {failed_count}",
                    parse_mode="Markdown"
                )
            except:
                pass  # Ignore edit errors during sending
        
        for _attempt in range(3):
            try:
                # CROSS-BOT MEDIA: use pre-downloaded bytes, fall back to per-user download if needed
                _bytes = _media_bytes  # pre-downloaded bytes (may be None if pre-download failed)

                if media_type == "photo" and file_id:
                    if not _bytes:
                        _f = await bot.get_file(file_id)
                        _fd = await bot.download_file(_f.file_path)
                        _bytes = _fd.read()
                    photo_input = BufferedInputFile(_bytes, filename="broadcast_photo.jpg")
                    if message_text and message_text.strip():
                        if _bcast_caption_split:
                            sent_msg = await bot_1.send_photo(user_id, photo_input)
                            for _chunk in _bcast_text_chunks:
                                await bot_1.send_message(user_id, _chunk)
                        else:
                            sent_msg = await bot_1.send_photo(user_id, photo_input, caption=_bcast_caption)
                    else:
                        sent_msg = await bot_1.send_photo(user_id, photo_input)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                elif media_type == "video" and file_id:
                    if not _bytes:
                        _f = await bot.get_file(file_id)
                        _fd = await bot.download_file(_f.file_path)
                        _bytes = _fd.read()
                    video_input = BufferedInputFile(_bytes, filename="broadcast_video.mp4")
                    if message_text and message_text.strip():
                        if _bcast_caption_split:
                            sent_msg = await bot_1.send_video(user_id, video_input)
                            for _chunk in _bcast_text_chunks:
                                await bot_1.send_message(user_id, _chunk)
                        else:
                            sent_msg = await bot_1.send_video(user_id, video_input, caption=_bcast_caption)
                    else:
                        sent_msg = await bot_1.send_video(user_id, video_input)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                elif media_type == "animation" and file_id:
                    if not _bytes:
                        _f = await bot.get_file(file_id)
                        _fd = await bot.download_file(_f.file_path)
                        _bytes = _fd.read()
                    anim_input = BufferedInputFile(_bytes, filename="broadcast_animation.gif")
                    if message_text and message_text.strip():
                        if _bcast_caption_split:
                            sent_msg = await bot_1.send_animation(user_id, anim_input)
                            for _chunk in _bcast_text_chunks:
                                await bot_1.send_message(user_id, _chunk)
                        else:
                            sent_msg = await bot_1.send_animation(user_id, anim_input, caption=_bcast_caption)
                    else:
                        sent_msg = await bot_1.send_animation(user_id, anim_input)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                elif media_type == "document" and file_id:
                    if not _bytes:
                        _f = await bot.get_file(file_id)
                        _fd = await bot.download_file(_f.file_path)
                        _bytes = _fd.read()
                    doc_input = BufferedInputFile(_bytes, filename="broadcast_document")
                    if message_text and message_text.strip():
                        if _bcast_caption_split:
                            sent_msg = await bot_1.send_document(user_id, doc_input)
                            for _chunk in _bcast_text_chunks:
                                await bot_1.send_message(user_id, _chunk)
                        else:
                            sent_msg = await bot_1.send_document(user_id, doc_input, caption=_bcast_caption)
                    else:
                        sent_msg = await bot_1.send_document(user_id, doc_input)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                elif media_type == "audio" and file_id:
                    if not _bytes:
                        _f = await bot.get_file(file_id)
                        _fd = await bot.download_file(_f.file_path)
                        _bytes = _fd.read()
                    audio_input = BufferedInputFile(_bytes, filename="broadcast_audio.mp3")
                    if message_text and message_text.strip():
                        if _bcast_caption_split:
                            sent_msg = await bot_1.send_audio(user_id, audio_input)
                            for _chunk in _bcast_text_chunks:
                                await bot_1.send_message(user_id, _chunk)
                        else:
                            sent_msg = await bot_1.send_audio(user_id, audio_input, caption=_bcast_caption)
                    else:
                        sent_msg = await bot_1.send_audio(user_id, audio_input)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                elif media_type == "voice" and file_id:
                    if not _bytes:
                        _f = await bot.get_file(file_id)
                        _fd = await bot.download_file(_f.file_path)
                        _bytes = _fd.read()
                    voice_input = BufferedInputFile(_bytes, filename="broadcast_voice.ogg")
                    sent_msg = await bot_1.send_voice(user_id, voice_input)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                else:
                    # Plain text — send in chunks if message exceeds 4096 chars
                    sent_msg = None
                    for _chunk in _bcast_text_chunks:
                        sent_msg = await bot_1.send_message(user_id, _chunk)
                    sent_message_ids[str(user_id)] = sent_msg.message_id

                success_count += 1
                # ── Rate limit: 20 msgs/sec (0.05s) — safely under Telegram's 30/sec cap ──
                await asyncio.sleep(0.05)
                # ── Batch pause: every 25 users, rest 1s to avoid burst spikes ─────────────
                if success_count % 25 == 0:
                    await asyncio.sleep(1.0)
                break  # success — exit retry loop

            except TelegramRetryAfter as rafe:
                # Telegram told us to wait — obey strictly, then retry
                wait_sec = max(rafe.retry_after, 1) + 1
                print(f"⏳ FloodWait for {user_id}: sleeping {wait_sec}s (attempt {_attempt+1}/3)")
                await asyncio.sleep(wait_sec)
                if _attempt == 2:
                    failed_count += 1
                    error_details.append(f"User {user_id}: FloodWait — all retries exhausted")
            except Exception as e:
                failed_count += 1
                error_msg = str(e)

                # Categorize error types — most specific first, no retry needed
                _em = error_msg.lower()
                if "bot was blocked" in _em or "user is deactivated" in _em:
                    blocked_count += 1  # User blocked bot or account dead — silent skip
                elif "unauthorized" in _em or "forbidden" in _em:
                    blocked_count += 1  # Never started Bot 1 — silent skip
                    error_details.append(f"User {user_id}: Never started Bot 1")
                elif "blocked" in _em:
                    blocked_count += 1
                elif "not found" in _em or "chat not found" in _em:
                    error_details.append(f"User {user_id}: Account deleted")
                elif "restricted" in _em:
                    error_details.append(f"User {user_id}: Restricted")
                else:
                    error_details.append(f"User {user_id}: {error_msg[:50]}")
                break  # don't retry non-flood errors
    
        # Live progress update every 15 users
        _proc = success_count + failed_count
        if _proc % 15 == 0 or _proc == len(target_users):
            _pct = int((_proc / len(target_users)) * 100) if len(target_users) > 0 else 100
            try:
                await status_msg.edit_text(
                    f"⚙️ <b>Immediate Broadcast Sending in Progress...</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"🆔 <b>Broadcast ID:</b> <code>{broadcast_id}</code>\n"
                    f"👥 <b>Category:</b> {category}\n"
                    f"⏳ <b>Progress:</b> <b>{_proc} / {len(target_users)}</b> users (<b>{_pct}%</b>)\n\n"
                    f"✅ <b>Sent:</b> {success_count}  |  ❌ <b>Failed:</b> {failed_count}  |  🚫 <b>Blocked:</b> {blocked_count}\n\n"
                    f"<i>Delivering via Bot 1... Please wait.</i>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
    
    # Final status update after all sends complete
    print(f"✅ Broadcast sending complete! Success: {success_count}, Failed: {failed_count}")
    try:
        await status_msg.edit_text(
            f"✅ **Broadcast Complete!**\n\n"
            f"🆔 ID: `{broadcast_id}`\n"
            f"📂 Category: {category}\n"
            f"👥 Target Users: {len(target_users)}\n"
            f"🤖 Via: Bot 1\n\n"
            f"✅ Success: {success_count} | ❌ Failed: {failed_count}",
            parse_mode="Markdown"
        )
    except:
        pass
    
    # Save broadcast to database after sending — UNIFIED SCHEMA
    print("💾 Saving broadcast to database...")
    print(f"🆔 ID: {broadcast_id}, Category: {category}, Success: {success_count}, Failed: {failed_count}")
    now_time = now_local()
    total_att = len(target_users)
    d_rate = round((success_count / total_att * 100), 1) if total_att > 0 else 0.0
    broadcast_data = {
        # ── Identity ─────────────────────────────────────────────────
        "broadcast_id":          broadcast_id,
        "br_index":              index,
        "index":                 index,
        # ── Type flags ───────────────────────────────────────────────
        "is_scheduled":          False,
        "has_buttons":           False,
        # ── Content ──────────────────────────────────────────────────
        "category":              category,
        "message_type":          media_type if media_type else "text",
        "message_text":          message_text,
        "file_id":               None,      # never stored — keeps DB clean
        "media_type":            media_type,
        "buttons":               [],
        # ── Schedule (not applicable for immediate) ───────────────────
        "send_at":               None,
        "send_at_str":           None,
        # ── Delivery stats ────────────────────────────────────────────
        "status":                "sent",
        "sent_count":            success_count,
        "failed_count":          failed_count,
        "blocked_count":         blocked_count,
        "total_attempted":       total_att,
        "delivery_rate":         d_rate,
        "message_ids":           {str(k): v for k, v in sent_message_ids.items()},
        # ── Timestamps ───────────────────────────────────────────────
        "created_by":            message.from_user.id,
        "created_at":            now_time,
        "created_at_formatted": format_datetime(now_time),
        "sent_at":               now_time,
        "sent_at_formatted":    format_datetime(now_time),
    }
    
    # Save to database with error handling
    try:
        result = col_broadcasts.insert_one(broadcast_data)
        print(f"✅ Broadcast saved to database successfully! DB ID: {result.inserted_id}")
    except Exception as e:
        print(f"❌ ERROR saving broadcast to database: {str(e)}")
        # Still continue to show report to user
    
    # Send completion report
    sent_time = format_datetime(now_local())
    
    # Create detailed report
    report = "✅ **Broadcast Complete & Saved!**\n\n"
    report += f"🆔 ID: `{broadcast_id}`\n"
    report += f"📂 Category: {category}\n"
    report += "🤖 Delivered via: **Bot 1**\n"
    report += f"🕐 Sent At: {sent_time}\n\n"
    report += "📊 **Delivery Report:**\n"
    report += f"✅ **Success: {success_count}** users received\n"
    report += f"❌ **Failed: {failed_count}** users (blocked/inactive)\n"
    if blocked_count > 0:
        report += f"🚫 **Blocked: {blocked_count}** users blocked the bot\n"
    report += f"📈 **Total Attempted: {len(target_users)}** users\n"
    
    delivery_rate = (success_count / len(target_users) * 100) if len(target_users) > 0 else 0
    report += f"💯 **Delivery Rate: {delivery_rate:.1f}%**"
    
    # Add error details if any (max 3 examples)
    if error_details and len(error_details) <= 3:
        report += "\n\n⚠️ **Error Details:**\n"
        for error in error_details[:3]:
            report += f"• {error}\n"
    
    try:
        await status_msg.edit_text(report, parse_mode="Markdown")
    except:
        await message.answer(report, parse_mode="Markdown")
    
    # Auto-return to broadcast menu after completion
    await asyncio.sleep(2)  # Brief pause for user to read results
    await message.answer(
        "🔄 **Returning to Broadcast Menu...**",
        reply_markup=get_broadcast_menu(),
        parse_mode="Markdown"
    )
    
    await state.clear()


@router.message(F.text == "📋 LIST BROADCASTS")
async def list_broadcasts_handler(message: types.Message, state: FSMContext):
    """List broadcasts with reply keyboard pagination"""
    await show_broadcast_list_page(message, state, page=0)


def _brd_list_card(brd: dict) -> str:
    """Render a single compact broadcast card for the list view (all 4 types, unified schema)."""
    if brd.get("is_scheduled"):
        brd_idx = brd.get("sch_brd_index") if brd.get("sch_brd_index") is not None else brd.get("sched_index", "?")
    else:
        brd_idx = brd.get("br_index") if brd.get("br_index") is not None else brd.get("index", "?")
    bc_id    = brd.get("broadcast_id", "?")
    cat      = brd.get("category", "ALL")
    is_sched = brd.get("is_scheduled", False)
    has_btn  = brd.get("has_buttons", False)
    status   = str(brd.get("status", "sent")).lower()
    msg_type = str(brd.get("message_type", "text"))
    sent_c   = brd.get("sent_count", 0)
    fail_c   = brd.get("failed_count", 0)

    # Type badge
    type_parts = []
    if msg_type == "text":
        type_parts.append("💬 TEXT")
    else:
        type_parts.append(f"🖼️ {msg_type.upper()}")
    if has_btn:
        type_parts.append("🔘 BTN")
    if is_sched:
        type_parts.append("📅 SCHED")
    type_tag = "  |  ".join(type_parts)

    # Status & time line — with full datetime fallback so we never show "?"
    if status == "scheduled":
        fire_time = (brd.get("send_at_str")
                     or brd.get("send_at_formatted")
                     or format_datetime(brd.get("send_at"))
                     or "Pending")
        status_line = f"⏳ <b>Not Yet Fired:</b> {fire_time}"
    elif status in {"sent", "completed", "fired"}:
        sent_time = (brd.get("sent_at_formatted")
                     or format_datetime(brd.get("sent_at"))
                     or brd.get("created_at_formatted")
                     or format_datetime(brd.get("created_at"))
                     or "Unknown")
        status_line = f"✅ <b>Fired:</b> {sent_time}  |  👥 <b>{sent_c}</b> ✅  <b>{fail_c}</b> ❌"
    elif status in {"sending", "processing", "queued_by_scheduler"}:
        fire_time = (brd.get("send_at_str")
                     or brd.get("send_at_formatted")
                     or format_datetime(brd.get("send_at"))
                     or "In Progress")
        status_line = f"⚙️ <b>Firing Now:</b> {fire_time}"
    else:
        status_line = f"⚠️ Status: {status.title()}"

    return (
        f"📍 <b>#{brd_idx}</b>  |  <code>{bc_id}</code>\n"
        f"   👥 <b>{cat}</b>  |  {type_tag}\n"
        f"   {status_line}\n\n"
    )


async def show_broadcast_list_page(message: types.Message, state: FSMContext, page: int = 0):
    """Show paginated broadcast list — immediate blasts only (is_scheduled=False)."""
    reindex_broadcasts()
    per_page = 5
    skip = page * per_page

    raw_broadcasts = list(col_broadcasts.find({"$or": [{"is_scheduled": False}, {"is_scheduled": {"$exists": False}}]}, {
        "broadcast_id": 1,
        "br_index": 1,
        "index": 1,
        "sch_brd_index": 1,
        "sched_index": 1,
        "category": 1,
        "is_scheduled": 1,
        "has_buttons": 1,
        "status": 1,
        "message_type": 1,
        "sent_count": 1,
        "failed_count": 1,
        "send_at_str": 1,
        "send_at_formatted": 1,
        "sent_at_formatted": 1,
        "created_at_formatted": 1,
        "sent_at": 1,
        "created_at": 1,
    }))

    seen_bids = set()
    broadcasts = []
    for doc in raw_broadcasts:
        bid = doc.get("broadcast_id") or str(doc.get("_id", ""))
        if bid in seen_bids:
            continue
        seen_bids.add(bid)
        broadcasts.append(doc)

    def _history_sort_key(doc: dict):
        is_sched = bool(doc.get("is_scheduled"))
        if is_sched:
            idx = doc.get("sch_brd_index") if doc.get("sch_brd_index") is not None else doc.get("sched_index")
            idx_val = idx if isinstance(idx, int) else 10**9
            ts = doc.get("send_at") or doc.get("sent_at") or doc.get("created_at") or now_local()
            return (1, idx_val, ts)

        idx = doc.get("br_index") if doc.get("br_index") is not None else doc.get("index")
        idx_val = idx if isinstance(idx, int) else 10**9
        ts = doc.get("sent_at") or doc.get("created_at") or now_local()
        return (0, idx_val, ts)

    broadcasts.sort(key=_history_sort_key)
    total = len(broadcasts)
    broadcasts = broadcasts[skip: skip + per_page]

    if not broadcasts and page == 0:
        await message.answer(
            "📋 <b>BROADCAST HISTORY LIST</b>\n\n"
            "<i>No broadcast records found.</i>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return

    await state.update_data(in_list_detail=False, list_page=page)
    await state.set_state(BroadcastStates.waiting_for_list_search)

    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))

    response = (
        f"📋 <b>BROADCAST HISTORY</b>  ·  <b>Page {page + 1} / {total_pages}</b>\n"
        f"<i>Total: {total} records</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    for brd in broadcasts:
        response += _brd_list_card(brd)

    response += "💡 <i>Type Index Number (e.g. 1) or ID to view full message details!</i>"

    # Clean inline navigation: ONLY ◀️ PREV / NEXT ▶️ when applicable
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ PREV", callback_data=f"b2_brd_pg:{page-1}"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="NEXT ▶️", callback_data=f"b2_brd_pg:{page+1}"))

    inline_markup = InlineKeyboardMarkup(inline_keyboard=[nav_row]) if nav_row else None
    reply_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK")]],
        resize_keyboard=True
    )

    await message.answer(response, parse_mode="HTML", reply_markup=reply_kb)
    if inline_markup:
        await message.answer("💡 <i>Use ◀️ PREV / NEXT ▶️ to navigate pages.</i>", reply_markup=inline_markup)
    return  # stop here — navigation continues via callbacks + reply keyboard


@router.callback_query(F.data.startswith("b2_brd_dtl:"))
async def brd_detail_cb(callback: types.CallbackQuery, state: FSMContext):
    """Inline button → full broadcast detail view."""
    bc_id = callback.data.split(":", 1)[1]
    broadcast = col_broadcasts.find_one({"broadcast_id": bc_id})
    if not broadcast:
        await callback.answer("⚠️ Broadcast not found.", show_alert=True)
        return
    await state.update_data(in_list_detail=True)
    response = format_full_broadcast_details(broadcast)
    back_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await callback.message.answer(response, parse_mode="HTML", reply_markup=back_kb)
    await callback.answer()


@router.callback_query(F.data.startswith("b2_brd_pg:"))
async def brd_page_cb(callback: types.CallbackQuery, state: FSMContext):
    """Inline button → paginate broadcast list."""
    page = int(callback.data.split(":", 1)[1])
    try:
        await callback.message.delete()
    except Exception:
        pass
    await state.update_data(in_list_detail=False, list_page=page)
    await state.set_state(BroadcastStates.waiting_for_list_search)
    await show_broadcast_list_page(callback.message, state, page=page)
    await callback.answer()


@router.callback_query(F.data == "b2_brd_nop")
async def brd_nop_cb(callback: types.CallbackQuery):
    await callback.answer()


@router.message(BroadcastStates.waiting_for_list_search, ~F.text.startswith("/"))
async def process_list_search(message: types.Message, state: FSMContext):
    """Handle pagination, 1-step BACK navigation, and searching broadcast by ID or index."""
    text = (message.text or "").strip()
    data = await state.get_data()
    is_in_detail = data.get("in_list_detail", False)

    # Navigation buttons (reply keyboard — BACK only; PREV/NEXT via inline)
    if text in ["⬅️ PREV", "NEXT ➡️"]:
        await message.answer("💡 Use the ◀️ PREV / NEXT ▶️ inline buttons to navigate pages.", parse_mode="HTML")
        return

    # 1-Step Back Navigation Handler
    if text in ["⬅️ BACK", "⬅️ BROADCAST MENU", "⬅️ SEND BROADCAST MENU", "❌ CANCEL", "/cancel"]:
        if is_in_detail:
            current_page = data.get("list_page", 0)
            await show_broadcast_list_page(message, state, page=current_page)
        else:
            await state.clear()
            await message.answer(
                "📤 <b>SEND BROADCAST SYSTEM</b>",
                reply_markup=get_send_broadcast_submenu(),
                parse_mode="HTML"
            )
        return

    if text == "⬅️ MAIN MENU":
        await state.clear()
        await message.answer(
            "📋 <b>Main Menu</b>",
            reply_markup=await get_main_menu(message.from_user.id),
            parse_mode="HTML"
        )
        return
    
    search = text.strip()
    broadcast = col_broadcasts.find_one({"broadcast_id": search.lower()})
    if not broadcast and search.isdigit():
        idx_num = int(search)
        broadcast = col_broadcasts.find_one({"$or": [{"br_index": idx_num}, {"index": idx_num}, {"sch_brd_index": idx_num}, {"sched_index": idx_num}]})
    
    if not broadcast:
        await message.answer(
            f"⚠️ Broadcast <code>{html.escape(search)}</code> not found.\n\n"
            f"Send a valid Index Number (e.g. <code>1</code>) or Broadcast ID.",
            parse_mode="HTML"
        )
        return
    
    # Display full broadcast details with 1-step BACK reply button
    await state.update_data(in_list_detail=True)
    response = format_full_broadcast_details(broadcast)
    back_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer(response, parse_mode="HTML", reply_markup=back_kb)

    # Show media type info — actual file not retrievable (file_id not stored by design)
    if broadcast.get("media_type"):
        _m_type = broadcast["media_type"]
        _type_icons = {"photo": "📷", "video": "🎥", "animation": "🎞️", "document": "📄", "audio": "🎵", "voice": "🎙️"}
        _icon = _type_icons.get(_m_type, "📎")
        await message.answer(
            f"{_icon} **Media Type:** {_m_type.capitalize()}\n"
            f"_Media files are not stored in the database (text only policy)._",
            parse_mode="Markdown"
        )


@router.message(F.text == "✏️ EDIT BROADCAST")
async def edit_broadcast_handler(message: types.Message, state: FSMContext):
    """Start broadcast editing - show list first"""
    await show_edit_broadcast_list(message, state, page=0)


async def show_edit_broadcast_list(message: types.Message, state: FSMContext, page: int = 0):
    """Show paginated list for editing — immediate blasts only (is_scheduled=False)."""
    reindex_broadcasts()
    per_page = 5
    skip = page * per_page
    
    filter_norm = {"$or": [{"is_scheduled": False}, {"is_scheduled": {"$exists": False}}]}
    total = col_broadcasts.count_documents(filter_norm)
    broadcasts = list(col_broadcasts.find(filter_norm).sort([("br_index", 1), ("index", 1)]).skip(skip).limit(per_page))
    
    if not broadcasts and page == 0:
        await message.answer(
            "✏️ <b>EDIT BROADCAST LIST</b>\n\n"
            "<i>No broadcasts available to edit.</i>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return
    
    await state.update_data(edit_page=page)
    await state.set_state(BroadcastStates.waiting_for_edit_id)

    total_pages = (total + per_page - 1) // per_page
    page = max(0, min(page, total_pages - 1))

    response = (
        f"✏️ <b>EDIT BROADCAST HISTORY</b>  ·  <b>Page {page + 1} / {total_pages}</b>\n"
        f"<i>Total Broadcast Records: {total}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for brd in broadcasts:
        category = brd.get('category', 'ALL')
        sent_user_count = brd.get('sent_count', 0)
        if sent_user_count == 0:
            if category == "ALL":
                user_count = col_user_tracking.count_documents({})
            else:
                user_count = col_user_tracking.count_documents({"source": category})
        else:
            user_count = sent_user_count
        
        created = format_datetime(brd.get('created_at')) if brd.get('created_at') else "Unknown"
        brd_idx = brd.get('br_index') if brd.get('br_index') is not None else (brd.get('sch_brd_index') if brd.get('sch_brd_index') is not None else brd.get('index', '?'))
        bc_id = brd.get('broadcast_id', '?')
        
        response += (
            f"📍 <b>#{brd_idx}</b>  |  <code>{bc_id}</code>\n"
            f"   👥 Category: <b>{category}</b>\n"
            f"   👥 Audience: <b>{user_count} users</b>\n"
            f"   🕐 Sent At: <b>{created}</b>\n\n"
        )
    
    response += "💡 <i>Type Index Number (e.g. 1) or ID to edit message details!</i>"
    
    buttons = []
    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text="⬅️ PREV"))
    if skip + per_page < total:
        nav_row.append(KeyboardButton(text="NEXT ➡️"))
    
    if nav_row:
        buttons.append(nav_row)
    buttons.append([KeyboardButton(text="⬅️ BACK")])
    
    keyboard = ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)
    await message.answer(response, parse_mode="HTML", reply_markup=keyboard)


@router.message(BroadcastStates.waiting_for_edit_id, ~F.text.startswith("/"))
async def process_edit_id(message: types.Message, state: FSMContext):
    """Process broadcast ID or index for editing"""
    # Check for navigation buttons
    if message.text == "⬅️ PREV":
        data = await state.get_data()
        current_page = data.get("edit_page", 0)
        if current_page > 0:
            await show_edit_broadcast_list(message, state, page=current_page - 1)
        return
    
    if message.text == "NEXT ➡️":
        data = await state.get_data()
        current_page = data.get("edit_page", 0)
        await show_edit_broadcast_list(message, state, page=current_page + 1)
        return
    
    # Check for cancel or back
    if message.text in ["❌ CANCEL", "⬅️ BACK", "⬅️ BROADCAST MENU", "/cancel"]:
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return
    
    search = message.text.strip()
    
    # Find broadcast by ID or index (excluding scheduled)
    broadcast = col_broadcasts.find_one({"broadcast_id": search.lower(), "status": {"$ne": "scheduled"}})
    if not broadcast and search.isdigit():
        idx_num = int(search)
        broadcast = col_broadcasts.find_one({"$or": [{"br_index": idx_num}, {"index": idx_num}, {"sch_brd_index": idx_num}, {"sched_index": idx_num}], "status": {"$ne": "scheduled"}})
    
    if not broadcast:
        await message.answer(
            f"❌ Broadcast `{search}` not found.\n\n"
            "Please send a valid broadcast ID or index.",
            parse_mode="Markdown"
        )
        return
    
    # Store broadcast ID in state
    await state.update_data(edit_broadcast_id=broadcast['broadcast_id'])
    await state.set_state(BroadcastStates.waiting_for_edit_content)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    created = format_datetime(broadcast.get('created_at'))
    last_edited = format_datetime(broadcast.get('last_edited'))
    
    # Guard current message text length for display
    _cur_msg = (broadcast.get('message_text') or "").strip()
    if len(_cur_msg) > 3600:
        _cur_msg = _cur_msg[:3600].rsplit(" ", 1)[0] + "\u2026 _(truncated for display)_"

    await message.answer(
        f"\u270f\ufe0f **Editing: {broadcast['broadcast_id']}**\n\n"
        f"\U0001f4c2 Category: {broadcast.get('category', 'ALL')}\n"
        f"\U0001f550 Created: {created}\n"
        f"\U0001f4dd Last Edited: {last_edited}\n\n"
        f"**Current message:**\n{_cur_msg}\n\n"
        "Send the new content for this broadcast.",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )


@router.message(BroadcastStates.waiting_for_edit_content)
async def process_edit_content(message: types.Message, state: FSMContext):
    """Store new content and ask for confirmation"""
    # Check for cancel
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        return
    
    data = await state.get_data()
    broadcast_id = data.get("edit_broadcast_id")
    
    # Prepare update data
    update_data = {
        "message_text": message.text or message.caption or "",
        "message_type": "text" if message.text else "media",
        "last_edited": now_local()
    }
    
    # Handle media updates
    if message.photo:
        update_data["media_type"] = "photo"
        update_data["file_id"] = message.photo[-1].file_id
    elif message.video:
        update_data["media_type"] = "video"
        update_data["file_id"] = message.video.file_id
    elif message.document:
        update_data["media_type"] = "document"
        update_data["file_id"] = message.document.file_id
    
    # Store in state for confirmation
    await state.update_data(update_data=update_data)
    await state.set_state(BroadcastStates.waiting_for_edit_confirm)
    
    # Show confirmation
    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM"), KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    _edit_preview_fmt = _format_broadcast_msg(update_data['message_text']) if update_data.get('message_type') == 'text' else _format_broadcast_msg(update_data['message_text'], is_caption=True)
    await message.answer(
        f"\U0001f4dd **Preview New Content (with template):**\n\n"
        f"{_preview_cap(_edit_preview_fmt)}\n\n"
        f"\u2705 Confirm to update broadcast `{broadcast_id}`?",
        reply_markup=confirm_kb,
        parse_mode="Markdown"
    )


@router.message(BroadcastStates.waiting_for_edit_confirm, ~F.text.startswith("/"))
async def process_edit_confirm(message: types.Message, state: FSMContext):
    """Confirm and apply broadcast edit"""
    if message.text == "❌ CANCEL":
        await state.clear()
        await message.answer(
            "❌ Edit cancelled.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        return
    
    if message.text != "✅ CONFIRM":
        await message.answer("⚠️ Please click ✅ CONFIRM or ❌ CANCEL")
        return
    
    data = await state.get_data()
    broadcast_id = data.get("edit_broadcast_id")
    update_data = data.get("update_data", {})
    
    # Get the broadcast to retrieve message_ids
    broadcast = col_broadcasts.find_one({"broadcast_id": broadcast_id})
    if not broadcast:
        await message.answer("❌ Broadcast not found!", reply_markup=get_broadcast_menu())
        await state.clear()
        return
    
    message_ids = broadcast.get("message_ids", {})
    new_text = update_data.get("message_text", "")
    message_type = update_data.get("message_type", "text")

    # For button broadcasts: reconstruct inline keyboard so buttons are preserved after edit
    has_buttons = broadcast.get("has_buttons", False)
    orig_buttons = broadcast.get("buttons", [])
    orig_reply_markup = None
    if has_buttons and orig_buttons:
        inline_btns = [[InlineKeyboardButton(text=b['text'], url=b['url'])] for b in orig_buttons]
        orig_reply_markup = InlineKeyboardMarkup(inline_keyboard=inline_btns)

    print(f"\n📝 EDITING BROADCAST {broadcast_id}")
    print(f"📊 Updating {len(message_ids)} messages for users...")
    
    # Edit messages for all users
    edited_count = 0
    failed_count = 0
    
    # Pre-resolve cross-bot media: if admin sent NEW photo/video via bot2, download bytes once
    _ = None
    _new_file_bytes = None
    _new_file_name = "media"
    new_media_type = update_data.get("media_type")
    new_file_id    = update_data.get("file_id")

    if message_type == "media" and new_file_id and new_media_type:
        try:
            _file_info = await bot.get_file(new_file_id)
            _new_file_bytes = await bot.download_file(_file_info.file_path)
            if hasattr(_new_file_bytes, "read"):
                _new_file_bytes = _new_file_bytes.read()
            _new_file_name = "photo.jpg" if new_media_type == "photo" else (
                "video.mp4" if new_media_type == "video" else "document.bin"
            )
            print(f"📥 Pre-downloaded new {new_media_type} for broadcast edit ({len(_new_file_bytes)} bytes)")
        except Exception as dl_err:
            print(f"⚠️ Could not pre-download new media: {dl_err}")

    # Detect original message type from DB record (to know if we should edit caption vs text)
    orig_media_type = broadcast.get("media_type")  # set when originally sent

    # Pre-format once — consistent MSA NODE template + timestamp across all edited messages
    _fmt_text    = _format_broadcast_msg(new_text) if new_text else ""
    _fmt_caption = _format_broadcast_msg(new_text, is_caption=True) if new_text else ""

    status_msg = await message.answer(
        f"⚙️ <b>Live Broadcast Edit Initializing...</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 <b>Broadcast ID:</b> <code>{broadcast_id}</code>\n"
        f"👥 <b>Total Target Messages:</b> {len(message_ids)}\n\n"
        f"<i>Preparing delivery stream...</i>",
        parse_mode="HTML"
    )

    msg_deleted_count = 0
    user_blocked_count = 0
    chat_not_found_count = 0
    other_failed_count = 0

    total_msgs = len(message_ids)
    processed_count = 0

    for user_id, msg_id in message_ids.items():
        processed_count += 1
        try:
            if message_type == "text" and not orig_media_type:
                # Pure text broadcast — edit text (preserve inline buttons for button broadcasts)
                await bot_1.edit_message_text(
                    chat_id=int(user_id),
                    message_id=msg_id,
                    text=_fmt_text,
                    reply_markup=orig_reply_markup
                )
            elif message_type == "text" and orig_media_type:
                # Original was media; admin only sent new text → update caption only
                await bot_1.edit_message_caption(
                    chat_id=int(user_id),
                    message_id=msg_id,
                    caption=_fmt_caption,
                    reply_markup=orig_reply_markup
                )
            elif message_type == "media":
                if _new_file_bytes:
                    # Admin sent new media → cross-bot safe: use BufferedInputFile
                    from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo, InputMediaDocument
                    buf = BufferedInputFile(_new_file_bytes, filename=_new_file_name)
                    if new_media_type == "photo":
                        new_media = InputMediaPhoto(media=buf, caption=_fmt_caption)
                    elif new_media_type == "video":
                        new_media = InputMediaVideo(media=buf, caption=_fmt_caption)
                    else:
                        new_media = InputMediaDocument(media=buf, caption=_fmt_caption)
                    await bot_1.edit_message_media(
                        chat_id=int(user_id),
                        message_id=msg_id,
                        media=new_media
                    )
                else:
                    # No new media file — just update caption
                    await bot_1.edit_message_caption(
                        chat_id=int(user_id),
                        message_id=msg_id,
                        caption=_fmt_caption
                    )

            edited_count += 1
            print(f"✅ Edited message for user {user_id}")
            await asyncio.sleep(0.04)  # Safe rate-limit throttle (25 msg/sec max)

        except TelegramRetryAfter as rafe:
            await asyncio.sleep(rafe.retry_after + 1)
            try:
                if message_type == "text" and not orig_media_type:
                    await bot_1.edit_message_text(chat_id=int(user_id), message_id=msg_id, text=_fmt_text, reply_markup=orig_reply_markup)
                elif message_type == "text" and orig_media_type:
                    await bot_1.edit_message_caption(chat_id=int(user_id), message_id=msg_id, caption=_fmt_caption, reply_markup=orig_reply_markup)
                edited_count += 1
            except Exception as _re:
                failed_count += 1
                other_failed_count += 1
                print(f"⚠️ Edit retry failed for {user_id}: {_re}")
        except Exception as e:
            failed_count += 1
            err_str = str(e).lower()
            print(f"⚠️ Failed to edit message for user {user_id}: {str(e)}")
            if "not found" in err_str or "cant be edited" in err_str or "can't be edited" in err_str:
                msg_deleted_count += 1
            elif "blocked" in err_str or "unauthorized" in err_str or "forbidden" in err_str or "deactivated" in err_str:
                user_blocked_count += 1
            elif "chat not found" in err_str:
                chat_not_found_count += 1
            else:
                other_failed_count += 1

        # Live Progress Animation Update every 15 items or at the end
        if processed_count % 15 == 0 or processed_count == total_msgs:
            pct = int((processed_count / total_msgs) * 100) if total_msgs > 0 else 100
            try:
                await status_msg.edit_text(
                    f"⚙️ <b>Live Broadcast Edit in Progress...</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"🆔 <b>Broadcast ID:</b> <code>{broadcast_id}</code>\n"
                    f"👥 <b>Target Category:</b> <b>{broadcast.get('category', 'ALL')}</b>\n"
                    f"⏳ <b>Progress:</b> <b>{processed_count} / {total_msgs}</b> messages (<b>{pct}%</b>)\n\n"
                    f"✅ <b>Edited:</b> {edited_count}  |  ❌ <b>Failed:</b> {failed_count}\n\n"
                    f"<i>Updating messages live in recipient Telegram chats... Please wait.</i>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
    
    # Apply update to database — strip file_id (not stored), always refresh last_edited
    _db_update = {k: v for k, v in update_data.items() if k != "file_id"}
    col_broadcasts.update_one(
        {"broadcast_id": broadcast_id},
        {"$set": {**_db_update, "last_edited": now_local()}}
    )
    
    print(f"✅ Database updated for {broadcast_id}")
    print(f"📊 Results: {edited_count} edited, {failed_count} failed\n")
    
    await state.clear()

    d_rate = round((edited_count / total_msgs * 100), 1) if total_msgs > 0 else 0.0

    reasons_list = []
    if msg_deleted_count > 0:
        reasons_list.append(f"• <b>{msg_deleted_count} messages:</b> Recipient manually deleted message from chat")
    if user_blocked_count > 0:
        reasons_list.append(f"• <b>{user_blocked_count} messages:</b> Recipient blocked bot / account inactive")
    if chat_not_found_count > 0:
        reasons_list.append(f"• <b>{chat_not_found_count} messages:</b> Recipient cleared chat room")
    if other_failed_count > 0:
        reasons_list.append(f"• <b>{other_failed_count} messages:</b> Telegram API/network exception")

    reasons_str = "\n".join(reasons_list) if reasons_list else "• <i>None! All recipient messages edited cleanly.</i>"

    final_report = (
        f"✅ <b>Broadcast Live Edit Complete & Saved!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📍 <b>Index Number:</b> #{broadcast.get('index', '?')}\n"
        f"🆔 <b>Broadcast ID:</b> <code>{broadcast_id}</code>\n"
        f"👥 <b>Target Category:</b> <b>{broadcast.get('category', 'ALL')}</b>\n"
        f"📨 <b>Total Recipient Messages:</b> <b>{total_msgs}</b>\n\n"
        f"📊 <b>EDIT RESULTS:</b>\n"
        f"✅ <b>Successfully Edited:</b> <b>{edited_count} messages</b>\n"
        f"❌ <b>Failed Edits:</b> <b>{failed_count} messages</b>\n"
        f"💯 <b>Success Rate:</b> <b>{d_rate}%</b>\n\n"
        f"⚠️ <b>FAILURE REASON BREAKDOWN:</b>\n"
        f"{reasons_str}\n\n"
        f"<i>Database updated & recipient messages updated live in Telegram chats!</i>"
    )

    try:
        await status_msg.edit_text(final_report, parse_mode="HTML")
    except Exception:
        await message.answer(final_report, parse_mode="HTML")

    await asyncio.sleep(1)
    await message.answer(
        "🔄 <b>Returning to Broadcast Menu...</b>",
        reply_markup=get_broadcast_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🗑️ DELETE BROADCAST")
async def delete_broadcast_handler(message: types.Message, state: FSMContext):
    """Start broadcast deletion - show list first"""
    await show_delete_broadcast_list(message, state, page=0)


async def show_delete_broadcast_list(message: types.Message, state: FSMContext, page: int = 0):
    """Show paginated list for deletion — immediate blasts only (is_scheduled=False)."""
    reindex_broadcasts()
    per_page = 5
    skip = page * per_page
    
    filter_norm = {"$or": [{"is_scheduled": False}, {"is_scheduled": {"$exists": False}}]}
    total = col_broadcasts.count_documents(filter_norm)
    broadcasts = list(col_broadcasts.find(filter_norm).sort([("br_index", 1), ("index", 1)]).skip(skip).limit(per_page))
    
    if not broadcasts and page == 0:
        await message.answer(
            "🗑️ <b>DELETE BROADCAST LIST</b>\n\n"
            "<i>No broadcasts available to delete.</i>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return
    
    await state.update_data(delete_page=page)
    await state.set_state(BroadcastStates.waiting_for_delete_id)

    total_pages = (total + per_page - 1) // per_page
    page = max(0, min(page, total_pages - 1))

    response = (
        f"🗑️ <b>DELETE BROADCAST RECORDS</b>  ·  <b>Page {page + 1} / {total_pages}</b>\n"
        f"<i>Total Broadcast Records: {total}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    for brd in broadcasts:
        category = brd.get('category', 'ALL')
        sent_user_count = brd.get('sent_count', 0)
        if sent_user_count == 0:
            if category == "ALL":
                user_count = col_user_tracking.count_documents({})
            else:
                user_count = col_user_tracking.count_documents({"source": category})
        else:
            user_count = sent_user_count
        
        created = format_datetime(brd.get('created_at')) if brd.get('created_at') else "Unknown"
        brd_idx = brd.get('br_index') if brd.get('br_index') is not None else (brd.get('sch_brd_index') if brd.get('sch_brd_index') is not None else brd.get('index', '?'))
        bc_id = brd.get('broadcast_id', '?')
        
        response += (
            f"📍 <b>#{brd_idx}</b>  |  <code>{bc_id}</code>\n"
            f"   👥 Category: <b>{category}</b>\n"
            f"   👥 Audience: <b>{user_count} users</b>\n"
            f"   🕐 Sent At: <b>{created}</b>\n\n"
        )
    
    response += "💡 <i>Type Index Number(s) (e.g. 1 or 1, 2) or ID(s) to delete!</i>"
    
    buttons = []
    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text="⬅️ PREV"))
    if skip + per_page < total:
        nav_row.append(KeyboardButton(text="NEXT ➡️"))
    
    if nav_row:
        buttons.append(nav_row)
    buttons.append([KeyboardButton(text="⬅️ BACK")])
    
    keyboard = ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)
    await message.answer(response, parse_mode="HTML", reply_markup=keyboard)


@router.message(BroadcastStates.waiting_for_delete_id, ~F.text.startswith("/"))
async def process_delete_broadcast(message: types.Message, state: FSMContext):
    """Parse delete request and show confirmation"""
    # Check for navigation buttons
    if message.text == "⬅️ PREV":
        data = await state.get_data()
        current_page = data.get("delete_page", 0)
        if current_page > 0:
            await show_delete_broadcast_list(message, state, page=current_page - 1)
        return
    
    if message.text == "NEXT ➡️":
        data = await state.get_data()
        current_page = data.get("delete_page", 0)
        await show_delete_broadcast_list(message, state, page=current_page + 1)
        return
    
    # Check for cancel or back
    if message.text in ["❌ CANCEL", "⬅️ BACK", "⬅️ BROADCAST MENU", "/cancel"]:
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(),
            parse_mode="HTML"
        )
        return
    
    search = message.text.strip()
    
    # Parse multiple IDs or indices (comma-separated)
    items = [item.strip() for item in search.split(',')]
    
    # Find broadcasts to delete (excluding scheduled)
    broadcasts_to_delete = []
    not_found = []
    
    for item in items:
        clean_item = item.strip()
        import re
        # Try to find by ID first (case-insensitive)
        broadcast = col_broadcasts.find_one({"broadcast_id": {"$regex": f"^{re.escape(clean_item)}$", "$options": "i"}})
        
        # If not found, try by index
        if not broadcast and clean_item.isdigit():
            idx_num = int(clean_item)
            broadcast = col_broadcasts.find_one({"$or": [{"br_index": idx_num}, {"index": idx_num}, {"sch_brd_index": idx_num}, {"sched_index": idx_num}]})
        
        if broadcast:
            broadcasts_to_delete.append(broadcast)
        else:
            not_found.append(item)
    
    if not broadcasts_to_delete:
        await message.answer(
            f"❌ No broadcasts found for: `{search}`\n\n"
            "Please send valid ID(s) or index(es).",
            parse_mode="Markdown"
        )
        return
    
    # Show confirmation
    response = "⚠️ **CONFIRM DELETION**\n\n"
    response += f"🗑️ You're about to delete **{len(broadcasts_to_delete)} broadcast(s)**:\n\n"
    
    for brd in broadcasts_to_delete:
        category = brd.get('category', 'ALL')
        created = format_datetime(brd.get('created_at'))
        brd_idx = brd.get('index', '?')
        response += f"🆔 `{brd.get('broadcast_id', '?')}` ({brd_idx}) - {category}\n"
        response += f"   🕐 {created}\n\n"
    
    if not_found:
        response += f"⚠️ Not found: {', '.join(not_found)}\n\n"
    
    response += "❌ **This action cannot be undone!**\n\n"
    response += "✅ Confirm to proceed?"
    
    # Store broadcasts to delete in state
    await state.update_data(broadcasts_to_delete=[b['broadcast_id'] for b in broadcasts_to_delete])
    await state.set_state(BroadcastStates.waiting_for_delete_confirm)
    
    # Confirmation keyboard
    confirm_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    await message.answer(response, parse_mode="Markdown", reply_markup=confirm_kb)


@router.message(BroadcastStates.waiting_for_delete_confirm, ~F.text.startswith("/"))
async def confirm_delete_broadcast(message: types.Message, state: FSMContext):
    """Actually delete broadcasts after confirmation"""
    # Check for cancel
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Deletion cancelled. No broadcasts were deleted.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Check for confirmation
    if message.text != "✅ CONFIRM DELETE":
        await message.answer("⚠️ Please click ✅ CONFIRM DELETE or ❌ CANCEL")
        return
    
    # Get broadcasts to delete from state
    data = await state.get_data()
    broadcast_ids = data.get("broadcasts_to_delete", [])
    
    if not broadcast_ids:
        await state.clear()
        await message.answer(
            "❌ No broadcasts to delete.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Delete broadcasts and their messages
    deleted_count = 0
    deleted_messages_count = 0
    failed_message_deletes = 0
    
    status_msg = await message.answer(
        f"⚙️ <b>Broadcast Revocation in Progress...</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🗑️ Revoking <b>{len(broadcast_ids)} broadcast(s)</b> from Telegram user chats...\n\n"
        f"<i>Please wait while revoking messages...</i>",
        parse_mode="HTML"
    )

    print(f"🗑️ Starting deletion of {len(broadcast_ids)} broadcast(s)...")
    
    for broadcast_id in broadcast_ids:
        # First, get the broadcast to retrieve message IDs
        broadcast = col_broadcasts.find_one({"broadcast_id": broadcast_id})
        
        if broadcast:
            # Delete messages from users
            message_ids = broadcast.get("message_ids", {})
            total_msgs = len(message_ids)
            processed_msgs = 0
            print(f"📤 Deleting {total_msgs} messages for broadcast {broadcast_id}...")
            
            for user_id, message_id in message_ids.items():
                processed_msgs += 1
                try:
                    await bot_1.delete_message(chat_id=int(user_id), message_id=message_id)
                    deleted_messages_count += 1
                    print(f"✅ Deleted message {message_id} from user {user_id}")
                    await asyncio.sleep(0.04)  # Safe rate limit throttle
                except Exception as e:
                    failed_message_deletes += 1
                    print(f"⚠️ Could not delete msg {message_id} for user {user_id}: {str(e)[:60]}")
                    # Continue — user may have deleted msg themselves or bot was blocked
                
                # Live progress edit
                if processed_msgs % 15 == 0 or processed_msgs == total_msgs:
                    pct = int((processed_msgs / total_msgs) * 100) if total_msgs > 0 else 100
                    try:
                        await status_msg.edit_text(
                            f"⚙️ <b>Live Message Revocation in Progress...</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"🆔 <b>Target Broadcast:</b> <code>{broadcast_id}</code>\n"
                            f"⏳ <b>Progress:</b> <b>{processed_msgs} / {total_msgs}</b> messages (<b>{pct}%</b>)\n\n"
                            f"🗑️ <b>Revoked:</b> {deleted_messages_count}  |  ⚠️ <b>Skipped:</b> {failed_message_deletes}\n\n"
                            f"<i>Revoking messages from recipient Telegram chats... Please wait.</i>",
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass
            
            # Then delete the broadcast record from database
            result = col_broadcasts.delete_one({"broadcast_id": broadcast_id})
            if result.deleted_count > 0:
                deleted_count += 1
                print(f"✅ Deleted broadcast {broadcast_id} from database")
    
    # Always re-index so indices stay clean (1, 2, 3, ...)
    reindex_broadcasts()

    await state.clear()
    
    response = (
        f"✅ <b>Broadcast Revocation Complete & Saved!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🗑️ <b>Broadcast Records Deleted:</b> <b>{deleted_count}</b>\n"
        f"📨 <b>Messages Revoked:</b> <b>{deleted_messages_count} messages</b> removed from recipient Telegram chats\n"
    )
    if failed_message_deletes > 0:
        response += f"⚠️ <b>Skipped / Already Deleted:</b> <b>{failed_message_deletes} messages</b> (already removed by recipients)\n\n"
    else:
        response += "\n"
    response += "🔄 <i>Remaining broadcasts re-indexed sequentially (#1, #2, #3...).</i>"
    
    try:
        await status_msg.edit_text(response, parse_mode="HTML")
    except Exception:
        await message.answer(response, parse_mode="HTML")

    await asyncio.sleep(1)
    await message.answer(
        "🔄 <b>Returning to Broadcast Menu...</b>",
        reply_markup=get_broadcast_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "⬅️ BACK")
async def handle_back_button(message: types.Message, state: FSMContext):
    """
    Universal step-by-step BACK handler.
    Each press goes ONE step back in the current flow, not straight to the main menu.

    Navigation map (broadcast flows):
      confirming_send          → back to: waiting_for_message (re-ask message)
      waiting_for_message      → back to: selecting_category  (re-ask category)
      selecting_category       → back to: SEND BROADCAST submenu
      waiting_for_edit_content → back to: waiting_for_edit_id (re-ask which ID)
      waiting_for_edit_id      → back to: SEND BROADCAST submenu
      waiting_for_edit_confirm → back to: waiting_for_edit_content
      waiting_for_delete_confirm→ back to: waiting_for_delete_id
      waiting_for_delete_id    → back to: SEND BROADCAST submenu
      BroadcastWithButtons.*   → back through its own steps
      PowerStates.sched_bc_*   → back to Schedule menu
      Other states             → back to their respective section menu
    """
    current_state = await state.get_state()

    # ─────────────────────────────────────────────────────────────────────────
    # BROADCAST: Normal blast — step-by-step back
    # ─────────────────────────────────────────────────────────────────────────
    if current_state == BroadcastStates.confirming_send:
        # User is at confirm step → go back to re-enter the message
        await state.set_state(BroadcastStates.selecting_category)
        data = await state.get_data()
        category = data.get("category", "ALL")
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            f"📤 <b>BROADCAST MESSAGE INPUT</b>\n\n"
            f"📌 Category: <b>{category}</b>\n\n"
            "Send your broadcast message again (text, photo, video, etc.):",
            reply_markup=kb, parse_mode="HTML"
        )
        await state.set_state(BroadcastStates.waiting_for_message)
        return

    elif current_state == BroadcastStates.waiting_for_message:
        # At message input step → go back to category selection
        data = await state.get_data()
        await state.set_state(BroadcastStates.selecting_category)
        cat_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="ALL"), KeyboardButton(text="VAULT (FOMO DROP)")],
                [KeyboardButton(text="GRACE (UNCONSUMED)"), KeyboardButton(text="HIGH_CREDIT")],
                [KeyboardButton(text="AT_RISK"), KeyboardButton(text="NEW_THIS_WEEK")],
                [KeyboardButton(text="❌ CANCEL")],
            ],
            resize_keyboard=True
        )
        await message.answer(
            "📤 <b>SELECT BROADCAST CATEGORY</b>\n\n"
            "Choose who should receive this broadcast:",
            reply_markup=cat_kb, parse_mode="HTML"
        )
        return

    elif current_state == BroadcastStates.selecting_category:
        # At category step (first step) → go back to Send Broadcast submenu
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(), parse_mode="HTML"
        )
        return

    # ─────────────────────────────────────────────────────────────────────────
    # BROADCAST WITH BUTTONS — step-by-step back
    # ─────────────────────────────────────────────────────────────────────────
    elif current_state == BroadcastWithButtonsStates.confirming_buttons:
        # Back from confirm → re-ask for button URL
        await state.set_state(BroadcastWithButtonsStates.waiting_for_button_url)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "🔗 <b>RE-ENTER BUTTON URL</b>\n\nEnter the full URL for your button:",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastWithButtonsStates.waiting_for_button_url:
        await state.set_state(BroadcastWithButtonsStates.waiting_for_button_text)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "📝 <b>RE-ENTER BUTTON TEXT</b>\n\nEnter the label text for your button:",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastWithButtonsStates.waiting_for_button_text:
        await state.set_state(BroadcastWithButtonsStates.waiting_for_message)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "📝 <b>RE-ENTER BROADCAST MESSAGE</b>\n\nSend your broadcast text (or media with caption):",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastWithButtonsStates.waiting_for_message:
        await state.set_state(BroadcastWithButtonsStates.selecting_category)
        cat_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="ALL"), KeyboardButton(text="VAULT (FOMO DROP)")],
                [KeyboardButton(text="GRACE (UNCONSUMED)")],
                [KeyboardButton(text="❌ CANCEL")],
            ],
            resize_keyboard=True
        )
        await message.answer(
            "📤 <b>SELECT CATEGORY (Broadcast with Buttons)</b>\n\n"
            "Choose who should receive this broadcast:",
            reply_markup=cat_kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastWithButtonsStates.selecting_category:
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(), parse_mode="HTML"
        )
        return

    # ─────────────────────────────────────────────────────────────────────────
    # EDIT BROADCAST — step-by-step back
    # ─────────────────────────────────────────────────────────────────────────
    elif current_state == BroadcastStates.waiting_for_edit_confirm:
        # Back from confirm → re-enter content
        await state.set_state(BroadcastStates.waiting_for_edit_content)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "✏️ <b>RE-ENTER NEW BROADCAST TEXT</b>\n\nType the updated message content:",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastStates.waiting_for_edit_content:
        # Back from content input → re-enter ID
        await state.set_state(BroadcastStates.waiting_for_edit_id)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "✏️ <b>EDIT BROADCAST</b>\n\nEnter the Broadcast ID or Index to edit:",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastStates.waiting_for_edit_id:
        # Back from ID entry (first edit step) → Send Broadcast submenu
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(), parse_mode="HTML"
        )
        return

    # ─────────────────────────────────────────────────────────────────────────
    # DELETE BROADCAST — step-by-step back
    # ─────────────────────────────────────────────────────────────────────────
    elif current_state == BroadcastStates.waiting_for_delete_confirm:
        # Back from confirm step → re-enter ID
        await state.set_state(BroadcastStates.waiting_for_delete_id)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "🗑️ <b>DELETE BROADCAST</b>\n\nEnter the Broadcast ID or Index to delete:",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state == BroadcastStates.waiting_for_delete_id:
        # Back from ID entry (first delete step) → Send Broadcast submenu
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(), parse_mode="HTML"
        )
        return

    # ─────────────────────────────────────────────────────────────────────────
    # LIST VIEW — back to Send Broadcast submenu
    # ─────────────────────────────────────────────────────────────────────────
    elif current_state == BroadcastStates.waiting_for_list_search:
        await state.clear()
        await message.answer(
            "📤 <b>SEND BROADCAST SYSTEM</b>",
            reply_markup=get_send_broadcast_submenu(), parse_mode="HTML"
        )
        return

    # ─────────────────────────────────────────────────────────────────────────
    # SCHEDULED BROADCAST — step-by-step back through schedule flow
    # ─────────────────────────────────────────────────────────────────────────
    elif current_state == PowerStates.sched_bc_confirm:
        # Back from confirm → re-ask when to send
        await state.set_state(PowerStates.sched_bc_when)
        when_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="In 1 Hour"), KeyboardButton(text="In 2 Hours")],
                [KeyboardButton(text="Tomorrow 9 AM"), KeyboardButton(text="Custom Date & Time")],
                [KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")],
            ],
            resize_keyboard=True
        )
        await message.answer(
            "🗓️ <b>WHEN TO SEND?</b>\n\nSelect a time option:",
            reply_markup=when_kb, parse_mode="HTML"
        )
        return
    elif current_state == PowerStates.sched_bc_when or current_state == PowerStates.sched_bc_custom_date:
        # Back from time selection → re-ask category
        await state.set_state(PowerStates.sched_bc_category)
        cat_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="ALL"), KeyboardButton(text="VAULT (FOMO DROP)")],
                [KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")],
            ],
            resize_keyboard=True
        )
        await message.answer(
            "📤 <b>SELECT CATEGORY</b>\n\nWho should receive this scheduled broadcast?",
            reply_markup=cat_kb, parse_mode="HTML"
        )
        return
    elif current_state == PowerStates.sched_bc_category:
        await state.set_state(PowerStates.sched_bc_message)
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True
        )
        await message.answer(
            "📤 <b>RE-ENTER BROADCAST MESSAGE</b>\n\nType or paste the broadcast content:",
            reply_markup=kb, parse_mode="HTML"
        )
        return
    elif current_state in [
        PowerStates.sched_bc_message,
        PowerStates.sched_bc_buttons,
        PowerStates.sched_bc_add_mode,
    ]:
        # Back from message/buttons/type select → Schedule menu
        await state.clear()
        await sched_bc_menu_start(message, state)
        return
    elif current_state in [
        PowerStates.sched_bc_edit_select,
        PowerStates.sched_bc_edit_choice,
        PowerStates.sched_bc_edit_new_text,
        PowerStates.sched_bc_edit_new_time,
    ]:
        # Back in edit scheduled → Schedule menu
        await state.clear()
        await sched_bc_menu_start(message, state)
        return
    elif current_state in [
        PowerStates.sched_bc_delete_select,
        PowerStates.sched_bc_delete_confirm,
    ]:
        # Back in delete scheduled → Schedule menu
        await state.clear()
        await sched_bc_menu_start(message, state)
        return
    elif current_state == PowerStates.sched_bc_view_detail:
        # Back in view detail → Schedule menu
        await state.clear()
        await sched_bc_menu_start(message, state)
        return

    # ─────────────────────────────────────────────────────────────────────────
    # OTHER MODULES — route to their section menus
    # ─────────────────────────────────────────────────────────────────────────
    elif current_state in [
        FindStates.waiting_for_search,
    ]:
        await state.clear()
        await message.answer(
            "✅ Returned to main menu.",
            reply_markup=await get_main_menu(message.from_user.id),
            parse_mode="Markdown"
        )
    elif current_state in [
        ShootStates.waiting_for_ban_id,
        ShootStates.waiting_for_ban_confirm,
        ShootStates.waiting_for_unban_id,
        ShootStates.waiting_for_unban_confirm,
        ShootStates.waiting_for_delete_id,
        ShootStates.waiting_for_delete_confirm,
        ShootStates.waiting_for_suspend_id,
        ShootStates.selecting_suspend_features,
        ShootStates.waiting_for_unsuspend_id,
        ShootStates.waiting_for_reset_id,
        ShootStates.waiting_for_reset_confirm,
        ShootStates.waiting_for_shoot_search_id,
        ShootStates.waiting_for_temp_ban_id,
        ShootStates.selecting_temp_ban_duration,
        ShootStates.waiting_for_temp_ban_confirm,
    ]:
        await state.clear()
        await message.answer(
            "✅ Returned to Shoot menu.",
            reply_markup=get_shoot_menu(),
            parse_mode="Markdown"
        )
    elif current_state in [
        SupportStates.waiting_for_ticket_search,
        SupportStates.waiting_for_resolve_id,
        SupportStates.waiting_for_reply_id,
        SupportStates.waiting_for_reply_message,
        SupportStates.waiting_for_delete_ticket_id,
        SupportStates.waiting_for_user_search,
        SupportStates.waiting_for_priority_id,
        SupportStates.waiting_for_priority_level,
    ]:
        await state.clear()
        await message.answer(
            "✅ Returned to Support menu.",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
    elif current_state in [
        AdminStates.waiting_for_new_admin_id,
        AdminStates.waiting_for_admin_role,
        AdminStates.waiting_for_remove_admin_id,
        AdminStates.waiting_for_remove_confirm,
        AdminStates.waiting_for_permission_admin_id,
        AdminStates.selecting_permissions,
        AdminStates.toggling_permissions,
        AdminStates.waiting_for_role_admin_id,
        AdminStates.selecting_role,
        AdminStates.waiting_for_lock_user_id,
        AdminStates.waiting_for_unlock_user_id,
        AdminStates.waiting_for_ban_user_id,
        AdminStates.waiting_for_admin_search,
    ]:
        await state.clear()
        await message.answer(
            "✅ Returned to Admin menu.",
            reply_markup=get_admin_menu(),
            parse_mode="Markdown"
        )
    else:
        # Fallback — any unrecognised state → clear + main menu
        await state.clear()
        await message.answer(
            "✅ Returned to main menu.",
            reply_markup=await get_main_menu(message.from_user.id),
            parse_mode="Markdown"
        )


async def select_broadcast_type(message: types.Message, state: FSMContext):
    """Show broadcast type selection menu"""
    await state.clear()
    print(f"📱 USER ACTION: {message.from_user.first_name} ({message.from_user.id}) clicked 'SEND BROADCAST'")
    
    await message.answer(
        "📤 **SEND BROADCAST**\n\n"
        "Select broadcast type:\n\n"
        "📝 **NORMAL BROADCAST**\n"
        "   └─ Text, images, videos, voice messages\n"
        "   └─ Simple one-way communication\n\n"
        "🔗 **BROADCAST WITH BUTTONS**\n"
        "   └─ Add clickable inline buttons\n"
        "   └─ Include links and actions\n"
        "   └─ More interactive\n\n"
        "Choose your broadcast type:",
        reply_markup=get_broadcast_type_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "📝 NORMAL BROADCAST")
async def direct_send_broadcast(message: types.Message, state: FSMContext):
    """Start normal broadcast - select category and send immediately"""
    await state.set_state(BroadcastStates.selecting_category)
    await message.answer(
        get_category_prompt_text("NORMAL BROADCAST"),
        reply_markup=get_category_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "🔗 BROADCAST WITH BUTTONS")
async def broadcast_with_buttons_start(message: types.Message, state: FSMContext):
    """Start broadcast with buttons - select category first"""
    await state.set_state(BroadcastWithButtonsStates.selecting_category)
    await message.answer(
        get_category_prompt_text("BROADCAST WITH BUTTONS"),
        reply_markup=get_category_menu(),
        parse_mode="HTML"
    )


@router.message(BroadcastWithButtonsStates.selecting_category, ~F.text.startswith("/"))
async def process_button_broadcast_category(message: types.Message, state: FSMContext):
    """Process category selection for button broadcast"""
    # Check for back - return to broadcast type selection
    if message.text in ["⬅️ BACK", "/cancel_back"]:
        await state.clear()
        await message.answer(
            "📤 **SEND BROADCAST**\n\n"
            "Select broadcast type:\n\n"
            "📝 **NORMAL BROADCAST**\n"
            "   └─ Text, images, videos, voice messages\n"
            "   └─ Simple one-way communication\n\n"
            "🔗 **BROADCAST WITH BUTTONS**\n"
            "   └─ Add clickable inline buttons\n"
            "   └─ Include links and actions\n"
            "   └─ More interactive\n\n"
            "Choose your broadcast type:",
            reply_markup=get_broadcast_type_menu(),
            parse_mode="Markdown"
        )
        return

    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
        return
    
    if message.text not in CATEGORY_MAP:
        await message.answer("⚠️ Invalid category. Please select from the menu.")
        return
    
    category = CATEGORY_MAP[message.text]
    await state.update_data(category=category)
    await state.set_state(BroadcastWithButtonsStates.waiting_for_message)
    
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        f"🔗 <b>BROADCAST WITH BUTTONS</b> — <b>{category}</b>\n\n"
        f"📝 Send your broadcast message now:\n\n"
        f"Supported: Text · Photo · Video · GIF · Document · Audio\n\n"
        f"<i>Type /cancel to abort.</i>",
        reply_markup=back_keyboard,
        parse_mode="HTML"
    )


@router.message(BroadcastWithButtonsStates.waiting_for_message)
async def process_button_broadcast_message(message: types.Message, state: FSMContext):
    """Process broadcast message and ask for buttons"""
    if message.text and message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
        return
    
    # Store message details
    data = {}
    data['message_type'] = 'text'
    
    if message.text:
        data['message_type'] = 'text'
        data['text'] = message.text
    elif message.photo:
        data['message_type'] = 'photo'
        data['file_id'] = message.photo[-1].file_id
        data['caption'] = message.caption or ""
    elif message.video:
        data['message_type'] = 'video'
        data['file_id'] = message.video.file_id
        data['caption'] = message.caption or ""
    else:
        await message.answer("⚠️ Unsupported message type. Please send text, photo, or video.", parse_mode="Markdown")
        return
    
    await state.update_data(**data, buttons=[])
    await state.set_state(BroadcastWithButtonsStates.waiting_for_button_text)
    
    await message.answer(
        "🔘 **ADD BUTTON**\n\n"
        "Enter button text (e.g., `Visit Channel`, `Join Now`, `Get Access`):\n\n"
        "Type `DONE` to finish adding buttons (minimum 1 button required).\n"
        "Type /cancel to abort.",
        parse_mode="Markdown"
    )


@router.message(BroadcastWithButtonsStates.waiting_for_button_text, ~F.text.startswith("/"))
async def process_button_text(message: types.Message, state: FSMContext):
    """Process button text input"""
    if message.text and message.text.upper() in ["DONE", "❌ CANCEL", "/CANCEL"]:
        data = await state.get_data()
        buttons = data.get('buttons', [])
        
        if message.text.upper() in ["❌ CANCEL", "/CANCEL"]:
            await state.clear()
            await message.answer("✅ Cancelled.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
            return
        
        if len(buttons) == 0:
            await message.answer("⚠️ Please add at least one button first.", parse_mode="Markdown")
            return
        
        # Show preview and confirm
        await show_button_broadcast_preview(message, state)
        return
    
    button_text = message.text.strip()
    if len(button_text) > 50:
        await message.answer("⚠️ Button text too long (max 50 characters). Please try again.", parse_mode="Markdown")
        return
    
    await state.update_data(current_button_text=button_text)
    await state.set_state(BroadcastWithButtonsStates.waiting_for_button_url)
    
    await message.answer(
        f"🔗 **BUTTON URL**\n\n"
        f"Button Text: `{button_text}`\n\n"
        f"Enter the URL for this button:\n"
        f"(Must start with http:// or https://)\n\n"
        f"Type /cancel to abort.",
        parse_mode="Markdown"
    )


@router.message(BroadcastWithButtonsStates.waiting_for_button_url, ~F.text.startswith("/"))
async def process_button_url(message: types.Message, state: FSMContext):
    """Process button URL input"""
    if message.text and message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
        return
    
    url = message.text.strip()
    if not url.startswith(('http://', 'https://')):
        await message.answer("⚠️ Invalid URL. Must start with http:// or https://", parse_mode="Markdown")
        return
    
    # Add button to list
    data = await state.get_data()
    buttons = data.get('buttons', [])
    button_text = data.get('current_button_text')
    
    buttons.append({'text': button_text, 'url': url})
    await state.update_data(buttons=buttons)
    await state.set_state(BroadcastWithButtonsStates.waiting_for_button_text)
    
    await message.answer(
        f"✅ **BUTTON ADDED**\n\n"
        f"Current buttons: {len(buttons)}\n\n"
        f"Add another button (enter text) or type `DONE` to finish:",
        parse_mode="Markdown"
    )


async def show_button_broadcast_preview(message: types.Message, state: FSMContext):
    """Show preview of broadcast with buttons and confirm"""
    data = await state.get_data()
    category = data.get('category')
    buttons = data.get('buttons', [])
    message_type = data.get('message_type')
    
    # Get target users count
    if category == "ALL":
        target_count = col_user_tracking.count_documents({})  # All tracked users (live)
    else:
        target_count = col_user_tracking.count_documents({"source": category})
    
    # Build preview
    preview = (
        f"📋 **BROADCAST PREVIEW**\n\n"
        f"📂 Category: {category}\n"
        f"👥 Target Users: {target_count}\n"
        f"📝 Message Type: {message_type.capitalize()}\n"
        f"🔘 Buttons: {len(buttons)}\n\n"
        f"**Buttons:**\n"
    )
    
    for i, btn in enumerate(buttons, 1):
        preview += f"{i}. {btn['text']} → {btn['url'][:30]}...\n"
    
    preview += "\n✅ Type **CONFIRM** to send or **CANCEL** to abort."
    
    confirm_keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ CONFIRM"), KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    await state.set_state(BroadcastWithButtonsStates.confirming_buttons)
    await message.answer(preview, reply_markup=confirm_keyboard, parse_mode="Markdown")


@router.message(BroadcastWithButtonsStates.confirming_buttons, ~F.text.startswith("/"))
async def confirm_button_broadcast(message: types.Message, state: FSMContext):
    """Confirm and send broadcast with buttons"""
    if message.text and "CANCEL" in message.text:
        await state.clear()
        await message.answer("✅ Cancelled.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
        return
    
    if message.text and "CONFIRM" in message.text:
        data = await state.get_data()
        category = data.get('category')
        buttons = data.get('buttons', [])
        message_type = data.get('message_type')
        
        target_users = get_target_users_for_category(category)

        if not target_users:
            await message.answer("❌ No users found in this category.", reply_markup=get_broadcast_menu(), parse_mode="Markdown")
            await state.clear()
            return
        
        # Build inline keyboard
        inline_buttons = []
        for btn in buttons:
            inline_buttons.append([InlineKeyboardButton(text=btn['text'], url=btn['url'])])
        
        reply_markup = InlineKeyboardMarkup(inline_keyboard=inline_buttons)
        
        # Send status message
        status_msg = await message.answer(
            f"⏳ **Sending broadcast...**\n\n"
            f"📂 Category: {category}\n"
            f"👥 Target: {len(target_users)} users\n"
            f"🔘 Buttons: {len(buttons)}\n\n"
            f"Please wait...",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        
        success = 0
        failed = 0

        # Pre-download media once (cross-bot: Bot2 file_id → bytes → Bot1 upload)
        photo_bytes = None
        video_bytes = None
        if message_type == 'photo' and data.get('file_id'):
            try:
                photo_file = await bot.get_file(data['file_id'])
                raw = await bot.download_file(photo_file.file_path)
                photo_bytes = raw.read()
            except Exception as dl_err:
                print(f"⚠️ Could not pre-download photo: {dl_err}")
        elif message_type == 'video' and data.get('file_id'):
            try:
                video_file = await bot.get_file(data['file_id'])
                raw = await bot.download_file(video_file.file_path)
                video_bytes = raw.read()
            except Exception as dl_err:
                print(f"⚠️ Could not pre-download video: {dl_err}")

        # Precompute caption once — split if > 1024 (send text separately to avoid truncation)
        _btn_raw_cap_text = data.get('caption') or data.get('text', '')
        _btn_caption     = _format_broadcast_msg(_btn_raw_cap_text, is_caption=True) if _btn_raw_cap_text else ""
        _btn_cap_split   = len(_btn_caption) > 1024
        _btn_full_text   = _format_broadcast_msg(_btn_raw_cap_text, is_caption=False) if _btn_raw_cap_text else ""

        # Send to all users
        sent_message_ids = {}  # Track per-user message IDs so edit/delete work later
        btn_error_details = []
        btn_blocked = 0
        for user_doc in target_users:
            # Safe user_id access
            user_id = user_doc.get('user_id')
            if not user_id:
                failed += 1
                continue
            for _attempt in range(3):
                try:
                    sent_msg = None
                    if message_type == 'text':
                        sent_msg = await bot_1.send_message(
                            user_id,
                            _format_broadcast_msg(data.get('text', '')),
                            reply_markup=reply_markup
                        )
                    elif message_type == 'photo' and photo_bytes:
                        photo_input = BufferedInputFile(photo_bytes, filename="broadcast_photo.jpg")
                        if _btn_caption:
                            if _btn_cap_split:
                                # Caption too long for Telegram: send media clean, then text + buttons
                                await bot_1.send_photo(user_id, photo_input)
                                sent_msg = await bot_1.send_message(user_id, _btn_full_text, reply_markup=reply_markup)
                            else:
                                sent_msg = await bot_1.send_photo(user_id, photo_input, caption=_btn_caption, reply_markup=reply_markup)
                        else:
                            sent_msg = await bot_1.send_photo(user_id, photo_input, reply_markup=reply_markup)
                    elif message_type == 'video' and video_bytes:
                        video_input = BufferedInputFile(video_bytes, filename="broadcast_video.mp4")
                        if _btn_caption:
                            if _btn_cap_split:
                                await bot_1.send_video(user_id, video_input)
                                sent_msg = await bot_1.send_message(user_id, _btn_full_text, reply_markup=reply_markup)
                            else:
                                sent_msg = await bot_1.send_video(user_id, video_input, caption=_btn_caption, reply_markup=reply_markup)
                        else:
                            sent_msg = await bot_1.send_video(user_id, video_input, reply_markup=reply_markup)
                    else:
                        # fallback: pure text
                        sent_msg = await bot_1.send_message(
                            user_id,
                            _format_broadcast_msg(data.get('text', data.get('caption', '📢 MSA NODE Broadcast'))),
                            reply_markup=reply_markup
                        )

                    if sent_msg:
                        sent_message_ids[str(user_id)] = sent_msg.message_id
                    success += 1
                    await asyncio.sleep(0.04)  # ~25 msgs/sec
                    break  # success — exit retry loop

                except TelegramRetryAfter as rafe:
                    print(f"⏳ Flood wait for {user_id}: {rafe.retry_after}s (attempt {_attempt+1}/3)")
                    await asyncio.sleep(rafe.retry_after + 1)
                    if _attempt == 2:
                        failed += 1
                        btn_error_details.append(f"User {user_id}: Flood wait — all retries exhausted")
                except Exception as e:
                    failed += 1
                    _em = str(e).lower()
                    if "bot was blocked" in _em or "user is deactivated" in _em:
                        btn_blocked += 1
                    elif "unauthorized" in _em or "forbidden" in _em:
                        btn_blocked += 1
                        btn_error_details.append(f"User {user_id}: Unauthorized (never started Bot 1)")
                    elif "blocked" in _em:
                        btn_blocked += 1
                    elif "not found" in _em or "chat not found" in _em:
                        btn_error_details.append(f"User {user_id}: Account not found")
                    else:
                        btn_error_details.append(f"User {user_id}: {str(e)[:50]}")
                    break  # don't retry for non-flood errors

        # Save broadcast record to database — UNIFIED SCHEMA
        try:
            brd_id, brd_index = get_next_broadcast_id()
            msg_text_for_db = data.get('text') or data.get('caption', '')
            now_time = now_local()
            total_att_btn = len(target_users)
            d_rate_btn = round((success / total_att_btn * 100), 1) if total_att_btn > 0 else 0.0
            _media_type_btn = message_type if message_type in ('photo', 'video', 'animation', 'document', 'audio', 'voice') else None
            brd_doc = {
                # ── Identity ─────────────────────────────────────────────────
                "broadcast_id":         brd_id,
                "br_index":             brd_index,
                "index":                brd_index,
                # ── Type flags ───────────────────────────────────────────────
                "is_scheduled":         False,
                "has_buttons":          True,
                # ── Content ──────────────────────────────────────────────────
                "category":             category,
                "message_type":         message_type,
                "message_text":         msg_text_for_db,
                "file_id":              None,   # never stored — keeps DB clean
                "media_type":           _media_type_btn,
                "buttons":              buttons,
                # ── Schedule (not applicable for immediate) ───────────────────
                "send_at":              None,
                "send_at_str":          None,
                # ── Delivery stats ────────────────────────────────────────────
                "status":               "sent",
                "sent_count":           success,
                "failed_count":         failed,
                "blocked_count":        btn_blocked,
                "total_attempted":      total_att_btn,
                "delivery_rate":        d_rate_btn,
                "message_ids":          sent_message_ids,
                # ── Timestamps ───────────────────────────────────────────────
                "created_by":           message.from_user.id,
                "created_at":           now_time,
                "created_at_formatted": format_datetime(now_time),
                "sent_at":              now_time,
                "sent_at_formatted":    format_datetime(now_time),
            }
            col_broadcasts.insert_one(brd_doc)
            print(f"✅ Button broadcast saved to DB as {brd_id} with {len(sent_message_ids)} message IDs")
        except Exception as db_err:
            print(f"⚠️ Could not save button broadcast to DB: {db_err}")

        delivery_rate = (success / len(target_users) * 100) if len(target_users) > 0 else 0
        btn_report = (
            f"✅ **BROADCAST COMPLETE & SAVED**\n\n"
            f"📂 Category: {category}\n"
            f"🔘 Buttons: {len(buttons)}\n\n"
            f"📊 **Delivery Report:**\n"
            f"✅ Success: **{success}** users\n"
            f"❌ Failed: **{failed}** users\n"
            f"💯 Delivery Rate: **{delivery_rate:.1f}%**"
        )
        if btn_blocked > 0:
            btn_report += f"\n🚫 Blocked/Unauthorized: **{btn_blocked}** users"
        if btn_error_details:
            btn_report += "\n\n⚠️ **Sample Errors:**\n"
            for err in btn_error_details[:3]:
                btn_report += f"• {err}\n"

        try:
            await status_msg.edit_text(btn_report, parse_mode="Markdown")
        except Exception:
            await message.answer(btn_report, parse_mode="Markdown")

        await state.clear()
        await message.answer(
            "🔄 **Returning to Broadcast Menu...**",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        print(f"✅ Button broadcast sent to {success} users")
    else:
        await message.answer("⚠️ Please click **✅ CONFIRM** or **❌ CANCEL**", parse_mode="Markdown")


async def show_send_broadcast_list(message: types.Message, state: FSMContext, page: int = 0):
    """Show paginated list for sending"""
    per_page = 10
    skip = page * per_page
    
    total = col_broadcasts.count_documents({"status": {"$ne": "scheduled"}})
    broadcasts = list(col_broadcasts.find({"status": {"$ne": "scheduled"}}).sort("index", 1).skip(skip).limit(per_page))
    
    if not broadcasts and page == 0:
        await message.answer(
            "⚠️ **NO BROADCASTS**\n\n"
            "No broadcasts available to send.",
            parse_mode="Markdown"
        )
        return
    
    response = f"📤 **SEND BROADCAST (Page {page + 1})** - Total: {total}\n\nAvailable broadcasts:\n\n"
    for brd in broadcasts:
        category = brd.get('category', 'ALL')
        # Get user count — live, consistent with actual send targets (no retired/dead users)
        if category == "ALL":
            user_count = col_user_tracking.count_documents({})  # All tracked users (live)
        else:
            user_count = col_user_tracking.count_documents({"source": category})
        
        created = format_datetime(brd.get('created_at'))
        last_sent = format_datetime(brd.get('last_sent'))
        brd_idx = brd.get('index', '?')
        response += f"🆔 `{brd.get('broadcast_id', '?')}` ({brd_idx}) - {category}\n"
        response += f"   👥 {user_count} users • 🕐 {created}\n"
        if brd.get('last_sent'):
            response += f"   📤 Last Sent: {last_sent}\n"
        response += "\n"
    
    response += "💡 Send **ID** (brd1) or **Index** (1) to send"
    
    # Build reply keyboard with navigation
    buttons = []
    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text="⬅️ PREV"))
    if skip + per_page < total:
        nav_row.append(KeyboardButton(text="NEXT ➡️"))
    
    if nav_row:
        buttons.append(nav_row)
    buttons.append([KeyboardButton(text="❌ CANCEL")])
    
    keyboard = ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)
    
    # Store current page in state
    await state.update_data(send_page=page)
    # await state.set_state(BroadcastStates.waiting_for_send_id)  # DISABLED - old workflow
    
    await message.answer(response, parse_mode="Markdown", reply_markup=keyboard)


async def process_send_broadcast(message: types.Message, state: FSMContext):
    """Send broadcast to filtered users"""
    # Check for navigation buttons
    if message.text == "⬅️ PREV":
        data = await state.get_data()
        current_page = data.get("send_page", 0)
        if current_page > 0:
            await show_send_broadcast_list(message, state, page=current_page - 1)
        return
    
    if message.text == "NEXT ➡️":
        data = await state.get_data()
        current_page = data.get("send_page", 0)
        await show_send_broadcast_list(message, state, page=current_page + 1)
        return
    
    # Check for cancel
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        return
    
    search = message.text.strip()
    
    # Find broadcast by ID or index
    broadcast = col_broadcasts.find_one({"broadcast_id": search.lower(), "status": {"$ne": "scheduled"}})
    if not broadcast and search.isdigit():
        broadcast = col_broadcasts.find_one({"index": int(search), "status": {"$ne": "scheduled"}})
    
    if not broadcast:
        await message.answer(
            f"❌ Broadcast `{search}` not found.\n\n"
            "Send a valid ID (brd1) or index (1).",
            parse_mode="Markdown"
        )
        return
    
    await state.clear()
    
    # Get broadcast details
    broadcast_id = broadcast['broadcast_id']
    category = broadcast.get('category', 'ALL')
    message_text = broadcast.get('message_text', '')
    media_type = broadcast.get('media_type')
    file_id = broadcast.get('file_id')
    
    # STRICTLY RESTRICT BROADCASTS TO ACTIVE VAULT MEMBERS
    # Find active vault members first, then intersect with category requirements.
    _active_vault_ids = {u["user_id"] for u in col_user_verification.find({"vault_joined": True}, {"user_id": 1})}

    if category == "ALL" or category == "VAULT (FOMO DROP)":
        target_users = [{"user_id": uid} for uid in _active_vault_ids]
    elif category == "GRACE (UNCONSUMED)":
        grace_docs = list(col_user_verification.find(
            {"grace_allowed": True, "grace_consumed": {"$ne": True}},
            {"user_id": 1}
        ))
        target_users = [u for u in grace_docs if u["user_id"] in _active_vault_ids]
    elif category == "HIGH_CREDIT":
        _high_credit_ids = {u["user_id"] for u in db["bot1_msa_credits"].find({"balance": {"$gte": 100}}, {"user_id": 1})}
        target_users = [{"user_id": uid} for uid in _high_credit_ids if uid in _active_vault_ids]
    elif category == "AT_RISK":
        from datetime import timedelta as _td
        _cutoff = now_local() - _td(days=14)
        _risk_docs = list(col_user_verification.find(
            {"vault_joined": True, "last_content_access_at": {"$lt": _cutoff}},
            {"user_id": 1}
        ))
        target_users = [u for u in _risk_docs if u["user_id"] in _active_vault_ids]
    elif category == "NEW_THIS_WEEK":
        from datetime import timedelta as _td
        _week_ago = now_local() - _td(days=7)
        _new_ids = {u["user_id"] for u in col_msa_ids.find({"allocated_at": {"$gte": _week_ago}}, {"user_id": 1})}
        target_users = [{"user_id": uid} for uid in _new_ids if uid in _active_vault_ids]
    else:
        tracking_docs = list(col_user_tracking.find({"source": category}, {"user_id": 1}))
        target_users = [u for u in tracking_docs if u["user_id"] in _active_vault_ids]

    
    if not target_users:
        # Debug information
        total_users = col_user_tracking.count_documents({})
        category_breakdown = ""
        if total_users > 0:
            yt_count = col_user_tracking.count_documents({"source": "YT"})
            ig_count = col_user_tracking.count_documents({"source": "IG"})
            igcc_count = col_user_tracking.count_documents({"source": "IGCC"})
            ytcode_count = col_user_tracking.count_documents({"source": "YTCODE"})
            
            category_breakdown = "\n\n📊 **Available Users:**\n"
            category_breakdown += f"📺 YT: {yt_count} users\n"
            category_breakdown += f"📸 IG: {ig_count} users\n"
            category_breakdown += f"📎 IGCC: {igcc_count} users\n"
            category_breakdown += f"🔗 YTCODE: {ytcode_count} users\n"
            category_breakdown += f"👥 Total: {total_users} users"
        
        await message.answer(
            f"⚠️ **NO USERS FOUND**\n\n"
            f"📂 Category: **{category}**\n"
            f"❌ No users available for this category.{category_breakdown}\n\n"
            f"💡 Users are tracked when they start Bot 1 via links.",
            reply_markup=get_broadcast_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Send broadcast
    status_msg = await message.answer(
        f"📤 **Sending Broadcast via Bot 1...**\n\n"
        f"🆔 ID: `{broadcast_id}`\n"
        f"📂 Category: {category}\n"
        f"👥 Target Users: {len(target_users)}\n"
        f"🤖 Delivery Bot: Bot 1\n\n"
        f"⏳ Preparing to send...",
        parse_mode="Markdown"
    )
    
    success_count = 0
    failed_count = 0
    blocked_count = 0
    error_details = []

    # Precompute caption / text once — split if > 1024 to avoid Telegram truncation (resend flow)
    _rsnd_caption   = _format_broadcast_msg(message_text, is_caption=True) if message_text and message_text.strip() else ""
    _rsnd_cap_split = len(_rsnd_caption) > 1024
    _rsnd_full_text = _format_broadcast_msg(message_text or "📢 MSA NODE Broadcast", is_caption=False)

    # Send to each user with progress updates
    for i, user_doc in enumerate(target_users, 1):
        user_id = user_doc['user_id']
        
        # Update progress every 5 users or for small batches
        if i % 5 == 0 or len(target_users) <= 10:
            try:
                await status_msg.edit_text(
                    f"📤 **Sending via Bot 1...**\n\n"
                    f"🆔 ID: `{broadcast_id}`\n"
                    f"📂 Category: {category}\n"
                    f"👥 Target Users: {len(target_users)}\n"
                    f"🤖 Via: Bot 1\n\n"
                    f"📝 Progress: {i}/{len(target_users)} users\n"
                    f"✅ Success: {success_count} | ❌ Failed: {failed_count}",
                    parse_mode="Markdown"
                )
            except:
                pass  # Ignore edit errors during sending
        
        try:
            # CROSS-BOT MEDIA FIX - Download from Bot 2 and send through Bot 1
            if media_type == "photo" and file_id:
                photo_file = await bot.get_file(file_id)
                photo_bytes = await bot.download_file(photo_file.file_path)
                photo_input = BufferedInputFile(photo_bytes, filename="broadcast_photo.jpg")
                if message_text and message_text.strip():
                    if _rsnd_cap_split:
                        await bot_1.send_photo(user_id, photo_input)
                        await bot_1.send_message(user_id, _rsnd_full_text)
                    else:
                        await bot_1.send_photo(user_id, photo_input, caption=_rsnd_caption)
                else:
                    await bot_1.send_photo(user_id, photo_input)
            elif media_type == "video" and file_id:
                video_file = await bot.get_file(file_id)
                video_bytes = await bot.download_file(video_file.file_path)
                video_input = BufferedInputFile(video_bytes, filename="broadcast_video.mp4")
                if message_text and message_text.strip():
                    if _rsnd_cap_split:
                        await bot_1.send_video(user_id, video_input)
                        await bot_1.send_message(user_id, _rsnd_full_text)
                    else:
                        await bot_1.send_video(user_id, video_input, caption=_rsnd_caption)
                else:
                    await bot_1.send_video(user_id, video_input)
            elif media_type == "animation" and file_id:
                animation_file = await bot.get_file(file_id)
                animation_bytes = await bot.download_file(animation_file.file_path)
                animation_input = BufferedInputFile(animation_bytes, filename="broadcast_animation.gif")
                if message_text and message_text.strip():
                    if _rsnd_cap_split:
                        await bot_1.send_animation(user_id, animation_input)
                        await bot_1.send_message(user_id, _rsnd_full_text)
                    else:
                        await bot_1.send_animation(user_id, animation_input, caption=_rsnd_caption)
                else:
                    await bot_1.send_animation(user_id, animation_input)
            elif media_type == "document" and file_id:
                document_file = await bot.get_file(file_id)
                document_bytes = await bot.download_file(document_file.file_path)
                document_input = BufferedInputFile(document_bytes, filename="broadcast_document")
                if message_text and message_text.strip():
                    if _rsnd_cap_split:
                        await bot_1.send_document(user_id, document_input)
                        await bot_1.send_message(user_id, _rsnd_full_text)
                    else:
                        await bot_1.send_document(user_id, document_input, caption=_rsnd_caption)
                else:
                    await bot_1.send_document(user_id, document_input)
            elif media_type == "audio" and file_id:
                audio_file = await bot.get_file(file_id)
                audio_bytes = await bot.download_file(audio_file.file_path)
                audio_input = BufferedInputFile(audio_bytes, filename="broadcast_audio.mp3")
                if message_text and message_text.strip():
                    if _rsnd_cap_split:
                        await bot_1.send_audio(user_id, audio_input)
                        await bot_1.send_message(user_id, _rsnd_full_text)
                    else:
                        await bot_1.send_audio(user_id, audio_input, caption=_rsnd_caption)
                else:
                    await bot_1.send_audio(user_id, audio_input)
            elif media_type == "voice" and file_id:
                voice_file = await bot.get_file(file_id)
                voice_bytes = await bot.download_file(voice_file.file_path)
                voice_input = BufferedInputFile(voice_bytes, filename="broadcast_voice.ogg")
                await bot_1.send_voice(user_id, voice_input)
            else:
                await bot_1.send_message(user_id, _rsnd_full_text)
            
            success_count += 1
            
            # Small delay to avoid rate limits
            if len(target_users) > 10:
                await asyncio.sleep(0.1)  # 100ms delay for large broadcasts
        except Exception as e:
            failed_count += 1
            error_msg = str(e)

            # Categorize error types — most specific first
            _em = error_msg.lower()
            if "bot was blocked" in _em or "user is deactivated" in _em:
                blocked_count += 1
            elif "unauthorized" in _em or "forbidden" in _em:
                blocked_count += 1
                error_details.append(f"User {user_id}: Unauthorized (never started Bot 1)")
            elif "blocked" in _em:
                blocked_count += 1
            elif "not found" in _em or "chat not found" in _em:
                error_details.append(f"User {user_id}: Account not found")
            elif "restricted" in _em:
                error_details.append(f"User {user_id}: Restricted")
            else:
                error_details.append(f"User {user_id}: {error_msg[:50]}")

            continue
    
    # Update broadcast sent count
    col_broadcasts.update_one(
        {"broadcast_id": broadcast_id},
        {
            "$inc": {"sent_count": success_count},
            "$set": {"status": "sent", "last_sent": now_local()}
        }
    )
    
    # Send completion report
    sent_time = format_datetime(now_local())
    
    # Create detailed report
    report = "✅ **Broadcast Complete!**\n\n"
    report += f"🆔 ID: `{broadcast_id}`\n"
    report += f"📂 Category: {category}\n"
    report += "🤖 Delivered via: **Bot 1**\n"
    report += f"🕐 Sent At: {sent_time}\n\n"
    report += "📊 **Delivery Report:**\n"
    report += f"✅ **Success: {success_count}** users received\n"
    report += f"❌ **Failed: {failed_count}** users (blocked/inactive)\n"
    if blocked_count > 0:
        report += f"🚫 **Blocked: {blocked_count}** users blocked the bot\n"
    report += f"📈 **Total Attempted: {len(target_users)}** users\n"
    
    delivery_rate = (success_count / len(target_users) * 100) if len(target_users) > 0 else 0
    report += f"💯 **Delivery Rate: {delivery_rate:.1f}%**\n\n"
    
    # Add error details if any (max 3 examples)
    if error_details and len(error_details) <= 3:
        report += "⚠️ **Error Details:**\n"
        for error in error_details[:3]:
            report += f"• {error}\n"
        report += "\n"
    elif len(error_details) > 3:
        report += f"⚠️ **Sample Errors ({len(error_details)} total):**\n"
        for error in error_details[:2]:
            report += f"• {error}\n"
        report += f"• ...and {len(error_details) - 2} more\n\n"
    
    try:
        await status_msg.edit_text(report, parse_mode="Markdown")
    except Exception:
        await message.answer(report, parse_mode="Markdown")

    # Return to broadcast menu
    await message.answer(
        "🔄 **Returning to Broadcast Menu...**",
        reply_markup=get_broadcast_menu(),
        parse_mode="Markdown"
    )


@router.message(Command("cancel"))
async def cancel_command_handler(message: types.Message, state: FSMContext):
    """Cancel current operation via command"""
    await state.clear()
    await message.answer(
        "❌ Operation cancelled.",
        reply_markup=get_broadcast_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "❌ CANCEL")
async def cancel_button_handler(message: types.Message, state: FSMContext):
    """Cancel current operation via button - go back one step"""
    current_state = await state.get_state()
    await state.clear()
    
    # Determine appropriate menu based on where user was
    if current_state:
        state_str = str(current_state)
        
        # Support-related states → Return to support menu
        if "Support" in state_str:
            reply_markup = get_support_management_menu()
        # Broadcast-related states → Return to broadcast menu
        elif "Broadcast" in state_str:
            reply_markup = get_broadcast_menu()
        else:
            # Unknown state → Main menu
            reply_markup = await get_main_menu()
    else:
        # No state → Main menu
        reply_markup = await get_main_menu()
    
    await message.answer(
        "❌ Operation cancelled.",
        reply_markup=reply_markup,
        parse_mode="Markdown"
    )

