"""Bot 1 module: `bot1.handlers.referrals`."""
from aiogram.filters import Command
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.enums import ParseMode
from aiogram import Router
import asyncio
import html
from aiogram import types

from bot1.config import make_bot_link
from bot1.database import col_suspended_features, col_user_verification
from bot1.keyboards import get_user_menu
from bot1.middlewares.terminal_log import log_to_terminal
from bot1.services.anti_spam import anti_spam, rate_limit, safe_delete_message
from bot1.services.credits import get_economy_settings
from bot1.services.referrals import _build_leaderboard_text, _build_referral_hub_text, build_referral_invite_copy
from bot1.services.verification import _require_vault, check_maintenance_mode, get_user_verification_status

leaderboard_router = Router(name="referrals_leaderboard")
referral_router = Router(name="referrals_hub")

@leaderboard_router.callback_query(F.data == "earn_guide_info")
async def earn_guide_callback(callback: types.CallbackQuery):
    """Pop-up guide: how to earn more MSA Credits. Shown as alert, no message clutter."""
    await callback.answer(
        "💡 Earn Credits:\n"
        "📸 New IG link → credits\n"
        "▶️ New YT link → credits\n"
        "🔑 New MSA code → credits\n"
        "🤝 Refer a friend (stays 48h) → big credits\n\n"
        "Each new piece of content = new credits.\n"
        "Repeats don't count.",
        show_alert=True
    )


@leaderboard_router.callback_query(F.data == "show_leaderboard")
async def leaderboard_callback(callback: types.CallbackQuery):
    """Show public leaderboard via inline button with animation."""
    try:
        await callback.message.edit_text("🏆 *Loading leaderboard...*", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(0.1)
    except Exception:
        pass

    text = _build_leaderboard_text()
    kb_rows = [[
        InlineKeyboardButton(text="🔄 Refresh", callback_data="show_leaderboard"),
        InlineKeyboardButton(text="🤝 My Referral Hub", callback_data="ref_page_1"),
    ]]
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    try:
        await callback.message.edit_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)
    except Exception:
        pass
        
    try:
        await callback.answer("✅ Leaderboard loaded")
    except Exception:
        pass


@leaderboard_router.message(Command("leaderboards"))
@anti_spam("leaderboards")
async def leaderboards_cmd(message: types.Message, state: FSMContext):
    """Show public leaderboard via /leaderboards command with anti-spam & loading."""
    try:
        if await check_maintenance_mode(message):
            return
    except Exception:
        pass

    try:
        anim = await message.answer("🏆 Loading leaderboard...")
        await asyncio.sleep(0.1)
        text = _build_leaderboard_text()
        kb_rows = [[
            InlineKeyboardButton(text="🔄 Refresh", callback_data="show_leaderboard"),
            InlineKeyboardButton(text="🤝 My Referral Hub", callback_data="ref_page_1"),
        ]]
        kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
        await anim.edit_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)
    except Exception:
        pass


@referral_router.message(F.text == "🤝 REFERRAL")
@rate_limit(cooldown=3.0)
@anti_spam("referral")
async def referral_handler(message: types.Message):
    """Shows referral link, live confirmed/pending tracking, and reward info."""
    user_id = message.from_user.id
    if not await _require_vault(message): return  # 🔒 Vault guard
    
    # Check suspended features
    suspend_doc = col_suspended_features.find_one({"user_id": user_id})
    if suspend_doc and "REFERRAL" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nReferral access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    if await check_maintenance_mode(message):
        return

    user_data = col_user_verification.find_one(
        {"user_id": user_id}, {"vault_joined": 1, "first_name": 1}
    )
    if not user_data or not user_data.get("vault_joined"):
        await message.answer(
            "🔒 *Referral Program — Vault Members Only*\n\n"
            "This feature unlocks the moment you join the *MSA NODE Vault*.\n"
            "One tap. Free. Permanent.",
            reply_markup=get_user_menu(user_id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 🎬 FAST REFERRAL LOADING
    msg = await message.answer("🤝 Loading your referral hub...")
    await asyncio.sleep(0.1)
    await safe_delete_message(msg)

    referral_link = make_bot_link(f"ref_{user_id}")
    name = user_data.get("first_name") or message.from_user.first_name or "Agent"

    # ── Live referral tracking ──
    text, markup = _build_referral_hub_text(user_id, name, referral_link, 1)

    await message.answer(text, parse_mode=ParseMode.MARKDOWN, reply_markup=markup)
    log_to_terminal("REFERRAL_VIEW", user_id, "Viewed referral hub", name)


@referral_router.callback_query(F.data.startswith("ref_page_"))
async def handle_referral_pagination(callback: types.CallbackQuery):
    """Updates the referral hub text and keyboard when paginating or refreshing."""
    user_id = callback.from_user.id
    try:
        page = int(callback.data.split("_")[-1])
    except Exception:
        page = 1
        
    user_data = get_user_verification_status(user_id)
    if not user_data or not user_data.get("vault_joined"):
        await callback.answer("❌ Access denied. Join the Vault first.", show_alert=True)
        return

    name = user_data.get("first_name") or callback.from_user.first_name or "Agent"
    referral_link = make_bot_link(f"ref_{user_id}")

    text, markup = _build_referral_hub_text(user_id, name, referral_link, page)
    
    try:
        await callback.message.edit_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=markup)
        await callback.answer("✅ Stats Updated")
    except Exception as e:
        if "message is not modified" in str(e).lower():
            await callback.answer("✅ Already up to date")
        else:
            await callback.answer("⚠️ Failed to update stats")


@referral_router.callback_query(F.data == "ref_copy_invite")
async def handle_referral_copy_invite(callback: types.CallbackQuery):
    """Sends a universal 1-tap copyable <pre> invite block (works on Telegram Web, Desktop, iOS & Android)."""
    user_id = callback.from_user.id
    user_data = get_user_verification_status(user_id)
    if not user_data or not user_data.get("vault_joined"):
        await callback.answer("❌ Access denied. Join the Vault first.", show_alert=True)
        return

    settings = get_economy_settings()
    bonus_pts = settings["referred_bonus"]
    referral_link = make_bot_link(f"ref_{user_id}")
    _, full_invite_text = build_referral_invite_copy(referral_link, bonus_pts)

    await callback.message.answer(
        f"📋 <b>Tap the box below to copy & share anywhere:</b>\n\n"
        f"<pre>{html.escape(full_invite_text)}</pre>",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )
    await callback.answer("📋 Ready to copy!")


@referral_router.callback_query(F.data == "ref_noop")
async def handle_referral_noop(callback: types.CallbackQuery):
    """Dismisses the spinner for the page indicator button."""
    await callback.answer()
