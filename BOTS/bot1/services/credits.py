"""Bot 1 module: `bot1.services.credits`."""
from aiogram.enums import ParseMode
from pymongo.errors import DuplicateKeyError

from bot1.config import EFFECT_FIRE, _escape_md, bot, logger, now_local, safe_send_with_effect
from bot1.database import col_milestones, col_msa_credits, col_user_verification, db

_CREDITS_LEDGER_MAX = 500  # Bounded ledger slice per user document to prevent unbounded BSON growth


def _award_msa_credits(user_id: int, points: int, reason: str = "") -> int:
    """Award MSA Credits to a user. Returns new balance. Atomic $inc with bounded ledger.
    Stamps last_earned_at on every award for expiry tracking (Feature #1).
    """
    try:
        inc_doc: dict[str, int] = {"balance": points}
        if points > 0:
            inc_doc["total_earned"] = points
        result = col_msa_credits.find_one_and_update(
            {"user_id": user_id},
            {
                "$inc": inc_doc,
                "$push": {"ledger": {"$each": [{"pts": points, "reason": reason, "at": now_local()}], "$slice": -_CREDITS_LEDGER_MAX}},
                "$set":  {"last_earned_at": now_local()},  # ← expiry tracker
                # Earning restarts the 150/180-day clock → re-arm both expiry notices,
                # so a later inactivity period is warned (and expired) again.
                "$unset": {"credit_expiry_warned": "", "credit_expiry_notified": ""},
                "$setOnInsert": {"user_id": user_id, "purchased_items": [], "total_spent": 0}
            },
            upsert=True,
            return_document=True
        )
        return result.get("balance", points) if result else points
    except Exception as _e:
        logger.warning(f"[CREDITS] award failed for {user_id}: {_e}")
        return 0


def get_economy_settings():
    """Fetch dynamic economy points for MSA Credits."""
    doc = db["bot1_state_persistence"].find_one({"key": "economy_settings"})
    if doc:
        # link_credits applies to ALL link types (IG, YT, IGCC, YTCODE, UNKNOWN)
        lc = doc.get("link_credits") or doc.get("igcc_default", 25)  # backward compat
        return {
            "referral_pts":    doc.get("referral_pts", 25),
            "referred_bonus":  doc.get("referred_bonus", 20),
            "link_credits":    lc,
            "igcc_default":    lc,   # keep old key working for any existing references
            "vault_join_bonus": doc.get("vault_join_bonus", 30),
        }
    return {"referral_pts": 25, "referred_bonus": 20, "link_credits": 25, "igcc_default": 25, "vault_join_bonus": 30}


def _get_msa_credits(user_id: int) -> int:
    """Return current MSA Credit balance for a user."""
    try:
        doc = col_msa_credits.find_one({"user_id": user_id}, {"balance": 1})
        return doc.get("balance", 0) if doc else 0
    except Exception:
        return 0


async def _check_leaderboard_shifts():
    """Live check for Top 3 points shift. Auto-promotes/demotes badges based on MSA Credits spent."""
    try:
        # Get current top 3 by spent credits
        pipeline = [
            {"$unwind": "$ledger"},
            {"$match": {"ledger.reason": {"$regex": "^Purchase:"}}},
            {"$group": {
                "_id": "$user_id",
                "spent": {"$sum": {"$multiply": ["$ledger.pts", -1]}},
                "last_purchase_time": {"$max": "$ledger.at"}
            }},
            {"$sort": {"spent": -1, "last_purchase_time": 1}},
            {"$limit": 3}
        ]
        top_3 = list(col_msa_credits.aggregate(pipeline))
        current_top_ids = [doc["_id"] for doc in top_3]
        _ = {doc["_id"]: doc.get("spent", 0) for doc in top_3}
        
        # Get previous state
        state_doc = db["bot1_state_persistence"].find_one({"key": "top_3_leaderboard"})
        prev_top_ids = state_doc.get("user_ids", []) if state_doc else []
        
        badges = ["🥇 GOLD", "🥈 SILVER", "🥉 BRONZE"]
        
        # If no change in the exact order, ensure badges are set correctly but don't alert
        if current_top_ids == prev_top_ids:
            for i, uid in enumerate(current_top_ids):
                col_user_verification.update_one({"user_id": uid}, {"$set": {"referral_tier_badge": badges[i]}})
            return
            
        # State shifted!
        for uid in prev_top_ids:
            if uid not in current_top_ids:
                col_user_verification.update_one({"user_id": uid}, {"$unset": {"referral_tier_badge": ""}})
                try:
                    await bot.send_message(
                        uid,
                        "📉 *LEADERBOARD ALERT: YOU LOST YOUR SLOT*\n\n"
                        "Another agent just spent more MSA Credits than you and knocked you out of the Top 3.\n\n"
                        "Your badge has been revoked. Go spend your credits and take it back.",
                        parse_mode=ParseMode.MARKDOWN
                    )
                except Exception: pass

        for rank, uid in enumerate(current_top_ids):
            badge = badges[rank]
            col_user_verification.update_one({"user_id": uid}, {"$set": {"referral_tier_badge": badge}})
            prev_rank = prev_top_ids.index(uid) if uid in prev_top_ids else -1
            if prev_rank != rank:
                text = (
                    f"🏆 *LEADERBOARD UPDATE: NEW RANK SECURED*\n\n"
                    f"You have climbed the ranks. Your new status:\n"
                    f"*{badge} TIER*\n\n"
                    "Your new badge is live on your Dashboard."
                )
                if rank > prev_rank and prev_rank != -1:
                    text = (
                        f"⚠️ *LEADERBOARD ALERT: YOU DROPPED A RANK*\n\n"
                        f"Another agent just pushed you down to:\n"
                        f"*{badge} TIER*\n\n"
                        f"Don't let them keep it. Reclaim your spot."
                    )
                try:
                    await bot.send_message(uid, text, parse_mode=ParseMode.MARKDOWN)
                except Exception: pass

        db["bot1_state_persistence"].update_one(
            {"key": "top_3_leaderboard"},
            {"$set": {"user_ids": current_top_ids}},
            upsert=True
        )
    except Exception as e:
        logger.error(f"[LEADERBOARD] Shift check failed: {e}")
        return 0


async def _check_milestone_rewards(referrer_id: int, confirmed_count: int) -> None:
    """
    After each referral confirmation, check bot3_milestones for any
    just-crossed milestone and deliver its reward text + credit bonus.
    Milestones are only fired ONCE per user per milestone (tracked in credits doc).
    """
    try:
        milestones = list(col_milestones.find(
            {"refs_required": confirmed_count},
            sort=[("refs_required", 1)]
        ))
        for ms in milestones:
            ms_id = str(ms.get("_id", ""))
            # Atomic once-only claim: the $ne filter + unique user_id index means
            # concurrent confirmations can never both fire the same milestone.
            try:
                claim = col_msa_credits.update_one(
                    {"user_id": referrer_id, "fired_milestones": {"$ne": ms_id}},
                    {
                        "$addToSet": {"fired_milestones": ms_id},
                        "$setOnInsert": {"balance": 0, "purchased_items": []}
                    },
                    upsert=True
                )
            except DuplicateKeyError:
                continue  # doc exists and already contains ms_id
            if claim.modified_count == 0 and claim.upserted_id is None:
                continue
            # Award bonus credits if set
            bonus_pts = int(ms.get("bonus_credits", 0))
            if bonus_pts > 0:
                _award_msa_credits(referrer_id, bonus_pts, f"Milestone: {ms.get('name','?')}")
            # Deliver milestone message + reward
            badge      = ms.get("badge", "🏅")
            name       = ms.get("name", f"{confirmed_count}-Referral Milestone")
            reward_txt = ms.get("reward_text", "")
            try:
                msg_lines = [
                    f"{badge} *Milestone Unlocked: {_escape_md(name)}*\n",
                    "━━━━━━━━━━━━━━━━━━━━━━━\n",
                    f"You hit *{confirmed_count} confirmed referrals* — you just crossed a real threshold.\n\n",
                ]
                if bonus_pts > 0:
                    msg_lines.append(f"🛍️ *+{bonus_pts} MSA Credits* added to your balance.\n")
                if reward_txt:
                    msg_lines.append(f"\n🎁 *Your Exclusive Reward:*\n{reward_txt}\n")
                msg_lines.append("\n_Keep building. The next level is yours._")
                await safe_send_with_effect(
                    bot,
                    referrer_id,
                    "".join(msg_lines),
                    effect_id=EFFECT_FIRE,
                    parse_mode=ParseMode.MARKDOWN
                )
                logger.info(f"[MILESTONE] Fired '{name}' for user {referrer_id}")
            except Exception as _msg_e:
                logger.warning(f"[MILESTONE] Message delivery failed for {referrer_id}: {_msg_e}")
    except Exception as _e:
        logger.warning(f"[MILESTONE] Check failed for {referrer_id}: {_e}")
