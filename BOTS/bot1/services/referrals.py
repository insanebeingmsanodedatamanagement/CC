"""Bot 1 module: `bot1.services.referrals`."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.enums import ParseMode
import asyncio
import os
from datetime import timedelta

from bot1.config import EFFECT_CONFETTI, EFFECT_FIRE, INSTAGRAM_LINK, _escape_md, bot, logger, now_local, safe_format_date, safe_parse_dt, safe_send_with_effect
from bot1.database import col_msa_credits, col_referrals, col_rewards, col_user_verification, db
from bot1.middlewares.terminal_log import log_to_terminal
from bot1.services.credits import _award_msa_credits, _check_leaderboard_shifts, get_economy_settings

async def _get_referral_reward_text(referrer_id: int):
    """Pick a random reward from bot3_rewards pool, utilizing psychological distance from entry point."""
    try:
        import secrets as _secrets
        import re
        
        # 1. Fetch user profile
        user_doc = col_user_verification.find_one(
            {"user_id": referrer_id}, 
            {"received_referral_rewards": 1, "entry_item_code": 1}
        )
        received_ids = (user_doc or {}).get("received_referral_rewards", [])
        raw_code = (user_doc or {}).get("entry_item_code", "")
        
        # Extract numeric index from their original hook (e.g. "PF7" -> 7, "CC4" -> 4)
        m = re.search(r"(\d+)", str(raw_code))
        origin_idx = int(m.group(1)) if m else 0
        
        # 2. Find available rewards NOT in the received list
        available_rewards = list(col_rewards.find(
            {"_id": {"$nin": received_ids}}, 
            {"content": 1, "_id": 1, "rw_number": 1}
        ))
        
        # 3. CYCLE RESTART: If they've exhausted the entire pool of 20+ rewards,
        #    wipe their history cleanly and restart the cycle.
        if not available_rewards:
            col_user_verification.update_one(
                {"user_id": referrer_id},
                {"$set": {"received_referral_rewards": []}}
            )
            available_rewards = list(col_rewards.find({}, {"content": 1, "_id": 1, "rw_number": 1}))
            
        if not available_rewards:
            return "", None
            
        # 4. PSYCHOLOGICAL DISTANCE PICKING:
        # Sort rewards so we know which are "early" vs "late" in the system
        available_rewards.sort(key=lambda x: x.get("rw_number", 0))
        midpoint = max(1, len(available_rewards) // 2)
        
        if origin_idx > 4:
            # User came for a later file (e.g. PDF 7) -> heavily weight EARLY rewards (far away)
            weighted = available_rewards[:midpoint] * 3 + available_rewards[midpoint:]
        elif origin_idx > 0 and origin_idx <= 4:
            # User came for an early file (e.g. PDF 1) -> heavily weight LATER rewards (far away)
            weighted = available_rewards[:midpoint] + available_rewards[midpoint:] * 3
        else:
            # Unknown or no specific origin -> standard random
            weighted = available_rewards
            
        chosen = weighted[_secrets.randbelow(len(weighted))]
        return chosen.get("content", ""), chosen.get("_id")
    except Exception as _e:
        logger.warning(f"[REFERRAL] Could not fetch reward: {_e}")
        return "", None


_REFERRAL_TIERS = [
    {"count": 1,  "tier": "starter", "badge": "🌟 Starter Connector",
     "unlock": "Your first confirmed referral — a random exclusive reward from the vault drop pool."},
    {"count": 3,  "tier": "silver", "badge": "🥈 Silver Networker",
     "unlock": "Exclusive Strategy PDF — the same playbook our top earners used. Plus a shoutout if you want one."},
    {"count": 7,  "tier": "gold",   "badge": "🥇 Gold Builder",
     "unlock": "Gold Builder drop — private automation content + inner-circle recognition."},
]


async def _check_and_fire_referral_tier(referrer_id: int, referrer_name: str, confirmed_count: int) -> None:
    """DB-dedup tier milestone checker. Fires unlock message when a tier is crossed for the first time."""
    try:
        for tier in _REFERRAL_TIERS:
            if confirmed_count < tier["count"]:
                continue
            # Atomic once-only claim — concurrent confirmations can't both announce a tier
            claimed = col_user_verification.update_one(
                {"user_id": referrer_id, "referral_tier_fired": {"$ne": tier["tier"]}},
                {"$addToSet": {"referral_tier_fired": tier["tier"]},
                 "$set": {"referral_tier": tier["tier"], "referral_tier_badge": tier["badge"]}}
            ).modified_count == 1
            if claimed:
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🏆 VIEW MY REFERRAL HUB", callback_data="ref_page_1")],
                ])
                await bot.send_message(
                    referrer_id,
                    f"🚀 *{_escape_md(referrer_name)}, you just unlocked a milestone!*\n\n"
                    f"*{tier['badge']}* is yours — you've hit *{tier['count']} confirmed referral{'s' if tier['count'] != 1 else ''}.*\n\n"
                    f"*What's been unlocked for you:*\n▸ {tier['unlock']}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"🎖 Your badge *{tier['badge']}* is now live on your profile.\n"
                    f"The referral leaderboard is watching — keep going.\n\n"
                    f"_Every person you bring in changes their trajectory. That's real impact._",
                    reply_markup=kb,
                    parse_mode=ParseMode.MARKDOWN
                )
                log_to_terminal("TIER_UNLOCK", referrer_id, f"Tier '{tier['tier']}' at {confirmed_count} refs", referrer_name)
                # ── Feature #4-adjacent: notify owner of milestone hit ───────
                try:
                    owner_id = int(os.getenv("OWNER_ID", 0))
                    if owner_id:
                        await bot.send_message(
                            owner_id,
                            f"🏆 <b>Referral Tier Unlocked!</b>\n"
                            f"👤 <b>{referrer_name}</b> (ID: <code>{referrer_id}</code>)\n"
                            f"🎖 Tier: <b>{tier['badge']}</b>\n"
                            f"📊 Referrals: <b>{confirmed_count}</b>",
                            parse_mode="HTML"
                        )
                except Exception:
                    pass
                await asyncio.sleep(0.5)
    except Exception as _te:
        logger.warning(f"[REFERRAL TIER] {referrer_id}: {_te}")


def _build_leaderboard_text() -> str:
    """Build all-time top-5 leaderboard by MSA Credits SPENT with real names."""
    pipeline = [
        {"$unwind": "$ledger"},
        {"$match": {"ledger.reason": {"$regex": "^Purchase:"}}},
        {"$group": {
            "_id": "$user_id",
            "spent": {"$sum": {"$multiply": ["$ledger.pts", -1]}},
            "last_purchase_time": {"$max": "$ledger.at"}
        }},
        {"$sort": {"spent": -1, "last_purchase_time": 1}},
        {"$limit": 5}
    ]
    rows = list(col_msa_credits.aggregate(pipeline))

    if not rows or all(r.get("spent", 0) == 0 for r in rows):
        return (
            "🏆 *MSA NODE — Top 5 Spenders*\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "_The board is currently empty._\n\n"
            "Be the first. Claim IG Bounties and buy rewards to get on the board."
        )

    rank_labels = ["🥇 GOLD", "🥈 SILVER", "🥉 BRONZE", "4️⃣", "5️⃣"]
    divider = "━━━━━━━━━━━━━━━━━━━━━━━"
    board_lines = []

    for idx, row in enumerate(rows):
        uid  = row["_id"]

        fname = None
        v_doc = col_user_verification.find_one({"user_id": uid}, {"first_name": 1})
        if v_doc:
            fname = v_doc.get("first_name")
        if not fname:
            t_doc = db["bot2_user_tracking"].find_one({"user_id": uid}, {"name": 1, "first_name": 1})
            fname = (t_doc or {}).get("name") or (t_doc or {}).get("first_name")
        if not fname:
            fname = f"Agent {str(uid)[-4:]}"

        label = rank_labels[idx] if idx < len(rank_labels) else f"{idx+1}."
        board_lines.append(f"  {label}  *{_escape_md(fname)}*")

    return (
        f"🏆 *MSA NODE — Top 5 Elite Spenders*\n\n"
        f"{divider}\n\n"
        + "\n".join(board_lines)
        + f"\n\n{divider}\n\n"
        f"🎯 *Top spenders earn exclusive vault badges.*\n"
        f"The more you unlock, the higher you climb.\n\n"
        "_Tap 🛍️ REWARD STORE to spend your balance._"
    )


async def deliver_referral_reward(referrer_id: int, referred_name: str, referred_id: int) -> None:
    """
    Delivers MSA Credits to BOTH the referrer and the referred user.
    Non-blocking — called as asyncio.create_task from confirm_referral.
    """
    try:
        referrer_doc = col_user_verification.find_one({"user_id": referrer_id}, {"first_name": 1})
        referrer_name = (referrer_doc or {}).get("first_name") or "Agent"
        confirmed_count = col_referrals.count_documents({"referrer_id": referrer_id, "status": "confirmed"})

        settings = get_economy_settings()
        ref_pts = settings["referral_pts"]
        bonus_pts = settings["referred_bonus"]

        await asyncio.sleep(2)  # Let vault welcome settle first

        # 1. Award Referrer
        ref_balance = _award_msa_credits(referrer_id, ref_pts, f"Referral confirmed \u2014 {referred_name}")
        try:
            await safe_send_with_effect(
                bot,
                referrer_id,
                f"⚡ *{_escape_md(referrer_name)}, your referral just unlocked!*\n\n"
                f"*{_escape_md(referred_name)}* joined the MSA Vault through your link.\n"
                f"You've now referred *{confirmed_count} person{'s' if confirmed_count != 1 else ''}* total.\n\n"
                f"🛍️ *+{ref_pts} MSA Credits* added to your balance!\n"
                f"💳 New balance: `{ref_balance} MSA Credits`\n\n"
                f"_Tap 🛍️ REWARD STORE in the menu to see your balance and the Vault Shop._",
                effect_id=EFFECT_FIRE,
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception: pass

        # 2. Award Referred User
        new_balance = _award_msa_credits(referred_id, bonus_pts, f"Joined via referral \u2014 {referrer_name}")
        try:
            await safe_send_with_effect(
                bot,
                referred_id,
                f"🎁 *BONUS UNLOCKED*\n\n"
                f"Because you joined the Vault using *{_escape_md(referrer_name)}*'s invite link, you've received a starter bonus:\n\n"
                f"🛍️ *+{bonus_pts} MSA Credits*\n"
                f"💳 Current balance: `{new_balance} MSA Credits`\n\n"
                "You can use these credits in the Vault Shop to unlock exclusive tools. "
                "Earn more by inviting others or claiming IG Bounties.",
                effect_id=EFFECT_CONFETTI,
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception: pass

        # 3. Live Leaderboard Badge Shift
        asyncio.create_task(_check_leaderboard_shifts(), name=f"lb_shift_{referrer_id}")

        log_to_terminal("REFERRAL_REWARD", referrer_id, f"Reward delivered for referring {referred_name}", referrer_name)
        logger.info(f"[REFERRAL] Dual reward delivered: +{ref_pts} to {referrer_id}, +{bonus_pts} to {referred_id}")
    except Exception as _rr:
        logger.warning(f"[REFERRAL] deliver_referral_reward failed for {referrer_id}: {_rr}")


REFERRAL_HOLD_HOURS = 48   # Referred user must stay this long before referrer earns credits


async def confirm_referral(referred_id: int, referred_name: str) -> None:
    """
    Called inside handle_vault_join. Schedules a 48h delayed payout instead of
    awarding credits instantly.
    • Enforces: one referral payout per referrer per 24 hours (strict cooldown).
    • If a referrer already has a 'holding' referral created within last 24h, the
      new referral is registered as 'pending' only (no hold scheduled yet).
    """
    try:
        ref_doc = col_referrals.find_one({"referred_id": referred_id, "status": "pending"})
        if not ref_doc:
            return   # No pending referral for this user

        referrer_id = ref_doc["referrer_id"]

        # ⏰ 24h cooldown: check last holding created for this referrer
        cooldown_cutoff = now_local() - timedelta(hours=24)
        recent_hold = col_referrals.find_one({
            "referrer_id": referrer_id,
            "status":      {"$in": ["holding", "confirmed"]},
            "confirmed_at": {"$gte": cooldown_cutoff}
        })
        if recent_hold:
            # Cooldown active — leave as pending, will be promoted next cycle
            conf_at = safe_parse_dt(recent_hold.get("confirmed_at")) or now_local()
            next_slot = conf_at + timedelta(hours=24)
            next_fmt  = safe_format_date(next_slot, "%b %d  %I:%M %p")
            logger.info(f"[REFERRAL] 24h cooldown active for referrer {referrer_id}. Next slot: {next_fmt}")
            try:
                await bot.send_message(
                    referrer_id,
                    f"\u23f3 *Referral Pending — Cooldown Active*\n\n"
                    f"*{_escape_md(referred_name)}* joined the Vault through your link.\n"
                    f"You may only earn one referral payout per 24 hours.\n\n"
                    f"\U0001f4c5 Next referral slot opens: *{_escape_md(next_fmt)}*\n"
                    "_They must still be in the Vault when your cooldown clears._",
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception: pass
            return

        # No cooldown — activate 48h hold
        payout_due = now_local() + timedelta(hours=REFERRAL_HOLD_HOURS)
        if col_referrals.update_one(
            {"_id": ref_doc["_id"], "status": "pending"},
            {"$set": {
                "status":        "holding",
                "confirmed_at":  now_local(),
                "payout_due_at": payout_due,
            }}
        ).modified_count == 0:
            return  # Concurrent join event already activated this hold
        logger.info(f"[REFERRAL] Holding 48h: {referred_id} -> referrer {referrer_id} | due {payout_due}")
        try:
            referrer_doc  = col_user_verification.find_one({"user_id": referrer_id}, {"first_name": 1})
            referrer_name = (referrer_doc or {}).get("first_name") or "Agent"
            due_fmt       = payout_due.strftime("%b %d  %I:%M %p")
            await bot.send_message(
                referrer_id,
                f"\u23f3 *{_escape_md(referrer_name)}, referral registered!*\n\n"
                f"*{_escape_md(referred_name)}* just joined the Vault through your link.\n\n"
                f"\U0001f512 *48-hour hold active* — credits confirmed if they stay.\n"
                f"\U0001f4c5 Payout due: *{_escape_md(due_fmt)}*\n\n"
                "_If they leave before the hold expires, no credits are awarded._",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception: pass
        # — Notify Person B (Referred User) —
        try:
            settings  = get_economy_settings()
            bonus_pts = settings["referred_bonus"]
            await bot.send_message(
                referred_id,
                f"\u23f3 *Referral Bonus Incoming, {_escape_md(referred_name)}!*\n\n"
                f"You joined the Vault via *{_escape_md(referrer_name)}*'s invite link.\n\n"
                f"\U0001f512 *+{bonus_pts} MSA Credits* will be deposited to your account in *48 hours* \u2014 as long as you stay in the Vault.\n"
                f"\U0001f4c5 Payout due: *{_escape_md(due_fmt)}*\n\n"
                "_Stay in the Vault and the credits will land automatically. No action needed._",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception: pass
    except Exception as _ce:
        logger.warning(f"[REFERRAL] confirm_referral failed for {referred_id}: {_ce}")


async def _clawback_referral_credits(leaving_user_id: int, leaving_user_name: str) -> None:
    """
    Called when a user leaves the vault.
    • HOLDING referrals (48h not yet passed): cancelled silently (no credits to claw back).
    • CONFIRMED referrals (credits already paid): NO clawback. Just notify Person A. Credits are permanent.
    There is no debt system for referrals.
    """
    try:
        # 1. Cancel HOLDING referral (left before 48h — no credits were ever sent)
        cancelled = col_referrals.find_one_and_update(
            {"referred_id": leaving_user_id, "status": "holding"},
            {"$set": {"status": "cancelled", "cancelled_at": now_local()}},
            return_document=True
        )
        if cancelled:
            referrer_id = cancelled["referrer_id"]
            logger.info(f"[REFERRAL] Cancelled holding: {leaving_user_id} left before 48h")
            try:
                await bot.send_message(
                    referrer_id,
                    f"\u274c *Referral Cancelled*\n\n"
                    f"*{_escape_md(leaving_user_name)}* left the Vault before the 48-hour hold expired.\n"
                    "No credits were awarded for this referral.",
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception: pass
            
            try:
                await bot.send_message(
                    leaving_user_id,
                    "⚠️ *Vault Access Revoked*\n\n"
                    "You have left the MSA NODE Vault.\n"
                    "Because of this, you are no longer eligible to receive any referral rewards or store benefits.\n\n"
                    "_Rejoin the Vault to restore your access._",
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception: pass
            
            return   # No credits to claw back

        # 2. CONFIRMED referral — credits were already paid, NO clawback
        confirmed = col_referrals.find_one_and_update(
            {"referred_id": leaving_user_id, "status": "confirmed"},
            {"$set": {"status": "left_after_confirmed", "left_at": now_local()}},
            return_document=True
        )
        if not confirmed:
            return   # No referral record — nothing to do

        referrer_id = confirmed["referrer_id"]
        logger.info(f"[REFERRAL] {leaving_user_id} left after confirmed payout. No clawback — credits are permanent.")

        try:
            referrer_doc  = col_user_verification.find_one({"user_id": referrer_id}, {"first_name": 1})
            referrer_name = (referrer_doc or {}).get("first_name") or "Agent"
            await bot.send_message(
                referrer_id,
                f"\u2139\ufe0f *Referral Update — {_escape_md(referrer_name)}*\n\n"
                f"*{_escape_md(leaving_user_name)}* has left the Vault.\n"
                f"Their referral period was already confirmed, so *your credits remain yours.*\n\n"
                "_Keep sharing your link to earn more referral rewards._",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception: pass

        try:
            await bot.send_message(
                leaving_user_id,
                "⚠️ *Vault Access Revoked*\n\n"
                "You have left the MSA NODE Vault.\n"
                "Because of this, you are no longer eligible to receive any referral rewards or store benefits.\n\n"
                "_Rejoin the Vault to restore your access._",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception: pass

    except Exception as _cb_err:
        logger.warning(f"[REFERRAL] _clawback_referral_credits failed for {leaving_user_id}: {_cb_err}")


def build_referral_invite_copy(referral_link: str, bonus_pts: int) -> tuple[str, str]:
    """Return (short_share_text, full_invite_text_with_link) crafted to feel genuinely helpful."""
    share_msg = (
        f"Thought this might save you a ton of time — it's a free vault of practical AI workflows & step-by-step guides I've been using.\n\n"
        f"Use my invite link so you start with +{bonus_pts} free credits too:"
    )
    return share_msg, f"{share_msg}\n{referral_link}"


def _build_referral_hub_text(user_id: int, name: str, referral_link: str, page: int = 1):
    PAGE_SIZE_CONFIRMED = 10
    PAGE_SIZE_PENDING = 5
    
    confirmed_total = col_referrals.count_documents({"referrer_id": user_id, "status": "confirmed"})
    # "holding" = joined, inside the 48h payout hold — still pending from the user's view
    pending_total   = col_referrals.count_documents({"referrer_id": user_id, "status": {"$in": ["pending", "holding"]}})
    
    # Calculate pages based on confirmed (or pending if more)
    import math
    total_pages_conf = math.ceil(confirmed_total / PAGE_SIZE_CONFIRMED) if confirmed_total > 0 else 1
    total_pages_pend = math.ceil(pending_total / PAGE_SIZE_PENDING) if pending_total > 0 else 1
    total_pages = max(total_pages_conf, total_pages_pend, 1)
    
    if page > total_pages:
        page = total_pages
    
    confirmed_docs = list(col_referrals.find(
        {"referrer_id": user_id, "status": "confirmed"},
        {"referred_id": 1, "confirmed_at": 1}
    ).sort("confirmed_at", -1).skip((page - 1) * PAGE_SIZE_CONFIRMED).limit(PAGE_SIZE_CONFIRMED))
    
    pending_docs = list(col_referrals.find(
        {"referrer_id": user_id, "status": {"$in": ["pending", "holding"]}},
        {"referred_id": 1, "started_at": 1, "status": 1}
    ).sort("started_at", -1).skip((page - 1) * PAGE_SIZE_PENDING).limit(PAGE_SIZE_PENDING))

    # Build confirmed list with names
    confirmed_lines = []
    for doc in confirmed_docs:
        ref_rec = col_user_verification.find_one({"user_id": doc["referred_id"]}, {"first_name": 1})
        ref_name = (ref_rec or {}).get("first_name")
        if not ref_name:
            track_rec = db["bot2_user_tracking"].find_one({"user_id": doc["referred_id"]}, {"name": 1})
            ref_name = (track_rec or {}).get("name")
            
        if ref_name:
            parts = ref_name.strip().split()
            display_name = f"{parts[0]} {parts[-1][0]}." if len(parts) > 1 else parts[0]
        else:
            display_name = f"Agent {str(doc['referred_id'])[-4:]}"
            
        ts = doc.get("confirmed_at")
        ts_str = ts.strftime("%b %d") if hasattr(ts, 'strftime') else ""
        confirmed_lines.append(f"   ✅ *{_escape_md(display_name)}* — {ts_str}")

    # Build pending list
    pending_lines = []
    for doc in pending_docs:
        ref_rec = col_user_verification.find_one({"user_id": doc["referred_id"]}, {"first_name": 1})
        ref_name = (ref_rec or {}).get("first_name")
        if not ref_name:
            track_rec = db["bot2_user_tracking"].find_one({"user_id": doc["referred_id"]}, {"name": 1})
            ref_name = (track_rec or {}).get("name")
            
        if ref_name:
            parts = ref_name.strip().split()
            display_name = f"{parts[0]} {parts[-1][0]}." if len(parts) > 1 else parts[0]
        else:
            display_name = f"Agent {str(doc['referred_id'])[-4:]}"

        ts = doc.get("started_at")
        ts_str = ts.strftime("%b %d") if hasattr(ts, 'strftime') else ""
        _label = "48h hold" if doc.get("status") == "holding" else "pending"
        pending_lines.append(f"   ⏳ *{_escape_md(display_name)}* — {ts_str} ({_label})")

    confirmed_section = "\n".join(confirmed_lines) if confirmed_lines else "   _No confirmed referrals yet._"
    pending_section   = "\n".join(pending_lines)   if pending_lines   else "   _No pending referrals._"

    page_indicator = f" (Page {page}/{total_pages})" if total_pages > 1 else ""

    settings = get_economy_settings()
    ref_pts = settings["referral_pts"]
    bonus_pts = settings["referred_bonus"]

    text = (
        f"🤝 *{_escape_md(name)} — Your Referral Hub*\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔗 *Your Permanent Referral Link:*\n"
        f"`{referral_link}`\n"
        f"_(Tap to copy · Share on YouTube, Instagram, WhatsApp — anywhere)_\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 *Your Live Stats:*\n"
        f"   ✅ Confirmed: *{confirmed_total}* | ⏳ Pending: *{pending_total}*\n\n"
        f"📋 *Confirmed Referrals{page_indicator}:*\n{confirmed_section}\n\n"
        f"⏳ *Pending{page_indicator}:*\n{pending_section}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🛍️ *MSA Credits Economy:*\n"
        f"   🤝 *+{ref_pts} Credits* for every person who joins using your link.\n"
        f"   🎁 Your friends get *+{bonus_pts} Credits* as a starter bonus.\n\n"
        "_Use your MSA Credits in the Vault Shop to unlock exclusive tools and bypass the grind._"
    )
    
    # Character limit safety (Telegram max is 4096)
    if len(text) > 4000:
        text = text[:3997] + "..."

    # Keyboard with 1-Tap Share (Telegram + WhatsApp + Universal Tap-to-Copy), Pagination, Refresh and Leaderboard access
    from urllib.parse import quote
    share_msg, full_invite_text = build_referral_invite_copy(referral_link, bonus_pts)
    tg_share_url = f"https://t.me/share/url?url={quote(referral_link, safe='')}&text={quote(share_msg, safe='')}"
    wa_share_url = f"https://wa.me/?text={quote(full_invite_text, safe='')}"

    rows = [
        [
            InlineKeyboardButton(text="📤 Telegram", url=tg_share_url),
            InlineKeyboardButton(text="💬 WhatsApp", url=wa_share_url),
        ],
        [
            InlineKeyboardButton(text="📋 Copy Invite Message", callback_data="ref_copy_invite"),
        ],
    ]

    # 1. Pagination Row (only if multiple pages)
    if total_pages > 1:
        p_buttons = []
        if page > 1:
            p_buttons.append(InlineKeyboardButton(text="◀ Prev", callback_data=f"ref_page_{page-1}"))
        p_buttons.append(InlineKeyboardButton(text=f"{page}/{total_pages}", callback_data="ref_noop"))
        if page < total_pages:
            p_buttons.append(InlineKeyboardButton(text="Next ▶", callback_data=f"ref_page_{page+1}"))
        rows.append(p_buttons)

    # 2. Refresh + Leaderboard Row
    rows.append([InlineKeyboardButton(text="🔄 Refresh Stats", callback_data=f"ref_page_{page}")])
    rows.append([
        InlineKeyboardButton(text="🏆 Leaderboard (Top 5)", callback_data="show_leaderboard"),
    ])
    rows.append([
        InlineKeyboardButton(text="📸 Earn MSA Credits on IG", url=INSTAGRAM_LINK),
    ])

    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    return text, markup
