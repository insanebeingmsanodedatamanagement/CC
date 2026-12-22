"""Bot 1 module: `bot1.services.content_delivery`."""
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.enums import ParseMode
import asyncio
import re
import secrets
import string
from aiogram import types

from bot1.config import ANIM_DELAY, ANIM_FAST, ANIM_MEDIUM, ANIM_PAUSE, ANIM_SLOW, CHANNEL_ID, INSTAGRAM_LINK, YOUTUBE_LINK, _escape_md, bot, get_bot_fallback_link, logger, now_local
from bot1.database import col_bot1_settings, col_ig_content, col_pdfs, col_reviews, col_store_items, col_user_verification
from bot1.middlewares.terminal_log import log_to_terminal
from bot1.services.anti_spam import safe_delete_message
from bot1.services.credits import _award_msa_credits, get_economy_settings

_vault_count_cache: dict = {"count": 0, "fetched_at": 0.0}


_VAULT_COUNT_TTL = 120  # Refresh every 2 minutes — keep counts accurate


async def get_vault_member_count_async() -> int:
    """Return live vault member count from Telegram API, cached for 2 minutes.
    Primary: Telegram get_chat_member_count (real Telegram channel count).
    Fallback: MongoDB count_documents (DB-tracked members).
    """
    import time as _t
    now_ts = _t.time()
    if now_ts - _vault_count_cache["fetched_at"] > _VAULT_COUNT_TTL:
        try:
            _vault_count_cache["count"] = await bot.get_chat_member_count(CHANNEL_ID)
        except Exception:
            try:
                _vault_count_cache["count"] = col_user_verification.count_documents({"vault_joined": True})
            except Exception:
                pass  # Keep previous cached value
        _vault_count_cache["fetched_at"] = now_ts
    return _vault_count_cache["count"]


def get_vault_member_count() -> int:
    """Sync fallback — returns the latest cached count (refreshed by async version).
    If cache is empty, performs a one-time DB query.
    """
    import time as _t
    now_ts = _t.time()
    if _vault_count_cache["count"] == 0 or now_ts - _vault_count_cache["fetched_at"] > _VAULT_COUNT_TTL:
        try:
            _vault_count_cache["count"] = col_user_verification.count_documents({"vault_joined": True})
            _vault_count_cache["fetched_at"] = now_ts
        except Exception:
            pass
    return _vault_count_cache["count"]


_rating_cache: dict = {"text": "", "fetched_at": 0.0}


_RATING_CACHE_TTL = 1800  # 30-min cache — reviews don't change that often


def _get_rating_social_proof() -> str:
    """
    Returns a compact social-proof line like:
      ⭐ 4.8/5.0 · 18 members rated us
    Cached for 30 minutes to avoid per-message DB hits.
    """
    try:
        import time as _t
        now_ts = _t.time()
        if now_ts - _rating_cache["fetched_at"] > _RATING_CACHE_TTL:
            pipeline = [
                {"$group": {
                    "_id": None,
                    "count": {"$sum": 1},
                    "total": {"$sum": "$stars"}
                }}
            ]
            result = list(col_reviews.aggregate(pipeline))
            
            if result and result[0]["count"] >= 1:
                real_count = result[0]["count"]
                total_count = real_count + 16
                total_stars = result[0]["total"]
                raw_avg = total_stars / real_count
                
                display_avg = round(raw_avg, 1)
                if display_avg > 4.9:
                    display_avg = 4.9
                elif display_avg < 4.7:
                    display_avg = 4.7
                
                _rating_cache["text"] = f"⭐ *{display_avg:.1f}/5.0* · {total_count}+ members rated us"
            else:
                _rating_cache["text"] = "⭐ *4.8/5.0* · 16+ members rated us"
            
            _rating_cache["fetched_at"] = now_ts
            
        return _rating_cache["text"]
    except Exception:
        return "⭐ *4.8/5.0* · 16+ members rated us"


def record_content_access(user_id: int) -> None:
    """
    Call this whenever content is successfully delivered to a user.
    - Sets last_content_access_at = now
    - Resets streak_nudge_sent = False (so the 7-day nudge can fire again next cycle)
    - Increments total_content_clicks for Strategy 3 behavior-win milestone tracking
    - Fires Strategy 3 behavior win checks (1st click, 10th click) as non-blocking tasks
    """
    from bot1.schedulers.engagement import check_and_fire_behavior_wins
    try:
        col_user_verification.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "last_content_access_at": now_local(),
                    "streak_nudge_sent": False,
                },
                "$inc": {"total_content_clicks": 1},  # S3: lifetime click counter
            },
            upsert=False  # Only update existing users — never create new docs here
        )
        # S3: Schedule behavior-win check (non-blocking — never delays content delivery)
        try:
            check_and_fire_behavior_wins(user_id, "content_click")
        except NameError:
            pass  # check_and_fire_behavior_wins defined later in file — safe at runtime
    except Exception as _e:
        logger.warning(f"[STREAK] record_content_access failed for {user_id}: {_e}")


_GROWTH_MILESTONES = [500, 1_000, 5_000, 10_000, 25_000, 50_000, 100_000]


async def check_and_fire_milestone(new_user_id: int, new_user_name: str) -> None:
    """
    Called after every new user signup.
    If total user count just crossed a milestone → broadcast to all vault members.
    Dedup: tracks fired milestones in bot1_settings so they never fire twice.
    """
    try:
        from bot1.schedulers.engagement import is_quiet_hours
        if is_quiet_hours():
            return  # don't broadcast to every member at night; the next daytime delivery re-checks
        # Metadata count: O(1). This runs on every content delivery — a full count was O(users).
        total = col_user_verification.estimated_document_count()
        for milestone in _GROWTH_MILESTONES:
            if total < milestone:
                break  # Milestones are sorted ascending — stop at first unmet
            if total >= milestone:
                # Check if this milestone was already broadcast
                key = f"milestone_broadcast_{milestone}"
                # Atomic claim: only the call that INSERTS the marker broadcasts. A
                # find-then-mark let two concurrent deliveries both blast every member.
                _claim = col_bot1_settings.update_one(
                    {"setting": key},
                    {"$setOnInsert": {"setting": key, "fired_at": now_local(), "total_at_fire": total}},
                    upsert=True
                )
                if _claim.upserted_id is None:
                    continue  # Already broadcast
                vault_count = await get_vault_member_count_async()
                msg = (
                    f"🎉 *A moment worth marking.*\n\n"
                    f"*{milestone:,} people* have now used MSA NODE.\n\n"
                    f"When this started — it was just us.\n"
                    f"Now {milestone:,} people have shown up, taken action, and used what we built.\n\n"
                    f"Most platforms beg for followers.\n"
                    f"We just hit *{milestone:,}* people who actually came to *do something*.\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    f"If you're not yet inside the Vault — *{vault_count:,} members* are already there.\n"
                    "One tap. Free. Always."
                )
                # Broadcast to all vault members (batch, no await inside list)
                members = list(col_user_verification.find(
                    {"vault_joined": True, "bot_unreachable": {"$ne": True}},
                    {"user_id": 1}
                ))
                sent = 0
                from bot1.services.audience import is_banned
                for doc in members:
                    if is_banned(doc["user_id"]):
                        continue
                    try:
                        from aiogram.enums import ParseMode
                        await bot.send_message(doc["user_id"], msg, parse_mode=ParseMode.MARKDOWN)
                        sent += 1
                        await asyncio.sleep(0.05)  # ~20/s — safe rate
                    except Exception:
                        pass
                logger.info(f"[MILESTONE] {milestone:,} users — broadcast sent to {sent} vault members")
                log_to_terminal("MILESTONE", new_user_id, f"{milestone:,} users milestone reached — {sent} notified", new_user_name)
    except Exception as _e:
        logger.warning(f"[MILESTONE] check_and_fire_milestone error: {_e}")


def start_user_onboarding(user_id: int, first_name: str) -> None:
    """
    Call on every new /start. Sets up a 3-step 48h drip.
    Step 0 = welcome (sent immediately by /start handler).
    Step 1 = sent at +24h by onboarding_sequence_scheduler.
    Step 2 = sent at +48h by onboarding_sequence_scheduler.
    Idempotent: if already started, does nothing.
    """
    try:
        doc = col_user_verification.find_one({"user_id": user_id}, {"onboarding_started_at": 1})
        if doc and doc.get("onboarding_started_at"):
            return  # Already in sequence
        col_user_verification.update_one(
            {"user_id": user_id},
            {"$set": {
                "onboarding_started_at": now_local(),
                "onboarding_step": 0,           # Step 0 = welcome just sent
                "first_name": first_name,        # Store name for personalization
            }},
            upsert=False
        )
    except Exception as _e:
        logger.warning(f"[ONBOARDING] start_user_onboarding failed for {user_id}: {_e}")


async def deliver_vault_join_reward(user_id: int, user_name: str) -> None:
    """
    Fires 3 seconds after vault welcome message.
    Delivers a SURPRISE bonus piece of content matched to what brought the user here.

    SMART PICKING LOGIC:
    - IGCC source  → sort all IGCC items by cc_code ascending (older = lower),
                     exclude the one they already got, pick from the LOWER half (2x weight)
    - IG/YT source → extract PDF index from entry_item_code (e.g. "7"),
                     query col_pdfs where index < 7, prefer even lower (older) ones
    - YTCODE       → same: entry_item_code = str(pdf.index), pick PDFs with lower index
    - Fallback     → pick any random PDF if no specific item tracked

    One-time only: vault_join_reward_sent flag prevents re-delivery on vault rejoin.
    Non-blocking: called as asyncio.create_task, never delays welcome flow.
    """
    try:
        # Fetch user data
        # Only fetch what we need. vault_join_reward_sent = content delivery flag.
        doc = col_user_verification.find_one(
            {"user_id": user_id},
            {"initial_source": 1, "entry_item_source": 1, "entry_item_code": 1,
             "first_name": 1, "vault_join_reward_sent": 1, "vault_join_bonus_given": 1}
        )
        if not doc:
            return

        has_received_content = doc.get("vault_join_reward_sent")
        has_received_bonus   = doc.get("vault_join_bonus_given")
        # What brought them in: first-touch source + first content item they clicked
        source_via           = (doc.get("entry_item_source") or doc.get("initial_source") or "").upper()
        raw_code             = (doc.get("entry_item_code")   or "")
        name                 = doc.get("first_name") or user_name or "there"

        # ── STEP 1: Award 30-credit vault join bonus — ALWAYS, regardless of content ──
        # This fires even for pure referral users who have no prior link click.
        if not has_received_bonus:
            try:
                _vj_settings = get_economy_settings()
                _vj_pts      = _vj_settings.get("vault_join_bonus", 0)
                # Atomically CLAIM the one-time flag before paying: two concurrent join
                # events (join/rejoin bursts) can no longer both award the bonus.
                _claimed = _vj_pts > 0 and col_user_verification.update_one(
                    {"user_id": user_id, "vault_join_bonus_given": {"$ne": True}},
                    {"$set": {"vault_join_bonus_given": True}}
                ).modified_count == 1
                if _claimed:
                    _vj_bal = _award_msa_credits(user_id, _vj_pts, "Vault join bonus")
                    try:
                        _vj_next = col_store_items.find_one(
                            {"active": True, "cost": {"$gt": _vj_bal}},
                            sort=[("cost", 1)]
                        )
                    except Exception:
                        _vj_next = None

                    if _vj_next:
                        _vj_gap = _vj_next["cost"] - _vj_bal
                        _vj_reward_name = _escape_md(_vj_next.get("name", "your first Vault reward"))[:40]
                        _vj_psych_options = [
                            f"🎉 *Welcome to the Vault, {_escape_md(name)}!*\n\n"
                            f"💳 *+{_vj_pts} MSA Credits* have been added to your account.\n"
                            f"Balance: `{_vj_bal} credits`\n\n"
                            f"You're only *{_vj_gap} credits away* from unlocking\n"
                            f"➡️ *{_vj_reward_name}* in the Reward Store.\n\n"
                            "_Click an IG or YT link to earn your next credits instantly._",

                            f"🔥 *Vault Access Confirmed, {_escape_md(name)}!*\n\n"
                            f"*+{_vj_pts} Credits* dropped into your wallet as a welcome bonus.\n"
                            f"Balance: `{_vj_bal} credits`\n\n"
                            f"Just *{_vj_gap} more* and you unlock *{_vj_reward_name}* \u2014\n"
                            f"the reward most members are working toward right now.\n\n"
                            "_Tap 🛍️ REWARD STORE to see everything you can unlock._",

                            f"⚡ *{_escape_md(name)}, your credits are live!*\n\n"
                            f"💳 *+{_vj_pts} MSA Credits* \u2014 vault join bonus.\n"
                            f"Balance: `{_vj_bal} credits`\n\n"
                            f"The gap to *{_vj_reward_name}*? Only *{_vj_gap} credits.*\n"
                            "One new IG/YT link closes that gap completely.",
                        ]
                        _vj_msg = _vj_psych_options[secrets.randbelow(len(_vj_psych_options))]
                    else:
                        _vj_msg = (
                            f"🎉 *Welcome to the Vault, {_escape_md(name)}!*\n\n"
                            f"💳 *+{_vj_pts} MSA Credits* added as your join bonus.\n"
                            f"Balance: `{_vj_bal} credits`\n\n"
                            "_Earn more by clicking IG/YT links or referring friends._"
                        )

                    await asyncio.sleep(1.5)
                    await bot.send_message(user_id, _vj_msg, parse_mode=ParseMode.MARKDOWN)
                    logger.info(f"[CREDITS] Vault join bonus +{_vj_pts} awarded to {user_id} (source: {source_via or 'unknown'})")
            except Exception as _vje:
                logger.warning(f"[CREDITS] Vault join bonus failed for {user_id}: {_vje}")

        # ── STEP 2: Deliver vault join reward content (bonus extra content) ──
        # Only runs if content has not been delivered before.
        if has_received_content:
            return  # Already gave content, done.

        # Atomically claim content delivery BEFORE sending (crash-safe + race-safe)
        if col_user_verification.update_one(
            {"user_id": user_id, "vault_join_reward_sent": {"$ne": True}},
            {"$set": {"vault_join_reward_sent": True}}
        ).modified_count == 0:
            return  # A concurrent call already claimed delivery

        vault_count  = await get_vault_member_count_async()

        reward_doc  = None
        reward_type = None  # "pdf" or "igcc"

        # ── IGCC SOURCE ────────────────────────────────────────────────────────
        # User came via igcc4 → pick from igcc1/igcc2/igcc3 (lower = older = missed)
        if source_via == "IGCC":
            exclude_code = raw_code.upper()
            # Get ALL IGCC items sorted alphanumerically (CC1 < CC2 < CC10 etc)
            all_igcc = list(col_ig_content.find(
                {"is_scheduled": {"$ne": True}},  # never reward unreleased (scheduled) content
                {"cc_code": 1, "name": 1, "affiliate_link": 1, "_id": 0}
            ))
            # Sort by numeric part of cc_code if possible, else alphabetically
            def _igcc_sort_key(d):
                m = re.search(r"(\d+)", str(d.get("cc_code", "")))
                return int(m.group(1)) if m else 0
            all_igcc.sort(key=_igcc_sort_key)
            # Find position of consumed item
            consumed_pos = next(
                (i for i, d in enumerate(all_igcc)
                 if d.get("cc_code", "").upper() == exclude_code), len(all_igcc)
            )
            # Candidates = items BEFORE consumed (older content they missed)
            candidates = [d for i, d in enumerate(all_igcc) if i < consumed_pos]
            if not candidates:
                # If they got item 1, give any other item (just exclude theirs)
                candidates = [d for d in all_igcc if d.get("cc_code", "").upper() != exclude_code]
            if candidates:
                # Weight: first half gets 2x chance (even older = even more missed)
                half = max(1, len(candidates) // 2)
                weighted = candidates[:half] * 2 + candidates[half:]
                reward_doc  = weighted[secrets.randbelow(len(weighted))]
                reward_type = "igcc"

        # ── IG / YT / YTCODE SOURCE ────────────────────────────────────────────
        # User came via PF7 or index=5 → pick PDFs with LOWER index only
        elif source_via in ("IG", "YT", "YTCODE", "UNKNOWN"):
            # Extract numeric PDF index from entry_item_code
            # IG/YT stores "PF7" → 7  |  YTCODE stores "5" directly
            m = re.search(r"(\d+)", raw_code)
            consumed_index = int(m.group(1)) if m else None

            if consumed_index is not None and consumed_index > 1:
                # Only pick PDFs with STRICTLY LOWER index
                all_pdfs = list(col_pdfs.find(
                    {"index": {"$lt": consumed_index}, "is_scheduled": {"$ne": True}},
                    {"index": 1, "link": 1, "affiliate_link": 1, "_id": 0}
                ).sort("index", 1))
            else:
                # consumed_index is 1 or unknown — pick any other PDF
                filter_q = {"index": {"$ne": consumed_index}} if consumed_index else {}
                filter_q["is_scheduled"] = {"$ne": True}  # never reward unreleased content
                all_pdfs = list(col_pdfs.find(
                    filter_q,
                    {"index": 1, "link": 1, "affiliate_link": 1, "_id": 0}
                ).sort("index", 1))

            if all_pdfs:
                # Weight: lower half (even older) gets 2x chance
                half = max(1, len(all_pdfs) // 2)
                weighted = all_pdfs[:half] * 2 + all_pdfs[half:]
                reward_doc  = weighted[secrets.randbelow(len(weighted))]
                reward_type = "pdf"

        if not reward_doc:
            # No content matched — silent exit, don't nag user
            logger.info(f"[REWARD] No reward content for {user_id} (via {source_via}, code: {raw_code or 'none'})")
            return

        # ── 3-second natural delay (welcome message settles first) ────────────
        await asyncio.sleep(3)

        # ── PSYCHOLOGICAL INTRO (3 rotating messages, short & punchy) ─────────
        intro_options = [
            f"🎁 *{_escape_md(name)}.*\n\n"
            f"Most people join and wait to see what happens.\n"
            f"We don't do that here.\n\n"
            f"You're inside — so here's something extra.\n"
            f"No code. No searching. Just yours, right now.\n\n"
            "*This is how the inner circle operates.*",

            f"⚡ *{_escape_md(name)}, welcome to the other side.*\n\n"
            f"*{vault_count:,} members* are already here.\n"
            f"But not all of them got what you're about to get.\n\n"
            f"One-time drop. Just for joining. No strings.\n"
            "*Elite members move first — so here it is.*",

            f"🔓 *You're in, {_escape_md(name)}.*\n\n"
            f"The system is yours now.\n\n"
            f"Here's something most people never find —\n"
            f"because they never made it past the door you just walked through.\n\n"
            "*Vault members get what others miss. Starting now.*",
        ]
        intro_msg = intro_options[secrets.randbelow(len(intro_options))]

        # Send intro
        await bot.send_message(user_id, intro_msg, parse_mode=ParseMode.MARKDOWN)

        # ── LOADING ANIMATION ─────────────────────────────────────────────────
        anim_msg = await bot.send_message(user_id, "◻️")
        await asyncio.sleep(ANIM_FAST)
        await anim_msg.edit_text("◻️ ◻️")
        await asyncio.sleep(ANIM_FAST)
        await anim_msg.edit_text("◻️ ◻️ ◻️")
        await asyncio.sleep(ANIM_FAST)
        await anim_msg.edit_text("🔓 **Unlocking your bonus...**", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(ANIM_PAUSE)
        await anim_msg.edit_text(f"✅ **IDENTITY CONFIRMED: {_escape_md(name)}**\n\n`Secure Delivery In Progress...`", parse_mode=ParseMode.MARKDOWN)
        await asyncio.sleep(ANIM_DELAY)
        await safe_delete_message(anim_msg)

        # ── IGCC CONTENT REWARD ───────────────────────────────────────────────
        if reward_type == "igcc":
            content_text = reward_doc.get("name", "")
            affiliate_link = reward_doc.get("affiliate_link") or get_bot_fallback_link()
            if content_text:
                _MAX_TG = 4096
                chunks = [content_text[i:i+_MAX_TG] for i in range(0, max(len(content_text), 1), _MAX_TG)]
                for chunk in chunks:
                    try:
                        await bot.send_message(user_id, chunk, parse_mode="Markdown")
                    except Exception:
                        await bot.send_message(user_id, chunk)

            # ── DOT ANIMATION ─────────────────────────────────────────────────
            wait_msg = await bot.send_message(user_id, "▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await wait_msg.edit_text("▪️▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await wait_msg.edit_text("▪️▪️▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await safe_delete_message(wait_msg)

            # ── AFFILIATE ─────────────────────────────────────────────────────
            if affiliate_link:
                aff_title = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
                aff_btn   = CONTENT_PACKS["AFFILIATE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_BUTTONS"]))]
                aff_footer_raw = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
                try:
                    aff_footer = aff_footer_raw.format(name=name)
                except Exception:
                    aff_footer = aff_footer_raw
                aff_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=aff_btn, url=affiliate_link)]
                ])
                await bot.send_message(
                    user_id,
                    f"{aff_title}\n\n━━━━━━━━━━━━━━━━\n`{aff_footer}`",
                    reply_markup=aff_kb,
                    parse_mode=ParseMode.MARKDOWN
                )

        # ── PDF CONTENT REWARD ────────────────────────────────────────────────
        elif reward_type == "pdf":
            pdf_link       = reward_doc.get("link") or get_bot_fallback_link()
            affiliate_link = reward_doc.get("affiliate_link") or get_bot_fallback_link()

            # 1️⃣ PDF delivery
            pdf_title_raw  = CONTENT_PACKS["PDF_TITLES"][secrets.randbelow(len(CONTENT_PACKS["PDF_TITLES"]))]
            pdf_btn        = CONTENT_PACKS["PDF_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["PDF_BUTTONS"]))]
            pdf_footer_raw = CONTENT_PACKS["PDF_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["PDF_FOOTERS"]))]
            try:
                pdf_title  = pdf_title_raw.format(name=name)
                pdf_footer = pdf_footer_raw.format(name=name)
            except Exception:
                pdf_title  = pdf_title_raw
                pdf_footer = pdf_footer_raw
            pdf_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=pdf_btn, url=pdf_link)]
            ])
            await bot.send_message(
                user_id,
                f"{pdf_title}\n\n`{pdf_footer}`",
                reply_markup=pdf_kb,
                parse_mode=ParseMode.MARKDOWN
            )

            # ── DOT ANIMATION ─────────────────────────────────────────────────
            wait_msg = await bot.send_message(user_id, "▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await wait_msg.edit_text("▪️▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await wait_msg.edit_text("▪️▪️▪️")
            await asyncio.sleep(ANIM_MEDIUM)
            await safe_delete_message(wait_msg)

            # 2️⃣ Affiliate
            if affiliate_link:
                aff_title  = CONTENT_PACKS["AFFILIATE_TITLES"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_TITLES"]))]
                aff_btn    = CONTENT_PACKS["AFFILIATE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_BUTTONS"]))]
                aff_footer_raw = CONTENT_PACKS["AFFILIATE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["AFFILIATE_FOOTERS"]))]
                try:
                    aff_footer = aff_footer_raw.format(name=name)
                except Exception:
                    aff_footer = aff_footer_raw
                aff_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=aff_btn, url=affiliate_link)]
                ])
                await bot.send_message(
                    user_id,
                    f"{aff_title}\n\n━━━━━━━━━━━━━━━━\n`{aff_footer}`",
                    reply_markup=aff_kb,
                    parse_mode=ParseMode.MARKDOWN
                )

        # ── DOT ANIMATION before network message ──────────────────────────────
        wait_msg = await bot.send_message(user_id, "▪️")
        await asyncio.sleep(ANIM_MEDIUM)
        await wait_msg.edit_text("▪️▪️")
        await asyncio.sleep(ANIM_MEDIUM)
        await wait_msg.edit_text("▪️▪️▪️")
        await asyncio.sleep(ANIM_MEDIUM)
        await safe_delete_message(wait_msg)

        # 3️⃣ NETWORK MESSAGE — YT + IG buttons (same as main delivery flow)
        msa_template = CONTENT_PACKS["MSACODE"][secrets.randbelow(len(CONTENT_PACKS["MSACODE"]))]
        try:
            msa_text = msa_template.format(name=name)
        except Exception:
            msa_text = msa_template
        yt_btn_text, ig_btn_text = CONTENT_PACKS["MSACODE_BUTTONS"][secrets.randbelow(len(CONTENT_PACKS["MSACODE_BUTTONS"]))]
        net_footer_raw = CONTENT_PACKS["MSACODE_FOOTERS"][secrets.randbelow(len(CONTENT_PACKS["MSACODE_FOOTERS"]))]
        try:
            net_footer = net_footer_raw.format(name=name)
        except Exception:
            net_footer = net_footer_raw
        network_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=yt_btn_text, url=YOUTUBE_LINK)],
            [InlineKeyboardButton(text=ig_btn_text, url=INSTAGRAM_LINK)],
        ])
        await bot.send_message(
            user_id,
            f"{msa_text}\n\n━━━━━━━━━━━━━━━━\n`{net_footer}`",
            reply_markup=network_kb,
            parse_mode=ParseMode.MARKDOWN
        )

        logger.info(f"[REWARD] Vault join reward delivered → {user_id} (via {source_via}, code: {raw_code or 'any'})")
        log_to_terminal("VAULT_REWARD", user_id, f"Join reward delivered ({source_via})", name)

    except Exception as _rw_err:
        logger.warning(f"[REWARD] deliver_vault_join_reward failed for {user_id}: {_rw_err}")


CONTENT_PACKS: dict[str, list] = {
    "IGCCC_CODES": [
        "👁️ **THE GLIMPSE:** You just saw a piece of it. The full picture is much bigger. More free content is waiting — grab your YT MSA CODE and get all of it.",
        "⚡ **CHARGED:** That post was the spark. The real fire is on YouTube. Watch the video, get the MSA CODE, and access everything we promised.",
        "🧩 **ONE PIECE:** You have one part of the puzzle. The rest is on YouTube. Get the MSA CODE and complete what you started.",
        "🌊 **GO DEEPER:** You just touched the surface. The real value is inside. Watch the YouTube video, get the MSA CODE, and dive in.",
        "🗝️ **THE KEY:** The door is right in front of you. The key is the MSA CODE on YouTube. Watch the video and step inside.",
        "🚀 **READY TO LAUNCH:** You have the fuel. Now start the engine. Get the MSA CODE from YouTube and unlock what's next.",
        "🛍️ **HIDDEN VALUE:** The best content is not out in the open. It's reserved for members. Watch the video, get the MSA CODE, and claim your spot.",
        "📡 **FIND THE SOURCE:** You caught the signal. Now follow it to the source. The MSA CODE is in the YouTube video. Go get it.",
        "🧠 **MORE THAN DATA:** That post gave you information. YouTube gives you the full strategy. Get the MSA CODE and level up for free.",
        "🔒 **AT THE GATE:** You are standing at the entrance. The MSA CODE from YouTube is your pass. Watch the video and walk in.",
        "🌐 **JOIN THE NETWORK:** One post connects you to the community. The MSA CODE connects you to everything. It's free — get it on YouTube.",
        "💼 **OWN THE VAULT:** You saw the preview. Now own the full asset. The MSA CODE is your key — find it in the YouTube video.",
        "🧬 **THE REAL THING:** That was just a sample. Come see the full version. Watch YouTube, grab the MSA CODE, and access the rest for free.",
        "🔌 **POWER UP:** You are running on the free clips. The full power is on YouTube. Get the MSA CODE and plug into the main grid.",
        "🐺 **THE PACK IS INSIDE:** You saw the teaser. The community is on the other side. Get the MSA CODE on YouTube and join us.",
        "🦅 **FLY HIGHER:** You are at ground level right now. There is much more above. Watch the YouTube video and get the MSA CODE to rise up.",
        "⚔️ **BETTER TOOLS WAIT:** What you saw is just the start. The real strategy is inside. Get the MSA CODE from YouTube and come prepared.",
        "🛡️ **GET PROTECTED:** Free content keeps you exposed. The full system protects you. Watch the video, get the MSA CODE, and get covered.",
        "🩸 **DEEPLY COMMITTED:** You clicked, you watched, you stayed. That matters. Now go all in — get the MSA CODE from YouTube and lock in your access.",
        "🌪️ **MORE IS COMING:** That was just the beginning. The best content is still ahead. Get your MSA CODE on YouTube and be ready when it drops."
    ],
    "PDF_TITLES": [
        "📫 **DELIVERED:** Your resource is here, {name}. This is a clear, step-by-step guide. Open it, follow the steps, and take action.",
        "🗺️ **YOUR ROADMAP:** You have the full plan, {name}. It is straightforward. Follow it from start to finish and reach your goal.",
        "✅ **ALL YOURS:** Your download is ready, {name}. No filler, no fluff — just practical steps you can use today.",
        "📘 **THE BLUEPRINT:** This is not theory, {name}. It is a real plan built for real results. Read it and start building.",
        "⚡ **FAST TRACK:** This guide was made for speed, {name}. You can read it in under 10 minutes and put it to work the same day.",
        "🗝️ **THE ANSWER:** You have been looking for this, {name}. Everything you need is inside. Open it and see for yourself.",
        "🧠 **CLEAR DIRECTION:** Too much information creates confusion, {name}. This PDF cuts out the noise and gives you one clear path forward.",
        "🏗️ **SOLID START:** Every strong result starts with a strong foundation, {name}. This PDF gives you exactly that. Build from here.",
        "🛡️ **STAY AHEAD:** Others are guessing and losing time, {name}. This guide keeps you informed and moving in the right direction.",
        "🧭 **YOUR GUIDE:** Not sure where to start? This PDF answers that, {name}. It points you in the right direction from page one.",
        "🩸 **YOUR COMMITMENT:** You took the first step, {name}. This PDF is your next move. Do the work and get the result you want.",
        "🔋 **READY TO USE:** This is not just a document, {name}. It is a working system. Put it into action and watch things move.",
        "🕶️ **SEE THE FULL PICTURE:** You already saw the opportunity, {name}. This PDF shows you how to act on it the right way.",
        "🧬 **THE FORMULA:** There is a repeatable formula behind every good result, {name}. You just received it. Now apply it.",
        "🎓 **REAL KNOWLEDGE:** Formal education teaches you to memorize, {name}. This guide teaches you to build. Read and apply.",
        "💼 **PROFESSIONAL LEVEL:** This is the kind of resource that serious people use, {name}. Treat it that way and get serious results.",
        "🚦 **YOUR GREEN LIGHT:** Everything is set, {name}. The guide is simple and direct. There is nothing stopping you now. Start.",
        "🧩 **THE COMPLETE PICTURE:** The information you needed is all in one place, {name}. Read it and see how everything connects.",
        "🛍️ **REAL VALUE:** You earned this, {name}. Do not let it sit unopened. The value is there — but only if you use it.",
        "🚀 **TIME TO MOVE:** You have the plan, {name}. Everything is ready. The only thing left is to take action. Go."
    ],
    "PDF_BUTTONS": [
        "📂 OPEN YOUR GUIDE", "🔓 ACCESS THE GUIDE", "🎒 GET YOUR FILE",
        "📦 DOWNLOAD NOW", "🗝️ OPEN THE GUIDE", "👓 VIEW THE GUIDE",
        "🤝 GET YOUR GUIDE", "✊ TAKE GUIDE NOW",
        "🔦 SEE INSIDE GUIDE", "💵 CLAIM THE GUIDE", "📥 DOWNLOAD FREE GUIDE", "💼 OPEN THE FILE", 
        "🔐 UNLOCK THE GUIDE", "🎣 GRAB YOUR GUIDE", "💿 SAVE YOUR GUIDE",
        "🗄️ ACCESS THE GUIDE", "🚪 OPEN AND READ", "🔬 VIEW GUIDE NOW", "🕯️ FOLLOW THE GUIDE",
        "🗡️ USE THIS NOW", "🩸 COMMIT DOWNLOAD",
        "💠 CLAIM YOUR GUIDE"
    ],
    "PDF_FOOTERS": [
        "⚠️ This guide was sent directly to you, {name}.", "🔒 Your access is confirmed, {name}. Use it wisely.", "⏱️ The right time to start is right now.",
        "🕶️ No noise. No guessing. Just the plan.", "🩸 You committed. Here is what you asked for, {name}.", "🧾 Delivery confirmed. Your guide is ready to read.",
        "🛡️ You are covered, {name}. The guide has everything you need.", "🧬 This was built for people like you, {name}.", "🔋 Energy is full. Now put it to work, {name}.",
        "🧊 Stay calm and focused. The answers are inside.", "🐺 You made the move, {name}. Finish what you started.", "🦅 High performers act fast. The guide is open — move.",
        "🗝️ Full access granted, {name}. Everything is inside.", "🚫 No shortcuts here. Just real steps that work.", "🧠 Sharp minds read first and act second. Your turn, {name}.",
        "🏹 The target is clear. The guide shows you how to hit it.", "⚖️ You decided to show up. Now decide to follow through, {name}.", "🌪️ Everything you need is here. Clear path ahead.",
        "🧱 The wall is gone. The guide shows you what is on the other side.", "🔦 You are in the right place, {name}. Keep reading.", "💊 Real solutions. No hype. Just results.",
        "💉 The truth is inside, {name}. Read every page.", "🧩 It all comes together in this guide, {name}.", "🏆 This is the level you wanted to reach. Start here, {name}.",
        "🎫 Your spot is confirmed. Make it count, {name}.", "🎬 Your first move starts with this guide, {name}.", "🎤 You have the floor, {name}. Use this to make your move.",
        "🥊 You showed up ready, {name}. Now read and execute.", "🚦 Everything is green. Start reading and keep going.", "🏁 You are already ahead of most people, {name}. Finish the job."
    ],
    "AFFILIATE_TITLES": [
        "🤖 **THE WORKFLOW:** I previously paid $1,500/month for a VA. Now this $29/month AI does the exact same tasks better. That’s a $17,000/year raise. Click to secure yours.",
        "💸 **ROI ALERT:** This is an investment, not an expense. If a $40 tool brings in one $50 sale, the rest is pure profit. Don’t cut corners on your growth.",
        "🚀 **SPEED:** Corporate competitors have meetings; you have this AI. While they talk, you build. Get the tool and execute faster.",
        "💰 **ASSET BUILDING:** Stop trading time for gigs. Start building automated assets that pay you 24/7. This is the engine behind those assets.",
        "🧬 **CLONE YOURSELF:** Your time is limited. This AI clones your voice, ideas, and output at scale. It’s the smartest way to duplicate your effort.",
        "📈 **COMPOUND RESULTS:** One post does nothing; consistent output changes your life. This tool guarantees you hit your volume without burning out. Start compounding.",
        "🏦 **THE MATH:** If a $20 tool saves you 20 hours, it’s paying you to use it. Ignoring automation is literally costing you money. Run the numbers.",
        "🛍️ **HIDDEN GEM:** Most tools just wrap ChatGPT. This is a full-stack automation system that executes real tasks. I only share what works. This works.",
        "🧾 **EXPENSE IT:** If you own a business, write this off. If you don’t, this is how you build one. It costs less than dinner. Take the step.",
        "🏗️ **FOUNDATION:** You wouldn't skip the foundation on a house. Don't skip the automation foundation on your business. This software is the concrete.",
        "🧠 **PSYCHOLOGY:** Consistency builds trust. But humans are inconsistent by nature. This AI solves that flaw. Automate your consistency.",
        "⚡ **FRICTION:** Creating from scratch causes friction. This tool removes the friction entirely. One click, one result. Clear the barrier.",
        "🕵️ **SECRET ADVANTAGE:** Top creators don't work 100x harder; they use better leverage. This system is leverage. Pull the lever.",
        "📝 **WRITING HACK:** I stopped writing emails manually. I trained this AI on my voice, and now it sends emails natively. My open rates increased. Try it out.",
        "🎨 **NO SKILL NEEDED:** You don't need technical skills or design experience. You just need to be smart enough to apply the tool. It bridges the gap.",
        "🧹 **AUTOMATE THE BORING:** Life is too short for data entry and manual formatting. Let the software handle operations while you focus on strategy.",
        "🚿 **PASSIVE INCOME:** 'Passive income' requires active systems. Doing manual work is active income. Build an active system with this system today.",
        "⚙️ **SYSTEM:** You rise to the level of your systems. A system of 'doing it later' fails. A system of automation wins. Upgrade yours.",
        "📅 **CONSISTENCY:** Motivation gets you started, but automated habits keep you going. This tool runs even when you take the day off. Secure your consistency.",
        "📂 **DIGITAL REAL ESTATE:** Every post is a digital asset. This tool builds your real estate portfolio 24/7. Build while you sleep.",
        "😨 **THE WARNING:** People wait until the opportunity is crowded. This tool gives you an edge *right now*. Act before the window closes.",
        "🦖 **DINOSAUR:** Running a fully manual business in 5 years will be obsolete. Adapt with AI now, or get left behind. Make the shift.",
        "📉 **INFLATION:** Costs are rising. Manual hourly work can't scale fast enough to beat inflation. You need scalable systems to protect your margin.",
        "🚫 **DON'T GET LEFT BEHIND:** Half the people reading this will take action; half won't. The action-takers will win the market. Decide which side you are on.",
        "⚠️ **PRICE HIKE:** Good software raises prices as it grows. Lock in your legacy rate right now before the monthly cost doubles. Secure the price.",
        "🛑 **STOP SCROLLING:** You just spent 20 minutes consuming for $0. Spend the next 20 minutes setting up this tool to build an asset instead. Switch gears.",
        "⏳ **TIME IS MONEY:** Any manual task you do is time you just priced at zero. Stop giving away your margin. Automate the routine.",
        "🌪️ **THE WAVE:** AI is a tidal wave. You either ride it or get swept away. This system is your board. Get on.",
        "👋 **FIRE YOUR BOSS:** You can't replace a full-time salary with another full-time grind. You need leverage. Leverage starts here.",
        "🤜 **PUNCH BACK:** Build a revenue stream that isn't tied to your hourly wage. This system gives you the leverage to punch back at the economy.",
        "🧪 **TESTED BY ME:** I don't push junk. I rely on this tool daily. If it breaks, I lose revenue. It hasn't broken. That is the highest endorsement.",
        "📊 **RESULTS:** Someone set this up in 20 minutes last week and generated their first automated result today. It works fast. Test it yourself.",
        "👨🔬 **THE LAB:** I spend thousands validating software so you don't have to guess. This is the top performer in its class. Skip the testing phase.",
        "🔬 **VETTED:** Everything I share is fully vetted. This tool passed every standard. Trust the process and implement it."
    ],
    "AFFILIATE_FOOTERS": [
        "Take action now, {name}. Hesitation pays zero.",
        "Every day without systems is a day of lost leverage, {name}.",
        "This is the exact resource you've been looking for, {name}.",
        "Execute based on facts, not fear, {name}.",
        "You can deploy this, or watch someone else win with it, {name}.",
        "The timeline is moving. Claim your spot now, {name}.",
        "Delaying a good decision is a bad decision, {name}.",
        "Results require action. Make the move.",
        "This is your unfair advantage, {name}. Apply it.",
        "Success follows proven systems. This is the system.",
        "The value is obvious, {name}. The next step is yours.",
        "Treat this as a core investment, {name}. It pays off.",
        "Your competitors are scaling. Catch up, {name}.",
        "The market rewards speed. Move fast, {name}.",
        "Commitment drives results. Lock it in, {name}.",
        "The ROI starts the moment you implement this, {name}.",
        "Stop analyzing. Start executing.",
        "The window is open. Walk through, {name}.",
        "You need this infrastructure. Bring it online.",
        "Zero excuses left. Click to start."
    ],
    "AFFILIATE_TITLES_EXTRA": [
        "✅ **VERIFIED:** Avoid knock-off tools and scams. This is the verified, official suite I actually use. Secure your access through this link.",
        "📜 **MY STACK:** If you want to know my tech stack, this is the core. Without this infrastructure, the system stops. It is mandatory.",
        "👨🏫 **LESSON:** You can either buy time or sell it. A $29 software buys you 100 hours of leverage. That is the highest-return trade available.",
        "🏆 **WINNER:** Decisiveness separates operators from observers. Lock in the tool and become an operator. Make the decision.",
        "🥇 **TOP TIER:** Free tools cost you manual labor. Premium tools save you labor. Upgrade to the tier that creates leverage.",
        "🤝 **TRUST ME:** My reputation relies on sharing what actually works. I stake my performance on this software. It is legitimate.",
        "🗣️ **FINAL WORD:** You can continue grinding manually, but there is a smarter way. If you are ready to scale efficiently, click the button."
    ],
    "AFFILIATE_BUTTONS": [
        "🚀 ACTIVATE ACCOUNT NOW",
        "⚡ START YOUR ENGINE",
        "🏗️ BEGIN INSTALLATION",
        "🔧 CONFIGURE THE SYSTEM",
        "🔌 PLUG INTO THE TOOL",
        "💻 START THE BUILD",
        "✅ COMPLETE SETUP",
        "🎯 EXECUTE SETUP",
                
        "🔓 UNLOCK AND INSTALL",
        "🔌 CONNECT YOUR TOOL",
        "⚙️ DEPLOY FULL SYSTEM",
        "🛠️ ASSEMBLE YOUR STACK",
        "🚀 INITIATE STARTUP",
        "⚡ QUICK INSTALLATION",
        "🏗️ SET UP FOUNDATION",
        "🔧 BEGIN INTEGRATION",
        "✅ I AM READY TO SETUP"
    ],
    "YT_VIDEO_TITLES": [
        "👁️ **THE SOURCE:** You saw the short clips on Instagram, {name}. The full strategy is on the Main Channel. Go explore it.",
        "📡 **MAIN FREQUENCY:** Instagram is for the highlights, {name}. YouTube is the full broadcast. Tune into the Main Channel.",
        "🧠 **THE ARCHIVE:** You are only scratching the surface on Instagram, {name}. The YouTube Channel holds the full archive. Go deep.",
        "🏗️ **HEADQUARTERS:** Instagram is the outpost, {name}. YouTube is Headquarters. Report there for the full briefing.",
        "🌊 **DEEP DIVE:** Instagram is the shallow end, {name}. YouTube is where the real depth is. Dive into the Main Channel.",
        "📚 **THE LIBRARY:** You read the headlines on Instagram, {name}. Now read the book on YouTube. The Channel holds the blueprint.",
        "⚡ **FULL POWER:** Instagram is a preview, {name}. YouTube is the full system. Switch to the Main Channel for everything.",
        "🔥 **UNCENSORED:** The short-form content is limited, {name}. The full, uncensored strategies are on the YouTube Channel. Watch now.",
        "🔐 **THE VAULT:** The quick tips are on Instagram, {name}. The real assets are in the YouTube vault. Enter the Main Channel.",
        "🧬 **ORIGIN STORY:** You know the brand from the feed, {name}. Learn the philosophy behind it on YouTube. Watch the Main Channel.",
        "🕸️ **THE NETWORK:** Instagram is the starting point, {name}. YouTube is the center. Come to the core of the network.",
        "🎓 **HIGHER LEARNING:** Instagram is for attention, {name}. YouTube is for education. Class is in session on the Main Channel.",
        "🛫 **LAUNCHPAD:** You are preparing on Instagram, {name}. Take off on YouTube. The Main Channel is the runway.",
        "🔭 **BIGGER PICTURE:** Expand your perspective, {name}. Instagram is a keyhole. YouTube is the open door. Walk through.",
        "🗺️ **EXPEDITION:** The introduction is on Insta, {name}. The actual journey happens on YouTube. Join the Channel.",
        "🥊 **HEAVYWEIGHT:** Instagram is practice, {name}. YouTube is the main event. Step into the arena on the Main Channel.",
        "🎹 **FULL SYMPHONY:** You heard the notes on Instagram, {name}. Hear the full composition on YouTube. Listen to the Main Channel.",
        "🍳 **THE KITCHEN:** You saw the result on Instagram, {name}. See how we built it on YouTube. Watch the process.",
        "🏎️ **FULL THROTTLE:** You are cruising on Insta, {name}. It's time to accelerate on YouTube. Hit the gas on the Main Channel.",
        "🌎 **THE UNIVERSE:** You are orbiting on Instagram, {name}. Land and explore the full ecosystem on YouTube."
    ],
    "YT_CODES_BUTTONS": [
        "📺 ACCESS THE CHANNEL",
        "📺 VISIT THE HUB",
        "📺 OPEN THE ARCHIVE",
        "📺 ENTER THE VAULT",
        "📺 JOIN THE PLATFORM",
        "📺 VIEW FULL STRATEGY",
        "📺 GO TO THE STRATEGY",
        "📺 UNLOCK THE CHANNEL",
        "📺 WATCH THE INTEL",
        "📺 OPEN MAIN CHANNEL"
    ],
    "IG_VIDEO_TITLES": [
        "➕ **GET MORE:** If you found value here, {name}, there is much more on Instagram. Experience the daily operations.",
        "🤝 **CONNECT:** You consumed the content, {name}. Now connect directly. Follow the operation on Instagram.",
        "🏠 **THE HOUSE:** YouTube provides the framework, {name}. Instagram shows the daily execution. Come inside.",
        "🔥 **THE ENERGY:** YouTube is the strategy, {name}. Instagram is the execution and energy. Experience both.",
        "🧬 **FULL CIRCLE:** You learned the lesson, {name}. Now see it applied in real time on Instagram. Complete the loop.",
        "🫂 **THE COMMUNITY:** YouTube is public, {name}. Instagram is where the community operates closely. Join us.",
        "📸 **UNFILTERED:** YouTube has high production, {name}. Instagram is raw and real-time. See the actual day-to-day.",
        "🧠 **INSIDE MY HEAD:** Receive daily insights and raw thoughts on Instagram, {name}. Understand the mindset.",
        "❤️ **PASSION:** The videos show the work, {name}. Instagram shows the relentless drive behind it. Follow along.",
        "🆙 **LEVEL UP:** You want more frequent updates? I post the daily mechanics on Instagram, {name}. Level up.",
        "🎁 **BONUS:** The YouTube video was the foundation, {name}. The daily updates and bonuses happen on Instagram.",
        "🗣️ **CONVERSATION:** YouTube is a broadcast, {name}. Instagram is a dialogue. Join the conversation there.",
        "👀 **CLOSER LOOK:** Want to see the behind-the-scenes, {name}? Instagram zooms in on the operations. Watch closely.",
        "🛡️ **MY NETWORK:** See the environment I operate in on Instagram, {name}. Your network is your net worth.",
        "🛍️ **MORE GEMS:** Daily tactical drops happen exclusively on Instagram, {name}. Don't miss the real-time value.",
        "🚀 **THE RIDE:** Follow the actual journey as it happens, {name}. The documentation lives on Instagram.",
        "🚪 **BACKSTAGE:** You saw the final product on YouTube, {name}. Come backstage on Instagram to see the build.",
        "🔌 **PLUG IN:** YouTube is the long-form asset, {name}. Instagram is the daily pulse. Plug into the feed.",
        "🌊 **IMMERSE:** Don't just watch passively, {name}. Immerse yourself in the daily reality. Follow the Instagram.",
        "🔑 **ACCESS GRANTED:** Experience the unedited daily life of the operation, {name}. Accept the invite on Instagram."
    ],
    "IG_CODES_BUTTONS": [
        "📸 SEE THE REALITY",
        "📸 JOIN THE INSIDERS",
        "📸 WATCH IT HAPPEN",
        "📸 SEE DAILY PIPELINE",
        "📸 VERIFY THE WORK",
        "📸 CHECK THE PROCESS",
        "📸 FOLLOW THE FOUNDER",
        "📸 VIEW THE LIFESTYLE",
        "📸 ACCESS REAL TIME",
        "📸 ENTER THE DAILY LAB"
    ],
    "IG_VIDEO_FOOTERS": [
        "Take the next step, {name}. See the daily action.",
        "This is where the real-time execution happens.",
        "The operation is fully transparent, {name}. Look inside.",
        "Stop passively watching. Start engaging.",
        "Missing this means missing the daily mechanics, {name}.",
        "The daily network feed is waiting for you.",
        "One click gives you the behind-the-scenes view, {name}.",
        "Follow the reality. Apply the lessons.",
        "You are already invested. Lock in the daily updates.",
        "This is pure access, {name}. Take advantage of it.",
        "Observing the daily process is how you learn.",
        "The daily proof is published on the feed, {name}.",
        "You have the blueprint. Now watch the execution, {name}.",
        "Instagram is where the daily work is shown, {name}.",
        "Stay close to the source to maintain your momentum.",
        "You made it this far, {name}. Enter the daily circle.",
        "Success requires daily immersion. This is your immersion.",
        "This is the missing daily link you needed, {name}.",
        "Stay plugged into the daily frequency.",
        "If you are serious about scale, you will watch the daily execution."
    ],
    "MSACODE": [
        "🔍 **THE SOURCE:** {name}, YouTube delivers the **MSA CODES**. Instagram provides the **STRATEGY**. You need both to execute.",
        "🗝️ **KEYS & MAPS:** The Keys (**MSA CODES**) are in the YouTube briefings, {name}. The execution Map is on Instagram. Connect them.",
        "🛍️ **DOUBLE THREAT:** {name}, track YouTube for the **MSA CODES** and follow Instagram for the **DAILY OPS**. Master the full system.",
        "📡 **SIGNAL:** YouTube broadcasts the **MSA CODES**, {name}. Instagram broadcasts the **CULTURE**. Stay tuned to both.",
        "🛑 **MISSING DATA:** {name}, the PDF is only part of the equation. YouTube holds the **MSA CODES**. Instagram holds the context.",
        "🐺 **HUNTING GROUNDS:** We deploy **MSA CODES** in YouTube videos, {name}. We display the **RESULTS** on Instagram. Follow both.",
        "👁️ **ALWAYS WATCHING:** Did you catch the **MSA CODE** in the last video, {name}? YouTube has the code. Instagram shows the application.",
        "⚡ **POWER SUPPLY:** {name}, YouTube is the **ENGINE** (MSA CODES). Instagram is the **FUEL** (Execution). You require both.",
        "🧠 **FULL ACCESS:** To access more **MSA CODES**, {name}, go to YouTube. To access the network, go to Instagram.",
        "📦 **THE DROP:** The Asset is delivered, {name}. Find the next **MSA CODE** on YouTube. See the **DEPLOYMENT** on Instagram.",
        "🔐 **TWO KEYS:** Full access requires two components, {name}. The **MSA CODE** is on YouTube. The daily insight is on Instagram.",
        "🌐 **THE SYSTEM:** The System distributes **MSA CODES** via YouTube and **UPDATES** via Instagram. Stay in the loop, {name}.",
        "🧬 **DNA:** The structure of this operation, {name}: **MSA CODES** unlock the doors, and Instagram shows you the room.",
        "🕵️ **CLUES:** {name}, the latest **MSA CODE** is embedded in the YouTube video. The context is waiting on Instagram.",
        "🏆 **THE PRIZE:** The next level is locked, {name}. YouTube provides the **MSA CODE**. Instagram provides the roadmap.",
        "🔌 **DISCONNECTED:** Without YouTube, you miss the **MSA CODES**. Without Instagram, you miss the **MOMENTUM**. Reconnect now, {name}.",
        "📢 **BRIEFING:** The core briefing is on YouTube (find the **MSA CODE**), {name}. The daily debrief is on Instagram.",
        "⏳ **COUNTDOWN:** The next **MSA CODE** drops on YouTube soon, {name}. Watch Instagram for the notification. Be prepared.",
        "🤝 **THE DEAL:** Watch YouTube for the **MSA CODES**, {name}. Follow Instagram for the **COMMUNITY**. That is the framework.",
        "🚪 **DUAL ENTRY:** One door opens with an **MSA CODE** (YouTube). The daily room opens with presence (Instagram). Enter both, {name}.",
        "🔦 **SEARCH PARTY:** {name}, the search is active. **MSA CODES** are on YouTube. Daily insights are on Instagram.",
        "💼 **THE BRIEFCASE:** The asset is locked, {name}. The combination is the **MSA CODE** (YouTube). The location is Instagram.",
        "🚁 **EXTRACTION:** The extraction point is set, {name}. Your ticket is the **MSA CODE** (YouTube). The route is on Instagram.",
        "📡 **FREQUENCY:** {name}, ensure you are on the right frequencies. YouTube for **MSA CODES**. Instagram for **DAILY UPDATES**.",
        "🧱 **THE WALL:** Hit a wall, {name}? Break through with an **MSA CODE** from YouTube. Build momentum on Instagram.",
        "💊 **RED PILL:** The truth is the **MSA CODE** (YouTube). The reality is built on Instagram. Wake up and execute, {name}.",
        "🕰️ **TIK TOK:** The clock is running, {name}. Secure the **MSA CODE** from YouTube before the window closes. Updates on Instagram.",
        "🗺️ **COMPASS:** If you are stalled, {name}, YouTube is your direction (**MSA CODES**). Instagram is your terrain.",
        "⚖️ **JUDGMENT:** Your progress is tracked, {name}. The proof: **MSA CODES** (YouTube). The result: Instagram.",
        "🌪️ **CHAOS:** Bring order to the chaos, {name}. Structure comes from **MSA CODES** (YouTube). Execution comes from Instagram.",
        "🔑 **MASTER KEY:** The master key exists, {name}. It's an **MSA CODE** on YouTube. The community is on Instagram.",
        "👁️‍🗨️ **VISION:** Gain clarity, {name}. Locate the **MSA CODE** on YouTube. See the daily operation on Instagram.",
        "🩸 **BLOODLINE:** It's in the system, {name}. **MSA CODES** (YouTube) secure access. The Network (Instagram) provides leverage.",
        "🛡️ **SHIELD:** Protect your progress, {name}. Gain access with **MSA CODES** (YouTube). Maintain ground on Instagram.",
        "⚔️ **SWORD:** Take the offensive, {name}. Your tool: **MSA CODE** (YouTube). Your arena: Instagram.",
        "👑 **CROWN:** Build your authority, {name}. Secure it with **MSA CODES** (YouTube). Demonstrate it on Instagram.",
        "🦁 **ROAR:** Make your move, {name}. Unlock the next phase with an **MSA CODE** (YouTube). Lead your market on Instagram.",
        "🦅 **ALTITUDE:** Gain a new perspective, {name}. Lift off with **MSA CODES** (YouTube). Navigate the airspace via Instagram.",
        "🌑 **ECLIPSE:** Outperform the rest, {name}. The spark is the **MSA CODE** (YouTube). The sustained energy is Instagram.",
        "🚀 **IGNITION:** Prepare for launch, {name}. The ignition sequence is the **MSA CODE** (YouTube). The trajectory is on Instagram."
    ],
    "MSACODE_BUTTONS": [
        ("📺 FIND THE CODE", "📸 SEE THE RESULTS"),
        ("📺 WATCH THE VIDEO", "📸 JOIN THE INSIDERS"),
        ("📺 VIEW FULL BRIEFING", "📸 SEE DAILY UPDATES"),
        ("📺 ACCESS THE INTEL", "📸 ENTER THE NETWORK"),
        ("📺 OPEN THE SYSTEM", "📸 VERIFY YOUR ACCESS"),
        ("📺 WATCH IT NOW", "📸 CHECK THE PROOF"),
        ("📺 CLAIM THE ASSET", "📸 CONNECT WITH US"),
        ("📺 GET THE BLUEPRINT", "📸 JOIN THE COMMUNITY"),
        ("📺 LAUNCH THE PLAN", "📸 EXECUTE THE WORK"),
        ("📺 UNLOCK THE ARCHIVE", "📸 CONFIRM YOUR SPOT"),
        ("📺 SECURE YOUR ACCESS", "📸 VERIFY DEPLOYMENT"),
        ("📺 START YOUR MISSION", "📸 JOIN THE SQUAD"),
        ("📺 DECODE THE SYSTEM", "📸 REVIEW DAILY OPS"),
        ("📺 OPEN THE VAULT", "📸 ACCESS THE FLOOR"),
        ("📺 LEARN THE STRATEGY", "📸 SEE THE TACTICS"),
        ("📺 DOWNLOAD THE KEY", "📸 UPLOAD PROGRESS"),
        ("📺 ACTIVATE FULL PLAN", "📸 DEPLOY YOUR ASSET"),
        ("📺 WATCH FULL FOOTAGE", "📸 EXAMINE THE PROOF"),
        ("📺 ENTER THE SYSTEM", "📸 SEE THE REALITY"),
        ("📺 UNLOCK THE GATE", "📸 ACCESS THE PIPELINE"),
        ("📺 RETRIEVE THE PASS", "📸 CONFIRM YOUR ENTRY"),
        ("📺 CLAIM THE REWARD", "📸 JOIN THE FACTION"),
        ("📺 WATCH THE FULL SETUP", "📸 READ THE DAILY LOG"),
        ("📺 GET THE MASTER KEY", "📸 ENTER THE WORKSPACE"),
        ("📺 ACCESS MAIN SOURCE", "📸 JOIN THE CHANNEL"),
        ("📺 VIEW PRIMARY FEED", "📸 VERIFY YOUR STATUS"),
        ("📺 OPEN SECURE FILE", "📸 READ THE MEMO"),
        ("📺 GET ELITE CLEARANCE", "📸 JOIN THE ELITE LIST"),
        ("📺 UNLOCK YOUR ACCESS", "📸 GAIN INSIDER STATUS"),
        ("📺 VIEW ALL CODES", "📸 SEE THE FULL NETWORK"),
        ("📺 START FULL DOWNLOAD", "📸 INITIATE YOUR UPLOAD"),
        ("📺 GET THE FULL SCOOP", "📸 VERIFY YOUR RANK"),
        ("📺 ACCESS THE TERMINAL", "📸 JOIN THE SERVER"),
        ("📺 WATCH THE FULL PLAY", "📸 SEE THE METRICS"),
        ("📺 SECURE YOUR CODE", "📸 JOIN THE WINNING TEAM"),
        ("📺 ENTER THE NEW CODE", "📸 ENTER THE REAL WORLD"),
        ("📺 UNLOCK IT NOW", "📸 JOIN US NOW"),
        ("📺 ACCESS THE MASTER KEY", "📸 ACCESS THE CENTRAL HUB"),
        ("📺 VIEW THE ROADMAP", "📸 FIND THE CLEAR PATH"),
        ("📺 GET THE COORDINATES", "📸 JOIN THE EXACT LOCATION"),
        ("📺 START YOUR ENGINE", "📸 JOIN THE FAST TRACT"),
        ("📺 LOAD THE PROGRAM", "📸 RUN THE ACTIVE SYSTEM"),
        ("📺 EXECUTE THE CODE", "📸 CONFIRM THE CLEARANCE"),
        ("📺 ACCESS SECURE DATA", "📸 READ THE ACTIVE LOGS"),
        ("📺 GET YOUR CREDENTIALS", "📸 VERIFY YOUR PASSWORD"),
        ("📺 OPEN THE MAIN DOOR", "📸 ENTER THE LIVE ROOM"),
        ("📺 START THE SEQUENCE", "📸 JOIN THE OPERATIONS"),
        ("📺 UNLOCK YOUR POWER", "📸 CLAIM YOUR POSITION"),
        ("📺 ACCESS THE PAYOUT", "📸 RANK UP YOUR SYSTEM"),
        ("📺 TAKE THE FINAL STEP", "📸 COMPLETE THE PROCESS")
    ],
    "MSACODE_FOOTERS": [
        "🛡️ Clearance: VERIFIED | Status: ACTIVE",
        "👁️ System: ONLINE | User: {name}",
        "⚡ Connection: SECURE | Uplink: STABLE",
        "🔒 Access Level: FULL | User: {name}",
        "🕶️ Deployment: ACTIVE | Access: GRANTED",
        "🧬 Identity: CONFIRMED | Phase: EXECUTING",
        "📡 Signal: STRONG | Priority: HIGH",
        "🗝️ Asset: ALLOCATED | Session: SECURE",
        "🩸 Agreement: BOUND | Verification: COMPLETE",
        "🏛️ Network: PRIVATE | Entry: AUTHORIZED",
        " Phase: ACTIVE | Code: VALID",
        "🧪 Environment: SECURE | Test: PASSED",
        "🧹 System: CLEAN | Status: OPTIMAL",
        "🧗 Operations: SCALING | Trajectory: UP",
        "⚓ Infrastructure: SOLID | Ready: YES",
        "🥊 Market: COMPETITIVE | Position: SECURE",
        "🏁 Plan: EXECUTING | Operator: {name}",
        "🐺 Community: ACTIVE | Growth: ON",
        "🦅 View: CLEAR | Focus: SHARP",
        "🕯️ Progress: VISIBLE | Direction: SET",
        "🗡️ Strategy: SHARP | Execution: PRECISE",
        "🏆 Metrics: MET | Target: HIT",
        "👻 Operations: BACKEND | Noise: MINIMAL",
        "🚫 Distractions: ZERO | Focus: HIGH",
        "🔋 Systems: 100% | Capacity: MAX",
        "🤖 Automation: ACTIVE | Status: ONLINE",
        "💸 Asset: SECURE | Integrity: HIGH",
        "🏗️ Build: COMPLETE | Foundation: VERIFIED",
        "🧠 Mindset: FOCUSED | Vision: CLEAR",
        "🌪️ Momentum: BUILDING | Direction: FORWARD",
        "🌊 Trend: RIDING | Trajectory: SCALING",
        "🔥 Execution: RAPID | Progress: CONSTANT",
        "❄️ Processes: COLD | Logic: SOUND",
        "☁️ Infrastructure: SYNCED | Data: SECURE",
        "🌞 Launch: IMMINENT | Status: GO",
        "🌚 Coverage: COMPLETE | Operations: LIVE",
        "⭐ Trajectory: RISING | Performance: PEAK",
        "🌀 Engagement: HIGH | Pull: STRONG"
    ],
    "MSACODE_INVALID": [
        "❌ **INVALID:** That MSA CODE does not exist in the system, {name}. Stop guessing. Click below to retrieve the correct code.",
        "🚫 **ACCESS DENIED:** We checked the database, {name}. That MSA CODE is incorrect. You missed the information. Click below to watch the video again.",
        "⚠️ **WARNING:** Incorrect input detected, {name}. Do not guess the codes. Click below to retrieve the exact MSA CODE.",
        "🛑 **HALT:** You cannot bypass the system, {name}. There are no shortcuts. Click below to secure the real MSA CODE.",
        "📉 **FAILURE:** You missed the proper MSA CODE, {name}. It was displayed in the video. Click below and find the correct one.",
        "🔒 **LOCKED OUT:** Your access remains restricted, {name}. You supplied the wrong key. The real key is in the video. Click below.",
        "📵 **NO MATCH:** Your submitted MSA CODE is incorrect, {name}. We need accurate data. Click below to connect to the correct source.",
        "🧩 **INCOMPLETE:** You are trying to proceed without the correct data, {name}. Click below to get the exact code.",
        "📉 **ERROR 404:** MSA CODE not recognized, {name}. The correct strategy: Click below. Watch the video. Enter the exact code.",
        "👀 **NO ENTRY:** You are guessing blindly, {name}. The exact code is in the briefing. Click below to see it.",
        "🧱 **BLOCKED:** Your request was blocked, {name}. Enter the exact, correct MSA CODE to proceed. Click below to find it.",
        "🕸️ **STUCK:** You entered an incorrect code, {name}. Correct your input. Click below to do the work.",
        "⚖️ **VERDICT:** The system has ruled your MSA CODE: INVALID. Fix your input by clicking below, {name}.",
        "⏳ **TIME WASTED:** Guessing codes wastes your time, {name}. Stop. Click below, get the exact code, and proceed.",
        "🔌 **UNRECOGNIZED:** Your entry is not in our system, {name}. Click below to retrieve the recognized code.",
        "🔦 **NOT FOUND:** The code you entered was not found, {name}. It is visible in the video. Click below to locate it.",
        "🗑️ **REJECTED:** That MSA CODE data is incorrect, {name}. Only accurate codes are accepted. Click below to find it.",
        "🚩 **FLAGGED:** Your attempt was flagged as invalid, {name}. Adjust your input. Click below to find the correct details.",
        "📉 **DECLINED:** Your code submission was declined, {name}. Incorrect format or value. Click below to fetch the accurate code.",
        "🚪 **WRONG ENTRY:** That code does not open this stage, {name}. Click below to find the matching code.",
        "🔇 **NO RESPONSE:** The system rejected your input, {name}. Your MSA CODE is wrong. Click below to fetch the correct one.",
        "👻 **NON-EXISTENT:** You entered a code that doesn't exist, {name}. Click below to find the active, real MSA CODE.",
        "🌪️ **INCORRECT:** That MSA CODE is a mistake, {name}. It does not work. Click below to find the guaranteed code.",
        "🕸️ **VOIDED:** Your request was voided due to bad input, {name}. There is nothing here for that code. Click below.",
        "⚡ **MISMATCH:** The code you sent does not match our records, {name}. Fix your input. Click below to find the signal.",
        "🐛 **ERROR:** You submitted an invalid format, {name}. That MSA CODE is incorrect. Click below to correct it.",
        "🛑 **RESTRICTED:** Security protocol rejected your entry, {name}. MSA CODE unrecognized. Click below to resolve this.",
        "🧊 **PAUSED:** Your progress is paused due to an incorrect code, {name}. Click below to locate the correct code.",
        "🎭 **INVALID DATA:** The data provided is incorrect, {name}. Enter the verified code. Click below to find it.",
        "🕰️ **NO MATCH:** Your code was not found in the manifest, {name}. We require exact inputs. Click below to secure the exact code."
    ]
}


def parse_start_payload(payload: str):
    """
    Parse the start payload with strict validation and partial matching.
    Returns a dict with 'status' and 'data'.
    """
    if not payload:
        return {"status": "invalid", "data": None}

    # 1. Try Exact Match
    # Format: CODE_source_NAME (e.g., cGdBXAN9_ig_PF2)
    match = re.search(r"^(.+)_(ig|yt)_(.+)$", payload)
    if match:
        return {
            "status": "valid",
            "data": {
                "code": match.group(1),
                "source": match.group(2).lower(),
                "pdf_name": match.group(3)
            }
        }

    # 2. Try YT Code Prompt Match
    # Format: CODE_YTCODE (e.g., 80919449_YTCODE)
    match_yt = re.search(r"^(.+)_YTCODE$", payload)
    if match_yt:
        return {
            "status": "yt_code_prompt",
            "data": {
                "user_code": match_yt.group(1)
            }
        }
    
    # 3. Try IGCC Deep Link Match
    # Format: USERID_igcc_CCCODE (e.g. 84797415_igcc_CC1)
    match_igcc = re.search(r"^(.+)_igcc_(.+)$", payload)
    if match_igcc:
        return {
            "status": "igcc_deep_link",
            "data": {
                "user_id_ref": match_igcc.group(1),
                "cc_code": match_igcc.group(2)
            }
        }

    # 4. Try Partial/Broken Match (Source Detection)
    if "_ig_" in payload.lower():
        return {"status": "broken_ig", "data": None}
    
    if "_yt_" in payload.lower():
        return {"status": "broken_yt", "data": None}
        
    if "ytcode" in payload.lower():
        return {"status": "broken_yt_prompt", "data": None}

    return {"status": "invalid", "data": payload}


def generate_alphanumeric(length=8):
    """Generate random alphanumeric code"""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def generate_digits(length=8):
    """Generate random digit code"""
    return "".join(secrets.choice(string.digits) for _ in range(length))


async def ensure_ig_cc_code(content) -> dict:
    """Ensure IG content has start_code"""
    if not content.get("start_code"):
        code = generate_digits(8)
        col_ig_content.update_one({"_id": content["_id"]}, {"$set": {"start_code": code}})
        return dict({**content, "start_code": code})
    return dict(content)


async def show_access_denied_animation(message: types.Message, user_id: int, payload: str = "", expected: str = ""):
    """Reusable ACCESS DENIED animation and message"""
    # 🎬 ANIMATION: ACCESS DENIED
    msg = await message.answer("🚫")
    await asyncio.sleep(ANIM_MEDIUM)
    await msg.edit_text("🚫 **SYSTEM ALERT**", parse_mode=ParseMode.MARKDOWN)
    await asyncio.sleep(ANIM_SLOW)
    await msg.edit_text("🔒 **SECURITY BREACH DETECTED**", parse_mode=ParseMode.MARKDOWN)
    await asyncio.sleep(ANIM_SLOW)
    await safe_delete_message(msg)

    # Error message
    error_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📸 INSTAGRAM", url=INSTAGRAM_LINK)],
        [InlineKeyboardButton(text="📺 YOUTUBE", url=YOUTUBE_LINK)]
    ])
    await message.answer(
        "⚠️ **ACCESS DENIED: INVALID LINK**\n\n"
        "The link you provided is **unrecognized** by the Agent.\n"
        "Please obtain the **CORRECT LINK** from our official channels:\n\n"
        "📸 **Instagram**: For exclusive Deep Links.\n"
        "📺 **YouTube**: For Video Access.\n\n"
        "OR enter a valid **MSA CODE** manually.\n\n"
        "💬 Need help? Check vault announcements",
        reply_markup=error_kb,
        parse_mode=ParseMode.MARKDOWN
    )
    
    # Log security breach
    if payload and expected:
        logger.warning(f"SECURITY BREACH: User {user_id} tried payload '{payload}' but expected '{expected}'")
    else:
        logger.warning(f"SECURITY BREACH: User {user_id} tried invalid link")
