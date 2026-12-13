"""Bot 1 module: `bot1.handlers.search`."""
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
from aiogram import Router
from aiogram.filters import StateFilter
import asyncio
import secrets
from aiogram import types

from bot1.config import ANIM_DELAY, ANIM_FAST, ANIM_MEDIUM, ANIM_SLOW, INSTAGRAM_LINK, YOUTUBE_LINK, _escape_md, get_bot_fallback_link, logger, now_local
from bot1.database import col_pdfs, col_suspended_features, col_user_verification
from bot1.handlers.menu import _handle_main_tutorial_request
from bot1.keyboards import get_banned_user_keyboard, get_user_menu, get_verification_keyboard
from bot1.services.anti_spam import _check_freeze, anti_spam, rate_limit, safe_delete_message
from bot1.services.content_delivery import CONTENT_PACKS
from bot1.services.tracking import _award_link_credits_if_new, _is_new_unique_click, _store_initial_source
from bot1.services.verification import _require_vault, check_channel_membership, check_if_banned, check_maintenance_mode, get_user_verification_status, send_psychological_vault_lock_message, update_verification_status
from bot1.states import SearchCodeStates

router = Router(name="search")

@router.message(
    F.text == "❌ CANCEL",
    ~StateFilter(SearchCodeStates.waiting_for_code, SearchCodeStates.waiting_for_first_code)
)
@rate_limit(1.0)  # 1 second cooldown for cancel
async def cancel_search_handler(message: types.Message, state: FSMContext):
    """Handle cancel button in search flow"""
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    user_id = message.from_user.id

    # 🔒 STRICT VAULT GATE — Only vault members can cancel and access main menu
    is_in_vault = await check_channel_membership(user_id)
    if not is_in_vault:
        # Non-vault user typed ❌ CANCEL manually — block it silently or remind them
        await state.clear()
        user_data = get_user_verification_status(user_id)
        was_ever_verified = user_data.get('ever_verified', False)
        user_name = message.from_user.first_name or "User"
        await message.answer(
        f"🔐 **VAULT ACCESS REQUIRED**\n\n"
        f"Hey {_escape_md(user_name)}, this feature is exclusive to Vault Members.\n\n"
        f"📌 **Click the join button below** to unlock full access.\n\n"
            "_Once joined, all features will be available immediately._",
            reply_markup=get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Fast cancel feedback
    msg = await message.answer("↩️ Returning to main menu...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    
    await state.clear()
    await message.answer(
        "❌ **SEARCH CANCELLED**\n\n`Operation aborted. Returning to main menu...`",
        reply_markup=get_user_menu(user_id),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {user_id} cancelled search")


@router.message(F.text == "🔍 SEARCH CODE")
@rate_limit(2.0)  # 2 second cooldown for search
@anti_spam("search")
async def search(message: types.Message, state: FSMContext):
    """Handle Search button"""
    if not await _require_vault(message): return  # 🔒 Vault guard
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Ban check
    ban_doc = await check_if_banned(message.from_user.id)
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        await message.answer(
            "🚫 **ACCESS DENIED**\n\nYou are banned.",
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Check suspended features
    suspend_doc = col_suspended_features.find_one({"user_id": message.from_user.id})
    if suspend_doc and "SEARCH_CODE" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nSearch Code access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Check vault access
    is_in_vault = await check_channel_membership(message.from_user.id)
    if not is_in_vault:
        user_data = get_user_verification_status(message.from_user.id)
        was_ever_verified = user_data.get('ever_verified', False)
        user_name = message.from_user.first_name or "User"
        
        if was_ever_verified:
            await message.answer(
                f"🛑 **Wait. Don't close this, {_escape_md(user_name)}.**\n\n"
                f"You are looking for a strategy, but you're missing the bigger picture.\n\n"
                f"The people who actually win don't just look for quick tips. They plug into a proven system.\n\n"
                f"That is what the Vault is—our private space with the exact tools and steps you need to see real results.\n\n"
                f"Your access is waiting inside.\n\n"
                "👇 **Stop guessing. Join for free and unlock everything right now.**",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, the **Search Code** feature is exclusive to Vault Members.\n\n"
                f"📌 **Click the join button below** to unlock full access.\n\n"
                "_Once joined, all features will be available immediately._",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        return
    
    # 🎬 FAST SEARCH LOADING
    msg = await message.answer("🔍 Opening code search...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)
    first_name = message.from_user.first_name
    
    # Add cancel button
    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True,
        one_time_keyboard=False
    )
    
    await message.answer(
        f"🔒 **AUTHENTICATION REQUIRED**\n\n{_escape_md(first_name)}, the agent is waiting.\nEnter your **MSA CODE** to decrypt the asset.\n\n*Precision is key.*\n\n`ENTER MSA CODE BELOW:`\n\n⚪️ _Reply 'CANCEL' to cancel this operation._",
        reply_markup=cancel_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    await state.set_state(SearchCodeStates.waiting_for_code)
    logger.info(f"User {message.from_user.id} initiated Search Code")


@router.message(SearchCodeStates.waiting_for_code, ~F.text.startswith("/"))
@rate_limit(1.5)
@anti_spam("process_search")
async def process_search_code(message: types.Message, state: FSMContext):
    """Process the MSA code input"""

    
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        await state.clear()
        return

    # Ban check
    ban_doc = await check_if_banned(message.from_user.id)
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        await state.clear()
        await message.answer(
            "🚫 **ACCESS DENIED**\n\nYou are banned.",
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    incoming_text = (message.text or "").strip()
    if not incoming_text:
        await message.answer(
            "⚠️ **INVALID INPUT**\n\nSend a valid MSA CODE or tap **❌ CANCEL**.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Allow clean escape from code-entry state when user taps menu/navigation buttons.
    if incoming_text == "📺 WATCH TUTORIAL":
        await state.clear()
        await _handle_main_tutorial_request(message, state)
        return

    if incoming_text in {"❌ CANCEL", "CANCEL", "🏠 MAIN MENU", "🔙 BACK TO MENU"}:
        _cancel_uid = message.from_user.id
        _cancel_in_vault = await check_channel_membership(_cancel_uid)
        # 🔒 STRICT SECURITY: Only vault members can cancel — non-vault users must enter code
        if not _cancel_in_vault:
            first_name = message.from_user.first_name or "User"
            await message.answer(
                f"⚡ **AGENT ACTIVATED, {_escape_md(first_name)}**\n\n"
                f"You've just unlocked access to the **MSA NODE** system.\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🔑 **ENTER YOUR MSA CODE**\n\n"
                f"Every piece of premium content — blueprints, AI tools, guides — is unlocked with a unique **MSA Code**.\n\n"
                f"📸 Find your code on **Instagram** or **YouTube**.\n"
                f"Then type it below to unlock your first blueprint instantly.\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "`TYPE YOUR MSA CODE BELOW:`",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode=ParseMode.MARKDOWN
            )
            return  # State preserved — user must enter a valid code
        # ✅ Vault member — allow cancel and return to menu
        await state.clear()
        await message.answer(
            "❌ **SEARCH CANCELLED**\n\n`Operation aborted. Returning to main menu...`",
            reply_markup=get_user_menu(_cancel_uid),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    code = incoming_text
    
    # 🎬 FAST CODE LOOKUP
    msg = await message.answer("🔍 Checking your code...")
    await asyncio.sleep(ANIM_FAST)
    
    # 🔍 DATABASE QUERY (Case-insensitive, ReDoS-safe)
    # Sanitize user input: strip invisible unicode + escape regex metacharacters
    import re as _re
    _safe_code = _re.escape(code.encode('ascii', 'ignore').decode('ascii').strip())
    pdf_doc = col_pdfs.find_one({"msa_code": {"$regex": f"^{_safe_code}$", "$options": "i"}})
    
    # Check if code exists
    if not pdf_doc:
        # ❌ INVALID CODE HANDLER
        await msg.edit_text("🚫 ACCESS DENIED")
        await asyncio.sleep(ANIM_SLOW)   
        await safe_delete_message(msg)
        
        # Get state data to check context
        state_data = await state.get_data()
        is_yt_flow = state_data.get("is_yt_flow", False)
        
        # Personalize error message
        first_name = message.from_user.first_name
        is_vault_member = await check_channel_membership(message.from_user.id)
        
        # Invalid code — YT for codes, IG for more content
        error_msg = (
            f"⚠️ **INCORRECT MSA CODE**\n\n"
            f"{first_name}, that code doesn't exist in the system.\n"
            f"**Please enter the correct code and try again.**\n\n"
            f"▶️ **MSA Codes are found in YouTube videos only.**\n"
            f"Watch the video, find the code, and enter it here.\n\n"
            "📸 **On Instagram?** Explore more exclusive blueprints and premium content — no codes needed."
        )
        if is_vault_member:
            error_msg += "\n\n⚪️ _Press 'CANCEL' to abort._"
        retry_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="▶️ GET CODE FROM YOUTUBE", url=YOUTUBE_LINK)],
            [InlineKeyboardButton(text="📸 MORE BLUEPRINTS ON INSTAGRAM", url=INSTAGRAM_LINK)]
        ])
        await message.answer(error_msg, reply_markup=retry_kb, parse_mode=ParseMode.MARKDOWN)
        # Keep state active — user can retry or cancel
        return

    # ✅ VALID CODE HANDLER
    await msg.edit_text("🔓 Unlocking your content...")
    await asyncio.sleep(ANIM_SLOW)
    
    # 🎁 CONSUME GRACE-PASS if available (user is not in vault but has one free pass)
    user_id = message.from_user.id
    _ = get_user_verification_status(user_id)
    grace_allowed = False
    grace_consumed = True
    is_in_vault = await check_channel_membership(user_id)
    
    if not is_in_vault and grace_allowed and not grace_consumed:
        # User has grace and hasn't used it yet - consume it now atomically
        try:
            col_user_verification.update_one(
                {
                    "user_id": user_id,
                    "grace_allowed": True,
                    "grace_consumed": False  # Ensure not already consumed (atomic check)
                },
                {
                    "$set": {
                        "grace_consumed": True,
                        "grace_consumed_at": now_local(),
                        "grace_consumed_via": "UNKNOWN_SEARCH"
                    }
                }
            )

            logger.info(f"✅ Grace-pass consumed for user {user_id} via SEARCH CODE")
        except Exception as grace_err:
            logger.error(f"⚠️ Failed to consume grace for user {user_id}: {grace_err}")
    
    # 📊 TRACK CLICK ANALYTICS for YT Code clicks
    first_name = message.from_user.first_name or "Agent"
    try:
        yt_uid = message.from_user.id
        # Deduplicated YT code click — only count each user once per PDF
        if _is_new_unique_click(yt_uid, pdf_doc["_id"], "yt_code"):
            col_pdfs.update_one(
                {"_id": pdf_doc["_id"]},
                {
                    "$inc": {"yt_code_clicks": 1, "clicks": 1},
                    "$set": {"last_yt_code_click": now_local(), "last_clicked_at": now_local()}
                }
            )
        # Record first-touch source — bot2_user_tracking written only on vault join
        _store_initial_source(yt_uid, "YTCODE", first_name)
        logger.info(f"📊 Analytics: User {yt_uid} entered YT code for PDF '{pdf_doc.get('name')}'")
    except Exception as analytics_err:
        logger.error(f"⚠️ Analytics tracking failed: {analytics_err}")
    
    # Personalize the success message
    await msg.edit_text(f"✅ **IDENTITY CONFIRMED: {_escape_md(first_name)}**\n\n`Secure Delivery In Progress...`", parse_mode=ParseMode.MARKDOWN)
    await asyncio.sleep(ANIM_DELAY) # Slightly longer to let them see their name
    
    # Delete loading message to clean up
    await safe_delete_message(msg)

    # Get state data to check context
    state_data = await state.get_data()
    is_yt_flow = state_data.get("is_yt_flow", False)

    # DYNAMIC CONTENT SELECTION BASED ON CONTEXT
    if is_yt_flow:
        # User came from YT -> Treat as YT Source -> Show IG Titles/Buttons (Cross-pollinate)
        # 1. PDF Title: Standard
        pdf_title_template = CONTENT_PACKS["PDF_TITLES"][secrets.randbelow(len(CONTENT_PACKS["PDF_TITLES"]))]
        
        # 2. Affiliate Title: Standard
        aff_title_text = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
        
        # 3. Network Message: FORCE IG CONTENT
        # Use IG Video Titles (since they are watching on YT, we sell them on IG)
        msa_code_template = CONTENT_PACKS["IG_VIDEO_TITLES"][secrets.randbelow(len(CONTENT_PACKS["IG_VIDEO_TITLES"]))]
        
        # Use IG Buttons (Force them to IG)
        # We need a list of just IG buttons to pick from
        network_btn_text = CONTENT_PACKS["IG_CODES_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["IG_CODES_BUTTONS"]))]
        network_url = INSTAGRAM_LINK
        
    else:
        # Standard Manual Entry -> Randomize or Standard Logic
        # For now, keep existing random logic or define a "Neutral" flow?
        # Let's keep existing random mix for manual entry
        pdf_title_template = CONTENT_PACKS["PDF_TITLES"][secrets.randbelow(len(CONTENT_PACKS["PDF_TITLES"]))]
        aff_title_text = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
        msa_code_template = CONTENT_PACKS["MSACODE"][secrets.randbelow(len(CONTENT_PACKS["MSACODE"]))]
        network_btn_text = None # Will use dual buttons below

    # Format Titles
    try:
        pdf_title_text = pdf_title_template.format(name=_escape_md(first_name or ""))
    except Exception:
        pdf_title_text = str(pdf_title_template)
        
    try:
        msa_code_text = msa_code_template.format(name=_escape_md(first_name or ""))
    except Exception:
        msa_code_text = str(msa_code_template)
    
    # Retrieve Links from DB
    pdf_link = pdf_doc.get("link") or get_bot_fallback_link()
    affiliate_link = pdf_doc.get("affiliate_link") or get_bot_fallback_link()

    # 1️⃣ SEND PDF MESSAGE (Standard)
    # ... (same as before) ...
    pdf_btn_text = CONTENT_PACKS["PDF_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["PDF_BUTTONS"]))]
    pdf_footer_template = CONTENT_PACKS["PDF_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["PDF_FOOTERS"]))]
    try:
        pdf_footer_text = pdf_footer_template.format(name=first_name)
    except Exception:
        pdf_footer_text = pdf_footer_template
        
    pdf_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=pdf_btn_text, url=pdf_link)]])
    await message.answer(
        f"{pdf_title_text}\n\n`{pdf_footer_text}`",
        reply_markup=pdf_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    
    # ⏳ SEQUENCE DOT ANIMATION 1
    wait_msg = await message.answer("▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(wait_msg)

    # 2️⃣ SEND AFFILIATE MESSAGE with Footer
    # Select random footer
    aff_footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
    try:
        aff_footer_text = aff_footer_template.format(name=first_name)
    except Exception:
        aff_footer_text = aff_footer_template
    
    aff_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💰 ACCESS OPPORTUNITY", url=affiliate_link)]])
    await message.answer(
        f"{aff_title_text}\n\n━━━━━━━━━━━━━━━━\n`{aff_footer_text}`",
        reply_markup=aff_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    
    # ⏳ SEQUENCE DOT ANIMATION 2
    wait_msg = await message.answer("▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(wait_msg)

    # 3️⃣ SEND NETWORK MESSAGE (Context-Aware)
    
    if is_yt_flow:
        # YT Flow: Show single button to IG with footer
        network_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=network_btn_text, url=network_url)]
        ])
        # Add random IG Video Footer
        ig_footer_template = CONTENT_PACKS["IG_VIDEO_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["IG_VIDEO_FOOTERS"]))]
        try:
            ig_footer_text = ig_footer_template.format(name=first_name)
        except Exception:
            ig_footer_text = ig_footer_template
        msa_code_text += f"\n\n━━━━━━━━━━━━━━━━\n`{ig_footer_text}`"
    else:
        # Standard Flow: Dual Buttons (YT + IG)
        yt_btn_text_std, ig_btn_text_std = CONTENT_PACKS["MSACODE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["MSACODE_BUTTONS"]))]
        footer_template_std = CONTENT_PACKS["MSACODE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["MSACODE_FOOTERS"]))]
        try:
             footer_text_std = footer_template_std.format(name=first_name)
        except Exception:
             footer_text_std = footer_template_std

        network_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=yt_btn_text_std, url=YOUTUBE_LINK)],
            [InlineKeyboardButton(text=ig_btn_text_std, url=INSTAGRAM_LINK)]
        ])
        # Append footer for standard flow if needed
        msa_code_text += f"\n\n━━━━━━━━━━━━━━━━\n`{footer_text_std}`"
    
    await message.answer(
        f"{msa_code_text}",
        reply_markup=network_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    
    # Log success
    logger.info(f"User {message.from_user.id} accessed content for code {code} (Index: {pdf_doc.get('index')}) | Context: {'YT Flow' if is_yt_flow else 'Manual'}")

    # ── Award MSA Credits for YTCODE/MSA-code (vault members only, 1-per-PDF dedup) ──
    # Uses "pdf_credit" — same unified key as IG/YT links for this PDF.
    # If the user already claimed credits via IG or YT link, no double reward here.
    if is_in_vault:
        await _award_link_credits_if_new(
            user_id,
            pdf_doc["_id"],
            "pdf_credit",   # unified key — shared by IG/YT/MSA/YTCODE
            "YTCODE" if is_yt_flow else "MSA",
            pdf_doc.get("name", code),
            message,
        )

    
    # DO NOT clear state - keep loop active
    # Re-prompt for another MSA CODE
    await asyncio.sleep(ANIM_DELAY)  # Brief pause after content delivery

    await message.answer(
        f"🔒 **AUTHENTICATION REQUIRED**\n\n{_escape_md(first_name)}, the agent is waiting.\nEnter your **MSA CODE** to decrypt the asset.\n\n*Precision is key.*\n\n`ENTER MSA CODE BELOW:`\n\n⚪️ _Reply 'CANCEL' to cancel this operation._",
        parse_mode=ParseMode.MARKDOWN
    )


@router.message(SearchCodeStates.waiting_for_first_code, ~F.text.startswith("/"))
@rate_limit(1.5)
@anti_spam("process_first_search")
async def process_first_unknown_start_code(message: types.Message, state: FSMContext):
    """Process the MSA code input for first-time unknown start"""
    user_id = message.from_user.id
    incoming_text = (message.text or "").strip()

    # 🔒 STRICT SECURITY: Cancel only works for vault members — non-vault must enter code
    if incoming_text in {"❌ CANCEL", "CANCEL", "🏠 MAIN MENU", "🔙 BACK TO MENU"}:
        _f_cancel_uid = message.from_user.id
        _f_cancel_in_vault = await check_channel_membership(_f_cancel_uid)
        if not _f_cancel_in_vault:
            # Non-vault first-time user — block cancel, keep state active
            first_name = message.from_user.first_name or "User"
            await message.answer(
                f"⚡ **AGENT ACTIVATED, {_escape_md(first_name)}**\n\n"
                f"You've just unlocked access to the **MSA NODE** system.\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🔑 **ENTER YOUR MSA CODE**\n\n"
                f"Every piece of premium content — blueprints, AI tools, guides — is unlocked with a unique **MSA Code**.\n\n"
                f"📸 Find your code on **Instagram** or **YouTube**.\n"
                f"Then type it below to unlock your first blueprint instantly.\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "`TYPE YOUR MSA CODE BELOW:`",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode=ParseMode.MARKDOWN
            )
            return  # State preserved — must enter valid code
        # Vault member — allow cancel
        await state.clear()
        await message.answer(
            "❌ **SEARCH CANCELLED**\n\n`Operation aborted. Returning to main menu...`",
            reply_markup=get_user_menu(_f_cancel_uid),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if not incoming_text:
        await message.answer("⚠️ Please type a valid MSA CODE.")
        return

    code = incoming_text

    # 🎬 FAST CODE LOOKUP
    msg = await message.answer("🔍 Checking your code...")
    await asyncio.sleep(ANIM_FAST)

    # 🔍 DATABASE QUERY (Case-insensitive, ReDoS-safe)
    import re as _re
    _safe_code = _re.escape(code.encode('ascii', 'ignore').decode('ascii').strip())
    pdf_doc = col_pdfs.find_one({"msa_code": {"$regex": f"^{_safe_code}$", "$options": "i"}})

    if not pdf_doc:
        await msg.edit_text("🚫 ACCESS DENIED")
        await asyncio.sleep(ANIM_SLOW)
        await safe_delete_message(msg)

        first_name = message.from_user.first_name
        is_vault_member = await check_channel_membership(message.from_user.id)
        
        # Invalid code — YT for codes, IG for more content
        error_msg = (
            f"⚠️ **INCORRECT MSA CODE**\n\n"
            f"{first_name}, that code doesn't exist in the system.\n"
            f"**Please enter the correct code and try again.**\n\n"
            f"▶️ **MSA Codes are found in YouTube videos only.**\n"
            f"Watch the video, find the code, and enter it here.\n\n"
            "📸 **On Instagram?** Explore more exclusive blueprints and premium content — no codes needed."
        )
        if is_vault_member:
            error_msg += "\n\n⚪️ _Press 'CANCEL' to abort._"
        retry_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="▶️ GET CODE FROM YOUTUBE", url=YOUTUBE_LINK)],
            [InlineKeyboardButton(text="📸 MORE BLUEPRINTS ON INSTAGRAM", url=INSTAGRAM_LINK)]
        ])
        await message.answer(error_msg, reply_markup=retry_kb, parse_mode=ParseMode.MARKDOWN)
        return

    # ✅ VALID CODE — Identity confirmation
    await msg.edit_text("🔓 Unlocking your content...")
    await asyncio.sleep(ANIM_SLOW)

    first_name = message.from_user.first_name
    await msg.edit_text(
        f"✅ **IDENTITY CONFIRMED: {_escape_md(first_name)}**\n\n`Secure Delivery In Progress...`",
        parse_mode=ParseMode.MARKDOWN
    )
    await asyncio.sleep(ANIM_DELAY)
    await safe_delete_message(msg)

    # 1️⃣ PDF DELIVERY
    pdf_link = pdf_doc.get("link") or get_bot_fallback_link()
    pdf_btn_text = CONTENT_PACKS["PDF_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["PDF_BUTTONS"]))]
    pdf_title_template = CONTENT_PACKS["PDF_TITLES"][secrets.randbelow(len(CONTENT_PACKS["PDF_TITLES"]))]
    pdf_footer_template = CONTENT_PACKS["PDF_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["PDF_FOOTERS"]))]
    try:
        pdf_title_text = pdf_title_template.format(name=_escape_md(first_name or ""))
    except Exception:
        pdf_title_text = str(pdf_title_template)
    try:
        pdf_footer_text = pdf_footer_template.format(name=first_name)
    except Exception:
        pdf_footer_text = str(pdf_footer_template)

    pdf_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=pdf_btn_text, url=pdf_link)]
    ])
    await message.answer(
        f"{pdf_title_text}\n\n`{pdf_footer_text}`",
        reply_markup=pdf_kb,
        parse_mode=ParseMode.MARKDOWN
    )

    # ⏳ DOT ANIMATION 1
    wait_msg = await message.answer("▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(wait_msg)

    # 2️⃣ AFFILIATE DELIVERY
    affiliate_link = pdf_doc.get("affiliate_link") or get_bot_fallback_link()
    aff_title_text = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
    aff_footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
    try:
        aff_footer_text = aff_footer_template.format(name=first_name)
    except Exception:
        aff_footer_text = str(aff_footer_template)

    aff_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 ACCESS OPPORTUNITY", url=affiliate_link)]
    ])
    await message.answer(
        f"{aff_title_text}\n\n━━━━━━━━━━━━━━━━\n`{aff_footer_text}`",
        reply_markup=aff_kb,
        parse_mode=ParseMode.MARKDOWN
    )

    # ⏳ DOT ANIMATION 2
    wait_msg = await message.answer("▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await wait_msg.edit_text("▪️▪️▪️")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(wait_msg)

    # 3️⃣ NETWORK / MSA CODE MESSAGE (dual YT + IG buttons)
    msa_code_template = CONTENT_PACKS["MSACODE"][secrets.randbelow(len(CONTENT_PACKS["MSACODE"]))]
    try:
        msa_code_text = msa_code_template.format(name=_escape_md(first_name or ""))
    except Exception:
        msa_code_text = str(msa_code_template)

    yt_btn_text_std, ig_btn_text_std = CONTENT_PACKS["MSACODE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["MSACODE_BUTTONS"]))]
    footer_template_std = CONTENT_PACKS["MSACODE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["MSACODE_FOOTERS"]))]
    try:
        footer_text_std = footer_template_std.format(name=first_name)
    except Exception:
        footer_text_std = str(footer_template_std)

    network_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=yt_btn_text_std, url=YOUTUBE_LINK)],
        [InlineKeyboardButton(text=ig_btn_text_std, url=INSTAGRAM_LINK)]
    ])
    await message.answer(
        f"{msa_code_text}\n\n━━━━━━━━━━━━━━━━\n`{footer_text_std}`",
        reply_markup=network_kb,
        parse_mode=ParseMode.MARKDOWN
    )

    logger.info(f"First-time user {user_id} got full content delivery for code '{code}'")

    await asyncio.sleep(ANIM_DELAY)

    # 4. Consume grace atomically
    await state.clear()
    try:
        col_user_verification.update_one(
            {
                "user_id": user_id,
                "grace_allowed": True,
                "grace_consumed": False,
            },
            {
                "$set": {
                    "grace_consumed": True,
                    "grace_consumed_at": now_local(),
                    "grace_consumed_via": "UNKNOWN_SEARCH",
                }
            }
        )
        logger.info(f"✅ Grace-pass consumed for user {user_id} via UNKNOWN_SEARCH")
    except Exception as _g_err:
        logger.error(f"⚠️ Grace consume failed for {user_id}: {_g_err}")

    # 5. Vault unlock message
    await send_psychological_vault_lock_message(user_id)
    update_verification_status(user_id, verification_msg_id=None)
