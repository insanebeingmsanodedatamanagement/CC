"""Bot 1 module: `bot1.middlewares.anti_flood`."""
from typing import Any
from typing import Awaitable
from aiogram import BaseMiddleware
from typing import Callable
from typing import Dict
from aiogram.types import ReplyKeyboardRemove
from aiogram.types import TelegramObject
from datetime import datetime
import html
import os
import time
from datetime import timedelta
from aiogram import types

from bot1.config import _BAN_CACHE_TTL_SECS, _ban_cache, user_last_command, DISABLE_CROSS_BOT_ALERTS, OWNER_ID, TZ, _FREEZE_TRIGGER, _FREEZE_WINDOW, _NOTICE_THROTTLE_SECS, _WARNING_1_DURATION, _WARNING_2_DURATION, _WARNING_DECAY_SECS, _freeze_tracker, bot, invalidate_ban_cache, logger, now_local
from bot1.database import col_banned_users, col_msa_ids, db
from bot1.middlewares.terminal_log import log_to_terminal

async def auto_ban_spammer(user_id: int, user_name: str, username: str, msa_id: str = ""):
    """Execute automated permanent ban when user breaks Warning 3.
    - Records permanent ban in bot1_banned_users, bot3_banned_users, and bot1_permanently_banned_msa.
    - Removes reply keyboard from user and sends official ban message.
    - Sends high-priority alert to Owner in Bot 1.
    - Sends high-priority alert to Master Admin in Bot 3 (via BOT_3_TOKEN).
    - Logs to bot2_live_terminal_logs.
    """
    try:
        now = now_local()
        timestamp_12h = datetime.now(TZ).strftime("%I:%M:%S %p")
        if not msa_id and col_msa_ids is not None:
            try:
                msa_doc = col_msa_ids.find_one({"user_id": user_id}, {"msa_id": 1})
                if msa_doc:
                    msa_id = msa_doc.get("msa_id", "")
            except Exception:
                pass

        reason = "Auto-Ban: Exceeded flood / spam warnings (Warning 3 breach)"

        # 1. Update col_banned_users (bot1_banned_users)
        invalidate_ban_cache(user_id)
        if col_banned_users is not None:
            col_banned_users.update_one(
                {"user_id": user_id},
                {"$set": {
                    "user_id": user_id,
                    "msa_id": msa_id,
                    "first_name": user_name,
                    "username": username,
                    "banned_at": now,
                    "banned_by": "System (Anti-Flood Auto-Ban)",
                    "reason": reason,
                    "ban_type": "permanent",
                    "scope": "all"
                }},
                upsert=True
            )

        # 2. Archive snapshot in bot1_permanently_banned_msa
        try:
            db["bot1_permanently_banned_msa"].update_one(
                {"user_id": user_id},
                {"$set": {
                    "user_id": user_id,
                    "msa_id": msa_id,
                    "first_name": user_name,
                    "username": username,
                    "banned_at": now,
                    "banned_by": "System (Anti-Flood Auto-Ban)",
                    "reason": reason
                }},
                upsert=True
            )
        except Exception as _pe:
            logger.warning(f"[AUTO-BAN] Archive snapshot failed: {_pe}")

        # 3. Also mark in bot3_banned_users for cross-bot synchronization
        try:
            db["bot3_banned_users"].update_one(
                {"user_id": user_id},
                {"$set": {
                    "user_id": user_id,
                    "user_name": user_name,
                    "username": username,
                    "banned_by": "SYSTEM (Bot 1 Anti-Flood)",
                    "banned_at": now,
                    "reason": reason,
                    "status": "banned"
                }},
                upsert=True
            )
        except Exception as _b3_db_err:
            logger.warning(f"[AUTO-BAN] Bot 3 DB ban sync failed: {_b3_db_err}")

        # 4. Inform user and remove keyboard
        try:
            await bot.send_message(
                user_id,
                "🚫 <b>ACCOUNT PERMANENTLY BANNED</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Your account has been automatically permanently banned due to repeated flood and spam violations exceeding 3 warnings.\n\n"
                "All access to bot features, content, and rewards has been permanently revoked.\n"
                "<i>This violation has been logged across the network.</i>",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML"
            )
        except Exception as _ue:
            logger.warning(f"[AUTO-BAN] User notice failed: {_ue}")

        # 5. Notify Owner in Bot 1
        if OWNER_ID:
            try:
                user_mention = f"@{username}" if username else f"<code>{user_id}</code>"
                await bot.send_message(
                    OWNER_ID,
                    f"🚨 <b>AUTO-BAN TRIGGERED — 3RD WARNING BREACH</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"👤 <b>User:</b> {user_mention} (ID: <code>{user_id}</code>)\n"
                    f"🆔 <b>MSA ID:</b> <code>{msa_id or 'Unallocated'}</code>\n"
                    f"📛 <b>Name:</b> {html.escape(user_name or 'Unknown')}\n"
                    f"🕐 <b>Time:</b> {timestamp_12h}\n"
                    f"⚠️ <b>Reason:</b> {reason}\n"
                    f"📊 <b>Offense:</b> 3rd Strike (Permanent Ban Applied)\n\n"
                    "🔒 <i>User is permanently banned in DB. Keyboard removed.</i>",
                    parse_mode="HTML"
                )
            except Exception as _oe:
                logger.warning(f"[AUTO-BAN] Bot 1 owner alert failed: {_oe}")

        # 6. Notify Master Admin in Bot 3 (skipped when DISABLE_CROSS_BOT_ALERTS is active in test mode)
        bot_3_token = os.getenv("BOT_3_TOKEN")
        master_admin_id = int(os.getenv("MASTER_ADMIN_ID") or os.getenv("OWNER_ID") or 0)
        if not DISABLE_CROSS_BOT_ALERTS and bot_3_token and master_admin_id:
            try:
                from aiogram import Bot as _Bot3
                async with _Bot3(token=bot_3_token) as bot3_client:
                    user_mention = f"@{username}" if username else f"<code>{user_id}</code>"
                    await bot3_client.send_message(
                        master_admin_id,
                        f"🚨 <b>AUTO-BAN ALERT (BOT 1 ANTI-FLOOD DEFENSE)</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"👤 <b>User:</b> {user_mention} (ID: <code>{user_id}</code>)\n"
                        f"🆔 <b>MSA ID:</b> <code>{msa_id or 'Unallocated'}</code>\n"
                        f"📛 <b>Name:</b> {html.escape(user_name or 'Unknown')}\n"
                        f"🕐 <b>Time:</b> {timestamp_12h}\n"
                        f"⚠️ <b>Reason:</b> Exceeded 3 flood/spam warnings on Bot 1\n"
                        f"📊 <b>Status:</b> Auto-banned permanently in shared database\n\n"
                        "🔒 <i>All Bot 1 & Bot 3 services locked for this user.</i>",
                        parse_mode="HTML"
                    )
                logger.info(f"[AUTO-BAN] Notified Bot 3 master admin about user {user_id}")
            except Exception as _b3e:
                logger.warning(f"[AUTO-BAN] Bot 3 admin alert failed: {_b3e}")

        # 7. Log to terminal
        log_to_terminal("AUTO_BAN", user_id, f"Auto-Ban 3rd strike: {user_id} ({user_name})")
        logger.warning(f"[AUTO-BAN] User {user_id} ({user_name}) AUTO-BANNED on 3rd warning breach.")

    except Exception as e:
        logger.error(f"[AUTO-BAN] Fatal error executing auto-ban for {user_id}: {e}")


_MEDIA_GROUP_TTL_SECS = 15.0
_seen_media_groups: dict[str, float] = {}  # media_group_id -> first-seen ts
_PRUNE_EVERY_N_EVENTS = 2000
_event_counter = {"n": 0}


def _prune_trackers(now: float) -> None:
    """Drop idle, clean users and expired album ids so RAM never grows unbounded."""
    for uid in [u for u, st in _freeze_tracker.items()
                if st.get("warnings", 0) == 0
                and now >= st.get("frozen_until", 0)
                and now - st.get("last_tap", now) > 600]:
        _freeze_tracker.pop(uid, None)
    for gid in [g for g, ts in _seen_media_groups.items() if now - ts > _MEDIA_GROUP_TTL_SECS]:
        _seen_media_groups.pop(gid, None)
    for uid in [u for u, ts in user_last_command.items() if now - ts > 3600]:
        user_last_command.pop(uid, None)
    for uid in [u for u, (ts, _doc) in _ban_cache.items() if now - ts > _BAN_CACHE_TTL_SECS]:
        _ban_cache.pop(uid, None)


class AntiFloodMiddleware(BaseMiddleware):
    """
    Global Anti-Flood & 3-Warning Middleware.
    Enforces progressive warnings with exact cooldown timers:
      - Warning 1: 60s freeze with live countdown timer
      - Warning 2: 180s (3m) freeze with live countdown timer + FINAL WARNING alert
      - Warning 3: AUTOMATIC PERMANENT BAN + DB update + Admin alerts to Bot 1 & Bot 3!
    Throttles active-freeze notifications to max 1 message per 4s to prevent Telegram flood limits.
    Guarantees NO DUPLICATES and accurate single-message responses.
    """
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user = data.get("event_from_user")
        if not user or not user.id:
            return await handler(event, data)
        # Exemption for bot owner
        if user.id == OWNER_ID:
            return await handler(event, data)

        is_message = isinstance(event, types.Message)
        is_callback = isinstance(event, types.CallbackQuery)
        if not is_message and not is_callback:
            return await handler(event, data)

        now = time.time()
        user_id = user.id

        _event_counter["n"] += 1
        if _event_counter["n"] % _PRUNE_EVERY_N_EVENTS == 0:
            _prune_trackers(now)

        state = _freeze_tracker.setdefault(user_id, {
            "warnings": 0,
            "frozen_until": 0.0,
            "freeze_duration": 0,
            "taps": 0,
            "window_start": now,
            "last_tap": now,
            "last_notice_at": 0.0,
        })

        # ── 1. ACTIVE FREEZE CHECK ──────────────────────────
        if now < state.get("frozen_until", 0):
            rem = int(max(0, state["frozen_until"] - now))
            if rem > 0:
                mins, secs = divmod(rem, 60)
                time_str = f"{mins}m {secs}s" if mins else f"{secs}s"
                unfreeze_dt = datetime.now(TZ) + timedelta(seconds=rem)
                unfreeze_str = unfreeze_dt.strftime("%I:%M:%S %p")
                w = state.get("warnings", 1)

                if is_callback:
                    try:
                        await event.answer(f"🧊 Cooldown active ({time_str} remaining).", show_alert=True)
                    except Exception:
                        pass
                elif is_message:
                    # Throttle reminder notices to at most once every 4 seconds (no duplicate spam)
                    if (now - state.get("last_notice_at", 0)) >= _NOTICE_THROTTLE_SECS:
                        state["last_notice_at"] = now
                        try:
                            warn_label = "2 of 3 — FINAL WARNING" if w == 2 else f"{w} of 3"
                            await event.answer(
                                f"🧊 <b>FLOOD PROTECTION ACTIVE</b>\n"
                                f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                                f"Too many rapid taps detected.\n\n"
                                f"⏳ <b>Remaining Cooldown:</b> {time_str} (until {unfreeze_str})\n"
                                f"⚠️ <b>Warning Level:</b> {warn_label}\n\n"
                                f"<i>Please do not spam buttons. Wait for the cooldown timer to expire.\n"
                                "If your internet is lagging, please wait a moment and tap once.</i>",
                                parse_mode="HTML"
                            )
                        except Exception:
                            pass
                return  # Block handler execution during freeze

        # ── 1b. ALBUMS COUNT AS ONE ACTION ──────────────────
        # Telegram delivers a 4-10 photo album as separate messages within
        # milliseconds; counting each one would auto-warn (and eventually ban)
        # an honest user sending screenshots to support.
        if is_message and event.media_group_id:
            gid = f"{user_id}:{event.media_group_id}"
            if gid in _seen_media_groups:
                return await handler(event, data)
            _seen_media_groups[gid] = now

        # ── 2. CLEAN BEHAVIOR DECAY ──────────────────────────
        # If user was clean for > 30 minutes, decay warning level by 1
        if (now - state.get("last_tap", now)) > _WARNING_DECAY_SECS and state.get("warnings", 0) > 0:
            state["warnings"] = max(0, state["warnings"] - 1)

        state["last_tap"] = now

        # ── 3. SLIDING WINDOW RAPID TAP TRACKING ─────────────
        if (now - state.get("window_start", 0)) > _FREEZE_WINDOW:
            state["taps"] = 1
            state["window_start"] = now
        else:
            state["taps"] += 1

        # ── 4. THRESHOLD BREACH CHECK ────────────────────────
        if state["taps"] >= _FREEZE_TRIGGER:
            state["taps"] = 0
            state["window_start"] = now
            state["warnings"] = state.get("warnings", 0) + 1
            w = state["warnings"]

            user_name = user.first_name or "Member"
            username = user.username or ""

            if w == 1:
                freeze_secs = _WARNING_1_DURATION
                state["frozen_until"] = now + freeze_secs
                state["freeze_duration"] = freeze_secs
                state["last_notice_at"] = now
                unfreeze_dt = datetime.now(TZ) + timedelta(seconds=freeze_secs)
                unfreeze_str = unfreeze_dt.strftime("%I:%M:%S %p")

                if is_callback:
                    try:
                        await event.answer("⚠️ Warning 1/3: 60s freeze activated due to rapid tapping.", show_alert=True)
                    except Exception:
                        pass
                elif is_message:
                    try:
                        await event.answer(
                            f"🧊 ⚠️ <b>ANTI-FLOOD WARNING 1/3</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"Too many rapid button taps detected.\n\n"
                            f"⏳ <b>Frozen For:</b> 1m 0s (until {unfreeze_str})\n"
                            f"⚠️ <b>Warning Level:</b> 1 of 3\n\n"
                            f"<i>Your actions are paused for 60 seconds. Please send one action at a time.\n"
                            "Continued rapid spamming will escalate to Warning 2 and an automated permanent ban.</i>",
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass
                logger.warning(f"🧊 FLOOD LOCK: User {user_id} frozen for 60s (Warning 1/3)")
                return  # Block handler

            elif w == 2:
                freeze_secs = _WARNING_2_DURATION
                state["frozen_until"] = now + freeze_secs
                state["freeze_duration"] = freeze_secs
                state["last_notice_at"] = now
                unfreeze_dt = datetime.now(TZ) + timedelta(seconds=freeze_secs)
                unfreeze_str = unfreeze_dt.strftime("%I:%M:%S %p")

                if is_callback:
                    try:
                        await event.answer("🚨 FINAL WARNING 2/3: 3m freeze! Continued spam will ban you.", show_alert=True)
                    except Exception:
                        pass
                elif is_message:
                    try:
                        await event.answer(
                            f"🧊 ⚠️ <b>ANTI-FLOOD WARNING 2/3 — FINAL WARNING</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"Persistent rapid button spam detected.\n\n"
                            f"⏳ <b>Frozen For:</b> 3m 0s (until {unfreeze_str})\n"
                            f"⚠️ <b>Warning Level:</b> 2 of 3 — FINAL WARNING\n\n"
                            "🚨 <b>CRITICAL WARNING:</b> You are on your final warning. If you flood or spam buttons again, your account will be <b>AUTOMATICALLY PERMANENTLY BANNED</b> immediately.",
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass
                logger.warning(f"🧊 FLOOD LOCK: User {user_id} frozen for 180s (Warning 2/3 FINAL WARNING)")
                return  # Block handler

            else:
                # w >= 3: 3rd Strike -> Automatic Permanent Ban!
                if is_callback:
                    try:
                        await event.answer("🚫 Account banned for repeated spamming.", show_alert=True)
                    except Exception:
                        pass
                await auto_ban_spammer(user_id, user_name, username)
                return  # Block handler

        # ── 5. CLEAN TAP: PROCEED TO HANDLER ─────────────────
        return await handler(event, data)
