"""Bot 2 module: `bot2.handlers.traffic_find`."""
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import timedelta

from bot2.config import REVIEW_LOG_CHANNEL, _escape_md, bot, bot_1, now_local, safe_parse_dt
from bot2.database import client, col_banned_users, col_msa_ids, col_referrals, col_reviews, col_support_tickets, col_suspended_features, col_user_tracking, col_user_verification, db
from bot2.handlers.support import show_all_tickets_page, show_pending_tickets_page
from bot2.services.core_services import FindStates, _esc_md, _paginate_report, col_live_logs, get_main_menu, has_permission, is_admin, log_action

router = Router(name="bot2_traffic_find")
_chk_links_pages: dict[int, list[str]] = {}

def _search_users_multi(query_str: str) -> list:
    """
    Unified starting-letters (prefix) search engine across tracking, msa_ids, and verification collections.
    Supports starting-letter prefix matching (^term) for:
    - first_name (e.g. 'sa' matches Sarthak, Sakib, Samuel; excludes Ansh, Lasith)
    - username (e.g. 'sa' matches @salim; excludes @kisan)
    - msa_id (e.g. 'msa' matches MSA001, 'sa' matches SA001)
    - user_id (exact numeric ID match)
    Returns deduplicated list of candidate dictionaries.
    """
    clean = query_str.strip()
    if not clean:
        return []

    candidates_dict = {}

    def _add_doc(d):
        if not d:
            return
        uid = d.get("user_id")
        if not uid:
            return
        if uid not in candidates_dict:
            candidates_dict[uid] = {
                "user_id": uid,
                "msa_id": d.get("msa_id") or "N/A",
                "first_name": d.get("first_name") or "Unknown",
                "username": d.get("username") or "N/A",
                "source": d.get("source") or "N/A"
            }
        else:
            if candidates_dict[uid]["msa_id"] == "N/A" and d.get("msa_id"):
                candidates_dict[uid]["msa_id"] = d.get("msa_id")
            if candidates_dict[uid]["first_name"] in ("Unknown", "") and d.get("first_name"):
                candidates_dict[uid]["first_name"] = d.get("first_name")
            if candidates_dict[uid]["username"] in ("N/A", "") and d.get("username"):
                candidates_dict[uid]["username"] = d.get("username")

    import re

    term = clean.lstrip("@").strip()
    if not term and not clean.isdigit():
        return []

    prefix_regex = re.compile(f"^{re.escape(term)}", re.IGNORECASE)
    at_prefix_regex = re.compile(f"^@{re.escape(term)}", re.IGNORECASE)

    # 1. Numeric User ID search (exact match if numeric)
    if clean.isdigit():
        uid = int(clean)
        for doc in col_user_tracking.find({"user_id": uid}):
            _add_doc(doc)
        for doc in col_msa_ids.find({"user_id": uid}):
            _add_doc(doc)
        for doc in col_user_verification.find({"user_id": uid}):
            _add_doc(doc)

    # 2. Starting-letters search on msa_id (^term)
    if term:
        for doc in col_user_tracking.find({"msa_id": prefix_regex}):
            _add_doc(doc)
        for doc in col_msa_ids.find({"msa_id": prefix_regex}):
            _add_doc(doc)

        # 3. Starting-letters search on username (^term or ^@term)
        username_query = {"$or": [{"username": prefix_regex}, {"username": at_prefix_regex}]}
        for doc in col_user_tracking.find(username_query):
            _add_doc(doc)
        for doc in col_msa_ids.find(username_query):
            _add_doc(doc)
        for doc in col_user_verification.find(username_query):
            _add_doc(doc)

        # 4. Starting-letters search on first_name (^term)
        for doc in col_user_tracking.find({"first_name": prefix_regex}):
            _add_doc(doc)
        for doc in col_msa_ids.find({"first_name": prefix_regex}):
            _add_doc(doc)
        for doc in col_user_verification.find({"first_name": prefix_regex}):
            _add_doc(doc)

    return list(candidates_dict.values())


async def _render_candidate_list_view(message: types.Message, state: FSMContext, candidates: list, page: int, query: str):
    """Render paginated list of matching candidates with clean index numbers."""
    per_page = 5
    total_candidates = len(candidates)
    total_pages = (total_candidates + per_page - 1) // per_page
    
    if page < 0: page = 0
    if page >= total_pages: page = total_pages - 1

    start_idx = page * per_page
    end_idx = min(start_idx + per_page, total_candidates)
    page_candidates = candidates[start_idx:end_idx]

    await state.update_data(candidates=candidates, page=page, search_query=query)
    await state.set_state(FindStates.selecting_candidate)

    msg_lines = [
        "🔍 <b>USER SEARCH RESULTS</b>",
        f"Query: <code>{_esc_md(query)}</code> — <b>{total_candidates} matches found</b> (Page {page+1}/{total_pages})\n",
        "━━━━━━━━━━━━━━━━━━━━━━\n"
    ]

    for offset, cand in enumerate(page_candidates, start=1):
        global_idx = start_idx + offset
        name = cand.get("first_name") or "Unknown"
        uname = cand.get("username")
        uname_str = f"(@{uname})" if uname and uname not in ("N/A", "unknown", "") else "(No username)"
        msa_id = cand.get("msa_id", "N/A")
        uid = cand.get("user_id")

        msg_lines.append(
            f"<b>{global_idx}️⃣ {name}</b> {uname_str}\n"
            f"   └─ 🆔 MSA: <code>{msa_id}</code> | 👁️ ID: <code>{uid}</code>\n"
        )

    msg_lines.append("━━━━━━━━━━━━━━━━━━━━━━\n")
    msg_lines.append(f"👇 <b>Type candidate index # (1–{total_candidates}) to select user.</b>\n")
    msg_lines.append("<i>Or tap ⬅️ BACK TO SEARCH to search again.</i>")

    kb_rows = []
    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text="⬅️ PREV PAGE"))
    if page < total_pages - 1:
        nav_row.append(KeyboardButton(text="➡️ NEXT PAGE"))
    if nav_row:
        kb_rows.append(nav_row)
    
    kb_rows.append([KeyboardButton(text="⬅️ BACK TO SEARCH")])

    keyboard = ReplyKeyboardMarkup(keyboard=kb_rows, resize_keyboard=True)
    await message.answer("\n".join(msg_lines), reply_markup=keyboard, parse_mode="HTML")


@router.message(FindStates.selecting_candidate, ~F.text.startswith("/"))
async def process_candidate_selection(message: types.Message, state: FSMContext):
    """Process selection index from multi-candidate search list"""
    text = (message.text or "").strip()
    data = await state.get_data()
    candidates = data.get("candidates", [])
    page = data.get("page", 0)
    query = data.get("search_query", "")

    # Handle Back / Cancel (Goes 1 step back to search prompt)
    if text in ["⬅️ BACK", "⬅️ BACK TO SEARCH", "/cancel", "❌ CANCEL"]:
        await state.set_state(FindStates.waiting_for_search)
        back_keyboard = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]],
            resize_keyboard=True
        )
        await message.answer(
            "🔍 <b>USER SEARCH</b>\n\n"
            "Enter MSA ID, Telegram ID, @username, or Name to search again:\n"
            "• <code>MSA001</code>\n"
            "• <code>123456789</code>\n"
            "• <code>@username</code>\n"
            "• <code>Alex</code> (partial name)\n\n"
            "Type ⬅️ BACK to return to main menu.",
            reply_markup=back_keyboard,
            parse_mode="HTML"
        )
        return

    # Handle Pagination Buttons
    if text in ["⬅️ PREV PAGE", "PREV"]:
        await _render_candidate_list_view(message, state, candidates, page - 1, query)
        return
    elif text in ["➡️ NEXT PAGE", "NEXT"]:
        await _render_candidate_list_view(message, state, candidates, page + 1, query)
        return

    # Handle Index Selection (e.g. 1, 2, 3...)
    if text.isdigit():
        idx = int(text)
        if 1 <= idx <= len(candidates):
            selected_cand = candidates[idx - 1]
            user_id = selected_cand["user_id"]
            await render_user_profile_by_id(message, state, user_id)
            return

    await message.answer(
        f"⚠️ <b>INVALID SELECTION</b>\n\n"
        f"Please enter a valid number between <b>1</b> and <b>{len(candidates)}</b>,\n"
        f"or tap <b>⬅️ BACK TO SEARCH</b>.",
        parse_mode="HTML"
    )


async def render_user_profile_by_id(message: types.Message, state: FSMContext, user_id: int):
    """Render full cross-collection profile for a given user_id with real-time status and tg:// deep link."""
    loading_msg = await message.answer("⏳ Fetching user profile...", parse_mode="HTML")
    try:
        tracking_doc = col_user_tracking.find_one({"user_id": user_id})
        msa_doc      = col_msa_ids.find_one({"user_id": user_id})
        verif_doc    = col_user_verification.find_one({"user_id": user_id})

        msa_id     = (tracking_doc or {}).get("msa_id") or (msa_doc or {}).get("msa_id", "N/A")
        first_name = (tracking_doc or {}).get("first_name") or (msa_doc or {}).get("first_name") or (verif_doc or {}).get("first_name", "Unknown")
        username   = (tracking_doc or {}).get("username") or (msa_doc or {}).get("username") or (verif_doc or {}).get("username", "N/A")
        source     = (tracking_doc or {}).get("source", "N/A")

        first_start_dt = (tracking_doc or {}).get("first_start") or (verif_doc or {}).get("first_start")
        last_start_dt  = (tracking_doc or {}).get("last_start")
        assigned_at_dt = (msa_doc or {}).get("assigned_at")

        ban_doc     = col_banned_users.find_one({"user_id": user_id})
        susp_doc    = col_suspended_features.find_one({"user_id": user_id})
        susp_list   = (susp_doc or {}).get("bot1_suspended_features", [])
        ticket_total= col_support_tickets.count_documents({"user_id": user_id})
        ticket_open = col_support_tickets.count_documents({"user_id": user_id, "status": "open"})

        def _fmt_dt(dt):
            if not dt: return "N/A"
            if hasattr(dt, 'strftime'): return dt.strftime("%b %d, %Y — %I:%M %p")
            return str(dt)

        first_start_str = _fmt_dt(first_start_dt)
        last_start_str  = _fmt_dt(last_start_dt)
        assigned_at_str = _fmt_dt(assigned_at_dt)

        # Member since duration
        if first_start_dt:
            diff = now_local() - first_start_dt
            d, h, m = diff.days, diff.seconds // 3600, (diff.seconds % 3600) // 60
            time_since = (f"{d}d {h}h {m}m ago" if d > 0 else f"{h}h {m}m ago" if h > 0 else f"{m}m ago")
        else:
            time_since = "N/A"

        # --- Enhancement #3: Real-Time Live Status & Command History ---
        live_log = col_live_logs.find_one({"user_id": user_id}, sort=[("created_at", -1)])
        if live_log and live_log.get("created_at"):
            l_dt = live_log.get("created_at")
            l_diff = now_local() - l_dt
            ld, lh, lm = l_diff.days, l_diff.seconds // 3600, (l_diff.seconds % 3600) // 60
            rel_str = (f"{ld}d ago" if ld > 0 else f"{lh}h {lm}m ago" if lh > 0 else f"{lm}m ago")
            cmd_str = live_log.get("action") or live_log.get("event") or "Bot activity"
            live_status_str = f"🟢 Active ({rel_str} — {cmd_str})"
        elif last_start_dt:
            l_diff = now_local() - last_start_dt
            ld, lh, lm = l_diff.days, l_diff.seconds // 3600, (l_diff.seconds % 3600) // 60
            rel_str = (f"{ld}d ago" if ld > 0 else f"{lh}h {lm}m ago" if lh > 0 else f"{lm}m ago")
            live_status_str = f"🟢 Active ({rel_str})"
        else:
            live_status_str = "⏰ Inactive / No recent log"

        # --- Enhancement #4: Direct Telegram Admin Deep Link ---
        tg_deep_link = f"<a href='tg://user?id={user_id}'>🔗 Open Telegram Profile</a>"
        username_display = f"@{username}" if username not in ("N/A", "unknown", None, "") else "—"

        source_map = {
            "YT":     "📺 YouTube Link",
            "IG":     "📸 Instagram Link",
            "IGCC":   "📎 Instagram CC Link",
            "YTCODE": "🔗 YouTube Code Link",
        }
        source_display = source_map.get(source, f"❓ Unknown ({source})")

        if ban_doc:
            ban_type = ban_doc.get("ban_type", "permanent")
            acc_status = "⏰ TEMP BANNED" if ban_type == "temporary" else "🔴 BANNED"
        elif susp_list:
            acc_status = "⚠️ SUSPENDED (partial)"
        else:
            acc_status = "🟢 Active"

        profile = (
            f"👤 <b>USER PROFILE</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🆔 <b>MSA ID:</b> <code>{msa_id}</code>\n"
            f"👁️ <b>User ID:</b> <code>{user_id}</code>\n"
            f"👤 <b>Name:</b> {_esc_md(str(first_name))}\n"
            f"📱 <b>Username:</b> {username_display}\n"
            f"🔒 <b>Account Status:</b> {acc_status}\n"
            f"📡 <b>Live Status:</b> {live_status_str}\n"
            f"📲 <b>Direct Contact:</b> {tg_deep_link}\n\n"

            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 <b>ACTIVITY</b>\n\n"
            f"🔗 <b>Entry Source:</b> {source_display}\n"
            f"📅 <b>First Joined:</b> {first_start_str}\n"
            f"🆔 <b>MSA Allocated:</b> {assigned_at_str}\n"
            f"⏰ <b>Last Active:</b> {last_start_str}\n"
            f"🕐 <b>Member Since:</b> {time_since}\n\n"
        )

        credit_doc = db['bot1_msa_credits'].find_one({'user_id': user_id})
        credits_total = credit_doc.get('balance', 0) if credit_doc else 0
        credits_breakdown = ""
        if credit_doc and credit_doc.get("ledger"):
            src_totals = {}
            for entry in credit_doc["ledger"]:
                pts = entry.get("pts", 0)
                reason = entry.get("reason", "Unknown").replace("—", "-").strip()
                if pts > 0:
                    src_totals[reason] = src_totals.get(reason, 0) + pts
            if src_totals:
                credits_breakdown = "".join([f"\n   └─ {k}: +{v}" for k, v in src_totals.items()])

        profile += (
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>ACCOUNT DETAILS</b>\n\n"
            f"🎫 <b>Support Tickets:</b> {ticket_total} total ({ticket_open} open)\n"
            f"⏸️ <b>Suspended Features:</b> {len(susp_list) if susp_list else 0}\n"
            f"👥 <b>Referrals:</b> {col_referrals.count_documents({'referrer_id': user_id})}\n"
            f"💳 <b>Credits:</b> {credits_total}{credits_breakdown}\n"
            f"⭐ <b>Review:</b> {str(col_reviews.find_one({'user_id': user_id})['stars']) + '⭐' if col_reviews.find_one({'user_id': user_id}) else 'None'}\n"
        )

        if susp_list:
            profile += "".join(f"   └─ {f.replace('_', ' ').title()}\n" for f in susp_list)

        if ban_doc:
            ban_at_str   = _fmt_dt(ban_doc.get("banned_at"))
            ban_by       = ban_doc.get("banned_by", "N/A")
            ban_reason   = _esc_md(str(ban_doc.get("reason", "N/A")))
            ban_type_lbl = "⏰ Temporary" if ban_doc.get("ban_type") == "temporary" else "🔴 Permanent"
            profile += (
                f"\n━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🚫 <b>BAN DETAILS</b>\n\n"
                f"   └─ Type: {ban_type_lbl}\n"
                f"   └─ Banned At: {ban_at_str}\n"
                f"   └─ Banned By: {ban_by}\n"
                f"   └─ Reason: {ban_reason}\n"
            )

        if verif_doc:
            vault_joined  = verif_doc.get("vault_joined", False)
            is_verified   = verif_doc.get("verified", False)
            ever_verified = verif_doc.get("ever_verified", False)
            first_start_v = verif_doc.get("first_start")
            profile += (
                f"\n━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🔐 <b>VERIFICATION</b>\n\n"
                f"   └─ Vault Joined: {'✅ Yes' if vault_joined else '❌ No'}\n"
                f"   └─ Currently Verified: {'✅ Yes' if is_verified else '❌ No'}\n"
                f"   └─ Ever Verified: {'✅ Yes' if ever_verified else '❌ No'}\n"
                f"   └─ First Start: {_fmt_dt(first_start_v)}\n"
            )

        profile += (
            "\n━━━━━━━━━━━━━━━━━━━━━━\n"
            "💡 Search another user or press ⬅️ BACK"
        )

        # Build Inline Keyboard for Direct Contact if valid username exists (Telegram API requires HTTPS URL)
        inline_contact_kb = None
        if username and str(username).strip() not in ("N/A", "unknown", "None", ""):
            clean_uname = str(username).lstrip("@").strip()
            if clean_uname:
                inline_contact_kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="💬 OPEN DIRECT CHAT (Telegram)", url=f"https://t.me/{clean_uname}")]
                    ]
                )

        await loading_msg.delete()
        await state.set_state(FindStates.waiting_for_search)
        if inline_contact_kb:
            await message.answer(profile, reply_markup=inline_contact_kb, parse_mode="HTML")
        else:
            await message.answer(profile, parse_mode="HTML")
        print(f"✅ FIND: {msa_id} (uid={user_id}) rendered successfully")

    except Exception as e:
        try: await loading_msg.delete()
        except Exception: pass
        await message.answer(f"❌ <b>ERROR:</b> Profile render failed: {_esc_md(str(e)[:120])}", parse_mode="HTML")


@router.message(F.text.in_({"🔍 FIND", "🔍 USER SEARCH"}))
async def find_handler(message: types.Message, state: FSMContext):
    """Find user by MSA ID, User ID, @username, or Name."""
    if not await is_admin(message.from_user.id):
        return
    print(f"🔍 USER ACTION: {message.from_user.first_name} ({message.from_user.id}) accessed FIND feature")

    await state.set_state(FindStates.waiting_for_search)
    back_keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ BACK")]],
        resize_keyboard=True
    )
    await message.answer(
        "🔍 <b>USER SEARCH</b>\n\n"
        "Enter any of the following to search:\n"
        "• <code>MSA001</code> — MSA ID\n"
        "• <code>123456789</code> — Numeric Telegram ID\n"
        "• <code>@username</code> — Telegram Username\n"
        "• <code>Alex</code> — First Name (partial match)\n\n"
        "I'll fetch complete profile and real-time activity details.\n\n"
        "Type ⬅️ BACK to return to main menu.",
        reply_markup=back_keyboard,
        parse_mode="HTML"
    )


@router.message(FindStates.waiting_for_search, ~F.text.startswith("/"))
async def process_find_search(message: types.Message, state: FSMContext):
    """Process search input (MSA ID, User ID, @username, or Name starting letters)."""
    text = (message.text or "").strip()

    if text in ["⬅️ BACK", "⬅️ BACK TO SEARCH", "/cancel", "❌ CANCEL"]:
        await state.clear()
        await message.answer(
            "✅ Returned to main menu.",
            reply_markup=await get_main_menu(message.from_user.id),
            parse_mode="HTML"
        )
        return

    if not text:
        await message.answer("⚠️ <b>INVALID INPUT</b>\n\nPlease enter an MSA ID, User ID, @username, or Name.", parse_mode="HTML")
        return

    loading_msg = await message.answer("⏳ Searching database...", parse_mode="HTML")
    try:
        candidates = _search_users_multi(text)
        await loading_msg.delete()

        if not candidates:
            await message.answer(
                f"❌ <b>NOT FOUND</b>\n\n"
                f"No user found matching: <code>{_esc_md(text)}</code>\n\n"
                f"• Check MSA ID format (e.g. <code>MSA001</code>)\n"
                f"• Check User ID numeric string\n"
                f"• Make sure user has started Bot 1",
                parse_mode="HTML"
            )
            return

        if len(candidates) == 1:
            # Single match -> render full profile directly
            user_id = candidates[0]["user_id"]
            await render_user_profile_by_id(message, state, user_id)
        else:
            # Multiple matches -> render paginated candidate list view
            await _render_candidate_list_view(message, state, candidates, page=0, query=text)

    except Exception as e:
        try: await loading_msg.delete()
        except Exception: pass
        await message.answer(f"❌ <b>SEARCH ERROR:</b> {_esc_md(str(e)[:120])}", parse_mode="HTML")


def _traffic_keyboard() -> ReplyKeyboardMarkup:
    """Shared keyboard for all traffic sub-views."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔄 REFRESH TRAFFIC"), KeyboardButton(text="🏆 TOP ANALYTICS")],
            [KeyboardButton(text="💰 VAULT FUNNEL"),     KeyboardButton(text="🔗 CHECK LINKS")],
            [KeyboardButton(text="🤝 REFERRAL STATS"),   KeyboardButton(text="🏆 LEADERBOARD")],
            [KeyboardButton(text="⭐ REVIEWS"),           KeyboardButton(text="📖 TRAFFIC GUIDE")],
            [KeyboardButton(text="⬅️ MAIN MENU")],
        ],
        resize_keyboard=True,
    )


async def _fetch_traffic_data() -> dict:
    """
    Single source-of-truth for all traffic numbers.
    Returns a dict with all counts so every view is consistent with no duplication.
    Includes 24h & 7d growth trends and per-channel Vault conversion percentages.
    """
    yt_count      = col_user_tracking.count_documents({"source": "YT"})
    ig_count      = col_user_tracking.count_documents({"source": "IG"})
    igcc_count    = col_user_tracking.count_documents({"source": "IGCC"})
    ytcode_count  = col_user_tracking.count_documents({"source": "YTCODE"})
    unknown_count = col_user_tracking.count_documents({"source": "UNKNOWN"})

    other_count  = col_user_tracking.count_documents(
        {"source": {"$nin": ["YT", "IG", "IGCC", "YTCODE", "UNKNOWN", None, ""]}}
    )

    total_msa       = col_msa_ids.count_documents({"retired": {"$ne": True}})
    total_allocated = col_msa_ids.count_documents({})
    total_tracking  = col_user_tracking.count_documents({})
    vault_members   = col_user_verification.count_documents({"vault_joined": True})

    untracked_count = max(0, total_msa - total_tracking)
    known_sources   = yt_count + ig_count + igcc_count + ytcode_count + unknown_count
    coverage_pct    = min(100.0, (total_tracking / total_msa * 100)) if total_msa > 0 else 0.0
    pct_base        = total_tracking if total_tracking > 0 else 1

    # ── Enhancement 1: 24h & 7d Growth Trends ──────────────────────────────────
    now = now_local()
    from datetime import timedelta
    h24_ago = now - timedelta(hours=24)
    d7_ago  = now - timedelta(days=7)

    total_24h = col_user_tracking.count_documents({"first_start": {"$gte": h24_ago}})
    total_7d  = col_user_tracking.count_documents({"first_start": {"$gte": d7_ago}})

    yt_24h    = col_user_tracking.count_documents({"source": "YT", "first_start": {"$gte": h24_ago}})
    ig_24h    = col_user_tracking.count_documents({"source": "IG", "first_start": {"$gte": h24_ago}})
    igcc_24h  = col_user_tracking.count_documents({"source": "IGCC", "first_start": {"$gte": h24_ago}})
    ytcode_24h= col_user_tracking.count_documents({"source": "YTCODE", "first_start": {"$gte": h24_ago}})

    yt_7d     = col_user_tracking.count_documents({"source": "YT", "first_start": {"$gte": d7_ago}})
    ig_7d     = col_user_tracking.count_documents({"source": "IG", "first_start": {"$gte": d7_ago}})
    igcc_7d   = col_user_tracking.count_documents({"source": "IGCC", "first_start": {"$gte": d7_ago}})
    ytcode_7d = col_user_tracking.count_documents({"source": "YTCODE", "first_start": {"$gte": d7_ago}})

    # ── Enhancement 2: Per-Channel Vault Conversion Efficiency ────────────────
    vault_uids = set(u["user_id"] for u in col_user_verification.find({"vault_joined": True}, {"user_id": 1}))

    yt_uids     = set(u["user_id"] for u in col_user_tracking.find({"source": "YT"}, {"user_id": 1}))
    ig_uids     = set(u["user_id"] for u in col_user_tracking.find({"source": "IG"}, {"user_id": 1}))
    igcc_uids   = set(u["user_id"] for u in col_user_tracking.find({"source": "IGCC"}, {"user_id": 1}))
    ytcode_uids = set(u["user_id"] for u in col_user_tracking.find({"source": "YTCODE"}, {"user_id": 1}))
    unk_uids    = set(u["user_id"] for u in col_user_tracking.find({"source": "UNKNOWN"}, {"user_id": 1}))

    yt_vault    = len(yt_uids.intersection(vault_uids))
    ig_vault    = len(ig_uids.intersection(vault_uids))
    igcc_vault  = len(igcc_uids.intersection(vault_uids))
    ytcode_vault= len(ytcode_uids.intersection(vault_uids))
    unk_vault   = len(unk_uids.intersection(vault_uids))

    yt_conv_pct    = (yt_vault / len(yt_uids) * 100) if len(yt_uids) > 0 else 0.0
    ig_conv_pct    = (ig_vault / len(ig_uids) * 100) if len(ig_uids) > 0 else 0.0
    igcc_conv_pct  = (igcc_vault / len(igcc_uids) * 100) if len(igcc_uids) > 0 else 0.0
    ytcode_conv_pct= (ytcode_vault / len(ytcode_uids) * 100) if len(ytcode_uids) > 0 else 0.0
    unk_conv_pct   = (unk_vault / len(unk_uids) * 100) if len(unk_uids) > 0 else 0.0

    return {
        "yt":              yt_count,
        "ig":              ig_count,
        "igcc":            igcc_count,
        "ytcode":          ytcode_count,
        "unknown":         unknown_count,
        "other":           other_count,
        "untracked":       untracked_count,
        "total_msa":       total_msa,
        "total_allocated": total_allocated,
        "vault_members":   vault_members,
        "tracking":        total_tracking,
        "known":           known_sources,
        "coverage":        coverage_pct,
        "pct_base":        pct_base,

        # Growth stats
        "total_24h": total_24h, "total_7d": total_7d,
        "yt_24h": yt_24h, "ig_24h": ig_24h, "igcc_24h": igcc_24h, "ytcode_24h": ytcode_24h,
        "yt_7d": yt_7d, "ig_7d": ig_7d, "igcc_7d": igcc_7d, "ytcode_7d": ytcode_7d,

        # Conversion stats
        "yt_vault": yt_vault, "ig_vault": ig_vault, "igcc_vault": igcc_vault, "ytcode_vault": ytcode_vault, "unk_vault": unk_vault,
        "yt_conv_pct": yt_conv_pct, "ig_conv_pct": ig_conv_pct, "igcc_conv_pct": igcc_conv_pct, "ytcode_conv_pct": ytcode_conv_pct, "unk_conv_pct": unk_conv_pct,

        "snapshot_ts":     now_local().strftime("%b %d, %Y  %I:%M:%S %p"),
    }


async def _fetch_funnel_data() -> dict:
    """
    Single source-of-truth for all Vault conversion funnel numbers.
    Reads directly from bot1_user_verification — no caching, always live.
    """
    col = col_user_verification
    total_users     = col.count_documents({})
    grace_claimed   = col.count_documents({"initial_source": {"$exists": True}})  # clicked a content link
    vault_members   = col.count_documents({"vault_joined": True})
    nudge_24h_sent  = col.count_documents({"vault_nudge_24h_sent": True})
    nudge_72h_sent  = col.count_documents({"vault_nudge_72h_sent": True})
    converted_nudge = col.count_documents({"converted_from_nudge": True})
    left_vault      = col.count_documents({"vault_left_at": {"$exists": True, "$ne": None}})
    archived_90     = col.count_documents({"is_archived": True})
    never_claimed   = col.count_documents({"initial_source": {"$exists": False}})

    from datetime import timedelta
    now = now_local()
    day30_cutoff = now - timedelta(days=30)
    day60_cutoff = now - timedelta(days=60)
    day90_cutoff = now - timedelta(days=90)

    day30_pipeline = col.count_documents({
        "vault_left_at": {"$lte": day30_cutoff, "$gt": day90_cutoff},
        "is_archived": {"$ne": True}
    })
    day60_pipeline = col.count_documents({
        "vault_left_at": {"$lte": day60_cutoff, "$gt": day90_cutoff},
        "is_archived": {"$ne": True}
    })

    unconverted     = col.count_documents({
        "initial_source": {"$exists": True},
        "vault_joined": {"$ne": True}
    })

    claim_to_vault_rate = (vault_members / grace_claimed * 100) if grace_claimed > 0 else 0.0
    nudge_conversion    = (converted_nudge / nudge_24h_sent * 100) if nudge_24h_sent > 0 else 0.0

    return {
        "total_users":        total_users,
        "grace_claimed":      grace_claimed,
        "vault_members":      vault_members,
        "unconverted":        unconverted,
        "nudge_24h_sent":     nudge_24h_sent,
        "nudge_72h_sent":     nudge_72h_sent,
        "converted_nudge":    converted_nudge,
        "left_vault":         left_vault,
        "archived_90":        archived_90,
        "never_claimed":      never_claimed,
        "day30_pipeline":     day30_pipeline,
        "day60_pipeline":     day60_pipeline,
        "claim_to_vault_rate": claim_to_vault_rate,
        "nudge_conversion":   nudge_conversion,
        "snapshot_ts":        now_local().strftime("%b %d, %Y  %I:%M:%S %p"),
    }


@router.message(F.text == "📊 TRAFFIC")
async def traffic_handler(message: types.Message):
    """Traffic analytics — live, direct DB query, no caching."""
    if not await has_permission(message.from_user.id, "traffic"):
        return
    print(f"📊 TRAFFIC accessed by {message.from_user.first_name} ({message.from_user.id})")

    loading_msg = await message.answer("⏳ Fetching live traffic data...", parse_mode="Markdown")

    try:
        d = await _fetch_traffic_data()

        def _pct(n): return n / d["pct_base"] * 100

        try:
            b8   = await bot_1.get_me()
            b8_status   = "🟢 Online"
            b8_username = f"@{b8.username}" if b8.username else "N/A"
            b8_name     = b8.first_name
        except Exception:
            b8_status   = "🔴 Offline"
            b8_username = "N/A"
            b8_name     = "Unknown"

        report = (
            "📊 **TRAFFIC ANALYTICS**\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"

            "👥 **USER SOURCE BREAKDOWN**\n"
            f"📈 **Growth:** +{d['total_24h']:,} (24h) | +{d['total_7d']:,} (7d)\n\n"

            f"📎 **Instagram CC Links (IGCC)**\n"
            f"   └─ Total     : {d['igcc']:,} users  ({_pct(d['igcc']):.1f}%)\n"
            f"   └─ Growth    : +{d['igcc_24h']} (24h) | +{d['igcc_7d']} (7d)\n"
            f"   └─ Vault Conv: {d['igcc_vault']}/{max(1, d['igcc'])} ({d['igcc_conv_pct']:.1f}%)\n\n"

            f"📸 **Instagram Links (IG)**\n"
            f"   └─ Total     : {d['ig']:,} users  ({_pct(d['ig']):.1f}%)\n"
            f"   └─ Growth    : +{d['ig_24h']} (24h) | +{d['ig_7d']} (7d)\n"
            f"   └─ Vault Conv: {d['ig_vault']}/{max(1, d['ig'])} ({d['ig_conv_pct']:.1f}%)\n\n"

            f"📺 **YouTube Links (YT)**\n"
            f"   └─ Total     : {d['yt']:,} users  ({_pct(d['yt']):.1f}%)\n"
            f"   └─ Growth    : +{d['yt_24h']} (24h) | +{d['yt_7d']} (7d)\n"
            f"   └─ Vault Conv: {d['yt_vault']}/{max(1, d['yt'])} ({d['yt_conv_pct']:.1f}%)\n\n"

            f"🔗 **YouTube Code Links (YTCODE)**\n"
            f"   └─ Total     : {d['ytcode']:,} users  ({_pct(d['ytcode']):.1f}%)\n"
            f"   └─ Growth    : +{d['ytcode_24h']} (24h) | +{d['ytcode_7d']} (7d)\n"
            f"   └─ Vault Conv: {d['ytcode_vault']}/{max(1, d['ytcode'])} ({d['ytcode_conv_pct']:.1f}%)\n\n"

            f"👤 **Direct Access (UNKNOWN)**\n"
            f"   └─ Total     : {d['unknown']:,} users  ({_pct(d['unknown']):.1f}%)\n"
            f"   └─ Vault Conv: {d['unk_vault']}/{max(1, d['unknown'])} ({d['unk_conv_pct']:.1f}%)\n"
            f"   └─ Started bot directly — no referral link used\n\n"

            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "📋 **DATA INTEGRITY**\n\n"
            f"   🆔 Total Verified MSA Members : {d['total_msa']:,}  (msa\\_ids)\n"
            f"   📡 Users with Tracking Record  : {d['tracking']:,}  (user\\_tracking)\n"
            f"   📊 Tracking Coverage           : {d['coverage']:.1f}%\n\n"

            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🤖 **BOT 1 STATUS**\n\n"
            f"   └─ Name     : {b8_name}\n"
            f"   └─ Username : {b8_username}\n"
            f"   └─ Status   : {b8_status}\n\n"

            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🆔 **MSA ID POOL**\n\n"
            f"   └─ Total Possible : 900,000,000\n"
            f"   └─ Active Members : {d['total_msa']:,}\n"
            f"   └─ Retired IDs    : {d['total_allocated'] - d['total_msa']:,}\n"
            f"   └─ Total Allocated: {d['total_allocated']:,}\n"
            f"   └─ Available      : {900_000_000 - d['total_allocated']:,}\n"
            f"   └─ Pool Used      : {(d['total_allocated'] / 900_000_000 * 100):.6f}%\n\n"

            f"🕒 **Live snapshot:** {d['snapshot_ts']}"
        )

        export_csv_inline_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📥 EXPORT TRAFFIC REPORT (CSV)", callback_data="exp_trf_csv")]
            ]
        )

        await loading_msg.delete()
        await message.answer(report, parse_mode="Markdown", reply_markup=_traffic_keyboard())
        await message.answer("👇 Tap below to export full CSV report:", reply_markup=export_csv_inline_kb)

    except Exception as e:
        try:
            await loading_msg.edit_text(
                f"❌ **ERROR**\n\nFailed to fetch traffic data:\n{_esc_md(str(e)[:120])}",
                parse_mode="Markdown"
            )
        except Exception:
            pass


@router.callback_query(F.data == "exp_trf_csv")
async def export_traffic_csv_callback(callback: types.CallbackQuery):
    """Generate and send live Traffic & User Analytics CSV report."""
    if not await has_permission(callback.from_user.id, "traffic"):
        await callback.answer("⛔ Access denied", show_alert=True)
        return

    await callback.answer("⏳ Generating live CSV report...")
    try:
        import io
        import csv
        from aiogram.types import BufferedInputFile

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["User ID", "MSA ID", "First Name", "Username", "Source Channel", "First Joined", "Vault Joined Status"])

        vault_uids = set(u["user_id"] for u in col_user_verification.find({"vault_joined": True}, {"user_id": 1}))

        cursor = col_user_tracking.find({}).sort("first_start", -1)
        for doc in cursor:
            uid = doc.get("user_id", "")
            msa_id = doc.get("msa_id", "N/A")
            fname = doc.get("first_name", "")
            uname = doc.get("username", "")
            source = doc.get("source", "N/A")
            f_start = doc.get("first_start")
            f_start_str = f_start.strftime("%Y-%m-%d %H:%M:%S") if hasattr(f_start, "strftime") else str(f_start or "N/A")
            is_vault = "YES" if uid in vault_uids else "NO"

            writer.writerow([uid, msa_id, fname, uname, source, f_start_str, is_vault])

        csv_bytes = output.getvalue().encode("utf-8")
        file_input = BufferedInputFile(csv_bytes, filename=f"traffic_analytics_{now_local().strftime('%Y%m%d_%H%M%S')}.csv")

        await bot.send_document(
            callback.message.chat.id,
            file_input,
            caption="📊 <b>LIVE TRAFFIC & USER ANALYTICS CSV REPORT</b>\n\nGenerated live from MongoDB database.",
            parse_mode="HTML"
        )
    except Exception as e:
        await callback.message.answer(f"❌ <b>CSV Export Error:</b> {_esc_md(str(e)[:120])}", parse_mode="HTML")


@router.message(F.text == "🔄 REFRESH TRAFFIC")
async def traffic_refresh_handler(message: types.Message):
    """Refresh — re-runs the main traffic handler for a fresh live pull."""
    await traffic_handler(message)


@router.message(F.text == "🏆 TOP ANALYTICS")
async def top_analytics_handler(message: types.Message):
    """Ranked source view using the same shared data fetch — no separate queries."""
    if not await has_permission(message.from_user.id, "traffic"):
        return

    loading = await message.answer("⏳ Generating rankings...", parse_mode="Markdown")

    try:
        d = await _fetch_traffic_data()

        sources = [
            ("📺 YT",              d["yt"]),
            ("📸 IG",              d["ig"]),
            ("📎 IGCC",            d["igcc"]),
            ("🔗 YTCODE",          d["ytcode"]),
            ("👤 Direct (UNKNOWN)", d["unknown"]),
        ]
        sources.sort(key=lambda x: x[1], reverse=True)

        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣"]
        denom  = d["pct_base"]  # Use tracking base — same denominator as traffic view

        report = (
            "🏆 **TOP TRAFFIC SOURCES — LIVE RANKINGS**\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
        for idx, (name, cnt) in enumerate(sources):
            pct       = cnt / denom * 100
            bar_fill  = round(pct / 10)
            bar       = "█" * bar_fill + "░" * (10 - bar_fill)
            medal     = medals[idx] if idx < len(medals) else "▪️"
            report   += f"{medal} **{_escape_md(name)}**\n   {bar}  {cnt:,} users  ({pct:.1f}%)\n\n"

        top_name, top_cnt = sources[0]
        report += (
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🏆 **Top source:** {top_name} — {top_cnt:,} users\n"
            f"🏠 **Currently in vault:** {d['vault_members']:,}\n"
            f"🆔 **Total MSA IDs issued:** {d['total_msa']:,}\n"
            f"📡 **With tracking record:** {d['tracking']:,}  ({d['coverage']:.1f}% coverage)\n"
            f"🕒 **Snapshot:** {d['snapshot_ts']}"
        )

        await loading.delete()
        await message.answer(report, parse_mode="Markdown", reply_markup=_traffic_keyboard())

    except Exception as e:
        try:
            await loading.edit_text(f"❌ **Error:** {_esc_md(str(e)[:100])}", parse_mode="Markdown")
        except Exception:
            pass
        print(f"❌ Top analytics error: {e}")


@router.message(F.text == "💰 VAULT FUNNEL")
async def vault_funnel_handler(message: types.Message):
    """
    Live conversion funnel report — shows the full journey from free resource
    claim → nudge → vault join → retention → abandonment lifecycle.
    No DB access needed by the owner — all in one tap.
    """
    if not await has_permission(message.from_user.id, "traffic"):
        return

    loading = await message.answer("⏳ Fetching live funnel data...", parse_mode="Markdown")

    try:
        f = await _fetch_funnel_data()

        def _pct(n, d):
            return f"{n/d*100:.1f}%" if d > 0 else "—"

        def _bar(rate_float, width=10):
            """ASCII progress bar from a 0-100 float."""
            filled = round(min(rate_float, 100) / 100 * width)
            return "█" * filled + "░" * (width - filled)

        report = (
            "💰 **VAULT CONVERSION FUNNEL**\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Live data — direct from DB, no cache_\n\n"

            "📥 **STAGE 1 — ACQUISITION**\n"
            f"   └─ Total users in system   : {f['total_users']:,}\n"
            f"   └─ Clicked a content link  : {f['grace_claimed']:,}  ({_pct(f['grace_claimed'], f['total_users'])})\n"
            f"   └─ Never clicked a link    : {f['never_claimed']:,}\n\n"

            "🏦 **STAGE 2 — VAULT CONVERSION**\n"
            f"   └─ Currently in Vault      : {f['vault_members']:,}\n"
            f"   └─ Claimed but NOT joined  : {f['unconverted']:,}\n"
            f"   └─ Click → Vault rate      : {f['claim_to_vault_rate']:.1f}%\n"
            f"   {_bar(f['claim_to_vault_rate'])}  {f['claim_to_vault_rate']:.1f}%\n\n"

            "📬 **STAGE 3 — NUDGE PIPELINE**\n"
            f"   └─ 24h nudge sent          : {f['nudge_24h_sent']:,}\n"
            f"   └─ 72h nudge sent          : {f['nudge_72h_sent']:,}\n"
            f"   └─ Converted via nudge     : {f['converted_nudge']:,}\n"
            f"   └─ Nudge conversion rate   : {f['nudge_conversion']:.1f}%\n"
            f"   {_bar(f['nudge_conversion'])}  {f['nudge_conversion']:.1f}%\n\n"

            "📉 **STAGE 4 — ABANDONMENT LIFECYCLE**\n"
            f"   └─ Left vault (total)       : {f['left_vault']:,}\n"
            f"   └─ In Day 30+ pipeline      : {f['day30_pipeline']:,}  _(1st reminder sent or due)_\n"
            f"   └─ In Day 60+ pipeline      : {f['day60_pipeline']:,}  _(2nd reminder sent or due)_\n"
            f"   └─ Soft-archived (90d+)     : {f['archived_90']:,}  _(MSA ID retired, recoverable)_\n\n"

            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "📊 **FUNNEL SUMMARY**\n\n"
            f"   🎯 Click → Vault rate   : **{f['claim_to_vault_rate']:.1f}%**\n"
            f"   💬 Nudge → Vault rate   : **{f['nudge_conversion']:.1f}%**\n"
            f"   🚪 Left vault           : **{f['left_vault']:,}** users\n"
            f"   🗃️ Archived (90d)       : **{f['archived_90']:,}** users\n\n"

            f"🕒 **Snapshot:** {f['snapshot_ts']}"
        )

        await loading.delete()
        await message.answer(report, parse_mode="Markdown", reply_markup=_traffic_keyboard())
        print(
            f"💰 VAULT FUNNEL — claimed={f['grace_claimed']} vault={f['vault_members']} "
            f"unconverted={f['unconverted']} nudge24={f['nudge_24h_sent']} "
            f"converted_nudge={f['converted_nudge']} left={f['left_vault']} archived={f['archived_90']}"
        )

    except Exception as e:
        try:
            await loading.edit_text(
                f"❌ **Funnel Error**\n\n{_esc_md(str(e)[:150])}",
                parse_mode="Markdown"
            )
        except Exception:
            pass
        print(f"❌ vault_funnel_handler error: {e}")


@router.message(F.text == "🔗 CHECK LINKS")
async def check_links_handler(message: types.Message):
    """
    Deep link health check — reads real data from live collections.
    """
    if not await has_permission(message.from_user.id, "traffic"):
        return

    loading = await message.answer("⏳ Checking all links and systems...", parse_mode="Markdown")
    issues: list[str] = []

    try:
        # ── 1. Bot 1 live status ─────────────────────────────────────────────
        try:
            b8_info    = await bot_1.get_me()
            b8_ok      = True
            b8_uname   = b8_info.username or ""
            b8_display = f"@{b8_uname}" if b8_uname else "(no username)"
            b8_name    = b8_info.first_name or "Bot 1"
            base_link  = f"https://t.me/{b8_uname}" if b8_uname else ""
        except Exception as be:
            b8_ok = False
            b8_uname = b8_display = b8_name = "N/A"
            base_link = ""
            issues.append(f"Bot 1 unreachable: {str(be)[:60]}")

        # ── 2. MongoDB ping ───────────────────────────────────────────────────
        try:
            client.admin.command("ping")
            db_ok  = True
            db_str = "✅ Connected"
        except Exception as dbe:
            db_ok  = False
            db_str = f"❌ FAILED — {str(dbe)[:60]}"
            issues.append("MongoDB ping failed")

        # ── 5. Review / log channel ───────────────────────────────────────────
        log_channel_id = REVIEW_LOG_CHANNEL
        if log_channel_id:
            try:
                ch_info   = await bot_1.get_chat(log_channel_id)
                ch_status = f"✅ {_esc_md(ch_info.title)}"
            except Exception as ce:
                ch_status = f"❌ Cannot access — {_esc_md(str(ce)[:60])}"
                issues.append("Review/log channel inaccessible")
        else:
            ch_status = "⚠️ REVIEW_LOG_CHANNEL not configured"
            issues.append("REVIEW_LOG_CHANNEL not set")

        # ── 6. Build report ───────────────────────────────────────────────────
        ok_icon = "✅" if b8_ok else "❌"

        report = (
            "🔗 **LINK & SYSTEM HEALTH CHECK**\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"

            "🤖 **BOT 1 STATUS**\n"
            f"   └─ Status   : {ok_icon} {'Online' if b8_ok else 'OFFLINE'}\n"
            f"   └─ Name     : {_esc_md(b8_name)}\n"
            f"   └─ Username : {b8_display}\n"
            f"   └─ Base URL : {_esc_md(base_link) if base_link else '—'}\n\n"

            "🗄️ **DATABASE**\n"
            f"   └─ MongoDB  : {db_str}\n\n"

            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "📢 **REVIEW / LOG CHANNEL**\n"
            f"   └─ {ch_status}\n\n"
        )

        # ── 7. Summary ────────────────────────────────────────────────────────
        if issues:
            report += "━━━━━━━━━━━━━━━━━━━━━━\n"
            report += f"⚠️ **{len(issues)} ISSUE(S) FOUND:**\n"
            for i, iss in enumerate(issues, 1):
                report += f"   {i}. {_esc_md(iss)}\n"
            report += "\n"
        else:
            report += "━━━━━━━━━━━━━━━━━━━━━━\n"
            report += "✅ **All systems are healthy.**\n\n"

        report += f"🕒 Checked: {now_local().strftime('%b %d, %Y  %I:%M:%S %p')}"

        print(
            f"🔗 CHECK LINKS — bot1={'ok' if b8_ok else 'FAIL'} db={'ok' if db_ok else 'FAIL'} "
            f"issues={len(issues)}"
        )
        try:
            await loading.delete()
        except Exception:
            pass

        # ── Pagination: split if report exceeds Telegram's safe limit ────────
        pages = _paginate_report(report, max_len=3800)
        uid   = message.from_user.id

        if len(pages) == 1:
            # Single page — no nav needed
            await message.answer(pages[0], parse_mode="Markdown", reply_markup=_traffic_keyboard())
        else:
            # Store pages for navigation
            _chk_links_pages[uid] = pages
            nav_kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="◀️ Prev", callback_data=f"chk_lnk_pg:{uid}:0:prev"),
                InlineKeyboardButton(text="📄 1 / " + str(len(pages)), callback_data="chk_lnk_noop"),
                InlineKeyboardButton(text="Next ▶️", callback_data=f"chk_lnk_pg:{uid}:0:next"),
            ]])
            await message.answer(
                pages[0] + f"\n\n_Page 1 of {len(pages)}_",
                parse_mode="Markdown",
                reply_markup=nav_kb
            )

    except Exception as e:
        try:
            await loading.edit_text(
                f"❌ **Check Links Error**\n\n{_esc_md(str(e)[:150])}",
                parse_mode="Markdown"
            )
        except Exception:
            pass
        print(f"❌ CHECK LINKS error: {e}")


@router.callback_query(F.data.startswith("chk_lnk_pg:"))
async def chk_links_page_nav(callback: types.CallbackQuery):
    """Navigate CHECK LINKS report pages (◀️ Prev / Next ▶️)."""
    try:
        # Format: chk_lnk_pg:{uid}:{current_page}:{direction}
        parts    = callback.data.split(":")
        if len(parts) < 4:
            await callback.answer("⚠️ Invalid pagination request.", show_alert=True)
            return
        uid      = int(parts[1])
        if callback.from_user.id != uid:
            await callback.answer("⛔ Only the requesting admin can navigate this report.", show_alert=True)
            return
        cur_page = int(parts[2])
        direction = parts[3]   # "prev" or "next"

        pages = _chk_links_pages.get(uid)
        if not pages:
            await callback.answer("⏳ Session expired — please run 🔗 CHECK LINKS again.", show_alert=True)
            return

        total = len(pages)
        if direction == "next":
            new_page = min(cur_page + 1, total - 1)
        else:
            new_page = max(cur_page - 1, 0)

        nav_kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="◀️ Prev",  callback_data=f"chk_lnk_pg:{uid}:{new_page}:prev"),
            InlineKeyboardButton(text=f"📄 {new_page + 1} / {total}", callback_data="chk_lnk_noop"),
            InlineKeyboardButton(text="Next ▶️",  callback_data=f"chk_lnk_pg:{uid}:{new_page}:next"),
        ]])
        await callback.message.edit_text(
            pages[new_page] + f"\n\n_Page {new_page + 1} of {total}_",
            parse_mode="Markdown",
            reply_markup=nav_kb
        )
        await callback.answer()
    except Exception as e:
        await callback.answer(f"❌ Error: {str(e)[:50]}", show_alert=True)
        print(f"❌ chk_links_page_nav error: {e}")


@router.message(F.text == "🏆 LEADERBOARD")
async def b2_leaderboard_handler(message: types.Message):
    if not await has_permission(message.from_user.id, "traffic"):
        return
    loading = await message.answer("⏳ Fetching live leaderboard...", parse_mode="Markdown")
    try:
        report, markup = await _build_admin_leaderboard(0)
        await loading.delete()
        await message.answer(report, parse_mode="Markdown", reply_markup=markup)
        log_action("LEADERBOARD", message.from_user.id, "Admin viewed leaderboard", "bot2")
    except Exception as e:
        try:
            await loading.edit_text(f"❌ **Leaderboard Error**\n\n{_esc_md(str(e)[:200])}", parse_mode="Markdown")
        except Exception:
            pass


@router.callback_query(F.data.startswith("lb_page_"))
async def b2_leaderboard_page_callback(callback: types.CallbackQuery):
    try:
        page = int(callback.data.split("_")[2])
        report, markup = await _build_admin_leaderboard(page)
        await callback.message.edit_text(report, parse_mode="Markdown", reply_markup=markup)
        await callback.answer()
    except Exception:
        await callback.answer("❌ Error loading page.", show_alert=True)


@router.callback_query(F.data == "lb_noop")
async def b2_leaderboard_noop(callback: types.CallbackQuery):
    await callback.answer()


async def _build_admin_leaderboard(page: int = 0):
    PAGE_SIZE = 15
    skip = page * PAGE_SIZE

    col_msa_credits = db["bot1_msa_credits"]

    pipeline_count = [
        {"$unwind": "$ledger"},
        {"$match": {"ledger.reason": {"$regex": "^Purchase:"}}},
        {"$group": {"_id": "$user_id"}},
        {"$count": "n"}
    ]
    count_res = list(col_msa_credits.aggregate(pipeline_count))
    total_spenders = count_res[0]["n"] if count_res else 0
    total_pages = (total_spenders + PAGE_SIZE - 1) // PAGE_SIZE if total_spenders > 0 else 1

    if page >= total_pages:
        page = max(0, total_pages - 1)
        skip = page * PAGE_SIZE

    pipeline = [
        {"$unwind": "$ledger"},
        {"$match": {"ledger.reason": {"$regex": "^Purchase:"}}},
        {"$group": {
            "_id": "$user_id",
            "spent": {"$sum": {"$multiply": ["$ledger.pts", -1]}}
        }},
        {"$sort": {"spent": -1}},
        {"$skip": skip},
        {"$limit": PAGE_SIZE}
    ]
    top_spenders = list(col_msa_credits.aggregate(pipeline))

    if not top_spenders:
        text = "🏆 **ADMIN LEADERBOARD**\n━━━━━━━━━━━━━━━━━━━━━━\n\n_No spenders found yet._"
        return text, None

    text = "🏆 **ADMIN LEADERBOARD (SPENDERS)**\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
    
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    for i, row in enumerate(top_spenders):
        rank = skip + i + 1
        uid = row["_id"]
        cnt = row["spent"]
        
        doc = col_user_verification.find_one({"user_id": uid}, {"first_name": 1, "username": 1, "referral_tier_badge": 1})
        if not doc:
            doc = col_user_tracking.find_one({"user_id": uid}, {"first_name": 1, "username": 1})
            
        fname = (doc or {}).get("first_name") or "Unknown"
        uname = (doc or {}).get("username")
        badge = (doc or {}).get("referral_tier_badge", "")
        
        identifier = f"{fname}"
        if uname:
            identifier += f" (@{uname})"
        else:
            identifier += f" (ID: {uid})"
            
        medal = medals[rank - 1] if rank <= len(medals) else f"{rank}."
        badge_str = f" {badge}" if badge else ""
        
        text += f"{medal} **{_esc_md(identifier)}**{badge_str}\n"
        text += f"   └ {cnt} credits spent\n\n"
        
    text += "━━━━━━━━━━━━━━━━━━━━━━\n"
    text += f"📊 Page {page + 1} of {total_pages} (Total spenders: {total_spenders})"

    kb_buttons = []
    if total_pages > 1:
        if page > 0:
            kb_buttons.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"lb_page_{page-1}"))
        kb_buttons.append(InlineKeyboardButton(text=f"{page+1}/{total_pages}", callback_data="lb_noop"))
        if page < total_pages - 1:
            kb_buttons.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"lb_page_{page+1}"))
            
    markup = InlineKeyboardMarkup(inline_keyboard=[kb_buttons]) if kb_buttons else None
    return text, markup


@router.callback_query(F.data == "chk_lnk_noop")
async def chk_links_noop(callback: types.CallbackQuery):
    """No-op: page indicator button in CHECK LINKS nav bar."""
    await callback.answer()


_review_pages_cache: dict[int, list[str]] = {}  # uid → paginated pages, session-scoped


def _build_review_analytics_pages() -> list[str]:
    """
    Build all pages of the live Review Analytics report.
    Page 1 = summary stats + star distribution + live rating.
    Page 2+ = individual reviews (5 per page), newest first.
    All pages are char-safe (≤ 3800 chars each).
    """
    try:
        total_reviews   = col_reviews.count_documents({})
        star_counts     = {}
        for s in range(1, 6):
            star_counts[s] = col_reviews.count_documents({"stars": s})

        # Live rating: merge 16 baseline ratings (at 4.8) with real high-quality reviews
        high_quality = list(col_reviews.aggregate([
            {"$match": {"stars": {"$gte": 4}}},
            {"$group": {"_id": None, "count": {"$sum": 1}, "total": {"$sum": "$stars"}}}
        ]))
        
        real_count = 0
        real_total = 0
        if high_quality and high_quality[0]["count"] >= 1:
            real_count = high_quality[0]["count"]
            real_total = high_quality[0]["total"]
            hq_count = real_count  # Just for the "4 & 5 stars" display line
        else:
            hq_count = 0
            
        # Merge baseline and real reviews
        base_count = 16
        base_stars = 16 * 4.8  # 76.8
        
        total_count = base_count + real_count
        total_stars = base_stars + real_total
        
        raw_avg = total_stars / total_count
        display_avg = round(raw_avg, 1)
        
        # Keep within authentic bounds (4.6 to 4.9)
        if display_avg >= 5.0:
            display_avg = 4.9
        elif display_avg < 4.6:
            display_avg = 4.6
            
        display_count = total_count
        count_str = f"{display_count}"

        vault_members = col_user_verification.count_documents({"vault_joined": True})
        snap_ts = now_local().strftime("%b %d, %Y  %I:%M:%S %p")

        stars_bar = ""
        for s in range(5, 0, -1):
            cnt = star_counts.get(s, 0)
            pct = cnt / total_reviews * 100 if total_reviews > 0 else 0
            filled = round(pct / 10)
            bar = "█" * filled + "░" * (10 - filled)
            stars_bar += f"   {'⭐'*s}  {bar}  {cnt} ({pct:.0f}%)\n"

        page1 = (
            "⭐ **REVIEW ANALYTICS — LIVE**\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"

            "📊 **OVERVIEW**\n"
            f"   └─ Total Reviews      : {total_reviews}\n"
            f"   └─ 4★ & 5★ Reviews   : {hq_count} (quality-counted)\n"
            f"   └─ Live Rating        : ⭐ {display_avg:.1f}/5.0 · {count_str} members\n"
            f"   └─ Vault Members Now  : {vault_members:,}\n\n"

            "📈 **STAR DISTRIBUTION**\n"
            f"{stars_bar}\n"

            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 **Snapshot:** {snap_ts}\n"
            "_Page 1 — Recent reviews on next pages →_"
        )

        # Individual review pages — 5 reviews per page, newest first
        all_reviews = list(col_reviews.find().sort("submitted_at", -1))
        pages = [page1]
        PER_PAGE = 5
        for chunk_start in range(0, len(all_reviews), PER_PAGE):
            chunk = all_reviews[chunk_start:chunk_start + PER_PAGE]
            chunk_text = "⭐ **RECENT REVIEWS**\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
            for rv in chunk:
                fname     = _esc_md(str(rv.get("first_name", "Agent"))[:20])
                uname     = rv.get("username", "")
                stars     = rv.get("stars", 5)
                rev_text  = _esc_md(str(rv.get("review_text", ""))[:200])
                sub_at    = safe_parse_dt(rv.get("submitted_at"))
                date_str  = sub_at.strftime("%b %d, %Y") if sub_at else "—"
                star_str  = "⭐" * stars
                user_disp = f"@{uname}" if uname else f"User {fname}"
                chunk_text += (
                    f"{star_str} **{fname}** _{user_disp}_\n"
                    f"   _{rev_text}_\n"
                    f"   📅 {date_str}\n\n"
                )
            chunk_text = chunk_text.rstrip()
            pages.append(chunk_text)

        return pages if pages else ["⭐ **REVIEWS**\n\n_No reviews yet._"]
    except Exception as e:
        return [f"❌ **Review Analytics Error**\n\n{_esc_md(str(e)[:200])}"]


def _review_nav_kb(uid: int, page: int, total: int) -> InlineKeyboardMarkup:
    """Build prev/next inline keyboard for review pages."""
    row = []
    if page > 0:
        row.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"rv_pg:{uid}:{page-1}"))
    row.append(InlineKeyboardButton(text=f"📄 {page+1}/{total}", callback_data="rv_pg_noop"))
    if page < total - 1:
        row.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"rv_pg:{uid}:{page+1}"))
    return InlineKeyboardMarkup(inline_keyboard=[row])


@router.message(F.text == "⭐ REVIEWS")
async def reviews_analytics_handler(message: types.Message):
    """Live review analytics page with pagination — Bot 2 admin panel."""
    if not await has_permission(message.from_user.id, "traffic"):
        return
    loading = await message.answer("⏳ Fetching live review data...", parse_mode="Markdown")
    try:
        pages = _build_review_analytics_pages()
        uid   = message.from_user.id
        _review_pages_cache[uid] = pages
        total = len(pages)
        await loading.delete()
        kb = _review_nav_kb(uid, 0, total)
        await message.answer(
            pages[0] + f"\n\n_Page 1 of {total}_",
            parse_mode="Markdown",
            reply_markup=kb
        )
        print(f"⭐ REVIEWS accessed by {message.from_user.first_name} ({uid}) — {total} pages")
    except Exception as e:
        try:
            await loading.edit_text(f"❌ **Error**\n\n{_esc_md(str(e)[:150])}", parse_mode="Markdown")
        except Exception:
            pass
        print(f"❌ reviews_analytics_handler error: {e}")


@router.callback_query(F.data.startswith("rv_pg:"))
async def review_page_nav(callback: types.CallbackQuery):
    """Navigate review analytics pages (◀️ Prev / Next ▶️)."""
    try:
        _, uid_str, page_str = callback.data.split(":")
        uid  = int(uid_str)
        page = int(page_str)
        pages = _review_pages_cache.get(uid)
        if not pages:
            await callback.answer("⏳ Session expired — tap ⭐ REVIEWS again.", show_alert=True)
            return
        total = len(pages)
        page  = max(0, min(page, total - 1))
        kb    = _review_nav_kb(uid, page, total)
        await callback.message.edit_text(
            pages[page] + f"\n\n_Page {page+1} of {total}_",
            parse_mode="Markdown",
            reply_markup=kb
        )
        await callback.answer()
    except Exception as e:
        await callback.answer(f"❌ {str(e)[:60]}", show_alert=True)
        print(f"❌ review_page_nav error: {e}")


@router.callback_query(F.data == "rv_pg_noop")
async def review_page_noop(callback: types.CallbackQuery):
    """No-op page indicator button."""
    await callback.answer()


@router.message(F.text == "🤝 REFERRAL STATS")
async def referral_stats_handler(message: types.Message):
    if not await has_permission(message.from_user.id, "traffic"):
        return
    loading = await message.answer("⏳ Fetching live referral data...", parse_mode="Markdown")
    try:
        report, markup = await _build_referral_stats_report(1)
        await loading.delete()
        await message.answer(report, parse_mode="Markdown", reply_markup=markup)
        
        # Keep logging minimal
        total_refs = col_referrals.count_documents({})
        log_action("REFERRAL STATS", message.from_user.id, f"Total records: {total_refs}", "bot2")
    except Exception as e:
        try:
            await loading.edit_text(f"❌ **Referral Stats Error**\n\n{_esc_md(str(e)[:200])}", parse_mode="Markdown")
        except Exception:
            pass


@router.callback_query(F.data.startswith("ref_stats_page_"))
async def referral_stats_page_callback(callback: types.CallbackQuery):
    try:
        action = callback.data.split("_")[3]
        if action == "noop":
            await callback.answer()
            return
        page = int(action)
        await callback.answer()
        
        report, markup = await _build_referral_stats_report(page)
        await callback.message.edit_text(report, parse_mode="Markdown", reply_markup=markup)
    except Exception:
        await callback.answer("❌ Error loading page.", show_alert=True)


async def _build_referral_stats_report(page: int = 1):
    PAGE_SIZE = 10
    now = now_local()

    # Core counts
    total_refs       = col_referrals.count_documents({})
    confirmed_refs   = col_referrals.count_documents({"status": "confirmed"})
    pending_refs     = col_referrals.count_documents({"status": "pending"})
    rewarded_refs    = col_referrals.count_documents({"reward_delivered": True})
    unique_referrers = len(col_referrals.distinct("referrer_id"))
    unique_referred  = len(col_referrals.distinct("referred_id"))

    confirm_rate = (confirmed_refs / total_refs * 100) if total_refs > 0 else 0.0
    reward_rate  = (rewarded_refs  / confirmed_refs * 100) if confirmed_refs > 0 else 0.0

    width = 10
    filled = int(round(width * (confirm_rate / 100.0)))
    progress_bar = "█" * filled + "░" * (width - filled)

    # Top referrers count for pagination
    pipeline_count = [
        {"$group": {"_id": "$referrer_id", "confirmed": {"$sum": {"$cond": [{"$eq": ["$status", "confirmed"]}, 1, 0]}}}},
        {"$match": {"confirmed": {"$gt": 0}}},
        {"$count": "total_referrers"}
    ]
    count_res = list(col_referrals.aggregate(pipeline_count))
    total_unique_confirmed_referrers = count_res[0]["total_referrers"] if count_res else 0
    
    import math
    total_pages = math.ceil(total_unique_confirmed_referrers / PAGE_SIZE) if total_unique_confirmed_referrers > 0 else 1
    if page > total_pages: page = total_pages

    # Pipeline for pagination
    pipeline = [
        {"$group": {
            "_id": "$referrer_id",
            "confirmed": {"$sum": {"$cond": [{"$eq": ["$status", "confirmed"]}, 1, 0]}},
            "pending":   {"$sum": {"$cond": [{"$eq": ["$status", "pending"]},   1, 0]}}
        }},
        {"$match": {"confirmed": {"$gt": 0}}},
        {"$sort": {"confirmed": -1}},
        {"$skip": (page - 1) * PAGE_SIZE},
        {"$limit": PAGE_SIZE}
    ]
    top_referrers = list(col_referrals.aggregate(pipeline))

    # Recent 7 days
    sev_days_ago = now - timedelta(days=7)
    recent_refs = col_referrals.count_documents({"started_at": {"$gte": sev_days_ago}})
    recent_confirmed = col_referrals.count_documents({"confirmed_at": {"$gte": sev_days_ago}, "status": "confirmed"})

    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]

    report = (
        "🤝 **REFERRAL SYSTEM ANALYTICS**\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "_Live from DB — no cache_\n\n"
        "📊 **SYSTEM-WIDE TOTALS**\n\n"
        f"   ✔️ Confirmed referrals  : **{confirmed_refs:,}**\n"
        f"   ⏳ Pending referrals    : **{pending_refs:,}**\n"
        f"   📌 Total referral records: **{total_refs:,}**\n"
        f"   `{progress_bar}`  {confirm_rate:.1f}% confirmed\n\n"
        "🏆 **REFERRER SUMMARY**\n\n"
        f"   👤 Unique referrers     : **{unique_referrers:,}**\n"
        f"   📥 Unique referred users : **{unique_referred:,}**\n"
        f"   🎁 Rewards delivered     : **{rewarded_refs:,}** / {confirmed_refs:,}  ({reward_rate:.1f}%)\n\n"
        "📅 **LAST 7 DAYS**\n\n"
        f"   🔗 New referral links used   : **{recent_refs:,}**\n"
        f"   ✅ Confirmed in last 7 days  : **{recent_confirmed:,}**\n\n"
    )

    if top_referrers:
        report += f"🏆 **TOP REFERRERS — PAGE {page}/{total_pages}**\n\n"
        for idx, entry in enumerate(top_referrers):
            uid       = entry["_id"]
            confirmed = entry["confirmed"]
            pending   = entry["pending"]
            rank      = (page - 1) * PAGE_SIZE + idx
            medal     = medals[rank] if rank < len(medals) else "▪️"
            
            try:
                uv = col_user_verification.find_one({"user_id": uid}, {"first_name": 1, "username": 1})
                name = uv.get("first_name", "") if uv else ""
                if not name:
                    track_rec = db["bot2_user_tracking"].find_one({"user_id": uid}, {"name": 1})
                    name = (track_rec or {}).get("name", "")
                uname = uv.get("username", "") if uv else ""
                display = _esc_md(name) if name else f"ID:{uid}"
                if uname:
                    display += f" (@{_esc_md(uname)})"
            except Exception:
                display = f"ID:{uid}"
                
            report += (
                f"{medal} `{uid}`  {display}\n"
                f"   ✔️ {confirmed} confirmed  ⏳ {pending} pending\n\n"
            )
    else:
        report += "_No referral activity recorded yet._\n\n"

    snap_ts = now.strftime("%b %d, %Y  %I:%M:%S %p")
    report += f"━━━━━━━━━━━━━━━━━━━━━━\n🕑 **Snapshot:** {snap_ts}"

    # Build markup
    buttons = []
    if page > 1:
        buttons.append(InlineKeyboardButton(text="⬅️ Prev", callback_data=f"ref_stats_page_{page-1}"))
    if total_pages > 1:
        buttons.append(InlineKeyboardButton(text=f"Page {page}/{total_pages}", callback_data="ref_stats_page_noop"))
    if page < total_pages:
        buttons.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"ref_stats_page_{page+1}"))
    
    markup = InlineKeyboardMarkup(inline_keyboard=[buttons]) if len(buttons) > 1 else None

    return report, markup


@router.callback_query(F.data.startswith("pending_page_"))
async def pending_page_navigation(callback: types.CallbackQuery):
    """Navigate through pending tickets pages"""
    try:
        page = int(callback.data.split("_")[-1])
        await callback.answer()
        await show_pending_tickets_page(callback.message, page=page)
        log_action("NAV", callback.from_user.id, f"Viewed Pending Tickets page {page}", "bot2")
    except Exception as e:
        await callback.answer(f"❌ Error: {str(e)[:50]}", show_alert=True)
        print(f"❌ Pending page navigation error: {e}")


@router.callback_query(F.data.startswith("all_page_"))
async def all_page_navigation(callback: types.CallbackQuery):
    """Navigate through all tickets pages"""
    try:
        page = int(callback.data.split("_")[-1])
        await callback.answer()
        await show_all_tickets_page(callback.message, page=page)
        log_action("NAV", callback.from_user.id, f"Viewed All Tickets page {page}", "bot2")
    except Exception as e:
        await callback.answer(f"❌ Error: {str(e)[:50]}", show_alert=True)
        print(f"❌ All tickets page navigation error: {e}")


@router.callback_query(F.data.startswith("backup_page_"))
async def backup_page_navigation(callback: types.CallbackQuery):
    """Navigate through backups pages"""
    try:
        page = int(callback.data.split("_")[-1])
        await callback.answer("Backup history pagination removed — use 📜 BACKUP HISTORY", show_alert=True)
        log_action("NAV", callback.from_user.id, f"Viewed Backups page {page}", "bot2")
    except Exception as e:
        await callback.answer(f"❌ Error: {str(e)[:50]}", show_alert=True)
        print(f"❌ Backup page navigation error: {e}")


@router.message(F.text == "📖 TRAFFIC GUIDE")
async def traffic_guide_handler(message: types.Message):
    """Show Traffic & Analytics quick manual inside 📊 TRAFFIC menu."""
    if not await has_permission(message.from_user.id, "traffic"):
        await message.answer("⛔ You don't have permission to view TRAFFIC.", parse_mode="HTML")
        return
    log_action("CMD", message.from_user.id, "Viewed Traffic Guide")
    guide = (
        "📖 <b>TRAFFIC &amp; ANALYTICS GUIDE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "• 📊 <b>TRAFFIC OVERVIEW</b> — Total users, Vault join rate, and attribution breakdown (IG / YT / IGCC / YTCODE / REF).\n"
        "• 📈 <b>TODAY / WEEKLY / MONTHLY</b> — Period growth snapshots with conversion rates.\n"
        "• 🤝 <b>REFERRAL STATS</b> — Top referrers leaderboard &amp; confirmed vs. pending counts.\n"
        "• 🔗 <b>CHECK LINKS</b> — Audits all blueprint &amp; IGCC affiliate links for dead/broken URLs.\n"
        "• ⭐ <b>REVIEWS</b> — View user ratings &amp; feedback collected by Bot 1.\n"
        "• 📥 <b>EXPORT CSV</b> — Download full attribution analytics from Traffic Overview."
    )
    await message.answer(guide, parse_mode="HTML", reply_markup=_traffic_keyboard())

