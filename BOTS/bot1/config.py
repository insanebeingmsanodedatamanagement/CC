"""Bot 1 module: `bot1.config`."""
from typing import Any
from aiogram import Bot
from aiogram import Dispatcher
from typing import Optional
from bot1.storage import MongoFSMStorage
from zoneinfo import ZoneInfo
import asyncio
from datetime import datetime
import hashlib
from dotenv import load_dotenv
import logging
import os
import sys
from datetime import timezone

if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')


try:
    from backup_manager import BackupManager # type: ignore
    bot_backup = BackupManager("bot1")
except ImportError:
    bot_backup = None


try:
    from backup_schedulers import weekly_backup_scheduler, monthly_export_scheduler # type: ignore
except ImportError:
    # backup_schedulers is an optional standalone module — not required for core bot operation
    weekly_backup_scheduler = None
    monthly_export_scheduler = None


_PRE_APP_ENV = os.getenv("APP_ENV", "").strip().lower()
_DEFAULT_ENV_FILE = "bot1.test.env" if _PRE_APP_ENV in ("test", "staging") else "bot1.env"
_ENV_FILE = os.getenv("BOT1_ENV_FILE", _DEFAULT_ENV_FILE)


load_dotenv(_ENV_FILE, override=(_PRE_APP_ENV not in ("test", "staging")))


APP_ENV = os.getenv("APP_ENV", "production").strip().lower()


IS_TEST_ENV = APP_ENV in ("test", "staging")


DISABLE_CROSS_BOT_ALERTS = os.getenv(
    "DISABLE_CROSS_BOT_ALERTS",
    "true" if IS_TEST_ENV else "false"
).strip().lower() == "true"


if not IS_TEST_ENV:
    load_dotenv(".env", override=False)
    load_dotenv("bot3.env", override=False)


BOT_3_TOKEN = os.getenv("BOT_3_TOKEN", "")


MASTER_ADMIN_ID = int(os.getenv("MASTER_ADMIN_ID", 0))


BOT_TOKEN = os.getenv("BOT_1_TOKEN")


OWNER_ID = int(os.getenv("OWNER_ID", 0))


MONGO_URI = os.getenv("MONGO_URI")


MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "MSANodeDB")  # MongoDB database name


BACKUP_MONGO_URI     = os.getenv("BACKUP_MONGO_URI")


BACKUP_MONGO_DB_NAME = os.getenv("BACKUP_MONGO_DB_NAME", "MSANodeBackups")


CHANNEL_ID = int(os.getenv("CHANNEL_ID", 0))           # Vault channel numeric ID


CHANNEL_LINK = os.getenv("CHANNEL_LINK")               # Telegram vault invite link


YOUTUBE_LINK = os.getenv("YOUTUBE_LINK", "")


INSTAGRAM_LINK = os.getenv("INSTAGRAM_LINK", "")


REVIEW_LOG_CHANNEL = int(os.getenv("REVIEW_LOG_CHANNEL", 0))   # Support ticket log channel


REVIEWS_CHANNEL = os.getenv("REVIEWS_CHANNEL", "@ibreviews09") # Public reviews channel


BOT_USERNAME_ENV = os.getenv("BOT_USERNAME", "").strip().lstrip("@")


BOT_FALLBACK_LINK = os.getenv("BOT_FALLBACK_LINK", "")


PORT = int(os.getenv("PORT", 8088))


_BOT_USERNAME: str = BOT_USERNAME_ENV  # pre-fill from env if provided


_RUNTIME_BOT_IDENTITY: dict[str, str] = {
    "username": _BOT_USERNAME,
    "fallback_link": BOT_FALLBACK_LINK,
}

def get_bot_link_username() -> str:
    """Returns the running bot's @username for deep-link construction."""
    return _RUNTIME_BOT_IDENTITY["username"] or "msanodebot"

def get_bot_fallback_link() -> str:
    """Returns the fallback URL shown when a DB record has no link."""
    return _RUNTIME_BOT_IDENTITY["fallback_link"]

def set_runtime_bot_identity(detected_username: str) -> str:
    """Populate runtime bot username & fallback URL after bot.get_me()."""
    uname = BOT_USERNAME_ENV or (detected_username or "").strip().lstrip("@")
    _RUNTIME_BOT_IDENTITY["username"] = uname
    if not _RUNTIME_BOT_IDENTITY["fallback_link"] and uname:
        _RUNTIME_BOT_IDENTITY["fallback_link"] = f"https://t.me/{uname}"
    return uname


def make_bot_link(payload: str) -> str:
    """Construct a web dashboard redirect link for the custom page middleman."""
    dash_url = os.getenv("DASHBOARD_URL", "https://cc-svu3.onrender.com")
    return f"{dash_url.rstrip('/')}/tg?start={payload}"


_WEBHOOK_BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")


_WEBHOOK_PATH = "/webhook/bot1"


_WEBHOOK_SECRET = (
    os.getenv("WEBHOOK_SECRET_TOKEN", "").strip()
    or hashlib.sha256((BOT_TOKEN or "msanode_bot1").encode("utf-8")).hexdigest()[:48]
)


_WEBHOOK_URL = f"{_WEBHOOK_BASE_URL}{_WEBHOOK_PATH}" if _WEBHOOK_BASE_URL else ""


_REQUIRED_ENV = {
    "BOT_1_TOKEN": BOT_TOKEN,
    "MONGO_URI": MONGO_URI,
    "OWNER_ID": os.getenv("OWNER_ID"),
    "CHANNEL_ID": os.getenv("CHANNEL_ID"),
    "CHANNEL_LINK": CHANNEL_LINK,
}


_missing = [k for k, v in _REQUIRED_ENV.items() if not v]


if _missing:
    print(f"ERROR: Missing required env vars: {', '.join(_missing)}")
    sys.exit(1)


# Inline URL buttons with an empty URL make Telegram reject the WHOLE message (content
# delivery included). Never let a missing social link break the bot — fall back safely.
if not YOUTUBE_LINK:
    YOUTUBE_LINK = CHANNEL_LINK
    print("WARNING: YOUTUBE_LINK not set — YouTube buttons fall back to CHANNEL_LINK")
if not INSTAGRAM_LINK:
    INSTAGRAM_LINK = CHANNEL_LINK
    print("WARNING: INSTAGRAM_LINK not set — Instagram buttons fall back to CHANNEL_LINK")


REPORT_TIMEZONE = os.getenv("REPORT_TIMEZONE", "Asia/Kolkata")  # Change via env var


try:
    TZ = ZoneInfo(REPORT_TIMEZONE)
except Exception:
    TZ = ZoneInfo("Asia/Kolkata")
    logging.warning(f"Invalid REPORT_TIMEZONE '{REPORT_TIMEZONE}', falling back to Asia/Kolkata")


def _escape_md(text: str) -> str:
    if not text:
        return ""
    escape_chars = ['_', '*', '[', ']', '`']
    for char in escape_chars:
        text = str(text).replace(char, f"\\{char}")
    return text


def now_local() -> datetime:
    """Return current time as a naive datetime in the configured local timezone."""
    return datetime.now(TZ).replace(tzinfo=None)


def now_utc() -> datetime:
    """Return current time as a timezone-aware UTC datetime (for MongoDB TTL fields)."""
    return datetime.now(timezone.utc)


def normalize_local_dt(val: Any) -> datetime | None:
    """Convert naive-local, aware-UTC, or ISO string datetime into naive local TZ datetime for safe comparison."""
    if val is None or val == "":
        return None
    if isinstance(val, str):
        # ISO strings may carry an offset ("Z" / "+00:00"): convert to local TZ, don't just drop it
        try:
            val = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
        except ValueError:
            return safe_parse_dt(val)
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            return val.astimezone(TZ).replace(tzinfo=None)
        return val
    return safe_parse_dt(val)


def safe_parse_dt(val: Any) -> datetime | None:
    """Parse string or datetime to a naive datetime object safely."""
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=None) if val.tzinfo else val
    if isinstance(val, str):
        val_clean = val.strip()
        if not val_clean:
            return None
        try:
            return datetime.fromisoformat(val_clean.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            pass
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(val_clean, fmt)
            except Exception:
                pass
    return None


def safe_format_date(val: Any, fmt: str = "%B %Y", default: str = "Recently") -> str:
    """Safely format a date whether it is datetime, ISO string, timestamp, or None."""
    dt = safe_parse_dt(val)
    if dt:
        try:
            return dt.strftime(fmt)
        except Exception:
            return default
    return default


REPORT_HOUR_AM = 8   # 8 AM


REPORT_MIN_AM = 40   # :40


REPORT_HOUR_PM = 20  # 8 PM


REPORT_MIN_PM = 40   # :40


ANIM_FAST = 0.08      # Snappy fast animations
ANIM_MEDIUM = 0.12    # Snappy medium animations
ANIM_SLOW = 0.18      # Snappy slow animations
ANIM_PAUSE = 0.12     # Snappy pause between sections
ANIM_DELAY = 0.25     # Brief pause before delete


DEAD_USER_CLEANUP_DAYS = 90


GHOST_USER_CLEANUP_DAYS = 180


user_processing: dict[int, str] = {}  # {user_id: "command_name"}


user_last_command: dict[int, float] = {}  # {user_id: timestamp}


COMMAND_COOLDOWN = 2.0  # seconds between commands (prevents Telegram FloodWait)


_WARNING_1_DURATION   = 60      # seconds


_WARNING_2_DURATION   = 180     # seconds (3 mins)


_WARNING_MAX          = 3       # 3 strikes = permanent auto-ban


_FREEZE_WINDOW        = 3.5     # sliding window (seconds)


_FREEZE_TRIGGER       = 4       # rapid taps within window needed to trip warning/freeze


_WARNING_DECAY_SECS   = 1800    # 30 min of clean behavior decays warning level


_NOTICE_THROTTLE_SECS = 4.0     # throttle active-freeze reminder notices to at most once per 4s


_freeze_tracker: dict[int, dict] = {}


_freeze_notice_tracker: dict[int, float] = {}  # throttle freeze notice spam per user


_SUPPORT_SECURITY_WINDOW_SECS = 24 * 3600


_SUPPORT_SECURITY_MAX_WARNINGS = 3


_SUPPORT_SECURITY_LOCK_SECS = 6 * 3600


_support_security_tracker: dict[int, dict] = {}


_COOLDOWN_REFRESH_INTERVAL_SECS = 5


_COOLDOWN_REFRESH_MAX_SECS = 30


_ticket_cooldown_live_tasks: dict[int, asyncio.Task] = {}


os.makedirs("logs", exist_ok=True)


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - [%(levelname)s] - %(name)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.path.join("logs", "bot1.log"), encoding="utf-8")
    ]
)


logger = logging.getLogger(__name__)


logging.getLogger("aiogram").setLevel(logging.WARNING)


logging.getLogger("aiogram.event").setLevel(logging.WARNING)


logging.getLogger("aiogram.dispatcher").setLevel(logging.WARNING)


logging.getLogger("aiogram.client").setLevel(logging.WARNING)


logging.getLogger("aiohttp").setLevel(logging.WARNING)


logging.getLogger("pymongo.client").setLevel(logging.CRITICAL)


logging.getLogger("pymongo.pool").setLevel(logging.CRITICAL)


logging.getLogger("pymongo.topology").setLevel(logging.CRITICAL)


bot = Bot(token=BOT_TOKEN)


# Session-level safety net: re-sends as plain text on "can't parse entities" and
# drops rejected message effects, so no outgoing message is ever silently lost.
from bot1.middlewares.telegram_safety import TelegramSafetyRequestMiddleware  # noqa: E402
bot.session.middleware(TelegramSafetyRequestMiddleware())


dp = Dispatcher(storage=MongoFSMStorage())


_BAN_CACHE_TTL_SECS = 15.0


_ban_cache: dict[int, tuple[float, Optional[dict]]] = {}


def invalidate_ban_cache(uid: Optional[int] = None) -> None:
    """Invalidate cached ban lookup for a single user or all users."""
    if uid is None:
        _ban_cache.clear()
    else:
        _ban_cache.pop(uid, None)


health_stats: dict[str, Any] = {
    "errors_caught": 0,
    "auto_healed": 0,
    "owner_notified": 0,
    "last_error": None,
    "last_error_msg": "",
    "bot_start_time": datetime.now(TZ),
    "db_reconnects": 0,
    "reports_sent": 0,
}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ✨ VERIFIED NATIVE TELEGRAM MESSAGE EFFECTS (Zero-lag, crash-safe)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
EFFECT_CONFETTI  = "5046509860389126442"  # 🎉 Vault join, Store purchase, Starter bonus
EFFECT_FIRE      = "5104841245755180586"  # 🔥 Referral credits earned, Milestone unlocked
EFFECT_HEARTS    = "5159385139981059251"  # ❤️ 4-5 star review thank-you
EFFECT_THUMBS_UP = "5107584321108051014"  # 👍 Ticket submitted, 1-3 star feedback


async def safe_send_with_effect(bot_obj, chat_id, text: str, *, effect_id: Optional[str] = None, **kwargs):
    """Send a Telegram message with a native full-screen effect, falling back cleanly if rejected."""
    if effect_id:
        try:
            return await bot_obj.send_message(chat_id, text, message_effect_id=effect_id, **kwargs)
        except Exception as e:
            if "EFFECT_ID_INVALID" in str(e) or "effect" in str(e).lower():
                logger.warning(f"Native effect {effect_id} rejected by Telegram ({e}); retrying cleanly without effect.")
            else:
                raise
    return await bot_obj.send_message(chat_id, text, **kwargs)


async def safe_answer_with_effect(message, text: str, *, effect_id: Optional[str] = None, **kwargs):
    """Answer a Telegram message with a native full-screen effect, falling back cleanly if rejected."""
    if effect_id:
        try:
            return await message.answer(text, message_effect_id=effect_id, **kwargs)
        except Exception as e:
            if "EFFECT_ID_INVALID" in str(e) or "effect" in str(e).lower():
                logger.warning(f"Native effect {effect_id} rejected by Telegram ({e}); retrying cleanly without effect.")
            else:
                raise
    return await message.answer(text, **kwargs)
