"""Bot 1 module: `bot1.handlers.support`."""
from aiogram.filters import Command
from pymongo.errors import DuplicateKeyError
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram import Router
from aiogram.filters import StateFilter
import asyncio
from datetime import timedelta
from aiogram import types

from bot1.config import ANIM_FAST, ANIM_MEDIUM, ANIM_SLOW, OWNER_ID, REVIEW_LOG_CHANNEL, _escape_md, bot, logger, now_local, safe_format_date
from bot1.database import col_support_tickets
from bot1.keyboards import get_banned_user_keyboard, get_resolution_keyboard, get_support_menu, get_user_menu, get_verification_keyboard
from bot1.services.anti_spam import _check_freeze, anti_spam, rate_limit, safe_delete_message
from bot1.services.msa_id import get_user_msa_id
from bot1.services.ticket_validation import MAX_TICKET_LENGTH, MIN_TICKET_LENGTH, _build_support_security_notice, _detect_nsfw_caption_terms, _get_support_lock_remaining, _live_refresh_ticket_cooldown, _register_support_violation, check_ticket_rate_limit, record_ticket_submission, validate_ticket_content
from bot1.services.verification import check_channel_membership, check_if_banned, check_maintenance_mode, get_user_verification_status
from bot1.states import SearchCodeStates, SupportStates

router = Router(name="support")

@router.message(F.text == "📞 SUPPORT")
@rate_limit(2.0)  # 2 second cooldown
@anti_spam("support")
async def support_menu(message: types.Message, state: FSMContext):
    """Handle Support button - show support options"""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Check if user is banned - allow support access for banned users
    ban_doc = await check_if_banned(message.from_user.id)
    is_banned = ban_doc is not None
    
    # Check vault access (skip for banned users)
    if not is_banned:
        is_in_vault = await check_channel_membership(message.from_user.id)
    else:
        is_in_vault = True  # Allow banned users to bypass vault check for support
    
    if not is_in_vault:
        user_data = get_user_verification_status(message.from_user.id)
        was_ever_verified = user_data.get('ever_verified', False)
        user_name = message.from_user.first_name or "User"
        
        if was_ever_verified:
            await message.answer(
                f"🔒 **{_escape_md(user_name)}, SUPPORT IS VAULT-ONLY**\n\n"
                f"Support is for **verified members only**.\n"
                f"You need access to get help.\n\n"
                f"**Join the vault first.**\n\n"
                "🛍️ **Rejoin. Get Support.**",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, **Support** is exclusive to Vault Members.\n\n"
                f"📌 **Click the join button below** to unlock full access.\n\n"
                "_Once joined, all features will be available immediately._",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        return
    
    # Clear any existing state
    await state.clear()
    
    # 🎬 FAST SUPPORT LOADING
    msg = await message.answer("📞 Opening Support Center...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    
    first_name = message.from_user.first_name or "Member"
    
    support_text = f"""
📞 **SUPPORT CENTER**
━━━━━━━━━━━━━━━━━━━━━

Welcome, **{_escape_md(first_name)}**! 👋

**Select your issue category:**

📄 **PDF/LINK ISSUES**
   Problems with PDFs, links, codes

🔧 **TROUBLESHOOTING**
   Bot performance, errors, bugs

❓ **OTHER ISSUES**
   General questions & help

🎫 **RAISE A TICKET**
   Submit issue to admin team

🔙 **BACK TO MENU**
   Return to main menu

━━━━━━━━━━━━━━━━━━━━━

💡 **Tip:** Check categories first for instant solutions!
"""
    
    await message.answer(
        support_text,
        reply_markup=get_support_menu(),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} opened Support Center")


@router.message(F.text == "📄 PDF/LINK ISSUES")
@rate_limit(2.0)
@anti_spam("pdf_issues")
async def pdf_link_issues_handler(message: types.Message):
    """Handle PDF/Link Issues category"""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Check vault access
    is_in_vault = await check_channel_membership(message.from_user.id)
    if not is_in_vault:
        await message.answer(
            "🔒 **ACCESS DENIED**\n\nJoin the vault to access support.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Get user info for personalization
    first_name = message.from_user.first_name or "Member"
    
    # 🎬 FAST SUPPORT LOADING
    msg = await message.answer("📄 Loading PDF & Link solutions...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    
    help_text = f"""
📄 **PDF & LINK ISSUES**
━━━━━━━━━━━━━━━━━━━━━━━━━━

👋 **{_escape_md(first_name)}, I'm here to help with your PDF/Link issues.**

**🔍 COMMON PROBLEMS & SOLUTIONS:**

**Problem 1: Link Not Working**
`Solution:`
• Verify you are in the vault channel
• Don't modify or edit the link
• Wait 2-3 seconds and try again
• Clear Telegram cache and retry

**Problem 2: PDF Not Opening**
`Solution:`
• Check your internet connection
• Update Telegram app to latest version
• Try opening in external browser
• Download and open in PDF reader

**Problem 3: MSA CODE Invalid**
`Solution:`
• Check spelling carefully (case sensitive)
• Ensure you copied the full code
• Code must match video/post source
• Try manual entry instead of paste

**Problem 4: Content Not Delivered**
`Solution:`
• Wait 5-10 seconds (processing time)
• Check if bot sent multiple messages
• Don't spam the button
• Use /start to reset bot

**Problem 5: Google Drive Access Denied**
`Solution:`
• Link opens automatically in Drive
• Make sure you're logged into Google
• Try incognito/private mode
• Request access if prompted

━━━━━━━━━━━━━━━━━━━━━━━━━━

💬 **{_escape_md(first_name)}, did any of these solutions work for you?**

✅ If your issue is resolved, click **RESOLVED**
🔍 Need to check other categories? Click **CHECK OTHER**
🎫 Still need help? Click **RAISE A TICKET** to reach admin

*I'm here to help!*
"""
    
    await message.answer(
        help_text,
        reply_markup=get_resolution_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} viewed PDF/Link Issues")


@router.message(F.text == "🔧 TROUBLESHOOTING")
@rate_limit(2.0)
@anti_spam("troubleshooting")
async def troubleshooting_handler(message: types.Message):
    """Handle Troubleshooting category"""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Check vault access
    is_in_vault = await check_channel_membership(message.from_user.id)
    if not is_in_vault:
        await message.answer(
            "🔒 **ACCESS DENIED**\n\nJoin the vault to access support.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Get user info for personalization
    first_name = message.from_user.first_name or "Member"
    
    # 🎬 FAST TROUBLESHOOTING LOADING
    msg = await message.answer("🔧 Loading troubleshooting guide...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    
    help_text = f"""
🔧 **TROUBLESHOOTING GUIDE**
━━━━━━━━━━━━━━━━━━━━━━━━━━

👋 **{_escape_md(first_name)}, let's fix your technical issues together.**

**⚡ PERFORMANCE ISSUES:**

**Issue: Bot is Slow/Laggy**
`Solution:`
• Wait 2-3 seconds between commands
• Don't spam buttons repeatedly
• Check your network connection
• Restart Telegram app
• Clear Telegram cache

**Issue: Commands Not Working**
`Solution:`
• Use /start to reset the agent
• Check vault membership status
• Wait for animations to complete
• Don't send multiple commands at once

**Issue: Stuck in Search Mode**
`Solution:`
• Click ❌ CANCEL button
• Send /start command
• Wait 10 seconds before retrying

**Issue: Menu Buttons Missing**
`Solution:`
• Send /menu command
• Restart Telegram app
• Use /start to reload interface

━━━━━━━━━━━━━━━━━━━━━━━━━━

**🚨 ERROR MESSAGES:**

**"Access Denied"**
• Join the vault channel first
• Verify membership status
• Wait 10 seconds after joining

**"Invalid Code"**
• Check code spelling
• Ensure exact match from source
• Try uppercase/lowercase variants

**"Rate Limited"**
• You clicked too fast
• Wait 2-3 seconds
• Prevents Telegram ban

━━━━━━━━━━━━━━━━━━━━━━━━━━

**💡 BEST PRACTICES:**

✅ Wait for bot responses
✅ Follow on-screen instructions
✅ One command at a time
✅ Keep Telegram updated
✅ Stable internet connection

━━━━━━━━━━━━━━━━━━━━━━━━━━

💬 **{first_name}, were you able to fix the issue?**

✅ Problem solved? Click **RESOLVED**
🔍 Want to explore other solutions? Click **CHECK OTHER**
🎫 Need direct admin support? Click **RAISE A TICKET**

*We're committed to getting you back on track!*
"""
    
    await message.answer(
        help_text,
        reply_markup=get_resolution_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} viewed Troubleshooting")


@router.message(F.text == "❓ OTHER ISSUES")
@rate_limit(2.0)
@anti_spam("other_issues")
async def other_issues_handler(message: types.Message):
    """Handle Other Issues category"""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Check vault access
    is_in_vault = await check_channel_membership(message.from_user.id)
    if not is_in_vault:
        await message.answer(
            "🔒 **ACCESS DENIED**\n\nJoin the vault to access support.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Get user info for personalization
    first_name = message.from_user.first_name or "Member"
    
    # 🎬 FAST HELP LOADING
    msg = await message.answer("❓ Loading help center...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    
    help_text = f"""
❓ **OTHER QUESTIONS & HELP**
━━━━━━━━━━━━━━━━━━━━━━━━━━

👋 **{_escape_md(first_name)}, I have answers to your general questions.**

**📚 GENERAL INFORMATION:**

**Q: How do I access content?**
`A:` Click links from videos or use SEARCH CODE with MSA CODES.

**Q: Where do I find MSA CODES?**
`A:` MSA CODES are shown in YouTube videos **Only**.

**Q: How to use SEARCH CODE?**
`A:` Click 🔍 SEARCH CODE → Enter MSA CODE → Receive content

**Q: What is MSA+ ID?**
`A:` Your unique member identification number. View in DASHBOARD.

**Q: Can I share content?**
`A:` No. All vault content is exclusive for members only.

━━━━━━━━━━━━━━━━━━━━━━━━━━

**🔐 ACCOUNT & ACCESS:**

**Q: I left vault, what happens?**
`A:` Access revoked immediately. Rejoin to restore full access.

**Q: Can I rejoin after leaving?**
`A:` Yes. Rejoin vault channel to restore access instantly.

**Q: How to check my status?**
`A:` Use 📊 DASHBOARD to view your profile and membership info.

━━━━━━━━━━━━━━━━━━━━━━━━━━

**📱 PLATFORM SUPPORT:**

**Q: Does bot work on mobile?**
`A:` Yes. Fully optimized for mobile and desktop.

**Q: Which Telegram version?**
`A:` Works on all: Official app, Web, Desktop.

**Q: Need special permissions?**
`A:` Only vault channel membership required.

━━━━━━━━━━━━━━━━━━━━━━━━━━

**📖 RESOURCES:**

• Check 📚 GUIDE for complete manual
• Review 📜 RULES for community guidelines
• Visit vault for announcements

━━━━━━━━━━━━━━━━━━━━━━━━━━

💬 **{first_name}, did you find what you were looking for?**

✅ Got your answer? Click **RESOLVED**
🔍 Need to check other sections? Click **CHECK OTHER**
🎫 Have a specific question for admin? Click **RAISE A TICKET**

*Always happy to help!*
"""
    
    await message.answer(
        help_text,
        reply_markup=get_resolution_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} viewed Other Issues")


async def _require_vault_check(
    message: types.Message,
    state: FSMContext | None = None
) -> bool:
    """
    Check that the user is a vault (channel) member before allowing
    access to support features.  If they're not a member, send a
    'join first' prompt and return True so the caller can early-return.
    Optionally clears FSM state to avoid stuck flows.
    """
    is_member = await check_channel_membership(message.from_user.id)
    if not is_member:
        if state:
            await state.clear()
        first_name = message.from_user.first_name or "Member"
        user_id = message.from_user.id
        user_data = get_user_verification_status(user_id)
        was_ever_verified = user_data.get('ever_verified', False)
        
        await message.answer(
        f"🔐 **VAULT ACCESS REQUIRED**\n\n"
        f"Hey {_escape_md(first_name)}, this feature is exclusive to Vault Members.\n\n"
        f"📌 **Click the join button below** to unlock full support access.\n\n"
            "_Once joined, all features will be available immediately._",
            reply_markup=get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified),
            parse_mode=ParseMode.MARKDOWN
        )
        return True
    return False


@router.message(F.text == "✅ RESOLVED")
@rate_limit(cooldown=1.0)
@anti_spam("resolved")
async def resolved_handler(message: types.Message):
    
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Vault check
    if await _require_vault_check(message):
        return

    first_name = message.from_user.first_name or "Member"
    
    # 🎬 SUCCESS ANIMATION
    msg = await message.answer("✨")
    await asyncio.sleep(ANIM_FAST)
    await msg.edit_text("✨ ✨")
    await asyncio.sleep(ANIM_FAST)
    await msg.edit_text("✨ ✨ ✨")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    
    await message.answer(
        f"✅ **EXCELLENT, {_escape_md(first_name)}!**\n\n"
        f"I'm glad we could resolve your issue together!\n\n"
        f"🛍️ **You're all set now.**\n\n"
        f"If you ever need support again, I'm here 24/7.\n"
        f"Just click **📞 SUPPORT** anytime.\n\n"
        "`Returning to main menu...`",
        reply_markup=get_user_menu(message.from_user.id),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} marked issue as resolved")


@router.message(F.text == "🔍 CHECK OTHER")
@rate_limit(1.5)
@anti_spam("check_other")
async def check_other_handler(message: types.Message):
    """Handle Check Other button"""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Vault check
    if await _require_vault_check(message):
        return

    first_name = message.from_user.first_name or "Member"
    
    # 🎬 TRANSITION ANIMATION
    msg = await message.answer("🔄 Switching categories...")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    
    await message.answer(
        f"🔍 **BROWSE OTHER SOLUTIONS, {_escape_md(first_name)}**\n\n"
        f"Let's explore other support categories to find what you need.\n\n"
        "**Select another category below:**",
        reply_markup=get_support_menu(),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} checking other categories")


@router.message(F.text == "🎫 RAISE A TICKET")
@rate_limit(2.0)
@anti_spam("raise_ticket")
async def raise_ticket_handler(message: types.Message, state: FSMContext):
    """Handle Raise a Ticket button - check for existing ticket first"""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Check vault access
    if await _require_vault_check(message):
        return
    
    user_id = message.from_user.id
    first_name = message.from_user.first_name or "Member"

    # ── Security lock gate — block BEFORE showing the form ────────────────────
    # Lock is stored in MongoDB, persists across bot restarts and vault leave/rejoin
    lock_remaining = _get_support_lock_remaining(user_id)
    if lock_remaining > 0:
        await message.answer(
            _build_support_security_notice(
                first_name,
                "Temporary lock due to repeated unsafe/spam submissions",
                warning_count=0,
                lock_remaining=lock_remaining,
            ),
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN,
        )
        logger.info(f"User {user_id} blocked at RAISE A TICKET entry — support lock active ({lock_remaining}s remaining)")
        return
    # ──────────────────────────────────────────────────────────────────────────

    # Check if user has an open ticket
    existing_ticket = col_support_tickets.find_one({
        "user_id": user_id,
        "status": "open"
    })
    
    if existing_ticket:
        # User already has an open ticket - show lock message
        first_name = message.from_user.first_name or "Member"
        ticket_date = existing_ticket.get('created_at', now_local())
        date_str = safe_format_date(ticket_date, "%B %d, %Y at %I:%M %p", "Recently")
        
        # 🎬 LOCK ANIMATION
        msg = await message.answer("🔒 Checking ticket status...")
        await asyncio.sleep(ANIM_MEDIUM)
        await safe_delete_message(msg)
        
        await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔒  **ACTIVE TICKET IN PROGRESS**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"**{_escape_md(first_name)}**, you already have an open support request currently being reviewed by our team.\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📋  **CURRENT TICKET STATUS**\n\n"
            f"   📅  Submitted:   {date_str}\n"
            f"   🔄  Status:      ⏳ Awaiting Admin Review\n"
            f"   ⏰  Response:   Within 24–48 hours\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"⚠️  One active ticket is allowed at a time.\n"
            f"   You can submit a new ticket only after this one is resolved.\n\n"
            f"💡  Our admin team will contact you directly via DM.\n"
            "   _Please allow up to 24–48 hours for a response._",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"User {user_id} tried to submit ticket while one is open")
        return

    # Cooldown gate — one ticket every 24h, with live auto-refresh preview
    rate_ok, rate_msg = check_ticket_rate_limit(user_id, first_name)
    if not rate_ok:
        cooldown_msg = await message.answer(rate_msg, parse_mode=ParseMode.MARKDOWN)
        await _live_refresh_ticket_cooldown(cooldown_msg, user_id, first_name, seconds=20)
        return

    
    # 🎬 TICKET PREPARATION ANIMATION
    msg = await message.answer("🎫 Preparing ticket form...")
    await asyncio.sleep(ANIM_MEDIUM)
    
    await msg.edit_text(f"📝 **Setting up for {first_name}...**")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    
    # Add cancel button
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True
    )
    
    await message.answer(
        f"🎫  **SUPPORT TICKET FORM**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤  **{_escape_md(first_name)}**, our admin team is ready to review your request.\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📝  **DESCRIBE YOUR ISSUE**\n\n"
        f"Please include:\n"
        f"   ›  What the problem is\n"
        f"   ›  When it started\n"
        f"   ›  What you tried before contacting us\n"
        f"   ›  Any error messages or reference codes\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📎  **ACCEPTED FORMATS**\n\n"
        f"   📷  Photo — 1 image, caption required\n"
        f"   🎥  Video — max 3 minutes · max 50 MB, caption required\n"
        f"   📄  Text only — {MIN_TICKET_LENGTH}–{MAX_TICKET_LENGTH} characters\n\n"
        f"⚠️  _One media file per ticket only._\n"
        f"_Documents, voice notes, GIFs, and stickers are not accepted._\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"✍️  **{_escape_md(first_name)}**, type your message or send media below.\n\n"
        "_Tap_ **❌ CANCEL** _to exit at any time._",
        reply_markup=cancel_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    
    # Set state to wait for issue description
    await state.set_state(SupportStates.waiting_for_issue)
    logger.info(f"User {message.from_user.id} started ticket submission")


@router.message(SupportStates.waiting_for_issue, ~F.text.startswith("/"))
@rate_limit(1.5)
@anti_spam("submit_ticket")
async def process_ticket_submission(message: types.Message, state: FSMContext):
    """Process the ticket submission with text/photo/video and comprehensive validation"""
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        await state.clear()
        return

    # Vault check (clears state if user left vault mid-flow)
    if await _require_vault_check(message):
        await state.clear()
        return

    # Get user info for personalization
    user_id = message.from_user.id
    user_name = message.from_user.first_name or "Member"

    # Concurrency guard: if a ticket is already open, block immediately
    open_ticket = col_support_tickets.find_one({"user_id": user_id, "status": "open"})
    if open_ticket:
        created_at = open_ticket.get("created_at", now_local())
        created_text = safe_format_date(created_at, "%B %d, %Y at %I:%M %p", "Recently")
        await state.clear()
        await message.answer(
        f"🔒 **ACTIVE TICKET ALREADY OPEN**\n\n"
        f"{_escape_md(user_name)}, you already have an active support ticket.\n"
        f"📅 Submitted: {created_text}\n\n"
            "Please wait for admin response before opening another ticket.",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Security lock gate (triggered by repeated abusive submissions)
    lock_remaining = _get_support_lock_remaining(user_id)
    if lock_remaining > 0:
        await message.answer(
            _build_support_security_notice(
                user_name,
                "Temporary lock due to repeated unsafe/spam submissions",
                warning_count=0,
                lock_remaining=lock_remaining,
            ),
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Determine content type and extract text
    has_photo  = message.photo is not None
    has_video  = message.video is not None
    # Detect unsupported media types (documents, voice, stickers, GIFs, etc.)
    has_unsupported = any([
        message.voice       is not None,
        message.audio       is not None,
        message.document    is not None,
        message.sticker     is not None,
        message.animation   is not None,
        message.video_note  is not None,
    ])
    issue_text = (message.caption or message.text or "").strip()

    # Check if user canceled or navigated back
    if issue_text in {"🔙 BACK TO MENU", "🏠 MAIN MENU"}:
        await state.clear()
        await back_to_menu_handler(message, state)
        return
    if issue_text == "🔙 BACK TO SUPPORT":
        await state.clear()
        await support_menu(message, state)
        return
    if issue_text.upper() == "CANCEL" or issue_text == "❌ CANCEL":
        await state.clear()
        await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"❌  **TICKET CANCELLED**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{_escape_md(user_name)}, your ticket request has been cancelled.\n\n"
            "_You can raise a new ticket any time you need help._",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # ── Reject unsupported media types ───────────────────────────────────────
    if has_unsupported:
        warn_count, lock_remaining, _ = _register_support_violation(user_id)
        await message.answer(
        f"⚠️  **UNSUPPORTED FILE TYPE**\n\n"
        f"**{_escape_md(user_name)}**, only the following are accepted in a ticket:\n\n"
        f"   📷  Photo (1 image with caption)\n"
            f"   🎥  Video (max 3 min · 50 MB, with caption)\n"
            f"   📄  Text description\n\n"
            f"❌  Documents, voice notes, GIFs, stickers, and audio are not accepted.\n\n"
            "_Please resend using a supported format, or tap_ **❌ CANCEL** _to exit._",
            parse_mode=ParseMode.MARKDOWN
        )
        await message.answer(
            _build_support_security_notice(
                user_name,
                "Unsupported media submitted (documents/voice/GIF/stickers/audio)",
                warning_count=warn_count,
                lock_remaining=lock_remaining,
            ),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # ── Reject album / media group — only exactly 1 photo or 1 video per ticket ─
    if message.media_group_id:
        warn_count, lock_remaining, _ = _register_support_violation(user_id)
        await message.answer(
        f"⚠️  **ALBUM NOT ALLOWED**\n\n"
        f"**{_escape_md(user_name)}**, you sent multiple files (an album).\n\n"
        f"📋  **Only 1 media file is accepted per ticket:**\n"
            f"   📷  1 photo — with a caption describing your issue\n"
            f"   🎥  1 video — max 3 min · 50 MB, with a caption\n\n"
            f"❌  Albums and multiple attachments are strictly denied.\n\n"
            "_Please resend with a single image or video. Tap_ **❌ CANCEL** _to exit._",
            parse_mode=ParseMode.MARKDOWN
        )
        await message.answer(
            _build_support_security_notice(
                user_name,
                "Multiple media files/album submitted (only one attachment allowed)",
                warning_count=warn_count,
                lock_remaining=lock_remaining,
            ),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # ── Reject combined photo + video (one media per ticket only) ────────────
    if has_photo and has_video:
        warn_count, lock_remaining, _ = _register_support_violation(user_id)
        await message.answer(
        f"⚠️  **ONE MEDIA FILE ONLY**\n\n"
        f"**{_escape_md(user_name)}**, please send either a **photo** or a **video** — not both at once.\n\n"
        "_Resend with a single attachment. Tap_ **❌ CANCEL** _to exit._",
            parse_mode=ParseMode.MARKDOWN
        )
        await message.answer(
            _build_support_security_notice(
                user_name,
                "Multiple media types submitted in one ticket",
                warning_count=warn_count,
                lock_remaining=lock_remaining,
            ),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # ── NSFW / explicit indicator check for media captions ───────────────────
    if (has_photo or has_video) and issue_text:
        nsfw_hits = _detect_nsfw_caption_terms(issue_text)
        if nsfw_hits:
            warn_count, lock_remaining, _ = _register_support_violation(user_id)
            await message.answer(
                f"🚫 **SENSITIVE MEDIA BLOCKED**\n\n"
                f"**{_escape_md(user_name)}**, your media caption appears to contain adult/explicit terms.\n"
                f"This support channel does not allow nude/sexual content.\n\n"
                "Please resend with a professional issue description only.",
                parse_mode=ParseMode.MARKDOWN
            )
            await message.answer(
                _build_support_security_notice(
                    user_name,
                    "Potential NSFW/adult media context detected",
                    warning_count=warn_count,
                    lock_remaining=lock_remaining,
                ),
                parse_mode=ParseMode.MARKDOWN
            )
            return

    # ── Video-specific restrictions ───────────────────────────────────────────
    if has_video:
        vid = message.video
        MAX_VIDEO_DURATION = 180   # 3 minutes
        MAX_VIDEO_SIZE_MB  = 50
        if vid.duration and vid.duration > MAX_VIDEO_DURATION:
            mins = vid.duration // 60
            secs = vid.duration % 60
            await message.answer(
                f"⚠️  **VIDEO TOO LONG**\n\n"
                f"**{_escape_md(user_name)}**, your video is **{mins}m {secs}s** long.\n\n"
                f"📋  Limit: **3 minutes (180 seconds)**\n\n"
                f"_Please trim your video or describe the issue in text.\n"
                "Tap_ **❌ CANCEL** _to exit._",
                parse_mode=ParseMode.MARKDOWN
            )
            return
        if vid.file_size and vid.file_size > MAX_VIDEO_SIZE_MB * 1024 * 1024:
            size_mb = round(vid.file_size / (1024 * 1024), 1)
            await message.answer(
                f"⚠️  **VIDEO TOO LARGE**\n\n"
                f"**{_escape_md(user_name)}**, your video is **{size_mb} MB**.\n\n"
                f"📋  Limit: **{MAX_VIDEO_SIZE_MB} MB**\n\n"
                f"_Please compress or shorten your video.\n"
                "Tap_ **❌ CANCEL** _to exit._",
                parse_mode=ParseMode.MARKDOWN
            )
            return

    # ── Validate that there is actual content ─────────────────────────────────
    if not issue_text and not has_photo and not has_video:
        await message.answer(
        f"⚠️  **NO CONTENT DETECTED**\n\n"
        f"**{_escape_md(user_name)}**, please send one of the following:\n\n"
        f"   📷  A screenshot with a caption\n"
            f"   🎥  A short video with a caption\n"
            f"   📄  A text description of your issue\n\n"
            "_Try again or tap_ **❌ CANCEL** _to exit._",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # ── Caption required when media is sent ──────────────────────────────────
    if (has_photo or has_video) and len(issue_text) == 0:
        media_label = "photo" if has_photo else "video"
        await message.answer(
        f"⚠️  **CAPTION REQUIRED**\n\n"
        f"**{_escape_md(user_name)}**, please add a description to your {media_label}.\n\n"
        f"📝  **How to add a caption:**\n"
            f"   1.  Long-press the {media_label}\n"
            f"   2.  Tap ✏️ Add a caption\n"
            f"   3.  Describe your issue, then send\n\n"
            "_Try again or tap_ **❌ CANCEL** _to exit._",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Comprehensive validation on text content
    is_valid, error_msg = validate_ticket_content(issue_text, user_name)
    if not is_valid:
        await message.answer(error_msg, parse_mode=ParseMode.MARKDOWN)
        if "INAPPROPRIATE CONTENT DETECTED" in error_msg or "MESSAGE REJECTED" in error_msg:
            warn_count, lock_remaining, _ = _register_support_violation(user_id)
            reason = "Offensive, vulnerable, or spam-like text detected"
            await message.answer(
                _build_support_security_notice(
                    user_name,
                    reason,
                    warning_count=warn_count,
                    lock_remaining=lock_remaining,
                ),
                parse_mode=ParseMode.MARKDOWN
            )
        return

    # Rate limit check — prevent ticket flooding
    rate_ok, rate_msg = check_ticket_rate_limit(user_id, user_name)
    if not rate_ok:
        cooldown_msg = await message.answer(rate_msg, parse_mode=ParseMode.MARKDOWN)
        await _live_refresh_ticket_cooldown(cooldown_msg, user_id, user_name, seconds=20)
        return

    # Duplicate content check — reject same issue_text within 7 days
    if issue_text:
        _dup = col_support_tickets.find_one({
            "user_id": user_id,
            "issue_text": issue_text,
            "created_at": {"$gte": now_local() - timedelta(days=7)}
        })
        if _dup:
            _dup_date = _dup.get("created_at", now_local()).strftime("%B %d, %Y at %I:%M %p")
            await message.answer(
                f"⚠️  **DUPLICATE SUBMISSION DETECTED**\n\n"
                f"**{_escape_md(user_name)}**, we already have a ticket with this exact message submitted on **{_dup_date}**.\n\n"
                f"🔒  _Your ticket is already on record and being reviewed. Please do not re-submit the same issue._\n\n"
                "_Please rephrase your issue if it is different, or tap_ **❌ CANCEL** _to exit._",
                parse_mode=ParseMode.MARKDOWN
            )
            return

    # 🎬 SUBMISSION ANIMATION
    msg = await message.answer("📡 Submitting Ticket...")
    await asyncio.sleep(ANIM_MEDIUM)
    
    # Cyber Bar effect
    steps = ["▱▱▱▱▱", "▰▱▱▱▱", "▰▰▱▱▱", "▰▰▰▱▱", "▰▰▰▰▱", "▰▰▰▰▰"]
    for step in steps:
        await msg.edit_text(f"[{step}] Submitting Ticket...")
        await asyncio.sleep(0.1)
    
    await msg.edit_text("✅ Ticket Submitted Successfully!")
    await asyncio.sleep(ANIM_SLOW)
    await safe_delete_message(msg)
    
    # Get additional user info
    username = f"@{message.from_user.username}" if message.from_user.username else "No Username"
    
    # Get MSA+ ID
    msa_id = get_user_msa_id(user_id)
    display_msa_id = msa_id.replace("+", "") if msa_id else "Not Assigned"
    
    # Get current date/time in 12-hour format
    now = now_local()
    date_str = now.strftime("%B %d, %Y")  # e.g., "February 12, 2026"
    time_str = now.strftime("%I:%M %p")   # e.g., "03:45 PM"
    
    # Determine ticket type
    ticket_type = "Text Only"
    if has_photo and has_video:
        ticket_type = "Text + Photo + Video"
    elif has_photo:
        ticket_type = "Text + Photo 📷"
    elif has_video:
        ticket_type = "Text + Video 🎥"

    # Sanitise user text before embedding in Telegram message:
    # - Escape Markdown v1 special chars so they don't break parse_mode=MARKDOWN
    # - Cap at 3,400 chars to stay well under Telegram's 4,096-char hard limit
    _MAX_CHAN_ISSUE = 3400
    safe_issue = (
        issue_text
        .replace('*', '\\*')
        .replace('_', '\\_')
        .replace('`', '\\`')
        .replace('[', '\\[')
    )
    if len(safe_issue) > _MAX_CHAN_ISSUE:
        safe_issue = str(safe_issue)[:_MAX_CHAN_ISSUE] + "\n_… (message truncated — full text stored in database)_"

    # Create ticket message for admin channel
    ticket_msg = f"""
🎫 **NEW SUPPORT TICKET**
━━━━━━━━━━━━━━━━━━━━━━━━

📅 **Date:** {date_str}
🕐 **Time:** {time_str}
📋 **Type:** {ticket_type}

👤 **USER INFORMATION**
━━━━━━━━━━━━━━━━━━━━━━━━

**Name:** {_escape_md(user_name)}
**Username:** {_escape_md(username)}
**User ID:** `{user_id}`
**MSA+ ID:** `{display_msa_id}`

🔍 **ISSUE DESCRIPTION**
━━━━━━━━━━━━━━━━━━━━━━━━

{safe_issue}

━━━━━━━━━━━━━━━━━━━━━━━━

⚡ **STATUS:** Open
🤖 **Source:** MSA NODE Bot
✅ **Validated:** Passed all filters

💡 **Admin Actions:**
• Reply directly to user: [Contact User](tg://user?id={user_id})
• Mark as resolved: `/resolve {user_id}`
"""
    
    # Send ticket to admin channel (fallback to OWNER_ID when REVIEW_LOG_CHANNEL is 0 in test/dev)
    _ticket_dest = REVIEW_LOG_CHANNEL or OWNER_ID
    try:
        # Send media first if present, then text ticket message
        if has_photo:
            # Get the largest photo
            photo = message.photo[-1]
            await bot.send_photo(
                _ticket_dest,
                photo.file_id,
                caption=(
                    f"📷  **TICKET ATTACHMENT — PHOTO**\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤  {_escape_md(user_name)}  ·  `{user_id}`\n"
                    f"📅  {date_str}  ·  {time_str}\n\n"
                    "_Full ticket details follow below._"
                ),
                parse_mode=ParseMode.MARKDOWN
            )

        if has_video:
            await bot.send_video(
                _ticket_dest,
                message.video.file_id,
                caption=(
                    f"🎥  **TICKET ATTACHMENT — VIDEO**\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤  {_escape_md(user_name)}  ·  `{user_id}`\n"
                    f"📅  {date_str}  ·  {time_str}\n\n"
                    "_Full ticket details follow below._"
                ),
                parse_mode=ParseMode.MARKDOWN
            )
        
        # Send main ticket message and store message_id
        channel_msg = await bot.send_message(
            _ticket_dest,
            ticket_msg,
            parse_mode=ParseMode.MARKDOWN
        )
        channel_message_id = channel_msg.message_id
        logger.info(f"✅ Ticket submitted by user {user_id} to dest {_ticket_dest} (Type: {ticket_type}, Msg ID: {channel_message_id})")
    except Exception as e:
        logger.error(f"❌ Failed to send ticket to admin channel: {e}")
        await message.answer(
            "❌ **SUBMISSION FAILED**\n\n"
            "Could not submit your ticket. Please try again later.",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        await state.clear()
        return
    
    # Count previous tickets for this user
    previous_tickets_count = col_support_tickets.count_documents({"user_id": user_id})
    support_count = previous_tickets_count + 1  # Current ticket number
    
    # Store ticket in database (LOCK SYSTEM)
    ticket_record = {
        "user_id": user_id,
        "user_name": user_name,
        "username": message.from_user.username or "none",
        "msa_id": display_msa_id,
        "issue_text": issue_text,
        "has_photo": has_photo,
        "has_video": has_video,
        "ticket_type": ticket_type,
        "status": "open",  # open, resolved
        "created_at": now,
        "resolved_at": None,
        "channel_message_id": channel_message_id,  # Store for editing later
        "support_count": support_count  # Track ticket number for this user
    }
    try:
        col_support_tickets.insert_one(ticket_record)
        logger.info(f"Ticket record created for user {user_id} in database (Support #{support_count})")
    except DuplicateKeyError:
        # Race-safe handling when another concurrent request already opened one ticket
        logger.warning(f"Duplicate open ticket blocked for user {user_id} (race condition handled)")
        await state.clear()
        await message.answer(
            "⚠️ **REQUEST ALREADY IN QUEUE**\n\n"
            "A support ticket is already open for your account.\n"
            "Please wait for admin response before submitting again.",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Record submission for rate limiting
    record_ticket_submission(user_id)
    
    # Clear state
    await state.clear()
    
    # 🎬 SUCCESS CONFIRMATION ANIMATION
    success_msg = await message.answer("✨")
    await asyncio.sleep(ANIM_FAST)
    await success_msg.edit_text("✨ ✅")
    await asyncio.sleep(ANIM_FAST)
    await success_msg.edit_text("✨ ✅ ✨")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(success_msg)
    
    # Build media attachment line for confirmation
    media_lines = ""
    if has_photo:
        media_lines += "   📷  Attachment:   Photo included\n"
    if has_video:
        media_lines += "   🎥  Attachment:   Video included\n"

    # Premium success confirmation to user
    await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"✅  **TICKET RECEIVED**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**{_escape_md(user_name)}**, your request has been logged and forwarded to our team.\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📋  **TICKET SUMMARY**\n\n"
        f"   📅  Date:       {date_str}\n"
        f"   🕐  Time:       {time_str}\n"
        f"   🏷️  Type:       {ticket_type}\n"
        f"{media_lines}"
        f"   📊  Length:     {len(issue_text):,} / {MAX_TICKET_LENGTH:,} chars\n"
        f"   📌  Priority:   Normal\n"
        f"   🔄  Status:     ⏳ Queued for Review\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔔  **WHAT HAPPENS NEXT**\n\n"
        f"   ①  Your ticket is now in our admin queue\n"
        f"   ②  **Urgent issues:** response within **4 hours**\n"
        f"   ③  **Standard issues:** response within **24 hours**\n"
        f"   ④  Admin will reply to you directly via DM\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔒  One ticket at a time — submit a new one only after this is resolved.\n\n"
        f"💬  Thank you for reaching out, **{_escape_md(user_name)}**.\n"
        f"   _We are committed to resolving your issue promptly._\n\n"
        "`Returning to support menu...`",
        reply_markup=get_support_menu(),
        parse_mode=ParseMode.MARKDOWN
    )

    logger.info(f"User {user_id} ticket confirmed")


@router.message(F.text == "📋 MY TICKET")
@rate_limit(2.0)
@anti_spam("my_ticket")
async def my_ticket_handler(message: types.Message):
    """Show active ticket status (with cancel button) or full ticket history."""
    if await _check_freeze(message): return
    if await check_maintenance_mode(message):
        return

    # Vault check
    if await _require_vault_check(message):
        return

    user_id    = message.from_user.id
    first_name = message.from_user.first_name or "Member"

    msg = await message.answer("📋 Checking your tickets...")
    await asyncio.sleep(ANIM_FAST)

    # ── Active ticket? ──────────────────────────────────────────────
    open_ticket = col_support_tickets.find_one({"user_id": user_id, "status": "open"})

    if open_ticket:
        created_at     = open_ticket.get("created_at", now_local())
        date_str       = safe_format_date(created_at, "%B %d, %Y at %I:%M %p", "Recently")
        ticket_type    = open_ticket.get("ticket_type", "Text Only")
        issue_raw      = (open_ticket.get("issue_text") or "")
        char_count     = open_ticket.get("character_count") or len(issue_raw)
        issue_preview  = _escape_md(issue_raw[:200] + ("…" if len(issue_raw) > 200 else ""))

        await safe_delete_message(msg)
        cancel_kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="❌ CANCEL MY TICKET")],
            [KeyboardButton(text="🔙 BACK TO SUPPORT")]
        ], resize_keyboard=True)
        await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎫  **YOUR ACTIVE TICKET**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📋  **TICKET DETAILS**\n\n"
            f"   🔄  Status:     ⏳ Awaiting Admin Review\n"
            f"   📅  Submitted:  {date_str}\n"
            f"   🏷️  Type:       {ticket_type}\n"
            f"   📊  Length:     {char_count:,} characters\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📝  **YOUR SUBMITTED MESSAGE**\n\n"
            f"_{issue_preview}_\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"⏰  Expected response within **24–48 hours**.\n"
            f"🔒  You may not submit new tickets while this one is open.\n\n"
            "_Tap_ **❌ CANCEL MY TICKET** _to permanently withdraw this request._",
            reply_markup=cancel_kb,
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"User {user_id} viewed active ticket status")
        return

    # ── No open ticket → show submitted ticket history only ──────────────────
    # Strictly: only real submitted tickets (open/resolved/archived)
    # Excludes: security_lock docs, cancelled tickets (already hard-deleted on cancel)
    all_tickets = list(
        col_support_tickets
        .find({
            "user_id": user_id,
            "status": {"$in": ["open", "resolved", "archived"]},
            "type":   {"$ne": "security_lock"},   # exclude support lock records
        })
        .sort("created_at", -1)
        .limit(5)
    )
    total = len(all_tickets)

    if total == 0:
        await safe_delete_message(msg)
        await message.answer(
        f"📋 **NO TICKET HISTORY**\n\n"
        f"{_escape_md(first_name)}, you haven't submitted any support tickets yet.\n\n"
        "Tap **🎫 RAISE A TICKET** whenever you need help!",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    await safe_delete_message(msg)
    await _send_ticket_history_page(message, user_id, all_tickets, 0, first_name)
    logger.info(f"User {user_id} viewed ticket history ({total} submitted tickets)")


def _esc_md(text: str) -> str:
    """Escape markdown special characters to prevent format breaking."""
    if not text:
        return ""
    # Only escaping standard Markdown (not MarkdownV2 which requires all chars)
    escape_chars = ['_', '*', '[', ']', '(', ')', '~', '`', '>', '#', '+', '-', '=', '|', '{', '}', '.', '!']
    for char in escape_chars:
        text = text.replace(char, f"\\{char}")
    return text


def _build_ticket_history_page(tickets: list, page: int, first_name: str) -> str:
    """Build a single page of ticket history (1 ticket per page)."""
    total = len(tickets)
    page  = page % total
    t     = tickets[page]

    created_at  = t.get("created_at", now_local())
    resolved_at = t.get("resolved_at")
    status      = t.get("status", "open")
    ticket_type = t.get("ticket_type", "Text Only")
    char_count  = t.get("character_count", 0)
    support_num = t.get("support_count", page + 1)
    issue_text  = (t.get("issue_text") or "")
    # Safe preview — hard-cap at 300 chars so card never exceeds Telegram's 4096-char limit
    _MAX_PREVIEW = 300
    if len(issue_text) > _MAX_PREVIEW:
        preview = _esc_md(issue_text[:_MAX_PREVIEW]) + "…"
    else:
        preview = _esc_md(issue_text)

    date_str = safe_format_date(created_at, "%B %d, %Y at %I:%M %p", "Recently")
    status_badge = {
        "open":     "⏳ Awaiting Review",
        "resolved": "✅ Resolved",
        "archived": "🗄️ Archived",
    }.get(status, f"❓ {status.capitalize()}")

    resolved_line = ""
    if resolved_at:
        resolved_line = f"**Resolved:** {safe_format_date(resolved_at, '%B %d, %Y at %I:%M %p')}\n"

    return (
        f"📋 **TICKET HISTORY** _· {page + 1} of {total}_\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🎫 **Ticket #{support_num}**\n\n"
        f"**Status:** {status_badge}\n"
        f"**Submitted:** {date_str}\n"
        f"{resolved_line}"
        f"**Type:** {ticket_type}\n"
        f"**Characters:** {char_count}\n\n"
        f"📝 **Your Message:**\n"
        f"_{preview}_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━"
    )


async def _send_ticket_history_page(message_or_cb, user_id: int, tickets: list, page: int, first_name: str):
    """Send (new message) or edit (callback) a ticket history page with PREV/NEXT nav."""
    total = len(tickets)
    page  = page % total
    text  = _build_ticket_history_page(tickets, page, first_name)

    if total > 1:
        prev_pg = (page - 1) % total
        next_pg = (page + 1) % total
        nav_kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="◀️",                callback_data=f"tkt_pg:{user_id}:{prev_pg}"),
            InlineKeyboardButton(text=f"🎫 {page + 1}/{total}", callback_data="tkt_noop"),
            InlineKeyboardButton(text="▶️",                callback_data=f"tkt_pg:{user_id}:{next_pg}"),
        ]])
    else:
        nav_kb = None

    if isinstance(message_or_cb, types.Message):
        await message_or_cb.answer(text, reply_markup=nav_kb, parse_mode=ParseMode.MARKDOWN)
    else:
        # CallbackQuery — edit existing message
        await message_or_cb.message.edit_text(text, reply_markup=nav_kb, parse_mode=ParseMode.MARKDOWN)


@router.callback_query(F.data.startswith("tkt_pg:"))
async def ticket_history_page_callback(callback: types.CallbackQuery):
    """Navigate ticket history pages (PREV / NEXT)."""
    try:
        parts      = (callback.data or "").split(":")
        if len(parts) < 3:
            await callback.answer("Stale ticket button — please re-open My Ticket.", show_alert=False)
            return
        uid        = int(parts[1])
        page       = int(parts[2])
        if callback.from_user.id != uid:
            await callback.answer("🚫 This is not your ticket history.", show_alert=True)
            return
        first_name = callback.from_user.first_name or "Member"

        # Always fetch top 5 most recent real tickets — same filter as MY TICKET view
        all_tickets = list(
            col_support_tickets
            .find({
                "user_id": uid,
                "status": {"$in": ["open", "resolved", "archived"]},
                "type":   {"$ne": "security_lock"},
            })
            .sort("created_at", -1)
            .limit(5)
        )
        if not all_tickets:
            await callback.answer("No tickets found.", show_alert=False)
            return

        await _send_ticket_history_page(callback, uid, all_tickets, page, first_name)
        await callback.answer()
    except Exception as e:
        logger.error(f"ticket_history_page_callback error: {e}")
        await callback.answer("Error loading page.", show_alert=True)


@router.callback_query(F.data == "tkt_noop")
async def ticket_noop_callback(callback: types.CallbackQuery):
    """No-op: page indicator button in ticket history nav bar."""
    await callback.answer()


@router.message(F.text == "❌ CANCEL MY TICKET")
@rate_limit(3.0)
async def cancel_ticket_handler(message: types.Message):
    """Allow a user to permanently delete their open support ticket from DB + review channel."""
    if await _check_freeze(message): return

    # Vault check
    if await _require_vault_check(message):
        return

    uid        = message.from_user.id
    first_name = message.from_user.first_name or "Member"
    ticket     = col_support_tickets.find_one({"user_id": uid, "status": "open"})

    if not ticket:
        await message.answer(
            "ℹ️ **NO OPEN TICKET**\n\nYou don't have an active ticket to cancel.",
            reply_markup=get_support_menu(),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # ── 1. Delete from review channel ──────────────────────────────
    channel_msg_id = ticket.get("channel_message_id")
    if channel_msg_id and REVIEW_LOG_CHANNEL:
        try:
            await bot.delete_message(REVIEW_LOG_CHANNEL, channel_msg_id)
            logger.info(f"Deleted ticket channel msg {channel_msg_id} for user {uid}")
        except Exception as e:
            logger.warning(f"Could not delete channel msg {channel_msg_id}: {e}")

    # ── 2. Permanently delete from database ────────────────────────
    col_support_tickets.delete_one({"_id": ticket["_id"]})
    logger.info(f"User {uid} cancelled + permanently deleted open ticket from DB")

    await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"❌  **TICKET WITHDRAWN**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"**{_escape_md(first_name)}**, your support request has been permanently cancelled.\n\n"
        f"   ✅  Removed from database\n"
        f"   ✅  Removed from admin review queue\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💡  You may raise a new ticket at any time.\n"
        "   _Tap_ **🎫 RAISE A TICKET** _whenever you need help._",
        reply_markup=get_support_menu(),
        parse_mode=ParseMode.MARKDOWN
    )


@router.message(F.text == "🔙 BACK TO SUPPORT")
async def back_to_support_handler(message: types.Message):
    """Return to support menu from ticket view."""
    if await _require_vault_check(message):
        return
    await message.answer("↩️ Support Menu", reply_markup=get_support_menu())


@router.message(Command("resolve"))
@rate_limit(10.0)  # Strict 10 second cooldown for admin command
async def cmd_resolve_ticket(message: types.Message):
    """Resolve a user's ticket (Admin only command - strict rate limit)"""  
    # Only owner/admin can use this
    if message.from_user.id != OWNER_ID:
        return
    
    try:
        # Parse command: /resolve <user_id>
        parts = message.text.split()
        if len(parts) < 2:
            await message.answer(
                "**Usage:** `/resolve <user_id>`\n\nExample: `/resolve 123456789`",
                parse_mode=ParseMode.MARKDOWN
            )
            return
        
        target_user_id = int(parts[1])
        
        # Find and update ticket
        result = col_support_tickets.update_one(
            {"user_id": target_user_id, "status": "open"},
            {"$set": {"status": "resolved", "resolved_at": now_local()}}
        )
        
        if result.modified_count > 0:
            await message.answer(
                f"✅ **Ticket Resolved**\n\n"
                f"**User ID:** `{target_user_id}`\n\n"
                "User can now submit new tickets.",
                parse_mode=ParseMode.MARKDOWN
            )
            logger.info(f"Admin {message.from_user.id} resolved ticket for user {target_user_id}")
            
            # Notify user their ticket is resolved
            try:
                await bot.send_message(
                    target_user_id,
                    "✅ **TICKET RESOLVED**\n\n"
                    "Your support ticket has been reviewed and resolved by admin.\n\n"
                    "You can now submit new tickets if needed.\n\n"
                    "Thank you for your patience!",
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception:
                pass  # User might have blocked bot
        else:
            await message.answer(
                f"❌ **No Open Ticket**\n\n"
                f"User `{target_user_id}` has no open tickets.",
                parse_mode=ParseMode.MARKDOWN
            )
    except ValueError:
        await message.answer(
            "❌ **Invalid User ID**\n\nProvide a valid numeric user ID.",
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception as e:
        await message.answer(f"❌ **Error:** {str(e)}", parse_mode=ParseMode.MARKDOWN)
        logger.error(f"Error resolving ticket: {e}")


@router.message(
    F.text == "🔙 BACK TO MENU",
    ~StateFilter(SearchCodeStates.waiting_for_code, SearchCodeStates.waiting_for_first_code)
)
@rate_limit(1.5)
@anti_spam("back_menu")
async def back_to_menu_handler(message: types.Message, state: FSMContext):
    """Handle Back to Menu button"""
    # Check Maintenance Mode - still allow nav back to menu during maintenance
    # but show maintenance screen (user can't do anything anyway)
    if await check_maintenance_mode(message):
        await state.clear()
        return

    # Clear any state
    await state.clear()
    
    # Check if user is banned
    ban_doc = await check_if_banned(message.from_user.id)
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        await message.answer(
            "🚫 **BANNED USER**\n\nYou are banned from using bot features.",
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 🔒 STRICT VAULT GATE — Non-vault users cannot access the main menu
    if await _require_vault_check(message):
        return
    
    first_name = message.from_user.first_name or "Member"
    
    # 🎬 TRANSITION ANIMATION
    msg = await message.answer("🔄 Returning to main menu...")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    
    await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"  📋  **MSA NODE AGENT V2 — MAIN MENU**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Welcome back, **{_escape_md(first_name)}**! 👋\n\n"
        f"🚀 **All your services are live and ready.**\n\n"
        f"  📊 **DASHBOARD** — Your vault stats & MSA+ ID\n"
        f"  🔍 **SEARCH CODE** — Unlock exclusive content\n"
        f"  📺 **WATCH TUTORIAL** — Your starter guide video\n"
        f"  🛍️ **REWARD STORE** — Spend credits to unlock elite content\n"
        f"  🏆 **LEADERBOARDS** — Track the top elite earners\n"
        f"  📖 **AGENT GUIDE** — Full bot manual\n"
        f"  📜 **RULES** — Community code of conduct\n"
        f"  🤝 **REFERRAL** — Share your link & earn rewards\n"
        f"  📞 **SUPPORT** — Open a ticket anytime\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Your Exclusive Gateway_",
        reply_markup=get_user_menu(message.from_user.id),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {message.from_user.id} returned to main menu")
