"""Bot 1 module: `bot1.services.tracking`."""
from pymongo.errors import DuplicateKeyError
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.enums import ParseMode
import asyncio

from bot1.config import _escape_md, logger, now_local
from bot1.database import col_store_items, col_user_verification, db
from bot1.services.credits import _award_msa_credits, _check_leaderboard_shifts, get_economy_settings
from bot1.services.msa_id import allocate_msa_id, get_user_msa_id

def _is_new_unique_click(user_id: int, item_id, click_type: str) -> bool:
    """
    Per-user click deduplication — race-condition-proof.
    Uses upsert + unique index instead of find_one+insert_one so concurrent
    clicks can never produce a duplicate row, even under high load.
    Returns True on the FIRST click, False on every subsequent click.
    """
    try:
        col_dedup = db["bot3_user_activity"]
        key = {"user_id": user_id, "item_id": str(item_id), "click_type": click_type}
        result = col_dedup.update_one(
            key,
            {"$setOnInsert": {**key, "first_click_at": now_local()}},
            upsert=True
        )
        # upserted_id is set ONLY when a new doc was inserted (first click)
        return result.upserted_id is not None
    except Exception as e:
        # DuplicateKeyError = race lost = already exists = not a new click
        if isinstance(e, DuplicateKeyError):
            return False
        logger.warning(f"Dedup check failed ({click_type}): {e}; allowing increment")
        return True  # On any other error, fail-open (never block a user)


async def _award_link_credits_if_new(
    user_id: int,
    item_id,
    click_type: str,
    source_label: str,
    content_name: str,
    message,
) -> tuple:
    """
    Dedup-gated credit award for any link type (IG, YT, IGCC, YTCODE/MSA code).
    Uses bot3_user_activity unique index as the single source of truth.

    CREDIT DEDUP RULES (1 credit per PDF per user — cross-link enforcement):
      • PDF links (IG, YT, MSA code, YTCODE) all use click_type="pdf_credit"
        so a user who claims via IG link CANNOT claim again via YT link or MSA
        code for the same PDF. All 4 paths share one slot: (user_id, pdf_id, pdf_credit).
      • IGCC content uses click_type="ig_cc_credit" — independent from PDF credits.
      • Analytics click_types (ig_start, yt_start, ig_cc) are SEPARATE namespaces
        and never block credit awards.

    Rules:
      • UNKNOWN source → NEVER award credits
      • First credit claim on this (user, item_id, click_type) → award + notify
      • Repeat on same content → psychological 'already claimed' message + options

    Returns: (awarded: bool, new_balance: int)
    """
    if source_label.upper() == "UNKNOWN":
        return False, 0
        


    # Dedup check — atomic, race-proof, SEPARATE namespace from analytics
    is_first = _is_new_unique_click(user_id, item_id, click_type)
    if not is_first:
        logger.info(f"[CREDITS] Duplicate {click_type} by user {user_id} — no credits, sending guide")
        # ── Psychological 'already claimed' message ──
        try:
            await message.answer(
                "\u2705 *Credits already claimed for this link!*\n\n"
                "You've already earned credits for this exact content.\n"
                "The system tracks every link — duplicates don't count.\n\n"
                "\U0001f4a1 *But here's what does:*\n"
                "\U0001f4f8 *New* IG post link \u2192 instant credits\n"
                "\u25b6\ufe0f *New* YT video link \u2192 instant credits\n"
                "\U0001f511 *New* MSA code \u2192 instant credits\n"
                "\U0001f91d Refer someone who stays 48h \u2192 big credits\n\n"
                "_Every new piece of content = new credits. Go claim the next one._",
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception:
            pass
        return False, 0

    try:
        settings  = get_economy_settings()
        pts       = settings["link_credits"]
        new_bal   = _award_msa_credits(user_id, pts, f"{source_label.upper()} link — {content_name}")
        asyncio.create_task(_check_leaderboard_shifts(), name=f"link_lb_{user_id}")

        # Next attainable store item
        try:
            next_item = col_store_items.find_one(
                {"active": True, "cost": {"$gt": new_bal}},
                sort=[("cost", 1)]
            )
        except Exception:
            next_item = None

        source_emoji = {
            "IG": "\U0001f4f8", "YT": "\u25b6\ufe0f", "IGCC": "\U0001f4f8",
            "YTCODE": "\U0001f3a5", "MSA": "\U0001f511",
        }.get(source_label.upper(), "\U0001f517")

        # ── Compact credit message: never exceeds Telegram char limits ──
        # The "earn more" guide is in an inline button to keep the main
        # message clean, professional, and safe from TelegramBadRequest.
        if next_item:
            gap  = next_item["cost"] - new_bal
            reward_name = _escape_md(next_item.get('name', 'a Vault reward'))[:40]
            text = (
                f"{source_emoji} *+{pts} MSA Credits*\n"
                f"\U0001f4b3 Balance: `{new_bal} credits`\n\n"
                f"\U0001f525 Only *{gap} more* to unlock\n"
                f"\u27a1\ufe0f *{reward_name}* in the Reward Store."
            )
        else:
            text = (
                f"{source_emoji} *+{pts} MSA Credits*\n"
                f"\U0001f4b3 Balance: `{new_bal} credits`\n\n"
                f"\U0001f381 Head to *\U0001f6cd\ufe0f REWARD STORE* to spend them."
            )

        # Inline button: "How to earn more" guide — keeps message short
        earn_kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="\U0001f4a1 How to earn more credits",
                callback_data="earn_guide_info"
            )
        ]])

        try:
            await message.answer(text, reply_markup=earn_kb, parse_mode=ParseMode.MARKDOWN)
        except Exception:
            try:
                await message.answer(
                    f"\U0001f6cd\ufe0f *+{pts} MSA Credits added!* Balance: `{new_bal}` credits",
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception:
                pass

        logger.info(f"[CREDITS] +{pts} awarded to {user_id} for {source_label.upper()} '{content_name}'")
        return True, new_bal
    except Exception as _err:
        logger.warning(f"[CREDITS] _award_link_credits_if_new failed for {user_id}: {_err}")
        return False, 0


def _store_initial_source(user_id: int, source: str, first_name: str = "") -> None:
    """
    Lightweight first-touch source recorder — writes ONLY to col_user_verification.
    Does NOT write to bot2_user_tracking (that happens only at vault join).

    Priority: Specific sources (IG, YT, YTCODE, IGCC) beat UNKNOWN.
    Once a specific source is stored it is never overwritten.
    Also stores first_name on new user creation and starts the 48h onboarding drip.
    """
    from bot1.services.content_delivery import start_user_onboarding
    _SPECIFIC = {"IG", "YT", "YTCODE", "IGCC"}
    try:
        existing = col_user_verification.find_one({"user_id": user_id}, {"initial_source": 1, "first_name": 1})
        if existing is None:
            # Brand-new user — vault join is mandatory for all content
            _set_fields = {"initial_source": source}
            if first_name:
                _set_fields["first_name"] = first_name
            col_user_verification.update_one(
                {"user_id": user_id},
                {"$set": _set_fields},
                upsert=True
            )
            # Start 48h onboarding sequence for brand-new users
            start_user_onboarding(user_id, first_name or "there")
        else:
            # Existing user — update first_name if not already stored
            if first_name and not existing.get("first_name"):
                col_user_verification.update_one(
                    {"user_id": user_id},
                    {"$set": {"first_name": first_name}}
                )
            current = existing.get("initial_source", "UNKNOWN")
            if current not in _SPECIFIC and source in _SPECIFIC:
                col_user_verification.update_one(
                    {"user_id": user_id},
                    {"$set": {"initial_source": source}}
                )
    except Exception as e:
        logger.warning(f"_store_initial_source failed ({source}): {e}")


def _store_entry_item(user_id: int, source: str, item_code: str) -> None:
    """
    First-touch record of WHICH content brought the user in (e.g. PDF index "7" via IG,
    or IGCC code "CC4"). Written once, never overwritten. Used after they join the vault
    to pick bonus content they missed, and to vary referral rewards.
    """
    if not item_code:
        return
    try:
        col_user_verification.update_one(
            {"user_id": user_id, "entry_item_code": {"$exists": False}},
            {"$set": {"entry_item_code": str(item_code), "entry_item_source": source,
                      "entry_item_at": now_local()}},
        )
    except Exception as e:
        logger.warning(f"_store_entry_item failed ({source}): {e}")


def track_user_source(user_id: int, source: str, username: str, first_name: str, msa_id: str, language_code: str = "unknown"):
    """
    Record traffic source with FIRST-TOUCH PRIORITY lock.

    Source Priority Tiers (HIGH → LOW):
      Tier 1 (Specific / Permanent): IG | YT | YTCODE | IGCC
      Tier 2 (Placeholder):          UNKNOWN

    Rules:
    - Brand new user → insert full record with whichever source comes first.
    - User has UNKNOWN source → upgrade to any specific source freely.
    - User has a specific source → NEVER overwrite, regardless of what comes next.
    - Always update `last_start` and `msa_id` on every call.
    """
    _SPECIFIC_SOURCES = {"IG", "YT", "YTCODE", "IGCC"}
    new_source_is_specific = source in _SPECIFIC_SOURCES

    try:
        col = db["bot2_user_tracking"]
        existing = col.find_one({"user_id": user_id}, {"source": 1, "first_start": 1})

        if existing is None:
            # ── Brand new user: insert with whatever source arrives first ──
            col.insert_one({
                "user_id": user_id,
                "source": source,
                "first_start": now_local(),
                "username": username,
                "first_name": first_name,
                "msa_id": msa_id,
                "language_code": language_code,
                "last_start": now_local(),
            })
        else:
            current_source = existing.get("source", "UNKNOWN")
            current_is_specific = current_source in _SPECIFIC_SOURCES

            if current_is_specific:
                # ── Specific source already locked — only refresh last_start ──
                col.update_one(
                    {"user_id": user_id},
                    {"$set": {"last_start": now_local(), "username": username, "first_name": first_name, "language_code": language_code}}
                )
            elif new_source_is_specific:
                # ── Upgrade UNKNOWN → specific source, lock it permanently ──
                col.update_one(
                    {"user_id": user_id},
                    {"$set": {
                        "source": source,
                        "first_start": now_local(),  # Reset to first real interaction
                        "last_start": now_local(),
                        "username": username,
                        "first_name": first_name,
                        "msa_id": msa_id,
                        "language_code": language_code,
                    }}
                )
                logger.info(f"📌 Source upgraded: user {user_id} UNKNOWN → {source}")
            else:
                # ── UNKNOWN stays UNKNOWN — just update mutable fields ──
                col.update_one(
                    {"user_id": user_id},
                    {"$set": {"last_start": now_local(), "username": username, "first_name": first_name, "language_code": language_code}}
                )
    except Exception as e:
        logger.error(f"Warning: track_user_source failed: {e}")


async def _sync_pre_vault_user(user_id: int, username: str, first_name: str) -> tuple:
    """
    One-time DB sync for users who joined the vault BEFORE ever starting bot1.

    Called whenever is_in_vault=True is detected in cmd_start.
    Idempotent — if vault_joined is already True in DB, skips silently.
    Never sends any messages — only syncs database state.

    Returns: (msa_id: str|None, newly_synced: bool)
      newly_synced=True  → first time sync; caller should send the menu keyboard
      newly_synced=False → already synced; no extra action needed

    Actions (only when not already synced):
      1. Sets vault_joined=True, verified=True, ever_verified=True
      2. Allocates MSA+ ID (requires vault_joined=True, now satisfied)
      3. Calls track_user_source → writes to bot2_user_tracking with first-touch source
      4. Clears stale left/reminder fields
    """
    from bot1.services.verification import update_verification_status
    try:
        rec = col_user_verification.find_one(
            {"user_id": user_id}, {"vault_joined": 1, "initial_source": 1}
        )
        # Already synced — nothing to do
        if rec and rec.get("vault_joined"):
            return get_user_msa_id(user_id), False  # (msa_id, newly_synced=False)

        # --- Sync vault status in DB ---
        update_verification_status(
            user_id,
            vault_joined=True,
            verified=True,
            ever_verified=True,
            vault_joined_at=now_local(),
        )
        # Clear any stale lifecycle fields
        col_user_verification.update_one(
            {"user_id": user_id},
            {"$unset": {"vault_left_at": "", "reminder1_sent": "", "reminder2_sent": "", "reminder3_sent": ""}}
        )

        # --- Allocate MSA+ ID (vault_joined=True now satisfies the guard) ---
        msa_id = allocate_msa_id(user_id, username, first_name)

        # --- Write first-touch source to bot2_user_tracking ---
        source = (rec or {}).get("initial_source", "UNKNOWN")
        track_user_source(user_id, source, username, first_name, msa_id)

        logger.info(
            f"[PRE-VAULT SYNC] user={user_id} NEWLY SYNCED: source={source!r} msa_id={msa_id}"
        )
        return msa_id, True  # (msa_id, newly_synced=True)
    except Exception as e:
        logger.error(f"[PRE-VAULT SYNC] Failed for user {user_id}: {e}")
        return None, False
