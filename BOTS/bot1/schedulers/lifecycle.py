"""Bot 1 module: `bot1.schedulers.lifecycle`."""
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
import aiohttp
import asyncio
from datetime import timedelta

from bot1.config import CHANNEL_ID, CHANNEL_LINK, INSTAGRAM_LINK, OWNER_ID, YOUTUBE_LINK, _escape_md, bot, logger, make_bot_link, now_local
from bot1.database import col_broadcasts, col_ig_content, col_msa_ids, col_pdfs, col_referrals, col_user_verification, db
from bot1.keyboards import get_verification_keyboard
from bot1.schedulers.engagement import _can_send_auto_msg, _stamp_auto_msg, check_and_fire_behavior_wins, is_quiet_hours
from bot1.services.content_delivery import _get_rating_social_proof, get_vault_member_count_async
from bot1.services.credits import _check_milestone_rewards, _get_msa_credits
from bot1.services.msa_id import get_user_msa_id
from bot1.services.referrals import REFERRAL_HOLD_HOURS, _check_and_fire_referral_tier, deliver_referral_reward

async def instant_onboarding_nudge_scheduler():
    """
    Runs every 5 minutes. Delivers a highly aggressive 15-minute instant nudge
    to new users who started the bot but haven't joined the vault yet.
    """
    while True:
        try:
            await asyncio.sleep(5 * 60)
            now = now_local()
            vault_count = await get_vault_member_count_async()

            # Candidates: started 15-30 mins ago, still not in vault, haven't got instant nudge
            candidates = col_user_verification.find(
                {
                    "onboarding_step": 0,
                    "vault_joined": {"$ne": True},
                    "bot_unreachable": {"$ne": True},
                    "onboarding_instant_sent": {"$ne": True},
                    "onboarding_started_at": {
                        "$lte": now - timedelta(minutes=15),
                        "$gte": now - timedelta(minutes=45),
                    }
                },
                {"user_id": 1, "first_name": 1}
            ).batch_size(50)

            for doc in candidates:
                uid  = doc.get("user_id")
                name = doc.get("first_name") or "there"
                if not uid:
                    continue
                # Mark before send
                col_user_verification.update_one({"user_id": uid}, {"$set": {"onboarding_instant_sent": True}})
                try:
                    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                    from aiogram.enums import ParseMode
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="💎 UNLOCK THE VAULT NOW", url=CHANNEL_LINK)],
                    ])
                    await bot.send_message(
                        uid,
                        f"⏳ *{_escape_md(name)}, you're still locked out.*\n\n"
                        f"15 minutes ago you started this process.\n"
                        f"You're standing at the door while *{vault_count:,} members* are already inside pulling blueprints.\n"
                        f"{_get_rating_social_proof()}\n\n"
                        f"We don't chase people. This is the only warning you'll get today.\n"
                        f"If you want the tools, the strategies, and the network — tap the button below.\n\n"
                        f"It's free. It takes 5 seconds.\n"
                        f"*Either you're in, or you're missing out.*",
                        reply_markup=kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    await asyncio.sleep(0.05)
                except Exception as _se:
                    _se_str = str(_se).lower()
                    if "forbidden" in _se_str or "chat not found" in _se_str or "bot can't initiate" in _se_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_se)[:200], "bot_unreachable_at": now_local()}}
                        )
                    else:
                        logger.warning(f"[ONBOARDING] Instant 15m failed for {uid}: {_se}")
        except Exception as e:
            logger.error(f"[ONBOARDING] Instant Nudge Scheduler Error: {e}")


async def onboarding_sequence_scheduler():
    """
    Runs every 6 hours. Delivers the 24h and 48h onboarding messages
    to new users who haven't joined the vault yet.
    Step 1 (+24h): Social proof — "here's what others are doing"
    Step 2 (+48h): Re-activation — "you haven't grabbed your blueprint yet"
    """
    while True:
        try:
            await asyncio.sleep(6 * 3600)
            now = now_local()
            vault_count = await get_vault_member_count_async()

            # Step 1 candidates: started 24h+ ago, still on step 0, not in vault
            step1_candidates = col_user_verification.find(
                {
                    "onboarding_step": 0,
                    "vault_joined": {"$ne": True},
                    "bot_unreachable": {"$ne": True},       # skip blocked/unreachable users
                    "onboarding_started_at": {
                        "$lte": now - timedelta(hours=24),
                        "$gte": now - timedelta(hours=72),  # Don't chase too old
                    }
                },
                {"user_id": 1, "first_name": 1}
            ).batch_size(50)

            for doc in step1_candidates:
                uid  = doc.get("user_id")
                name = doc.get("first_name") or "there"
                if not uid:
                    continue
                # Mark before send
                col_user_verification.update_one({"user_id": uid}, {"$set": {"onboarding_step": 1}})
                try:
                    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                    from aiogram.enums import ParseMode
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="💎 JOIN MSA VAULT FREE", url=CHANNEL_LINK)],
                    ])
                    await bot.send_message(
                        uid,
                        f"👋 *{_escape_md(name)}, quick story.*\n\n"
                        f"Someone joined MSA NODE just like you did yesterday.\n"
                        "Within 48 hours they were inside the Vault — using tools, "
                        f"getting blueprints, building faster.\n\n"
                        f"Right now, *{vault_count:,} people* are inside that Vault.\n"
                        f"{_get_rating_social_proof()}\n\n"
                        f"They all started exactly where you are.\n\n"
                        f"*The only difference? They tapped the button.*\n\n"
                        f"It's free. It takes 5 seconds. And once you're in — "
                        f"you never have to wonder what you're missing.",
                        reply_markup=kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    await asyncio.sleep(0.05)
                except Exception as _se:
                    _se_str = str(_se).lower()
                    if "forbidden" in _se_str or "chat not found" in _se_str or "bot can't initiate" in _se_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_se)[:200], "bot_unreachable_at": now_local()}}
                        )
                        logger.info(f"[ONBOARDING] Step 1 — user {uid} marked unreachable")
                    else:
                        logger.warning(f"[ONBOARDING] Step 1 failed for {uid}: {_se}")

            # Step 2 candidates: on step 1, started 48h+ ago, not in vault
            step2_candidates = col_user_verification.find(
                {
                    "onboarding_step": 1,
                    "vault_joined": {"$ne": True},
                    "bot_unreachable": {"$ne": True},       # skip blocked/unreachable users
                    "onboarding_started_at": {
                        "$lte": now - timedelta(hours=48),
                        "$gte": now - timedelta(hours=96),
                    }
                },
                {"user_id": 1, "first_name": 1, "grace_allowed": 1, "grace_consumed": 1}
            ).batch_size(50)


            for doc in step2_candidates:
                uid  = doc.get("user_id")
                name = doc.get("first_name") or "there"
                if not uid:
                    continue
                grace_ready = doc.get("grace_allowed") and not doc.get("grace_consumed")
                col_user_verification.update_one({"user_id": uid}, {"$set": {"onboarding_step": 2}})
                try:
                    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                    from aiogram.enums import ParseMode
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="\U0001f4c2 GET MY FREE BLUEPRINT", url=make_bot_link("ig"))],
                        [InlineKeyboardButton(text="💎 JOIN VAULT DIRECTLY", url=CHANNEL_LINK)],
                    ])
                    grace_line = (
                        "*You have a free blueprint waiting.* "
                        "It's been sitting here for 2 days unclaimed.\n\n"
                        if grace_ready else
                        "*The Vault is open.* It's been open for 2 days.\n\n"
                    )
                    await bot.send_message(
                        uid,
                        f"⏰ *{_escape_md(name)} — 48 hours in.*\n\n"
                        f"{grace_line}"
                        f"and the *{vault_count:,} people* already inside.\n"
                        f"{_get_rating_social_proof()}\n\n"
                        f"No pressure. No catch.\n"
                        "*Just one tap.*",
                        reply_markup=kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    await asyncio.sleep(0.05)
                except Exception as _se:
                    _se_str = str(_se).lower()
                    if "forbidden" in _se_str or "chat not found" in _se_str or "bot can't initiate" in _se_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_se)[:200], "bot_unreachable_at": now_local()}}
                        )
                        logger.info(f"[ONBOARDING] Step 2 — user {uid} marked unreachable")
                    else:
                        logger.warning(f"[ONBOARDING] Step 2 failed for {uid}: {_se}")

        except asyncio.CancelledError:
            raise
        except Exception as _oe:
            logger.error(f"[ONBOARDING] Scheduler error: {_oe}")
            await asyncio.sleep(300)


async def content_streak_monitor():
    """
    Runs every 24 hours.
    Finds users who accessed content 7+ days ago and haven't been nudged yet.
    Sends a personalised "what you missed" re-engagement message.
    Only fires to non-vault users (vault users get different re-engagement flow).
    Resets streak_nudge_sent when user accesses content again (via record_content_access).
    """
    while True:
        try:
            await asyncio.sleep(24 * 3600)
            now = now_local()
            vault_count = await get_vault_member_count_async()

            candidates = col_user_verification.find(
                {
                    "last_content_access_at": {
                        "$lte": now - timedelta(days=7),
                        "$exists": True,
                    },
                    "vault_joined": {"$ne": True},
                    "streak_nudge_sent": {"$ne": True},
                },
                {"user_id": 1, "first_name": 1, "last_content_access_at": 1}
            ).batch_size(50)

            for doc in candidates:
                uid  = doc.get("user_id")
                name = doc.get("first_name") or "there"
                if not uid:
                    continue
                # Mark before send
                col_user_verification.update_one(
                    {"user_id": uid},
                    {"$set": {"streak_nudge_sent": True}}
                )
                try:
                    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                    from aiogram.enums import ParseMode
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="💎 JOIN VAULT — SEE WHAT'S NEW", url=CHANNEL_LINK)],
                        [InlineKeyboardButton(text="📸 Instagram", url=INSTAGRAM_LINK),
                         InlineKeyboardButton(text="▶️ YouTube", url=YOUTUBE_LINK)],
                    ])
                    await bot.send_message(
                        uid,
                        f"⚡ *{_escape_md(name)} — it's been a week.*\n\n"
                        f"While you were away, the Vault kept moving.\n\n"
                        f"Here's what *{vault_count:,} members* got this week:\n"
                        f"📌 Exclusive strategy — posted inside, never public\n"
                        f"🤖 A private AI tool — members only, not shared anywhere\n"
                        f"💬 Real results — members posting wins daily\n\n"
                        f"You've already shown you take action.\n"
                        f"*Come back. See what you've been missing.*\n\n"
                        "Free. One tap.",
                        reply_markup=kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    await asyncio.sleep(0.05)
                    logger.info(f"[STREAK] 7-day nudge sent → {uid}")
                except Exception as _se:
                    logger.warning(f"[STREAK] Send failed for {uid}: {_se}")

        except asyncio.CancelledError:
            raise
        except Exception as _ce:
            logger.error(f"[STREAK] Monitor error: {_ce}")
            await asyncio.sleep(300)


async def blocked_user_reengagement_scheduler():
    """
    Runs every 24 hours.
    Finds users who blocked the bot 14+ days ago and haven't been re-targeted.
    Attempts to send one final message — if they've unblocked, it delivers.
    If still blocked, Telegram raises an exception (silently caught).
    bot_blocked_at is set by handle_vault_join when new_status == 'kicked' for the BOT itself.
    """
    while True:
        try:
            await asyncio.sleep(24 * 3600)
            if is_quiet_hours():
                continue

            now = now_local()
            vault_count = await get_vault_member_count_async()

            candidates = col_user_verification.find(
                {
                    "bot_blocked_at": {
                        "$lte": now - timedelta(days=14),
                        "$exists": True,
                    },
                    "bot_blocked_reengagement_sent": {"$ne": True},
                    "vault_joined": {"$ne": True},
                },
                {"user_id": 1, "first_name": 1}
            ).batch_size(50)

            for doc in candidates:
                if is_quiet_hours():
                    break

                uid  = doc.get("user_id")
                name = doc.get("first_name") or "there"
                if not uid:
                    continue
                # Mark before send — if still blocked, exception fires and we move on
                col_user_verification.update_one(
                    {"user_id": uid},
                    {"$set": {"bot_blocked_reengagement_sent": True}}
                )
                try:
                    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                    from aiogram.enums import ParseMode
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="💎 JOIN MSA VAULT FREE", url=CHANNEL_LINK)],
                    ])
                    await bot.send_message(
                        uid,
                        f"👋 *{_escape_md(name)}.*\n\n"
                        f"No hard feelings.\n\n"
                        f"A lot has changed in the last 2 weeks inside the Vault.\n"
                        f"*{vault_count:,} members* are now inside — growing, building, winning.\n\n"
                        f"If you're curious what you've been missing — "
                        f"the door is still open. Always free.\n\n"
                        "One tap. No obligation.",
                        reply_markup=kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    await asyncio.sleep(1.0)
                    logger.info(f"[BLOCK RE-ENGAGE] Delivered to unblocked user {uid}")
                except Exception:
                    pass  # Still blocked — silent, expected

        except asyncio.CancelledError:
            raise
        except Exception as _be:
            logger.error(f"[BLOCK RE-ENGAGE] Scheduler error: {_be}")
            await asyncio.sleep(300)


async def referral_payout_scheduler() -> None:
    """
    Runs every 30 minutes. Matures 'holding' referrals whose payout_due_at has passed.
    Also promotes queued 'pending' referrals for referrers whose 24h cooldown has expired.
    Uses 12h time format in all user-facing messages.
    """
    logger.info("[REFERRAL PAYOUT] Scheduler started")
    while True:
        try:
            await asyncio.sleep(30 * 60)
            now = now_local()

            # ——— Phase 1: Mature holding referrals whose 48h is up ———
            matured = list(col_referrals.find({
                "status":        "holding",
                "payout_due_at": {"$lte": now}
            }))
            for ref in matured:
                referred_id = ref["referred_id"]
                referrer_id = ref["referrer_id"]
                try:
                    uv            = col_user_verification.find_one({"user_id": referred_id}, {"vault_joined": 1, "first_name": 1})
                    still_in      = (uv or {}).get("vault_joined", False)
                    referred_name = (uv or {}).get("first_name") or "Member"

                    if still_in:
                        col_referrals.update_one(
                            {"_id": ref["_id"]},
                            {"$set": {"status": "confirmed", "paid_at": now}}
                        )
                        asyncio.create_task(
                            deliver_referral_reward(referrer_id, referred_name, referred_id),
                            name=f"ref_payout_{referrer_id}_{referred_id}"
                        )
                        confirmed_count = col_referrals.count_documents({"referrer_id": referrer_id, "status": "confirmed"})
                        asyncio.create_task(_check_milestone_rewards(referrer_id, confirmed_count))
                        asyncio.create_task(_check_and_fire_referral_tier(referrer_id, referred_name, confirmed_count))
                        # S3: Behavior win check for 1st and 5th confirmed referrals
                        check_and_fire_behavior_wins(
                            referrer_id, "referral", {"count": confirmed_count}
                        )
                        logger.info(f"[REFERRAL PAYOUT] Matured: {referred_id} -> referrer {referrer_id}")
                    else:
                        col_referrals.update_one(
                            {"_id": ref["_id"]},
                            {"$set": {"status": "cancelled", "cancelled_at": now}}
                        )
                        logger.info(f"[REFERRAL PAYOUT] Cancelled (left during hold): {referred_id}")
                except Exception as _ie:
                    logger.warning(f"[REFERRAL PAYOUT] Error maturing ref {ref.get('_id')}: {_ie}")

            # ——— Phase 2: Promote queued 'pending' if referrer cooldown expired ———
            cooldown_cutoff = now - timedelta(hours=24)
            queued = list(col_referrals.find({"status": "pending"}))
            promoted = set()
            for ref in queued:
                referrer_id = ref["referrer_id"]
                if referrer_id in promoted:
                    continue   # Only one promotion per referrer per cycle
                recent_hold = col_referrals.find_one({
                    "referrer_id": referrer_id,
                    "status":      {"$in": ["holding", "confirmed"]},
                    "confirmed_at": {"$gte": cooldown_cutoff}
                })
                if recent_hold:
                    continue   # Still in cooldown
                # Promote
                referred_id   = ref["referred_id"]
                referred_name_uv = col_user_verification.find_one({"user_id": referred_id}, {"first_name": 1, "vault_joined": 1})
                if not (referred_name_uv or {}).get("vault_joined"):
                    continue   # Left already, skip
                payout_due  = now + timedelta(hours=REFERRAL_HOLD_HOURS)
                referred_nm = (referred_name_uv or {}).get("first_name") or "Member"
                col_referrals.update_one(
                    {"_id": ref["_id"]},
                    {"$set": {"status": "holding", "confirmed_at": now, "payout_due_at": payout_due}}
                )
                promoted.add(referrer_id)
                due_fmt = payout_due.strftime("%b %d  %I:%M %p")
                try:
                    await bot.send_message(
                        referrer_id,
                        f"\u23f3 *Referral Slot Opened!*\n\n"
                        f"Your 24-hour cooldown has cleared.\n"
                        f"*{_escape_md(referred_nm)}*'s referral is now in a 48-hour hold.\n"
                        f"\U0001f4c5 Payout due: *{_escape_md(due_fmt)}*",
                        parse_mode=ParseMode.MARKDOWN
                    )
                except Exception: pass
                logger.info(f"[REFERRAL PAYOUT] Promoted queued pending: {referred_id} -> referrer {referrer_id}")

        except asyncio.CancelledError:
            return
        except Exception as _outer:
            logger.warning(f"[REFERRAL PAYOUT] Scheduler error: {_outer}")


async def vault_member_reengagement_scheduler():
    """
    Runs every 12 hours. Finds vault members who haven't been seen in 14+ days
    and haven't received a re-engagement message. Sends a single re-engagement DM.
    Flag: vault_reengagement_sent — cleared when user interacts with bot again.
    """
    while True:
        try:
            await asyncio.sleep(12 * 3600)
            if is_quiet_hours():
                continue

            cutoff = now_local() - timedelta(days=14)
            targets = list(col_user_verification.find(
                {
                    "vault_joined": True,
                    "last_seen": {"$lt": cutoff},
                    "vault_reengagement_sent": {"$ne": True},
                    "bot_unreachable": {"$ne": True},   # skip blocked users
                },
                {"user_id": 1, "first_name": 1}
            ))

            sent = 0
            for doc in targets:
                if sent >= 10:
                    break
                if is_quiet_hours():
                    break

                uid = doc["user_id"]
                if not await _can_send_auto_msg(uid, nudge_type="vault_reengagement", min_type_hours=168.0):
                    continue

                name = doc.get("first_name") or "Agent"
                try:
                    vault_count = await get_vault_member_count_async()
                    ig_kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="📸 Instagram", url=INSTAGRAM_LINK),
                         InlineKeyboardButton(text="▶️ YouTube", url=YOUTUBE_LINK)],
                    ])
                    await bot.send_message(
                        uid,
                        f"🔔 *{_escape_md(name)} — you've been quiet.*\n\n"
                        f"The vault has been running while you were away.\n"
                        f"*{vault_count:,} members* are still inside, and new drops kept coming.\n\n"
                        f"Your access is still live. Your MSA+ ID is still yours.\n\n"
                        f"Come back, check your dashboard, and see what you missed.\n"
                        f"The system hasn't forgotten you.",
                        reply_markup=ig_kb,
                        parse_mode=ParseMode.MARKDOWN
                    )
                    await _stamp_auto_msg(uid, nudge_type="vault_reengagement", extra_fields={"vault_reengagement_sent": True})
                    sent += 1
                    await asyncio.sleep(1.0)
                except TelegramRetryAfter as tra:
                    logger.warning(f"[REENGAGEMENT] Telegram FloodWait: sleeping {tra.retry_after}s")
                    await asyncio.sleep(tra.retry_after)
                except Exception as _re:
                    _re_str = str(_re).lower()
                    if "forbidden" in _re_str or "chat not found" in _re_str or "bot can't initiate" in _re_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_re)[:200], "bot_unreachable_at": now_local()}}
                        )
                        logger.info(f"[REENGAGEMENT] user {uid} marked unreachable")
                    else:
                        logger.warning(f"[REENGAGEMENT] Failed for {uid}: {_re}")
            if sent:
                logger.info(f"[REENGAGEMENT] Sent {sent} vault re-engagement messages")
        except asyncio.CancelledError:
            return
        except Exception as _re:
            logger.error(f"[REENGAGEMENT] Scheduler error: {_re}")


async def inactive_member_monitor():
    """
    30/60/90-DAY ABANDONMENT LIFECYCLE MONITOR

    Tracks users who left vault and sends 3 reminders:
    - Day 30: First reminder + ask to rejoin
    - Day 60: Second reminder + final warning
    - Day 90: Third reminder + auto-delete MSA ID + auto-delete user tracking + reset user_verification

    After day 90, if user returns, they are treated as brand-new member with new MSA ID.
    If user returns before day 90 deadline, all reminders are cleared and they resume normal access.
    """
    while True:
        try:
            await asyncio.sleep(6 * 3600)   # Run every 6 hours
            
            now = now_local()
            
            # Find all users who left vault and have vault_left_at timestamp set
            candidates = list(col_user_verification.find({
                "vault_joined": False,
                "vault_left_at": {"$exists": True, "$ne": None}
            }))
            
            for doc in candidates:
                user_id = doc.get("user_id")
                left_at = doc.get("vault_left_at")
                if not user_id or not left_at:
                    continue
                
                days_out = (now - left_at).days
                first_name = doc.get("first_name") or "Member"
                
                # ── SAFETY CHECK: Is user actually back in vault? ──────────────
                try:
                    live = await bot.get_chat_member(CHANNEL_ID, user_id)
                    if live.status in ("member", "administrator", "creator"):
                        # User rejoined! Clear abandonment tracking + restore any archived state
                        logger.info(f"[30/60/90] User {user_id} rejoined vault — clearing abandonment tracking")
                        col_user_verification.update_one(
                            {"user_id": user_id},
                            {
                                "$set": {"vault_joined": True, "verified": True},
                                "$unset": {
                                    "vault_left_at": "",
                                    "reminder1_sent": "",
                                    "reminder2_sent": "",
                                    "reminder3_sent": "",
                                    "is_archived": "",
                                    "archived_at": ""
                                }
                            }
                        )
                        # Restore retired MSA ID if it was soft-archived
                        col_msa_ids.update_one(
                            {"user_id": user_id},
                            {"$unset": {"retired": "", "archived_at": "", "archived_reason": ""}}
                        )
                        # Clear archived flag in tracking
                        db["bot2_user_tracking"].update_one(
                            {"user_id": user_id},
                            {"$unset": {"is_archived": ""}}
                        )
                        logger.info(f"[30/60/90] Restored archived user {user_id} — MSA ID un-retired, full access resumed")
                        continue  # Skip to next user
                except Exception as e:
                    logger.warning(f"[30/60/90] Failed to check vault status for {user_id}: {e}")
                    pass  # Continue with DB-based logic
                
                # ── DAY 90+: AUTO-DELETE & RESET ──────────────────────────────
                if days_out >= 90:
                    logger.info(f"[30/60/90] User {user_id} at day {days_out} — sending final notice + auto-delete")
                    
                    try:
                        # Send final notice BEFORE archiving
                        if not doc.get("reminder3_sent"):
                            await bot.send_message(
                                user_id,
                                f"📬 **A Note from MSA NODE, {_escape_md(first_name)}**\n\n"
                                f"It has been **90 days** since you left the MSA NODE Vault.\n\n"
                                "We’ve kept your access and records intact throughout this time — "
                                f"because we believe in giving our members every opportunity to return.\n\n"
                                "As of today, your membership has been **moved to archive status**. "
                                f"Your MSA\u002B ID and history are preserved internally.\n\n"
                                "🔐 **To restore full access instantly**, simply rejoin the MSA NODE Vault below. "
                                f"Everything will resume exactly where it left off.\n\n"
                                "_The door is always open. We’d love to have you back._ ⚡",
                                reply_markup=get_verification_keyboard(user_id, doc, show_all=False),
                                parse_mode=ParseMode.MARKDOWN
                            )
                            col_user_verification.update_one(
                                {"user_id": user_id},
                                {"$set": {"reminder3_sent": True}}
                            )
                            logger.info(f"[30/60/90] Day-90 archive notice sent to user {user_id}")
                    except Exception as e:
                        logger.warning(f"[30/60/90] Could not send day-90 notice to {user_id}: {e}")

                    # Soft-archive instead of hard-delete — preserve MSA ID and history
                    try:
                        # Mark MSA ID as retired (soft-archive) — NOT deleted
                        # If user rejoins, this flag is cleared and they keep the same ID
                        col_msa_ids.update_one(
                            {"user_id": user_id},
                            {"$set": {
                                "retired": True,
                                "archived_at": now,
                                "archived_reason": "90_day_inactive"
                            }}
                        )
                        logger.info(f"[30/60/90] Soft-archived MSA ID for user {user_id} (retired=True)")

                        # Preserve tracking — keep source attribution, just unset active msa_id ref
                        db["bot2_user_tracking"].update_one(
                            {"user_id": user_id},
                            {"$set": {"is_archived": True}}
                        )
                        logger.info(f"[30/60/90] Marked tracking as archived for user {user_id}")

                        # Reset verification flags but KEEP the skeleton and msa_id reference
                        col_user_verification.update_one(
                            {"user_id": user_id},
                            {
                                "$set": {
                                    "vault_joined": False,
                                    "verified": False,
                                    "is_archived": True,
                                    "archived_at": now,
                                },
                                "$unset": {
                                    "vault_left_at": "",
                                    "reminder1_sent": "",
                                    "reminder2_sent": "",
                                    "reminder3_sent": ""
                                }
                            }
                        )
                        logger.info(
                            f"[30/60/90] SOFT-ARCHIVED user {user_id} after {days_out}d inactive. "
                            "MSA ID preserved (retired=True). Skeleton kept. User resumes on rejoin."
                        )
                    except Exception as e:
                        logger.error(f"[30/60/90] Failed to soft-archive data for user {user_id}: {e}")

                    continue  # Move to next user
                
                # ── DAY 60: SECOND REMINDER ───────────────────────────────────
                if days_out >= 60 and not doc.get("reminder2_sent"):
                    logger.info(f"[30/60/90] User {user_id} at day {days_out} — sending 2nd reminder")
                    try:
                        await bot.send_message(
                            user_id,
                            f"⚠️ **A Reminder from MSA NODE, {_escape_md(first_name)}**\n\n"
                            f"It's been **60 days** since you stepped away from the MSA NODE Vault.\n\n"
                            f"Your membership, MSA\u002B ID, and all access are still preserved. "
                            "However, inactive memberships are archived after **90 days** to keep the "
                            f"community active and the data clean for all members.\n\n"
                            "🔓 **You have 30 days remaining.** Rejoin anytime before the deadline "
                            f"to instantly restore your full agent access.\n\n"
                            f"_We're still holding your spot. Come back when you're ready._ 🔐",
                            reply_markup=get_verification_keyboard(user_id, doc, show_all=False),
                            parse_mode=ParseMode.MARKDOWN
                        )
                        col_user_verification.update_one(
                            {"user_id": user_id},
                            {"$set": {"reminder2_sent": True}}
                        )
                        logger.info(f"[30/60/90] Day-60 reminder sent to user {user_id}")
                    except Exception as e:
                        logger.warning(f"[30/60/90] Could not send day-60 reminder to {user_id}: {e}")
                    continue
                
                # ── DAY 30: FIRST REMINDER ────────────────────────────────────
                if days_out >= 30 and not doc.get("reminder1_sent"):
                    logger.info(f"[30/60/90] User {user_id} at day {days_out} — sending 1st reminder")
                    try:
                        await bot.send_message(
                            user_id,
                            f"📬 **We Miss You, {_escape_md(first_name)}!**\n\n"
                            f"It's been **30 days** since you stepped away from the MSA NODE Vault.\n\n"
                            f"Your MSA\u002B ID, access, and full membership are all still intact. "
                            f"Rejoining takes just one tap.\n\n"
                            "📌 **One thing to know:** Memberships that remain inactive for 90 days "
                            f"are moved to archive status to keep the community active and healthy.\n\n"
                            f"_We're still holding your spot. Come back anytime._ 💙",
                            reply_markup=get_verification_keyboard(user_id, doc, show_all=False),
                            parse_mode=ParseMode.MARKDOWN
                        )
                        col_user_verification.update_one(
                            {"user_id": user_id},
                            {"$set": {"reminder1_sent": True}}
                        )
                        logger.info(f"[30/60/90] Day-30 reminder sent to user {user_id}")
                    except Exception as e:
                        logger.warning(f"[30/60/90] Could not send day-30 reminder to {user_id}: {e}")

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"❌ 30/60/90 abandonment monitor error: {e}")


async def blueprint_link_checker():
    """
    Weekly background task: verify all blueprint and IG content links are alive.
    Runs every 7 days. Flags dead links in DB and sends owner a single batched alert.
    Skips Telegram file IDs (no URL to check). Safe to run — never modifies content.
    """
    # Wait 30 min after startup before first check (avoid hitting rate limits on cold start)
    await asyncio.sleep(1800)
    while True:
        try:
            broken_items = []

            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=10),
                headers={"User-Agent": "MSANode-LinkChecker/1.0"}
            ) as session:

                # ── Check PDF blueprints ──────────────────────────────────────
                pdfs = list(col_pdfs.find({}, {
                    "_id": 1, "msa_code": 1, "title": 1,
                    "pdf_url": 1, "file_id": 1
                }))
                for pdf in pdfs:
                    url = pdf.get("pdf_url") or pdf.get("url", "")
                    if not url or not url.startswith("http"):
                        continue  # Skip Telegram file IDs and empty fields
                    try:
                        async with session.head(url, allow_redirects=True) as r:
                            if r.status >= 400:
                                broken_items.append({
                                    "type": "PDF",
                                    "code": pdf.get("msa_code", "?"),
                                    "title": pdf.get("title", "Untitled"),
                                    "status": r.status
                                })
                                # Auto-disable: blocks delivery until fixed
                                col_pdfs.update_one(
                                    {"_id": pdf["_id"]},
                                    {"$set": {
                                        "link_status": "broken",
                                        "link_disabled": True,
                                        "link_disabled_at": now_local(),
                                        "link_last_checked": now_local(),
                                        "link_http_status": r.status
                                    }}
                                )
                            else:
                                # Link healthy — clear any previous disabled flag
                                col_pdfs.update_one(
                                    {"_id": pdf["_id"]},
                                    {
                                        "$set": {
                                            "link_status": "ok",
                                            "link_last_checked": now_local()
                                        },
                                        "$unset": {"link_disabled": "", "link_disabled_at": ""}
                                    }
                                )
                    except Exception:
                        broken_items.append({
                            "type": "PDF",
                            "code": pdf.get("msa_code", "?"),
                            "title": pdf.get("title", "Untitled"),
                            "status": "TIMEOUT"
                        })
                        col_pdfs.update_one(
                            {"_id": pdf["_id"]},
                            {"$set": {
                                "link_status": "timeout",
                                "link_disabled": True,
                                "link_disabled_at": now_local(),
                                "link_last_checked": now_local()
                            }}
                        )
                    await asyncio.sleep(0.5)  # gentle rate-limit between requests

                # ── Check IG content ──────────────────────────────────────────
                ig_items = list(col_ig_content.find({}, {
                    "_id": 1, "cc_code": 1, "start_code": 1, "caption": 1,
                    "content_url": 1, "link": 1
                }))
                for item in ig_items:
                    url = item.get("content_url") or item.get("link", "")
                    if not url or not url.startswith("http"):
                        continue
                    try:
                        async with session.head(url, allow_redirects=True) as r:
                            if r.status >= 400:
                                broken_items.append({
                                    "type": "IG",
                                    "code": item.get("cc_code") or item.get("start_code", "?"),
                                    "title": str(item.get("caption", "IG Content"))[:40],
                                    "status": r.status
                                })
                                col_ig_content.update_one(
                                    {"_id": item["_id"]},
                                    {"$set": {
                                        "link_status": "broken",
                                        "link_disabled": True,
                                        "link_disabled_at": now_local(),
                                        "link_last_checked": now_local()
                                    }}
                                )
                            else:
                                col_ig_content.update_one(
                                    {"_id": item["_id"]},
                                    {
                                        "$set": {
                                            "link_status": "ok",
                                            "link_last_checked": now_local()
                                        },
                                        "$unset": {"link_disabled": "", "link_disabled_at": ""}
                                    }
                                )
                    except Exception:
                        broken_items.append({
                            "type": "IG",
                            "code": item.get("cc_code") or item.get("start_code", "?"),
                            "title": str(item.get("caption", "IG Content"))[:40],
                            "status": "TIMEOUT"
                        })
                        col_ig_content.update_one(
                            {"_id": item["_id"]},
                            {"$set": {
                                "link_status": "timeout",
                                "link_disabled": True,
                                "link_disabled_at": now_local(),
                                "link_last_checked": now_local()
                            }}
                        )
                    await asyncio.sleep(0.5)

            # ── Send owner alert if any broken links found ────────────────────
            if broken_items:
                alert_lines = [f"⚠️ **BLUEPRINT LINK HEALTH ALERT**\n{len(broken_items)} link(s) appear broken:\n"]
                for b in broken_items[:20]:  # cap at 20 to avoid message overflow
                    alert_lines.append(f"• [{b['type']}] `{b['code']}` — {b['title'][:35]} (HTTP {b['status']})")
                if len(broken_items) > 20:
                    alert_lines.append(f"_...and {len(broken_items) - 20} more. Check Atlas for full list._")
                alert_lines.append("\n_Review and update the affected content in your content library._")
                try:
                    await bot.send_message(OWNER_ID, "\n".join(alert_lines), parse_mode=ParseMode.MARKDOWN)
                    logger.info(f"[LinkChecker] Alert sent: {len(broken_items)} broken link(s)")
                except Exception as e:
                    logger.error(f"[LinkChecker] Could not send owner alert: {e}")
            else:
                logger.info("[LinkChecker] All blueprint links healthy ✅")

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[LinkChecker] Weekly check error: {e}")

        # Run once per week
        await asyncio.sleep(7 * 24 * 3600)


async def broadcast_live_sync():
    """
    Background task — polls MSANodeDB.bot2_broadcasts every 10 seconds.

    Purpose:
      When Bot 2 sends, edits, or deletes a broadcast, this task detects the
      change via a lightweight fingerprint (id + index + first 60 chars of text).
      On change, it immediately re-renders every open Bot 1 dashboard message
      so users always see the latest announcement — no user action required.

    Fingerprint approach (no heavy watch / change stream needed):
      - Queries last 30 broadcasts: broadcast_id / index / message_text (60 chars).
      - Compares to last known fingerprint string.
      - If different → refreshes all active dashboard sessions.
      - If same → skips entirely (0 extra DB/Telegram work).

    Rate: 10-second poll interval (safe, well within Telegram rate limits).
    """
    from bot1.handlers.dashboard import _DASHBOARD_ACTIVE_MSGS, _DASH_CHAR_LIMIT, _build_ann_nav_kb, _build_ann_page, _build_ann_slides, _build_dashboard_text, _fetch_deduplicated_broadcasts
    last_fp: str = ""
    while True:
        try:
            await asyncio.sleep(10)

            # ── Step 1: Build fingerprint of current broadcasts ────────────────
            # Fetch only the minimal projection needed to detect any change.
            items = list(col_broadcasts.find(
                {"status": {"$ne": "scheduled"}},
                {"broadcast_id": 1, "index": 1, "message_text": 1, "status": 1, "sent_at": 1, "created_at": 1}
            ).sort([("sent_at", -1), ("index", -1)]).limit(30))
            fp = "|".join(
                f"{b.get('broadcast_id','')}/{b.get('index','')}/{b.get('status','')}/{b.get('sent_at','')}/{(b.get('message_text','')[:60])}"
                for b in items
            )

            if fp == last_fp:
                continue       # Nothing changed — skip expensive work
            last_fp = fp

            if not _DASHBOARD_ACTIVE_MSGS:
                continue       # No active dashboards open — nothing to refresh

            # ── Step 2: Fetch fresh broadcasts and rebuild every open dashboard ─
            all_broadcasts = _fetch_deduplicated_broadcasts()
            total_slides   = len(_build_ann_slides(all_broadcasts))

            for chat_id, sess in list(_DASHBOARD_ACTIVE_MSGS.items()):
                try:
                    uid          = sess["user_id"]
                    page         = (sess["page"] % total_slides) if total_slides else 0
                    user_name    = sess.get("user_name", "User")
                    member_since = sess.get("member_since", "Unknown")

                    msa_id         = get_user_msa_id(uid)
                    display_msa_id = msa_id.replace("+", "") if msa_id else "Not Assigned"
                    msa_credits    = _get_msa_credits(uid)

                    # ── Build announcement text for this user's current page ────
                    ann_text       = _build_ann_page(all_broadcasts, page)
                    dashboard_text = _build_dashboard_text(
                        user_name, display_msa_id, member_since, ann_text, None, msa_credits
                    )
                    # Hard cap: trim announcement if dashboard exceeds Telegram limit
                    if len(dashboard_text) > _DASH_CHAR_LIMIT:
                        excess = len(dashboard_text) - _DASH_CHAR_LIMIT + 5
                        ann_text = ann_text[:-excess].rsplit(" ", 1)[0] + "\u2026"
                        dashboard_text = _build_dashboard_text(
                            user_name, display_msa_id, member_since, ann_text, None, msa_credits
                        )

                    # ── Build inline keyboard (PREV / page counter / NEXT) ─────
                    ann_kb = _build_ann_nav_kb(uid, page, total_slides)

                    # ── Push the refreshed card to Telegram ───────────────────
                    await bot.edit_message_text(
                        chat_id      = chat_id,
                        message_id   = sess["message_id"],
                        text         = dashboard_text,
                        reply_markup = ann_kb,
                        parse_mode   = ParseMode.MARKDOWN,
                    )
                    _DASHBOARD_ACTIVE_MSGS[chat_id]["page"] = page   # keep page in sync

                except Exception as upd_err:
                    err_str = str(upd_err).lower()
                    if "message is not modified" in err_str:
                        pass   # already current — silently skip
                    elif any(k in err_str for k in (
                        "message to edit not found", "bot was kicked",
                        "chat not found", "user is deactivated",
                    )):
                        _DASHBOARD_ACTIVE_MSGS.pop(chat_id, None)  # stale session — remove
                    # Other transient errors: keep session alive, retry next cycle

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.debug(f"broadcast_live_sync error: {e}")
