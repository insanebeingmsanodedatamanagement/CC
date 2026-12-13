"""Bot 1 module: `bot1.handlers.start`."""
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram.types import ReplyKeyboardRemove
from aiogram import Router
import asyncio
import re
import secrets
from aiogram import types

from bot1.config import ANIM_FAST, ANIM_MEDIUM, ANIM_PAUSE, ANIM_SLOW, CHANNEL_ID, CHANNEL_LINK, INSTAGRAM_LINK, YOUTUBE_LINK, _escape_md, bot, get_bot_fallback_link, logger, make_bot_link, normalize_local_dt, now_local, safe_format_date
from bot1.database import col_ig_content, col_pdfs, col_referrals, col_reviews, col_user_verification, db
from bot1.keyboards import get_banned_user_keyboard, get_main_menu, get_user_menu, get_verification_keyboard
from bot1.services.anti_spam import anti_spam, rate_limit, safe_delete_message
from bot1.services.content_delivery import CONTENT_PACKS, check_and_fire_milestone, ensure_ig_cc_code, parse_start_payload, record_content_access, show_access_denied_animation
from bot1.services.credits import get_economy_settings
from bot1.services.msa_id import allocate_msa_id, get_user_msa_id
from bot1.services.tracking import _award_link_credits_if_new, _is_new_unique_click, _store_initial_source, _sync_pre_vault_user
from bot1.services.verification import _abandonment_nudge_followup, check_channel_membership, check_if_banned, check_maintenance_mode, get_user_verification_status, send_psychological_vault_lock_message, update_verification_status
from bot1.states import SearchCodeStates

router = Router(name="start")

@router.message(CommandStart())
@rate_limit(cooldown=2.0)
@anti_spam("start")
async def cmd_start(message: types.Message, state: FSMContext):

    # ── Reset FSM screen state ONLY — does NOT bypass any business logic ────────
    # state.clear() only wipes "which menu screen is active" (store/guide/support).
    # It does NOT touch: ban checks, vault membership, user DB data, or any payload.
    # All those checks run below, completely unchanged.
    # Without this: user trapped in store → opens IGCC link → bot ignores it (wrong state).
    await state.clear()

    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    user_id = message.from_user.id
    user_name = message.from_user.first_name or "User"
    
    # ==========================================
    # 🚫 BAN CHECK - Highest Priority
    # ==========================================
    try:
        ban_doc = await check_if_banned(user_id)
    except Exception as ban_err:
        logger.warning(f"⚠️ Ban check DB error for user {user_id}: {ban_err} — failing open")
        ban_doc = None  # Fail open: never block legit users due to DB hiccup

    if ban_doc:
        banned_at = ban_doc.get("banned_at", now_local())
        ban_type = ban_doc.get("ban_type", "permanent")
        
        # Build ban message based on type
        if ban_type == "temporary" and ban_doc.get("ban_expires"):
            ban_expires = normalize_local_dt(ban_doc["ban_expires"]) or now_local()
            time_diff = ban_expires - now_local()
            
            # Calculate time remaining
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
            
            # Calculate progress bar
            ban_duration_hours = ban_doc.get("ban_duration_hours", 24)
            total_seconds = ban_duration_hours * 3600
            elapsed_seconds = total_seconds - time_diff.total_seconds()
            progress_percentage = max(0, min(100, (elapsed_seconds / total_seconds) * 100))
            
            # Generate progress bar (20 blocks)
            filled = int((progress_percentage / 100) * 20)
            empty = 20 - filled
            progress_bar = "▰" * filled + "▱" * empty
            
            ban_message = (
                "⏰ **TEMPORARY RESTRICTION**\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Hi {_escape_md(user_name)}, your account access is temporarily limited.\n\n"
                f"🕐 **Ban Start:** {safe_format_date(banned_at, '%b %d at %I:%M %p')}\n"
                f"🕐 **Ban Expires:** {safe_format_date(ban_expires, '%b %d at %I:%M %p')}\n"
                f"⏳ **Time Remaining:** {time_remaining}\n\n"
                f"**Ban Progress**\n"
                f"`[{progress_bar}]` {progress_percentage:.0f}%\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"✅ **Auto-Unban:** Your access will be automatically restored when the timer expires.\n\n"
                f"⚠️ **Support:** You can use **📞 SUPPORT** to contact us.\n\n"
                "📋 **Note:** Review community guidelines to avoid future restrictions."
            )
        else:
            ban_message = (
                "🚫 **ACCOUNT PERMANENTLY BANNED**\n\n"
                f"Hi {_escape_md(user_name)}, your account has been permanently banned.\n\n"
                f"🕐 **Banned:** {safe_format_date(banned_at, '%b %d, %Y at %I:%M:%S %p')}\n\n"
                "⚠️ **All features and buttons are disabled.**\n"
                "This action is permanent."
            )
        
        await message.answer(
            ban_message,
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"🚫 Banned user {user_id} ({ban_type}) attempted to access bot")
        return

    args = message.text.split()
    payload = args[1] if len(args) > 1 else None

    # ── REFERRAL DEEP LINK DETECTION ──────────────────────────────────────────
    # Format: /start ref_<referrer_user_id>  (e.g. /start ref_123456789)
    # Records pending referral immediately. Confirmed only when they join vault.
    referred_by_name = None
    if payload and payload.startswith("ref_"):
        try:
            referrer_id_str = payload[4:]  # Strip "ref_"
            if referrer_id_str.isdigit():
                referrer_id = int(referrer_id_str)
                if referrer_id != user_id:  # Can't refer yourself
                    # Idempotent: referred_id has unique index, duplicate = silent skip
                    existing = col_referrals.find_one({"referred_id": user_id})
                    if not existing:
                        # Check referrer is a real vault member
                        referrer_doc = col_user_verification.find_one(
                            {"user_id": referrer_id, "vault_joined": True}, {"_id": 1, "first_name": 1}
                        )
                        if referrer_doc:
                            referred_by_name = referrer_doc.get("first_name", "An Elite Agent")
                            col_referrals.insert_one({
                                "referrer_id": referrer_id,
                                "referred_id": user_id,
                                "status": "pending",
                                "started_at": now_local(),
                                "confirmed_at": None
                            })
                            logger.info(f"[REFERRAL] Pending: {user_id} referred by {referrer_id}")
                    else:
                        # Already referred previously, but we can still grab name for the welcome
                        referrer_doc = col_user_verification.find_one(
                            {"user_id": existing["referrer_id"]}, {"first_name": 1}
                        )
                        if referrer_doc:
                            referred_by_name = referrer_doc.get("first_name", "An Elite Agent")
        except Exception as _ref_e:
            logger.warning(f"[REFERRAL] ref_ parse error: {_ref_e}")
        # Clear payload to prevent triggering other deep links
        payload = None
    
    # Check for Dynamic Payload (Priority)
    parse_result = parse_start_payload(payload or "")
    
    if parse_result["status"] == "valid":
        _raw_data = parse_result.get("data")
        parsed_data: dict = _raw_data if isinstance(_raw_data, dict) else {}
        input_code = str(parsed_data.get("code", ""))
        source = str(parsed_data.get("source", "")) # 'ig' or 'yt'
        
        # 1. Fetch Content by CODE (not by index)
        # Determine which DB field to check based on source
        if source == "ig":
            pdf_data = col_pdfs.find_one({"ig_start_code": input_code})
        elif source == "yt":
            pdf_data = col_pdfs.find_one({"yt_start_code": input_code})
        else:
            pdf_data = None
        
        if pdf_data:
            # ✅ CODE FOUND - Now VALIDATE ALL REQUIRED FIELDS
            # 🔒 STRICT FIELD VALIDATION
            # Check if PDF has ALL required data before allowing access
            
            missing_fields = []
            
            # Check for Affiliate Link
            if not pdf_data.get('affiliate_link'):
                missing_fields.append("Affiliate Link")
            
            # Check for MSA Code
            if not pdf_data.get('msa_code'):
                missing_fields.append("MSA Code")
            
            # If any field is missing, deny access
            if missing_fields:
                error_msg = (
                    "⚠️ **LINK INVALID**\n\n"
                    f"{_escape_md(user_name)}, this content is no longer available because required information is missing:\n\n"
                )
                for field in missing_fields:
                    error_msg += f"• {field}\n"
                
                error_msg += (
                    "\n━━━━━━━━━━━━━━━━━━━━\n\n"
                    "🛠️ **Status:** This link has been disabled.\n\n"
                    "📞 **Support:** Use the Menu button to access support if you need assistance."
                )
                
                logger.warning(f"🚫 Deep link denied for user {user_id}: Missing fields {missing_fields} for PDF '{pdf_data.get('name')}'")
                
                await message.answer(
                    error_msg,
                    reply_markup=get_main_menu(),
                    parse_mode=ParseMode.MARKDOWN
                )
                return
            
            # ✅ ALL REQUIRED FIELDS PRESENT - Now validate FULL payload structure
            # 🔒 STRICT FULL LINK VALIDATION
            # Reconstruct the expected payload and compare with input
            
            # Sanitize PDF name (same logic as bot3.py)
            pdf_name = pdf_data.get("name", "")
            sanitized_name = re.sub(r'[^a-zA-Z0-9]', '_', pdf_name)
            sanitized_name = re.sub(r'_+', '_', sanitized_name).strip('_')
            
            # Build expected payload
            expected_payload = f"{input_code}_{source}_{sanitized_name}"
            
            # STRICT COMPARISON: Must match EXACTLY
            if payload != expected_payload:
                # 🚫 INVALID LINK (Tampered suffix/structure)
                await show_access_denied_animation(message, user_id, payload or "", expected_payload)
                return
            
            # ✅ FULL VALIDATION PASSED
            # 🔗 DEAD-LINK GUARD — skip delivery if link was auto-disabled by link checker
            if pdf_data.get("link_disabled"):
                disabled_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="📸 Instagram", url=INSTAGRAM_LINK)],
                    [InlineKeyboardButton(text="▶️ YouTube", url=YOUTUBE_LINK)],
                ])
                await message.answer(
                    "⚠️ **Content Temporarily Unavailable**\n\n"
                    "This blueprint is currently being updated. "
                    "It will be back online shortly.\n\n"
                    "Follow us to get notified the moment it's restored:",
                    reply_markup=disabled_kb,
                    parse_mode=ParseMode.MARKDOWN
                )
                logger.warning(f"[LINK-DISABLED] Blocked delivery to {user_id} — pdf '{pdf_data.get('name')}' is disabled")
                return

            # 📊 TRACK CLICK ANALYTICS
            # Vault membership checked FIRST — MSA ID only allocated for confirmed vault members
            username = message.from_user.username or "unknown"
            first_name = message.from_user.first_name or "User"
            is_in_vault = await check_channel_membership(user_id)
            try:
                # ── FIRST-TOUCH SOURCE: MUST run BEFORE sync so the sync reads
                # the correct source (IG/YT) when writing to bot2_user_tracking.
                # Stored permanently on first click — never overwritten.
                if source == "ig":
                    _store_initial_source(user_id, "IG", first_name)
                elif source == "yt":
                    _store_initial_source(user_id, "YT", first_name)

                # ── PRE-VAULT SYNC (idempotent) — reads the source just stored above ──
                # For pre-vault users: syncs vault_joined, allocates MSA ID, writes
                # bot2_user_tracking with the correct first-touch source.
                # For non-vault users: no-op.
                _newly_synced = False
                if is_in_vault:
                    msa_id, _newly_synced = await _sync_pre_vault_user(user_id, username, first_name)

                msa_id = msa_id if is_in_vault else get_user_msa_id(user_id)


                # 📊 EXCLUSIVE VAULT-MEMBER ANALYTICS TRACKING
                # Click counters only run for confirmed vault members (no bloat from non-members)
                if is_in_vault:
                    if source == "ig":
                        # Deduplicated IG start click — only count each user once per PDF
                        if _is_new_unique_click(user_id, pdf_data["_id"], "ig_start"):
                            col_pdfs.update_one(
                                {"_id": pdf_data["_id"]},
                                {
                                    "$inc": {"ig_start_clicks": 1, "clicks": 1},
                                    "$set": {"last_ig_click": now_local(), "last_clicked_at": now_local()}
                                }
                            )
                    elif source == "yt":
                        # Deduplicated YT start click — only count each user once per PDF
                        if _is_new_unique_click(user_id, pdf_data["_id"], "yt_start"):
                            col_pdfs.update_one(
                                {"_id": pdf_data["_id"]},
                                {
                                    "$inc": {"yt_start_clicks": 1, "clicks": 1},
                                    "$set": {"last_yt_click": now_local(), "last_clicked_at": now_local()}
                                }
                            )
                    logger.info(f"📊 Analytics: Vault user {user_id} clicked {source.upper()} link for PDF '{pdf_data.get('name')}'")
            except Exception as analytics_err:
                logger.error(f"⚠️ Analytics tracking failed: {analytics_err}")
            
            # ── VAULT ACCESS CHECK — No grace pass. Vault first, always. ────────────
            if not is_in_vault:
                col_user_verification.update_one(
                    {"user_id": user_id}, {"$set": {"pending_payload": payload}}, upsert=True
                )
                was_ever_verified = get_user_verification_status(user_id).get('ever_verified', False)
                vault_kb = get_verification_keyboard(user_id, {}, show_all=not was_ever_verified)
                if was_ever_verified:
                    vault_msg = (
                        f"\U0001f510 *{_escape_md(user_name)}, the content is right there.*\n\n"
                        f"You left the Vault. The system doesn't deliver to people who walked out.\n\n"
                        "One rejoin. Instant access. The blueprint is waiting."
                    )
                else:
                    vault_msg = (
                        f"\U0001f510 *{_escape_md(user_name)}, this content is Vault-exclusive.*\n\n"
                        f"The blueprint you just clicked is sitting right here.\n"
                        f"The MSA Vault is *free to join* \u2014 and the moment you join, "
                        f"this content is instantly delivered to you.\n\n"
                        f"\U0001f381 *Join free. Get your blueprint. Keep everything.*"
                    )
                _vault_ans = await message.answer(
                    vault_msg, reply_markup=vault_kb, parse_mode=ParseMode.MARKDOWN
                )
                col_user_verification.update_one(
                    {"user_id": user_id},
                    {"$set": {"pending_delete_msg_ids": [_vault_ans.message_id]}},
                    upsert=True
                )
                # Auto Nudge trigger
                asyncio.create_task(_abandonment_nudge_followup(user_id, message.from_user.first_name or "Agent"), name=f"abandonment_nudge_{user_id}")
                return

            # ── Growth hooks: record content access for streak monitor ──────────────
            record_content_access(user_id)
            # ── Fire milestone check in background (never blocks delivery) ──────────
            asyncio.create_task(check_and_fire_milestone(user_id, message.from_user.first_name or ""))

            # =================================================================================
            # 🚀 EXACT SEARCH CODE DELIVERY FORMAT (Dynamic Cross-Platform)
            # =================================================================================
            
            # 1. PREPARE CONTENT
            first_name = message.from_user.first_name
            
            # PDF Title
            pdf_title_template = CONTENT_PACKS["PDF_TITLES"][secrets.randbelow(len(CONTENT_PACKS["PDF_TITLES"]))]
            try:
                pdf_title_text = pdf_title_template.format(name=_escape_md(first_name or ""))
            except Exception:
                pdf_title_text = pdf_title_template
            
            # Affiliate Title
            aff_title_text = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
            
            # Dynamic Cross-Platform Logic for Text AND Final Button
            if source == 'ig':
                # IG -> YT (Use YT_VIDEO_TITLES for text)
                msa_code_template = CONTENT_PACKS["YT_VIDEO_TITLES"][secrets.randbelow(len(CONTENT_PACKS["YT_VIDEO_TITLES"]))]
                
            elif source == 'yt':
                # YT -> IG (Use IG_VIDEO_TITLES for text)
                msa_code_template = CONTENT_PACKS["IG_VIDEO_TITLES"][secrets.randbelow(len(CONTENT_PACKS["IG_VIDEO_TITLES"]))]
                
            else:
                # Fallback (legacy/unknown)
                msa_code_template = CONTENT_PACKS["MSACODE"][secrets.randbelow(len(CONTENT_PACKS["MSACODE"]))]

            # Format the selected MSA Code text
            try:
                msa_code_text = msa_code_template.format(name=_escape_md(first_name or ""))
            except Exception:
                msa_code_text = msa_code_template
                
            # Links
            pdf_link = pdf_data.get("link") or get_bot_fallback_link()
            affiliate_link = pdf_data.get("affiliate_link") or get_bot_fallback_link()

            # 🎬 FAST CONTENT DELIVERY
            msg = await message.answer("🔓 **Preparing your content...**", parse_mode=ParseMode.MARKDOWN)
            await asyncio.sleep(ANIM_MEDIUM)
            await safe_delete_message(msg)

            # ---------------------------------------------------------
            # 1️⃣ MESSAGE 1: PDF DELIVERY
            # ---------------------------------------------------------
            pdf_btn_text = CONTENT_PACKS["PDF_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["PDF_BUTTONS"]))]
            pdf_footer_template = CONTENT_PACKS["PDF_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["PDF_FOOTERS"]))]
            try:
                pdf_footer_text = pdf_footer_template.format(name=_escape_md(first_name or ""))
            except Exception:
                pdf_footer_text = pdf_footer_template
                
            pdf_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=pdf_btn_text, url=pdf_link)]])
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

            # ---------------------------------------------------------
            # 2️⃣ MESSAGE 2: AFFILIATE OPPORTUNITY
            # ---------------------------------------------------------
            if affiliate_link:
                # Select Random Affiliate Footer
                aff_footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
                try:
                    aff_footer_text = aff_footer_template.format(name=first_name)
                except Exception:
                    aff_footer_text = aff_footer_template

                aff_btn_text = CONTENT_PACKS["AFFILIATE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_BUTTONS"]))]
                aff_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=aff_btn_text, url=affiliate_link)]])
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

            # ---------------------------------------------------------
            # 3️⃣ MESSAGE 3: NETWORK / CROSS-PLATFORM
            # ---------------------------------------------------------
            # Select Random Affiliate Footer
            aff_footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
            try:
                base_footer = aff_footer_template.format(name=first_name)
            except Exception:
                base_footer = aff_footer_template
            
            final_footer = base_footer 

            # Final message — random button text from packs, always both IG + YT links
            ig_btn_text = CONTENT_PACKS["IG_CODES_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["IG_CODES_BUTTONS"]))]
            yt_btn_text = CONTENT_PACKS["YT_CODES_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["YT_CODES_BUTTONS"]))]
            network_kb = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text=ig_btn_text, url=INSTAGRAM_LINK),
                    InlineKeyboardButton(text=yt_btn_text, url=YOUTUBE_LINK)
                ]
            ])
            
            await message.answer(
                f"{msa_code_text}\n\n`{final_footer}`",
                reply_markup=network_kb,
                parse_mode=ParseMode.MARKDOWN
            )

            # ── Award link credits (vault members only, 1-per-PDF dedup) ────────
            # ALL PDF paths (IG link, YT link, MSA code, YTCODE) share the same
            # dedup key "pdf_credit" so a user earns credits for a given PDF only
            # ONCE, regardless of which link they used first.
            if is_in_vault:
                await _award_link_credits_if_new(
                    user_id,
                    pdf_data["_id"],
                    "pdf_credit",   # unified key — shared by IG/YT/MSA/YTCODE
                    source.upper(),
                    pdf_data.get("name", input_code),
                    message,
                )

            logger.info(f"User {user_id} triggered dynamic start: Source={source}, Code={input_code}")
            # ── PRE-VAULT FIRST-INTERACTION MENU UNLOCK ──────────────────────
            # User was in vault BEFORE starting bot1. Content just delivered.
            # Send the reply menu now so they don't need a second /start.
            if _newly_synced:
                _sync_msa = get_user_msa_id(user_id) or "Assigned"
                await message.answer(
                    f"✅ **VAULT ACCESS CONFIRMED**\n\n"
                    f"Your account is now fully activated.\n"
                    f"🆔 **MSA+ ID:** `{_sync_msa}`\n\n"
                    "Your full menu is unlocked below ⬇️",
                    reply_markup=get_user_menu(user_id),
                    parse_mode=ParseMode.MARKDOWN
                )
            return
        else:
            # 🚫 PDF NOT FOUND - Invalid Code
            await show_access_denied_animation(message, user_id)
            return

    # 🚫 ERROR HANDLING: BROKEN IG LINK
    elif parse_result["status"] == "broken_ig":
        await show_access_denied_animation(message, user_id)
        return

    # 🚫 ERROR HANDLING: BROKEN YT LINK
    elif parse_result["status"] == "broken_yt":
        await show_access_denied_animation(message, user_id)
        return

    # 🚫 ERROR HANDLING: INVALID / UNKNOWN SOURCE
    elif parse_result["status"] == "invalid" and payload:
        await show_access_denied_animation(message, user_id)
        return

    # 🎥 NEW FLOW: YT CODE PROMPT (Force MSA Code Entry)
    elif parse_result["status"] == "yt_code_prompt":
        # ──────────────────────────────────────────────────────────────────────
        # 🔒 STRICT YTCODE LINK VALIDATION
        # The prefix embedded in the link MUST match the persistent home_yt_code
        # stored in bot3_settings by Bot 3. This is the ONLY valid YTCODE prefix.
        # Any other value (guessed, incremented, tampered) is instantly denied.
        # ──────────────────────────────────────────────────────────────────────
        _embedded_code = str(parse_result.get("data", {}).get("user_code", ""))
        try:
            _home_yt_setting = db["bot3_settings"].find_one({"key": "home_yt_code"})
            _valid_yt_code = str(_home_yt_setting["value"]) if _home_yt_setting else None
        except Exception as _ytval_err:
            logger.warning(f"[YTCODE] home_yt_code DB lookup failed: {_ytval_err}")
            _valid_yt_code = None

        if not _valid_yt_code or _embedded_code != _valid_yt_code:
            logger.warning(
                f"[YTCODE] INVALID CODE: embedded={_embedded_code!r} "
                f"valid={_valid_yt_code!r} — access denied"
            )
            await show_access_denied_animation(message, user_id)
            return

        # ✅ Ownership verified — proceed
        # RECORD FIRST-TOUCH SOURCE — lightweight, no bot2_user_tracking write yet
        _store_initial_source(user_id, "YTCODE", message.from_user.first_name or "")
        # 🔒 VAULT ACCESS CHECK — Block non-members for YTCODE links
        is_in_vault = await check_channel_membership(user_id)
        # ── PRE-VAULT SYNC (idempotent) ──
        _ytcode_newly_synced = False
        if is_in_vault:
            _uname_yt = message.from_user.username or "unknown"
            _fname_yt = message.from_user.first_name or "User"
            _, _ytcode_newly_synced = await _sync_pre_vault_user(user_id, _uname_yt, _fname_yt)
        if not is_in_vault:

            # ── GRACE-PASS CHECK ──────────────────────────────────────────────
            # First-time users get one free pass through to the MSA code prompt.
            # Grace is NOT consumed here — it is consumed only after a valid code
            # is successfully entered (in process_search_code with is_yt_flow).
            user_data = get_user_verification_status(user_id)
            grace_consumed = True
            # Also block users who left the vault (ever_verified but not in vault)
            was_ever_verified = user_data.get('ever_verified', False)
            
            if was_ever_verified or grace_consumed:
                # Returning/lapsed user OR grace already used → hard block
                col_user_verification.update_one({"user_id": user_id}, {"$set": {"pending_payload": payload}}, upsert=True)
                vault_kb = get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified)
                if was_ever_verified:
                    vault_msg = (
                        f"🔐 **{user_name}, you walked out — and the content moved on without you.**\n\n"
                        f"You had full access. You chose to leave.\n"
                        f"Every blueprint and tool that dropped since then? You missed it.\n\n"
                        f"The blueprint you're trying to reach right now is sitting right there.\n"
                        f"One rejoin. Instant access. No waiting.\n\n"
                        f"🛍️ **Rejoin free → unlock everything → get your content now.**\n\n"
                        f"*The system is patient. But the longer you wait, the more you're behind.*"
                    )
                else:
                    vault_msg = (
                        f"🔒 **{user_name}, your free pass was used — and that's a good sign.**\n\n"
                        f"It means you took action. You followed through. That already puts you ahead of most people.\n\n"
                        f"Now there's one more step — the step that separates people who occasionally get value\n"
                        f"from people who build on it consistently:\n\n"
                        f"**Join the MSA Vault. Free. One tap.**\n\n"
                        f"The moment you join, you unlock:\n"
                        f"📂 Every blueprint — auto-delivered, no chasing required.\n"
                        f"🤖 Private AI tools — scripts the public never gets.\n"
                        f"💎 Vault-only strategies — for people who showed up.\n\n"
                        f"*You already proved you're serious. The Vault is for people exactly like you.*"
                    )
                _vault_ans = await message.answer(vault_msg, reply_markup=vault_kb, parse_mode=ParseMode.MARKDOWN)
                _locked_ans = await message.answer("🔒 Menu locked until you join the Vault.", reply_markup=ReplyKeyboardRemove())
                col_user_verification.update_one(
                    {"user_id": user_id},
                    {"$set": {
                        "pending_payload": payload,
                        "pending_delete_msg_ids": [_vault_ans.message_id, _locked_ans.message_id]
                    }},
                    upsert=True
                )
                return
            # ── First-time user: grace available → fall through to MSA code prompt ──
        msg = await message.answer("📡")
        await asyncio.sleep(ANIM_MEDIUM)
        await msg.edit_text("📡 **CONNECTING TO SOURCE...**", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(ANIM_SLOW)
        await msg.edit_text("🔒 **SECURE CONNECTION ESTABLISHED**", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(ANIM_SLOW)
        await safe_delete_message(msg)

        # Prompt for MSA Code
        first_name = message.from_user.first_name
        
        cancel_kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ CANCEL")]],
            resize_keyboard=True,
            one_time_keyboard=False
        )
        
        # ── Choose prompt based on user type ─────────────────────────────────
        # First-time user (not in vault, grace available) → onboarding message, NO cancel button
        # Vault member / returning user → standard MSA code required message WITH cancel button
        if not is_in_vault:
            # 🚀 FIRST-TIME USER — AGENT ACTIVATED onboarding (no cancel button in menu)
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
        else:
            # 🔒 RETURNING / VAULT USER — Standard MSA code prompt with cancel button
            await message.answer(
                f"🔒 **MSA CODE REQUIRED**\n\n"
                f"{_escape_md(first_name)}, the agent is waiting.\n"
                f"Enter correct **MSA CODE** and get your blueprints Instantly!.\n\n"
                f"*Precision is key.*\n\n"
                f"`ENTER MSA CODE BELOW:`\n\n"
                f"⚪️ Press '**CANCEL**' to cancel this search operation.",
                reply_markup=cancel_kb,
                parse_mode=ParseMode.MARKDOWN
            )
        
        # Set state to waiting for code
        await state.set_state(SearchCodeStates.waiting_for_code)
        # Set context flag: User came from YT, so we treat them as a YT source user
        await state.update_data(is_yt_flow=True)
        # ── PRE-VAULT FIRST-INTERACTION MENU UNLOCK ──────────────────────────
        # Send menu immediately — no need to wait for a second /start.
        if _ytcode_newly_synced:
            _yt_msa = get_user_msa_id(user_id) or "Assigned"
            await message.answer(
                f"✅ **VAULT ACCESS CONFIRMED**\n\n"
                f"Your account is fully activated.\n"
                f"🆔 **MSA+ ID:** `{_yt_msa}`\n\n"
                "Your full menu is unlocked below ⬇️",
                reply_markup=get_user_menu(user_id),
                parse_mode=ParseMode.MARKDOWN
            )
        return

    # 🚫 ERROR HANDLING: BROKEN YT CODE PROMPT
    elif parse_result["status"] == "broken_yt_prompt":
        # Log the specific broken payload
        logger.warning(f"BROKEN YT PROMPT from {user_id}: {payload}")

        # 🎬 ANIMATION: ERROR DETECTION
        msg = await message.answer("⚠️")
        await msg.edit_text("🔍 **Checking your link...**", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(ANIM_MEDIUM)
        await msg.edit_text("⚠️ **Link not recognized**", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(ANIM_MEDIUM)
        await safe_delete_message(msg)

        # Select Random Affiliate Footer
        aff_footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
        try:
            error_footer = aff_footer_template.format(name=message.from_user.first_name)
        except Exception:
            error_footer = aff_footer_template

        error_msg = (
            f"⚠️ **ACCESS DENIED: LINK FRACTURED**\n\n"
            f"The Neural Link you attempted to access is **INVALID**.\n"
            f"The agent cannot verify the requested Asset.\n\n"
            f"**DIAGNOSTIC:**\n"
            f"• Check the characters in your link.\n"
            f"• Ensure no digits are missing.\n"
            f"• Verify the source of your intelligence.\n\n"
            f"**PROTOCOL:**\n"
            f"Re-examine your data. Correct the vector. Execute again.\n\n"
            f"💬 Still stuck? Ask in vault channel\n\n"
            f"`{error_footer}`"
        )

        # Select Random Affiliate Button
        aff_btn_text = CONTENT_PACKS["AFFILIATE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_BUTTONS"]))]
        aff_link = get_bot_fallback_link()

        error_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📸 GET CORRECT LINK", url=INSTAGRAM_LINK)]
        ])
        
        await message.answer(error_msg, reply_markup=error_kb, parse_mode=ParseMode.MARKDOWN)
        return
    
    # 📸 NEW FLOW: IGCC DEEP LINK (Instant Content + Upsell)
    elif parse_result["status"] == "igcc_deep_link":
        _raw_igcc_data = parse_result.get("data")
        parsed_data: dict = _raw_igcc_data if isinstance(_raw_igcc_data, dict) else {}
        cc_code = str(parsed_data.get("cc_code", ""))
        _ = str(parsed_data.get("user_id_ref", ""))
        
        # Fetch Content
        ig_content = col_ig_content.find_one({"cc_code": cc_code})
        
        if ig_content:
            # ✅ ENSURE CODE EXISTS - Auto-generate if missing
            content_doc: dict = await ensure_ig_cc_code(ig_content)
            
            # 🔒 STRICT FULL LINK VALIDATION
            # Reconstruct expected payload and compare
            db_start_code = content_doc.get("start_code", "")
            expected_payload = f"{db_start_code}_igcc_{cc_code}"
            
            # STRICT COMPARISON: Must match EXACTLY
            if not db_start_code or payload != expected_payload:
                # 🚫 INVALID LINK (Tampered or Mismatch)
                await show_access_denied_animation(message, user_id, payload or "", expected_payload)
                return
            
            # ✅ VALIDATION PASSED - Continue with content delivery
            # 📊 TRACK CLICK ANALYTICS
            # Vault membership checked FIRST — MSA ID only allocated for confirmed vault members
            user_name = message.from_user.first_name or "User"
            username = message.from_user.username or "unknown"
            first_name = message.from_user.first_name or "User"
            is_in_vault = await check_channel_membership(user_id)
            try:
                # ── FIRST-TOUCH SOURCE: MUST run BEFORE sync so the sync reads
                # the correct source (IGCC) when writing to bot2_user_tracking.
                _store_initial_source(user_id, "IGCC", first_name)

                # ── PRE-VAULT SYNC (idempotent) — reads the source just stored above ──
                _igcc_newly_synced = False
                if is_in_vault:
                    msa_id, _igcc_newly_synced = await _sync_pre_vault_user(user_id, username, first_name)

                msa_id = msa_id if is_in_vault else get_user_msa_id(user_id)

                # Deduplicated IG CC click — only count each user once per IG content
                # Deduplicated IG CC click - only count each user once per IG content
                _is_first_igcc_click = _is_new_unique_click(user_id, content_doc["_id"], "ig_cc")
                if _is_first_igcc_click:
                    col_ig_content.update_one(
                        {"_id": content_doc["_id"]},
                        {
                            "$inc": {"ig_cc_clicks": 1},
                            "$set": {"last_ig_cc_click": now_local()}
                        }
                    )
                    


                logger.info(f"Analytics: User {user_id} clicked IGCC link for {content_doc.get('name')}")
            except Exception as analytics_err:
                logger.error(f"⚠️ Analytics tracking failed: {analytics_err}")


            
            # ==========================================
            # 🔒 VAULT ACCESS CHECK — Block non-members (already resolved above)
            # ==========================================
            if not is_in_vault:
                # Check if user has grace-pass available
                user_data = get_user_verification_status(user_id)
                grace_allowed = False
                grace_consumed = True
                has_grace = grace_allowed and not grace_consumed
                
                if not has_grace:
                    # No grace available — block with vault lock message
                    col_user_verification.update_one({"user_id": user_id}, {"$set": {"pending_payload": payload}}, upsert=True)
                    was_ever_verified = user_data.get('ever_verified', False)
                    vault_kb = get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified)
                    if was_ever_verified:
                        vault_msg = (
                            f"🔐 **{_escape_md(user_name)}, THE VAULT IS CLOSED TO YOU**\n\n"
                            f"You clicked the link. The content is right there.\n"
                            f"But the system doesn't deliver to those who walked out.\n\n"
                            f"**You left the Vault.**\n"
                            f"That means you left your privileges at the door.\n\n"
                            f"🛍️ **One action separates you from everything:**\n"
                            f"Rejoin the Vault → Unlock full delivery. Instantly.\n\n"
                            f"*The content waits. The clock doesn't.*"
                        )
                    else:
                        vault_msg = (
                            f"🛑 **Wait. Don't close this, {_escape_md(user_name)}.**\n\n"
                            f"You are looking for a strategy, but you're missing the bigger picture.\n\n"
                            f"The people who actually win don't just look for quick tips. They plug into a proven system.\n\n"
                            f"That is what the Vault is—our private space with the exact tools and steps you need to see real results.\n\n"
                            f"Your access is waiting inside.\n\n"
                            "👇 **Stop guessing. Join for free and unlock everything right now.**"
                        )
                    _vault_ans = await message.answer(
                        vault_msg,
                        reply_markup=vault_kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    _locked_ans = await message.answer(
                        "🔒 Menu locked until you rejoin the Vault.",
                        reply_markup=ReplyKeyboardRemove()
                    )
                    col_user_verification.update_one(
                        {"user_id": user_id},
                        {"$set": {"pending_delete_msg_ids": [_vault_ans.message_id, _locked_ans.message_id]}},
                        upsert=True
                    )
                    return
                
                # User has grace — consume it now atomically before delivering content
                try:
                    _tg_igcc = message.from_user
                    col_user_verification.update_one(
                        {
                            "user_id": user_id,
                            "grace_allowed": True,
                            "grace_consumed": False
                        },
                        {
                            "$set": {
                                "grace_consumed": True,
                                "grace_consumed_at": now_local(),
                                "grace_consumed_via": "IGCC",
                                # Store specific IGCC code for vault join reward
                                "grace_item_code": cc_code,  # cc_code is always defined in this igcc_deep_link branch
                                "last_seen": now_local(),
                            },
                            "$setOnInsert": {
                                # Only written if this creates a brand-new document (user never did /start)
                                "user_id": user_id,
                                "first_name": _tg_igcc.first_name if _tg_igcc else None,
                                "last_name": _tg_igcc.last_name if _tg_igcc else None,
                                "username": _tg_igcc.username if _tg_igcc else None,
                                "is_premium": bool(getattr(_tg_igcc, "is_premium", False)) if _tg_igcc else False,
                                "language_code": getattr(_tg_igcc, "language_code", None) if _tg_igcc else False,
                                "first_start": now_local(),
                                "vault_joined": False,
                                "verified": False,
                                "ever_verified": False,
                                "grace_allowed": True,
                                "onboarding_started_at": now_local(),
                                "onboarding_step": 0,
                            }
                        },
                        upsert=True
                    )

                    logger.info(f"✅ Grace-pass consumed for user {user_id} via IGCC")
                except Exception as grace_err:
                    logger.error(f"⚠️ Failed to consume grace for user {user_id}: {grace_err}")
                # Continue to deliver content (grace consumed successfully)

            # 🎬 ANIMATION: ACCESSING CONTENT
            msg = await message.answer("◻️")
            await asyncio.sleep(ANIM_FAST)
            await msg.edit_text("◻️ ◻️")
            await asyncio.sleep(ANIM_FAST)
            await msg.edit_text("◻️ ◻️ ◻️")
            await asyncio.sleep(ANIM_FAST)
            await msg.edit_text("📸 **CONNECTING TO SOURCE...**", parse_mode=ParseMode.MARKDOWN)
            await asyncio.sleep(ANIM_PAUSE)
            await msg.edit_text("🔓 **ACCESSING CONTENT...**", parse_mode=ParseMode.MARKDOWN)
            await asyncio.sleep(ANIM_PAUSE)
            await safe_delete_message(msg)

            # ---------------------------------------------------------
            # 1️⃣ MESSAGE 1: CONTENT DELIVERY
            # Safe delivery: handles long text (>4096 chars) and Markdown parse errors
            # ---------------------------------------------------------
            _MAX_TG = 4096
            _raw_content = ig_content.get("name", "")
            # Split into chunks so we never exceed Telegram's limit
            _chunks = [_raw_content[i:i+_MAX_TG] for i in range(0, max(len(_raw_content), 1), _MAX_TG)]
            for _chunk in _chunks:
                try:
                    await message.answer(_chunk, parse_mode="Markdown")
                except Exception:
                    # Markdown parse failed (e.g. # headers, unmatched * etc) — send as plain text
                    try:
                        await message.answer(_chunk)
                    except Exception as _e:
                        logger.error(f"IGCC content delivery failed for {cc_code}: {_e}")

            # ⏳ DOT ANIMATION 1
            wait_msg = await message.answer("▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await wait_msg.edit_text("▪️▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await wait_msg.edit_text("▪️▪️▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await safe_delete_message(wait_msg)

            # ---------------------------------------------------------
            # 2️⃣ MESSAGE 2: AFFILIATE UPSELL (Only if affiliate link exists)
            # ---------------------------------------------------------
            aff_link = ig_content.get("affiliate_link", "")
            has_affiliate = bool(aff_link and len(aff_link) >= 5)
            
            if has_affiliate:
                title_text = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
                footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
                try:
                    footer_text = footer_template.format(name=user_name)
                except Exception:
                    footer_text = footer_template
                    
                aff_msg = f"{title_text}\n\n`{footer_text}`"
                
                aff_btn_text = CONTENT_PACKS["AFFILIATE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_BUTTONS"]))]
                kb_aff = [[InlineKeyboardButton(text=aff_btn_text, url=aff_link)]]
                
                await message.answer(aff_msg, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_aff), parse_mode="Markdown")
                
                # ⏳ DOT ANIMATION 2
                wait_msg = await message.answer("▪️")
                await asyncio.sleep(ANIM_MEDIUM)
                await wait_msg.edit_text("▪️▪️")
                await asyncio.sleep(ANIM_MEDIUM)
                await wait_msg.edit_text("▪️▪️▪️")
                await asyncio.sleep(ANIM_MEDIUM)
                await safe_delete_message(wait_msg)

            # ---------------------------------------------------------
            # 3️⃣ MESSAGE 3: NETWORK CONNECTION (IG + YT)
            # ---------------------------------------------------------
            # Static Psychological "System" Message
            network_msg = (
                f"📡 **SYSTEM STATUS: ASSET SECURED**\n\n"
                f"{user_name}, the tool is in your hands.\n"
                f"But a tool without a master is just metal.\n\n"
                f"You are here to build an **EMPIRE**, not a hobby.\n"
                f"We provide the blueprints. You provide the labor.\n\n"
                f"📺 **YouTube**: THE BLUEPRINT (Strategy & Execution).\n"
                f"📸 **Instagram**: THE NETWORK (Connections & Alpha).\n\n"
                f"The game is rigged. We are teaching you how to play.\n"
                f"**🚀 GET IN THE GAME NOW, {user_name}. Before it's too late.**"
            )
            
            # Select Random Affiliate Footer
            aff_footer_template = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
            try:
                network_footer = aff_footer_template.format(name=user_name)
            except Exception:
                network_footer = aff_footer_template
            
            final_network_msg = f"{network_msg}\n\n`{network_footer}`"
            
            # Always just 2 buttons — no affiliate button in this message
            kb_network = [
                [
                    InlineKeyboardButton(text="📸 EXPLORE MORE IG", url=INSTAGRAM_LINK),
                    InlineKeyboardButton(text="▶️ EXPLORE MORE YT", url=YOUTUBE_LINK)
                ]
            ]
            
            await message.answer(final_network_msg, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_network), parse_mode="Markdown")

            # ── SYNCHRONOUS CREDIT AWARD (Delivered perfectly last) ──
            if is_in_vault:
                await _award_link_credits_if_new(
                    user_id,
                    content_doc["_id"],
                    "ig_cc_credit",
                    "IGCC",
                    content_doc.get("cc_code", content_doc.get("name", "IGCC")),
                    message,
                )

            logger.info(f"User {user_id} triggered IGCC deep link for {cc_code}")
            # ── PRE-VAULT FIRST-INTERACTION MENU UNLOCK ──────────────────────
            if _igcc_newly_synced:
                _igcc_msa = get_user_msa_id(user_id) or "Assigned"
                await message.answer(
                    f"✅ **VAULT ACCESS CONFIRMED**\n\n"
                    f"Your account is now fully activated.\n"
                    f"🆔 **MSA+ ID:** `{_igcc_msa}`\n\n"
                    "Your full menu is unlocked below ⬇️",
                    reply_markup=get_user_menu(user_id),
                    parse_mode=ParseMode.MARKDOWN
                )
            return
        else:
            # 🚫 IG Content not found
            await show_access_denied_animation(message, user_id)
            return

    # Fallback to Standard Flow (Welcome / Verification)
    
    # Always show animation first for everyone
    # Step 1: Initial box
    msg = await message.answer("◻️")
    await asyncio.sleep(ANIM_MEDIUM)
    
    # Step 2: Loading boxes
    await msg.edit_text("◻️ ◻️")
    await msg.edit_text("⚡ **Opening your menu...**", parse_mode=ParseMode.MARKDOWN)
    await asyncio.sleep(ANIM_FAST)
    
    # Now check verification status
    try:
        user_data = get_user_verification_status(user_id)
    except Exception as _vd_err:
        logger.warning(f"⚠️ get_user_verification_status DB error for {user_id}: {_vd_err} — using empty dict")
        user_data = {}
    
    # ALWAYS check if user is in vault channel (real-time check)
    try:
        is_in_vault = await check_channel_membership(user_id)
    except Exception as _vault_err:
        logger.warning(f"⚠️ check_channel_membership error for {user_id}: {_vault_err} — falling back")
        # Fallback: use last known saved status if available, else treat as unknown
        is_in_vault = user_data.get("vault_joined", False)

    # ── PRE-VAULT SYNC (idempotent) — runs only once, skips if already synced ──
    # Handles the special case: user was already in vault BEFORE ever starting bot1.
    # For these users: sets vault_joined=True, allocates MSA ID, writes bot2_user_tracking.
    # For normal users (not in vault): falls back to a plain status update.
    _start_newly_synced = False
    if is_in_vault:
        _u = message.from_user
        _, _start_newly_synced = await _sync_pre_vault_user(
            user_id, _u.username or "unknown", _u.first_name or "User"
        )
    else:
        update_verification_status(user_id, vault_joined=False)

    # Check if user was EVER verified before (old user detection)
    was_ever_verified = user_data.get('ever_verified', False)
    
    # Verification = Only vault membership (no YT/IG tracking)
    all_verified = is_in_vault
    
    # If not verified (not in vault) AND this is a NEW user (never verified before)
    if not all_verified and not was_ever_verified:
        grace_consumed = True
        
        if not grace_consumed:
            # ── FIRST-TIME USER: Grace available ─────────────────────────────
            # Do NOT block them. Let them fall through so they reach the MSA code
            # prompt or tutorial below. The grace will be consumed after valid delivery.
            logger.info(f"First-time non-vault user {user_id} — allowing through to MSA code prompt")
            # Fall through to the verified interface below (skip the vault block)
        else:
            # ── RETURNING NON-VAULT USER: Grace consumed, no vault ───────────
            # Block them with vault join screen
            join_text = f"""
✨ **{_escape_md(user_name)}, The System Awaits.**

You've triggered the **MSA NODE Agent V2**. 
Your requested files, premium blueprints, and AI tools are secured and ready for extraction.

━━━━━━━━━━━━━━━━━━━━

🔒 **STATUS: ACCESS RESTRICTED**
_You must be an exclusive member to bypass the firewall._

**🔑 UNLOCK FULL ACCESS INSTANTLY:**
Tap **💎 JOIN VAULT AND UNLOCK LINK** below. 
It's 100% free, instant, and permanent.

🚀 *Join the Vault, return here, and your agent will automatically deliver your items.*
"""
            verification_msg = await msg.edit_text(
                join_text,
                reply_markup=get_verification_keyboard(user_id, user_data),
                parse_mode=ParseMode.MARKDOWN
            )
            # Hide menu keyboard for non-vault users
            await message.answer(
                "🔒 No access to menu and features",
                reply_markup=ReplyKeyboardRemove()
            )
            # Store verification message ID for later deletion
            update_verification_status(user_id, verification_msg_id=verification_msg.message_id)
            return
    
    # If not verified but WAS verified before (old user who left), just tell them to rejoin
    if not all_verified and was_ever_verified:
        # No tracking needed here — bot2_user_tracking is only written on vault join
        await msg.edit_text(
            f"👋 *{_escape_md(user_name)},*\n\n"
            f"I remember you. You were here before.\n\n"
            f"Your *MSA+ ID* is still yours.\n"
            f"Your *referral link* never changed.\n"
            f"Every reward you earned is still counted.\n\n"
            f"The only thing standing between you and full access is *one tap*.\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            "*Rejoin the Vault below — everything picks up exactly where you left it.*",
            reply_markup=get_verification_keyboard(user_id, user_data, show_all=False),
            parse_mode=ParseMode.MARKDOWN
        )
        await message.answer(
            "🔒 Tap the button above to restore your access instantly.",
            reply_markup=ReplyKeyboardRemove()
        )
        return
    
    # ── FIRST-TIME NON-VAULT USER BRANCH ────────────────────────────────────
    # Users who fell through the grace check above (not in vault, grace not consumed,
    # never verified before) should see a welcome + MSA code prompt, NOT the premium
    # verified dashboard. This keeps the experience clean and honest.
    # ⚠️ CRITICAL FIX: vault-first users (joined vault BEFORE ever opening bot) must
    # NOT enter the code-entry state — they are full members and should go straight
    # to the verified welcome interface. Only set code-entry state if NOT in vault.
    if not is_in_vault and not was_ever_verified:
        await safe_delete_message(msg)
        first_name_ft = message.from_user.first_name or "Agent"

        # ── STRICT CONVERSION FUNNEL ──
        # Step 1: Show referral link (social proof anchor)
        # Step 2: Hard-gate with Vault join CTA (FOMO + live member count)
        # No free grace, no discovery detour — every new user must join the Vault.
        my_link = make_bot_link(f"ref_{user_id}")

        # Fetch live vault member count for FOMO
        try:
            _vault_live = await bot.get_chat_member_count(CHANNEL_ID)
        except Exception:
            _vault_live = col_user_verification.count_documents({"vault_joined": True})
        _vault_display = f"{_vault_live:,}"

        # — MESSAGE 1: My Referral Link (personal anchor + instant value)
        if my_link:
            link_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔗 Copy My Referral Link", url=my_link)],
            ])
            await message.answer(
                f"🔗 *{_escape_md(first_name_ft)}, here is your personal MSA NODE link:*\n\n"
                f"`{my_link}`\n\n"
                f"📌 _Share this link — every person who joins through it earns you exclusive rewards._\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                reply_markup=link_kb,
                parse_mode=ParseMode.MARKDOWN
            )
            await asyncio.sleep(1.2)

        # — MESSAGE 2: Hard Vault CTA — personal, FOMO-heavy, social proof
        # Rating logic: only display 5-star count (>4 stars) for strong social proof
        try:
            _real_count = col_reviews.count_documents({})
            if _real_count == 0:
                _rating_line = "\n⭐⭐⭐⭐⭐ *16 members rated this 4.8/5.0*\n"
            else:
                _pipeline = [{"$group": {"_id": None, "total_stars": {"$sum": "$stars"}}}]
                _res = list(col_reviews.aggregate(_pipeline))
                _real_stars_sum = _res[0]["total_stars"] if _res else 0
                
                _base_count = 16
                _base_stars_sum = 16 * 4.8
                
                _total_count = _base_count + _real_count
                _total_stars_sum = _base_stars_sum + _real_stars_sum
                
                _avg = _total_stars_sum / _total_count
                if _avg > 4.9: _avg = 4.9
                elif _avg < 4.7: _avg = 4.7
                
                _rating_line = f"\n⭐⭐⭐⭐⭐ *{_total_count} members rated this {_avg:.1f}/5.0*\n"
        except Exception:
            _rating_line = "\n⭐⭐⭐⭐⭐ *16 members rated this 4.8/5.0*\n"

        settings = get_economy_settings()
        ref_pts = settings["referral_pts"]
        bonus_pts = settings["referred_bonus"]

        if referred_by_name:
            vault_cta_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"🔓 JOIN MSA VAULT — FREE ({_vault_display} inside)", url=CHANNEL_LINK or get_bot_fallback_link())],
                [InlineKeyboardButton(text="📸 Follow on Instagram", url=INSTAGRAM_LINK)],
            ])
            msg_text = (
                f"🤝 *{_escape_md(first_name_ft)}, you've been invited by {_escape_md(referred_by_name)}.*\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Because you used an invite link, a starter bonus of 🛍️ *+{bonus_pts} MSA Credits* is waiting for you.\n\n"
                f"Right now, *{_vault_display} members* are inside the MSA NODE Vault — getting:\n\n"
                f"📂 Premium blueprints delivered on demand\n"
                f"🤖 Private AI automation scripts\n"
                f"🛒 Vault Store unlocks via MSA Credits\n"
                f"🤝 +{ref_pts} Credits for every person you bring in\n"
                f"{_rating_line}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"💡 *It's 100% free.*\n\n"
                f"*Tap the button below to join the Vault, secure your +{bonus_pts} Credits, and unlock your full agent menu.*"
            )
        else:
            vault_cta_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"🔓 JOIN MSA VAULT — FREE ({_vault_display} inside)", url=CHANNEL_LINK or get_bot_fallback_link())],
                [InlineKeyboardButton(text="▶️ YouTube", url=YOUTUBE_LINK)],
            ])
            msg_text = (
                f"🔒 *{_escape_md(first_name_ft)}, your full access is one tap away.*\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Right now, *{_vault_display} members* are inside the MSA NODE Vault — getting:\n\n"
                f"📂 Premium blueprints delivered on demand\n"
                f"🤖 Private AI automation scripts\n"
                f"💎 Vault-exclusive drops every week\n"
                f"🔎 MSA Code unlocks — instant content access\n"
                f"🤝 Referral rewards for every person you bring in\n"
                f"{_rating_line}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"💡 *It's 100% free. No signup form. No credit card. Ever.*\n\n"
                f"*The {_vault_display} people already inside made one decision: they tapped the button.*\n\n"
                "*Your turn.*"
            )

        await message.answer(
            msg_text,
            reply_markup=vault_cta_kb,
            parse_mode=ParseMode.MARKDOWN
        )
        # Lock menu until they join
        await message.answer(
            "🔒 Join the Vault above to unlock your full agent menu.",
            reply_markup=ReplyKeyboardRemove()
        )
        logger.info(f"[STRICT] First-time non-vault user {user_id} — shown My-Link + Vault hard gate")
        # Auto Nudge trigger
        asyncio.create_task(_abandonment_nudge_followup(user_id, message.from_user.first_name or "Agent"), name=f"abandonment_nudge_{user_id}")
        return

    # User is verified - show welcome interface
    # Mark as verified if not already
    if not user_data.get('verified'):
        update_verification_status(user_id, verified=True)

    # Fetch MSA ID to display (allocate if somehow missing)
    user_msa_id = get_user_msa_id(user_id)
    _uname_track = message.from_user.username or "unknown"
    if not user_msa_id:
        user_msa_id = allocate_msa_id(user_id, _uname_track, user_name)
    # bot2_user_tracking is only written at vault join — no call needed here

    # Final: Personalised, psychological welcome for returning verified member
    welcome_text = (
        f"🟢 *{_escape_md(user_name)}, you're online.*\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 *MSA+ ID:* `{user_msa_id}`\n"
        f"✅ *Vault Member* · 🔓 *Full Access*\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"*Everything is live for you right now:*\n\n"
        f"📊 *DASHBOARD* — your stats, ID & live announcements\n"
        f"🔍 *SEARCH CODE* — type any MSA code, get the content\n"
        f"📺 *WATCH TUTORIAL* — your exclusive MSA NODE starter video\n"
        f"🛍️ *REWARD STORE* — spend credits to unlock elite content\n"
        f"🏆 *LEADERBOARDS* — track the top elite earners\n"
        f"📖 *AGENT GUIDE* — the full manual, all in one place\n"
        f"🤝 *REFERRAL* — share your link and earn rewards\n"
        f"⭐ *RATE AGENT* — tell us how we're doing\n"
        f"📜 *RULES* — how we keep this community clean\n"
        f"📞 *SUPPORT* — any issue, anytime\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "_What do you want to do first?_ 👇"
    )
    
    await safe_delete_message(msg)
    await message.answer(
        welcome_text,
        reply_markup=get_user_menu(user_id),
        parse_mode=ParseMode.MARKDOWN
    )
    
    # NOTE: Pending deep-link payloads are delivered by handle_vault_join when the user joins the
    # vault channel. We do NOT re-deliver here to avoid duplicates.
    # ── 🎬 STARTER TUTORIAL — Only on plain empty /start (no referral payload) ──
    # Looks up the universal tutorial link stored via bot3 TUTORIAL manager.
    # Delivered as a premium framed message with an inline watch button.
    # If no link stored yet → professional "coming soon" message instead.
    if not payload:
        try:
            pk_tut = db["bot3_tutorials"].find_one({"type": "PK"})
            await asyncio.sleep(ANIM_FAST)
            if pk_tut and pk_tut.get("link"):
                pk_link = pk_tut["link"]
                kb_pk = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="▶️ WATCH MSA NODE AGENT V2 TUTORIAL", url=pk_link)]
                ])
                await message.answer(
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "🎬 **YOUR EXCLUSIVE TUTORIAL IS HERE**\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "🛍️ **You're now inside the vault.** This is where it starts.\n\n"
                    "Most people get access and don't know where to begin.\n"
                    "This tutorial removes that confusion — entirely.\n\n"
                    "In one watch, you'll know:\n"
                    "  ✅ Exactly how MSA NODE works\n"
                    "  ✅ How to unlock content with your codes\n"
                    "  ✅ How to get the most from your elite membership\n\n"
                    "⚡ **Don't skip this. It changes everything.**\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "_Your guide is one tap away ⬇️_",
                    reply_markup=kb_pk,
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                await message.answer(
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "🎬 **MSA NODE AGENT V2 TUTORIAL IS COMING**\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "🛠️ **We're putting the final touches on it.**\n\n"
                    "Your exclusive video guide is being prepared — built specifically "
                    "to walk you through every part of MSA NODE AGENT V2 from day one.\n\n"
                    "While you wait, everything is already unlocked for you:\n"
                    "  📊 Check your **Dashboard** for your MSA+ ID\n"
                    "  🔍 Use **Search Code** to unlock content\n"
                    "  🛍️ Open **Reward Store** to spend your credits\n"
                    "  🏆 Check **Leaderboards** to track top earners\n"
                    "  📖 Open **Agent Guide** for the full manual\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "🔔 _Agent tutorial drops very soon. Stay ready._ 🚀",
                    parse_mode=ParseMode.MARKDOWN
                )
        except Exception as _pk_err:
            logger.warning(f"PK tutorial delivery failed for {user_id}: {_pk_err}")

    # Check for deep link payload (Legacy check or fallback)
    if payload == "80919449_YTCODE":
        # Track user source for bot2 broadcasts
        try:
            # Get or allocate MSA+ ID for user
            username = message.from_user.username or "unknown"
            first_name = message.from_user.first_name or "User"
            msa_id = get_user_msa_id(user_id)
            if not msa_id:
                msa_id = allocate_msa_id(user_id, username, first_name)
            
            # Record first-touch source in col_user_verification only
            _store_initial_source(user_id, "YTCODE", first_name)
        except Exception as track_err:
            logger.error(f"⚠️ Bot2 user tracking failed: {track_err}")
        
        # Auto-trigger Search Code prompt
        await asyncio.sleep(ANIM_SLOW)
        await message.answer(
            "🔑 **ENTER MSA CODE**\n\nTo access the Blueprint, please type the unique **MSA CODE** from the video below.\n\n`Example: MSA001`",
            parse_mode=ParseMode.MARKDOWN
        )
        await state.set_state(SearchCodeStates.waiting_for_code)
        logger.info(f"User {user_id} triggered via YTCODE deep link")

    logger.info(f"User {user_id} started with premium interface")
    
    # Auto-deliver vault unlock message for unknown plain /start only if grace already consumed
    # (First-time users: skip vault prompt so they can use the MSA code prompt freely)
    if not payload:
        _is_in_vault = await check_channel_membership(user_id)
        if not _is_in_vault:
            _udata_plain = get_user_verification_status(user_id)
            _grace_consumed_plain = _udata_plain.get('grace_consumed', False)
            if _grace_consumed_plain:
                # Returning non-vault user → show vault lock
                await send_psychological_vault_lock_message(user_id)
