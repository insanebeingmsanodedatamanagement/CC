"""Bot 2 configuration, environment isolation (prod vs. test), timezone helpers, and bot/dp instances."""
import asyncio
import hashlib
import logging
import os
import sys
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramNetworkError, TelegramServerError
from dotenv import load_dotenv

from bot2.storage import MongoFSMStorage

# Fix Windows console encoding for emojis
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# Suppress noisy library output, keep our prints/logs
from logging.handlers import RotatingFileHandler  # noqa: E402

os.makedirs("logs", exist_ok=True)
logging.basicConfig(
    level=logging.WARNING,
    format="[BOT2] %(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        # Persistent, size-capped log (5 MB × 5) — Bot 2 previously kept no log history at all
        RotatingFileHandler(os.path.join("logs", "bot2.log"), maxBytes=5 * 1024 * 1024,
                            backupCount=5, encoding="utf-8"),
    ],
    force=True,
)
for _noisy in ("aiogram", "aiogram.event", "aiogram.dispatcher", "aiohttp", "asyncio"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
for _ultra_noisy in ("pymongo", "pymongo.client", "pymongo.pool", "pymongo.topology"):
    logging.getLogger(_ultra_noisy).setLevel(logging.CRITICAL)

logger = logging.getLogger("bot2")
logger.setLevel(logging.INFO)  # our own operational logs (backups, schedulers, broadcasts)

# ==========================================
# 🔐 ENVIRONMENT ISOLATION (PROD VS TEST)
# ==========================================
APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
_IS_TEST_ENV = APP_ENV in ("test", "staging")
_ENV_FILE = os.getenv("BOT2_ENV_FILE") or ("bot2.test.env" if _IS_TEST_ENV else "bot2.env")

if os.path.exists(_ENV_FILE):
    load_dotenv(_ENV_FILE, override=False)
elif not _IS_TEST_ENV:
    load_dotenv("bot2.env", override=False)

_IS_RENDER = bool(os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_URL"))
DISABLE_GDRIVE_IN_TEST = os.getenv("DISABLE_GDRIVE_IN_TEST", "true" if _IS_TEST_ENV else "false").strip().lower() in ("1", "true", "yes")
DISABLE_CROSS_BOT_ALERTS = os.getenv("DISABLE_CROSS_BOT_ALERTS", "true" if _IS_TEST_ENV else "false").strip().lower() in ("1", "true", "yes")

BOT_TOKEN = os.getenv("BOT_2_TOKEN", "")
BOT_1_TOKEN = os.getenv("BOT_1_TOKEN", "")
MASTER_ADMIN_ID = int(os.getenv("MASTER_ADMIN_ID", "0"))
OWNER_ID = int(os.getenv("OWNER_ID", str(MASTER_ADMIN_ID))) if os.getenv("OWNER_ID") else MASTER_ADMIN_ID
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
OWNER_TRANSFER_PW = os.getenv("OWNER_TRANSFER_PW", "")

# GDrive folder IDs
_BOT1_GDRIVE_FOLDER_ID = os.getenv("BOT1_GDRIVE_FOLDER_ID", "")
_BOT2_GDRIVE_FOLDER_ID = os.getenv("BOT2_GDRIVE_FOLDER_ID", "")
_BOT3_GDRIVE_FOLDER_ID = os.getenv("BOT3_GDRIVE_FOLDER_ID", "")
_GDRIVE_FOLDER_NAMES = {
    "bot1": "BOT 1 BACKUPS",
    "bot2": "BOT 2 BACKUPS",
    "bot3": "BOT 3 BACKUPS",
}

# In-memory set of master-admin IDs that have completed password auth this session
_admin_authenticated: set = set()

MONGO_URI = os.getenv("MONGO_URI", "")
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "MSANodeDB_Test" if _IS_TEST_ENV else "MSANodeDB")
BACKUP_MONGO_URI = os.getenv("BACKUP_MONGO_URI", "")
BACKUP_MONGO_DB_NAME = os.getenv("BACKUP_MONGO_DB_NAME", "MSANodeBackups_Test" if _IS_TEST_ENV else "MSANodeBackups")
REVIEW_LOG_CHANNEL = int(os.getenv("REVIEW_LOG_CHANNEL", "0"))
PORT = int(os.getenv("PORT", "8090"))

# ==========================================
# 🌐 WEBHOOK CONFIGURATION (NEVER EXPOSES BOT TOKEN!)
# ==========================================
_WEBHOOK_BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
_WEBHOOK_PATH = "/webhook/bot2"
_WEBHOOK_URL = f"{_WEBHOOK_BASE_URL}{_WEBHOOK_PATH}" if (_WEBHOOK_BASE_URL and _IS_RENDER) else ""
WEBHOOK_SECRET_TOKEN = (
    os.getenv("WEBHOOK_SECRET_TOKEN", "").strip()
    or hashlib.sha256(f"msanode_bot2_wh_{BOT_TOKEN}".encode("utf-8")).hexdigest()[:48]
)

# Validate critical config at startup
if not BOT_TOKEN:
    print("❌ FATAL: BOT_2_TOKEN not set in env")
    sys.exit(1)
if not BOT_1_TOKEN:
    print("❌ FATAL: BOT_1_TOKEN not set in env")
    sys.exit(1)
if not MASTER_ADMIN_ID:
    print("❌ FATAL: MASTER_ADMIN_ID not set in env")
    sys.exit(1)
if not MONGO_URI:
    print("❌ FATAL: MONGO_URI not set in env")
    sys.exit(1)

print(f"🔄 Initializing Bot 2 - Broadcast Management System (env={APP_ENV})")

# ==========================================
# 🕐 TIMEZONE & SAFE DATE PARSING UTILITIES
# ==========================================
_BOT2_TZ_STR = os.getenv("REPORT_TIMEZONE", "Asia/Kolkata")
try:
    _BOT2_TZ = ZoneInfo(_BOT2_TZ_STR)
except Exception:
    _BOT2_TZ = ZoneInfo("Asia/Kolkata")


def now_local() -> datetime:
    """Return current time as a naive datetime in the configured local timezone."""
    return datetime.now(_BOT2_TZ).replace(tzinfo=None)


def safe_parse_dt(val: Any) -> datetime | None:
    """Parse string or datetime to a naive LOCAL datetime safely (offsets are converted, not dropped)."""
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.astimezone(_BOT2_TZ).replace(tzinfo=None) if val.tzinfo else val
    if isinstance(val, str):
        val_clean = val.strip()
        if not val_clean:
            return None
        try:
            _dt = datetime.fromisoformat(val_clean.replace("Z", "+00:00"))
            return _dt.astimezone(_BOT2_TZ).replace(tzinfo=None) if _dt.tzinfo else _dt
        except Exception:
            pass
        for fmt in (
            "%Y-%m-%dT%H:%M:%S.%f",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ):
            try:
                return datetime.strptime(val_clean, fmt)
            except Exception:
                pass
    return None


def safe_format_date(val: Any, fmt: str = "%B %Y", default: str = "Recently") -> str:
    """Format any date/string/datetime safely without AttributeError crashes."""
    dt = safe_parse_dt(val)
    if dt:
        try:
            return dt.strftime(fmt)
        except Exception:
            return default
    return default


def format_datetime(dt: Any) -> str:
    """Format datetime to 12-hour AM/PM format in local timezone."""
    if not dt:
        return "N/A"
    res = safe_format_date(dt, "%b %d, %Y %I:%M %p", "")
    if res:
        return res
    if isinstance(dt, str):
        return dt
    return "N/A"


def _fmt_12h(dt_obj: Any) -> str:
    if not dt_obj:
        return "N/A"
    return safe_format_date(dt_obj, "%m/%d/%Y %I:%M %p", "N/A")


def _escape_md(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    for char in ("_", "*", "[", "]", "`"):
        out = out.replace(char, f"\\{char}")
    return out


async def retry_operation(operation, max_retries=3, base_delay=1.0, operation_name="operation"):
    """Retry an async operation with exponential backoff for network errors."""
    last_exception = None
    for attempt in range(max_retries):
        try:
            return await operation()
        except (TelegramNetworkError, TelegramServerError, aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as e:
            last_exception = e
            if attempt < max_retries - 1:
                delay = base_delay * (2 ** attempt)
                print(f"⚠️ {operation_name} failed (attempt {attempt + 1}/{max_retries}): {str(e)[:50]}...")
                await asyncio.sleep(delay)
            else:
                print(f"❌ {operation_name} failed after {max_retries} attempts: {str(e)}")
        except Exception as e:
            print(f"❌ {operation_name} failed with non-network error: {str(e)}")
            raise
    if last_exception is not None:
        raise last_exception
    raise RuntimeError(f"Operation {operation_name} aborted (0 retries)")


# ==========================================
# 🤖 BOT & DISPATCHER INSTANCES (MongoDB FSM!)
# ==========================================
bot = Bot(token=BOT_TOKEN)       # Bot 2 - Admin interface
bot_1 = Bot(token=BOT_1_TOKEN)   # Bot 1 - Message delivery

# Never lose a message to a formatting error: resend as plain text / without effect
from bot2.middlewares.telegram_safety import TelegramSafetyRequestMiddleware  # noqa: E402
bot.session.middleware(TelegramSafetyRequestMiddleware())
bot_1.session.middleware(TelegramSafetyRequestMiddleware())
dp = Dispatcher(storage=MongoFSMStorage())
