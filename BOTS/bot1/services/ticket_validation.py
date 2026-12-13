"""Bot 1 module: `bot1.services.ticket_validation`."""
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
import asyncio
import re
import time
from datetime import timedelta
from aiogram import types

from bot1.config import _COOLDOWN_REFRESH_INTERVAL_SECS, _COOLDOWN_REFRESH_MAX_SECS, _SUPPORT_SECURITY_LOCK_SECS, _SUPPORT_SECURITY_MAX_WARNINGS, _SUPPORT_SECURITY_WINDOW_SECS, _escape_md, _support_security_tracker, _ticket_cooldown_live_tasks, now_local, safe_format_date, safe_parse_dt
from bot1.database import col_support_tickets

_PROFANITY_CORE = {
    "fuck", "fucking", "fucked", "fucker", "fucks", "fuckin", "fuckoff",
    "shit", "shitting", "shitty", "bullshit", "horseshit", "shithead", "shitstorm",
    "bitch", "bitches", "bitchy", "son of a bitch",
    "asshole", "ass", "asses", "arsehole", "arse",
    "bastard", "bastards",
    "crap", "crappy",
    "piss", "pissed", "pissing",
    "dick", "dicks", "dickhead", "dickface",
    "cock", "cocks", "cocksucker", "cockhead",
    "pussy", "pussies",
    "slut", "sluts", "slutty",
    "whore", "whores", "whorish",
    "cunt", "cunts",
    "twat", "twats",
    "motherfucker", "motherfucking", "mf",
    "dipshit", "dumbass", "dumbfuck", "jackass", "numbnuts",
    "prick", "pricks",
    "douche", "douchebag", "douchebags",
    "wanker", "wankers", "tosser", "tossers",
    "skank", "skanky",
    "bimbo", "bimbos",
    "moron", "morons", "idiot", "idiots", "imbecile",
    "shitface", "shitbag", "cumshot", "cumface",
    "jerkoff", "jerk off", "jackoff", "jack off",
    "asshat", "asswipe", "assfuck",
    "fuckface", "fuckwit", "fuckhead", "fuckboy",
    "clusterfuck", "mindfuck",
    "dumbshit", "dumb shit", "holy shit",
}


_HATE_SPEECH = {
    "nigger", "nigga", "niggas", "niggers",
    "fag", "faggot", "faggots", "fags",
    "retard", "retarded", "retards",
    "spic", "spics", "wetback", "wetbacks",
    "chink", "chinks", "gook", "gooks",
    "kike", "kikes",
    "tranny", "trannies",
    "dyke", "dykes",
    "cracker", "crackers",
    "coon", "coons",
    "towelhead", "sandnigger",
    "zipperhead",
    "raghead",
    "beaner", "beaners",
    "gringo", "gringos",
    "honky", "honkies",
    "jap", "japs",
    "nazi", "nazis",
    "white trash",
}


_SEXUAL_CONTENT = {
    "porn", "porno", "pornography", "pornographic",
    "nude", "nudes", "nudity",
    "naked", "nakedpics",
    "xxx", "x-rated",
    "dildo", "dildos",
    "vibrator", "vibrators",
    "blowjob", "blow job", "handjob", "hand job",
    "cumming", "cum", "cumslut",
    "orgasm", "orgasms",
    "masturbate", "masturbation", "masturbating",
    "erection", "erotic",
    "hentai",
    "onlyfans", "only fans",
    "sexting", "sext",
    "stripclub", "strip club",
    "hooker", "hookers", "escort", "prostitute", "prostitution",
}


_THREATS = {
    "kill yourself", "kys", "go kill yourself",
    "kill you", "i will kill", "gonna kill", "going to kill",
    "i will hurt", "gonna hurt", "going to hurt",
    "beat you up", "beat your ass",
    "shoot you", "stab you", "i will stab",
    "bomb", "bombing", "blow up", "blowing up",
    "die", "you should die", "hope you die",
    "suicide", "hang yourself", "slit your wrists",
    "murder", "murdering", "gonna murder",
    "attack you", "come for you", "find you",
    "i know where you live", "dox you", "doxxed",
    "ddos", "hack you", "hacking you",
}


_SCAM_PATTERNS = {
    "free money", "free cash", "free bitcoin", "free crypto",
    "click here", "click this link", "click the link",
    "bit.ly", "tinyurl", "shorturl", "is.gd", "t.co/",
    "get rich", "get rich quick", "earn money fast",
    "make money fast", "make $", "make dollars",
    "investment opportunity", "guaranteed profit", "guaranteed returns",
    "binary options", "forex signals", "crypto signals",
    "send me money", "send me btc", "send bitcoin",
    "wire transfer", "western union", "moneygram",
    "nigerian prince", "lottery winner", "you've won",
    "claim your prize", "congratulations you won",
    "account suspended", "verify your account now",
    "your account will be deleted",
    "whatsapp me", "telegram me at", "contact me on",
    "100% safe", "100% legit", "zero risk",
    "passive income", "work from home earn",
    "mlm", "pyramid scheme", "ponzi",
    "cheap followers", "buy followers", "buy likes",
}


_LEET_NORMALIZED = {
    # These are canonical forms; normalizer converts leet → plain before matching
    "fuck", "shit", "bitch", "ass", "dick", "cock", "cunt", "piss",
    "nigger", "nigga", "faggot", "retard",
    "porn", "sex", "nude",
}


BAD_WORDS: set[str] = (
    _PROFANITY_CORE
    | _HATE_SPEECH
    | _SEXUAL_CONTENT
    | _THREATS
    | _SCAM_PATTERNS
)


_LEET_MAP = str.maketrans({
    '4': 'a', '@': 'a', 'á': 'a', 'à': 'a', 'ä': 'a', 'â': 'a',
    '3': 'e', 'é': 'e', 'è': 'e', 'ë': 'e',
    '1': 'i', '!': 'i', 'í': 'i', 'ì': 'i', 'î': 'i',
    '0': 'o', 'ó': 'o', 'ò': 'o', 'ö': 'o', 'ô': 'o',
    '5': 's', '$': 's',
    '7': 't', '+': 't',
    '6': 'g',
    '8': 'b',
    '9': 'p',
    'ú': 'u', 'ù': 'u', 'ü': 'u', 'û': 'u',
    'ç': 'c',
    'ñ': 'n',
    'ý': 'y',
    'ß': 'ss',
    # Zero-width / invisible chars
    '\u200b': '', '\u200c': '', '\u200d': '', '\ufeff': '',
    # Common obfuscation
    '|': 'i', '(': 'c',
})


def _normalize(text: str) -> str:
    """Normalize text: lowercase, leet decode, collapse repeated chars, strip spaces between letters."""
    t = text.lower()
    t = t.translate(_LEET_MAP)
    # Remove zero-width spaces and soft hyphens
    t = re.sub(r'[\u00ad\u200b-\u200d\ufeff]', '', t)
    # Collapse 3+ repeated same characters → 2 (catches "fuuuuck" → "fuuck" → still matches "fuck")
    t = re.sub(r'(.)\1{2,}', r'\1\1', t)
    # Remove spaces/dots/dashes used to obfuscate (f.u.c.k, f-u-c-k, f u c k)
    t_nospace = re.sub(r'(?<=[a-z])[\s.\-_*#]{1,3}(?=[a-z])', '', t)
    return t_nospace


MAX_TICKET_LENGTH = 4000


MIN_TICKET_LENGTH = 20  # Raised: 10 chars is too little to be a real support message


def contains_profanity(text: str) -> tuple[bool, list[str]]:
    """
    Multi-layer profanity check:
    1. Direct match on original lowercase
    2. Leet/unicode-normalized match
    3. Phrase-level match (for multi-word patterns like "kill yourself")

    Returns (has_profanity: bool, found_terms: list)
    """
    original_lower = text.lower()
    normalized = _normalize(text)
    found = []

    for term in BAD_WORDS:
        term_lower = term.lower()
        term_norm  = _normalize(term)

        # Multi-word phrases: substring match (no word boundary needed)
        if " " in term_lower:
            if term_lower in original_lower or term_norm in normalized:
                found.append(term)
            continue

        # Single words: word-boundary match on both original and normalized
        pattern_orig = r'(?<![a-z])' + re.escape(term_lower) + r'(?![a-z])'
        pattern_norm = r'(?<![a-z])' + re.escape(term_norm)  + r'(?![a-z])'

        if re.search(pattern_orig, original_lower):
            found.append(term)
        elif re.search(pattern_norm, normalized):
            found.append(term)

    # Deduplicate while preserving order
    seen: set[str] = set()
    deduped = []
    for w in found:
        if w not in seen:
            seen.add(w)
            deduped.append(w)

    return (len(deduped) > 0, deduped)


def is_spam_or_gibberish(text: str) -> tuple[bool, str]:
    """
    Multi-signal spam and gibberish detector.
    Returns (is_spam: bool, reason: str)
    """
    stripped = text.strip()
    words = stripped.split()
    total_chars = len(stripped)

    # --- 1. Excessive repeated characters (aaaaaaa, !!!!!, hahahahaha) ---
    if re.search(r'(.)\1{5,}', stripped):
        return (True, "Excessive repeated characters — looks like spam")

    # --- 2. Entire message is a single repeated word ---
    if len(words) >= 4:
        unique_words = set(w.lower() for w in words)
        if len(unique_words) == 1:
            return (True, "Single word repeated over and over")

    # --- 3. Excessive ALL-CAPS (>65% uppercase, ignoring spaces/punctuation) ---
    if total_chars > 10:
        letters = [c for c in stripped if c.isalpha()]
        if letters:
            caps_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
            if caps_ratio > 0.65:
                return (True, "Excessive caps — please write normally")

    # --- 4. Excessive special characters (>35%) ---
    if total_chars > 0:
        special = sum(1 for c in stripped if not c.isalnum() and not c.isspace())
        if special / total_chars > 0.35:
            return (True, "Too many special characters")

    # --- 5. Excessive emojis (>40% of characters are emoji/non-BMP) ---
    if total_chars > 0:
        emoji_chars = sum(1 for c in stripped if ord(c) > 0x1F000)
        if emoji_chars / total_chars > 0.40:
            return (True, "Too many emojis — describe your issue in words")

    # --- 6. Very short words dominate (random noise: "lol ok hi ya oh") ---
    if len(words) > 6:
        short = [w for w in words if len(w.strip('.,!?')) <= 3]
        if len(short) / len(words) > 0.75:
            return (True, "Message is mostly very short/meaningless words")

    # --- 7. Keyboard mashing patterns ---
    keyboard_rows = [
        "qwertyuiop", "asdfghjkl", "zxcvbnm",
        "qazwsx", "wsxedc", "edcrfv", "rfvtgb", "tgbyhn", "yhnujm",
        "1234567890", "0987654321",
        "qwerty", "azerty", "dvorak",
    ]
    t_nospace = stripped.lower().replace(" ", "")
    for kp in keyboard_rows:
        if len(kp) >= 6 and (kp in t_nospace or "".join(reversed(kp)) in t_nospace):
            return (True, "Keyboard mashing detected")

    # --- 8. No vowels in a long stretch (pure consonant gibberish: "jksdfjkl") ---
    # Check each word individually so real abbreviations (e.g. "lol") don't trigger
    if total_chars > 20:
        long_words = [w for w in words if len(w) > 6]
        for w in long_words:
            w_alpha = re.sub(r'[^a-z]', '', w.lower())
            if len(w_alpha) > 6:
                vowels = sum(1 for c in w_alpha if c in 'aeiou')
                if vowels == 0:
                    return (True, f"Gibberish word detected: '{w}'")

    # --- 9. URL/link injection (phishing, external links not from Telegram) ---
    url_pattern = re.compile(
        r'(https?://|www\.)'                          # http(s):// or www.
        r'(?!t\.me|telegram\.(me|org|dog))'           # exclude Telegram itself
        r'[^\s]{4,}',
        re.IGNORECASE
    )
    if url_pattern.search(stripped):
        return (True, "External links are not allowed in support messages")

    # --- 10. Phone number injection (scam bait: share your number privately) ---
    phone_pattern = re.compile(
        r'(\+?[0-9]{1,3}[\s\-.]?)?'                  # optional country code
        r'(\(?\d{3}\)?[\s\-.]?)'                      # area code
        r'\d{3}[\s\-.]?\d{4,}',                       # local number
        re.IGNORECASE
    )
    if phone_pattern.search(stripped):
        return (True, "Phone numbers are not allowed in support messages")

    # --- 11. Email injection ---
    email_pattern = re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}')
    if email_pattern.search(stripped):
        return (True, "Email addresses are not allowed in support messages")

    # --- 12. Excessive number blocks (card numbers, account numbers) ---
    # 12+ consecutive digits → likely a card/account number
    if re.search(r'\d{12,}', stripped.replace(' ', '').replace('-', '')):
        return (True, "Long number sequences are not allowed — do not share financial data")

    # --- 13. Completely non-meaningful (only punctuation/numbers, no real words) ---
    alpha_chars = sum(1 for c in stripped if c.isalpha())
    if total_chars > 10 and alpha_chars / total_chars < 0.25:
        return (True, "Message has almost no readable text")

    return (False, "")


TICKET_COOLDOWN_HOURS = 24# User must wait 24 hours between ticket submissions


def _format_hms(total_seconds: int) -> str:
    """Format seconds as Hh Mm Ss for premium cooldown/readability messages."""
    total_seconds = max(0, int(total_seconds))
    h = total_seconds // 3600
    m = (total_seconds % 3600) // 60
    s = total_seconds % 60
    return f"{h}h {m}m {s}s"


def _build_remaining_bar(remaining_seconds: int, total_seconds: int, width: int = 20) -> tuple[str, float]:
    """Build a decreasing progress bar based on remaining time."""
    if total_seconds <= 0:
        return ("▱" * width, 0.0)
    ratio = max(0.0, min(1.0, remaining_seconds / total_seconds))
    filled = int(round(ratio * width))
    filled = max(0, min(width, filled))
    return ("▰" * filled + "▱" * (width - filled), ratio * 100)


def _support_lock_key(user_id: int) -> dict:
    return {"type": "security_lock", "user_id": user_id}


def _get_support_lock_remaining(user_id: int) -> int:
    """Return active support lock remaining seconds (0 = no lock).
    Checks in-memory cache first, then MongoDB for persistence across restarts.
    This means the lock survives: bot restarts, user leaving vault, rejoining.
    """
    now_ts = int(time.time())

    # Fast path: in-memory cache
    cached = _support_security_tracker.get(user_id)
    if cached and cached.get("lock_until", 0) > now_ts:
        return max(0, int(cached["lock_until"]) - now_ts)

    # DB fallback — authoritative source
    try:
        doc = col_support_tickets.find_one(_support_lock_key(user_id))
        if doc:
            lock_until = int(doc.get("lock_until", 0))
            warnings   = int(doc.get("warnings", 0))
            window_start = int(doc.get("window_start", 0))
            # Sync back into in-memory cache
            _support_security_tracker[user_id] = {
                "lock_until":   lock_until,
                "warnings":     warnings,
                "window_start": window_start,
            }
            return max(0, lock_until - now_ts)
    except Exception:
        pass

    return 0


def _register_support_violation(user_id: int) -> tuple[int, int, bool]:
    """Register a support abuse violation.
    Persists lock state to MongoDB so it survives bot restarts and vault leave/rejoin.
    Returns: (warning_count, lock_remaining_seconds, lock_triggered_now)
    """
    now_ts = int(time.time())

    # Load from DB first (authoritative)
    state: dict = {"window_start": now_ts, "warnings": 0, "lock_until": 0}
    try:
        doc = col_support_tickets.find_one(_support_lock_key(user_id))
        if doc:
            state = {
                "window_start": int(doc.get("window_start", now_ts)),
                "warnings":     int(doc.get("warnings", 0)),
                "lock_until":   int(doc.get("lock_until", 0)),
            }
    except Exception:
        # DB unavailable — fall back to in-memory cache
        state = _support_security_tracker.get(user_id, state)

    # Reset rolling window if it has expired
    if now_ts - state.get("window_start", now_ts) > _SUPPORT_SECURITY_WINDOW_SECS:
        state["window_start"] = now_ts
        state["warnings"] = 0

    # If already locked, return stable lock state
    active_lock = max(0, int(state.get("lock_until", 0)) - now_ts)
    if active_lock > 0:
        _support_security_tracker[user_id] = state
        return (int(state.get("warnings", 0)), active_lock, False)

    # Increment warning count
    warnings = int(state.get("warnings", 0)) + 1
    state["warnings"] = warnings
    lock_triggered = False

    if warnings >= _SUPPORT_SECURITY_MAX_WARNINGS:
        state["lock_until"] = now_ts + _SUPPORT_SECURITY_LOCK_SECS
        state["warnings"] = 0
        lock_triggered = True

    # Persist to MongoDB — this is what survives restarts and vault exits
    try:
        col_support_tickets.update_one(
            _support_lock_key(user_id),
            {"$set": {
                "type":         "security_lock",
                "user_id":      user_id,
                "window_start": state["window_start"],
                "warnings":     state["warnings"],
                "lock_until":   state["lock_until"],
                "updated_at":   now_ts,
            }},
            upsert=True,
        )
    except Exception:
        pass  # If DB write fails, in-memory state still works for this session

    # Sync in-memory cache
    _support_security_tracker[user_id] = state
    lock_remaining = max(0, int(state.get("lock_until", 0)) - now_ts)
    return (warnings, lock_remaining, lock_triggered)


def _build_support_security_notice(user_name: str, reason: str, warning_count: int, lock_remaining: int = 0) -> str:
    """Premium security warning/lock notice for support abuse detection."""
    if lock_remaining > 0:
        bar, pct = _build_remaining_bar(lock_remaining, _SUPPORT_SECURITY_LOCK_SECS)
        return (
            f"🛡️ **SUPPORT SECURITY LOCK ENABLED**\n\n"
            f"**{_escape_md(user_name)}**, repeated unsafe/spam submissions were detected.\n\n"
            f"**Latest reason:** {reason}\n"
            f"⏳ **Lock remaining:** {_format_hms(lock_remaining)}\n"
            f"📉 **Lock cooldown bar:** `{bar}` ({pct:.1f}% remaining)\n\n"
            "Please return with a clean, professional issue report after the lock expires."
        )

    return (
        f"⚠️ **SECURITY WARNING ({warning_count}/{_SUPPORT_SECURITY_MAX_WARNINGS})**\n\n"
        f"**{_escape_md(user_name)}**, your submission violated support safety policy.\n"
        f"**Reason:** {reason}\n\n"
        f"Please send only relevant, professional support details.\n"
        "Repeated violations can temporarily lock ticket submissions."
    )


def _detect_nsfw_caption_terms(text: str) -> list[str]:
    """Return matched NSFW terms from text/caption (for media protection)."""
    if not text:
        return []
    normalized = _normalize(text)
    nsfw_terms = {
        "nude", "nudes", "nudity", "naked", "porn", "porno", "pornography", "xxx",
        "sex", "sexual", "explicit", "blowjob", "handjob", "hentai", "onlyfans",
        "boobs", "breasts", "nipples", "dick", "cock", "pussy", "cum", "sexting",
    }
    found = []
    for term in nsfw_terms:
        if _normalize(term) in normalized:
            found.append(term)
    # Deduplicate in insertion order
    dedup = []
    seen = set()
    for term in found:
        if term not in seen:
            seen.add(term)
            dedup.append(term)
    return dedup


def check_ticket_rate_limit(user_id: int, user_name: str = "You") -> tuple[bool, str]:
    """
    Returns (allowed: bool, error_msg: str).
    DB-backed: queries the support_tickets collection for the user's last submission.
    This survives bot restarts and is accurate even across multiple instances.
    """
    now = now_local()
    cutoff = now - timedelta(hours=TICKET_COOLDOWN_HOURS)

    # Find the most recently SUBMITTED ticket by this user
    # (exclude security_lock records — they are not real ticket submissions)
    last_ticket = col_support_tickets.find_one(
        {
            "user_id": user_id,
            "status": {"$in": ["open", "resolved", "archived"]},
            "type":   {"$ne": "security_lock"},
        },
        sort=[("created_at", -1)]
    )

    if last_ticket:
        last_at = safe_parse_dt(last_ticket.get("created_at"))
        if last_at and last_at > cutoff:
            remaining = timedelta(hours=TICKET_COOLDOWN_HOURS) - (now - last_at)
            remaining_secs = max(0, int(remaining.total_seconds()))
            unlock_dt = last_at + timedelta(hours=TICKET_COOLDOWN_HOURS)
            unlock_at = safe_format_date(unlock_dt, "%I:%M:%S %p", "Soon")
            cooldown_total_secs = TICKET_COOLDOWN_HOURS * 3600
            bar, pct = _build_remaining_bar(remaining_secs, cooldown_total_secs)
            return (False,
                f"⏳ **COOLDOWN ACTIVE**\n\n"
                f"**{_escape_md(user_name)}**, you already submitted a support ticket recently.\n\n"
                f"⏰ **Live time remaining:** {_format_hms(remaining_secs)}\n"
                f"🔓 **Unlocks at:** {unlock_at}\n\n"
                f"📉 **Live cooldown bar:** `{bar}` ({pct:.2f}% remaining)\n"
                f"🕒 _Server-time based and recalculated on every submission attempt._\n\n"
                f"_One ticket per {TICKET_COOLDOWN_HOURS} hours keeps our support queue manageable.\n"
                "You will be able to submit a new ticket once this period ends._"
            )

    return (True, "")


async def _cooldown_refresh_runner(msg: types.Message, user_id: int, user_name: str, seconds: int):
    """Background runner for cooldown live refresh with low API call rate."""
    refresh_every = max(2, _COOLDOWN_REFRESH_INTERVAL_SECS)
    loops = max(1, seconds // refresh_every)

    for _ in range(loops):
        await asyncio.sleep(refresh_every)
        allowed, refreshed = check_ticket_rate_limit(user_id, user_name)
        if allowed:
            try:
                await msg.edit_text(
                    "✅ **COOLDOWN COMPLETE**\n\n"
                    "Your support cooldown has ended.\n"
                    "You can now submit a new ticket.",
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception:
                pass
            return
        try:
            await msg.edit_text(refreshed, parse_mode=ParseMode.MARKDOWN)
        except TelegramRetryAfter as e:
            await asyncio.sleep(max(1, int(e.retry_after)))
        except Exception:
            # Message may be unchanged/deleted; stop this runner quietly.
            return


async def _live_refresh_ticket_cooldown(msg: types.Message, user_id: int, user_name: str, seconds: int = 20):
    """Schedule one low-frequency live cooldown refresh task per user."""
    existing = _ticket_cooldown_live_tasks.get(user_id)
    if existing and not existing.done():
        return

    seconds = max(_COOLDOWN_REFRESH_INTERVAL_SECS, min(seconds, _COOLDOWN_REFRESH_MAX_SECS))
    task = asyncio.create_task(
        _cooldown_refresh_runner(msg, user_id, user_name, seconds),
        name=f"cooldown_live_{user_id}"
    )
    _ticket_cooldown_live_tasks[user_id] = task

    def _cleanup(_):
        cur = _ticket_cooldown_live_tasks.get(user_id)
        if cur is task:
            _ticket_cooldown_live_tasks.pop(user_id, None)

    task.add_done_callback(_cleanup)


def record_ticket_submission(user_id: int):
    """No-op — submission is recorded directly in the tickets collection (DB-backed)."""
    pass


def validate_ticket_content(text: str, user_name: str = "User") -> tuple[bool, str]:
    """
    Full multi-layer ticket content validation.
    Order: length → profanity → spam/gibberish
    Returns (is_valid: bool, rejection_message: str)
    """
    # 1. Length checks
    if len(text) < MIN_TICKET_LENGTH:
        return (False,
            f"⚠️ **MESSAGE TOO SHORT**\n\n"
            f"{user_name}, please describe your issue in more detail.\n\n"
            f"• Minimum: **{MIN_TICKET_LENGTH} characters**\n"
            f"• Your message: **{len(text)} characters**\n\n"
            "_Include what happened, when it happened, and what you need help with._"
        )

    if len(text) > MAX_TICKET_LENGTH:
        return (False,
            f"⚠️ **MESSAGE TOO LONG**\n\n"
            f"{user_name}, your message is too long.\n\n"
            f"• Maximum: **{MAX_TICKET_LENGTH} characters**\n"
            f"• Your message: **{len(text)} characters**\n\n"
            "_Please shorten your message and focus on the key issue._"
        )

    # 2. Profanity / hate speech / threat check
    has_profanity, found_terms = contains_profanity(text)
    if has_profanity:
        # Censor found terms to not expose the full list in messages
        _ = ", ".join([f"`{'*' * len(found_terms[i])}`" for i in range(min(3, len(found_terms)))])
        return (False,
            f"🚫 **INAPPROPRIATE CONTENT DETECTED**\n\n"
            f"{user_name}, your message was blocked by our content filter.\n\n"
            f"**Reason:** Offensive, hateful, or threatening language detected.\n\n"
            f"⚠️ Please rewrite your message respectfully.\n\n"
            "_Repeated violations may result in your support access being restricted._"
        )

    # 3. Spam / gibberish / injection check
    is_spam, reason = is_spam_or_gibberish(text)
    if is_spam:
        return (False,
            f"🚫 **MESSAGE REJECTED**\n\n"
            f"{user_name}, your message was flagged as invalid.\n\n"
            f"**Reason:** {reason}\n\n"
            f"⚠️ Please write a clear, genuine description of your issue.\n\n"
            "_Our system requires real, readable support messages._"
        )

    return (True, "")
