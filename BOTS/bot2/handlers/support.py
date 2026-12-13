"""Bot 2 module: `bot2.handlers.support`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from bson.objectid import ObjectId
from datetime import timedelta

from bot2.config import REVIEW_LOG_CHANNEL, _escape_md, bot_1, logger, now_local
from bot2.database import col_msa_ids, col_support_tickets
from bot2.handlers.shoot import _get_priority_badge, _get_ticket_category
from bot2.services.core_services import SupportStates, _esc_md, get_support_management_menu, get_support_more_menu, has_permission

router = Router(name="bot2_support")

@router.message(F.text == "💬 SUPPORT")
async def support_handler(message: types.Message, state: FSMContext):
    """Support ticket management system"""
    await state.clear()
    
    pending_count = col_support_tickets.count_documents({"status": "open"})
    total_count = col_support_tickets.count_documents({})
    resolved_count = col_support_tickets.count_documents({"status": "resolved"})
    
    await message.answer(
        f"💬 **SUPPORT TICKET MANAGEMENT**\n\n"
        f"📊 **Statistics:**\n"
        f"⏳ Pending: **{pending_count}** tickets\n"
        f"✅ Resolved: **{resolved_count}** tickets\n"
        f"📋 Total: **{total_count}** tickets\n\n"
        f"**Select an action below:**",
        reply_markup=get_support_management_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "🎫 PENDING TICKETS")
async def pending_tickets_handler(message: types.Message, state: FSMContext):
    """Show all pending support tickets with dynamic pagination"""
    await state.clear()
    await show_pending_tickets_page(message, page=1, is_callback=False)


async def show_pending_tickets_page(target_msg, page: int = 1, is_callback: bool = False):
    """Display pending tickets with clean inline pagination and auto-categorization tags."""
    ITEMS_PER_PAGE = 5
    
    total_pending = col_support_tickets.count_documents({"status": "open"})
    
    if total_pending == 0:
        msg_text = "✅ **No pending tickets!**\n\nAll support requests have been resolved."
        if is_callback:
            await target_msg.edit_text(msg_text, reply_markup=get_support_management_menu(), parse_mode="Markdown")
        else:
            await target_msg.answer(msg_text, reply_markup=get_support_management_menu(), parse_mode="Markdown")
        return
    
    total_pages = max(1, (total_pending + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(1, min(page, total_pages))
    skip = (page - 1) * ITEMS_PER_PAGE
    
    tickets = list(col_support_tickets.find({"status": "open"})
                   .sort([("created_at", -1), ("_id", -1)])
                   .skip(skip)
                   .limit(ITEMS_PER_PAGE))
    
    response = (
        f"🎫 **PENDING TICKETS** (Page {page}/{total_pages})\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 **Total Pending:** `{total_pending}` | **Showing:** `{skip + 1}-{skip + len(tickets)}`\n\n"
    )
    
    _seen_users_page = set()
    for ticket in tickets:
        user_id = ticket.get('user_id')
        user_name = ticket.get('user_name', 'Unknown')
        username = ticket.get('username', 'none')
        msa_id = ticket.get('msa_id', 'N/A') 
        issue_full = ticket.get('issue_text', 'No description')
        issue = issue_full[:80]
        created = ticket.get('created_at') or (ticket.get('_id').generation_time.replace(tzinfo=None) if ticket.get('_id') else now_local())
        date_str = created.strftime("%b %d, %I:%M %p") if hasattr(created, 'strftime') else str(created)
        support_count = ticket.get('support_count', 1)
        priority = ticket.get('priority', 'normal')
        
        category_tag = _get_ticket_category(issue_full)
        prio_badge = _get_priority_badge(priority)

        # Per-user spam & history info
        _spam_cutoff = now_local() - timedelta(hours=1)
        _recent_count = col_support_tickets.count_documents({
            "user_id": user_id,
            "created_at": {"$gte": _spam_cutoff}
        })
        _total_user = col_support_tickets.count_documents({"user_id": user_id})
        _is_dup = user_id in _seen_users_page
        _seen_users_page.add(user_id)

        response += "━━━━━━━━━━━━━━━━━━━━━\n"
        if _recent_count >= 2:
            response += f"⚠️ **SPAM ALERT** — `{_recent_count}x` in last hour!\n"
        if _is_dup:
            response += "♻️ **DUPLICATE** — multiple open tickets\n"
        response += f"👤 **{_escape_md(user_name)}** (@{username})\n"
        response += f"🆔 TG: `{user_id}` | MSA: `{msa_id}`\n"
        response += f"🎫 Ticket #{support_count} · {date_str}\n"
        response += f"🏷️ Tag: **{category_tag}** | Priority: {prio_badge}\n"
        response += f"📊 Total: `{_total_user}` ticket(s) submitted\n"
        response += f"📝 {issue}{'…' if len(issue_full) > 80 else ''}\n\n"
    
    response += "💡 Click **✅ RESOLVE TICKET** or **📨 REPLY** in menu below to action."
    
    _TG_SAFE = 3800
    if len(response) > _TG_SAFE:
        response = response[:_TG_SAFE] + "\n\n_...more tickets on next page_"
    
    # Clean 3-button pagination layout
    buttons = []
    if page > 1:
        buttons.append(InlineKeyboardButton(text="⬅️ Prev", callback_data=f"pending_page_{page-1}"))
    buttons.append(InlineKeyboardButton(text=f"📄 Page {page}/{total_pages}", callback_data="tkt_noop"))
    if page < total_pages:
        buttons.append(InlineKeyboardButton(text="➡️ Next", callback_data=f"pending_page_{page+1}"))
    
    keyboard = InlineKeyboardMarkup(inline_keyboard=[buttons])
    
    try:
        if is_callback:
            await target_msg.edit_text(response, parse_mode="Markdown", reply_markup=keyboard)
        else:
            await target_msg.answer(response, reply_markup=keyboard, parse_mode="Markdown")
    except Exception as _pe:
        logger.debug(f"[SUPPORT] Render fallback: {_pe}")
        await target_msg.answer(response, reply_markup=keyboard, parse_mode="Markdown")


@router.message(F.text == "📋 ALL TICKETS")
async def all_tickets_handler(message: types.Message, state: FSMContext):
    """Show all tickets (pending + resolved) with dynamic pagination"""
    await state.clear()
    await show_all_tickets_page(message, page=1, is_callback=False)


async def show_all_tickets_page(target_msg, page: int = 1, is_callback: bool = False):
    """Display all support tickets with pagination and category indicators."""
    ITEMS_PER_PAGE = 8
    
    pending_count = col_support_tickets.count_documents({"status": "open"})
    resolved_count = col_support_tickets.count_documents({"status": "resolved"})
    total_count = pending_count + resolved_count
    
    if total_count == 0:
        msg_text = "📋 **No tickets found!**\n\nNo support requests have been submitted yet."
        if is_callback:
            await target_msg.edit_text(msg_text, reply_markup=get_support_management_menu(), parse_mode="Markdown")
        else:
            await target_msg.answer(msg_text, reply_markup=get_support_management_menu(), parse_mode="Markdown")
        return
    
    total_pages = max(1, (total_count + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(1, min(page, total_pages))
    skip = (page - 1) * ITEMS_PER_PAGE
    
    tickets = list(col_support_tickets.find({})
                   .sort([("created_at", -1), ("_id", -1)])
                   .skip(skip)
                   .limit(ITEMS_PER_PAGE))
    
    response = f"📋 **ALL TICKETS** (Page {page}/{total_pages})\n\n"
    response += f"📊 Total: **{total_count}** · ⏳ Pending: **{pending_count}** · ✅ Resolved: **{resolved_count}**\n"
    response += f"📄 Showing: {skip + 1}-{skip + len(tickets)} of {total_count}\n\n"
    
    for ticket in tickets:
        user_name = ticket.get('user_name', 'Unknown')
        msa_id = ticket.get('msa_id', 'N/A')
        status = ticket.get('status', 'unknown')
        status_emoji = "⏳" if status == "open" else "✅"
        created = ticket.get('created_at')
        date_str = created.strftime("%b %d, %I:%M %p") if created and hasattr(created, 'strftime') else "—"
        issue = ticket.get('issue_text', 'N/A')[:45]
        cat = _get_ticket_category(ticket.get('issue_text', ''))
        
        response += f"{status_emoji} **{_escape_md(user_name)}** (MSA: `{msa_id}`)  `[{cat}]`\n"
        response += f"   📝 {issue}... · {date_str}\n\n"
    
    _TG_SAFE = 3800
    if len(response) > _TG_SAFE:
        response = response[:_TG_SAFE] + "\n\n_...more tickets on next page_"
    
    buttons = []
    if page > 1:
        buttons.append(InlineKeyboardButton(text="⬅️ Prev", callback_data=f"all_page_{page-1}"))
    buttons.append(InlineKeyboardButton(text=f"📄 Page {page}/{total_pages}", callback_data="tkt_noop"))
    if page < total_pages:
        buttons.append(InlineKeyboardButton(text="➡️ Next", callback_data=f"all_page_{page+1}"))
    
    keyboard = InlineKeyboardMarkup(inline_keyboard=[buttons])
    
    try:
        if is_callback:
            await target_msg.edit_text(response, parse_mode="Markdown", reply_markup=keyboard)
        else:
            await target_msg.answer(response, reply_markup=keyboard, parse_mode="Markdown")
    except Exception as _ae:
        logger.debug(f"[SUPPORT] All tickets render fallback: {_ae}")
        await target_msg.answer(response, reply_markup=keyboard, parse_mode="Markdown")


@router.callback_query(F.data.startswith("pending_page_"))
async def pending_tickets_callback_handler(callback: types.CallbackQuery):
    """Handle pagination callback for pending tickets list"""
    try:
        page = int(callback.data.split("_")[2])
        await show_pending_tickets_page(callback.message, page=page, is_callback=True)
        await callback.answer()
    except Exception as e:
        logger.error(f"[SUPPORT] Error in pending_page callback: {e}")
        await callback.answer("Error switching page.", show_alert=True)


@router.callback_query(F.data.startswith("all_page_"))
async def all_tickets_callback_handler(callback: types.CallbackQuery):
    """Handle pagination callback for all tickets list"""
    try:
        page = int(callback.data.split("_")[2])
        await show_all_tickets_page(callback.message, page=page, is_callback=True)
        await callback.answer()
    except Exception as e:
        logger.error(f"[SUPPORT] Error in all_page callback: {e}")
        await callback.answer("Error switching page.", show_alert=True)


@router.callback_query(F.data == "tkt_noop")
async def tkt_noop_callback(callback: types.CallbackQuery):
    """Silent acknowledge for page indicator button"""
    await callback.answer()


@router.message(F.text == "✅ RESOLVE TICKET")
async def resolve_ticket_prompt(message: types.Message, state: FSMContext):
    """Prompt for MSA ID or Telegram ID to resolve ticket"""
    await state.set_state(SupportStates.waiting_for_resolve_id)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "✅ **RESOLVE TICKET**\n\n"
        "Send the **MSA+ ID** (e.g., `MSA001`) or **Telegram ID** (e.g., `123456789`) to resolve the ticket.\n\n"
        "💡 **Resolving will:**\n"
        "• Mark ticket as resolved\n"
        "• Allow user to submit new tickets\n"
        "• Update timestamp\n\n"
        "Send ID below:",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_resolve_id, ~F.text.startswith("/"))
async def process_resolve_ticket(message: types.Message, state: FSMContext):
    """Process ticket resolution by MSA ID or Telegram ID"""
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
        return
    
    search_id = message.text.strip()
    
    # Try to find ticket by MSA ID first
    ticket = col_support_tickets.find_one({
        "msa_id": search_id.upper(),
        "status": "open"
    })
    
    # If not found, try by Telegram ID
    if not ticket and search_id.isdigit():
        ticket = col_support_tickets.find_one({
            "user_id": int(search_id),
            "status": "open"
        })
    
    if not ticket:
        await message.answer(
            f"❌ **Ticket not found!**\n\n"
            f"No open ticket found for ID: `{search_id}`\n\n"
            f"💡 **Tips:**\n"
            f"• Check if ticket is already resolved\n"
            f"• Verify MSA+ ID format (e.g., MSA001)\n"
            f"• Use exact Telegram ID\n\n"
            f"Try again or click ❌ CANCEL",
            parse_mode="Markdown"
        )
        return
    
    # Resolve the ticket
    resolved_at = now_local()
    result = col_support_tickets.update_one(
        {"_id": ticket["_id"]},
        {
            "$set": {
                "status": "resolved",
                "resolved_at": resolved_at
            }
        }
    )
    
    user_name = ticket.get('user_name', 'Unknown')
    user_id = ticket.get('user_id')
    msa_id = ticket.get('msa_id', 'N/A')
    username = ticket.get('username', 'none')
    issue_text = ticket.get('issue_text', 'No description')
    ticket_type = ticket.get('ticket_type', 'Text Only')
    _ = ticket.get('has_photo', False)
    _ = ticket.get('has_video', False)
    support_count = ticket.get('support_count', 1)
    channel_message_id = ticket.get('channel_message_id')
    created = ticket.get('created_at')
    created_str = created.strftime("%B %d, %Y at %I:%M %p") if created and hasattr(created, 'strftime') else "Unknown date"
    resolved_str = resolved_at.strftime("%B %d, %Y at %I:%M %p") if resolved_at and hasattr(resolved_at, 'strftime') else str(resolved_at) if resolved_at else "Unknown date"
    
    await state.clear()
    
    if result.modified_count > 0:
        print(f"✅ Ticket resolved for user {user_id} ({user_name})")
        
        # 1. Send premium DM to user via Bot 1
        try:
            await bot_1.send_message(
                user_id,
                f"✨ **Great News, {user_name}!** ✨\n\n"
                f"🎉 We're happy to inform you that your support request has been **successfully resolved** by our admin team!\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"✅ **{user_name}, your issue has been addressed.**\n\n"
                f"Everything should be working smoothly now. If you're still experiencing any problems or have additional questions, please don't hesitate to reach out to us again.\n\n"
                f"💡 **Need more help?**\n"
                f"You can submit a new support ticket anytime by clicking **📞 SUPPORT** in the main menu.\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🌟 **Thank you for your patience, {user_name}!**\n\n"
                f"We truly appreciate your understanding and are always here to help you with the best possible experience.\n\n"
                f"💎 **MSA NODE Team**",
                parse_mode="Markdown"
            )
            print(f"📧 Sent resolution notification to user {user_id}")
        except Exception as e:
            print(f"⚠️ Failed to send DM to user {user_id}: {str(e)}")
        
        # 2. Edit the channel message with resolved status
        if channel_message_id and REVIEW_LOG_CHANNEL:
            try:
                # Escape Markdown v1 special chars in issue text + cap to prevent 4096 overflow
                _MAX_CHAN_ISSUE = 3400
                safe_issue = (
                    issue_text
                    .replace('*', '\\*')
                    .replace('_', '\\_')
                    .replace('`', '\\`')
                    .replace('[', '\\[')
                )
                if len(safe_issue) > _MAX_CHAN_ISSUE:
                    safe_issue = safe_issue[:_MAX_CHAN_ISSUE] + "\n_\u2026 (truncated \u2014 full text in database)_"
                # Build clean updated ticket message
                updated_ticket_msg = f"""
🎫 **SUPPORT TICKET** - ✅ **RESOLVED**
━━━━━━━━━━━━━━━━━━━━━━━━

📅 **Date:** {created_str}
⏰ **Resolved:** {resolved_str}
📋 **Type:** {ticket_type}

👤 **USER INFORMATION**
━━━━━━━━━━━━━━━━━━━━━━━━

**Name:** {user_name}
**Username:** @{username}
**User ID:** `{user_id}`
**MSA+ ID:** `{msa_id}`
**Total Support Requests:** {support_count}

🔍 **ISSUE DESCRIPTION**
━━━━━━━━━━━━━━━━━━━━━━━━

{safe_issue}

━━━━━━━━━━━━━━━━━━━━━━━━

✅ **STATUS:** Resolved
🕐 **Resolved At:** {resolved_str}
🤖 **Source:** MSA NODE Bot

💡 **Actions Completed:**
• User notified via DM
• Ticket status updated
• User can submit new tickets
"""
                
                await bot_1.edit_message_text(
                    chat_id=REVIEW_LOG_CHANNEL,
                    message_id=channel_message_id,
                    text=updated_ticket_msg,
                    parse_mode="Markdown"
                )
                print(f"✏️ Updated channel message {channel_message_id} with resolved status")
            except Exception as e:
                print(f"⚠️ Failed to edit channel message: {str(e)}")
        
        # 3. Confirm to admin
        await message.answer(
            f"✅ **TICKET RESOLVED SUCCESSFULLY!**\n\n"
            f"👤 **User:** {user_name}\n"
            f"🆔 **Telegram ID:** `{user_id}`\n"
            f"💳 **MSA+ ID:** `{msa_id}`\n"
            f"🎫 **Support Ticket:** #{support_count}\n"
            f"📅 **Submitted:** {created_str}\n"
            f"⏰ **Resolved:** {resolved_str}\n\n"
            f"✅ **Actions Completed:**\n"
            f"• ✉️ User notified via DM\n"
            f"• 📝 Channel message updated\n"
            f"• 🔓 User can submit new tickets\n\n"
            f"🎉 **Resolution complete!**",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
    else:
        await message.answer(
            "⚠️ **Failed to resolve ticket.**\n\nPlease try again.",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )


@router.message(F.text == "📨 REPLY")
async def reply_to_user_prompt(message: types.Message, state: FSMContext):
    """Send custom message to user about their ticket"""
    await state.set_state(SupportStates.waiting_for_reply_id)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "📨 **REPLY TO USER**\n\n"
        "Send the **MSA+ ID** or **Telegram ID** of the user you want to message.\n\n"
        "💡 After entering ID, you'll compose your reply message.",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_reply_id, ~F.text.startswith("/"))
async def process_reply_id(message: types.Message, state: FSMContext):
    """Process user ID for reply"""
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
        return
    
    search_id = message.text.strip().upper()
    
    user_id = None
    user_name = "User"
    msa_id = search_id if search_id.startswith("MSA") else "N/A"
    
    # Check if search term is digit (Telegram ID)
    is_telegram_id = search_id.isdigit()
    
    # 1. Try finding in support tickets first
    ticket = col_support_tickets.find_one({"msa_id": search_id}) if not is_telegram_id else col_support_tickets.find_one({"user_id": int(search_id)})
    
    if ticket:
        user_id = ticket.get('user_id')
        user_name = ticket.get('user_name', 'User')
        msa_id = ticket.get('msa_id', msa_id)
    else:
        # 2. If not found in tickets, search global MSA users collection
        if is_telegram_id:
            user_doc = col_msa_ids.find_one({"user_id": int(search_id)})
            if user_doc:
                user_id = user_doc.get("user_id")
                user_name = user_doc.get("first_name", "User")
                msa_id = user_doc.get("msa_id", "N/A")
        else:
            user_doc = col_msa_ids.find_one({"msa_id": search_id})
            if user_doc:
                user_id = user_doc.get("user_id")
                user_name = user_doc.get("first_name", "User")
                msa_id = user_doc.get("msa_id", search_id)
                
    if not user_id:
        await message.answer(
            f"❌ **User not found!**\n\n"
            f"No records found for ID: `{search_id}`\n\n"
            f"Try again or click ❌ CANCEL",
            parse_mode="Markdown"
        )
        return
    
    # Store user info and move to message composition
    await state.update_data(
        reply_user_id=user_id,
        reply_user_name=user_name,
        reply_msa_id=msa_id
    )
    await state.set_state(SupportStates.waiting_for_reply_message)
    
    quick_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚀 Issue Resolved & Access Restored")],
            [KeyboardButton(text="⏳ Investigating — We're on it!")],
            [KeyboardButton(text="🔒 Account Unlocked — Try again")],
            [KeyboardButton(text="❓ Need More Info / Screenshot")],
            [KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    await message.answer(
        f"📨 **MESSAGING: {user_name}**\n\n"
        f"🆔 Telegram ID: `{user_id}`\n"
        f"💳 MSA+ ID: `{msa_id}`\n\n"
        f"⚡ **Select a Quick Reply Template below**, or type a custom message:",
        reply_markup=quick_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_reply_message, ~F.text.startswith("/"))
async def process_reply_message(message: types.Message, state: FSMContext):
    """Send the reply message to user (supports Quick Templates & custom messages)"""
    txt = (message.text or message.caption or "").strip()
    if txt in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
        return
    
    data = await state.get_data()
    user_id = data.get('reply_user_id')
    user_name = data.get('reply_user_name')

    # Quick template mapping
    templates = {
        "🚀 Issue Resolved & Access Restored": "✨ **Great news!** Your support request has been resolved by our admin team. Everything should be working smoothly now.",
        "⏳ Investigating — We're on it!": "⏳ Our technical support team is actively investigating your request. We will update you as soon as possible!",
        "🔒 Account Unlocked — Try again": "🔒 Your account restriction/lock has been lifted. Please try accessing bot features again.",
        "❓ Need More Info / Screenshot": "❓ Could you please provide additional details or a screenshot of the error you encountered so we can assist you better?"
    }

    auto_resolve = (txt == "🚀 Issue Resolved & Access Restored")
    reply_text = templates.get(txt, txt)
    
    if len(reply_text) < 5:
        await message.answer(
            "⚠️ **Message too short!**\n\nPlease send a meaningful message (min 5 characters).",
            parse_mode="Markdown"
        )
        return
    
    # Send message to user via Bot 1
    try:
        await bot_1.send_message(
            user_id,
            f"📨 **MESSAGE FROM ADMIN TEAM**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{reply_text}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💡 Need more help? Use **📞 SUPPORT** in the menu.\n\n"
            f"💎 **MSA NODE Team**",
            parse_mode="Markdown"
        )

        resolved_note = ""
        if auto_resolve:
            res_result = col_support_tickets.update_many(
                {"user_id": user_id, "status": "open"},
                {"$set": {"status": "resolved", "resolved_at": now_local()}}
            )
            if res_result.modified_count > 0:
                resolved_note = f"\n✅ `{res_result.modified_count}` open ticket(s) automatically marked as **RESOLVED**!"
        
        await state.clear()
        await message.answer(
            f"✅ **Message sent to {user_name}!**\n\n"
            f"🆔 User ID: `{user_id}`\n"
            f"📨 Your message was delivered successfully.{resolved_note}",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
        print(f"📨 Admin sent reply to user {user_id} (auto_resolve={auto_resolve})")
        
    except Exception as e:
        await state.clear()
        await message.answer(
            f"❌ **Failed to send message!**\n\n"
            f"Error: {str(e)}\n\n"
            f"User may have blocked the bot.",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
        print(f"❌ Failed to send reply to user {user_id}: {str(e)}")


@router.message(F.text == "🔍 SEARCH TICKETS")
async def search_user_prompt(message: types.Message, state: FSMContext):
    """Search for user tickets"""
    await state.set_state(SupportStates.waiting_for_user_search)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🔍 **SEARCH TICKETS**\n\n"
        "Search by:\n"
        "• User name\n"
        "• Username (without @)\n"
        "• MSA+ ID\n"
        "• Telegram ID\n\n"
        "Send search term:",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_user_search, ~F.text.startswith("/"))
async def process_user_search(message: types.Message, state: FSMContext):
    """Process user search and show ticket history"""
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )
        return
    
    search_term = message.text.strip()
    
    # Build search query (supports multiple fields)
    search_query = {
        "$or": [
            {"user_name": {"$regex": search_term, "$options": "i"}},
            {"username": {"$regex": search_term, "$options": "i"}},
            {"msa_id": search_term.upper()}
        ]
    }
    
    # Add numeric search for Telegram ID
    if search_term.isdigit():
        search_query["$or"].append({"user_id": int(search_term)})
    
    tickets = list(col_support_tickets.find(search_query).sort("created_at", -1))
    
    await state.clear()
    
    if not tickets:
        await message.answer(
            f"❌ **No results found!**\n\n"
            f"No tickets found for: `{search_term}`",
            reply_markup=get_support_management_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Get user info from first ticket
    first_ticket = tickets[0]
    _ = first_ticket.get('user_name', 'Unknown')
    _ = first_ticket.get('username', 'none')
    user_id = first_ticket.get('user_id')
    _ = first_ticket.get('msa_id', 'N/A')
    # Send first page instead of truncated list
    await show_admin_search_ticket_page(message, user_id, 0)


async def show_admin_search_ticket_page(message_or_cb, user_id: int, page: int):
    """Show a specific page of a user's ticket history to admin"""
    tickets = list(col_support_tickets.find({"user_id": user_id}).sort("created_at", -1))
    
    if not tickets:
        if isinstance(message_or_cb, types.CallbackQuery):
            await message_or_cb.answer("No tickets found.", show_alert=True)
        return
        
    total = len(tickets)
    page = page % total
    ticket = tickets[page]
    
    user_name = ticket.get('user_name', 'Unknown')
    username = ticket.get('username', 'none')
    msa_id = ticket.get('msa_id', 'N/A')
    
    open_count = sum(1 for t in tickets if t.get('status') == 'open')
    resolved_count = sum(1 for t in tickets if t.get('status') == 'resolved')
    
    status = ticket.get('status', 'unknown')
    status_emoji = "⏳ Awaiting Review" if status == "open" else "✅ Resolved"
    created = ticket.get('created_at', now_local())
    date_str = created.strftime("%b %d, %Y at %I:%M %p") if hasattr(created, 'strftime') else str(created)
    issue = ticket.get('issue_text', 'No description')
    ticket_type = ticket.get('ticket_type', 'Text Only')
    # character_count was removed from new tickets (redundant); derive from issue_text directly
    issue_text_raw = ticket.get('issue_text', '')
    char_count = ticket.get('character_count') or len(issue_text_raw)
    support_num = ticket.get('support_count', page + 1)
    
    response = "🔍 **USER TICKET HISTORY**\n\n"
    response += f"👤 **{_escape_md(user_name)}** (@{username})\n"
    response += f"🆔 Telegram ID: `{user_id}`\n"
    response += f"💳 MSA+ ID: `{msa_id}`\n"
    response += f"📊 Total: {total} (⏳ {open_count} | ✅ {resolved_count})\n\n"
    
    response += "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    response += f"🎫 **Ticket #{support_num}** _({page + 1}/{total})_\n\n"
    response += f"**Status:** {status_emoji}\n"
    response += f"**Submitted:** {date_str}\n"
    
    resolved_at = ticket.get('resolved_at')
    if resolved_at:
        res_date_str = resolved_at.strftime('%b %d, %Y at %I:%M %p') if hasattr(resolved_at, 'strftime') else str(resolved_at)
        response += f"**Resolved:** {res_date_str}\n"
        
    response += f"**Type:** {ticket_type}\n"
    response += f"**Length:** {char_count} chars\n\n"
    response += "📝 **Message:**\n"
    response += f"_{_esc_md(issue)}_\n\n"
    response += "━━━━━━━━━━━━━━━━━━━━━━━━\n"
    
    # Build pagination
    nav_kb = None
    if total > 1:
        prev_pg = (page - 1) % total
        next_pg = (page + 1) % total
        nav_kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="◀️", callback_data=f"adm_tkt:{user_id}:{prev_pg}"),
            InlineKeyboardButton(text=f"📄 {page + 1}/{total}", callback_data="adm_noop"),
            InlineKeyboardButton(text="▶️", callback_data=f"adm_tkt:{user_id}:{next_pg}")
        ]])

    # Add "View in Channel" button if this ticket has a channel message linked
    channel_msg_id = ticket.get("channel_message_id")
    if channel_msg_id and REVIEW_LOG_CHANNEL:
        cid_str = str(abs(REVIEW_LOG_CHANNEL))
        if cid_str.startswith("100"):
            cid_str = cid_str[3:]
        view_url = f"https://t.me/c/{cid_str}/{channel_msg_id}"
        view_btn = InlineKeyboardButton(text="📺 View in Channel", url=view_url)
        if nav_kb:
            nav_kb.inline_keyboard.append([view_btn])
        else:
            nav_kb = InlineKeyboardMarkup(inline_keyboard=[[view_btn]])

    if isinstance(message_or_cb, types.Message):
        await message_or_cb.answer(response, reply_markup=nav_kb, parse_mode="Markdown")
        await message_or_cb.answer("Use options below or navigate history above:", reply_markup=get_support_management_menu())
    else:
        await message_or_cb.message.edit_text(response, reply_markup=nav_kb, parse_mode="Markdown")


@router.callback_query(F.data.startswith("adm_tkt:"))
async def admin_ticket_search_callback(callback: types.CallbackQuery):
    """Handle pagination for admin ticket search"""
    try:
        parts = callback.data.split(":")
        uid = int(parts[1])
        page = int(parts[2])
        await show_admin_search_ticket_page(callback, uid, page)
        await callback.answer()
    except Exception as e:
        print(f"Error in admin ticket pagination: {e}")
        await callback.answer("Error loading page.", show_alert=True)


@router.callback_query(F.data == "adm_noop")
async def admin_noop_callback(callback: types.CallbackQuery):
    await callback.answer()


@router.message(F.text == "🗑️ DELETE")
async def delete_ticket_prompt(message: types.Message, state: FSMContext):
    """Delete spam or test tickets"""
    await state.set_state(SupportStates.waiting_for_delete_ticket_id)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🗑️ **DELETE TICKET**\n\n"
        "⚠️ **Warning:** This permanently deletes the ticket!\n\n"
        "Send **MSA+ ID** or **Telegram ID** to delete their most recent ticket.\n\n"
        "💡 Use this for spam/test tickets only.",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_delete_ticket_id, ~F.text.startswith("/"))
async def process_delete_ticket(message: types.Message, state: FSMContext):
    """Process ticket deletion"""
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer(
            "❌ Operation cancelled.",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )
        return
    
    search_id = message.text.strip()
    
    # Find most recent ticket
    ticket = col_support_tickets.find_one(
        {"msa_id": search_id.upper()},
        sort=[("created_at", -1)]
    )
    
    if not ticket and search_id.isdigit():
        ticket = col_support_tickets.find_one(
            {"user_id": int(search_id)},
            sort=[("created_at", -1)]
        )
    
    if not ticket:
        await message.answer(
            f"❌ **Ticket not found!**\n\n"
            f"No tickets found for ID: `{search_id}`",
            parse_mode="Markdown"
        )
        return
    
    user_name = ticket.get('user_name', 'Unknown')
    user_id = ticket.get('user_id')
    created = ticket.get('created_at', now_local())
    created_str = created.strftime("%B %d, %Y at %I:%M %p")
    
    # Delete the ticket
    result = col_support_tickets.delete_one({"_id": ticket["_id"]})
    
    await state.clear()
    
    if result.deleted_count > 0:
        await message.answer(
            f"🗑️ **Ticket Deleted!**\n\n"
            f"👤 User: {user_name}\n"
            f"🆔 User ID: `{user_id}`\n"
            f"📅 Created: {created_str}\n\n"
            f"✅ Ticket removed from database.",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )
        print(f"🗑️ Deleted ticket for user {user_id}")
    else:
        await message.answer(
            "❌ **Failed to delete ticket.**",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )


@router.message(F.text == "📊 MORE OPTIONS")
async def more_options_handler(message: types.Message, state: FSMContext):
    """Show advanced support options"""
    await state.clear()
    await message.answer(
        "📊 **ADVANCED OPTIONS**\n\n"
        "Select an option:",
        reply_markup=get_support_more_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "⬅️ BACK TO SUPPORT")
async def back_to_support(message: types.Message, state: FSMContext):
    """Return to support menu"""
    await state.clear()
    pending_count = col_support_tickets.count_documents({"status": "open"})
    total_count = col_support_tickets.count_documents({})
    resolved_count = col_support_tickets.count_documents({"status": "resolved"})
    
    await message.answer(
        f"💬 **SUPPORT TICKET MANAGEMENT**\n\n"
        f"📊 **Statistics:**\n"
        f"⏳ Pending: **{pending_count}** tickets\n"
        f"✅ Resolved: **{resolved_count}** tickets\n"
        f"📋 Total: **{total_count}** tickets\n\n"
        f"**Select an action:**",
        reply_markup=get_support_management_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "👁 VIEW CHANNEL")
async def view_support_channel_handler(message: types.Message, state: FSMContext):
    """Ask for user/MSA ID then show direct links to that user's channel messages."""
    if not await has_permission(message.from_user.id, "support"):
        return

    if not REVIEW_LOG_CHANNEL:
        await message.answer(
            "⚠️ **Support channel not configured.**\n\n"
            "Please set `REVIEW_LOG_CHANNEL` in the environment.",
            parse_mode="Markdown",
            reply_markup=get_support_management_menu()
        )
        return

    await state.set_state(SupportStates.waiting_for_view_channel_id)
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    await message.answer(
        "👁 **VIEW MESSAGES IN SUPPORT CHANNEL**\n\n"
        "Enter the **MSA ID** (e.g. `MSA324935688`) or **Telegram User ID** to jump\n"
        "directly to that user’s ticket messages in the support channel.\n\n"
        "_I will show you a direct link for each message from that user._",
        parse_mode="Markdown",
        reply_markup=cancel_kb
    )


@router.message(SupportStates.waiting_for_view_channel_id, ~F.text.startswith("/"))
async def process_view_channel_id(message: types.Message, state: FSMContext):
    """Look up stored channel_message_ids for the user and return direct t.me links."""
    if message.text and message.text.strip() in ["\u274c CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("❌ Cancelled.", reply_markup=get_support_management_menu(), parse_mode="Markdown")
        return

    search_input = message.text.strip()

    # Build query
    if search_input.upper().startswith("MSA"):
        query = {"msa_id": search_input.upper()}
    elif search_input.isdigit():
        query = {"user_id": int(search_input)}
    else:
        query = {"user_name": {"$regex": f"^{search_input}$", "$options": "i"}}

    tickets = list(col_support_tickets.find(query).sort("created_at", -1))

    await state.clear()

    if not tickets:
        await message.answer(
            f"❌ **No tickets found** for `{search_input}`\n\n"
            "Check MSA ID or Telegram User ID and try again.",
            parse_mode="Markdown",
            reply_markup=get_support_management_menu()
        )
        return

    # Build channel base URL
    cid_str = str(abs(REVIEW_LOG_CHANNEL))
    if cid_str.startswith("100"):
        cid_str = cid_str[3:]

    # Collect tickets that have a stored channel message ID
    linked = [(t, t.get("channel_message_id")) for t in tickets if t.get("channel_message_id")]
    no_link = [t for t in tickets if not t.get("channel_message_id")]

    first = tickets[0]
    user_name  = first.get("user_name", "Unknown")
    user_id    = first.get("user_id", "?")
    msa_id     = first.get("msa_id", "N/A")
    username   = first.get("username", "none")

    header = (
        f"👁 **CHANNEL MESSAGES — {user_name}**\n"
        f"🆔 MSA: `{msa_id}` · TG: `{user_id}` · @{username}\n"
        f"📊 Total tickets: {len(tickets)} · 🔗 With channel link: {len(linked)}\n\n"
        "Click a button below to jump directly to that message in the support channel:"
    )

    if not linked:
        await message.answer(
            header + "\n\n⚠️ No channel message links stored for this user.\n"
            "_Old tickets submitted before message tracking was added have no link._",
            parse_mode="Markdown",
            reply_markup=get_support_management_menu()
        )
        return

    # Build one inline button per linked ticket (max 40 buttons to stay safe)
    buttons = []
    for t, msg_id in linked[:40]:
        created  = t.get("created_at", now_local())
        date_str = created.strftime("%b %d %I:%M %p")
        status   = "✅" if t.get("status") == "resolved" else "⏳"
        label    = f"{status} {date_str} — #{t.get('support_count', '?')}"
        url      = f"https://t.me/c/{cid_str}/{msg_id}"
        buttons.append([InlineKeyboardButton(text=label, url=url)])

    if no_link:
        header += f"\n\n⚠️ {len(no_link)} older ticket(s) have no channel link stored."

    nav_kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer(header, parse_mode="Markdown", reply_markup=nav_kb)
    await message.answer(
        "_Each button above opens that exact message in the support channel._",
        parse_mode="Markdown",
        reply_markup=get_support_management_menu()
    )


@router.message(F.text == "📈 STATISTICS")
async def statistics_handler(message: types.Message, state: FSMContext):
    """Show advanced ticket statistics"""
    await state.clear()
    
    # Overall stats
    total = col_support_tickets.count_documents({})
    open_count = col_support_tickets.count_documents({"status": "open"})
    resolved = col_support_tickets.count_documents({"status": "resolved"})
    
    # Today's stats
    today_start = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
    today_tickets = col_support_tickets.count_documents({"created_at": {"$gte": today_start}})
    today_resolved = col_support_tickets.count_documents({
        "status": "resolved",
        "resolved_at": {"$gte": today_start}
    })
    
    # Most active users
    pipeline = [
        {"$group": {"_id": "$user_id", "count": {"$sum": 1}, "user_name": {"$first": "$user_name"}}},
        {"$sort": {"count": -1}},
        {"$limit": 5}
    ]
    top_users = list(col_support_tickets.aggregate(pipeline))
    
    # Average resolution time (for resolved tickets)
    resolved_tickets = list(col_support_tickets.find({
        "status": "resolved",
        "resolved_at": {"$exists": True}
    }).limit(50))
    
    if resolved_tickets:
        resolution_times = []
        for ticket in resolved_tickets:
            created = ticket.get('created_at')
            resolved_at = ticket.get('resolved_at')
            if created and resolved_at:
                delta = (resolved_at - created).total_seconds() / 3600  # hours
                resolution_times.append(delta)
        
        avg_time = sum(resolution_times) / len(resolution_times) if resolution_times else 0
        avg_hours = int(avg_time)
        avg_minutes = int((avg_time - avg_hours) * 60)
    else:
        avg_hours = avg_minutes = 0
    
    response = "📈 **SUPPORT STATISTICS**\n\n"
    response += "📊 **Overall:**\n"
    response += f"📋 Total Tickets: {total}\n"
    response += f"⏳ Open: {open_count}\n"
    response += f"✅ Resolved: {resolved}\n"
    response += f"📊 Resolution Rate: {(resolved/total*100):.1f}%\n\n"
    
    response += "📅 **Today:**\n"
    response += f"🆕 New Tickets: {today_tickets}\n"
    response += f"✅ Resolved: {today_resolved}\n\n"
    
    response += "⏱️ **Performance:**\n"
    response += f"Avg Resolution Time: {avg_hours}h {avg_minutes}m\n\n"
    
    response += "👥 **Top 5 Users:**\n"
    for i, user in enumerate(top_users, 1):
        response += f"{i}. {user['user_name']} - {user['count']} tickets\n"
    
    await message.answer(
        response,
        reply_markup=get_support_more_menu(),
        parse_mode="Markdown"
    )


@router.message(F.text == "🚨 PRIORITY")
async def priority_prompt(message: types.Message, state: FSMContext):
    """Set ticket priority"""
    await state.set_state(SupportStates.waiting_for_priority_id)
    
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        "🚨 **SET PRIORITY**\n\n"
        "Send **MSA+ ID** or **Telegram ID** to set priority for their open ticket.",
        reply_markup=cancel_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_priority_id, ~F.text.startswith("/"))
async def process_priority_id(message: types.Message, state: FSMContext):
    """Get ticket for priority setting"""
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_support_more_menu(), parse_mode="Markdown")
        return
    
    search_id = message.text.strip()
    ticket = col_support_tickets.find_one({"msa_id": search_id.upper(), "status": "open"})
    
    if not ticket and search_id.isdigit():
        ticket = col_support_tickets.find_one({"user_id": int(search_id), "status": "open"})
    
    if not ticket:
        await message.answer(
            f"❌ **No open ticket found for:** `{search_id}`",
            parse_mode="Markdown"
        )
        return
    
    await state.update_data(priority_ticket_id=str(ticket["_id"]))
    await state.set_state(SupportStates.waiting_for_priority_level)
    
    priority_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔴 URGENT"), KeyboardButton(text="🟠 HIGH")],
            [KeyboardButton(text="🟡 NORMAL"), KeyboardButton(text="🟢 LOW")],
            [KeyboardButton(text="❌ CANCEL")]
        ],
        resize_keyboard=True
    )
    
    await message.answer(
        f"🚨 **Set priority for {ticket.get('user_name')}**\n\n"
        f"Select priority level:",
        reply_markup=priority_kb,
        parse_mode="Markdown"
    )


@router.message(SupportStates.waiting_for_priority_level, ~F.text.startswith("/"))
async def process_priority_level(message: types.Message, state: FSMContext):
    """Set the priority level"""
    if message.text in ["❌ CANCEL", "/cancel"]:
        await state.clear()
        await message.answer("❌ Operation cancelled.", reply_markup=get_support_more_menu(), parse_mode="Markdown")
        return
    
    priority_map = {
        "🔴 URGENT": "urgent",
        "🟠 HIGH": "high",
        "🟡 NORMAL": "normal",
        "🟢 LOW": "low"
    }
    
    priority = priority_map.get(message.text)
    if not priority:
        await message.answer("⚠️ **Invalid priority!** Select from buttons.", parse_mode="Markdown")
        return
    
    data = await state.get_data()
    ticket_id = data.get('priority_ticket_id')
    
    result = col_support_tickets.update_one(
        {"_id": ObjectId(ticket_id)},
        {"$set": {"priority": priority}}
    )
    
    await state.clear()
    
    if result.modified_count > 0:
        await message.answer(
            f"✅ **Priority set to {message.text}**",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )
    else:
        await message.answer(
            "❌ **Failed to set priority.**",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )


@router.message(F.text == "⏰ AUTO-CLOSE")
async def auto_close_handler(message: types.Message, state: FSMContext):
    """Auto-close tickets older than 7 days"""
    await state.clear()
    
    # Find tickets older than 7 days
    seven_days_ago = now_local() - timedelta(days=7)
    old_tickets = list(col_support_tickets.find({
        "status": "open",
        "created_at": {"$lt": seven_days_ago}
    }))
    
    if not old_tickets:
        await message.answer(
            "✅ **No old tickets to close!**\n\n"
            "All open tickets are less than 7 days old.",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Auto-close them
    closed_count = 0
    for ticket in old_tickets:
        user_id = ticket.get('user_id')
        user_name = ticket.get('user_name', 'User')
        
        # Update database
        col_support_tickets.update_one(
            {"_id": ticket["_id"]},
            {"$set": {"status": "resolved", "resolved_at": now_local(), "auto_closed": True}}
        )
        
        # Notify user
        try:
            await bot_1.send_message(
                user_id,
                f"⏰ **Ticket Auto-Closed**\n\n"
                f"Hi {user_name},\n\n"
                f"Your support ticket has been automatically closed after 7 days.\n\n"
                f"If you still need help, please submit a new ticket using **📞 SUPPORT**.\n\n"
                f"💎 **MSA NODE Team**",
                parse_mode="Markdown"
            )
        except:
            pass
        
        closed_count += 1
    
    await message.answer(
        f"✅ **Auto-closed {closed_count} old tickets!**\n\n"
        f"All tickets older than 7 days have been resolved and users notified.",
        reply_markup=get_support_more_menu(),
        parse_mode="Markdown"
    )
    print(f"⏰ Auto-closed {closed_count} tickets older than 7 days")


@router.message(F.text == "📤 EXPORT")
async def export_handler(message: types.Message, state: FSMContext):
    """Export tickets to CSV file"""
    await state.clear()
    
    import csv
    import io
    
    # Get all tickets
    tickets = list(col_support_tickets.find({}))
    
    if not tickets:
        await message.answer(
            "❌ **No tickets to export!**",
            reply_markup=get_support_more_menu(),
            parse_mode="Markdown"
        )
        return
    
    # Create CSV in memory
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Headers
    writer.writerow([
        'User ID', 'Name', 'Username', 'MSA+ ID', 'Issue', 
        'Status', 'Created', 'Resolved', 'Priority', 'Support Count'
    ])
    
    # Data
    for ticket in tickets:
        writer.writerow([
            ticket.get('user_id', ''),
            ticket.get('user_name', ''),
            ticket.get('username', ''),
            ticket.get('msa_id', ''),
            ticket.get('issue_text', '')[:100],
            ticket.get('status', ''),
            ticket.get('created_at', ''),
            ticket.get('resolved_at', ''),
            ticket.get('priority', 'normal'),
            ticket.get('support_count', 1)
        ])
    
    # Convert to bytes
    csv_bytes = output.getvalue().encode('utf-8')
    
    # Create filename with timestamp
    filename = f"support_tickets_{now_local().strftime('%Y%m%d_%H%M%S')}.csv"
    
    # Send as document
    from aiogram.types import BufferedInputFile
    file = BufferedInputFile(csv_bytes, filename=filename)
    
    await message.answer_document(
        file,
        caption=f"📤 **Support Tickets Export**\n\n"
                f"📋 Total Tickets: {len(tickets)}\n"
                f"📅 Generated: {now_local().strftime('%Y-%m-%d %H:%M:%S')}",
        parse_mode="Markdown"
    )
    
    await message.answer(
        "✅ **Export complete!**",
        reply_markup=get_support_more_menu(),
        parse_mode="Markdown"
    )
    print(f"📤 Exported {len(tickets)} tickets to CSV")

