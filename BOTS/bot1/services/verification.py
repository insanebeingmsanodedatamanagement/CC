"""Bot 1 module: `bot1.services.verification`."""
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardRemove
import asyncio
from datetime import datetime
import time
from aiogram import types

import bot1.config as _b1_cfg
from bot1.config import CHANNEL_LINK, INSTAGRAM_LINK, OWNER_ID, TZ, YOUTUBE_LINK, _escape_md, bot, invalidate_ban_cache, logger, normalize_local_dt, now_local
from bot1.database import col_banned_users, col_bot1_settings, col_user_verification
from bot1.keyboards import get_verification_keyboard
from bot1.middlewares.terminal_log import log_to_terminal

async def check_channel_membership(user_id: int) -> bool:
    """Check if user is a member of the vault channel"""
    try:
        member = await bot.get_chat_member(_b1_cfg.CHANNEL_ID, user_id)
        return member.status in ['member', 'administrator', 'creator']
    except Exception:
        return False


def get_user_verification_status(user_id: int, tg_user=None) -> dict:
    """Get user verification status from database.
    If tg_user (Telegram user object) is provided, updates premium/language fields on every call.
    """
    user_data = col_user_verification.find_one({"user_id": user_id})
    if not user_data:
        # Capture Telegram-provided analytics fields (zero extra API calls needed)
        is_premium = bool(getattr(tg_user, "is_premium", False)) if tg_user else False
        language_code = getattr(tg_user, "language_code", None) if tg_user else None

        # Create new record for new user
        user_data = {
            "user_id": user_id,
            "vault_joined": False,
            "verified": False,
            "ever_verified": False,  # Track if user was EVER verified (for old user detection)
            "verification_msg_id": None,  # Store verification message ID for deletion
            "rejoin_msg_id": None,  # Store rejoin message ID for deletion when user rejoins
            "first_start": now_local(),
            "last_seen": now_local(),  # Updated on every interaction
            # Profile: store from first touch for nudge personalisation & referral attribution
            "first_name": tg_user.first_name if tg_user else None,
            "last_name": tg_user.last_name if tg_user else None,
            "username": tg_user.username if tg_user else None,
            # Telegram analytics (captured once on first start, free data)
            "is_premium": is_premium,       # Telegram Premium subscriber flag
            "language_code": language_code,  # e.g. "en", "hi", "ar"
            # Grace-pass DISABLED — strict conversion model: Vault join required for all content
            "grace_allowed": False,  # STRICT MODE: No free grace pass for any new user
            "grace_consumed": True,  # Pre-consume so all grace checks hard-block
            "grace_consumed_at": now_local(),
            "grace_consumed_via": "STRICT_MODE",  # Audit trail for this policy change
            # Onboarding scheduler anchor — set now so 24h/48h steps fire correctly
            "onboarding_started_at": now_local(),
            "onboarding_step": 0,  # 0=start, 1=24h sent, 2=48h sent
            # Abandonment lifecycle fields: Track 30/60/90-day notifications
            "vault_left_at": None,  # When user left vault (trigger for 30/60/90-day countdown)
            "reminder1_sent": False,  # First reminder sent at day 30
            "reminder2_sent": False,  # Second reminder sent at day 60
            "reminder3_sent": False   # Third reminder sent at day 90 (before auto-delete)
        }
        col_user_verification.insert_one(user_data)
    elif tg_user:
        # Returning user — silently update profile in case they changed name/username
        is_premium = bool(getattr(tg_user, "is_premium", False))
        language_code = getattr(tg_user, "language_code", None)
        update_fields = {
            "is_premium": is_premium,
            "language_code": language_code,
            "last_seen": now_local(),
            # Keep name fresh — users change Telegram display names
            "first_name": tg_user.first_name or user_data.get("first_name"),
            "last_name": tg_user.last_name,
            "username": tg_user.username,
        }
        # Backfill onboarding_started_at for legacy users who never had it
        if not user_data.get("onboarding_started_at"):
            update_fields["onboarding_started_at"] = user_data.get("first_start", now_local())
        if user_data.get("onboarding_step") is None:
            update_fields["onboarding_step"] = 2  # Legacy users = already past onboarding
        col_user_verification.update_one(
            {"user_id": user_id},
            {"$set": update_fields}
        )
    return user_data


def update_verification_status(user_id: int, **kwargs):
    """Update user verification fields (prevents duplicates with upsert)"""
    col_user_verification.update_one(
        {"user_id": user_id},
        {"$set": kwargs},
        upsert=True  # Create if doesn't exist, update if exists
    )


async def _grace_warm_followup(user_id: int) -> None:
    """
    30-second warm follow-up after grace-lock delivery summary.
    Fires while the user is still hot & in-app. Final urgency push before they go cold.
    Psychology: Loss-aversion + Social proof + Zero-friction CTA.
    Non-blocking — called via asyncio.create_task().
    """
    try:
        await asyncio.sleep(30)
        # Bail if they joined the vault in the last 30 seconds — no nudge needed
        user_check = col_user_verification.find_one({"user_id": user_id}, {"vault_joined": 1})
        if user_check and user_check.get("vault_joined"):
            return

        try:
            member_count = await bot.get_chat_member_count(_b1_cfg.CHANNEL_ID)
        except Exception:
            member_count = col_user_verification.count_documents({"vault_joined": True})

        await bot.send_message(
            user_id,
            f"⏳ *Still here?*\n\n"
            f"The content you just received is the free layer.\n"
            f"The rest — the part most people never see — is one tap away.\n\n"
            f"*{member_count:,} people* are already inside.\n"
            f"They're not waiting. They're already using it.\n\n"
            f"🔓 *[Join the Vault — it's free]({CHANNEL_LINK})*\n\n"
            f"_You've seen what we give away for free.\n"
            f"Imagine what's inside._",
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=True,
        )
        log_to_terminal("GRACE_WARM_FOLLOWUP", user_id, "30s warm follow-up sent")
    except Exception as _gf_err:
        _s = str(_gf_err).lower()
        if "forbidden" in _s or "chat not found" in _s:
            col_user_verification.update_one(
                {"user_id": user_id},
                {"$set": {"bot_unreachable": True, "bot_unreachable_reason": str(_gf_err)[:200]}}
            )


async def send_psychological_vault_lock_message(user_id: int):
    """
    Fires ~1.5s after grace-pass content delivery. Peak-happiness moment.
    Psychology: Reciprocity → Contrast → Identity → Urgency → CTA.
    Also schedules a 30s delayed second nudge for the user still in-app.
    """
    try:
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        from aiogram.enums import ParseMode
        await asyncio.sleep(1.5)
        
        try:
            member_count = await bot.get_chat_member_count(_b1_cfg.CHANNEL_ID)
        except Exception:
            member_count = col_user_verification.count_documents({"vault_joined": True})
        count_display = f"{member_count:,}"
        
        # ── DELIVERY SUMMARY — Zeigarnik Incomplete Pattern ──
        msg = (
            "📦 *DELIVERY SUMMARY — MSA NODE*\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "✅ *Delivered to you (FREE):*\n"
            "▸ Blueprint — the framework & concept\n"
            "▸ Entry-level strategy overview\n\n"
            "🔒 *Locked — Vault Members Only:*\n"
            "▸ Full implementation guide (step-by-step)\n"
            "▸ Advanced tactics & real case studies\n"
            "▸ Private AI tools to automate the process\n"
            "▸ Vault-exclusive drops (weekly)\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "📊 *Your progress: 50% complete.*\n"
            "The second half is one tap away — and it's free.\n\n"
            f"*{count_display} members* have already unlocked the full system.\n\n"
            "🔓 *Join the Vault to complete your delivery. Zero cost. Always.*"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔓 UNLOCK REMAINING 50% — FREE", url=CHANNEL_LINK)],
            [InlineKeyboardButton(text="📸 Instagram", url=INSTAGRAM_LINK),
             InlineKeyboardButton(text="▶️ YouTube", url=YOUTUBE_LINK)],
        ])
        await bot.send_message(user_id, msg, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
        # Schedule the 30-second warm follow-up (still in-app, still hot)
        asyncio.create_task(_grace_warm_followup(user_id), name=f"grace_warm_{user_id}")
    except Exception as e:
        logger.error(f"[GRACE LOCK] Failed: {e}")


async def _abandonment_nudge_followup(user_id: int, first_name: str = "Agent"):
    """
    60-second abandonment nudge — fires if user started but left without joining.
    Psychology: Curiosity & Urgency to unlock vault.
    """
    try:
        await asyncio.sleep(60)
        # Check if they joined vault within the last 60 seconds
        user_check = col_user_verification.find_one({"user_id": user_id})
        if user_check and user_check.get("vault_joined"):
            return  # They joined, no nudge needed

        # Atomic dedup guard
        result = col_user_verification.update_one(
            {"user_id": user_id, "abandonment_nudge_sent": {"$ne": True}},
            {"$set": {"abandonment_nudge_sent": True}}
        )
        if result.modified_count == 0:
            return

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="1️⃣ JOIN YOUTUBE & UNLOCK NOW", url=YOUTUBE_LINK)],
            [InlineKeyboardButton(text="2️⃣ JOIN VAULT & UNLOCK NOW", url=CHANNEL_LINK)],
        ])
        
        fname_esc = _escape_md(first_name)
        await bot.send_message(
            user_id,
            f"👀 *{fname_esc}, you still there?*\n\n"
            "Most people stop right here. They click, they look, they leave. "
            "But the ones who actually win are the ones who take the next step.\n\n"
            "Inside the vault, you get everything:\n"
            "\\- Step-by-step blueprints\n"
            "\\- Private AI automation tools\n"
            "\\- A community of elite earners\n\n"
            "*Don't just watch from the sidelines.* The system is ready for you.\n\n"
            "👇 *Tap below. Complete your access. Zero cost.*",
            reply_markup=kb,
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"[ABANDONMENT NUDGE] 60s follow-up sent to {user_id}")
    except Exception as e:
        logger.warning(f"[ABANDONMENT NUDGE] Failed for {user_id}: {e}")


_maintenance_cache: dict = {"value": None, "set_at": 0.0, "bot3_settings": None}


_MAINTENANCE_CACHE_TTL = 30  # seconds


async def check_maintenance_mode(message: types.Message) -> bool:
    """
    Check if maintenance mode is enabled.
    Returns True if maintenance is ON and user should be blocked.
    """
    try:
        # 1. Check if user is MASTER_ADMIN (Bypass)
        user_id = message.from_user.id
        if user_id == OWNER_ID:  # Owner can always access
            return False

        # 2. Use cached result if fresh
        now_ts = time.time()
        if _maintenance_cache["value"] is not None and (now_ts - _maintenance_cache["set_at"]) < _MAINTENANCE_CACHE_TTL:
            if not _maintenance_cache["value"]:
                return False
            settings = _maintenance_cache["bot3_settings"]
        else:
            # 3. Refresh from DB
            settings = col_bot1_settings.find_one({"setting": "maintenance_mode"})
            _maintenance_cache["value"] = bool(settings and settings.get("value", False))
            _maintenance_cache["set_at"] = now_ts
            _maintenance_cache["bot3_settings"] = settings
            if not _maintenance_cache["value"]:
                return False

        if settings and settings.get("value", False):
            # Check Testing Mode Bypass
            if settings.get("testing_mode", False):
                test_ids = settings.get("test_ids", [])
                if user_id in test_ids:
                    return False  # Whitelisted tester bypasses maintenance mode

            # Maintenance is ON
            try:
                user_name = message.from_user.first_name or "Valued Member"
                maintenance_msg = settings.get("maintenance_message", "")
                eta = settings.get("eta", "")
                
                # Build premium maintenance message
                msg_lines = [
                    "🔴  **SYSTEM TEMPORARILY OFFLINE**\n",
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n",
                    f"👤  **Dear {user_name},**\n\n",
                    "**MSA NODE AGENT V2** is currently paused for a scheduled maintenance or system upgrade. "
                    "All services are temporarily suspended so our team can deliver you a superior experience upon return.\n\n",
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n",
                    "🔒  **CURRENT STATUS**\n\n",
                    "• 🔴  Bot features .............. Offline\n",
                    "• 🔴  Start links ............... Inactive\n",
                    "• 🔴  Support queue ............. On hold\n",
                    "• 🟢  Your data ................. Fully secure\n\n",
                ]

                if maintenance_msg:
                    msg_lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n")
                    msg_lines.append(f"💬  **Message from Admin:**\n_{maintenance_msg}_\n\n")

                if eta:
                    msg_lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n")
                    msg_lines.append(f"⏳  **Estimated Return:** {eta}\n\n")
                else:
                    msg_lines.append("⏳  **Status:** We'll be back online very soon.\n\n")

                msg_lines += [
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n",
                    "We appreciate your patience, {user_name}. Our team is working rapidly to restore full service.\n\n",
                    "_You will be notified the moment the agent is back online._\n\n",
                    "_— MSA NODE Systems_",
                ]

                final_msg = "".join(msg_lines).replace("{user_name}", user_name)

                await message.answer(final_msg, parse_mode="Markdown", reply_markup=ReplyKeyboardRemove())
                logger.info(f"🚫 Maintenance Block: User {user_id} blocked.")
            except Exception as e:
                logger.error(f"Error sending maintenance message: {e}")
            return True
        
        return False
    except Exception as e:
        logger.error(f"Error checking maintenance mode: {e}")
        return False


_VAULT_REJOIN_COOLDOWN_SECS = 60


_vault_rejoin_last_sent: dict[int, datetime] = {}


async def _send_vault_rejoin_message(message_or_callback, user_id: int, user_name: str) -> bool:
    """Send the vault-rejoin prompt ONLY when the 60s per-user cooldown has expired.
    Returns True if the message was sent, False if suppressed (in cooldown — silent drop)."""
    now = datetime.now(TZ)
    last = _vault_rejoin_last_sent.get(user_id)
    if last and (now - last).total_seconds() < _VAULT_REJOIN_COOLDOWN_SECS:
        # Still in cooldown — silently block without sending anything
        return False

    # Cooldown cleared — record timestamp and show the rejoin prompt
    _vault_rejoin_last_sent[user_id] = now
    user_data = get_user_verification_status(user_id)
    was_ever_verified = user_data.get('ever_verified', False)

    if was_ever_verified:
        # Old user who left the vault — identity + loss aversion
        await message_or_callback.answer(
            f"⚠️ **{_escape_md(user_name)}, your Vault access was revoked when you left.**\n\n"
            f"Every blueprint, every tool, every update that dropped since — you missed it.\n"
            f"The community kept growing. Your access didn't.\n\n"
            f"**The gap is still fixable. But only if you act now.**\n\n"
            f"Rejoining takes 5 seconds. Everything restores instantly.\n"
            "🛍️ **One tap. Full access. Back where you belong.**",
            reply_markup=get_verification_keyboard(user_id, user_data, show_all=False),
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        # New user who never joined — reciprocity + FOMO + social proof
        await message_or_callback.answer(
            f"🔒 **{_escape_md(user_name)}, you already claimed your free content.**\n\n"
            f"You got value from us. Now there's one small thing we ask in return:\n"
            f"Join the Vault — the free Telegram channel where everything actually happens.\n\n"
            f"Members right now are getting:\n"
            f"📂 **New blueprints** — dropped directly, no hunting required.\n"
            f"🤖 **Exclusive AI tools** — private scripts the public never sees.\n"
            f"🛍️ **Vault-only strategies** — for people who are actually serious.\n\n"
            f"It's free. It's one tap. And hundreds of people just like you already did it.\n\n"
            "*The only question is: why are you still on the outside?*",
            reply_markup=get_verification_keyboard(user_id, user_data, show_all=True),
            parse_mode=ParseMode.MARKDOWN
        )
    return True


async def check_if_banned(user_id: int) -> dict | None:
    """Check if user is banned. Returns ban doc if banned, None otherwise. Auto-unbans expired temporary bans."""
    try:
        # Only check bans that apply to Bot 1 (exclude bans scoped to bot2 admin panel only)
        ban_doc = col_banned_users.find_one({"user_id": user_id, "scope": {"$ne": "bot2"}})
        
        if ban_doc:
            # Check if it's a temporary ban that has expired (handles both naive local and aware UTC timestamps)
            if ban_doc.get('ban_type') == 'temporary' and ban_doc.get('ban_expires'):
                _exp_dt = normalize_local_dt(ban_doc['ban_expires'])
                if _exp_dt and now_local() > _exp_dt:
                    # Temporary ban has expired - auto-unban
                    col_banned_users.delete_one({"user_id": user_id})
                    invalidate_ban_cache(user_id)
                    logger.info(f"Auto-unbanned user {user_id} - temporary ban expired")
                    return None  # User is no longer banned
            
            # Ban is still active
            return ban_doc
        
        return None
    except Exception as e:
        logger.error(f"Ban check failed for user {user_id}: {e}")
        return None


async def _require_vault(message: types.Message) -> bool:
    """
    Returns True if user is an active vault member.
    Sends a locked-menu message and returns False otherwise.
    Called at the top of every major button handler.
    """
    user_id  = message.from_user.id
    user_rec = col_user_verification.find_one({"user_id": user_id}, {"vault_joined": 1, "ever_verified": 1})
    if user_rec and user_rec.get("vault_joined"):
        return True   # ✅ In vault — allow

    # Not in vault
    was_ever_in = bool((user_rec or {}).get("ever_verified"))
    vault_kb    = get_verification_keyboard(user_id, {}, show_all=not was_ever_in)

    if was_ever_in:
        msg = (
            "🔐 *Vault Access Required*\n\n"
            "You left the MSA Vault, so your menu is fully locked.\n\n"
            "Everything — your credits, referral link, blueprints, and tools — "
            "is waiting for you on the other side.\n\n"
            "*One tap. Rejoin now and your menu unlocks instantly.*"
        )
    else:
        msg = (
            "🔒 *Menu Locked*\n\n"
            "The MSA NODE system is exclusive to Vault members.\n\n"
            "Join the free Vault to unlock:\n"
            "• 📂 Full Blueprint Library\n"
            "• 🛍️ Reward Store & Credits\n"
            "• 🤝 Referral Rewards\n"
            "• 🤖 AI Tools & more\n\n"
            "*Join the Vault below — it's free and instant.*"
        )
    await message.answer(msg, reply_markup=vault_kb, parse_mode=ParseMode.MARKDOWN)
    return False
