"""Bot 1 module: `bot1.handlers.dashboard`."""
from aiogram import F
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.enums import ParseMode
from aiogram import Router
import asyncio
from datetime import datetime
from aiogram import types

from bot1.config import ANIM_FAST, CHANNEL_LINK, INSTAGRAM_LINK, TZ, YOUTUBE_LINK, _escape_md, logger, make_bot_link, now_local, safe_format_date
from bot1.database import col_broadcasts, col_milestones, col_msa_ids, col_referrals, col_suspended_features, col_user_verification
from bot1.keyboards import get_banned_user_keyboard, get_user_menu, get_verification_keyboard
from bot1.services.anti_spam import _check_freeze, anti_spam, rate_limit
from bot1.services.credits import _get_msa_credits
from bot1.services.msa_id import get_user_msa_id
from bot1.services.verification import _require_vault, check_channel_membership, check_if_banned, check_maintenance_mode, get_user_verification_status

router = Router(name="dashboard")

_DASH_CHAR_LIMIT     = 3900  # safe buffer below Telegram's 4096-char cap


_ANN_CAP             = 5     # show only the N most recent broadcasts (top 5 latest)


_ANN_PAGE_MAX_CHARS  = 900   # max chars per auto-paginated broadcast chunk (never hits Telegram 4096 limit)


def _split_broadcast_chunks(text: str, max_chars: int = _ANN_PAGE_MAX_CHARS) -> list[str]:
    """Split long broadcast text into readable chunks without breaking words or exceeding Telegram limits."""
    clean = (text or "").strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    chunks: list[str] = []
    remaining = clean
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        # Prefer paragraph break -> line break -> word boundary -> hard split
        split_at = window.rfind("\n\n")
        if split_at < max_chars // 3:
            split_at = window.rfind("\n")
        if split_at < max_chars // 3:
            split_at = window.rfind(" ")
        if split_at <= 0:
            split_at = max_chars
        part = remaining[:split_at].strip()
        if part:
            chunks.append(part)
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _build_ann_slides(broadcasts: list) -> list[dict]:
    """Expand broadcasts into navigable slides — long broadcasts auto-split into Part 1/N..N/N."""
    slides: list[dict] = []
    total_bc = len(broadcasts)
    for b_pos, b in enumerate(broadcasts, 1):
        raw_text_value = b.get("message_text") or b.get("message") or b.get("text")
        raw_text = str(raw_text_value).strip() if raw_text_value is not None else ""
        parts = _split_broadcast_chunks(raw_text, _ANN_PAGE_MAX_CHARS) if raw_text else [""]
        total_parts = len(parts)
        for p_idx, part_text in enumerate(parts, 1):
            slides.append({
                "broadcast": b,
                "b_pos": b_pos,
                "total_bc": total_bc,
                "part_num": p_idx,
                "total_parts": total_parts,
                "chunk_text": part_text,
            })
    return slides


def _build_ann_nav_kb(user_id: int, page: int, total_slides: int) -> InlineKeyboardMarkup | None:
    """Build Prev / Page / Next inline keyboard whenever 2+ announcement slides exist."""
    if total_slides <= 0:
        return None
    if total_slides == 1:
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📢 1 / 1", callback_data="ann_noop"),
        ]])
    page = page % total_slides
    prev_pg = (page - 1) % total_slides
    next_pg = (page + 1) % total_slides
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="◀️ Prev",                     callback_data=f"ann_pg:{user_id}:{prev_pg}"),
        InlineKeyboardButton(text=f"📄 {page + 1}/{total_slides}", callback_data="ann_noop"),
        InlineKeyboardButton(text="Next ▶️",                     callback_data=f"ann_pg:{user_id}:{next_pg}"),
    ]])


def _fetch_deduplicated_broadcasts() -> list:
    """
    Fetch the _ANN_CAP (5) most-recent broadcasts from MSANodeDB.bot2_broadcasts.
    De-duplicated by broadcast_id (guards against any duplicate inserts).
    Sorted newest-first by sent_at / created_at. Returns at most _ANN_CAP items.

    Fields fetched (projection — keeps query light):
      - broadcast_id   : Unique ID (e.g. brd1, schbrd1)
      - created_at     : Datetime when broadcast was created / fired
      - sent_at        : Datetime when broadcast was sent
      - message_text   : Main text body of the broadcast
      - message        : Text fallback
      - media_type     : photo / video / text / etc.
      - br_index       : Normal broadcast index
      - sch_brd_index  : Scheduled broadcast index
      - index          : Legacy normal index
      - sched_index    : Legacy scheduled index
    """
    seen_ids: set = set()
    result = []
    try:
        cursor = (
            col_broadcasts.find(
                {"status": {"$in": ["sent", "completed", "fired", "sending"]}},
                {
                    "broadcast_id": 1,
                    "created_at": 1,
                    "sent_at": 1,
                    "message_text": 1,
                    "message": 1,
                    "text": 1,
                    "media_type": 1,
                    "br_index": 1,
                    "sch_brd_index": 1,
                    "index": 1,
                    "sched_index": 1,
                    "status": 1,
                    "is_scheduled": 1,
                    "has_buttons": 1,
                    "buttons": 1,
                },
            )
            .sort([("sent_at", -1), ("created_at", -1), ("br_index", -1), ("sch_brd_index", -1), ("index", -1)])
            .limit(_ANN_CAP * 4)
            .max_time_ms(4000)
        )
        for b in cursor:
            bid = b.get("broadcast_id") or str(b.get("_id", ""))
            if bid in seen_ids:
                continue
            seen_ids.add(bid)
            result.append(b)
            if len(result) >= _ANN_CAP:
                break
    except Exception as bc_err:
        logger.error(f"Dashboard broadcast fetch failed: {bc_err}")
    return result


def _build_ann_page(broadcasts: list, page: int) -> str:
    """Render a single auto-paginated ANNOUNCEMENTS slide for the Bot 1 Dashboard."""
    if not broadcasts:
        return (
            "📢 **ANNOUNCEMENTS**\n"
            "  • _No announcements yet — stay tuned for exclusive drops!_"
        )

    slides = _build_ann_slides(broadcasts)
    if not slides:
        return (
            "📢 **ANNOUNCEMENTS**\n"
            "  • _No announcements yet — stay tuned for exclusive drops!_"
        )

    total_slides = len(slides)
    page = page % total_slides
    slide = slides[page]
    b = slide["broadcast"]

    created_at = b.get("created_at") or b.get("sent_at")
    chunk_text = slide["chunk_text"]
    media_type = b.get("media_type", "")
    b_index    = b.get("br_index") if b.get("br_index") is not None else (
        b.get("sch_brd_index") if b.get("sch_brd_index") is not None else b.get("index", slide["b_pos"])
    )

    date_str = safe_format_date(created_at, "%b %d, %Y · %I:%M %p", "—")

    if chunk_text:
        preview = _escape_md(chunk_text)
    elif media_type:
        preview = f"📎 _[{media_type.capitalize()} content]_"
    else:
        preview = "_[No preview available]_"

    # Broadcast type badge
    if media_type == "photo":
        type_badge = "📷 Photo"
    elif media_type == "video":
        type_badge = "🎥 Video"
    elif media_type == "animation":
        type_badge = "🎞️ GIF"
    elif media_type == "document":
        type_badge = "📄 Document"
    elif media_type == "audio":
        type_badge = "🎵 Audio"
    elif media_type == "voice":
        type_badge = "🎙️ Voice"
    else:
        type_badge = "📝 Text"

    # NEW badge for broadcasts within last 48 h
    is_new = False
    if isinstance(created_at, datetime):
        try:
            created_local = created_at.astimezone(TZ).replace(tzinfo=None) if created_at.tzinfo else created_at
            age = now_local() - created_local
            is_new = age.total_seconds() < 172800   # 48 h
        except Exception:
            pass

    new_tag = " 🆕" if is_new else ""
    part_tag = f"  ·  _Part {slide['part_num']}/{slide['total_parts']}_" if slide["total_parts"] > 1 else ""

    return (
        f"📢 **ANNOUNCEMENTS** _({page + 1}/{total_slides})_\n\n"
        f"🗂 **Broadcast #{b_index}**{new_tag}  ·  _{type_badge}_{part_tag}\n\n"
        f"{preview}\n\n"
        f"🕐 _{date_str}_"
    )


def _get_user_milestone_progress(ref_count: int) -> str:
    """Fetch bot3_milestones and build milestone tier & progress string for Bot 1 UI."""
    try:
        milestones = list(col_milestones.find({}).sort("refs_required", 1))
        if not milestones:
            return ""
        current_tier = None
        next_tier    = None
        for ms in milestones:
            req = ms.get("refs_required", 0)
            if req <= ref_count:
                current_tier = ms
            elif next_tier is None and req > ref_count:
                next_tier = ms
                break
        lines = []
        if current_tier:
            badge = current_tier.get("badge", "⭐")
            name  = current_tier.get("name", "Tier")
            lines.append(f"🏆 **Rank:** {badge} **{_escape_md(name)}** ({ref_count} refs)")
        else:
            lines.append(f"🏆 **Rank:** 👶 **Starter** ({ref_count} refs)")
            
        if next_tier:
            n_badge = next_tier.get("badge", "🎯")
            n_name  = next_tier.get("name", "Next Tier")
            n_req   = next_tier.get("refs_required", 0)
            needed  = n_req - ref_count
            lines.append(f"🎯 **Next Rank:** {n_badge} **{_escape_md(n_name)}** at **{n_req}** refs _({needed} more needed)_")
        else:
            lines.append("🌟 **Rank Status:** 👑 **MAX TIER REACHED!**")
        return "\n  • ".join(lines)
    except Exception:
        return ""


def _build_dashboard_text(user_name, display_msa_id, member_since, ann_text, referral_stats=None, msa_credits=0) -> str:
    """Assemble a clean, spacious, mobile-friendly dashboard message."""
    safe_user_name = _escape_md(str(user_name or "User"))
    safe_member_since = _escape_md(str(member_since or "Unknown"))
    safe_msa_id = str(display_msa_id or "Not Assigned").replace("`", "'")

    # Referral section — only shown when stats are provided (vault members)
    if referral_stats:
        confirmed = referral_stats.get("confirmed", 0)
        pending   = referral_stats.get("pending", 0)
        ref_link  = referral_stats.get("link", "")
        short_link = ref_link[len("https://"):] if ref_link.startswith("https://") else ref_link

        ms_progress = _get_user_milestone_progress(confirmed)
        ms_line = f"  • {ms_progress}\n" if ms_progress else ""

        referral_block = (
            f"\n🤝 **REFERRALS & RANK**\n"
            f"  • Confirmed: **{confirmed}**  |  Pending: **{pending}**\n"
            f"{ms_line}"
            f"  • Invite Link: `{short_link}`\n"
        )
    else:
        referral_block = ""

    return (
        f"📊 **YOUR DASHBOARD**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 **PROFILE**\n"
        f"  • Name: **{safe_user_name}**\n"
        f"  • MSA+ ID: `{safe_msa_id}`\n"
        f"  • Credits: **{msa_credits:,} MSA Credits**\n"
        f"  • Member Since: {safe_member_since}\n"
        f"  • Status: ✅ Verified  ·  Full Vault Access\n"
        f"{referral_block}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{ann_text}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💡 Use **🔍 SEARCH CODE** for video blueprints or **📞 SUPPORT** for help."
    )


_DASH_FRAME_CHARS = len(_build_dashboard_text("X", "X", "X", ""))


_DASHBOARD_ACTIVE_MSGS: dict = {}


@router.message(F.text == "💎 JOIN MSA VAULT — FREE")
@rate_limit(2.0)
async def handle_join_vault_button(message: types.Message):
    """Handle the legacy 'JOIN MSA VAULT — FREE' reply keyboard button (older keyboards may still show it)."""
    user_id = message.from_user.id
    user_name = message.from_user.first_name or "User"

    # If user is already in vault, send them the full menu instead
    is_in_vault = await check_channel_membership(user_id)
    if is_in_vault:
        await message.answer(
        f"✅ **{_escape_md(user_name)}, you're already in the Vault!**\n\n"
        "Your full access is active. Use the menu below:",
        reply_markup=get_user_menu(user_id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Not in vault — send the join link with a strong CTA
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 JOIN MSA VAULT — 1 TAP", url=CHANNEL_LINK)],
        [InlineKeyboardButton(text="📸 Instagram", url=INSTAGRAM_LINK),
         InlineKeyboardButton(text="▶️ YouTube", url=YOUTUBE_LINK)],
    ])
    await message.answer(
        f"🔐 **{_escape_md(user_name)}, the Vault is one tap away.**\n\n"
        f"Join free below. The moment you're in, your full menu unlocks automatically — no need to do anything else.\n\n"
        "*5 seconds. Free forever.*",
        reply_markup=kb,
        parse_mode=ParseMode.MARKDOWN
    )
    logger.info(f"[JOIN-VAULT-BTN] User {user_id} tapped the vault join button")


@router.message(F.text == "📊 DASHBOARD")
@rate_limit(3.0)  # 3 second cooldown for dashboard
@anti_spam("dashboard")
async def dashboard(message: types.Message):
    """Handle Dashboard button"""
    if not await _require_vault(message): return  # 🔒 Vault guard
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
    if suspend_doc and "DASHBOARD" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nDashboard access has been suspended for your account.",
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
                f"🔒 **{_escape_md(user_name)}, ACCESS DENIED**\n\n"
                f"You walked away from the **MSA NODE Vault**.\n"
                f"That means you walked away from your dashboard.\n\n"
                f"The system doesn't reward hesitation.\n"
                f"Every second you're out, you're losing visibility on your progress.\n\n"
                f"**The choice is simple:**\n"
                f"• Stay out \u2192 Stay blind.\n"
                f"• Get back in \u2192 Get back to work.\n\n"
                "🛍️ **Rejoin the Vault. Reclaim your access.**",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await message.answer(
                f"🔐 **VAULT ACCESS REQUIRED**\n\n"
                f"Hey {_escape_md(user_name)}, the **Dashboard** feature is exclusive to Vault Members.\n\n"
                f"📌 **Click the join button below** to unlock full access.\n\n"
                "_Once joined, all features will be available immediately._",
                reply_markup=get_verification_keyboard(message.from_user.id, user_data, show_all=not was_ever_verified),
                parse_mode=ParseMode.MARKDOWN
            )
        return

    user_id   = message.from_user.id
    user_name = message.from_user.first_name or "User"
    msa_id    = get_user_msa_id(user_id)
    display_msa_id = msa_id.replace("+", "") if msa_id else 'Not Assigned'
    member_since = "Unknown"
    msa_credits = _get_msa_credits(user_id)
    dashboard_text = _build_dashboard_text(user_name, display_msa_id, member_since, _build_ann_page([], 0), None, msa_credits)
    ann_kb = None

    # 🎬 FAST DASHBOARD LOADING
    msg = await message.answer("📊 Loading your dashboard...")
    await asyncio.sleep(ANIM_FAST)

    try:
        msa_record = col_msa_ids.find_one({"user_id": user_id})
        if msa_record and msa_record.get("assigned_at"):
            member_since = safe_format_date(msa_record["assigned_at"], "%B %Y", "Recently")
        else:
            user_data = col_user_verification.find_one({"user_id": user_id})
            if user_data and user_data.get("first_start"):
                member_since = safe_format_date(user_data["first_start"], "%B %Y", "Recently")

        # ── Referral stats for dashboard ──────────────────────────────
        ref_confirmed = col_referrals.count_documents({"referrer_id": user_id, "status": "confirmed"})
        ref_pending   = col_referrals.count_documents({"referrer_id": user_id, "status": {"$in": ["pending", "holding"]}})
        referral_stats = {
            "confirmed": ref_confirmed,
            "pending":   ref_pending,
            "link":      make_bot_link(f"ref_{user_id}"),
        }

        all_broadcasts = _fetch_deduplicated_broadcasts()
        total_slides = len(_build_ann_slides(all_broadcasts))
        page = 0

        ann_text = _build_ann_page(all_broadcasts, page)
        dashboard_text = _build_dashboard_text(user_name, display_msa_id, member_since, ann_text, referral_stats, msa_credits)
        if len(dashboard_text) > _DASH_CHAR_LIMIT:
            excess = len(dashboard_text) - _DASH_CHAR_LIMIT + 5
            ann_text = str(ann_text[:-excess]).rsplit(" ", 1)[0] + "…"
            dashboard_text = _build_dashboard_text(user_name, display_msa_id, member_since, ann_text, referral_stats, msa_credits)

        ann_kb = _build_ann_nav_kb(user_id, page, total_slides)
    except Exception as dash_err:
        logger.exception(f"Dashboard build failed for user {user_id}: {dash_err}")


    _final_dash_msg = None
    try:
        await msg.edit_text(
            dashboard_text,
            reply_markup=ann_kb,
            parse_mode=ParseMode.MARKDOWN
        )
        _final_dash_msg = msg
    except Exception as edit_err:
        logger.warning(f"Dashboard edit_text failed: {edit_err}")
        try:
            _final_dash_msg = await message.answer(
                dashboard_text,
                reply_markup=ann_kb,
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception as send_err:
            logger.error(f"Dashboard fallback send failed: {send_err}")
            _final_dash_msg = await message.answer(
                dashboard_text,
                reply_markup=ann_kb,
            )
    # Register session for live broadcast sync (bot2 edits/deletes reflect instantly)
    if _final_dash_msg:
        _DASHBOARD_ACTIVE_MSGS[message.chat.id] = {
            "message_id": _final_dash_msg.message_id,
            "user_id":    user_id,
            "page":        0,
            "user_name":   user_name,
            "member_since": member_since,
        }
    logger.info(f"User {message.from_user.id} accessed Dashboard")


@router.callback_query(F.data.startswith("ann_pg:"))
async def ann_page_callback(callback: types.CallbackQuery):
    """Navigate announcement pages in the dashboard (PREV / NEXT)."""
    try:
        parts = (callback.data or "").split(":")
        if len(parts) < 3:
            await callback.answer("Stale announcement button — please re-open Dashboard.", show_alert=False)
            return
        uid   = int(parts[1])
        page  = int(parts[2])

        # Only the owner of the dashboard can navigate it
        if callback.from_user.id != uid:
            await callback.answer("🚫 This is not your dashboard.", show_alert=True)
            return

        # Rebuild user profile data live from DB
        msa_id         = get_user_msa_id(uid)
        display_msa_id = msa_id.replace("+", "") if msa_id else "Not Assigned"
        user_name      = callback.from_user.first_name or "User"

        member_since = "Recently"
        msa_record   = col_msa_ids.find_one({"user_id": uid})
        if msa_record and msa_record.get("assigned_at"):
            member_since = safe_format_date(msa_record["assigned_at"], "%B %Y", "Recently")
        else:
            user_data = col_user_verification.find_one({"user_id": uid})
            if user_data and user_data.get("first_start"):
                member_since = safe_format_date(user_data["first_start"], "%B %Y", "Recently")

        # Fetch broadcasts live (fresh DB query — picks up bot2 edits/deletes instantly)
        all_broadcasts = _fetch_deduplicated_broadcasts()
        total_slides = len(_build_ann_slides(all_broadcasts))

        msa_credits = _get_msa_credits(uid)
        referral_stats = {
            "confirmed": col_referrals.count_documents({"referrer_id": uid, "status": "confirmed"}),
            "pending":   col_referrals.count_documents({"referrer_id": uid, "status": {"$in": ["pending", "holding"]}}),
            "link":      make_bot_link(f"ref_{uid}"),
        }

        if total_slides == 0:
            # All broadcasts deleted via bot2 — remove stale nav buttons and update text live
            ann_text = _build_ann_page([], 0)
            dashboard_text = _build_dashboard_text(user_name, display_msa_id, member_since, ann_text, referral_stats, msa_credits)
            try:
                await callback.message.edit_text(
                    dashboard_text,
                    reply_markup=None,
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception:
                try:
                    await callback.message.edit_text(
                        dashboard_text,
                        reply_markup=None,
                    )
                except Exception:
                    pass
            await callback.answer("No announcements available.", show_alert=False)
            return

        page = page % total_slides    # wrap around safely

        ann_text = _build_ann_page(all_broadcasts, page)
        dashboard_text = _build_dashboard_text(user_name, display_msa_id, member_since, ann_text, referral_stats, msa_credits)

        # Guard: hard trim if still over limit
        if len(dashboard_text) > _DASH_CHAR_LIMIT:
            excess = len(dashboard_text) - _DASH_CHAR_LIMIT + 5
            ann_text = str(ann_text[:-excess]).rsplit(" ", 1)[0] + "…"
            dashboard_text = _build_dashboard_text(user_name, display_msa_id, member_since, ann_text, referral_stats, msa_credits)

        ann_kb = _build_ann_nav_kb(uid, page, total_slides)

        try:
            await callback.message.edit_text(
                dashboard_text,
                reply_markup=ann_kb,
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception:
            await callback.message.edit_text(
                dashboard_text,
                reply_markup=ann_kb,
            )
        # Keep live-sync session up-to-date with latest page
        _DASHBOARD_ACTIVE_MSGS[callback.message.chat.id] = {
            "message_id":  callback.message.message_id,
            "user_id":     uid,
            "page":         page,
            "user_name":   user_name,
            "member_since": member_since,
        }
        await callback.answer()
    except Exception as e:
        logger.error(f"ann_page_callback error: {e}")
        await callback.answer("Error loading page. Please re-open dashboard.", show_alert=True)


@router.callback_query(F.data == "ann_noop")
async def ann_noop_callback(callback: types.CallbackQuery):
    """No-op: page indicator button in announcement nav bar."""
    await callback.answer()
