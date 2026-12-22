"""Bot 1 module: `bot1.schedulers.engagement`."""
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
from pymongo.errors import DuplicateKeyError
import asyncio
from datetime import datetime
import html
from datetime import timedelta

from bot1.config import TZ, _escape_md, bot, logger, normalize_local_dt, now_local
from bot1.database import col_banned_users, col_msa_credits, col_msa_ids, col_referrals, col_reviews, col_store_items, col_user_verification, db
from bot1.middlewares.terminal_log import log_to_terminal
from bot1.services.content_delivery import get_vault_member_count_async
from bot1.services.audience import is_banned
from bot1.services.credits import _CREDITS_LEDGER_MAX, _award_msa_credits, get_economy_settings

async def credit_expiry_warning_scheduler():
    """
    Runs every 24 hours.
    - At 150 days since last_earned_at → warn user credits will expire in 30 days.
    - At 180 days since last_earned_at → notify user credits have expired, zero balance.
    Dedup: stamps credit_expiry_warned / credit_expiry_notified to never re-fire.
    Only fires for users with balance > 0.
    """
    while True:
        try:
            if is_quiet_hours():
                await asyncio.sleep(1800)  # notices never go out at night; retry in 30 min
                continue
            now = now_local()
            warn_cutoff   = now - timedelta(days=150)
            expire_cutoff = now - timedelta(days=180)

            # ── EXPIRY: 180+ days inactive with balance > 0 ──────────────────
            expired_docs = list(col_msa_credits.find({
                "last_earned_at": {"$lte": expire_cutoff},
                "balance":        {"$gt": 0},
                "credit_expiry_notified": {"$ne": True},
            }, {"user_id": 1, "balance": 1}))

            for doc in expired_docs:
                uid, bal = doc["user_id"], doc.get("balance", 0)
                try:
                    # Zero out balance + stamp flag — guarded so credits earned since the
                    # scan (last_earned_at moved forward) are never wiped.
                    _res = col_msa_credits.update_one(
                        {"user_id": uid, "last_earned_at": {"$lte": expire_cutoff}, "balance": {"$gt": 0}},
                        {
                            "$set":  {"balance": 0, "credit_expiry_notified": True,
                                      "credit_expiry_warned": True},
                            "$push": {"ledger": {"$each": [{"pts": -bal, "reason": "Credits expired (180 days inactive)", "at": now}], "$slice": -_CREDITS_LEDGER_MAX}}
                        }
                    )
                    if _res.modified_count == 0:
                        continue  # user earned/spent in the meantime — nothing to expire
                    await bot.send_message(
                        uid,
                        f"⏰ <b>Your MSA Credits Have Expired</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"Your <b>{bal} MSA Credits</b> have been zeroed because your "
                        f"account was inactive for 180 days.\n\n"
                        f"💡 <b>Earn new credits by:</b>\n"
                        f"  • Confirming referrals\n"
                        f"  • Clicking content links\n"
                        f"  • Re-joining the Vault\n\n"
                        "Start fresh — open the bot to get back on track!",
                        parse_mode="HTML"
                    )
                    log_to_terminal("CREDIT_EXPIRED", uid, f"Zeroed {bal} credits (180d inactive)")
                    await asyncio.sleep(0.3)
                except Exception as _ex:
                    logger.warning(f"[CREDIT_EXPIRY] Expire notify failed for {uid}: {_ex}")

            # ── WARNING: 150-179 days inactive with balance > 0 ──────────────
            warn_docs = list(col_msa_credits.find({
                "last_earned_at":       {"$lte": warn_cutoff, "$gt": expire_cutoff},
                "balance":              {"$gt": 0},
                "credit_expiry_warned": {"$ne": True},
            }, {"user_id": 1, "balance": 1}))

            for doc in warn_docs:
                uid, bal = doc["user_id"], doc.get("balance", 0)
                try:
                    col_msa_credits.update_one(
                        {"user_id": uid},
                        {"$set": {"credit_expiry_warned": True}}
                    )
                    await bot.send_message(
                        uid,
                        f"⚠️ <b>Credit Expiry Warning</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"You have <b>{bal} MSA Credits</b> that will expire in "
                        f"<b>~30 days</b> if your account stays inactive.\n\n"
                        f"💡 <b>Use them before they're gone:</b>\n"
                        f"  • Open the <b>🏪 REWARD STORE</b>\n"
                        f"  • Refer someone to earn more\n"
                        f"  • Click any content link\n\n"
                        f"Don't let your credits go to waste!",
                        parse_mode="HTML"
                    )
                    log_to_terminal("CREDIT_WARN", uid, f"Warned {bal} credits expire in ~30d")
                    await asyncio.sleep(0.3)
                except Exception as _wx:
                    logger.warning(f"[CREDIT_EXPIRY] Warn failed for {uid}: {_wx}")

            logger.info(f"[CREDIT_EXPIRY] Ran: {len(expired_docs)} expired, {len(warn_docs)} warned")

        except asyncio.CancelledError:
            break
        except Exception as _se:
            logger.error(f"[CREDIT_EXPIRY] Scheduler error: {_se}")

        await asyncio.sleep(24 * 3600)  # Run once every 24 hours


_UNIVERSAL_NUDGE_COOLDOWN_SECS = 48 * 3600       # 48 hours between ANY automated nudge


_CREDIT_BALANCE_PROMO_COOLDOWN_SECS = 120 * 3600  # 120 hours (5 days) between credit balance reminders


def is_quiet_hours() -> bool:
    """Return True if current local time is in quiet hours window (22:00 - 08:30 IST).
    Prevents non-urgent promotional and nudge notifications from disturbing users at night.
    """
    now = datetime.now(TZ)
    hour = now.hour
    minute = now.minute
    if hour >= 22 or hour < 8 or (hour == 8 and minute < 30):
        return True
    return False


async def _can_send_auto_msg(uid: int, nudge_type: str = "general", min_type_hours: float = 48.0) -> bool:
    """
    Return True if user is eligible to receive an automated nudge.
    Checks:
    1. Quiet Hours (22:00 - 08:30 IST) -> Strictly blocked.
    2. User ban / suspension -> Blocked.
    3. Global Cooldown (at least 48h since ANY automated nudge).
    4. Type-Specific Cooldown (e.g. 120h for credit balance promo).
    """
    if is_quiet_hours():
        return False
    import time as _t
    
    # Check if banned
    ban_doc = col_banned_users.find_one({"user_id": uid, "scope": {"$ne": "bot2"}})
    if ban_doc:
        return False

    doc = col_user_verification.find_one(
        {"user_id": uid},
        {"last_auto_promo_at": 1, "nudge_history": 1, "bot_unreachable": 1, "vault_joined": 1}
    )
    if not doc or doc.get("bot_unreachable"):
        return False

    # All stored stamps are naive *local* datetimes (now_local()). Compare them against
    # now_local() — NOT time.time() — otherwise naive values are read as server-local
    # time and every cooldown drifts by the server/IST offset (5.5h on a UTC host).
    now_dt = now_local()

    def _elapsed_secs(stamp) -> float | None:
        if isinstance(stamp, (int, float)):  # legacy epoch-seconds values
            return _t.time() - float(stamp)
        dt = normalize_local_dt(stamp)
        return (now_dt - dt).total_seconds() if dt else None

    # 1. Global Inter-Nudge Cooldown (Universal 48 hours)
    elapsed = _elapsed_secs(doc.get("last_auto_promo_at"))
    if elapsed is not None and elapsed < _UNIVERSAL_NUDGE_COOLDOWN_SECS:
        return False

    # 2. Type-Specific Cooldown
    elapsed = _elapsed_secs((doc.get("nudge_history") or {}).get(nudge_type))
    if elapsed is not None and elapsed < (min_type_hours * 3600):
        return False

    return True


async def _stamp_auto_msg(uid: int, nudge_type: str = "general", extra_fields: dict = None):
    """
    Record that an auto-engagement message was sent to this user.
    Updates global last_auto_promo_at and type-specific history.
    """
    now = now_local()
    update_data = {
        "last_auto_promo_at": now,
        "last_nudge_type": nudge_type,
        f"nudge_history.{nudge_type}": now
    }
    if extra_fields:
        update_data.update(extra_fields)
    col_user_verification.update_one(
        {"user_id": uid},
        {"$set": update_data}
    )


async def store_promo_scheduler():
    """
    Runs every 12 hours (outside Quiet Hours).
    Finds vault members who have enough credits to afford an active store item
    and haven't received a credit balance promo in at least 5 days (120 hours),
    and haven't received ANY automated message in 48 hours.
    Sends at most 5 messages per run with proper delay between sends.
    """
    logger.info("[STORE_PROMO] Scheduler started with 120h balance-nudge cooldown & quiet hours guard")
    await asyncio.sleep(180)  # Let bot fully boot

    while True:
        try:
            # Skip if currently in quiet hours
            if is_quiet_hours():
                await asyncio.sleep(1800)  # Check every 30 mins
                continue

            items = list(col_store_items.find({"active": True}).sort("cost", 1))
            if not items:
                await asyncio.sleep(6 * 3600)
                continue

            cheapest_cost = items[0].get("cost", 0)
            if cheapest_cost <= 0:
                await asyncio.sleep(6 * 3600)
                continue

            candidates = list(col_msa_credits.find(
                {"balance": {"$gte": cheapest_cost}},
                {"user_id": 1, "balance": 1, "purchased_items": 1}
            ).limit(40))

            sent = 0
            for cred_doc in candidates:
                if sent >= 5:
                    break
                if is_quiet_hours():
                    break  # Stop immediately if quiet hours arrive

                uid = cred_doc["user_id"]
                balance = cred_doc.get("balance", 0)
                purchased = cred_doc.get("purchased_items", [])

                uv = col_user_verification.find_one(
                    {"user_id": uid},
                    {"vault_joined": 1, "bot_unreachable": 1, "first_name": 1,
                     "last_credit_promo_bal": 1, "nudge_history": 1}
                )
                if not uv or not uv.get("vault_joined") or uv.get("bot_unreachable"):
                    continue

                # Enforce 120-hour (5 days) cooldown for credit balance nudges
                # and 48-hour global inter-nudge gap
                if not await _can_send_auto_msg(uid, nudge_type="credit_balance_promo", min_type_hours=120.0):
                    continue

                # If balance is unchanged since the last credit promo, don't repeat the same number
                if uv.get("last_credit_promo_bal") == balance:
                    continue

                # Find best affordable unpurchased item
                best_item = None
                for item in items:
                    item_id = str(item.get("item_id", str(item.get("_id"))))
                    cost = item.get("cost", 0)
                    if cost <= balance and item_id not in purchased:
                        promo_key = f"store_promo_item_{item_id}"
                        if not uv.get(promo_key):
                            best_item = item
                            break

                if not best_item:
                    continue

                name = uv.get("first_name") or "Agent"
                item_name = best_item.get("name", "Exclusive Item")
                item_cost = best_item.get("cost", 0)
                item_id = str(best_item.get("item_id", str(best_item.get("_id"))))
                remaining = balance - item_cost

                try:
                    await bot.send_message(
                        uid,
                        f"🛍️ <b>{html.escape(name)}, you have enough credits!</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"💳 Your balance: <b>{balance} MSA Credits</b>\n\n"
                        f"🎁 Right now you can unlock:\n"
                        f"  <b>→ {html.escape(item_name)}</b> — costs <b>{item_cost} credits</b>\n\n"
                        f"After redeeming, you'd still have <b>{remaining} credits</b> left.\n\n"
                        f"📌 <i>Tap</i> <b>🛍️ REWARD STORE</b> <i>in your menu to claim it.</i>\n\n"
                        f"<i>Credits expire after 180 days of inactivity. Spend them when you're ready.</i>",
                        parse_mode="HTML"
                    )
                    await _stamp_auto_msg(
                        uid,
                        nudge_type="credit_balance_promo",
                        extra_fields={
                            f"store_promo_item_{item_id}": True,
                            "last_credit_promo_bal": balance
                        }
                    )
                    sent += 1
                    log_to_terminal("STORE_PROMO", uid, f"Promoted '{item_name}' (cost={item_cost}, bal={balance})")
                    await asyncio.sleep(1.5)  # Telegram-safe spacing between DMs
                except TelegramRetryAfter as tra:
                    logger.warning(f"[STORE_PROMO] Telegram FloodWait: sleeping {tra.retry_after}s")
                    await asyncio.sleep(tra.retry_after)
                except Exception as _e:
                    _e_str = str(_e).lower()
                    if "forbidden" in _e_str or "chat not found" in _e_str or "bot can't initiate" in _e_str or "blocked" in _e_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_e)[:200]}}
                        )

            if sent:
                logger.info(f"[STORE_PROMO] Sent {sent} well-spaced store promo messages this cycle")

        except asyncio.CancelledError:
            break
        except Exception as _se:
            logger.error(f"[STORE_PROMO] Scheduler error: {_se}")

        # Sleep for 12 hours between checks (guarantees no frequent repeats)
        await asyncio.sleep(12 * 3600)


async def referral_nudge_scheduler():
    """
    Every 24 hours: Find vault members with 0 referrals who joined 3+ days ago.
    Send them a single, friendly reminder that they can earn credits by referring.
    Fires at most ONCE per user lifetime (stamps referral_nudge_sent=True).
    """
    logger.info("[REFERRAL_NUDGE] Scheduler started")
    await asyncio.sleep(300)  # 5 min delay after boot

    while True:
        try:
            if is_quiet_hours():
                await asyncio.sleep(1800)
                continue

            cutoff = now_local() - timedelta(days=3)

            # Users who: are in vault, joined 3+ days ago, haven't been nudged
            candidates = list(col_user_verification.find(
                {
                    "vault_joined": True,
                    # vault_joined_at only exists for joins after this fix; older members
                    # fall back to their signup date so they are not excluded forever.
                    "$or": [
                        {"vault_joined_at": {"$lte": cutoff}},
                        {"vault_joined_at": {"$exists": False}, "first_start": {"$lte": cutoff}},
                    ],
                    "referral_nudge_sent": {"$ne": True},
                    "bot_unreachable": {"$ne": True},
                },
                {"user_id": 1, "first_name": 1}
            ).limit(30))

            # Filter to those with 0 confirmed referrals
            sent = 0
            settings = get_economy_settings()
            ref_pts = settings["referral_pts"]
            vault_count = await get_vault_member_count_async()

            for doc in candidates:
                if sent >= 8:
                    break
                if is_quiet_hours():
                    break

                uid = doc["user_id"]
                ref_count = col_referrals.count_documents({"referrer_id": uid})
                if ref_count > 0:
                    # Already referred someone — skip and mark
                    col_user_verification.update_one(
                        {"user_id": uid}, {"$set": {"referral_nudge_sent": True}}
                    )
                    continue

                # 48h global cooldown & 72h referral nudge cooldown
                if not await _can_send_auto_msg(uid, nudge_type="referral_nudge", min_type_hours=72.0):
                    continue

                name = doc.get("first_name") or "Agent"
                try:
                    await bot.send_message(
                        uid,
                        f"🤝 <b>{html.escape(name)} — Did you know?</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        "Every friend you bring into the Vault earns you "
                        f"<b>+{ref_pts} MSA Credits</b> — automatically.\n\n"
                        "No extra steps. They join through your link, stay 48 hours, "
                        f"and you get credited.\n\n"
                        f"📊 <b>{vault_count:,} members</b> are already here.\n"
                        f"Some of them got in through a friend's link — "
                        f"and that friend earned credits for it.\n\n"
                        f"📌 <i>Tap</i> <b>🤝 REFERRAL</b> <i>in your menu to get your invite link.</i>\n\n"
                        "<i>One share is all it takes.</i>",
                        parse_mode="HTML"
                    )
                    await _stamp_auto_msg(uid, nudge_type="referral_nudge", extra_fields={"referral_nudge_sent": True})
                    sent += 1
                    log_to_terminal("REFERRAL_NUDGE", uid, "First-time referral reminder sent")
                    await asyncio.sleep(1.2)
                except TelegramRetryAfter as tra:
                    logger.warning(f"[REFERRAL_NUDGE] Telegram FloodWait: sleeping {tra.retry_after}s")
                    await asyncio.sleep(tra.retry_after)
                except Exception as _e:
                    _e_str = str(_e).lower()
                    if "forbidden" in _e_str or "chat not found" in _e_str or "bot can't initiate" in _e_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_e)[:200]}}
                        )

            if sent:
                logger.info(f"[REFERRAL_NUDGE] Sent {sent} referral nudge messages")

        except asyncio.CancelledError:
            break
        except Exception as _se:
            logger.error(f"[REFERRAL_NUDGE] Scheduler error: {_se}")

        await asyncio.sleep(24 * 3600)  # Once every 24 hours


async def leaderboard_motivator_scheduler():
    """
    Weekly (Sunday ~20:00 UTC): Send a mini-leaderboard snippet to engaged members.
    Shows top 3 + user's own rank. Creates healthy competition and FOMO.
    Dedup: one message per user per week (tracked via leaderboard_last_week).
    """
    logger.info("[LEADERBOARD_MOTIVE] Scheduler started")
    await asyncio.sleep(600)  # 10 min delay after boot

    while True:
        try:
            now = now_local()
            # Wait until Sunday 20:00 UTC
            days_ahead = (6 - now.weekday()) % 7  # 6 = Sunday
            if days_ahead == 0 and now.hour >= 20:
                days_ahead = 7  # Already past Sunday 20:00, wait for next week
            target = now.replace(hour=20, minute=0, second=0, microsecond=0) + timedelta(days=days_ahead)
            wait_secs = (target - now).total_seconds()
            if wait_secs > 0:
                await asyncio.sleep(wait_secs)

            # ── Build top-5 leaderboard ───────────────────────────────────
            run_now = now_local()
            week_iso = run_now.isocalendar()[1]  # ISO week number

            top_pipeline = [
                {"$match": {"balance": {"$gt": 0}}},
                {"$sort": {"balance": -1}},
                {"$limit": 5}
            ]
            top_5 = list(col_msa_credits.aggregate(top_pipeline))
            if not top_5:
                logger.info("[LEADERBOARD_MOTIVE] No users with credits — skipping")
                await asyncio.sleep(3600)  # Re-check in 1 hour
                continue

            # Build top-5 text
            medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
            top_lines = []
            for i, entry in enumerate(top_5):
                t_uid = entry["user_id"]
                t_doc = col_user_verification.find_one({"user_id": t_uid}, {"first_name": 1})
                t_name = (t_doc or {}).get("first_name") or "Agent"
                badge = (t_doc or {}).get("referral_tier_badge", "")
                # NOTE: Credit balances intentionally hidden — show names/rank only (FOMO psychology)
                top_lines.append(f"  {medals[i]} <b>{html.escape(t_name)}</b>{' ' + badge if badge else ''} — #{i+1} this week")

            top_text = "\n".join(top_lines)

            # ── Send to engaged users ─────────────────────────────────────
            # Target: users with balance > 0 who haven't got this week's message
            recipients = list(col_msa_credits.find(
                {"balance": {"$gt": 0}},
                {"user_id": 1, "balance": 1}
            ).limit(100))

            sent = 0
            vault_count = await get_vault_member_count_async()

            for cred_doc in recipients:
                if sent >= 10:
                    break
                if is_quiet_hours():
                    break

                uid = cred_doc["user_id"]
                balance = cred_doc["balance"]

                uv = col_user_verification.find_one(
                    {"user_id": uid},
                    {"vault_joined": 1, "bot_unreachable": 1, "first_name": 1, "leaderboard_last_week": 1}
                )
                if not uv or not uv.get("vault_joined") or uv.get("bot_unreachable"):
                    continue

                # Already sent this week
                if uv.get("leaderboard_last_week") == week_iso:
                    continue

                # 48h global cooldown & 120h leaderboard motivator cooldown
                if not await _can_send_auto_msg(uid, nudge_type="leaderboard_motivator", min_type_hours=120.0):
                    continue

                name = uv.get("first_name") or "Agent"

                # Calculate user's rank
                rank = col_msa_credits.count_documents({"balance": {"$gt": balance}}) + 1

                # Find next person above them
                above = col_msa_credits.find_one(
                    {"balance": {"$gt": balance}},
                    {"balance": 1},
                    sort=[("balance", 1)]  # Closest person above
                )
                gap_text = ""
                if above:
                    gap = above["balance"] - balance
                    gap_text = f"\n\n📈 You're <b>{gap}</b> credits away from climbing one spot."

                try:
                    await bot.send_message(
                        uid,
                        f"🏆 <b>Weekly Leaderboard — {html.escape(name)}</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"<b>🔥 Top 5 This Week:</b>\n"
                        f"{top_text}\n\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"📊 <b>Your Vault Rank:</b> #{rank}\n"
                        f"{gap_text}\n\n"
                        f"👥 <b>{vault_count:,} members</b> in the vault.\n\n"
                        "<i>Earn more via referrals, link drops, and IG bounties.</i>",
                        parse_mode="HTML"
                    )
                    await _stamp_auto_msg(uid, nudge_type="leaderboard_motivator", extra_fields={"leaderboard_last_week": week_iso})
                    sent += 1
                    log_to_terminal("LEADERBOARD_MOTIVE", uid, f"Rank #{rank}, bal={balance}")
                    await asyncio.sleep(1.2)
                except TelegramRetryAfter as tra:
                    logger.warning(f"[LEADERBOARD_MOTIVE] Telegram FloodWait: sleeping {tra.retry_after}s")
                    await asyncio.sleep(tra.retry_after)
                except Exception as _e:
                    _e_str = str(_e).lower()
                    if "forbidden" in _e_str or "chat not found" in _e_str or "bot can't initiate" in _e_str:
                        col_user_verification.update_one(
                            {"user_id": uid},
                            {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_e)[:200]}}
                        )

            if sent:
                logger.info(f"[LEADERBOARD_MOTIVE] Sent {sent} weekly leaderboard messages (week {week_iso})")

        except asyncio.CancelledError:
            break
        except Exception as _se:
            logger.error(f"[LEADERBOARD_MOTIVE] Scheduler error: {_se}")

        await asyncio.sleep(3600)  # After run, sleep 1h before recalculating


_ANNIVERSARY_MILESTONES = [
    {
        "days":    30,
        "key":     "ann_1m",
        "label":   "1 Month",
        "emoji":   "🥉",
        "message": (
            "You've been in the Vault for <b>1 month</b> — and that's already more commitment "
            "than 90% of people who try. That matters.\n\n"
            "Keep building. The compounding starts here."
        ),
        "credits": 15,
    },
    {
        "days":    90,
        "key":     "ann_3m",
        "label":   "3 Months",
        "emoji":   "🥈",
        "message": (
            "<b>3 months in the Vault.</b> Quarter milestone — the point where most people "
            "either commit fully or drift. You're still here.\n\n"
            "That's a signal worth rewarding."
        ),
        "credits": 30,
    },
    {
        "days":    180,
        "key":     "ann_6m",
        "label":   "6 Months",
        "emoji":   "🥇",
        "message": (
            "<b>6 months. Half a year inside the Vault.</b>\n\n"
            "You're part of the core — the group that shows up consistently. "
            "That puts you in rare company. This bonus is a small recognition of that."
        ),
        "credits": 60,
    },
]


async def vault_anniversary_scheduler():
    """
    Runs every 6 hours.
    Finds vault members who have reached 1/3/6 month anniversaries since MSA ID allocation.
    Sends personalized DM + awards bonus credits. Fires exactly once per milestone (deduped).
    """
    while True:
        try:
            if is_quiet_hours():
                await asyncio.sleep(1800)
                continue
            now = now_local()
            for milestone in _ANNIVERSARY_MILESTONES:
                cutoff_date = now - timedelta(days=milestone["days"])
                key         = milestone["key"]

                # Find MSA IDs allocated on or before the cutoff (milestone day reached)
                # that haven't had this anniversary fired yet
                msa_docs = list(col_msa_ids.find(
                    {
                        "allocated_at":    {"$lte": cutoff_date},
                        f"anniversary.{key}": {"$exists": False},
                    },
                    {"user_id": 1, "msa_id": 1, "allocated_at": 1}
                ).limit(50))  # Process max 50 per run to avoid long blocks

                for msa in msa_docs:
                    uid    = msa["user_id"]
                    msa_id = msa.get("msa_id", "")
                    if is_banned(uid):
                        continue  # no anniversary bonus for banned users (re-checked next run)
                    # Only send to current vault members
                    uv = col_user_verification.find_one(
                        {"user_id": uid, "vault_joined": True},
                        {"first_name": 1}
                    )
                    if not uv:
                        # Mark so we skip non-members silently and don't re-check
                        col_msa_ids.update_one(
                            {"user_id": uid},
                            {"$set": {f"anniversary.{key}": False}}
                        )
                        continue

                    first_name = uv.get("first_name") or "Member"
                    credits    = milestone["credits"]

                    # Atomic claim first: a crash after paying can never pay twice
                    if col_msa_ids.update_one(
                        {"user_id": uid, f"anniversary.{key}": {"$exists": False}},
                        {"$set": {f"anniversary.{key}": True, f"anniversary.{key}_fired_at": now}}
                    ).modified_count == 0:
                        continue
                    try:
                        # Award bonus credits
                        new_bal = _award_msa_credits(uid, credits, f"Anniversary bonus — {milestone['label']}")

                        # Send anniversary DM
                        await bot.send_message(
                            uid,
                            f"{milestone['emoji']} <b>{html.escape(first_name)}, Happy {milestone['label']} Anniversary!</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"{milestone['message']}\n\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"🎁 <b>Anniversary Bonus:</b> +{credits} MSA Credits added to your account\n"
                            f"💳 <b>New Balance:</b> <code>{new_bal} MSA Credits</code>\n\n"
                            f"Your MSA ID: <code>{msa_id}</code>",
                            parse_mode="HTML"
                        )

                        log_to_terminal("ANNIVERSARY", uid, f"{milestone['label']} — +{credits} credits — {first_name}")
                        await asyncio.sleep(0.4)

                    except Exception as _dm_err:
                        # Credits are already in the account; only the DM failed — no retry/pay again
                        logger.warning(f"[ANNIVERSARY] DM failed for {uid}: {_dm_err}")

            logger.info("[ANNIVERSARY] Scheduler run complete")

        except asyncio.CancelledError:
            break
        except Exception as _ae:
            logger.error(f"[ANNIVERSARY] Scheduler error: {_ae}")

        await asyncio.sleep(6 * 3600)  # Run every 6 hours


_REVIEW_NUDGE_WAVES = [
    {"key": "review_nudge_w1", "days": 3,  "label": "Wave 1 (Day 3)"},
    {"key": "review_nudge_w2", "days": 7,  "label": "Wave 2 (Day 7)"},
    {"key": "review_nudge_w3", "days": 14, "label": "Wave 3 (Day 14)"},
    {"key": "review_nudge_w4", "days": 30, "label": "Wave 4 (Day 30)"},
]


def _build_review_nudge_msg(wave_key: str, name: str) -> str:
    """Returns the psychology-designed message for each review reminder wave.
    Each wave has a unique tone: soft invite → value → social proof → final nudge.
    """
    n = html.escape((name or "Agent")[:25])
    if wave_key == "review_nudge_w1":
        return (
            f"⭐ <b>{n}, you've been inside the Vault for 3 days.</b>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"What's your experience been like so far?\n\n"
            f"We built this for people like you — the ones who actually show up.\n"
            f"A quick rating <i>(takes 30 seconds)</i> tells us what's working "
            f"and what we need to improve.\n\n"
            f"👉 Tap <b>⭐ RATE AGENT</b> in your menu to share your thoughts.\n\n"
            "<i>Your feedback shapes the next version of this system.</i>"
        )
    elif wave_key == "review_nudge_w2":
        return (
            f"📊 <b>{n} — one week inside MSA Vault.</b>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"You've had a full week to explore the tools, blueprints, and content.\n\n"
            f"Here's what we ask: rate your experience honestly.\n"
            f"<b>5 stars</b> if it's been worth your time. Less if there's room to improve.\n\n"
            f"We read every single review. Every one.\n\n"
            "👉 <b>⭐ RATE AGENT</b> — takes 30 seconds."
        )
    elif wave_key == "review_nudge_w3":
        return (
            f"🗣️ <b>{n}, your voice hasn't been heard yet.</b>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Most members share their review in the first week.\n"
            f"You're still welcome to — we just haven't heard from you yet.\n\n"
            f"The people who rate help us build a better system.\n"
            f"The people who don't... we still build it — just without their input.\n\n"
            f"👉 Tap <b>⭐ RATE AGENT</b>. It matters more than you think.\n\n"
            "<i>Honest feedback — good or critical — is always welcome here.</i>"
        )
    elif wave_key == "review_nudge_w4":
        return (
            f"🔔 <b>Final reminder, {n}.</b>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"30 days in the Vault — and we still haven't heard your thoughts.\n\n"
            f"This is the last time we'll ask.\n\n"
            "If MSA Vault has added value to your work — even a little — "
            f"a quick rating helps us keep building and improving.\n\n"
            f"👉 <b>⭐ RATE AGENT</b> — it's right there in your menu.\n\n"
            f"<i>(After this message, we won't ask again.)</i>"
        )
    return ""


async def review_nudge_scheduler():
    """
    Runs every 6 hours.
    Sends escalating review reminders to vault members who haven't rated the bot yet.
    4 waves: Day 3 → Day 7 → Day 14 → Day 30 after MSA ID allocation.
    Stops the moment a user submits any review. Respects bot_unreachable + 1yr cooldown.
    Dedup: each wave stamped on col_msa_ids doc (review_nudge_w1..w4).
    """
    logger.info("[REVIEW_NUDGE] Scheduler started — 4-wave rating automation active")
    await asyncio.sleep(420)  # 7 min delay after boot (offset from anniversary scheduler)

    while True:
        try:
            now = now_local()
            total_sent = 0

            for wave in _REVIEW_NUDGE_WAVES:
                key  = wave["key"]
                days = wave["days"]
                cutoff = now - timedelta(days=days)

                # Find MSA IDs allocated at least `days` ago that haven't had this wave fired
                msa_docs = list(col_msa_ids.find(
                    {
                        "allocated_at": {"$lte": cutoff},
                        key: {"$exists": False},
                    },
                    {"user_id": 1, "allocated_at": 1}
                ).limit(40))

                if is_quiet_hours():
                    break

                wave_sent = 0
                for msa in msa_docs:
                    if wave_sent >= 10:
                        break
                    if is_quiet_hours():
                        break

                    uid = msa["user_id"]

                    # Skip non-vault members or unreachable users
                    uv = col_user_verification.find_one(
                        {"user_id": uid, "vault_joined": True},
                        {"first_name": 1, "bot_unreachable": 1}
                    )
                    if not uv or uv.get("bot_unreachable"):
                        # Mark all waves done so we never retry unreachable users
                        col_msa_ids.update_one(
                            {"user_id": uid},
                            {"$set": {w["key"]: True for w in _REVIEW_NUDGE_WAVES}}
                        )
                        continue

                    # Skip if already reviewed (any review within last 365 days → cooldown active)
                    existing_review = col_reviews.find_one(
                        {"user_id": uid},
                        sort=[("submitted_at", -1)]
                    )
                    if existing_review:
                        # Review exists → mark all waves done, never nudge again until cooldown resets
                        col_msa_ids.update_one(
                            {"user_id": uid},
                            {"$set": {w["key"]: True for w in _REVIEW_NUDGE_WAVES}}
                        )
                        continue

                    # 48h global auto-message cooldown & 72h review nudge cooldown
                    if not await _can_send_auto_msg(uid, nudge_type=f"review_{key}", min_type_hours=72.0):
                        continue

                    first_name = uv.get("first_name") or "Agent"
                    msg_text = _build_review_nudge_msg(key, first_name)
                    if not msg_text:
                        continue

                    try:
                        await bot.send_message(uid, msg_text, parse_mode="HTML")
                        col_msa_ids.update_one(
                            {"user_id": uid},
                            {"$set": {key: True, f"{key}_at": now}}
                        )
                        await _stamp_auto_msg(uid, nudge_type=f"review_{key}")
                        wave_sent += 1
                        total_sent += 1
                        log_to_terminal("REVIEW_NUDGE", uid, f"{wave['label']} sent — {first_name}")
                        await asyncio.sleep(1.2)
                    except TelegramRetryAfter as tra:
                        logger.warning(f"[REVIEW_NUDGE] Telegram FloodWait: sleeping {tra.retry_after}s")
                        await asyncio.sleep(tra.retry_after)
                    except Exception as _dm_err:
                        _e_str = str(_dm_err).lower()
                        if "forbidden" in _e_str or "chat not found" in _e_str or "bot can't initiate" in _e_str:
                            col_user_verification.update_one(
                                {"user_id": uid},
                                {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_dm_err)[:200]}}
                            )
                            col_msa_ids.update_one(
                                {"user_id": uid},
                                {"$set": {w["key"]: True for w in _REVIEW_NUDGE_WAVES}}
                            )

            if total_sent:
                logger.info(f"[REVIEW_NUDGE] Run complete — {total_sent} review nudges sent across all waves")

        except asyncio.CancelledError:
            break
        except Exception as _re:
            logger.error(f"[REVIEW_NUDGE] Scheduler error: {_re}")

        await asyncio.sleep(6 * 3600)  # Run every 6 hours


async def flash_drop_alert_scheduler():
    """
    Polls every 5 minutes for newly-added active store items.
    On first detection: blasts a scarcity-framed DM to all vault members
    whose current balance >= item cost and who haven't been alerted yet.
    Rate-limited to 1 msg/second to comply with Telegram flood rules.
    """
    logger.info("[FLASH_DROP] Scheduler started")
    await asyncio.sleep(60)  # Let bot fully boot first

    while True:
        try:
            cutoff = now_local() - timedelta(minutes=10)

            # ── Find items added in the last 10 min that haven't been flash-notified ──
            new_items = list(col_store_items.find({
                "active": True,
                "flash_notified": {"$ne": True},
                "created_at": {"$gte": cutoff},
            }))

            for item in new_items:
                item_id   = str(item.get("item_id", str(item.get("_id"))))
                item_name = item.get("name", "Exclusive Item")
                item_cost = int(item.get("cost", 0))
                if item_cost <= 0:
                    col_store_items.update_one(
                        {"_id": item["_id"]}, {"$set": {"flash_notified": True}}
                    )
                    continue

                # Mark immediately — prevents re-fire on next poll even if sends fail
                col_store_items.update_one(
                    {"_id": item["_id"]},
                    {"$set": {"flash_notified": True, "flash_notified_at": now_local()}}
                )

                # ── Find vault members who can afford this item ────────────────
                eligible_credits = list(col_msa_credits.find(
                    {"balance": {"$gte": item_cost}},
                    {"user_id": 1, "balance": 1}
                ).limit(200))  # Batch cap — respects Telegram rate limits

                sent_count = 0
                for cred_doc in eligible_credits:
                    if is_quiet_hours():
                        break

                    uid     = cred_doc["user_id"]
                    balance = cred_doc.get("balance", 0)
                    flag    = f"flash_alerted_{item_id}"

                    uv = col_user_verification.find_one(
                        {"user_id": uid},
                        {"vault_joined": 1, "bot_unreachable": 1,
                         "first_name": 1, flag: 1}
                    )
                    if not uv or not uv.get("vault_joined") or uv.get("bot_unreachable"):
                        continue
                    if uv.get(flag):  # Already alerted for this item
                        continue

                    # 48h global auto-msg cooldown & flash drop cooldown
                    if not await _can_send_auto_msg(uid, nudge_type="flash_drop", min_type_hours=48.0):
                        continue

                    name = uv.get("first_name") or "Agent"
                    remaining = balance - item_cost

                    # Stamp BEFORE send — zero duplicates on any restart
                    col_user_verification.update_one(
                        {"user_id": uid}, {"$set": {flag: True}}
                    )

                    try:
                        await bot.send_message(
                            uid,
                            f"<b>⚡ FLASH DROP — Just Added to the Vault Store</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"🎁 <b>{html.escape(item_name)}</b>\n"
                            f"💳 Cost: <b>{item_cost} MSA Credits</b>\n\n"
                            f"✅ <b>{html.escape(name)}, you qualify right now.</b>\n"
                            f"Your balance: <code>{balance} credits</code>\n"
                            f"After redeeming: <code>{remaining} credits</code> remaining\n\n"
                            "<i>Tap</i> <b>🛍️ REWARD STORE</b> <i>in your menu to claim it."
                            " New drops move fast.</i>",
                            parse_mode="HTML"
                        )
                        await _stamp_auto_msg(uid, nudge_type="flash_drop")
                        sent_count += 1
                        log_to_terminal(
                            "FLASH_DROP", uid,
                            f"Alerted '{item_name}' (cost={item_cost}, bal={balance})"
                        )
                        await asyncio.sleep(1.2)  # Telegram flood guard
                    except TelegramRetryAfter as tra:
                        logger.warning(f"[FLASH_DROP] Telegram FloodWait: sleeping {tra.retry_after}s")
                        await asyncio.sleep(tra.retry_after)
                    except Exception as _e:
                        _es = str(_e).lower()
                        if "forbidden" in _es or "chat not found" in _es or "bot can't initiate" in _es:
                            col_user_verification.update_one(
                                {"user_id": uid},
                                {"$set": {
                                    "bot_unreachable": True,
                                    "bot_unreachable_reason": str(_e)[:200],
                                    "bot_unreachable_at": now_local()
                                }}
                            )

                if sent_count:
                    logger.info(
                        f"[FLASH_DROP] '{item_name}' — {sent_count} members alerted"
                    )

        except asyncio.CancelledError:
            break
        except Exception as _se:
            logger.error(f"[FLASH_DROP] Scheduler error: {_se}")

        await asyncio.sleep(5 * 60)  # Poll every 5 minutes


async def _fire_behavior_win(uid: int, flag: str, message_html: str) -> None:
    """
    Internal helper — stamps flag on user_verification then sends the DM.
    Called as asyncio.create_task() so it never blocks the trigger path.
    """
    try:
        result = col_user_verification.update_one(
            {"user_id": uid, flag: {"$ne": True}},   # Only update if NOT already set
            {"$set": {flag: True, f"{flag}_at": now_local()}}
        )
        if result.modified_count == 0:
            return  # Already fired — strict dedup, no second send

        await asyncio.sleep(1.5)  # Small delay so it arrives after the main action response
        await bot.send_message(uid, message_html, parse_mode="HTML")
        log_to_terminal("BEHAVIOR_WIN", uid, f"Fired: {flag}")
    except Exception as _e:
        _es = str(_e).lower()
        if "forbidden" in _es or "chat not found" in _es:
            col_user_verification.update_one(
                {"user_id": uid},
                {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_e)[:200]}}
            )


def check_and_fire_behavior_wins(uid: int, event: str, extra: dict | None = None) -> None:
    """
    Called synchronously from any handler. Checks which milestone flags to fire
    based on the `event` type and current DB state, then schedules DMs as
    non-blocking tasks. Safe to call from any context — never raises.

    Supported events:
        "content_click"  — user clicked a content link
        "referral"       — a referral was confirmed for this user (pass extra={"count": N})
        "store_purchase" — user completed a store purchase (Strategy 5 also fires here)
    """
    try:
        uv = col_user_verification.find_one(
            {"user_id": uid},
            {"win_1st_click": 1, "win_10_clicks": 1, "win_1st_ref": 1,
             "win_5_refs": 1, "win_1st_store": 1, "total_content_clicks": 1}
        )
        if not uv:
            return

        # ── 1st content click ─────────────────────────────────────────────────
        if event == "content_click" and not uv.get("win_1st_click"):
            asyncio.create_task(
                _fire_behavior_win(
                    uid, "win_1st_click",
                    "<b>🎯 First access logged.</b>\n\n"
                    "Most people read about this. You just went and got it.\n\n"
                    "<i>That's how it starts.</i>"
                ),
                name=f"bwin_1st_click_{uid}"
            )

        # ── 10 total content clicks ───────────────────────────────────────────
        if event == "content_click" and not uv.get("win_10_clicks"):
            total_clicks = int(uv.get("total_content_clicks", 0))
            if total_clicks >= 9:  # 9 already stored + this current click = 10
                asyncio.create_task(
                    _fire_behavior_win(
                        uid, "win_10_clicks",
                        "<b>📊 10 content accesses.</b>\n\n"
                        "You're not browsing. You're studying.\n"
                        "The members who study are the ones who build.\n\n"
                        "<i>Keep the momentum going.</i>"
                    ),
                    name=f"bwin_10_clicks_{uid}"
                )

        # ── 1st confirmed referral ────────────────────────────────────────────
        if event == "referral" and not uv.get("win_1st_ref"):
            asyncio.create_task(
                _fire_behavior_win(
                    uid, "win_1st_ref",
                    "<b>🤝 First referral confirmed.</b>\n\n"
                    "You just brought someone into the system.\n"
                    "That's not luck — that's influence.\n\n"
                    "<i>Your network starts here.</i>"
                ),
                name=f"bwin_1st_ref_{uid}"
            )

        # ── 5 confirmed referrals ─────────────────────────────────────────────
        if event == "referral" and not uv.get("win_5_refs"):
            count = (extra or {}).get("count", 0)
            if count >= 5:
                asyncio.create_task(
                    _fire_behavior_win(
                        uid, "win_5_refs",
                        "<b>🔥 5 confirmed referrals.</b>\n\n"
                        "You're not just a member anymore.\n"
                        "You're running an operation inside the Vault.\n\n"
                        "<i>Top referrers get recognised. Keep going.</i>"
                    ),
                    name=f"bwin_5_refs_{uid}"
                )

        # ── 1st store purchase ────────────────────────────────────────────────
        if event == "store_purchase" and not uv.get("win_1st_store"):
            asyncio.create_task(
                _fire_behavior_win(
                    uid, "win_1st_store",
                    "<b>🏪 First redemption complete.</b>\n\n"
                    "You earned credits and you spent them on something real.\n"
                    "That's the whole loop working exactly as designed.\n\n"
                    "<i>Your credits are working for you now.</i>"
                ),
                name=f"bwin_1st_store_{uid}"
            )

    except Exception as _e:
        logger.warning(f"[BEHAVIOR_WIN] check failed for {uid}: {_e}")


async def weekly_leaderboard_scheduler():
    """
    Runs every Sunday at 09:00 local time.
    Announces the top-3 elite spenders to all vault members (FOMO + social proof),
    and automatically awards them credits.
    """
    while True:
        try:
            now = now_local()
            # 6 corresponds to Sunday. Next Sunday 09:00 — TODAY if it's Sunday before 09:00
            # (the old "% 7 or 7" skipped a whole week after any Sunday-morning restart).
            next_run = now.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=(6 - now.weekday()) % 7)
            if next_run <= now:
                next_run += timedelta(days=7)
            await asyncio.sleep(max((next_run - now).total_seconds(), 60))

            # 3) Exactly-once per ISO week, persisted — a redeploy around 09:00 can't pay twice
            _iso = now_local().isocalendar()
            _week_key = f"{_iso[0]}-W{_iso[1]:02d}"
            # Atomic claim: matches an older week's marker or creates the first one; if THIS
            # week's marker already exists, the upsert hits the unique `key` index instead.
            try:
                db["bot1_state_persistence"].update_one(
                    {"key": "weekly_leaderboard_last_run", "value": {"$ne": _week_key}},
                    {"$set": {"value": _week_key, "ran_at": now_local()}},
                    upsert=True,
                )
            except DuplicateKeyError:
                logger.info(f"[LEADERBOARD] {_week_key} already processed — skipping")
                continue

            pipeline = [
                {"$unwind": "$ledger"},
                # THIS WEEK only — previously summed all-time spend, so the same user won every week
                {"$match": {"ledger.reason": {"$regex": "^Purchase:"},
                            "ledger.at": {"$gte": now_local() - timedelta(days=7)}}},
                {"$group": {"_id": "$user_id", "spent": {"$sum": {"$multiply": ["$ledger.pts", -1]}}, "last_purchase_time": {"$max": "$ledger.at"}}},
                {"$match": {"spent": {"$gt": 0}}},
                {"$sort": {"spent": -1, "last_purchase_time": 1}},
                {"$limit": 10},
            ]
            # Banned users can never win (or be paid)
            top3 = [r for r in col_msa_credits.aggregate(pipeline) if not is_banned(r["_id"])][:3]
            if not top3: 
                continue

            settings = db["bot1_state_persistence"].find_one({"key": "economy_settings"}) or {}
            lb_rewards = settings.get("leaderboard_rewards", [50, 40, 30])

            # Build winner data + award credits + leaderboard display
            # NOTE: board_lines shows names + rank ONLY — no credit amounts (FOMO psychology, not greed psychology)
            medals      = ["🥇", "🥈", "🥉"]
            winner_data = []  # (uid, rank_num, fname, reward_amt)
            board_lines = []
            rank_labels = ["#1 in the Vault this week", "#2 in the Vault this week", "#3 in the Vault this week"]
            for i, row in enumerate(top3):
                uid        = row["_id"]
                doc        = col_user_verification.find_one({"user_id": uid}, {"first_name": 1})
                fname      = (doc or {}).get("first_name") or f"Agent {str(uid)[-4:]}"
                reward_amt = lb_rewards[i] if i < len(lb_rewards) else 0
                if reward_amt > 0:
                    _award_msa_credits(uid, reward_amt, f"Weekly Leaderboard Rank {i+1}")
                board_lines.append(
                    f"   {medals[i]} *{_escape_md(fname)}* — {rank_labels[i]}"
                )
                winner_data.append((uid, i + 1, fname, reward_amt))

            leaderboard_board = "\n".join(board_lines)

            # ── Rank-specific personal DMs — each winner gets a UNIQUE message ──
            rank1_msg = rank2_msg = rank3_msg = ""
            if len(winner_data) >= 1:
                _r, _n = winner_data[0][2], winner_data[0][3]
                rank1_msg = (
                    f"🥇 *{_escape_md(_r)}, you led the entire Vault this week.*\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Out of every member in this system, *you ranked #1.*\n"
                    f"That’s not random. That’s the result of consistent action.\n\n"
                    f"*This week’s top 3:*\n{leaderboard_board}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"🎉 *Reward:* +{_n} MSA Credits deposited automatically.\n\n"
                    "_New exclusive drops are coming to the store. You’re first in line._"
                )
            if len(winner_data) >= 2:
                _r, _n = winner_data[1][2], winner_data[1][3]
                rank2_msg = (
                    f"🥈 *{_escape_md(_r)}, you’re #2 in the Vault this week.*\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Silver. You outperformed every member except one.\n"
                    f"The gap between 2nd and 1st is smaller than it looks.\n\n"
                    f"*This week’s top 3:*\n{leaderboard_board}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"🎁 *Reward:* +{_n} MSA Credits deposited.\n\n"
                    "_The top spot is one week away. Come back stronger._"
                )
            if len(winner_data) >= 3:
                _r, _n = winner_data[2][2], winner_data[2][3]
                rank3_msg = (
                    f"🥉 *{_escape_md(_r)}, you made the top 3 this week.*\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"Bronze. You’re on the podium while the rest of the Vault watches.\n"
                    f"Most members never reach here. You did.\n\n"
                    f"*This week’s top 3:*\n{leaderboard_board}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"🎁 *Reward:* +{_n} MSA Credits deposited.\n\n"
                    "_Gold is one week away. Keep climbing._"
                )

            rank_msg_map = {winner_data[0][0]: rank1_msg} if len(winner_data) >= 1 else {}
            if len(winner_data) >= 2: rank_msg_map[winner_data[1][0]] = rank2_msg
            if len(winner_data) >= 3: rank_msg_map[winner_data[2][0]] = rank3_msg

            # ── Non-winner broadcast — FOMO-framed ─────────────────────────────
            announce_non_winner = (
                f"🏆 *WEEKLY LEADERBOARD — MSA NODE*\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"This week’s top performers and their rewards:\n\n"
                f"{leaderboard_board}\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🎯 *These members just received automatic credit rewards.*\n"
                f"While you’re reading this, they’re already spending them.\n\n"
                f"*You can earn this too.*\n"
                f"Earn credits via bounties or referrals, then tap 🛍️ REWARD STORE to climb.\n"
                "_Only the active get rewarded._"
            )

            vault_members = list(col_user_verification.find(
                {"vault_joined": True, "bot_unreachable": {"$ne": True}}, {"user_id": 1}
            ))
            top_uids      = set(rank_msg_map.keys())
            sent_winners  = 0
            sent_non_win  = 0
            for mdoc in vault_members:
                u = mdoc["user_id"]
                if is_banned(u):
                    continue
                try:
                    if u in top_uids:
                        msg = rank_msg_map.get(u, "")
                        if msg:
                            await bot.send_message(u, msg, parse_mode=ParseMode.MARKDOWN)
                            sent_winners += 1
                    else:
                        await bot.send_message(u, announce_non_winner, parse_mode=ParseMode.MARKDOWN)
                        sent_non_win += 1
                    await asyncio.sleep(0.05)
                except TelegramRetryAfter as tra:
                    await asyncio.sleep(tra.retry_after + 1)
                except Exception:
                    pass

            logger.info(f"[LEADERBOARD] Done: {sent_winners} rank DMs, {sent_non_win} non-winner DMs")
            log_to_terminal("LEADERBOARD_REPORT", 0, f"Sunday: {sent_winners} winners personalised, {sent_non_win} others broadcast.")

        except asyncio.CancelledError:
            raise
        except Exception as _le:
            logger.error(f"[LEADERBOARD] Scheduler error: {_le}")
            await asyncio.sleep(3600)
