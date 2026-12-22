"""Bot 1 module: `bot1.handlers.store`."""
from aiogram import F
import html
import inspect
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.enums import ParseMode
from aiogram.types import ReplyKeyboardMarkup
from aiogram import Router
import asyncio
from aiogram import types

from bot1.config import EFFECT_CONFETTI, logger, now_local, safe_answer_with_effect, safe_format_date
from bot1.database import col_msa_credits, col_store_items, col_suspended_features
from bot1.handlers.dashboard import dashboard
from bot1.handlers.menu import guide, main_tutorial_handler, rules_regulations
from bot1.handlers.referrals import referral_handler
from bot1.handlers.reviews import rate_agent_handler
from bot1.handlers.search import search
from bot1.handlers.support import back_to_menu_handler, support_menu
from bot1.schedulers.engagement import check_and_fire_behavior_wins
from bot1.services.anti_spam import anti_spam
from bot1.services.credits import _CREDITS_LEDGER_MAX, _check_leaderboard_shifts, _get_msa_credits, get_economy_settings
from bot1.services.verification import _require_vault, check_maintenance_mode
from bot1.states import RewardStoreStates

router = Router(name="store")


def _live_item_filter() -> dict:
    """Items visible in the shop: active and not past their end date (set in Bot 3)."""
    return {
        "active": True,
        "$or": [{"expires_at": {"$exists": False}}, {"expires_at": None}, {"expires_at": {"$gt": now_local()}}],
    }


def _shop_items() -> list:
    return list(col_store_items.find(_live_item_filter()).sort("cost", 1))


def _stock_left(item: dict):
    """Remaining units, or None when the item has no stock limit."""
    max_stock = int(item.get("max_stock") or 0)
    if max_stock <= 0:
        return None
    return max(0, max_stock - int(item.get("purchase_count") or 0))


def _limits_line(item: dict) -> str:
    """Short 'N left · ends …' line for the shop (empty when the item has no limits)."""
    parts = []
    left = _stock_left(item)
    if left is not None and left > 0:
        parts.append(f"📦 Only <b>{left}</b> left")
    exp = item.get("expires_at")
    if hasattr(exp, "strftime"):
        parts.append(f"⏳ Ends {exp.strftime('%d %b, %I:%M %p')}")
    return "   " + " · ".join(parts) + "\n" if parts else ""

def _build_nav_keyboard() -> ReplyKeyboardMarkup:
    """Entry nav: two buttons — Store and My Vault."""
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🛍️ STORE"), KeyboardButton(text="🏛️ MY VAULT")],
        [KeyboardButton(text="🔙 BACK TO MENU")],
    ], resize_keyboard=True)


def _build_store_items_keyboard(items: list, purchased_ids: list = None) -> ReplyKeyboardMarkup:
    """Store screen: one button per active item + Back."""
    if purchased_ids is None:
        purchased_ids = []
    rows = []
    for i, item in enumerate(items, 1):
        btn_name = item.get("btn_name") or item.get("name", "Item")
        item_id  = str(item.get("item_id", str(item.get("_id"))))
        if item_id in purchased_ids:
            label = f"✅ {i}. {btn_name} (Owned)"[:40]
        else:
            label = f"{i}. {btn_name}"[:30]
        rows.append([KeyboardButton(text=label)])
    if not items:
        rows.append([KeyboardButton(text="🔔 NOTIFY ME")])
    rows.append([KeyboardButton(text="⬅️ BACK")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def _build_vault_items_keyboard(owned_items: list) -> ReplyKeyboardMarkup:
    """Vault screen: numbered owned items + Back. No refresh."""
    rows = []
    for i, item in enumerate(owned_items, 1):
        name  = item.get("name", "Item")
        label = f"{i}. {name}"[:30]
        rows.append([KeyboardButton(text=label)])
    rows.append([KeyboardButton(text="⬅️ BACK")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


async def _send_reward_entry(message: types.Message, state: FSMContext, uid: int, uname: str):
    """Send the main Reward Store info/rules screen with Store | My Vault nav."""
    balance  = _get_msa_credits(uid)
    settings = get_economy_settings()
    ref_pts  = settings["referral_pts"]
    lc_pts   = settings["link_credits"]

    safe_uname = html.escape(str(uname))
    text = (
        f"🛍️ <b>{safe_uname} — Reward Store</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💳 <b>Your Balance:</b> <code>{balance} MSA Credits</code>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📥 <b>HOW TO EARN CREDITS:</b>\n\n"
        f"🎬 <b>IG BOUNTIES — +{lc_pts} Credits Per Drop</b>\n"
        "Every Reel we broadcast contains a unique <b>Access Payload</b>. "
        f"You earn credits for every distinct payload you retrieve.\n\n"
        f"<b>The Extraction Protocol:</b>\n"
        f"   <b>1.</b> Engage the drop (Follow, Like, Share to Story)\n"
        f"   <b>2.</b> Drop the secret command word in the comments\n"
        f"   <b>3.</b> Receive your exclusive entry link via DM\n"
        f"   <b>4.</b> Activate the link to instantly deposit <b>+{lc_pts} credits</b>\n\n"
        f"<i>The system tracks every unique link you activate. 10 reels = 10 payouts.</i>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🤝 <b>REFERRAL BONUS — +{ref_pts} Credits Per Join</b>\n"
        f"Share your invite link. Every confirmed join = <b>+{ref_pts} credits</b> automatically.\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "👇 Choose where to go:"
    )
    await state.set_state(RewardStoreStates.browsing_store)
    await message.answer(text, reply_markup=_build_nav_keyboard(), parse_mode="HTML")


async def _send_store_hub(message: types.Message, state: FSMContext, uid: int, uname: str):
    """Send the STORE screen with all available items listed and reply buttons."""
    balance = _get_msa_credits(uid)
    try:
        items = _shop_items()
    except Exception:
        items = []

    credits_doc   = col_msa_credits.find_one({"user_id": uid}) or {}
    purchased_ids = credits_doc.get("purchased_items", [])

    if not items:
        text = (
            f"🛒 <b>VAULT SHOP</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💳 <b>Your Balance:</b> <code>{balance} MSA Credits</code>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🔜 <b>Coming Soon</b>\n\n"
            f"<i>No items in the store yet — keep earning credits while we prepare something exclusive for you.</i>\n\n"
            "Stay active, stack your balance. The store opens soon."
        )
    else:
        item_lines = []
        for i, item in enumerate(items, 1):
            name     = html.escape(str(item.get("name", "Item")))
            cost     = item.get("cost", 0)
            desc     = html.escape(str(item.get("description", "")))
            item_id  = str(item.get("item_id", str(item["_id"])))
            owned    = item_id in purchased_ids
            if owned:
                status = "✅ <b>Owned</b>"
            elif _stock_left(item) == 0:
                status = "🚫 <b>Sold out</b>"
            elif balance >= cost:
                status = "✅ <b>You can buy this!</b>"
            else:
                status = f"⚠️ Need <b>{cost - balance} more</b> credits"
            item_lines.append(
                f"<b>{i}. {name}</b>\n"
                f"   💰 Cost: <b>{cost} Credits</b>   {status}\n"
                + ("" if owned else _limits_line(item))
                + (f"   <i>{desc}</i>\n" if desc else "")
            )
        items_block = "\n".join(item_lines)
        text = (
            f"🛒 <b>VAULT SHOP</b> — {len(items)} item{'s' if len(items) != 1 else ''} available\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💳 <b>Your Balance:</b> <code>{balance} MSA Credits</code>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{items_block}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "👇 Tap an item button below to purchase:"
        )

    await state.set_state(RewardStoreStates.browsing_store)
    await state.update_data(store_mode="items")
    await message.answer(text, reply_markup=_build_store_items_keyboard(items, purchased_ids), parse_mode="HTML")


async def _send_vault_hub(message: types.Message, state: FSMContext, uid: int, uname: str):
    """Send My Vault screen with owned items listed + numbered tap buttons. No refresh."""
    credits_doc   = col_msa_credits.find_one({"user_id": uid}) or {}
    purchased_ids = credits_doc.get("purchased_items", [])
    ledger        = credits_doc.get("ledger", [])
    balance       = credits_doc.get("balance", 0)

    owned_items = []
    for pid in purchased_ids:
        item = col_store_items.find_one({"item_id": pid})
        if item:
            owned_items.append(item)

    safe_uname = html.escape(str(uname))
    if not owned_items:
        text = (
            f"🏛️ <b>{safe_uname} — Your Vault</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"<i>Your Vault is empty — you haven't purchased any rewards yet.</i>\n\n"
            f"💳 Balance: <code>{balance} MSA Credits</code>\n\n"
            "Head to the store and pick something worth owning."
        )
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="⬅️ BACK")],
        ], resize_keyboard=True)
        await state.set_state(RewardStoreStates.browsing_vault)
        await state.update_data(vault_items=[])
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return

    # Build owned items summary in message body
    item_lines = []
    for i, item in enumerate(owned_items, 1):
        itm_name = item.get("name", "Item")
        itm_cost = item.get("cost", 0)
        pid      = str(item.get("item_id", str(item["_id"])))
        buy_entry = next(
            (e for e in reversed(ledger) if f"Purchase: {itm_name}" in e.get("reason", "")), None
        )
        date_str = safe_format_date(buy_entry["at"], "%b %d, %Y", "N/A") if buy_entry and buy_entry.get("at") else "N/A"
        if buy_entry and isinstance(buy_entry.get("pts"), (int, float)):
            itm_cost = abs(int(buy_entry["pts"]))  # what the user actually paid
        item_lines.append(
            f"<b>{i}. {html.escape(str(itm_name))}</b>\n"
            f"   💰 Paid: <b>{itm_cost} Credits</b>   📅 {date_str}"
        )

    text = (
        f"🏛️ <b>{safe_uname} — Your Vault</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💳 Balance: <code>{balance} MSA Credits</code>\n"
        f"🏆 Owned: <b>{len(owned_items)} item{'s' if len(owned_items) != 1 else ''}</b>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        + "\n\n".join(item_lines)
        + "\n\n━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<i>Tap an item button below to view your reward:</i>"
    )
    await state.set_state(RewardStoreStates.browsing_vault)
    await state.update_data(vault_items=[str(it.get("item_id", str(it["_id"]))) for it in owned_items])
    await message.answer(text, reply_markup=_build_vault_items_keyboard(owned_items), parse_mode="HTML")


async def _route_main_menu_if_pressed(message: types.Message, state: FSMContext) -> bool:
    """If user pressed any main menu button while inside a store state, route cleanly without trapping.

    Handlers are called UNWRAPPED: their rate_limit/anti_spam wrappers would silently drop
    the call, because the store handler invoking us still holds this user's processing lock.
    """
    txt = (message.text or "").strip()
    if not txt:
        return False
    
    # 1. Dashboard
    if txt in {"📊 DASHBOARD", "DASHBOARD"}:
        await state.clear()
        try:
            await inspect.unwrap(dashboard)(message)
        except Exception as e:
            logger.error(f"[MENU ROUTE] dashboard error: {e}")
        return True

    # 2. Referral
    if txt in {"🤝 REFERRAL", "REFERRAL"}:
        await state.clear()
        try:
            await inspect.unwrap(referral_handler)(message)
        except Exception as e:
            logger.error(f"[MENU ROUTE] referral error: {e}")
        return True

    # 3. Search Code
    if txt in {"🔍 SEARCH CODE", "SEARCH CODE"}:
        await state.clear()
        try:
            await inspect.unwrap(search)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] search error: {e}")
        return True

    # 4. Agent Guide
    if txt in {"📖 AGENT GUIDE", "AGENT GUIDE"}:
        await state.clear()
        try:
            await inspect.unwrap(guide)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] guide error: {e}")
        return True

    # 5. Rate Agent
    if "RATE AGENT" in txt.upper():
        await state.clear()
        try:
            await inspect.unwrap(rate_agent_handler)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] rate_agent error: {e}")
        return True

    # 6. Watch Tutorial
    if txt in {"📺 WATCH TUTORIAL", "WATCH TUTORIAL", "📺 TUTORIAL"}:
        await state.clear()
        try:
            await inspect.unwrap(main_tutorial_handler)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] tutorial error: {e}")
        return True

    # 7. Rules
    if txt in {"📜 RULES", "RULES"}:
        await state.clear()
        try:
            await inspect.unwrap(rules_regulations)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] rules error: {e}")
        return True

    # 8. Support
    if txt in {"📞 SUPPORT", "SUPPORT"}:
        await state.clear()
        try:
            await inspect.unwrap(support_menu)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] support error: {e}")
        return True

    # 9. Back to Menu / Main Menu
    if txt in {"🔙 BACK TO MENU", "🏠 MAIN MENU", "MAIN MENU"}:
        await state.clear()
        try:
            await inspect.unwrap(back_to_menu_handler)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] back_to_menu error: {e}")
        return True

    # 10. Store reset / re-entry (ONLY full main-menu store buttons — NEVER sub-nav "🛍️ STORE"!)
    if txt in {"🛍️ REWARD STORE", "🛍 REWARD STORE", "🏪 REWARD STORE", "💎 MSA CREDITS", "REWARD STORE"}:
        await state.clear()
        try:
            await inspect.unwrap(handle_msa_credits)(message, state)
        except Exception as e:
            logger.error(f"[MENU ROUTE] store re-entry error: {e}")
        return True

    return False


@router.message(F.text.in_({
    "🛍️ REWARD STORE", "🛍 REWARD STORE",
    "🏪 REWARD STORE", "💎 MSA CREDITS", "REWARD STORE"
}))
async def handle_msa_credits(message: types.Message, state: FSMContext):
    """Main Reward Store entry. Spam-guarded. Instant opening with zero annoying delay."""
    uid = message.from_user.id
    logger.info(f"[REWARD STORE] Handler triggered for user {uid}")
    if not await _require_vault(message): return  # 🔒 Vault guard
    
    # Check suspended features
    suspend_doc = col_suspended_features.find_one({"user_id": uid})
    if suspend_doc and "REWARD_STORE" in suspend_doc.get("bot1_suspended_features", []):
        await message.answer(
            "⚠️ **FEATURE SUSPENDED**\n\nReward Store access has been suspended for your account.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Check maintenance mode
    if await check_maintenance_mode(message):
        return

    try:
        uname = message.from_user.first_name or "Agent"
        await _send_reward_entry(message, state, uid, uname)
    except Exception as _hub_err:
        logger.error(f"[REWARD STORE] Failed for {uid}: {_hub_err}")
        try:
            await message.answer(f"🛍️ REWARD STORE\n\nBalance: {_get_msa_credits(uid)} credits\n\nTry again in a moment.")
        except Exception:
            pass


@router.message(RewardStoreStates.browsing_store, F.text != "🔙 BACK TO MENU", ~F.text.startswith("/"))
@anti_spam("store_browse")
async def handle_store_browsing(message: types.Message, state: FSMContext):
    """Handle entry nav (STORE | MY VAULT) and store item taps."""
    # Check if user tapped a full menu button to prevent trapping inside store
    if await _route_main_menu_if_pressed(message, state):
        return

    uid   = message.from_user.id
    uname = message.from_user.first_name or "Agent"
    text  = (message.text or "").strip()

    # Entry nav: go to store items screen
    if text in {"🛍️ STORE", "🛍 STORE", "STORE"}:
        await _send_store_hub(message, state, uid, uname)
        return
    # Entry nav: go to vault
    if text == "🏛️ MY VAULT":
        await _send_vault_hub(message, state, uid, uname)
        return
    # Back from store items → return to entry nav
    if text == "⬅️ BACK":
        await _send_reward_entry(message, state, uid, uname)
        return
    # Coming soon notify
    if text == "🔔 NOTIFY ME":
        await message.answer("✅ We'll notify you when items drop!", reply_markup=_build_nav_keyboard())
        return

    # Match tapped button to a numbered store item
    items = _shop_items()
    matched_item = None

    for i, item in enumerate(items, 1):
        btn_name = item.get("btn_name") or item.get("name", "Item")
        item_id  = str(item.get("item_id", str(item.get("_id"))))
        expected_normal = f"{i}. {btn_name}"[:30]
        expected_owned  = f"✅ {i}. {btn_name} (Owned)"[:40]
        if text == expected_normal or text == expected_owned:
            matched_item = item
            break

    if not matched_item:
        # Unknown input — back to entry nav
        await _send_reward_entry(message, state, uid, uname)
        return

    # Show item detail + balance check
    cost      = matched_item.get("cost", 0)
    name      = matched_item.get("name", "Item")
    safe_name = html.escape(str(name))
    desc      = matched_item.get("description", "")
    safe_desc = html.escape(str(desc))
    item_id   = str(matched_item.get("item_id", str(matched_item["_id"])))
    balance   = _get_msa_credits(uid)

    # Already purchased check
    credits_doc   = col_msa_credits.find_one({"user_id": uid}) or {}
    already_owned = item_id in credits_doc.get("purchased_items", [])
    if already_owned:
        await message.answer(
        f"✅ <b>You already own this!</b>\n\n"
        f"🏆 <b>{safe_name}</b>\n\n"
        "Check your Vault to access the reward.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardMarkup(keyboard=[
                [KeyboardButton(text="🏛️ MY VAULT")],
                [KeyboardButton(text="⬅️ BACK")],
            ], resize_keyboard=True)
        )
        await state.set_state(RewardStoreStates.browsing_vault)
        return

    if _stock_left(matched_item) == 0:
        await message.answer(
            f"🚫 <b>{safe_name}</b> is sold out.\n\n<i>Keep stacking credits — new drops land in the shop regularly.</i>",
            parse_mode="HTML",
            reply_markup=_build_store_items_keyboard(items, credits_doc.get("purchased_items", [])),
        )
        return

    if balance >= cost:
        # Can afford — show confirm screen
        confirm_text = (
            f"🛒 <b>{safe_name}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            + (f"<i>{safe_desc}</i>\n\n" if safe_desc else "")
            + f"💰 <b>Cost:</b> {cost} MSA Credits\n"
            f"💳 <b>Your Balance:</b> {balance} Credits\n"
            f"📊 <b>After Purchase:</b> {balance - cost} Credits\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Tap <b>✅ CONFIRM PURCHASE</b> to unlock this reward instantly."
        )
        confirm_kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="✅ CONFIRM PURCHASE")],
            [KeyboardButton(text="❌ Cancel")],
        ], resize_keyboard=True)
        await state.update_data(pending_item_id=item_id, pending_item_name=name, pending_item_cost=cost)
        await state.set_state(RewardStoreStates.confirm_purchase)
        await message.answer(confirm_text, reply_markup=confirm_kb, parse_mode="HTML")
    else:
        # Can't afford
        short = cost - balance
        need_text = (
            f"🛒 <b>{safe_name}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            + (f"<i>{safe_desc}</i>\n\n" if safe_desc else "")
            + f"💰 <b>Cost:</b> {cost} MSA Credits\n"
            f"💳 <b>Your Balance:</b> {balance} Credits\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"⚠️ <b>You need {short} more credits</b> to unlock this.\n\n"
            "<i>Complete IG Bounties or refer friends to earn more.</i>"
        )
        purchased_ids = credits_doc.get("purchased_items", [])
        await message.answer(need_text, reply_markup=_build_store_items_keyboard(items, purchased_ids), parse_mode="HTML")


@router.message(RewardStoreStates.confirm_purchase, F.text != "🔙 BACK TO MENU", ~F.text.startswith("/"))
@anti_spam("store_purchase")
async def handle_store_confirm(message: types.Message, state: FSMContext):
    """Handle purchase confirmation or cancellation."""
    if await _route_main_menu_if_pressed(message, state):
        return

    uid  = message.from_user.id
    text = (message.text or "").strip()

    credits_doc = col_msa_credits.find_one({"user_id": uid}) or {}
    purchased_ids = credits_doc.get("purchased_items", [])

    if text == "❌ Cancel":
        items = _shop_items()
        await state.set_state(RewardStoreStates.browsing_store)
        await message.answer("❌ Purchase cancelled.", reply_markup=_build_store_items_keyboard(items, purchased_ids))
        return

    if text != "✅ CONFIRM PURCHASE":
        await message.answer("Tap ✅ CONFIRM PURCHASE to proceed or ❌ Cancel to go back.")
        return

    data          = await state.get_data()
    item_id       = data.get("pending_item_id")
    item_name     = data.get("pending_item_name", "Item")
    cost          = data.get("pending_item_cost", 0)

    item    = col_store_items.find_one({"item_id": item_id, **_live_item_filter()})
    if not item:
        await message.answer("❌ This item is no longer available.")
        items = _shop_items()
        await state.set_state(RewardStoreStates.browsing_store)
        await message.answer("Returning to store...", reply_markup=_build_store_items_keyboard(items, purchased_ids))
        return

    # Always charge the LIVE price/name — the FSM copy may be stale if an admin
    # edited the item between the detail view and this confirmation.
    cost      = int(item.get("cost", cost) or 0)
    item_name = item.get("name", item_name)
    if cost < 0:
        await message.answer("❌ This item is not purchasable right now.")
        return

    balance = _get_msa_credits(uid)

    # Debt gate: block purchase if balance is negative (outstanding clawback debt)
    if balance < 0:
        await state.clear()
        items = _shop_items()
        await state.set_state(RewardStoreStates.browsing_store)
        return await message.answer(
            f"\u26a0\ufe0f *Credit Debt Detected*\n\n"
            f"Your balance is `{balance} MSA Credits` \u2014 in debt from a referral clawback.\n"
            f"You cannot make purchases until your balance returns to 0 or above.\n\n"
            "_Earn credits by inviting genuine Vault members or claiming IG Bounties._",
            parse_mode=ParseMode.MARKDOWN, reply_markup=_build_store_items_keyboard(items, purchased_ids)
        )
    if balance < cost:
        items = _shop_items()
        await state.set_state(RewardStoreStates.browsing_store)
        await message.answer(
        f"❌ Not enough credits. You need {cost - balance} more.",
        reply_markup=_build_store_items_keyboard(items, purchased_ids)
        )
        return

    # Reserve one unit first when the item has a stock limit — the conditional $inc means
    # two buyers can never both get the last copy. Released again if the charge fails.
    _limited = int(item.get("max_stock") or 0) > 0
    if _limited:
        _reserved = col_store_items.update_one(
            {"item_id": item_id, "$expr": {"$lt": [{"$ifNull": ["$purchase_count", 0]}, "$max_stock"]}},
            {"$inc": {"purchase_count": 1}},
        )
        if _reserved.modified_count == 0:
            items = _shop_items()
            await state.set_state(RewardStoreStates.browsing_store)
            await message.answer("🚫 Sorry — this item just sold out.", reply_markup=_build_store_items_keyboard(items, purchased_ids))
            return

    # Atomic Purchase Deduction & Duplication Check
    _purchase_ts = now_local()
    purchase_result = col_msa_credits.update_one(
        {
            "user_id": uid,
            "balance": {"$gte": cost},
            "purchased_items": {"$ne": item_id}
        },
        {
            "$inc":      {"balance": -cost, "total_spent": cost},
            "$set":      {"last_purchase_at": _purchase_ts},
            "$addToSet": {"purchased_items": item_id},
            "$push":     {"ledger": {"$each": [{"pts": -cost, "reason": f"Purchase: {item_name}", "at": _purchase_ts}], "$slice": -_CREDITS_LEDGER_MAX}}
        }
    )
    if purchase_result.modified_count == 0:
        if _limited:
            col_store_items.update_one({"item_id": item_id}, {"$inc": {"purchase_count": -1}})
        await message.answer("❌ *Transaction failed.*\nEither you lack the required credits, or you already own this item.", parse_mode=ParseMode.MARKDOWN)
        items = _shop_items()
        await state.set_state(RewardStoreStates.browsing_store)
        await message.answer("Returning to store...", reply_markup=_build_store_items_keyboard(items, purchased_ids))
        return

    if not _limited:
        # Sales counter for unlimited items (limited ones were counted when reserved)
        col_store_items.update_one({"item_id": item_id}, {"$inc": {"purchase_count": 1}})

    reward      = item.get("reward_text", "")
    new_balance = max(0, balance - cost)

    # Trigger live leaderboard check since this user just spent credits

    asyncio.create_task(_check_leaderboard_shifts(), name=f"lb_shift_shop_{uid}")

    # Deliver reward with instant native Telegram Confetti effect
    await safe_answer_with_effect(
        message,
        f"🎁 <b>Purchase Confirmed: {html.escape(str(item_name))}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💳 <b>Remaining Balance:</b> <code>{new_balance} MSA Credits</code>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 <b>Your Reward:</b>\n"
        f"{html.escape(reward) if reward else '<i>Your reward will be delivered by the team shortly.</i>'}",
        effect_id=EFFECT_CONFETTI,
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="🏛️ MY VAULT")],
            [KeyboardButton(text="⬅️ BACK")],
        ], resize_keyboard=True)
    )
    await state.set_state(RewardStoreStates.browsing_vault)
    logger.info(f"[SHOP] User {uid} purchased '{item_name}' for {cost} credits")
    # S3: Behavior win — fire first-purchase recognition (non-blocking)
    check_and_fire_behavior_wins(uid, "store_purchase")


@router.message(RewardStoreStates.browsing_vault, F.text != "🔙 BACK TO MENU", ~F.text.startswith("/"))
async def handle_vault_browsing(message: types.Message, state: FSMContext):
    """Handle taps in the vault: numbered item reveals reward, or BACK."""
    if await _route_main_menu_if_pressed(message, state):
        return

    uid   = message.from_user.id
    uname = message.from_user.first_name or "Agent"
    text  = (message.text or "").strip()

    if text == "🏛️ MY VAULT":
        await _send_vault_hub(message, state, uid, uname)
        return

    if text == "⬅️ BACK":
        await _send_reward_entry(message, state, uid, uname)
        return

    # Match a numbered vault item
    credits_doc   = col_msa_credits.find_one({"user_id": uid}) or {}
    purchased_ids = credits_doc.get("purchased_items", [])
    ledger        = credits_doc.get("ledger", [])
    balance       = credits_doc.get("balance", 0)

    owned_items = []
    for pid in purchased_ids:
        item = col_store_items.find_one({"item_id": pid})
        if item:
            owned_items.append(item)

    matched_item = None
    for i, item in enumerate(owned_items, 1):
        name     = item.get("name", "Item")
        expected = f"{i}. {name}"[:30]
        if text == expected:
            matched_item = item
            break

    if not matched_item:
        await message.answer(
            "👇 Tap one of your owned items below to reveal its reward.",
            reply_markup=_build_vault_items_keyboard(owned_items)
        )
        return

    # Show reward for tapped item
    itm_name  = matched_item.get("name", "Item")
    itm_cost  = matched_item.get("cost", 0)
    reward    = matched_item.get("reward_text", "")
    buy_entry = next(
        (e for e in reversed(ledger) if f"Purchase: {itm_name}" in e.get("reason", "")), None
    )
    date_str = safe_format_date(buy_entry["at"], "%b %d, %Y  %I:%M %p", "N/A") if buy_entry and buy_entry.get("at") else "N/A"
    if buy_entry and isinstance(buy_entry.get("pts"), (int, float)):
        itm_cost = abs(int(buy_entry["pts"]))  # what the user actually paid

    await message.answer(
        f"🏆 <b>{html.escape(str(itm_name))}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💰 <b>Paid:</b> {itm_cost} Credits\n"
        f"📅 <b>Purchased:</b> {date_str}\n"
        f"💳 <b>Current Balance:</b> <code>{balance} Credits</code>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🎁 <b>Your Reward:</b>\n"
        f"{html.escape(reward) if reward else '<i>Contact the team to claim your reward.</i>'}",
        parse_mode="HTML",
        reply_markup=_build_vault_items_keyboard(owned_items)
    )


@router.callback_query(F.data == "store_refresh")
async def handle_store_refresh(callback: types.CallbackQuery, state: FSMContext):
    """Inline refresh — re-fetches balance and item count."""
    uid   = callback.from_user.id
    _ = callback.from_user.first_name or "Agent"
    balance = _get_msa_credits(uid)
    items   = _shop_items()
    await callback.answer(f"✅ Balance: {balance} credits | {len(items)} items", show_alert=False)
    # Rebuild reply keyboard
    try:
        await callback.message.edit_reply_markup(
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Refresh", callback_data="store_refresh")]
            ])
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("shop_page_"))
async def handle_shop_pagination(callback: types.CallbackQuery, state: FSMContext):
    """Legacy inline pagination — redirects to fresh store hub."""
    uid   = callback.from_user.id
    uname = callback.from_user.first_name or "Agent"
    await callback.answer("Loading store...", show_alert=False)
    await _send_store_hub(callback.message, state, uid, uname)


@router.callback_query(F.data == "my_vault")
async def handle_my_vault_callback(callback: types.CallbackQuery, state: FSMContext):
    """Legacy inline vault button — redirects to reply keyboard vault."""
    uid   = callback.from_user.id
    uname = callback.from_user.first_name or "Agent"
    await callback.answer("Opening vault...", show_alert=False)
    await _send_vault_hub(callback.message, state, uid, uname)


@router.callback_query(F.data == "credits_refresh")
async def handle_credits_refresh_legacy(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer(f"✅ Balance: {_get_msa_credits(callback.from_user.id)} credits", show_alert=False)


@router.callback_query(F.data.startswith("shop_buy:"))
async def handle_shop_purchase_legacy(callback: types.CallbackQuery, state: FSMContext):
    """Legacy inline buy button — redirects user to reply keyboard flow."""
    await callback.answer("👇 Use the keyboard buttons below to purchase.", show_alert=True)
