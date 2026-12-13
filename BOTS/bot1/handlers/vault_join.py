"""Bot 1 module: `bot1.handlers.vault_join`."""
from aiogram.types import ChatMemberUpdated
from aiogram.fsm.context import FSMContext
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardRemove
from aiogram import Router
from aiogram.fsm.storage.base import StorageKey
import asyncio
import os
import traceback

from bot1.config import EFFECT_CONFETTI, IS_TEST_ENV, OWNER_ID, _escape_md, bot, dp, logger, now_local, safe_send_with_effect, user_last_command
import bot1.config as _b1_cfg
from bot1.database import col_bot1_settings, col_user_verification
from bot1.handlers.start import cmd_start
from bot1.keyboards import get_user_menu, get_verification_keyboard
from bot1.services.anti_spam import clear_user_processing
from bot1.services.content_delivery import _get_rating_social_proof, deliver_vault_join_reward
from bot1.services.msa_id import allocate_msa_id
from bot1.services.referrals import _clawback_referral_credits, confirm_referral
from bot1.services.tracking import track_user_source
from bot1.services.verification import get_user_verification_status, update_verification_status

router = Router(name="vault_join")

@router.chat_member()
async def handle_vault_join(event: ChatMemberUpdated):
    """Detect when user joins vault and auto-send welcome message with source-specific rewards"""
    # Check if this is a test bot instance explicitly muted via IS_TEST_BOT
    if os.getenv("IS_TEST_BOT", "False").lower() == "true":
        return

    # Check if this is the vault channel
    if event.chat.id != _b1_cfg.CHANNEL_ID:
        return

    # Always inspect the member whose status changed (not event.from_user, which may be an admin)
    member_user = event.new_chat_member.user
    if not member_user or member_user.is_bot:
        return

    # Check if user joined (status changed from not member to member)
    old_status = event.old_chat_member.status
    new_status = event.new_chat_member.status

    # Detect join: was not in channel, now in channel
    if old_status in ["left", "kicked", "restricted"] and new_status in ["member", "administrator", "creator"]:
        user_id = member_user.id
        user_name = member_user.first_name or "User"
        
        # 🔑 KEY REQUIREMENT: DO NOT ADD OR TRACK USERS WHO NEVER INTERACTED WITH BOT 1
        existing_bot1_user = col_user_verification.find_one({"user_id": user_id})
        if not existing_bot1_user:
            logger.info(f"Ignored vault join for {user_id} - never interacted with Bot 1")
            return
        

        # ==========================================
        # 🛑 MAINTENANCE MODE CHECK (Chat Member)
        # ==========================================
        try:
            settings = col_bot1_settings.find_one({"setting": "maintenance_mode"})
            if settings and settings.get("value", False) and user_id != OWNER_ID:
                # Maintenance is ON — update DB status but skip welcome messages
                update_verification_status(user_id, vault_joined=True, verified=True, ever_verified=True, rejoin_msg_id=None)
                username = member_user.username or "unknown"
                _msa_mm = allocate_msa_id(user_id, username, user_name)
                # Read first-touch source and write to bot2_user_tracking at this vault join
                _v_stored_source = col_user_verification.find_one({"user_id": user_id}, {"initial_source": 1}) or {}
                _v_source = _v_stored_source.get("initial_source", "UNKNOWN")
                track_user_source(user_id, _v_source, username, user_name, _msa_mm, getattr(member_user, "language_code", "unknown"))
                try:
                    await bot.send_message(
                        user_id,
                        f"👤 **Dear {_escape_md(user_name)},**\n\n"
                        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        "🔧 **MSA NODE AGENT V2 — SYSTEM UPGRADE**\n"
                        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        "You've successfully joined the vault! 🎉\n\n"
                        "However, the Agent is currently undergoing a **premium infrastructure upgrade**. "
                        "Your membership is saved — just come back once we're online.\n\n"
                        "⏳ **Status:** Coming back online very soon.\n\n"
                        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        "Thank you for your patience.\n\n"
                        "_— MSA Node Systems_",
                        parse_mode="Markdown"
                    )
                except Exception as e:
                    logger.error(f"Failed to send maintenance message to vault joiner {user_id}: {e}")
                logger.info(f"🛑 Maintenance: Vault join by {user_id} — saved but no welcome sent.")
                return
        except Exception as e:
            logger.error(f"Error checking maintenance mode in vault join handler: {e}")
        
        # Get user data to check for message IDs and source
        user_data = get_user_verification_status(user_id)
        verification_msg_id = user_data.get('verification_msg_id')
        rejoin_msg_id = user_data.get('rejoin_msg_id')
        pending_payload = user_data.get('pending_payload')  # ← KEY: Get any pending payload they clicked
        
        # Update verification status and mark as EVER verified (for old user detection)
        was_ever_verified = existing_bot1_user.get('ever_verified', False)
        update_verification_status(user_id, vault_joined=True, verified=True, ever_verified=True, rejoin_msg_id=None)
        # Clear any inactive-tracking fields from when they left — they're back now
        col_user_verification.update_one(
            {"user_id": user_id},
            {"$unset": {"vault_left_at": "", "reminder1_sent": "", "reminder2_sent": ""}}
        )
        
        # Allocate MSA+ ID if not already assigned
        username = member_user.username or "unknown"
        msa_id = allocate_msa_id(user_id, username, user_name)

        # 📌 WRITE TO BOT2_USER_TRACKING — vault join is the ONLY moment we do this
        # Read the first-touch source that was stored in col_user_verification
        _stored_source = user_data.get("initial_source", "UNKNOWN")
        track_user_source(user_id, _stored_source, username, user_name, msa_id, getattr(member_user, "language_code", "unknown"))
        logger.info(f"📊 Vault join: user {user_id} tracked with source '{_stored_source}'")

        # 📊 GRACE-TO-VAULT CONVERSION TRACKING
        # If this user previously consumed their grace pass, record that they converted.
        # This measures the real ROI of the free-pass feature.
        if user_data.get("grace_consumed") and not user_data.get("grace_converted_to_vault"):
            # Detect if they converted because of one of our automated nudges
            came_from_nudge = bool(
                user_data.get("vault_nudge_24h_sent") or
                user_data.get("vault_nudge_72h_sent")
            )
            col_user_verification.update_one(
                {"user_id": user_id},
                {"$set": {
                    "grace_converted_to_vault": True,
                    "grace_converted_at": now_local(),
                    "grace_converted_via": user_data.get("grace_consumed_via", "UNKNOWN"),
                    "converted_from_nudge": came_from_nudge,
                }}
            )
            logger.info(
                f"[GRACE→VAULT] User {user_id} converted: grace pass → vault member "
                f"(nudge={'YES' if came_from_nudge else 'NO'})"
            )

        # 🗑️ DELETE ALL BLOCKING MESSAGES (IN PROPER ORDER)
        messages_to_delete = []
        
        # 1. Verification message (when they first started)
        if verification_msg_id:
            messages_to_delete.append(("verification", verification_msg_id))
        
        # 2. Rejoin message (if they left and came back)
        if rejoin_msg_id:
            messages_to_delete.append(("rejoin", rejoin_msg_id))
        
        # 3. Pending vault-block messages (from when they clicked link but weren't in vault)
        pending_delete_ids = user_data.get('pending_delete_msg_ids', [])
        for _mid in pending_delete_ids:
            messages_to_delete.append(("pending", _mid))
        
        # Execute all deletions (don't fail on single error)
        for msg_type, msg_id in messages_to_delete:
            try:
                await bot.delete_message(user_id, msg_id)
                logger.info(f"✅ Deleted {msg_type} message {msg_id} for user {user_id}")
            except Exception as e:
                logger.warning(f"⚠️ Failed to delete {msg_type} message {msg_id}: {e}")
        
        # Clear all message IDs from database (no point keeping dead references)
        col_user_verification.update_one(
            {"user_id": user_id},
            {"$unset": {
                "verification_msg_id": "",
                "rejoin_msg_id": "",
                "pending_delete_msg_ids": ""
            }}
        )
        
        # Send welcome message to user's DM
        try:
            if was_ever_verified:
                msg_success = (
                    f"⚡ *{_escape_md(user_name)}, you're back.*\n\n"
                    "I kept your spot. Your referral link never changed. "
                    f"Your rewards are still tracked. Your ID is still yours.\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"*Everything is live and ready:*\n\n"
                    f"🆔 *MSA+ ID:* `{msa_id}`\n"
                    f"📂 Full Blueprint Library — back online\n"
                    f"🤖 AI Tools & Automation — unlocked\n"
                    f"📊 Live Dashboard — updated and tracking\n"
                    f"🤝 Referral Hub — your link, your rewards\n"
                    f"🛍️ Reward Store — spend credits, unlock exclusives\n"
                    f"🏆 Elite Leaderboards — climb ranks, get free MSA - credits\n"
                    f"💬 Priority Support — reactivated\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"You didn't start over. You just picked up where you left off.\n"
                    f"*The system is yours again. Let's go.* ⚡"
                )
            else:
                msg_success = (
                    f"🔓 *{_escape_md(user_name)}, you're in.*\n\n"
                    f"Real talk — most people see what you just joined and scroll past it.\n"
                    f"You didn't. That already makes you different.\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"*Here's everything you just unlocked — 100% free, forever:*\n\n"
                    f"🆔 *MSA+ ID:* `{msa_id}` — your permanent agent identity\n"
                    f"📂 *Full Blueprint Library* — every premium guide & PDF, delivered on demand\n"
                    f"🤖 *Private AI Tools* — automation scripts and agent-grade playbooks\n"
                    f"📊 *Live Intel Dashboard* — real-time stats and insider announcements\n"
                    f"🤝 *Referral Program* — share your link, earn credits every time\n"
                    f"🛍️ *Reward Store* — spend your credits to unlock restricted items\n"
                    f"🏆 *Elite Leaderboards* — top spenders earn automated weekly rewards\n"
                    f"💬 *Priority Support* — direct line to the MSA NODE team\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Your referral link is live in the menu right now.\n"
                    f"The first person you bring in earns you credits instantly.\n\n"
                    f"*The agent is online. The system is yours. Let's build.* ⚡"
                )
            await safe_send_with_effect(bot, user_id, msg_success, effect_id=EFFECT_CONFETTI, parse_mode=ParseMode.MARKDOWN)
            
            # Send menu keyboard immediately
            await bot.send_message(
                user_id,
                "👇 *Your full menu is below — tap anything to begin.*",
                reply_markup=get_user_menu(user_id),
                parse_mode=ParseMode.MARKDOWN
            )
            
            logger.info(f"Auto-welcomed user {user_id} after vault join")

            # ── 🎁 VAULT JOIN REWARD ── fires in background, 3s delay for human feel ──
            # Delivers a surprise bonus piece of content based on what source brought them here.
            # Non-blocking: never delays welcome message or pending payload delivery.
            asyncio.create_task(deliver_vault_join_reward(user_id, user_name))

            # ── 🤝 REFERRAL CONFIRMATION ── check + reward referrer if this user was referred ──
            # Non-blocking: fires after vault join reward, completely independent.
            asyncio.create_task(
                confirm_referral(user_id, user_name),
                name=f"ref_confirm_{user_id}"
            )
            
            # --- 🚀 AUTO-DELIVER PENDING PAYLOAD (Atomic — no duplicates) ---
            # Use find_one_and_update to atomically claim and clear the pending payload.
            # This guarantees the content is delivered exactly once even if multiple events fire.
            claimed = col_user_verification.find_one_and_update(
                {"user_id": user_id, "pending_payload": {"$exists": True, "$ne": None}},
                {"$unset": {"pending_payload": ""}},
                return_document=False  # Get the document BEFORE the update (has pending_payload)
            )
            pending_payload = claimed.get("pending_payload") if claimed else None
            if pending_payload:
                logger.info(f"⚡ Delivering pending payload '{pending_payload}' to user {user_id} after vault join")
                
                from aiogram.types import Message, Chat, User
                import time

                try:
                    _msg = Message(
                        message_id=int(time.time()),
                        date=now_local(),
                        chat=Chat(id=user_id, type="private"),
                        from_user=User(id=user_id, is_bot=False, first_name=user_name, username=username or "User"),
                        text=f"/start {pending_payload}"
                    ).as_(bot)

                    _key = StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id)
                    _fsm = FSMContext(storage=dp.storage, key=_key)
                    
                    # Capture local copies for the closure
                    _uid = user_id
                    _pp  = pending_payload
                    
                    async def _deliver_pending():
                        try:
                            user_last_command.pop(_uid, None)   # clear rate-limit
                            clear_user_processing(_uid)          # clear anti-spam lock
                            await cmd_start(_msg, _fsm)
                            logger.info(f"✅ Pending payload '{_pp}' delivered to {_uid}")
                        except Exception as _e:
                            logger.error(f"❌ Pending delivery failed for {_uid}: {_e}\n{traceback.format_exc()}")
                    
                    asyncio.create_task(_deliver_pending())
                except Exception as e:
                    logger.error(f"Failed to create and dispatch message for {user_id}: {e}")
                

        except Exception as e:
            _err_str = str(e).lower()
            if "forbidden" in _err_str or "bot can't initiate" in _err_str or "chat not found" in _err_str:
                # User joined the Vault channel directly without ever starting the bot.
                # Per Telegram policy: bots cannot initiate conversations — this is expected.
                # Mark as unreachable so no further automated messages are sent to them.
                col_user_verification.update_one(
                    {"user_id": user_id},
                    {"$set": {
                        "bot_unreachable": True,
                        "bot_unreachable_reason": str(e)[:200],
                        "bot_unreachable_at": now_local(),
                    }}
                )
                logger.info(
                    f"[VAULT JOIN] User {user_id} joined channel but never started the bot "
                    "— marked bot_unreachable. No further messages will be sent. (Telegram policy compliant)"
                )
            else:
                logger.error(f"Failed to send welcome message to {user_id}: {e}")
    
    # Detect leave: was in channel, now not in channel
    elif old_status in ["member", "administrator", "creator"] and new_status in ["left", "kicked"]:
        user_id = member_user.id
        user_name = member_user.first_name or "User"
        
        # Check if user exists in database (not permanently deleted)
        existing_user = col_user_verification.find_one({"user_id": user_id})
        
        if not existing_user:
            # User was permanently deleted - don't send any message or update anything
            logger.info(f"User {user_id} left vault but was permanently deleted - no action taken")
            return
        
        # Update status - user left vault
        update_verification_status(user_id, vault_joined=False, verified=False)
        # Record when they left so inactive_member_monitor can track 30-day window
        col_user_verification.update_one(
            {"user_id": user_id},
            {
                "$set":  {"vault_left_at": now_local()},
                "$unset": {"reminder1_sent": "", "reminder2_sent": ""}
            }
        )
        
        # Get user data for keyboard
        user_data = get_user_verification_status(user_id) or {}
        
        # Send instant rejoin message with button and store message ID
        try:
            # Instantly remove reply keyboard — no /start required
            await bot.send_message(
                user_id,
                "🔒 *Access Suspended*",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode=ParseMode.MARKDOWN
            )

            # Live vault count for social proof
            try:
                _vault_live = await bot.get_chat_member_count(_b1_cfg.CHANNEL_ID)
            except Exception:
                _vault_live = col_user_verification.count_documents({"vault_joined": True})

            rejoin_msg = await bot.send_message(
                user_id,
                f"🔐 *{_escape_md(user_name)}, you just walked out.*\n\n"
                f"The MSA NODE Vault has *{_vault_live:,} members* inside right now.\n"
                f"{_get_rating_social_proof()}\n\n"
                f"Blueprints are being dropped. Strategies are being shared. AI tools are live.\n\n"
                f"*You used to be one of them.*\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Here's what leaving actually cost you:\n"
                f"📂 *Blueprint access* — gone\n"
                f"🤖 *Private AI tools* — locked\n"
                f"🤝 *Referral rewards* — paused\n"
                f"🛍️ *Vault-only drops* — missed\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"The system holds no grudges.\n"
                f"One tap below restores everything — instantly, for free.\n\n"
                "*The longer you wait, the more you miss.*",
                reply_markup=get_verification_keyboard(user_id, user_data, show_all=False),
                parse_mode=ParseMode.MARKDOWN
            )
            # Store rejoin message ID for deletion when user rejoins
            update_verification_status(user_id, rejoin_msg_id=rejoin_msg.message_id)
            logger.info(f"Sent rejoin message {rejoin_msg.message_id} to user {user_id} who left vault")
        except Exception as e:
            logger.error(f"Failed to send rejoin message to {user_id}: {e}")

        # Clawback referral credits in background — non-blocking
        asyncio.create_task(
            _clawback_referral_credits(user_id, user_name),
            name=f"clawback_{user_id}"
        )


@router.my_chat_member()
async def handle_bot_block_status(event: ChatMemberUpdated):
    """Detect when a user blocks or unblocks the bot in their private DM (and auto-detect test channel in IS_TEST_ENV)."""
    if os.getenv("IS_TEST_BOT", "False").lower() == "true":
        return
    if IS_TEST_ENV and event.chat.type in ("channel", "supergroup"):
        if event.new_chat_member.status in ("administrator", "member"):
            _b1_cfg.CHANNEL_ID = event.chat.id
            logger.info(f"[TEST-ENV] Auto-detected Test Vault CHANNEL_ID={event.chat.id} ('{event.chat.title}')")
            try:
                if os.path.exists("bot1.test.env"):
                    with open("bot1.test.env", "r", encoding="utf-8") as _ef:
                        _env_txt = _ef.read()
                    import re as _re_env
                    _env_txt = _re_env.sub(r"^CHANNEL_ID=.*$", f"CHANNEL_ID={event.chat.id}", _env_txt, flags=_re_env.M)
                    with open("bot1.test.env", "w", encoding="utf-8") as _ef:
                        _ef.write(_env_txt)
            except Exception:
                pass
            if OWNER_ID:
                try:
                    await bot.send_message(
                        OWNER_ID,
                        f"✅ <b>Test Vault Channel Auto-Linked!</b>\n\n"
                        f"📢 <b>Channel:</b> {event.chat.title or 'Test Vault'}\n"
                        f"🆔 <b>CHANNEL_ID:</b> <code>{event.chat.id}</code>\n\n"
                        f"<i>Join/leave events on this channel are now live in this test session.</i>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        return
    if event.chat.type != "private":
        return
    new_status = event.new_chat_member.status
    uid = event.from_user.id if event.from_user else event.chat.id
    if new_status == "kicked":
        try:
            col_user_verification.update_one(
                {"user_id": uid},
                {"$set": {
                    "bot_blocked_at": now_local(),
                    "bot_unreachable": True,
                    "bot_blocked_reengagement_sent": False,
                }},
                upsert=False
            )
            logger.info(f"[BLOCK] User {uid} blocked the bot — bot_blocked_at logged")
        except Exception as _blk_err:
            logger.warning(f"[BLOCK] Could not log block for {uid}: {_blk_err}")
    elif new_status == "member":
        try:
            col_user_verification.update_one(
                {"user_id": uid},
                {"$set": {"bot_unreachable": False}, "$unset": {"bot_blocked_at": "", "bot_unreachable_reason": ""}},
                upsert=False
            )
            logger.info(f"[UNBLOCK] User {uid} unblocked the bot — reachability restored")
        except Exception as _unblk_err:
            logger.warning(f"[UNBLOCK] Could not clear block for {uid}: {_unblk_err}")
