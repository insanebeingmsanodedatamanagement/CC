"""Bot 1 module: `bot1.handlers.menu`."""
from aiogram.filters import Command
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram import Router
from aiogram.filters import StateFilter
import asyncio
from aiogram import types

from bot1.config import ANIM_FAST, ANIM_MEDIUM, OWNER_ID, _escape_md, logger, now_local
from bot1.database import col_banned_users, col_msa_ids, col_suspended_features, db
from bot1.handlers.support import _require_vault_check
from bot1.keyboards import get_banned_user_keyboard, get_user_menu, get_verification_keyboard
from bot1.services.anti_spam import _check_freeze, anti_spam, rate_limit, safe_delete_message
from bot1.services.verification import _require_vault, check_channel_membership, check_if_banned, check_maintenance_mode, get_user_verification_status
from bot1.states import GuideStates, RulesStates, SearchCodeStates

router = Router(name="menu")

async def _handle_main_tutorial_request(message: types.Message, state: FSMContext):
    """Shared tutorial flow used by both menu and state-escape routing."""
    if not await _require_vault(message): return  # 🔒 Vault guard
    if await _check_freeze(message):
        return
    if await check_maintenance_mode(message):
        return

    user_id = message.from_user.id
    ban_doc = await check_if_banned(user_id)
    if ban_doc:
        await message.answer(
            "🚫 **ACCESS DENIED**\n\nYou are banned.",
            reply_markup=get_banned_user_keyboard(ban_doc.get("ban_type", "permanent")),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    suspend_doc = col_suspended_features.find_one({"user_id": user_id})
    if suspend_doc and "TUTORIAL" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nTutorial access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    is_vault = await check_channel_membership(user_id)
    if not is_vault:
        user_data = get_user_verification_status(user_id)
        was_ever_verified = user_data.get('ever_verified', False)
        user_name = message.from_user.first_name or "User"
        
        if was_ever_verified:
            await message.answer(
                f"🔒 **{_escape_md(user_name)}, TUTORIAL IS VAULT-EXCLUSIVE**\n\n"
                f"The tutorial video is reserved for verified vault members.\n\n"
                f"Rejoin the vault to unlock it instantly.\n\n"
                "🛍️ **Rejoin. Watch. Learn.**",
                reply_markup=get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, the **Tutorial** is exclusive to Vault Members.\n\n"
                f"📌 **Click the join button below** to unlock full access.\n\n"
                "_Once joined, all features will be available immediately._",
                reply_markup=get_verification_keyboard(user_id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        return

    await state.clear()

    msg = await message.answer("📺 Loading your tutorial...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)

    try:
        tut_doc = db["bot3_tutorials"].find_one({"type": "PK"})
        link = tut_doc.get("link") if tut_doc else None
    except Exception as e:
        logger.warning(f"Main menu tutorial lookup failed for {user_id}: {e}")
        link = None

    if not link:
        await message.answer(
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🎬 **AGENT TUTORIAL IS COMING**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "🛠️ **It's being prepared for you right now.**\n\n"
            "Your exclusive MSA NODE video guide is almost ready.\n"
            "When it drops, you'll find it right here — one tap away.\n\n"
            "In the meantime, your vault is fully unlocked:\n"
            "  📊 **Dashboard** — your MSA+ ID & live stats\n"
            "  🔍 **Search Code** — unlock exclusive content\n"
            "  🛍️ **Reward Store** — spend your credits for elite tools\n"
            "  🤝 **Referral** — share your link & earn rewards\n"
            "  🏆 **Leaderboards** — track the top earners\n"
            "  📖 **Agent Guide** — everything you need to know\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🔔 _Check back soon. It drops shortly!_ 🚀",
            reply_markup=get_user_menu(user_id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ WATCH MSA NODE AGENT V2 TUTORIAL", url=link)]
    ])
    await message.answer(
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🎬 **YOUR MSA NODE AGENT V2 TUTORIAL**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🛍️ **This video was made for you.**\n\n"
        "Everything you need to know about MSA NODE AGENT V2 —\n"
        "how it works, what you have access to, and\n"
        "exactly how to get the most from your membership.\n\n"
        "🎯 **One watch. Zero confusion. Full clarity.**\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "_Tap below and start right now ⬇️_",
        reply_markup=kb,
        parse_mode=ParseMode.MARKDOWN
    )
    await message.answer(
        "_Questions? **📞 SUPPORT** is always available 24/7._",
        reply_markup=get_user_menu(user_id),
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"User {user_id} accessed TUTORIAL from main menu")


@router.message(F.text == "📺 WATCH TUTORIAL")
@rate_limit(3.0)
@anti_spam("tutorial")
async def main_tutorial_handler(message: types.Message, state: FSMContext):
    """Handle 📺 TUTORIAL button from main menu."""
    if not await _require_vault(message): return  # 🔒 Vault guard
    await _handle_main_tutorial_request(message, state)


_RULES_PAGES = [
    # Page 1 / 3 — Introduction + Rule 1 (Conduct) + Rule 2 (Content Security)
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📜  **MSA NODE — MEMBER RULES**  ·  1 / 3\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "By accessing MSA NODE Agent V2 you confirm that you have **read, understood, and accepted "
        "every rule below** in full. These rules are binding from the moment you first interact "
        "with this agent. Ignorance of any rule is not a valid defence.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**⚖️  RULE 1 — CONDUCT & RESPECT**\n\n"
        "Every member is held to a high standard of conduct at all times.\n\n"
        "  • Treat every member, admin, and team representative with full respect — no exceptions\n"
        "  • Harassment, threats, hate speech, discrimination, or abusive language = **immediate ban**\n"
        "  • Impersonating MSA NODE admins, staff, or other members — strictly prohibited\n"
        "  • Do not argue against, publicly dispute, or undermine admin decisions — use 📞 SUPPORT\n"
        "  • Unsolicited promotion of other services, bots, or communities is forbidden\n"
        "  • Do not scheme, scam, or manipulate other members in any way\n\n"
        "  🔴 _Zero-tolerance violation — immediate permanent ban, no appeal_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🔐  RULE 2 — CONTENT SECURITY & VAULT CONFIDENTIALITY**\n\n"
        "The vault contains exclusive, proprietary content. Its protection is a shared responsibility.\n\n"
        "  • All vault PDFs, blueprints, guides, links, and files are **strictly confidential**\n"
        "  • Do NOT share, forward, upload, or distribute any vault content on any platform\n"
        "     _(Includes Telegram, WhatsApp, Instagram, TikTok, YouTube, Discord, and all others)_\n"
        "  • Do NOT screen-record, screenshot, or re-photograph vault content for redistribution\n"
        "  • Your **MSA+ ID** is personal and non-transferable — sharing it is a security violation\n"
        "  • Do not resell, re-package, or monetise any vault material in any form\n"
        "  • Sharing a direct link to vault content externally is treated as a deliberate breach\n\n"
        "  🔴 _Zero-tolerance violation — immediate permanent ban + legal referral if applicable_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Page 1 of 3_"
    ),
    # Page 2 / 3 — Rule 3 (Account Integrity) + Rule 4 (Agent Usage) + Rule 5 (Support Tickets)
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📜  **MSA NODE — MEMBER RULES**  ·  2 / 3\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🛡  RULE 3 — ACCOUNT INTEGRITY & PRIVACY**\n\n"
        "Your account and personal identity must be used responsibly.\n\n"
        "  • You may only hold **one active MSA NODE account** — duplicate accounts are prohibited\n"
        "  • Creating a new account to bypass a ban, suspension, or restriction is a serious violation\n"
        "  • Do not access, harvest, or attempt to store another member's personal data or MSA+ ID\n"
        "  • Do not share your Telegram account access with others to bypass access controls\n"
        "  • If your account has been compromised or misused, open a 📞 SUPPORT ticket immediately\n"
        "  • Report scam accounts, impersonation attempts, or suspicious links to the admin team at once\n\n"
        "  ⚠️ _Violation result: Account suspension or permanent ban depending on severity_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🤖  RULE 4 — AGENT USAGE & SYSTEM INTEGRITY**\n\n"
        "MSA NODE Agent V2 is a precision-engineered system — use it exactly as intended.\n\n"
        "  • Do not spam buttons, commands, or messages — rate limits are enforced and violations are logged\n"
        "  • Do not attempt to probe, reverse-engineer, stress-test, or exploit any part of this agent\n"
        "  • Automated scripts, macros, bots, or third-party tools interacting with this agent are **forbidden**\n"
        "  • One action at a time — rapid repeated presses will trigger automatic suspension\n"
        "  • Do not inject commands, payloads, or manipulated input into any agent field\n"
        "  • Attempting to access admin features or restricted content without authorisation is a violation\n"
        "  • All interactions with this agent are logged for security, moderation, and audit purposes\n\n"
        "  🔴 _Violation result: Immediate feature suspension or permanent ban_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🎫  RULE 5 — SUPPORT TICKETS**\n\n"
        "The support system is a resource — use it properly and professionally.\n\n"
        "  • Submit only genuine, clearly described issues — vague or spam tickets will be closed\n"
        "  • **One active ticket at a time** — duplicate submissions delay the queue for everyone\n"
        "  • Your ticket must include enough detail for the admin to act without back-and-forth questions\n"
        "  • ✅ Accepted: Text description · One photo with caption · One video (max 3 min, max 50 MB)\n"
        "  • ❌ Not accepted: Voice notes · Documents · GIFs · Stickers · Audio files\n"
        "  • Do not reopen a closed ticket for the same issue without new, relevant information\n"
        "  • Abusing or misusing the support system (e.g. false reports) is itself a rule violation\n\n"
        "  ⚠️ _Violation result: Ticket access suspended_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Page 2 of 3_"
    ),
    # Page 3 / 3 — Violations + Zero-Tolerance + Appeals + Update Notice
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📜  **MSA NODE — MEMBER RULES**  ·  3 / 3\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🚨  VIOLATIONS & ENFORCEMENT**\n\n"
        "MSA NODE operates a structured, logged, and consistently applied enforcement system.\n\n"
        "  ⚡  **STRIKE 1 — FORMAL WARNING**\n"
        "     A formal notice is issued. The relevant feature may be temporarily restricted.\n"
        "     The member is expected to course-correct immediately.\n"
        "     A repeat of the same violation escalates directly to Strike 2.\n\n"
        "  ⛔  **STRIKE 2 — FEATURE SUSPENSION**\n"
        "     All or selected features are suspended for a period set by the admin team.\n"
        "     The member retains access to 📞 SUPPORT only.\n"
        "     Suspension duration is non-negotiable once issued.\n\n"
        "  🔴  **STRIKE 3 — PERMANENT BAN**\n"
        "     Full removal from MSA NODE Agent V2 with no reinstatement.\n"
        "     The member's MSA+ ID is flagged and all associated accounts are blocked.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🔴  ZERO-TOLERANCE VIOLATIONS — IMMEDIATE PERMANENT BAN**\n"
        "_(No prior warning issued under any circumstance)_\n\n"
        "  › Scamming, defrauding, or manipulating vault members\n"
        "  › Redistributing, leaking, or monetising vault content\n"
        "  › Impersonating MSA NODE Agent V2, admins, or staff\n"
        "  › Hacking, exploiting, or compromising the bot or its infrastructure\n"
        "  › Creating duplicate accounts after a permanent ban\n"
        "  › Providing deliberately false information in an appeal\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📩  APPEALS PROCESS**\n\n"
        "If you believe an action on your account was issued in error:\n\n"
        "  ① Tap **📞 SUPPORT** in the main menu\n"
        "  ② Select the most relevant support category\n"
        "  ③ Tap **🎫 RAISE A TICKET**\n"
        "  ④ Title your ticket: _APPEAL — [Your MSA+ ID]_\n"
        "  ⑤ State clearly and honestly why you believe the action was incorrect\n"
        "  ⑥ Wait for an admin to review — do not open duplicate appeal tickets\n\n"
        "  ❌ _Appeals are rejected if:_\n"
        "  _› False information is provided_\n"
        "  _› The violation was zero-tolerance_\n"
        "  _› The same appeal was previously submitted and closed_\n"
        "  _› No MSA+ ID is included_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🤝  RULE 6 — REFERRAL PROGRAM INTEGRITY**\n\n"
        "The referral program is a privilege — it must be used honestly.\n\n"
        "  • Share your referral link only with real people you genuinely invite\n"
        "  • Do NOT create fake Telegram accounts to generate fraudulent referral confirmations\n"
        "  • Do NOT exchange, sell, or purchase referral confirmations in any form\n"
        "  • Do NOT use automation, bots, or scripts to simulate referral activity\n"
        "  • Referral fraud is actively monitored — patterns are detected automatically\n"
        "  • Rewards obtained through fraudulent referrals will be revoked\n\n"
        "  🔴 _Referral fraud = immediate permanent ban, no appeal_\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📌  RULES UPDATE NOTICE**\n\n"
        "These rules are subject to update at any time without prior personal notice.\n"
        "Continued use of MSA NODE Agent V2 constitutes full acceptance of the current version.\n"
        "Rule updates are announced in the vault channel.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2_\n"
        "_Every interaction confirms your acceptance of these rules._\n"
        "_Enforced: 24 / 7_"
    ),
]


def _rules_kb(page: int, total: int) -> ReplyKeyboardMarkup:
    """Navigation keyboard for MSA NODE Rules — PREV / NEXT / HOME."""
    row_nav = []
    if page > 1:
        row_nav.append(KeyboardButton(text="⬅️ PREV"))
    if page < total:
        row_nav.append(KeyboardButton(text="NEXT ➡️"))
    rows = []
    if row_nav:
        rows.append(row_nav)
    rows.append([KeyboardButton(text="🏠 MAIN MENU")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


@router.message(F.text == "📜 RULES")
@rate_limit(3.0)  # 3 second cooldown for rules
@anti_spam("rules")
async def rules_regulations(message: types.Message, state: FSMContext):
    """Handle Rules button — opens paginated rules starting at page 1."""
    if await _check_freeze(message): return
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Ban check
    ban_doc = await check_if_banned(message.from_user.id)
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        await message.answer(
            "🚫 **ACCESS DENIED**\n\nYou are banned.",
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Check suspended features
    suspend_doc = col_suspended_features.find_one({"user_id": message.from_user.id})
    if suspend_doc and "RULES" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nRules access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    
    # Check vault access
    is_in_vault = await check_channel_membership(message.from_user.id)
    if not is_in_vault:
        user_data = get_user_verification_status(message.from_user.id)
        was_ever_verified = user_data.get('ever_verified', False)
        user_name = message.from_user.first_name or "User"
        
        if was_ever_verified:
            await message.answer(
                f"🔒 **{_escape_md(user_name)}, RULES ARE VAULT-ONLY**\n\n"
                f"The rules aren't public. They're protected.\n"
                f"Only vault members see the blueprint.\n\n"
                f"**You want the rules?**\n"
                f"Earn them. Join the vault.\n\n"
                "🛍️ **Rejoin. See the system.**",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, the **Rules** are exclusive to Vault Members.\n\n"
                f"📌 **Click the join button below** to unlock full access.\n\n"
                "_Once joined, all features will be available immediately._",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        return
    
    # 🎬 FAST RULES LOADING
    msg = await message.answer("📜 Opening member rules...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)

    page = 1
    await state.set_state(RulesStates.viewing_rules)
    await state.update_data(rules_page=page)
    await message.answer(
        _RULES_PAGES[page - 1],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_rules_kb(page, len(_RULES_PAGES)),
    )
    logger.info(f"User {message.from_user.id} opened Rules page 1")


@router.message(RulesStates.viewing_rules, F.text == "NEXT ➡️")
async def rules_next(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = min(data.get("rules_page", 1) + 1, len(_RULES_PAGES))
    await state.update_data(rules_page=page)
    msg = await message.answer("⏩ Loading next page...")
    await asyncio.sleep(ANIM_FAST)
    await msg.edit_text(f"📜 Page {page} / {len(_RULES_PAGES)}")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    await message.answer(
        _RULES_PAGES[page - 1],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_rules_kb(page, len(_RULES_PAGES)),
    )


@router.message(RulesStates.viewing_rules, F.text == "⬅️ PREV")
async def rules_prev(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = max(data.get("rules_page", 1) - 1, 1)
    await state.update_data(rules_page=page)
    msg = await message.answer("⏪ Going back...")
    await asyncio.sleep(ANIM_FAST)
    await msg.edit_text(f"📜 Page {page} / {len(_RULES_PAGES)}")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    await message.answer(
        _RULES_PAGES[page - 1],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_rules_kb(page, len(_RULES_PAGES)),
    )


_AGENT_GUIDE_PAGES = [
    # Page 1 / 5 — WHAT IS MSA NODE AGENT V2 + VERIFICATION FLOW
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📖  **MSA NODE AGENT V2 GUIDE**  ·  1 / 5\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Welcome to **MSA NODE Agent V2** — your private gateway to the MSA NODE vault.\n\n"
        "This guide covers every feature in full detail so you always know exactly what to do. "
        "Read it once. Reference it anytime.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🔑  WHAT IS MSA NODE AGENT V2?**\n\n"
        "MSA NODE Agent V2 is a private Telegram bot that acts as your personal vault key.\n"
        "It controls your access to exclusive content — blueprints, guides, resources, and tools — "
        "not available anywhere publicly.\n\n"
        "  • Only **verified vault members** have full access to all features\n"
        "  • Every feature is tied to your Telegram account and your unique **MSA+ ID**\n"
        "  • Access is real-time: join the vault → instant unlock\n"
        "  • Leave the vault → features restrict automatically until you rejoin\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**✅  VERIFICATION — STEP BY STEP**\n\n"
        "Before most features are active, you must be a verified vault member.\n\n"
        "  **STEP 1**  Join the Vault Channel\n"
        "     Tap the Join button when you first open the agent.\n"
        "     This is the official, private MSA NODE channel.\n\n"
        "  **STEP 2**  Confirm Your Membership\n"
        "     After joining, return to the agent and press Confirm Membership.\n"
        "     The system verifies your Telegram account in real-time.\n\n"
        "  **STEP 3**  Receive Your MSA+ ID\n"
        "     Once verified, you are issued a unique MSA+ ID.\n"
        "     This is your permanent vault identity — keep it private.\n\n"
        "  **STEP 4**  Full Access Unlocked\n"
        "     Dashboard, Search Code, Guide, Rules, and Support are now fully active.\n\n"
        "  ⚠️ _Leaving the vault channel automatically restricts your access_\n"
        "  _until you rejoin and send_ /start _to re-verify._\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Page 1 of 5_"
    ),
    # Page 2 / 5 — DASHBOARD — every element explained
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📖  **MSA NODE AGENT V2 GUIDE**  ·  2 / 5\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📊  DASHBOARD — YOUR VAULT HUB**\n\n"
        "The Dashboard is your personal control panel inside MSA NODE Agent V2.\n"
        "Every time you tap 📊 DASHBOARD you receive a **live snapshot** of your account.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🪪  IDENTITY**\n"
        "  MSA+ ID ............. Your unique vault identifier\n"
        "  Account Name ........ Your Telegram display name at time of join\n"
        "  Member Since ........ The exact date you were first verified\n\n"
        "**✅  VAULT STATUS**\n"
        "  Shows whether you are actively inside the vault channel right now.\n"
        "  • _VERIFIED & ACTIVE_ — You're in. Full access enabled.\n"
        "  • _NOT IN VAULT_ — You've left. Rejoin and send /start to restore.\n\n"
        "**📢  ANNOUNCEMENTS**\n"
        "  Live updates from the MSA NODE team are displayed here.\n"
        "  Check this section regularly — it may contain important notices,\n"
        "  content drops, system updates, or maintenance alerts.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📌  HOW TO USE THE DASHBOARD**\n\n"
        "  ① Tap **📊 DASHBOARD** in the main menu\n"
        "  ② Your live profile loads immediately\n"
        "  ③ If status shows _NOT IN VAULT_ — rejoin the channel, then send /start\n\n"
        "**💡  TIPS:**\n"
        "  • Your **MSA+ ID never changes** — save it somewhere secure\n"
        "  • Your name reflects your Telegram display name at the time you first joined\n"
        "  • The Dashboard is the fastest way to confirm your membership is active\n"
        "  • Always check Announcements before opening a support ticket —\n"
        "    your issue may already be addressed there\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Page 2 of 5_"
    ),
    # Page 3 / 5 — SEARCH CODE — both methods, errors, what codes unlock
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📖  **MSA NODE AGENT V2 GUIDE**  ·  3 / 5\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🔍  SEARCH CODE — UNLOCK EXCLUSIVE CONTENT**\n\n"
        "MSA CODES are unique identifiers linked to specific pieces of vault content.\n"
        "When you enter a valid code, the agent delivers the linked content directly to you.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📲  METHOD A — DIRECT LINK** _(Recommended — Fastest)_\n\n"
        "No manual typing required. The code is passed automatically.\n\n"
        "  ① Find an MSA NODE video on YouTube or Instagram\n"
        "  ② Tap the **MSA NODE Agent V2** link in the video description\n"
        "  ③ Telegram opens the agent automatically\n"
        "  ④ The code is passed in the background — content delivered instantly\n\n"
        "  ✅ _This method is error-free. Always prefer it when a link is available._\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**⌨️  METHOD B — MANUAL CODE ENTRY**\n\n"
        "Use this when you have a code but no direct link.\n\n"
        "  ① Tap **🔍 SEARCH CODE** in the main menu\n"
        "  ② The agent prompts: _Send the MSA CODE_\n"
        "  ③ Type or paste your code exactly as shown (e.g. `MSA001`)\n"
        "  ④ Tap send — your content arrives within seconds\n\n"
        "  ⚠️ **Common mistakes to avoid:**\n"
        "  • Codes are **case-sensitive** — `MSA001` ≠ `msa001`\n"
        "  • Do not add spaces before or after the code\n"
        "  • Do not include `#` or other symbols unless they are part of the code\n"
        "  • _Code not found_ = the code may be expired or contain a typo\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📦  WHAT CAN A CODE UNLOCK?**\n\n"
        "  • PDF blueprints and downloadable strategy guides\n"
        "  • Exclusive video links and private walkthroughs\n"
        "  • Templates, frameworks, and premium tools\n"
        "  • Bonus material not available anywhere publicly\n\n"
        "  Each code unlocks one specific piece of content.\n"
        "  You can use as many codes as you find — there is no per-member limit.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Page 3 of 5_"
    ),
    # Page 4 / 5 — TUTORIAL + RULES + SUPPORT detailed walkthroughs
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📖  **MSA NODE AGENT V2 GUIDE**  ·  4 / 5\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📺  WATCH TUTORIAL — THE OFFICIAL WALKTHROUGH**\n\n"
        "If you are new to MSA NODE Agent V2, the tutorial is your first stop.\n\n"
        "  • Walks through every feature step-by-step with real examples\n"
        "  • Shows exactly how to use MSA CODES from both direct links and manual entry\n"
        "  • Explains how to get maximum value from your vault membership\n"
        "  • ✅ **Recommended:** Watch the full tutorial before using any other feature\n\n"
        "  ① Tap **📺 WATCH TUTORIAL** in the main menu\n"
        "  ② The agent delivers the official tutorial video directly\n"
        "  ③ Watch it once in full — it covers everything in this guide visually\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📜  RULES — WHAT YOU NEED TO KNOW**\n\n"
        "The vault operates under a strict, enforced code of conduct.\n\n"
        "  • Tap **📜 RULES** to read all rules in full — 3 pages with PREV / NEXT navigation\n"
        "  • Reading the rules takes under 3 minutes — do it as soon as you join\n"
        "  • Every member is accountable regardless of whether they have read the rules\n"
        "  • Covers: Conduct · Content Security · Account Integrity · Agent Usage ·\n"
        "    Support · Violations · Zero-Tolerance Bans · Appeals\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🤝  REFERRAL, STORE & LEADERBOARDS**\n\n"
        "The Referral Program is your gateway to earning MSA Credits.\n\n"
        "  ① Tap **🤝 REFERRAL** in the main menu\n"
        "  ② Copy your permanent referral link\n"
        "  ③ Share it with anyone — on any platform\n"
        "  ④ When they join the MSA Vault through your link → **confirmed**\n"
        "  ⑤ You instantly receive MSA Credits to spend.\n\n"
        "  🛍️ **REWARD STORE**: Use your earned credits to unlock exclusive premium \n"
        "  items, hidden features, and VIP access directly in the store.\n\n"
        "  🏆 **LEADERBOARDS**: Top spenders are automatically ranked. Maintain a \n"
        "  Top 3 spot on the leaderboard by Sunday to receive an automatic payout \n"
        "  of weekly bonus credits directly to your ledger.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📞  SUPPORT — HOW TO GET HELP**\n\n"
        "The support system connects you directly to the MSA NODE admin team.\n\n"
        "  ① Tap **📞 SUPPORT** in the main menu\n"
        "  ② Select the most relevant support category\n"
        "  ③ Tap **🎫 RAISE A TICKET** to open your issue\n"
        "  ④ In your message, include:\n"
        "       • Your **MSA+ ID**\n"
        "       • Which feature is affected\n"
        "       • Exactly what happened (include screenshots if useful)\n"
        "       • What you have already tried\n"
        "  ⑤ Attach one photo or one short video if relevant (max 3 min · max 50 MB)\n"
        "  ⑥ Submit — an admin will respond via direct message\n\n"
        "  ✅ _Accepted: Text · 1 Photo with caption · 1 Video (≤ 3 min, ≤ 50 MB)_\n"
        "  ❌ _Not accepted: Voice notes · Documents · GIFs · Stickers · Audio_\n\n"
        "  One active ticket at a time. Wait for a response before opening another.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Page 4 of 5_"
    ),
    # Page 5 / 5 — TROUBLESHOOTING + PRO TIPS + QUICK REFERENCE
    (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "  📖  **MSA NODE AGENT V2 GUIDE**  ·  5 / 5\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**🛠  TROUBLESHOOTING — COMMON ISSUES & EXACT FIXES**\n\n"
        "  ❓ _\"Code not found\" after entering a valid code_\n"
        "     → Check exact spelling — codes are **case-sensitive**\n"
        "     → Remove any spaces before or after the code\n"
        "     → Code may be expired — raise a 📞 support ticket if you believe it is valid\n\n"
        "  🔒 _\"Access denied\" or feature is locked_\n"
        "     → You are no longer in the vault channel\n"
        "     → Rejoin the vault, then send /start to trigger re-verification\n\n"
        "  ⏳ _Agent not responding / button does nothing_\n"
        "     → Wait a few seconds — the system may be processing a prior request\n"
        "     → Do NOT press the same button repeatedly — anti-spam adds a cooldown\n"
        "     → If unresponsive for 30+ seconds, send /start to reset your session\n\n"
        "  🔴 _\"System under maintenance\" message_\n"
        "     → No action needed — the admin team is performing an upgrade\n"
        "     → The bot will return automatically — monitor the vault channel for updates\n"
        "     → Do not raise a support ticket for maintenance — it resolves on its own\n\n"
        "  🎫 _Your ticket was closed without resolution_\n"
        "     → Reopen with your **MSA+ ID**, specific details, and any relevant screenshots\n"
        "     → Ensure you have no other open ticket\n"
        "     → Confirm your media type is accepted (no voice notes or documents)\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**💡  PRO TIPS FOR MEMBERS**\n\n"
        "  • Always use **Method A (direct link)** for codes — faster and error-free\n"
        "  • Save your **MSA+ ID** somewhere secure — you need it for support tickets\n"
        "  • Check **📢 Announcements** in the Dashboard before raising a ticket\n"
        "  • Keep Telegram notifications **on** for this agent — never miss a reply\n"
        "  • Bookmark the official MSA NODE Agent V2 link — never use third-party links\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "**📌  QUICK REFERENCE**\n\n"
        "  /start .............. Reset or restart the agent at any time\n"
        "  📊 DASHBOARD ........ View your profile, MSA+ ID, vault status + referral\n"
        "  🔍 SEARCH CODE ...... Unlock exclusive content with an MSA CODE\n"
        "  📺 WATCH TUTORIAL ... Official onboarding and feature walkthrough\n"
        "  📖 AGENT GUIDE ...... This complete usage manual (5 pages)\n"
        "  📜 RULES ............ Full member code of conduct (3 pages)\n"
        "  🤝 REFERRAL ......... Share your link and track stats\n"
        "  🛍️ REWARD STORE ..... Spend your credits on exclusive rewards\n"
        "  📞 SUPPORT .......... Raise a ticket or request assistance\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Your Exclusive Gateway_\n"
        "_If you are here, you are already ahead._"
    ),
]


def _agent_guide_kb(page: int, total: int) -> ReplyKeyboardMarkup:
    """Navigation keyboard for MSA NODE Agent V2 Guide — PREV / NEXT / HOME only."""
    row_nav = []
    if page > 1:
        row_nav.append(KeyboardButton(text="⬅️ PREV"))
    if page < total:
        row_nav.append(KeyboardButton(text="NEXT ➡️"))
    rows = []
    if row_nav:
        rows.append(row_nav)
    rows.append([KeyboardButton(text="🏠 MAIN MENU")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


@router.message(F.text == "📖 AGENT GUIDE")
@rate_limit(3.0)
@anti_spam("guide")
async def guide(message: types.Message, state: FSMContext):
    """Open MSA NODE Agent V2 Guide — goes straight to page 1 for users."""
    if await _check_freeze(message): return
    if await check_maintenance_mode(message):
        return

    ban_doc = await check_if_banned(message.from_user.id)
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        await message.answer(
            "🚫 **ACCESS DENIED**\n\nYou are banned.",
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    suspend_doc = col_suspended_features.find_one({"user_id": message.from_user.id})
    if suspend_doc and "GUIDE" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nGuide access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    is_in_vault = await check_channel_membership(message.from_user.id)
    if not is_in_vault:
        user_data = get_user_verification_status(message.from_user.id)
        was_ever_verified = user_data.get('ever_verified', False)
        user_name = message.from_user.first_name or "User"
        
        if was_ever_verified:
            await message.answer(
                f"🔒 **{_escape_md(user_name)}, GUIDE IS LOCKED**\n\n"
                f"The **Guide** is vault-exclusive.\n\n"
                "🛍️ **Rejoin to unlock it.**",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, the **Guide** is exclusive to Vault Members.\n\n"
                f"📌 **Click the join button below** to unlock full access.\n\n"
                "_Once joined, all features will be available immediately._",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        return

    # 🎬 FAST GUIDE LOADING
    msg = await message.answer("📖 Opening your guide...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)

    page = 1
    await state.set_state(GuideStates.viewing_bot1)
    await state.update_data(guide_page=page)
    await message.answer(
        _AGENT_GUIDE_PAGES[page - 1],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_agent_guide_kb(page, len(_AGENT_GUIDE_PAGES)),
    )
    logger.info(f"User {message.from_user.id} opened Agent Guide page 1")


@router.message(GuideStates.viewing_bot1, F.text == "NEXT ➡️")
async def guide_bot1_next(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = min(data.get("guide_page", 1) + 1, len(_AGENT_GUIDE_PAGES))
    await state.update_data(guide_page=page)
    msg = await message.answer("⏩ Loading next page...")
    await asyncio.sleep(ANIM_FAST)
    await msg.edit_text(f"📖 Page {page} / {len(_AGENT_GUIDE_PAGES)}")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    await message.answer(
        _AGENT_GUIDE_PAGES[page - 1],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_agent_guide_kb(page, len(_AGENT_GUIDE_PAGES)),
    )


@router.message(GuideStates.viewing_bot1, F.text == "⬅️ PREV")
async def guide_bot1_prev(message: types.Message, state: FSMContext):
    data = await state.get_data()
    page = max(data.get("guide_page", 1) - 1, 1)
    await state.update_data(guide_page=page)
    msg = await message.answer("⏪ Going back...")
    await asyncio.sleep(ANIM_FAST)
    await msg.edit_text(f"📖 Page {page} / {len(_AGENT_GUIDE_PAGES)}")
    await asyncio.sleep(ANIM_MEDIUM)
    await safe_delete_message(msg)
    await message.answer(
        _AGENT_GUIDE_PAGES[page - 1],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=_agent_guide_kb(page, len(_AGENT_GUIDE_PAGES)),
    )


@router.message(F.text == "📚 GUIDE MENU")
async def guide_legacy_menu_btn(message: types.Message, state: FSMContext):
    """Legacy GUIDE MENU button — redirects safely to the canonical Agent Guide handler."""
    await guide(message, state)


@router.message(
    F.text == "🏠 MAIN MENU",
    ~StateFilter(SearchCodeStates.waiting_for_code, SearchCodeStates.waiting_for_first_code)
)
async def guide_back_to_main_bot1(message: types.Message, state: FSMContext):
    """Return to main menu, clearing any guide state (bot1)."""
    await state.clear()
    user_id = message.from_user.id
    first_name = message.from_user.first_name or "Member"

    # 🔒 STRICT VAULT GATE — non-vault users cannot access main menu
    if await _require_vault_check(message):
        return

    msg = await message.answer("🔄 Returning to main menu...")
    await asyncio.sleep(ANIM_FAST)
    await safe_delete_message(msg)

    await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"  📋  **MSA NODE AGENT V2 — MAIN MENU**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Welcome back, **{_escape_md(first_name)}**! 👋\n\n"
        f"🚀 **All your services are live and ready.**\n\n"
        f"  📊 **DASHBOARD** — Your vault stats & MSA+ ID\n"
        f"  🔍 **SEARCH CODE** — Unlock exclusive content\n"
        f"  📺 **WATCH TUTORIAL** — Your starter guide video\n"
        f"  📖 **AGENT GUIDE** — Full bot manual\n"
        f"  📜 **RULES** — Community code of conduct\n"
        f"  🤝 **REFERRAL** — Share your link & earn rewards\n"
        f"  📞 **SUPPORT** — Open a ticket anytime\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Your Exclusive Gateway_",
        reply_markup=get_user_menu(user_id),
        parse_mode=ParseMode.MARKDOWN,
    )
    logger.info(f"User {user_id} returned to main menu from guide")


@router.message(Command("checkvault"))
async def cmd_checkvault(message: types.Message):
    """Owner-only: Show vault and MSA statistics"""
    if message.from_user.id != OWNER_ID:
        return  # silently ignore non-owners
    try:
        total_members   = col_msa_ids.count_documents({})
        total_banned    = col_banned_users.count_documents({})
        perm_banned     = col_banned_users.count_documents({"ban_type": "permanent"})
        temp_banned     = col_banned_users.count_documents({"ban_type": "temporary"})
        total_suspended = col_suspended_features.count_documents({})
        _tracking = db["bot2_user_tracking"]
        total_tracked   = _tracking.count_documents({})

        yt_count      = _tracking.count_documents({"source": "YT"})
        ig_count      = _tracking.count_documents({"source": "IG"})
        igcc_count    = _tracking.count_documents({"source": "IGCC"})
        ytcode_count  = _tracking.count_documents({"source": "YTCODE"})
        unknown_count = _tracking.count_documents({"source": "UNKNOWN"})

        # 9-digit MSA pool: 100000000–999999999 = 900,000,000 possible
        TOTAL_POOL = 900_000_000
        available   = TOTAL_POOL - total_members
        utilization = (total_members / TOTAL_POOL * 100)

        report = (
            "🔐 **VAULT STATS — /checkvault**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 **MSA Members:** {total_members:,}\n"
            f"🔴 **Banned:** {total_banned} (Perm: {perm_banned}, Temp: {temp_banned})\n"
            f"⏸️ **Suspended users:** {total_suspended}\n"
            f"📊 **Total tracked:** {total_tracked:,}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📍 **Traffic Sources:**\n"
            f"  📺 YT: {yt_count}   📸 IG: {ig_count}\n"
            f"  📎 IGCC: {igcc_count}   🔗 YTCODE: {ytcode_count}\n"
            f"  👤 UNKNOWN: {unknown_count}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🆔 **MSA Code Pool (9-digit):**\n"
            f"  🎯 Total Possible: {TOTAL_POOL:,}\n"
            f"  ✅ Allocated: {total_members:,}\n"
            f"  🟢 Available: {available:,}\n"
            f"  📈 Used: {utilization:.6f}%\n\n"
            f"🕒 {now_local().strftime('%b %d, %Y  %I:%M:%S %p')}"
        )
        await message.answer(report, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await message.answer(f"❌ checkvault error: {str(e)[:150]}", parse_mode=ParseMode.MARKDOWN)


@router.message(Command("traffic"))
async def cmd_traffic(message: types.Message):
    """Owner-only: Real-time traffic source analytics (Bot 1, no duplicates, no cross-bot data)"""
    if message.from_user.id != OWNER_ID:
        return
    try:
        _tracking = db["bot2_user_tracking"]

        # ── Core counts (strictly Bot 1 first-touch sources) ──────────────────
        total_tracked   = _tracking.count_documents({})
        active_tracked  = _tracking.count_documents({"is_archived": {"$ne": True}})
        archived_count  = _tracking.count_documents({"is_archived": True})

        # Each doc has unique user_id index — no duplicates possible by design
        yt_count      = _tracking.count_documents({"source": "YT"})
        ig_count      = _tracking.count_documents({"source": "IG"})
        igcc_count    = _tracking.count_documents({"source": "IGCC"})
        ytcode_count  = _tracking.count_documents({"source": "YTCODE"})
        unknown_count = _tracking.count_documents({"source": "UNKNOWN"})
        known_count   = yt_count + ig_count + igcc_count + ytcode_count

        def pct(n: int) -> str:
            return f"{(n / total_tracked * 100):.1f}%" if total_tracked else "0.0%"

        # ── Last 7 days new sign-ups ───────────────────────────────────────────
        from datetime import timedelta
        week_ago  = now_local() - timedelta(days=7)
        new_7d    = _tracking.count_documents({"joined_at": {"$gte": week_ago}})

        # ── Build report ──────────────────────────────────────────────────────
        bar_len = 20
        def mini_bar(n: int) -> str:
            if not total_tracked:
                return "░" * bar_len
            filled = round(n / total_tracked * bar_len)
            return "█" * filled + "░" * (bar_len - filled)

        report = (
            "📊 **BOT 1 — REAL-TIME TRAFFIC ANALYTICS** _(/traffic)_\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 **Total Tracked:** {total_tracked:,}\n"
            f"   ✅ Active: {active_tracked:,}  |  🗄 Archived: {archived_count:,}\n"
            f"   🆕 Last 7 days: +{new_7d:,}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📍 **Traffic Sources (first-touch, no duplicates):**\n\n"
            f"📺 **YT**       {yt_count:>5,}  {pct(yt_count):>7}  `{mini_bar(yt_count)}`\n"
            f"📸 **IG**       {ig_count:>5,}  {pct(ig_count):>7}  `{mini_bar(ig_count)}`\n"
            f"📎 **IGCC**     {igcc_count:>5,}  {pct(igcc_count):>7}  `{mini_bar(igcc_count)}`\n"
            f"🔗 **YTCODE**   {ytcode_count:>5,}  {pct(ytcode_count):>7}  `{mini_bar(ytcode_count)}`\n"
            f"👤 **UNKNOWN**  {unknown_count:>5,}  {pct(unknown_count):>7}  `{mini_bar(unknown_count)}`\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 **Known source rate:** {pct(known_count)} ({known_count:,} / {total_tracked:,})\n"
            f"🔒 **Dedup status:** ✅ Unique by user_id (no duplicates)\n"
            f"🗂 **Scope:** `bot2_user_tracking` — Bot 1 only, isolated from Bot 2 & Bot 3\n\n"
            f"🕒 {now_local().strftime('%b %d, %Y  %I:%M:%S %p')}"
        )
        await message.answer(report, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await message.answer(f"❌ /traffic error: {str(e)[:200]}", parse_mode=ParseMode.MARKDOWN)


@router.message(Command("menu"))
@rate_limit(2.0)  # 2 second cooldown for menu command
async def cmd_menu(message: types.Message, state: FSMContext):
    """Show the main menu"""
    # Check Maintenance Mode
    if await check_maintenance_mode(message):
        return

    # Ban check
    ban_doc = await check_if_banned(message.from_user.id)
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        await message.answer(
            "🚫 **ACCESS DENIED**\n\nYou are banned from using MSA NODE Agent V2.",
            reply_markup=get_banned_user_keyboard(ban_type),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 🔒 STRICT VAULT GATE — non-vault users cannot use /menu
    if await _require_vault_check(message):
        return

    # Clear any lingering FSM screen state before showing main menu
    await state.clear()
    
    first_name = message.from_user.first_name or "Member"
    await message.answer(
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"  📋  **MSA NODE AGENT V2 — MAIN MENU**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Hey **{_escape_md(first_name)}**! 👋\n\n"
        f"🚀 **All your services are live and ready.**\n\n"
        f"  📊 **DASHBOARD** — Your vault stats & MSA+ ID\n"
        f"  🔍 **SEARCH CODE** — Unlock exclusive content\n"
        f"  📺 **WATCH TUTORIAL** — Your starter guide video\n"
        f"  📖 **AGENT GUIDE** — Full bot manual\n"
        f"  📜 **RULES** — Community code of conduct\n"
        f"  🤝 **REFERRAL** — Share your link & earn rewards\n"
        f"  📞 **SUPPORT** — Open a ticket anytime\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "💎 _MSA NODE Agent V2  |  Your Exclusive Gateway_",
        reply_markup=get_user_menu(message.from_user.id),
        parse_mode=ParseMode.MARKDOWN
    )
