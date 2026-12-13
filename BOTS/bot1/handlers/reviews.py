"""Bot 1 module: `bot1.handlers.reviews`."""
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram import Router
import asyncio
from aiogram import types

from bot1.config import CHANNEL_ID, DISABLE_CROSS_BOT_ALERTS, REVIEWS_CHANNEL, _escape_md, bot, logger, now_local, safe_format_date, safe_parse_dt
from bot1.database import col_reviews, col_suspended_features, col_user_verification
from bot1.keyboards import get_user_menu, get_verification_keyboard
from bot1.middlewares.terminal_log import log_to_terminal
from bot1.services.anti_spam import _check_freeze, safe_delete_message
from bot1.services.verification import _require_vault, check_maintenance_mode, get_user_verification_status
from bot1.states import ReviewStates

router = Router(name="reviews")

_STAR_MAP = {
    "⭐ 1 Star":      1,
    "⭐⭐ 2 Stars":    2,
    "⭐⭐⭐ 3 Stars":  3,
    "⭐⭐⭐⭐ 4 Stars": 4,
    "⭐⭐⭐⭐⭐ 5 Stars": 5,
}


_STAR_EMOJIS = {1: "⭐", 2: "⭐⭐", 3: "⭐⭐⭐", 4: "⭐⭐⭐⭐", 5: "⭐⭐⭐⭐⭐"}


_BAD_WORDS = {
    "fuck", "shit", "bitch", "asshole", "bastard", "cunt", "dick", "pussy",
    "cock", "whore", "slut", "nigger", "nigga", "faggot", "fag", "retard",
    "idiot", "moron", "stupid", "dumb", "scam", "fraud", "fake", "liar",
    "cheat", "robbery", "theft", "suck", "sucks", "pathetic", "garbage",
    "trash", "bullshit", "bs", "wtf", "damn", "hell", "cringe", "useless",
    "horrible", "worst", "terrible", "awful", "disgusting", "filth",
}


def _contains_bad_words(text: str) -> bool:
    """Check if review text contains any profanity or slurs."""
    words = text.lower().split()
    return any(w.strip(".,!?;:'\"()") in _BAD_WORDS for w in words)


def _build_star_keyboard() -> ReplyKeyboardMarkup:
    """Return 2-column star selection reply keyboard."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⭐ 1 Star"),       KeyboardButton(text="⭐⭐ 2 Stars")],
            [KeyboardButton(text="⭐⭐⭐ 3 Stars"),   KeyboardButton(text="⭐⭐⭐⭐ 4 Stars")],
            [KeyboardButton(text="⭐⭐⭐⭐⭐ 5 Stars")],
            [KeyboardButton(text="❌ Cancel Review")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


@router.message(F.text.regexp(r"(?i).*RATE AGENT\s*$"))
async def rate_agent_handler(message: types.Message, state: FSMContext):
    """Entry point for the rating flow — vault members only."""
    user_id = message.from_user.id
    logger.info(f"[RATE_AGENT] Button pressed by user {user_id}")
    if not await _require_vault(message): return  # 🔒 Vault guard

    # Check suspended features
    suspend_doc = col_suspended_features.find_one({"user_id": user_id})
    if suspend_doc and "RATE_AGENT" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nRate Agent access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if await check_maintenance_mode(message):
        return
    if await _check_freeze(message):
        return

    # Vault-only gate
    user_rec = col_user_verification.find_one({"user_id": user_id}, {"vault_joined": 1, "first_name": 1})
    if not user_rec or not user_rec.get("vault_joined"):
        user_name = message.from_user.first_name or "User"
        user_data = get_user_verification_status(user_id)
        was_ever_verified = user_data.get('ever_verified', False)
        
        if was_ever_verified:
            await message.answer(
                f"🔒 **{_escape_md(user_name)}, ACCESS DENIED**\n\n"
                f"You walked away from the **MSA NODE Vault**.\n"
                f"That means you walked away from your ability to review the agent.\n\n"
                f"The system doesn't reward hesitation.\n"
                f"Every second you're out, you lose access to tools, blueprints, and your voice here.\n\n"
                f"**The choice is simple:**\n"
                f"• Stay out \u2192 Stay locked out.\n"
                f"• Get back in \u2192 Regain full access.\n\n"
                "🛍️ **Rejoin the Vault. Reclaim your access.**",
                reply_markup=get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, the **Rate Agent** feature is exclusive to Vault Members.\n\n"
                f"We don't take feedback from tourists. We only take reviews from the people "
                f"who are actually inside using the tools, reading the blueprints, and doing the work.\n\n"
                "Join the Vault to unlock this feature and see what everyone else is talking about.",
                reply_markup=get_verification_keyboard(user_id, user_data, show_all=True),
                parse_mode=ParseMode.MARKDOWN
            )
        return

    # 1-year cooldown: one review per user per year
    existing = col_reviews.find_one(
        {"user_id": user_id},
        sort=[("submitted_at", -1)]
    )
    if existing:
        from datetime import timedelta
        _last = safe_parse_dt(existing.get("submitted_at"))
        _now_nv = now_local().replace(tzinfo=None) if hasattr(now_local(), 'replace') and now_local().tzinfo else now_local()
        _last_nv = _last.replace(tzinfo=None) if _last and hasattr(_last, 'replace') and _last.tzinfo else _last
        if _last_nv and (_now_nv - _last_nv) < timedelta(days=365):
            _days_left = int(365 - (_now_nv - _last_nv).total_seconds() / 86400)
            
            # Fetch past review data
            _past_stars = existing.get("stars", 5)
            _past_star_str = _STAR_EMOJIS.get(_past_stars, "⭐" * _past_stars)
            _past_text = existing.get("review_text", "No text provided.")
            _past_date = safe_format_date(_last, '%b %d, %Y', 'Recently')
            
            # Fast existing review lookup
            _anim = await message.answer("🔄 *Loading your review...*", parse_mode=ParseMode.MARKDOWN)
            await asyncio.sleep(0.12)
            await safe_delete_message(_anim)
            
            raw_name = user_rec.get("first_name") or message.from_user.first_name or "there"
            name = str(raw_name)[:30]
            
            await message.answer(
                f"🛡️ *Vault Security: Feedback Locked*\n\n"
                f"{_escape_md(name)}, your voice has already been recorded.\n"
                f"To maintain extreme integrity, the system locks reviews to 1 per year.\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📝 *Archived Record ({_past_date}):*\n"
                f"{_past_star_str} *{_past_stars}/5 Stars*\n"
                f"_{_escape_md(_past_text)}_\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🔒 *Status:* Locked\n"
                f"⏳ *Unlock in:* {_days_left} days",
                parse_mode=ParseMode.MARKDOWN
            )
            return

    # 🎬 FAST RATING OPEN
    anim = await message.answer("⭐ Opening rating panel...")
    await asyncio.sleep(0.1)
    await safe_delete_message(anim)

    # Truncate name to 30 chars to strictly prevent Telegram Markdown length limit errors
    raw_name = user_rec.get("first_name") or message.from_user.first_name or "Agent"
    name = str(raw_name)[:30]
    
    await message.answer(
        f"⭐ *{_escape_md(name)}, rate the MSA NODE Agent V2*\n\n"
        f"How many stars would you give this agent?\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Tap a rating below 👇",
        reply_markup=_build_star_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )
    await state.set_state(ReviewStates.waiting_for_stars)
    log_to_terminal("REVIEW_START", user_id, "Opened rating flow", name)


@router.message(ReviewStates.waiting_for_stars, ~F.text.startswith("/"))
async def handle_star_selection(message: types.Message, state: FSMContext):
    """Captures the star selection and asks for a written review."""
    from bot1.handlers.store import _route_main_menu_if_pressed
    if await _route_main_menu_if_pressed(message, state):
        return
    user_id = message.from_user.id
    text = (message.text or "").strip()

    if text in {"❌ Cancel Review", "🔙 BACK TO MENU", "🏠 MAIN MENU"}:
        await state.clear()
        await message.answer(
            "❌ Review cancelled.",
            reply_markup=get_user_menu(user_id)
        )
        return

    stars = _STAR_MAP.get(text)
    if not stars:
        await message.answer(
            "⚠️ Please tap one of the star buttons below.",
            reply_markup=_build_star_keyboard()
        )
        return

    await state.update_data(stars=stars)

    # 🎬 STAR LOCK-IN — counts up to selected stars then locks
    star_str = _STAR_EMOJIS[stars]
    anim = await message.answer("⭐")
    for i in range(2, stars + 1):
        await asyncio.sleep(0.18)
        await anim.edit_text("⭐" * i)
    await asyncio.sleep(0.2)
    await anim.edit_text(f"🔒 {star_str} — Locked in")
    await asyncio.sleep(0.4)
    await safe_delete_message(anim)

    cancel_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Cancel Review")]],
        resize_keyboard=True
    )
    await message.answer(
        f"{star_str} *{stars} star{'s' if stars > 1 else ''} — noted.*\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Now tell us what you think. Write a short, honest review:\n\n"
        f"_Keep it clean and genuine — spam, links, and documents are not allowed._\n\n"
        "`Type your review below 👇`",
        reply_markup=cancel_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    await state.set_state(ReviewStates.waiting_for_review_text)


@router.message(ReviewStates.waiting_for_review_text, ~F.text.startswith("/"))
async def handle_review_text(message: types.Message, state: FSMContext):
    """Validates review text, saves to DB, and optionally forwards to channel."""
    from bot1.handlers.store import _route_main_menu_if_pressed
    if await _route_main_menu_if_pressed(message, state):
        return
    user_id = message.from_user.id
    name = message.from_user.first_name or "Agent"

    # Cancel
    if message.text and message.text.strip() in {"❌ Cancel Review", "🔙 BACK TO MENU", "🏠 MAIN MENU"}:
        await state.clear()
        await message.answer("❌ Review cancelled.", reply_markup=get_user_menu(user_id))
        return

    # Block non-text messages (documents, photos, stickers, audio, etc.)
    if not message.text:
        await message.answer(
            "🚫 *Only text reviews are allowed.*\n\n"
            "Please type your review as plain text — no files, photos, or stickers.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    review_text = message.text.strip()

    # ── Strict length + quality validation ──
    word_list = review_text.split()
    unique_words = set(w.lower() for w in word_list)

    if len(word_list) < 5:
        await message.answer(
            "\u26a0\ufe0f *Too short.* Please write at least *5 words* for a genuine review.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if len(review_text) > 500:
        await message.answer(
        f"\u26a0\ufe0f *Too long.* Keep your review under 500 characters.\n"
        f"_({len(review_text)} chars used \u2014 trim it down a little.)_",
        parse_mode=ParseMode.MARKDOWN
        )
        return

    # Anti-spam: flag reviews that repeat the same 1-2 words over and over
    if len(unique_words) <= 2 and len(word_list) > 5:
        await message.answer(
            "\U0001f6ab *Spam detected.* Please write a genuine, original review.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Bad-word filter
    if _contains_bad_words(review_text):
        await message.answer(
            "🚫 *Your review contains inappropriate language.*\n\n"
            "Please keep your feedback respectful and professional.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Block URL/link patterns
    import re as _re_mod
    if _re_mod.search(r"https?://|t\.me/|www\.", review_text, _re_mod.IGNORECASE):
        await message.answer(
            "🚫 *Links are not allowed in reviews.*\n\n"
            "Please share your honest thoughts without external links.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Retrieve star selection from state
    data = await state.get_data()
    stars = data.get("stars", 5)
    await state.clear()

    # Save to DB
    username = message.from_user.username or "unknown"
    review_doc = {
        "user_id":      user_id,
        "first_name":   name,
        "username":     username,
        "stars":        stars,
        "review_text":  review_text,
        "submitted_at": now_local(),
        "forwarded":    False,
    }
    col_reviews.replace_one(
        {"user_id": user_id},
        review_doc,
        upsert=True
    )

    # 🎬 FAST REVIEW SUBMIT
    star_str = _STAR_EMOJIS[stars]
    anim = await message.answer("📝 Saving your review...")
    await asyncio.sleep(0.12)
    await anim.edit_text("✅ Review saved!")
    await asyncio.sleep(0.12)
    await safe_delete_message(anim)

    # Confirmation to user
    await message.answer(
        f"✅ *Review submitted. Thank you, {_escape_md(name)}!*\n\n"
        f"Your rating: {star_str} *({stars}/5)*\n\n"
        "_Your feedback helps improve the MSA NODE Agent V2 for the entire community._",
        reply_markup=get_user_menu(user_id),
        parse_mode=ParseMode.MARKDOWN
    )
    log_to_terminal("REVIEW_SUBMIT", user_id, f"{stars}★ review submitted", name)

    # Forward all reviews to the reviews channel
    asyncio.create_task(_forward_review_to_channel(
        user_id, name, username, stars, review_text
    ))


async def _forward_review_to_channel(
    user_id: int, name: str, username: str, stars: int, review_text: str
) -> None:
    """
    Forwards every review to the REVIEWS_CHANNEL using HTML (safe, no crash on special chars).
    Non-blocking — called as asyncio.create_task.
    """
    try:
        if DISABLE_CROSS_BOT_ALERTS or not REVIEWS_CHANNEL:
            logger.info(f"[REVIEW] Skipped public channel forward in test/isolated mode for {user_id}")
            return
        star_str = _STAR_EMOJIS.get(stars, "⭐" * stars)
        handle = f"@{username}" if username and username != "unknown" else f"User #{user_id}"

        # Get live member count for context
        try:
            _vc = await bot.get_chat_member_count(CHANNEL_ID)
            _vc_str = f"{_vc:,}"
        except Exception:
            _vc_str = "—"

        # Truncate if massive
        display_text = review_text
        if len(review_text) > 2000:
            display_text = review_text[:2000] + "..."

        # HTML — immune to Markdown parse crashes
        def _h(text: str) -> str:
            """Escape for HTML."""
            return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        channel_msg = (
            f"⭐ <b>NEW AGENT REVIEW</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{star_str} <b>{stars}/5 Stars</b>\n\n"
            f"👤 <b>From:</b> {_h(name)} ({_h(handle)})\n"
            f"🕐 <b>Submitted:</b> {now_local().strftime('%b %d, %Y · %I:%M %p')}\n\n"
            f"💬 <b>Review:</b>\n<i>{_h(display_text)}</i>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 Vault Members: <b>{_vc_str}</b>\n"
            "🤖 MSA NODE Agent V2"
        )

        await bot.send_message(
            REVIEWS_CHANNEL,
            channel_msg,
            parse_mode="HTML"
        )

        # Mark as forwarded in DB
        col_reviews.update_one(
            {"user_id": user_id},
            {"$set": {"forwarded": True}}
        )
        logger.info(f"[REVIEW] Forwarded {stars}★ review from {user_id} to {REVIEWS_CHANNEL}")
    except Exception as e:
        logger.warning(f"[REVIEW] Failed to forward review from {user_id}: {e}")
