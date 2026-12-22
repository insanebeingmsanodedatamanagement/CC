"""Bot 3 module: `bot3.handlers.rewards_store`."""
import html as _html
from aiogram import F
from aiogram import Router
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import datetime
import re

from bot3.config import _html_escape, now_local, safe_format_date
from bot3.database import col_ig_content, col_milestones, col_pdfs, col_rewards, col_store_items
from bot3.handlers.diagnosis_analytics import _check_reward_pool_stock
from bot3.services.core_services import ListStates, MilestoneStates, RW_PAGE_SIZE, RewardStates, SearchStates, StoreStates, check_authorization, get_cancel_keyboard, get_links_menu, get_main_menu, get_milestone_menu, get_next_rw_code, get_reward_menu, get_store_menu, log_user_action, parse_multi_selection_tokens

router = Router(name="bot3_rewards_store")

@router.message(F.text == "🎁 REWARD")
async def reward_menu_handler(message: types.Message):
    """Entry point to reward content management"""
    if not await check_authorization(message, "Reward Menu", "can_add"):
        return
    total = col_rewards.count_documents({})
    await message.answer(
        f"🎁 <b>REWARD CONTENT POOL</b>\n"
        f"────────────────────\n"
        f"📦 Total Rewards: <b>{total}</b>\n"
        f"🔗 Purpose: Referral reward delivery pool\n\n"
        f"ℹ️ Rewards are auto-assigned RW1, RW2... codes.\n"
        f"When a referred user joins vault, Bot 1 picks a random reward and delivers it to the referrer.",
        reply_markup=get_reward_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "➕ ADD REWARD")
async def start_add_reward(message: types.Message, state: FSMContext):
    """Start adding a new reward content item"""
    if not await check_authorization(message, "Add Reward", "can_add"):
        return
    await state.set_state(RewardStates.waiting_for_content)
    await message.answer(
        "🎁 <b>ADD REWARD CONTENT</b>\n"
        "────────────────────\n"
        "📝 <b>Paste the reward content below:</b>\n\n"
        "• Can be a link, a piece of text, a tip, or any exclusive content\n"
        "• An RW code (RW1, RW2...) will be auto-assigned\n"
        "• This content will be randomly delivered to users who refer someone",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(RewardStates.waiting_for_content, ~F.text.startswith("/"))
async def process_add_reward_content(message: types.Message, state: FSMContext):
    """Receive and store new reward content with auto-generated RW code"""
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_reward_menu())

    content = message.text.strip()
    if not content:
        await message.answer("⚠️ Content cannot be empty. Please paste your reward content:", reply_markup=get_cancel_keyboard())
        return

    rw_code, rw_number = get_next_rw_code()

    doc = {
        "rw_code": rw_code,
        "rw_number": rw_number,
        "content": content,
        "affiliate_link": "",
        "created_at": now_local(),
    }
    col_rewards.insert_one(doc)

    # Feature #21 — check reward pool stock after every add
    _check_reward_pool_stock()

    await state.clear()
    log_user_action(message.from_user, "Add Reward", f"Added {rw_code}")
    await message.answer(
        f"✅ <b>Reward Added!</b>\n\n"
        f"🎁 Code: <b>{rw_code}</b>\n"
        f"📝 Content Preview: {content[:80]}{'...' if len(content) > 80 else ''}",
        reply_markup=get_reward_menu(),
        parse_mode="HTML"
    )


@router.message(F.text == "✏️ EDIT REWARD")
async def start_edit_reward(message: types.Message, state: FSMContext):
    """Start edit flow — list all rewards and ask which to edit"""
    if not await check_authorization(message, "Edit Reward", "can_add"):
        return
    total = col_rewards.count_documents({})
    if total == 0:
        await message.answer("⚠️ No rewards found. Add one first.", reply_markup=get_reward_menu())
        return
    all_rewards = list(col_rewards.find({}, {"rw_code": 1, "rw_number": 1, "content": 1}).sort("rw_number", 1))
    lines = []
    for r in all_rewards:
        preview = str(r.get("content", ""))[:50]
        lines.append(f"• <b>{r['rw_code']}</b> — {preview}{'...' if len(str(r.get('content',''))) > 50 else ''}")
    listing = "\n".join(lines)
    await state.set_state(RewardStates.edit_waiting_for_selection)
    await message.answer(
        f"✏️ <b>EDIT REWARD</b>\n────────────────────\n{listing}\n\n"
        f"📌 Enter the RW code to edit (e.g. <code>RW1</code>) or its number (e.g. <code>1</code>):",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(RewardStates.edit_waiting_for_selection, ~F.text.startswith("/"))
async def process_edit_reward_selection(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_reward_menu())
    query = message.text.strip().upper()
    reward = None
    if query.startswith("RW") and query[2:].isdigit():
        reward = col_rewards.find_one({"rw_code": query})
    elif message.text.strip().isdigit():
        reward = col_rewards.find_one({"rw_number": int(message.text.strip())})
    if not reward:
        await message.answer("❌ Reward not found. Try again (e.g. <code>RW1</code> or <code>1</code>):", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        return
    await state.update_data(reward_id=str(reward["_id"]), rw_code=reward["rw_code"])
    await state.set_state(RewardStates.edit_waiting_for_new_content)
    await message.answer(
        f"✏️ <b>EDITING {reward['rw_code']}</b>\n\n"
        f"📌 Current content:\n<i>{reward.get('content', '')[:200]}</i>\n\n"
        f"📝 Paste the new content to replace it:",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(RewardStates.edit_waiting_for_new_content, ~F.text.startswith("/"))
async def process_edit_reward_new_content(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_reward_menu())
    new_content = message.text.strip()
    if not new_content:
        await message.answer("⚠️ Content cannot be empty. Try again:", reply_markup=get_cancel_keyboard())
        return
    data = await state.get_data()
    from bson.objectid import ObjectId
    col_rewards.update_one({"_id": ObjectId(data["reward_id"])}, {"$set": {"content": new_content}})
    await state.clear()
    log_user_action(message.from_user, "Edit Reward", f"Updated {data['rw_code']}")
    await message.answer(
        f"✅ <b>{data['rw_code']} Updated!</b>\n"
        f"📝 New preview: {new_content[:80]}{'...' if len(new_content) > 80 else ''}",
        reply_markup=get_reward_menu(), parse_mode="HTML"
    )


@router.message(F.text == "🗑️ DELETE REWARD")
async def start_delete_reward(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete Reward", "can_add"):
        return
    total = col_rewards.count_documents({})
    if total == 0:
        await message.answer("⚠️ No rewards to delete.", reply_markup=get_reward_menu())
        return
    all_rewards = list(col_rewards.find({}, {"rw_code": 1, "rw_number": 1, "content": 1}).sort("rw_number", 1))
    lines = [f"• <b>{r['rw_code']}</b> — {str(r.get('content',''))[:40]}..." for r in all_rewards]
    await state.set_state(RewardStates.delete_waiting_for_selection)
    await message.answer(
        "🗑️ <b>DELETE REWARD</b>\n────────────────────\n" + "\n".join(lines) +
        "\n\n📌 Enter RW code or number to delete:",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(RewardStates.delete_waiting_for_selection, ~F.text.startswith("/"))
async def process_delete_reward_selection(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await message.answer("❌ Cancelled.", reply_markup=get_reward_menu())
    query = message.text.strip().upper()
    reward = None
    if query.startswith("RW") and query[2:].isdigit():
        reward = col_rewards.find_one({"rw_code": query})
    elif message.text.strip().isdigit():
        reward = col_rewards.find_one({"rw_number": int(message.text.strip())})
    if not reward:
        await message.answer("❌ Not found. Try again:", reply_markup=get_cancel_keyboard())
        return
    await state.update_data(reward_id=str(reward["_id"]), rw_code=reward["rw_code"])
    await state.set_state(RewardStates.delete_waiting_for_confirm)
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="✅ CONFIRM DELETE"), KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True)
    await message.answer(
        f"⚠️ <b>Delete {reward['rw_code']}?</b>\n"
        f"📝 Content: {str(reward.get('content',''))[:100]}...\n\n"
        f"This cannot be undone.",
        reply_markup=kb, parse_mode="HTML"
    )


@router.message(RewardStates.delete_waiting_for_confirm, ~F.text.startswith("/"))
async def process_delete_reward_confirm(message: types.Message, state: FSMContext):
    if message.text == "✅ CONFIRM DELETE":
        data = await state.get_data()
        from bson.objectid import ObjectId
        col_rewards.delete_one({"_id": ObjectId(data["reward_id"])})
        await state.clear()
        log_user_action(message.from_user, "Delete Reward", f"Deleted {data['rw_code']}")
        # Feature #21 — check reward pool stock after every delete
        _check_reward_pool_stock()
        await message.answer(f"🗑️ <b>{data['rw_code']} deleted.</b>", reply_markup=get_reward_menu(), parse_mode="HTML")
    else:
        await state.clear()
        await message.answer("❌ Cancelled.", reply_markup=get_reward_menu())


@router.message(F.text == "📋 LIST REWARD")
async def list_rewards(message: types.Message, state: FSMContext):
    """Show all reward content items"""
    if not await check_authorization(message, "List Reward", "can_list"):
        return
    all_rewards = list(col_rewards.find().sort("rw_number", 1))
    if not all_rewards:
        await message.answer("⚠️ No rewards added yet. Use ➕ ADD REWARD to add one.", reply_markup=get_reward_menu())
        return
    lines = []
    for r in all_rewards:
        preview = str(r.get("content", ""))[:80]
        lines.append(
            f"🎁 <b>{r['rw_code']}</b>\n"
            f"   {preview}{'...' if len(str(r.get('content',''))) > 80 else ''}"
        )
    text = f"📋 <b>REWARD POOL</b> ({len(all_rewards)} items)\n────────────────────\n\n" + "\n\n".join(lines)
    MAX = 4000
    if len(text) <= MAX:
        await message.answer(text, reply_markup=get_reward_menu(), parse_mode="HTML")
    else:
        parts = []
        while text:
            cut = text.rfind('\n', 0, MAX)
            if cut == -1: cut = MAX
            parts.append(text[:cut])
            text = text[cut:].lstrip('\n')
        for i, part in enumerate(parts):
            kb = get_reward_menu() if i == len(parts) - 1 else None
            await message.answer(part, reply_markup=kb, parse_mode="HTML")


@router.message(F.text == "📋 LIST")
async def comprehensive_list_handler(message: types.Message, state: FSMContext):
    """Show menu to choose between ALL, IG CC, or REWARDS"""
    if not await check_authorization(message, "comprehensive_list_handler", "can_list"):
        return
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📚 ALL"), KeyboardButton(text="📸 IG CONTENT")],
        [KeyboardButton(text="🎁 REWARDS")],
        [KeyboardButton(text="⬅️ BACK")]
    ], resize_keyboard=True)
    await message.answer("📋 <b>SELECT VIEW:</b>", reply_markup=kb, parse_mode="HTML")


@router.message(F.text == "📚 ALL")
async def list_all_pdfs(message: types.Message, state: FSMContext):
    """Show all PDFs with pagination (5 per page)"""
    if not await check_authorization(message, "list_all_pdfs", "can_list"):
        return
    await state.set_state(ListStates.viewing_all)
    await send_all_pdfs_view(message, page=0)


@router.message(F.text == "📸 IG CONTENT")
async def list_ig_content(message: types.Message, state: FSMContext):
    """Show all IG content with pagination (10 per page) - from LIST menu"""
    if not await check_authorization(message, "list_ig_content", "can_list"):
        return
    await state.set_state(ListStates.viewing_ig)
    await send_all_ig_view(message, page=0)


@router.message(F.text == "⬅️ BACK")
async def back_from_list_menu(message: types.Message, state: FSMContext):
    """Handle BACK from LIST selection menu or viewing states"""
    current_state = await state.get_state()
    
    # If viewing ALL PDFs or IG CC, go back to LIST selection menu
    if current_state in [ListStates.viewing_all, ListStates.viewing_ig]:
        await state.clear()
        return await comprehensive_list_handler(message, state)
    
    # Otherwise, go back to main menu (from LIST selection menu itself)
    await state.clear()
    await message.answer("📋 <b>Main Menu</b>", reply_markup=get_main_menu(message.from_user.id), parse_mode="HTML")


async def send_all_pdfs_view(message: types.Message, page=0):
    """Display paginated PDF list (5 per page)"""
    limit = 5
    skip = page * limit
    
    total = col_pdfs.count_documents({})
    pdfs = list(col_pdfs.find().sort("index", 1).skip(skip).limit(limit))
    
    if not pdfs:
        await message.answer("⚠️ No PDFs found", reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
        return
    
    text = f"📚 <b>PDF DATA</b> (Page {page+1})\nTotal: {total}\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for pdf in pdfs:
        text += f"{pdf['index']}. <b>{_html.escape(str(pdf['name']))}</b>\n"
        text += f"🔗 Link: {pdf['link']}\n"
        text += f"💸 AFF: {pdf.get('affiliate_link', 'Not Set')}\n"
        text += f"▶️ YT Title: {pdf.get('yt_title', 'Not Set')}\n"
        text += f"🔗 YT Link: {pdf.get('yt_link', 'Not Set')}\n"
        text += f"🔑 MSA: {pdf.get('msa_code', 'Not Set')}\n\n"
    
    # Pagination buttons
    buttons = []
    if page > 0:
        buttons.append(KeyboardButton(text=f"⬅️ PREV_ALL {page}"))
    if (skip + limit) < total:
        buttons.append(KeyboardButton(text=f"➡️ NEXT_ALL {page+2}"))
    
    keyboard = []
    if buttons:
        keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="⬅️ BACK")])
    
    await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


async def send_all_ig_view(message: types.Message, page=0):
    """Display paginated IG content list (10 per page)"""
    limit = 10
    skip = page * limit
    
    total = col_ig_content.count_documents({})
    contents = list(col_ig_content.find().sort("cc_number", 1).skip(skip).limit(limit))
    
    if not contents:
        await message.answer("⚠️ No IG Content found", reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
        return
    
    text = f"📸 <b>IG CONTENT</b> (Page {page+1})\nTotal: {total}\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for idx, content in enumerate(contents, start=1):
        display_index = skip + idx
        text += f"{display_index}. {content['cc_code']}\n"
        # Show preview (50 chars)
        preview = content['name']
        if len(preview) > 50:
            preview = preview[:50] + "..."
        text += f"📝 {preview}\n\n"
    
    # Pagination buttons
    buttons = []
    if page > 0:
        buttons.append(KeyboardButton(text=f"⬅️ PREV_IGCC {page}"))
    if (skip + limit) < total:
        buttons.append(KeyboardButton(text=f"➡️ NEXT_IGCC {page+2}"))
    
    keyboard = []
    if buttons:
        keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="⬅️ BACK")])
    
    await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


@router.message(ListStates.viewing_all, ~F.text.startswith("/"))
async def handle_all_pdfs_pagination(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text.startswith("⬅️ PREV_ALL") or text.startswith("➡️ NEXT_ALL"):
        try:
            page = int(text.split()[-1]) - 1
            await send_all_pdfs_view(message, page=page)
        except Exception:
            await send_all_pdfs_view(message, page=0)
        return
    if text == "⬅️ BACK":
        await state.clear()
        await comprehensive_list_handler(message, state)
        return
    if not text:
        return

    # Multi-number / multi-code PDF lookup: e.g. "1", "1, 2, 3", "1 2 3", "1-3", "MSA101, MSA202"
    tokens = parse_multi_selection_tokens(text, max_items=15)
    all_pdfs = list(col_pdfs.find().sort("index", 1))
    matched: list[dict] = []
    not_found: list[str] = []

    for q in tokens:
        doc = None
        if q.isdigit():
            idx = int(q)
            doc = next((p for p in all_pdfs if p.get("index") == idx), None)
            if not doc and 0 < idx <= len(all_pdfs):
                doc = all_pdfs[idx - 1]
        elif q.upper().startswith("MSA"):
            doc = col_pdfs.find_one({"msa_code": {"$regex": f"^{re.escape(q)}$", "$options": "i"}})
        if doc:
            matched.append(doc)
        else:
            not_found.append(q)

    if not matched:
        return

    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    for pdf in matched:
        idx_num = pdf.get("index", "?")
        name = _html_escape(pdf.get("name", "Unnamed"))
        msa_code = pdf.get("msa_code") or "Not Set"
        pdf_link = pdf.get("link") or "Not Set"
        aff_link = pdf.get("affiliate_link") or "Not Set"
        ig_code = pdf.get("ig_start_code") or "Not Set"
        yt_code = pdf.get("yt_start_code") or "Not Set"
        detail = (
            f"📄 <b>PDF #{idx_num} — FULL DETAIL</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📝 <b>Title:</b> {name}\n"
            f"🔑 <b>MSA Code:</b> <code>{msa_code}</code>\n"
            f"🔗 <b>PDF Link:</b> {pdf_link}\n"
            f"💸 <b>Affiliate:</b> {aff_link}\n"
            f"📸 <b>IG Code:</b> <code>{ig_code}</code>  |  ▶️ <b>YT Code:</b> <code>{yt_code}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━"
        )
        await message.answer(detail, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)

    if not_found:
        await message.answer(f"⚠️ Not found: <code>{_html_escape(', '.join(not_found))}</code>", parse_mode="HTML", reply_markup=kb)


@router.message(ListStates.viewing_ig, ~F.text.startswith("/"))
async def handle_ig_cc_pagination(message: types.Message, state: FSMContext):
    text = message.text or ""

    # Pagination buttons
    if text.startswith("⬅️ PREV_IGCC") or text.startswith("➡️ NEXT_IGCC"):
        try:
            page = int(text.split()[-1]) - 1
            await send_all_ig_view(message, page=page)
        except Exception:
            await send_all_ig_view(message, page=0)
        return

    # BACK button — go to list selection menu
    if text == "⬅️ BACK":
        await state.clear()
        await comprehensive_list_handler(message, state)
        return

    # ─── Multi-item Full Detail View: "1", "1, 2, 3", "1-3", "CC1, CC2" ───
    raw_query = text.strip()
    if not raw_query:
        return

    tokens = parse_multi_selection_tokens(raw_query, max_items=15)
    all_contents = list(col_ig_content.find().sort("cc_number", 1))
    matched: list[tuple[int, dict]] = []
    not_found: list[str] = []

    for query in tokens:
        content = None
        display_index = None
        if query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(all_contents):
                content = all_contents[idx]
                display_index = int(query)
        elif query.upper().startswith("CC"):
            content = col_ig_content.find_one({"cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
            if content:
                for i, c in enumerate(all_contents, start=1):
                    if c["_id"] == content["_id"]:
                        display_index = i
                        break
        if content:
            matched.append((display_index, content))
        else:
            not_found.append(query)

    if not matched:
        await message.answer(
            "❌ <b>Not Found</b>\n\nSend one or multiple numbers (e.g. <code>1, 2, 3</code> or <code>1-3</code>) or CC codes (<code>CC1, CC2</code>).\nOr press ⬅️ BACK.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="⬅️ BACK")]],
                resize_keyboard=True
            )
        )
        return

    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="⬅️ BACK TO IG LIST")],
        [KeyboardButton(text="⬅️ BACK")]
    ], resize_keyboard=True)

    for display_index, content in matched:
        name = content.get("name", "N/A")
        aff_link = content.get("affiliate_link", "Not Set")
        start_code = content.get("start_code", "Not Set")
        ig_cc_clicks = content.get("ig_cc_clicks", 0)
        created_at = content.get("created_at")
        last_click = content.get("last_ig_cc_click")
        cc_number = content.get("cc_number", "?")

        created_str = created_at.strftime("%b %d, %Y  %I:%M %p") if isinstance(created_at, datetime) else str(created_at) if created_at else "N/A"
        last_click_str = last_click.strftime("%b %d, %Y  %I:%M %p") if isinstance(last_click, datetime) else str(last_click) if last_click else "Never"

        detail = (
            f"📸 <b>IG CONTENT — FULL DETAIL</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>#{display_index}  {content['cc_code']}</b>\n\n"
            f"📝 <b>Name / Content:</b>\n{_html_escape(name)}\n\n"
            f"💸 <b>Affiliate Link:</b>\n{aff_link}\n\n"
            f"🔗 <b>Start Code:</b> <code>{start_code}</code>\n"
            f"📊 <b>IG CC Clicks:</b> <code>{ig_cc_clicks:,}</code>\n"
            f"🔢 <b>CC Number:</b> <code>{cc_number}</code>\n\n"
            f"📅 <b>Created:</b> {created_str}\n"
            f"🖱️ <b>Last Click:</b> {last_click_str}\n"
            f"━━━━━━━━━━━━━━━━━━━━"
        )
        await message.answer(detail, parse_mode="HTML", reply_markup=kb)

    if not_found:
        await message.answer(f"⚠️ Not found: <code>{_html_escape(', '.join(not_found))}</code>", parse_mode="HTML", reply_markup=kb)


@router.message(ListStates.viewing_ig, F.text == "⬅️ BACK TO IG LIST")
async def return_to_ig_list_from_detail(message: types.Message, state: FSMContext):
    """Return to IG content list from detail view"""
    await send_all_ig_view(message, page=0)


async def send_all_rewards_view(message: types.Message, page: int = 0):
    """Display paginated store items (the active vault shop items)."""
    skip = page * RW_PAGE_SIZE
    total = col_store_items.count_documents({})
    items = list(col_store_items.find().sort("cost", 1).skip(skip).limit(RW_PAGE_SIZE))

    if not items:
        await message.answer(
            "\u26a0\ufe0f No store items found. Add some via \u2795 ADD \u2192 \U0001f6d2 REWARD \u2192 \U0001f6d2 STORE MANAGER.",
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="\u2b05\ufe0f BACK")]], resize_keyboard=True)
        )
        return

    text = f"\U0001f6cd\ufe0f <b>STORE ITEMS</b> (Page {page + 1})\nTotal: <b>{total}</b>\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
    for idx, item in enumerate(items, start=1):
        display_idx = skip + idx
        status = "\u2705 Active" if item.get("active") else "\u26d4 Inactive"
        desc_preview = str(item.get("description", ""))[:50]
        if len(str(item.get("description", ""))) > 50:
            desc_preview += "..."
        text += (
            f"{display_idx}. <b>{item.get('name','?')}</b>\n"
            f"   \U0001f4b3 Cost: {item.get('cost', 0)} Credits  |  {status}\n"
            f"   \U0001f7e2 Btn: <code>{item.get('btn_name','')}</code>\n"
            + (f"   {desc_preview}\n" if desc_preview else "")
            + "\n"
        )
    text += "\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\u2328\ufe0f <b>Tap an index number to view full reward text.</b>"

    nav_row = []
    if page > 0:
        nav_row.append(KeyboardButton(text=f"\u2b05\ufe0f PREV_RW {page}"))
    if (skip + RW_PAGE_SIZE) < total:
        nav_row.append(KeyboardButton(text=f"\u27a1\ufe0f NEXT_RW {page + 2}"))
    keyboard = []
    if nav_row:
        keyboard.append(nav_row)
    keyboard.append([KeyboardButton(text="\u2b05\ufe0f BACK")])
    await message.answer(
        text,
        reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True),
        parse_mode="HTML"
    )


@router.message(F.text == "🎁 REWARDS")
async def list_rewards_entry(message: types.Message, state: FSMContext):
    """Entry from 📋 LIST → 🎁 REWARDS"""
    if not await check_authorization(message, "List Rewards", "can_list"):
        return
    await state.set_state(RewardStates.viewing_list)
    await send_all_rewards_view(message, page=0)


@router.message(RewardStates.viewing_list, ~F.text.startswith("/"))
async def handle_rewards_list_state(message: types.Message, state: FSMContext):
    """Handle pagination and full-detail lookup for reward list."""
    text = message.text or ""

    # PREV / NEXT pagination
    if text.startswith("⬅️ PREV_RW") or text.startswith("➡️ NEXT_RW"):
        try:
            page = int(text.split()[-1]) - 1
            await send_all_rewards_view(message, page=page)
        except Exception:
            await send_all_rewards_view(message, page=0)
        return

    # BACK — return to LIST selection menu
    if text == "⬅️ BACK":
        await state.clear()
        await comprehensive_list_handler(message, state)
        return

    # Full detail view — by index number
    query = text.strip()
    if not query:
        return

    all_items = list(col_store_items.find().sort("cost", 1))
    item = None
    display_idx = None

    if query.isdigit():
        idx = int(query) - 1
        if 0 <= idx < len(all_items):
            item = all_items[idx]
            display_idx = int(query)

    if not item:
        await message.answer(
            "\u274c <b>Not Found</b>\n\nSend an index number (e.g. <code>1</code>) to view full reward text.\nOr press \u2b05\ufe0f BACK.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="\u2b05\ufe0f BACK")]], resize_keyboard=True)
        )
        return

    reward_text = str(item.get("reward_text", "\u2014 No reward text set \u2014"))
    created_at = item.get("created_at")
    created_str = created_at.strftime("%b %d, %Y  %I:%M %p") if hasattr(created_at, 'strftime') else str(created_at) if created_at else "N/A"
    status = "\u2705 Active" if item.get("active") else "\u26d4 Inactive"

    detail_header = (
        f"\U0001f6cd\ufe0f <b>STORE ITEM — REWARD TEXT</b>\n"
        f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
        f"<b>#{display_idx}  {item.get('name','?')}</b>\n"
        f"\U0001f4b3 Cost: {item.get('cost', 0)} Credits  |  {status}\n"
        f"\U0001f7e2 Btn: <code>{item.get('btn_name','')}</code>\n"
        + (f"\U0001f4dd Desc: {item.get('description','') or '\u2014'}\n" if item.get('description') else "")
        + f"\U0001f4c5 Added: {created_str}\n"
        f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
        f"\U0001f381 <b>Reward Text:</b>\n"
    )
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="\u2b05\ufe0f BACK TO REWARD LIST")],
        [KeyboardButton(text="\u2b05\ufe0f BACK")]
    ], resize_keyboard=True)

    MAX = 4096 - len(detail_header)
    if len(reward_text) <= MAX:
        await message.answer(detail_header + reward_text, parse_mode="HTML", reply_markup=kb)
    else:
        await message.answer(detail_header, parse_mode="HTML")
        chunks = [reward_text[i:i + 4096] for i in range(0, len(reward_text), 4096)]
        for ci, chunk in enumerate(chunks):
            await message.answer(chunk, reply_markup=kb if ci == len(chunks) - 1 else None)


@router.message(RewardStates.viewing_list, F.text == "⬅️ BACK TO REWARD LIST")
async def back_to_reward_list(message: types.Message, state: FSMContext):
    await send_all_rewards_view(message, page=0)


@router.message(F.text == "\U0001f381 REWARD LINKS")
async def reward_links_handler(message: types.Message):
    """REWARD LINKS removed — redirect to Store Manager."""
    if not await check_authorization(message, "Reward Links", "can_list"):
        return
    await message.answer(
        "\U0001f6d2 Reward Links have moved. Use <b>\u2795 ADD \u2192 \U0001f381 REWARD \u2192 \U0001f6d2 STORE MANAGER</b> to manage store items.",
        reply_markup=get_links_menu(), parse_mode="HTML"
    )


@router.message(F.text == "⬅️ BACK TO REWARD MENU")
async def back_to_reward_menu(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Back to Reward", "can_add"):
        return
    await state.clear()
    total = col_rewards.count_documents({})
    ms_total = col_milestones.count_documents({})
    store_total = col_store_items.count_documents({})
    await message.answer(
        f"<b>🎁 REWARD MENU</b>\n"
        f"────────────────────\n"
        f"📦 Rewards Pool: <b>{total}</b>\n"
        f"🎯 Milestones: <b>{ms_total}</b>\n"
        f"🛒 Store Items: <b>{store_total}</b>",
        reply_markup=get_reward_menu(), parse_mode="HTML"
    )


@router.message(F.text == "🎯 MILESTONES")
async def milestones_menu_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Milestones", "can_add"):
        return
    await state.clear()
    total = col_milestones.count_documents({})
    await message.answer(
        f"<b>🎯 MILESTONE MANAGER</b>\n────────────────────\n"
        f"Active Milestones: <b>{total}</b>\n\n"
        f"Milestones fire automatically when a user hits the required referral count.\n"
        f"They can award bonus MSA Credits, a badge, and a custom reward text.",
        reply_markup=get_milestone_menu(), parse_mode="HTML"
    )


@router.message(F.text == "📋 LIST MILESTONES")
async def list_milestones(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "List Milestones", "can_list"):
        return
    await state.clear()
    docs = list(col_milestones.find().sort("refs_required", 1))
    if not docs:
        await message.answer("⚠️ No milestones set yet. Add one first!", reply_markup=get_milestone_menu())
        return
    lines = ["<b>🎯 MILESTONES</b>\n────────────────────"]
    for d in docs:
        lines.append(
            f"<b>{d.get('badge','🏅')} {d.get('refs_required')} refs → {d.get('name','?')}</b>\n"
            f"   💎 Bonus: {d.get('bonus_credits',0)} MSA Credits\n"
            f"   🎁 Reward: {str(d.get('reward_text','None'))[:60]}"
        )
    await message.answer("\n\n".join(lines), reply_markup=get_milestone_menu(), parse_mode="HTML")


@router.message(F.text == "➕ ADD MILESTONE")
async def add_milestone_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Add Milestone", "can_add"):
        return
    await state.set_state(MilestoneStates.waiting_for_refs)
    await message.answer(
        "<b>➕ ADD MILESTONE</b>\n────────────────────\n"
        "Step 1/5: How many <b>confirmed referrals</b> triggers this milestone?\n"
        "<i>Example: 3  (for 3 referrals)</i>",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(MilestoneStates.waiting_for_refs, ~F.text.startswith("/"))
async def add_milestone_refs(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    try:
        refs = int(message.text.strip())
        if refs < 1: raise ValueError
    except ValueError:
        return await message.answer("⚠️ Enter a positive number.", reply_markup=get_cancel_keyboard())
    if col_milestones.find_one({"refs_required": refs}):
        return await message.answer(f"⚠️ A milestone for <b>{refs} refs</b> already exists. Delete it first.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    await state.update_data(refs=refs)
    await state.set_state(MilestoneStates.waiting_for_name)
    await message.answer("Step 2/5: Enter a <b>milestone name</b>.\n<i>Example: Silver Networker</i>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(MilestoneStates.waiting_for_name, ~F.text.startswith("/"))
async def add_milestone_name(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    await state.update_data(name=message.text.strip())
    await state.set_state(MilestoneStates.waiting_for_badge)
    await message.answer("Step 3/5: Enter a <b>badge emoji</b> for this milestone.\n<i>Example: 🥈</i>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(MilestoneStates.waiting_for_badge, ~F.text.startswith("/"))
async def add_milestone_badge(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    await state.update_data(badge=message.text.strip())
    await state.set_state(MilestoneStates.waiting_for_credits)
    await message.answer("Step 4/5: How many <b>bonus MSA Credits</b> to award? (Enter 0 for none)", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(MilestoneStates.waiting_for_credits, ~F.text.startswith("/"))
async def add_milestone_credits(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    try:
        pts = max(0, int(message.text.strip()))
    except ValueError:
        return await message.answer("⚠️ Enter a number (0 or more).", reply_markup=get_cancel_keyboard())
    await state.update_data(bonus_credits=pts)
    await state.set_state(MilestoneStates.waiting_for_reward_txt)
    await message.answer("Step 5/5: Enter the <b>reward text</b> delivered to the user when they hit this milestone.\n<i>This can be a link, a secret message, or any exclusive content.</i>\n\nType <code>SKIP</code> to leave empty.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(MilestoneStates.waiting_for_reward_txt, ~F.text.startswith("/"))
async def add_milestone_reward_txt(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    reward_txt = "" if message.text.strip().upper() == "SKIP" else message.text.strip()
    data = await state.get_data()
    doc = {
        "refs_required": data["refs"],
        "name": data["name"],
        "badge": data["badge"],
        "bonus_credits": data["bonus_credits"],
        "reward_text": reward_txt,
        "created_at": now_local()
    }
    col_milestones.insert_one(doc)
    await state.clear()
    await message.answer(
        f"✅ <b>Milestone Added!</b>\n────────────────────\n"
        f"{data['badge']} <b>{data['refs']} refs → {data['name']}</b>\n"
        f"💎 Bonus: {data['bonus_credits']} MSA Credits\n"
        f"🎁 Reward: {reward_txt[:60] if reward_txt else 'None'}",
        reply_markup=get_milestone_menu(), parse_mode="HTML"
    )


@router.message(F.text == "🗑️ DELETE MILESTONE")
async def delete_milestone_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete Milestone", "can_add"):
        return
    docs = list(col_milestones.find().sort("refs_required", 1))
    if not docs:
        return await message.answer("⚠️ No milestones to delete.", reply_markup=get_milestone_menu())
    lines = ["<b>🗑️ DELETE MILESTONE</b>\nType the <b>refs_required number</b> to delete:\n────────────────────"]
    for d in docs:
        lines.append(f"• <b>{d['refs_required']}</b> → {d.get('badge','')} {d.get('name','?')}")
    await state.set_state(MilestoneStates.delete_select)
    await message.answer("\n".join(lines), reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(MilestoneStates.delete_select, ~F.text.startswith("/"))
async def delete_milestone_confirm(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    try:
        refs = int(message.text.strip())
    except ValueError:
        return await message.answer("⚠️ Enter a valid number.", reply_markup=get_cancel_keyboard())
    doc = col_milestones.find_one({"refs_required": refs})
    if not doc:
        return await message.answer(f"❌ No milestone found for {refs} refs.", reply_markup=get_cancel_keyboard())
    await state.update_data(del_refs=refs, del_name=doc.get("name","?"))
    await state.set_state(MilestoneStates.delete_confirm)
    await message.answer(
        f"⚠️ Delete milestone <b>{doc.get('badge','')} {refs} refs → {doc.get('name','?')}</b>?\n"
        f"Type <code>CONFIRM</code> to delete.",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(MilestoneStates.delete_confirm, ~F.text.startswith("/"))
async def delete_milestone_execute(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_milestone_menu())
    if message.text.strip().upper() != "CONFIRM":
        return await message.answer("Type exactly <code>CONFIRM</code> to proceed.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    data = await state.get_data()
    col_milestones.delete_one({"refs_required": data["del_refs"]})
    await state.clear()
    await message.answer(f"✅ Milestone <b>{data['del_refs']} refs → {data['del_name']}</b> deleted.", reply_markup=get_milestone_menu(), parse_mode="HTML")


@router.message(F.text == "🛒 STORE MANAGER")
async def store_menu_handler(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Store Manager", "can_add"):
        return
    await state.clear()
    total = col_store_items.count_documents({})
    active = col_store_items.count_documents({"active": True})
    await message.answer(
        f"<b>🛒 VAULT STORE MANAGER</b>\n────────────────────\n"
        f"Total Items: <b>{total}</b> | Active: <b>{active}</b>\n\n"
        f"Items set here appear in the user's 💎 MSA CREDITS shop.\n"
        f"Users spend MSA Credits to unlock reward text (link, file info, etc.).",
        reply_markup=get_store_menu(), parse_mode="HTML"
    )


def _store_limits_text(d: dict) -> str:
    """Human summary of an item's stock limit / end date (both optional)."""
    max_stock = int(d.get("max_stock") or 0)
    sold = int(d.get("purchase_count") or 0)
    stock = f"{max(0, max_stock - sold)}/{max_stock} left" if max_stock > 0 else "Unlimited"
    if max_stock > 0 and sold >= max_stock:
        stock = f"SOLD OUT ({sold}/{max_stock})"
    exp = d.get("expires_at")
    ends = exp.strftime("%d %b %Y %I:%M %p") if hasattr(exp, "strftime") else "No end date"
    return f"📦 Stock: {stock} | ⏳ {ends}"


def _parse_store_expiry(text: str, now):
    """'NONE' → None (no end date). Otherwise a future local datetime; raises ValueError if invalid."""
    t = " ".join((text or "").strip().split())
    if t.upper() in ("NONE", "NO", "0", "OFF"):
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        if "%H" not in fmt:
            dt = dt.replace(hour=23, minute=59)  # date only → end of that day
        if dt <= now:
            raise ValueError("past")
        return dt
    raise ValueError("format")


@router.message(F.text == "📋 LIST STORE ITEMS")
async def list_store_items(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "List Store Items", "can_list"):
        return
    await state.clear()
    docs = list(col_store_items.find().sort("cost", 1))
    if not docs:
        await message.answer("⚠️ No store items yet. Add one!", reply_markup=get_store_menu())
        return
    lines = ["<b>🛒 STORE ITEMS</b>\n────────────────────"]
    for i, d in enumerate(docs, 1):
        status = "✅ Active" if d.get("active") else "⛔ Inactive"
        lines.append(
            f"<b>{i}. {_html.escape(str(d.get('name','?')))}</b> — {d.get('cost',0)} Credits | {status}\n"
            f"   {_store_limits_text(d)}\n"
            f"   {_html.escape(str(d.get('description',''))[:60])}"
        )
    lines.append("\n👉 <b>Type an item number to view its full reward payload.</b>")
    await state.update_data(store_docs=[str(d["_id"]) for d in docs])
    await state.set_state(StoreStates.list_select)
    await message.answer("\n\n".join(lines), reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(StoreStates.list_select, ~F.text.startswith("/"))
async def list_store_select(message: types.Message, state: FSMContext):
    if message.text in ["❌ CANCEL", "⬅️ BACK"]:
        await state.clear(); return await message.answer("⬅️ Back to Store Manager.", reply_markup=get_store_menu())
    try:
        from bson.objectid import ObjectId
        idx = int(message.text.strip()) - 1
        data = await state.get_data()
        doc_ids = data.get("store_docs", [])
        if idx < 0 or idx >= len(doc_ids): raise ValueError
    except (ValueError, IndexError):
        return await message.answer("⚠️ Enter a valid item number, or tap ⬅️ BACK.", reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
    
    doc = col_store_items.find_one({"_id": ObjectId(doc_ids[idx])})
    if not doc:
        return await message.answer("❌ Item not found.", reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
    
    status = "✅ Active" if doc.get("active") else "⛔ Inactive"
    content = (
        f"<b>🛒 STORE ITEM: {doc.get('name', '?')}</b>\n"
        f"────────────────────\n"
        f"<b>Button Label:</b> <code>{doc.get('btn_name', '?')}</code>\n"
        f"<b>Cost:</b> {doc.get('cost', 0)} Credits\n"
        f"<b>Status:</b> {status}\n"
        f"{_store_limits_text(doc)}\n\n"
        f"<b>Preview Description:</b>\n{doc.get('description', 'None')}\n\n"
        f"<b>💎 FULL REWARD PAYLOAD:</b>\n"
        f"<pre>{_html.escape(doc.get('reward_text', ''))}</pre>\n"
    )
    
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True)
    await message.answer(content, reply_markup=kb, parse_mode="HTML")


@router.message(F.text == "➕ ADD STORE ITEM")
async def add_store_item_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Add Store Item", "can_add"):
        return
    await state.set_state(StoreStates.waiting_for_name)
    await message.answer(
        "<b>➕ ADD STORE ITEM</b>\n────────────────────\n"
        "Step 1/4: Enter the <b>item name</b>.\n<i>Example: Viral Hook Playbook</i>",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(StoreStates.waiting_for_name, ~F.text.startswith("/"))
async def add_store_name(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    await state.update_data(name=message.text.strip())
    await state.set_state(StoreStates.waiting_for_desc)
    await message.answer("Step 2/4: Enter a short <b>description</b> (shown in shop preview).\nType <code>SKIP</code> to leave empty.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(StoreStates.waiting_for_desc, ~F.text.startswith("/"))
async def add_store_desc(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    desc = "" if message.text.strip().upper() == "SKIP" else message.text.strip()
    await state.update_data(description=desc)
    await state.set_state(StoreStates.waiting_for_cost)
    await message.answer("Step 3/4: How many <b>MSA Credits</b> does this item cost?\n<i>Example: 500</i>", reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(StoreStates.waiting_for_cost, ~F.text.startswith("/"))
async def add_store_cost(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    try:
        cost = int(message.text.strip())
        if cost < 1: raise ValueError
    except ValueError:
        return await message.answer("⚠️ Enter a positive number.", reply_markup=get_cancel_keyboard())
    await state.update_data(cost=cost)
    await state.set_state(StoreStates.waiting_for_btn_name)
    await message.answer(
        "Step 4/5: Enter a short <b>button label</b> for this item.\n"
        "This appears as a keyboard button inside the 🛍️ REWARD STORE.\n"
        "<i>Max 25 chars. Example: 🔥 Hook Playbook</i>",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(StoreStates.waiting_for_btn_name, ~F.text.startswith("/"))
async def add_store_btn_name(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    await state.update_data(btn_name=message.text.strip()[:25])
    await state.set_state(StoreStates.waiting_for_reward_txt)
    await message.answer(
        "Step 5/5: Enter the <b>reward text</b> delivered after purchase.\n"
        "<i>This is a link, instructions, or exclusive content the user receives.</i>",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(StoreStates.waiting_for_reward_txt, ~F.text.startswith("/"))
async def add_store_reward_txt(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    import uuid
    data = await state.get_data()
    item_id = str(uuid.uuid4())[:8]
    doc = {
        "item_id": item_id,
        "name": data["name"],
        "description": data["description"],
        "cost": data["cost"],
        "btn_name": data.get("btn_name", data["name"][:25]),
        "reward_text": message.text.strip(),
        "active": True,
        "created_at": now_local()
    }
    col_store_items.insert_one(doc)
    await state.clear()
    await message.answer(
        f"✅ <b>Store Item Added!</b>\n────────────────────\n"
        f"<b>{data['name']}</b>\n"
        f"🔘 Button Label: <code>{doc['btn_name']}</code>\n"
        f"💰 Cost: {data['cost']} MSA Credits\n"
        f"🆔 Item ID: <code>{item_id}</code>\n"
        f"✅ Status: Active (visible in 🛍️ REWARD STORE)\n\n"
        f"<i>Tip: set a stock limit or an end date via ✏️ EDIT STORE ITEM.</i>",
        reply_markup=get_store_menu(), parse_mode="HTML"
    )


@router.message(F.text == "🗑️ DELETE STORE ITEM")
async def delete_store_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Delete Store Item", "can_add"):
        return
    docs = list(col_store_items.find().sort("cost", 1))
    if not docs:
        return await message.answer("⚠️ No store items to delete.", reply_markup=get_store_menu())
    lines = ["<b>🗑️ DELETE STORE ITEM</b>\nType the <b>item number</b> to delete:\n────────────────────"]
    for i, d in enumerate(docs, 1):
        lines.append(f"<b>{i}.</b> {d.get('name','?')} — {d.get('cost',0)} Credits")
    await state.update_data(store_docs=[str(d["_id"]) for d in docs])
    await state.set_state(StoreStates.delete_select)
    await message.answer("\n".join(lines), reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(StoreStates.delete_select, ~F.text.startswith("/"))
async def delete_store_confirm(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    try:
        idx = int(message.text.strip()) - 1
        data = await state.get_data()
        doc_ids = data.get("store_docs", [])
        if idx < 0 or idx >= len(doc_ids): raise ValueError
    except (ValueError, IndexError):
        return await message.answer("⚠️ Enter a valid item number.", reply_markup=get_cancel_keyboard())
    from bson.objectid import ObjectId
    doc = col_store_items.find_one({"_id": ObjectId(doc_ids[idx])})
    if not doc:
        return await message.answer("❌ Item not found.", reply_markup=get_cancel_keyboard())
    await state.update_data(del_oid=doc_ids[idx], del_name=doc.get("name","?"))
    await state.set_state(StoreStates.delete_confirm)
    await message.answer(
        f"⚠️ Delete store item <b>{doc.get('name','?')}</b>?\nType <code>CONFIRM</code> to proceed.",
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(StoreStates.delete_confirm, ~F.text.startswith("/"))
async def delete_store_execute(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    if message.text.strip().upper() != "CONFIRM":
        return await message.answer("Type exactly <code>CONFIRM</code>.", reply_markup=get_cancel_keyboard(), parse_mode="HTML")
    from bson.objectid import ObjectId
    data = await state.get_data()
    col_store_items.delete_one({"_id": ObjectId(data["del_oid"])})
    await state.clear()
    await message.answer(f"✅ Store item <b>{data['del_name']}</b> deleted.", reply_markup=get_store_menu(), parse_mode="HTML")


_STORE_EDIT_FIELDS = {
    "1": ("name",        "Item Name"),
    "2": ("btn_name",    "Button Label"),
    "3": ("description", "Description"),
    "4": ("cost",        "Cost (Credits)"),
    "5": ("reward_text", "Reward Text"),
    "6": ("active",      "Toggle Active/Inactive"),
    "7": ("max_stock",   "Stock Limit"),
    "8": ("expires_at",  "End Date"),
}


def _store_field_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="1. Name"),         KeyboardButton(text="2. Button Label")],
        [KeyboardButton(text="3. Description"),  KeyboardButton(text="4. Cost")],
        [KeyboardButton(text="5. Reward Text"),  KeyboardButton(text="6. Toggle Active")],
        [KeyboardButton(text="7. Stock Limit"),  KeyboardButton(text="8. End Date")],
        [KeyboardButton(text="❌ CANCEL")],
    ], resize_keyboard=True)


@router.message(F.text == "✏️ EDIT STORE ITEM")
async def edit_store_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Edit Store Item", "can_add"):
        return
    docs = list(col_store_items.find().sort("cost", 1))
    if not docs:
        return await message.answer("⚠️ No store items yet. Add one first!", reply_markup=get_store_menu())
    lines = ["<b>✏️ EDIT STORE ITEM</b>\nType the <b>item number</b> to edit:\n────────────────────"]
    for i, d in enumerate(docs, 1):
        status = "✅" if d.get("active") else "⛔"
        lines.append(f"<b>{i}.</b> {d.get('name','?')} — {d.get('cost',0)} Credits  {status}")
    await state.update_data(store_docs=[str(d["_id"]) for d in docs])
    await state.set_state(StoreStates.edit_select)
    await message.answer("\n".join(lines), reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(StoreStates.edit_select, ~F.text.startswith("/"))
async def edit_store_select(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    try:
        from bson.objectid import ObjectId
        idx = int(message.text.strip()) - 1
        data = await state.get_data()
        doc_ids = data.get("store_docs", [])
        if idx < 0 or idx >= len(doc_ids): raise ValueError
    except (ValueError, IndexError):
        return await message.answer("⚠️ Enter a valid item number.", reply_markup=get_cancel_keyboard())
    doc = col_store_items.find_one({"_id": ObjectId(doc_ids[idx])})
    if not doc:
        return await message.answer("❌ Item not found.", reply_markup=get_cancel_keyboard())
    await state.update_data(edit_oid=doc_ids[idx], edit_item_name=doc.get("name","?"), edit_active=doc.get("active", True))
    status = "✅ Active" if doc.get("active") else "⛔ Inactive"
    await message.answer(
        f"<b>✏️ {doc.get('name','?')}</b>\n"
        f"────────────────────\n"
        f"💳 Cost: {doc.get('cost',0)} Credits\n"
        f"🔘 Button: <code>{doc.get('btn_name','')}</code>\n"
        f"📝 Desc: {doc.get('description','') or '—'}\n"
        f"📦 Status: {status}\n"
        f"{_store_limits_text(doc)}\n\n"
        f"Which field do you want to edit?\n"
        f"<i>1=Name  2=Button Label  3=Desc  4=Cost  5=Reward Text  6=Toggle Active  7=Stock Limit  8=End Date</i>",
        reply_markup=_store_field_keyboard(), parse_mode="HTML"
    )
    await state.set_state(StoreStates.edit_field)


@router.message(StoreStates.edit_field, ~F.text.startswith("/"))
async def edit_store_field(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    # Map button text → field key
    btn_map = {
        "1. Name": "1", "2. Button Label": "2", "3. Description": "3",
        "4. Cost": "4", "5. Reward Text": "5", "6. Toggle Active": "6",
        "7. Stock Limit": "7", "8. End Date": "8",
    }
    choice = btn_map.get(message.text.strip(), message.text.strip())
    if choice not in _STORE_EDIT_FIELDS:
        return await message.answer("⚠️ Tap one of the field buttons.", reply_markup=_store_field_keyboard())
    field_key, field_label = _STORE_EDIT_FIELDS[choice]
    await state.update_data(edit_field_key=field_key, edit_field_label=field_label)

    # Toggle is instant — no text input needed
    if field_key == "active":
        from bson.objectid import ObjectId
        data = await state.get_data()
        new_val = not data.get("edit_active", True)
        col_store_items.update_one({"_id": ObjectId(data["edit_oid"])}, {"$set": {"active": new_val}})
        await state.clear()
        status = "✅ Active" if new_val else "⛔ Inactive"
        return await message.answer(
            f"✅ <b>{data['edit_item_name']}</b> is now <b>{status}</b>.",
            reply_markup=get_store_menu(), parse_mode="HTML"
        )

    await state.set_state(StoreStates.edit_value)
    await message.answer(
        f"✏️ Enter the new <b>{field_label}</b>:"
        + ("\n<i>Enter a positive number.</i>" if field_key == "cost" else "")
        + ("\n<i>Total units that can be sold (copies already sold count). Send <code>0</code> for unlimited.</i>"
           if field_key == "max_stock" else "")
        + ("\n<i>When the item leaves the shop, e.g. <code>2026-12-31 23:59</code> or <code>31-12-2026</code> "
           "(date only = end of that day). Send <code>NONE</code> to remove the end date.</i>"
           if field_key == "expires_at" else ""),
        reply_markup=get_cancel_keyboard(), parse_mode="HTML"
    )


@router.message(StoreStates.edit_value, ~F.text.startswith("/"))
async def edit_store_value(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear(); return await message.answer("❌ Cancelled.", reply_markup=get_store_menu())
    from bson.objectid import ObjectId
    data = await state.get_data()
    field_key   = data.get("edit_field_key")
    field_label = data.get("edit_field_label", "Field")
    oid         = data.get("edit_oid")
    item_name   = data.get("edit_item_name", "Item")
    new_val     = message.text.strip()

    if field_key == "cost":
        try:
            new_val = int(new_val)
            if new_val < 1: raise ValueError
        except ValueError:
            return await message.answer("⚠️ Enter a positive number.", reply_markup=get_cancel_keyboard())
    elif field_key == "btn_name":
        new_val = new_val[:25]
    elif field_key == "max_stock":
        try:
            new_val = int(new_val)
            if new_val < 0: raise ValueError
        except ValueError:
            return await message.answer("⚠️ Enter 0 (unlimited) or a positive number.", reply_markup=get_cancel_keyboard())
    elif field_key == "expires_at":
        try:
            new_val = _parse_store_expiry(new_val, now_local())
        except ValueError as _ve:
            msg = ("⚠️ That date is already in the past." if str(_ve) == "past"
                   else "⚠️ Use <code>YYYY-MM-DD HH:MM</code>, <code>DD-MM-YYYY</code>, or <code>NONE</code>.")
            return await message.answer(msg, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
        if new_val is None:
            col_store_items.update_one({"_id": ObjectId(oid)}, {"$unset": {"expires_at": ""}})
        else:
            col_store_items.update_one({"_id": ObjectId(oid)}, {"$set": {"expires_at": new_val}})
        # An item the cleanup job retired for expiring comes back once its date is extended/removed
        col_store_items.update_one(
            {"_id": ObjectId(oid), "deactivated_reason": "EXPIRED"},
            {"$set": {"active": True}, "$unset": {"deactivated_reason": ""}},
        )
        await state.clear()
        ends = new_val.strftime("%d %b %Y %I:%M %p") if new_val else "no end date"
        return await message.answer(
            f"✅ <b>{_html.escape(str(item_name))}</b> — End Date set to <b>{ends}</b>.",
            reply_markup=get_store_menu(), parse_mode="HTML"
        )

    col_store_items.update_one({"_id": ObjectId(oid)}, {"$set": {field_key: new_val}})
    await state.clear()
    await message.answer(
        f"✅ <b>{item_name}</b> — <b>{field_label}</b> updated successfully.",
        reply_markup=get_store_menu(), parse_mode="HTML"
    )


@router.message(F.text == "🔍 SEARCH")
async def search_menu_handler(message: types.Message):
    if not await check_authorization(message, "Search Menu", "can_list"):
        return
    """Show search menu with PDF/IG CC/Reward options"""
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🔍 SEARCH PDF"), KeyboardButton(text="🔍 SEARCH IG CC")],
        [KeyboardButton(text="🔍 SEARCH REWARD")],
        [KeyboardButton(text="⬅️ BACK")]
    ], resize_keyboard=True)
    await message.answer("🔍 <b>SELECT SEARCH TYPE:</b>", reply_markup=kb, parse_mode="HTML")


@router.message(F.text == "🔍 SEARCH PDF")
async def search_pdf_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Search PDF", "can_list"):
        return
    """Show available PDFs with pagination"""
    await state.set_state(SearchStates.viewing_pdf_list)
    await send_search_pdf_list(message, page=0)


async def send_search_pdf_list(message: types.Message, page=0):
    """Display paginated PDF list for search (5 per page)"""
    limit = 5
    skip = page * limit
    
    total = col_pdfs.count_documents({})
    pdfs = list(col_pdfs.find().sort("index", 1).skip(skip).limit(limit))
    
    if not pdfs:
        await message.answer("⚠️ No PDFs found", reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
        return
    
    text = f"📚 <b>AVAILABLE PDFs</b> (Page {page+1})\nTotal: {total}\n━━━━━━━━━━━━━━━━━━━━\n"
    for pdf in pdfs:
        text += f"{pdf['index']}. {pdf['name']}\n"
        text += f"🔗 {pdf['link']}\n\n"
    
    text += "━━━━━━━━━━━━━━━━━━━━\n⌨️ <b>Enter PDF Index, Name, or MSA Code:</b>"
    
    # Pagination buttons
    buttons = []
    if page > 0:
        buttons.append(KeyboardButton(text=f"⬅️ PREV_SPDF {page}"))
    if (skip + limit) < total:
        buttons.append(KeyboardButton(text=f"➡️ NEXT_SPDF {page+2}"))
    
    keyboard = []
    if buttons:
        keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")])
    
    await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


@router.message(SearchStates.viewing_pdf_list, ~F.text.startswith("/"))
async def handle_search_pdf_list(message: types.Message, state: FSMContext):
    """Handle pagination and input in PDF search list"""
    if message.text == "⬅️ BACK":
        await state.clear()
        return await search_menu_handler(message)
    
    if message.text == "❌ CANCEL":
        await state.clear()
        return await search_menu_handler(message)
    
    # Handle pagination
    if message.text and (message.text.startswith("⬅️ PREV_SPDF") or message.text.startswith("➡️ NEXT_SPDF")):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_search_pdf_list(message, page=page)
            return
        except:
            await send_search_pdf_list(message, page=0)
            return
    
    # Process search input
    await state.set_state(SearchStates.waiting_for_pdf_input)
    await process_pdf_search(message, state)


@router.message(SearchStates.waiting_for_pdf_input, ~F.text.startswith("/"))
async def process_pdf_search(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await search_menu_handler(message)
    
    query = message.text.strip()
    pdf = None
    
    # Try by index
    if query.isdigit():
        pdf = col_pdfs.find_one({"index": int(query)})
    # Try by MSA code
    elif re.fullmatch(r"^MSA\d{4}$", query.upper()):
        pdf = col_pdfs.find_one({"msa_code": query.upper()})
    # Try by name
    else:
        pdf = col_pdfs.find_one({"name": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
    
    if not pdf:
        await message.answer("❌ PDF Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return
    
    # Format creation time
    creation_time = pdf.get('created_at', now_local())
    time_12h = safe_format_date(creation_time, "%I:%M %p", "Unknown")
    date_str = safe_format_date(creation_time, "%A, %B %d, %Y", "Unknown")
    
    # Build detailed info
    text = "📄 <b>PDF DETAILS</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    text += f"🆔 Index: {pdf['index']}\n"
    text += f"📛 Name: {pdf['name']}\n"
    text += f"🔗 Link: {pdf['link']}\n"
    text += f"💸 Affiliate: {pdf.get('affiliate_link', 'Not Set')}\n"
    text += f"▶️ YT Title: {pdf.get('yt_title', 'Not Set')}\n"
    text += f"🔗 YT Link: {pdf.get('yt_link', 'Not Set')}\n"
    text += f"🔑 MSA Code: {pdf.get('msa_code', 'Not Set')}\n"
    text += f"📅 Created: {date_str}\n"
    text += f"🕐 Time: {time_12h}"
    
    # Keep state active for continuous search
    await state.set_state(SearchStates.waiting_for_pdf_input)
    
    # Add input prompt
    text += "\n\n━━━━━━━━━━━━━━━━━━━━\n⌨️ <b>Enter another PDF Index, Name, or MSA Code:</b>"
    
    # Auto-split if message exceeds Telegram's 4096 character limit
    if len(text) > 4000:
        parts = [text[i:i+4000] for i in range(0, len(text), 4000)]
        for idx, part in enumerate(parts):
            if idx == len(parts) - 1:  # Last part gets the keyboard
                await message.answer(part, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            else:
                await message.answer(part, parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(F.text == "🔍 SEARCH IG CC")
async def search_ig_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Search IG", "can_list"):
        return
    """Show available IG content with pagination"""
    await state.set_state(SearchStates.viewing_ig_list)
    await send_search_ig_list(message, page=0)


async def send_search_ig_list(message: types.Message, page=0):
    """Display paginated IG content list for search (10 per page)"""
    limit = 10
    skip = page * limit
    
    total = col_ig_content.count_documents({})
    contents = list(col_ig_content.find().sort("cc_number", 1).skip(skip).limit(limit))
    
    if not contents:
        await message.answer("⚠️ No IG Content found", reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ BACK")]], resize_keyboard=True))
        return
    
    text = f"📸 <b>AVAILABLE IG CONTENT</b> (Page {page+1})\nTotal: {total}\n━━━━━━━━━━━━━━━━━━━━\n"
    for idx, content in enumerate(contents, start=1):
        display_idx = skip + idx
        text += f"{display_idx}. {content['cc_code']}\n"
    
    text += "━━━━━━━━━━━━━━━━━━━━\n⌨️ <b>Enter Index or CC Code:</b>"
    
    # Pagination buttons
    buttons = []
    if page > 0:
        buttons.append(KeyboardButton(text=f"⬅️ PREV_SIG {page}"))
    if (skip + limit) < total:
        buttons.append(KeyboardButton(text=f"➡️ NEXT_SIG {page+2}"))
    
    keyboard = []
    if buttons:
        keyboard.append(buttons)
    keyboard.append([KeyboardButton(text="⬅️ BACK"), KeyboardButton(text="❌ CANCEL")])
    
    await message.answer(text, reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True), parse_mode="HTML")


@router.message(SearchStates.viewing_ig_list, ~F.text.startswith("/"))
async def handle_search_ig_list(message: types.Message, state: FSMContext):
    """Handle pagination and input in IG search list"""
    if message.text == "⬅️ BACK":
        await state.clear()
        return await search_menu_handler(message)
    
    if message.text == "❌ CANCEL":
        await state.clear()
        return await search_menu_handler(message)
    
    # Handle pagination
    if message.text and (message.text.startswith("⬅️ PREV_SIG") or message.text.startswith("➡️ NEXT_SIG")):
        try:
            page = int(message.text.split()[-1]) - 1
            await send_search_ig_list(message, page=page)
            return
        except:
            await send_search_ig_list(message, page=0)
            return
    
    # Process search input
    await state.set_state(SearchStates.waiting_for_ig_input)
    await process_ig_search(message, state)


@router.message(SearchStates.waiting_for_ig_input, ~F.text.startswith("/"))
async def process_ig_search(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await search_menu_handler(message)
    
    query = message.text.strip()
    content = None
    
    # Try by index
    if query.isdigit():
        idx = int(query) - 1
        all_contents = list(col_ig_content.find().sort("cc_number", 1))
        if 0 <= idx < len(all_contents):
            content = all_contents[idx]
    # Try by CC code
    elif query.upper().startswith("CC"):
        content = col_ig_content.find_one({"cc_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
    
    if not content:
        await message.answer("❌ IG Content Not Found. Try again or Cancel.", reply_markup=get_cancel_keyboard())
        return
    
    # Format creation time
    creation_time = content.get('created_at', now_local())
    time_12h = safe_format_date(creation_time, "%I:%M %p", "Unknown")
    date_str = safe_format_date(creation_time, "%A, %B %d, %Y", "Unknown")
    
    # Build detailed info
    text = "📸 <b>IG CONTENT DETAILS</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    text += f"🆔 Code: {content['cc_code']}\n"
    text += f"📝 Content:\n{content['name']}\n\n"
    
    # Add affiliate link if exists
    if content.get('affiliate_link'):
        text += f"🔗 Affiliate: {content['affiliate_link']}\n"
    
    text += f"📅 Created: {date_str}\n"
    text += f"🕐 Time: {time_12h}"
    
    # Keep state active for continuous search
    await state.set_state(SearchStates.waiting_for_ig_input)
    
    # Add input prompt
    text += "\n\n━━━━━━━━━━━━━━━━━━━━\n⌨️ <b>Enter another Index or CC Code to Search:</b>"
    
    # Auto-split if message exceeds Telegram's 4096 character limit
    if len(text) > 4000:
        parts = [text[i:i+4000] for i in range(0, len(text), 4000)]
        for idx, part in enumerate(parts):
            if idx == len(parts) - 1:  # Last part gets the keyboard
                await message.answer(part, reply_markup=get_cancel_keyboard(), parse_mode="HTML")
            else:
                await message.answer(part, parse_mode="HTML")
    else:
        await message.answer(text, reply_markup=get_cancel_keyboard(), parse_mode="HTML")


@router.message(F.text == "🔍 SEARCH REWARD")
async def search_reward_start(message: types.Message, state: FSMContext):
    if not await check_authorization(message, "Search Reward", "can_list"):
        return
    total = col_rewards.count_documents({})
    if total == 0:
        await message.answer("⚠️ No rewards in pool yet.", reply_markup=get_cancel_keyboard())
        return
    all_rewards = list(col_rewards.find().sort("rw_number", 1))
    lines = [f"{i}. <b>{r['rw_code']}</b>" for i, r in enumerate(all_rewards, start=1)]
    index_text = "\n".join(lines)
    await state.set_state(SearchStates.waiting_for_reward_input)
    await message.answer(
        f"🎁 <b>SEARCH REWARD</b>\n━━━━━━━━━━━━━━━━━━━━\n{index_text}\n━━━━━━━━━━━━━━━━━━━━\n"
        f"⌨️ <b>Enter an index number (e.g. <code>2</code>) or RW code (e.g. <code>RW2</code>):</b>",
        reply_markup=get_cancel_keyboard(),
        parse_mode="HTML"
    )


@router.message(SearchStates.waiting_for_reward_input, ~F.text.startswith("/"))
async def process_reward_search(message: types.Message, state: FSMContext):
    if message.text == "❌ CANCEL":
        await state.clear()
        return await search_menu_handler(message)

    query = message.text.strip()
    all_rewards = list(col_rewards.find().sort("rw_number", 1))
    reward = None
    display_idx = None

    if query.isdigit():
        idx = int(query) - 1
        if 0 <= idx < len(all_rewards):
            reward = all_rewards[idx]
            display_idx = int(query)
    elif query.upper().startswith("RW"):
        reward = col_rewards.find_one({"rw_code": {"$regex": f"^{re.escape(query)}$", "$options": "i"}})
        if reward:
            for i, r in enumerate(all_rewards, start=1):
                if r["_id"] == reward["_id"]:
                    display_idx = i
                    break

    if not reward:
        await message.answer("❌ Reward not found. Enter a valid index or RW code, or ❌ CANCEL.", reply_markup=get_cancel_keyboard())
        return

    content = str(reward.get("content", ""))
    created_at = reward.get("created_at")
    created_str = safe_format_date(created_at, "%b %d, %Y  %I:%M %p", "N/A")

    header = (
        f"🎁 <b>REWARD DETAIL</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>#{display_idx}  {reward['rw_code']}</b>\n"
        f"📅 Added: {created_str}\n━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 <b>Content:</b>\n"
    )
    await state.set_state(SearchStates.waiting_for_reward_input)
    if len(header + content) <= 4096:
        await message.answer(header + content, parse_mode="HTML", reply_markup=get_cancel_keyboard())
    else:
        await message.answer(header, parse_mode="HTML")
        chunks = [content[i:i + 4096] for i in range(0, len(content), 4096)]
        for ci, chunk in enumerate(chunks):
            await message.answer(chunk, reply_markup=get_cancel_keyboard() if ci == len(chunks) - 1 else None)

