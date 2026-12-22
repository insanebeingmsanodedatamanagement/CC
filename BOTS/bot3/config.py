"""Bot 3 configuration, prod vs. test isolation, logging, timezone helpers, and bot/dp instances."""
import hashlib
import logging
import os
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from dotenv import load_dotenv

from bot3.storage import MongoFSMStorage

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ==========================================
# 🔐 ENVIRONMENT ISOLATION (PROD VS TEST)
# ==========================================
APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
_IS_TEST_ENV = APP_ENV in ("test", "staging")
_ENV_FILE = os.getenv("BOT3_ENV_FILE") or ("bot3.test.env" if _IS_TEST_ENV else "bot3.env")
ACTIVE_ENV_FILE = _ENV_FILE

if os.path.exists(_ENV_FILE):
    load_dotenv(_ENV_FILE, override=False)
elif not _IS_TEST_ENV:
    load_dotenv("bot3.env", override=False)

_IS_RENDER = os.environ.get("RENDER", "").lower() in ("true", "1", "yes")
DISABLE_GDRIVE_IN_TEST = os.getenv("DISABLE_GDRIVE_IN_TEST", "true" if _IS_TEST_ENV else "false").strip().lower() in ("1", "true", "yes")
DISABLE_CROSS_BOT_ALERTS = os.getenv("DISABLE_CROSS_BOT_ALERTS", "true" if _IS_TEST_ENV else "false").strip().lower() in ("1", "true", "yes")

BOT_TOKEN = os.environ.get("BOT_3_TOKEN") or os.environ.get("BOT_TOKEN", "")
BOT_1_TOKEN = os.environ.get("BOT_1_TOKEN", "")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
MONGO_URI = os.environ.get("MONGO_URI", "")
MASTER_ADMIN_ID = int(os.environ.get("MASTER_ADMIN_ID", "0"))
OWNER_ID = int(os.environ.get("OWNER_ID", "0")) or MASTER_ADMIN_ID

MONGO_DB_NAME = os.environ.get("MONGO_DB_NAME", "MSANodeDB_Test" if _IS_TEST_ENV else "MSANodeDB")
BACKUP_MONGO_URI = os.environ.get("BACKUP_MONGO_URI", "")
BACKUP_MONGO_DB_NAME = os.environ.get("BACKUP_MONGO_DB_NAME", "MSANodeBackups_Test" if _IS_TEST_ENV else "MSANodeBackups")
MONGO_MAX_POOL_SIZE = int(os.environ.get("MONGO_MAX_POOL_SIZE", "100"))
MONGO_MIN_POOL_SIZE = int(os.environ.get("MONGO_MIN_POOL_SIZE", "10"))
MONGO_CONNECT_TIMEOUT_MS = int(os.environ.get("MONGO_CONNECT_TIMEOUT_MS", "10000"))
ALLOW_DB_FINGERPRINT_CHANGE = os.environ.get("ALLOW_DB_FINGERPRINT_CHANGE", "true" if _IS_TEST_ENV else "false").lower() == "true"

# Security Configuration
RATE_LIMIT_SPAM_THRESHOLD = int(os.environ.get("RATE_LIMIT_SPAM_THRESHOLD", "10"))
RATE_LIMIT_SPAM_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_SPAM_WINDOW_SECONDS", "30"))
OWNER_PASSWORD = os.environ.get("OWNER_PASSWORD", "change_this_password_immediately")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
_admin_authenticated: set = set()

# Auto-Healer, Daily Reports, State Persistence & Monitoring
HEALTH_CHECK_INTERVAL = int(os.environ.get("HEALTH_CHECK_INTERVAL_SECONDS", "60"))
HEALTH_CHECK_CRITICAL_THRESHOLD = int(os.environ.get("HEALTH_CHECK_CRITICAL_THRESHOLD", "3"))
ERROR_NOTIFICATION_ENABLED = os.environ.get("ERROR_NOTIFICATION_ENABLED", "true").lower() == "true"
CRITICAL_ERROR_NOTIFY_IMMEDIATELY = os.environ.get("CRITICAL_ERROR_NOTIFY_IMMEDIATELY", "true").lower() == "true"

DAILY_REPORT_ENABLED = os.environ.get("DAILY_REPORT_ENABLED", "true").lower() == "true"
DAILY_REPORT_TIME_1 = os.environ.get("DAILY_REPORT_TIME_1", "08:40")
DAILY_REPORT_TIME_2 = os.environ.get("DAILY_REPORT_TIME_2", "20:40")
DAILY_REPORT_TIMEZONE = os.environ.get("DAILY_REPORT_TIMEZONE", os.environ.get("REPORT_TIMEZONE", "Asia/Kolkata"))

STATE_BACKUP_ENABLED = os.environ.get("STATE_BACKUP_ENABLED", "true").lower() == "true"
STATE_BACKUP_INTERVAL_MINUTES = int(os.environ.get("STATE_BACKUP_INTERVAL_MINUTES", "5"))
STATE_BACKUP_LOCATION = os.environ.get("STATE_BACKUP_LOCATION", "./backups/state")
AUTO_RESUME_ON_STARTUP = os.environ.get("AUTO_RESUME_ON_STARTUP", "true").lower() == "true"

TRACK_MEMORY_USAGE = os.environ.get("TRACK_MEMORY_USAGE", "true").lower() == "true"
TRACK_CPU_USAGE = os.environ.get("TRACK_CPU_USAGE", "true").lower() == "true"
ALERT_HIGH_MEMORY_MB = int(os.environ.get("ALERT_HIGH_MEMORY_MB", "500"))
ALERT_HIGH_CPU_PERCENT = int(os.environ.get("ALERT_HIGH_CPU_PERCENT", "80"))

# ==========================================
# 🌐 WEBHOOK CONFIGURATION (NEVER EXPOSES BOT TOKEN!)
# ==========================================
_WEBHOOK_BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/") if _IS_RENDER else ""
_WEBHOOK_PATH = "/webhook/bot3"
_WEBHOOK_URL = f"{_WEBHOOK_BASE_URL}{_WEBHOOK_PATH}" if _WEBHOOK_BASE_URL else ""
WEBHOOK_SECRET_TOKEN = (
    os.getenv("WEBHOOK_SECRET_TOKEN", "").strip()
    or hashlib.sha256(f"msanode_bot3_wh_{BOT_TOKEN}".encode("utf-8")).hexdigest()[:48]
)

health_server_runner = None

if not BOT_TOKEN:
    print("❌ FATAL: BOT_3_TOKEN not set in env")
    sys.exit(1)
if not MONGO_URI:
    print("❌ FATAL: MONGO_URI not set in env")
    sys.exit(1)

# ==========================================
# 📝 LOGGING SETUP
# ==========================================
os.makedirs("logs", exist_ok=True)
main_handler = RotatingFileHandler("logs/bot3.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
main_handler.setLevel(logging.INFO)
error_handler = RotatingFileHandler("logs/bot3_errors.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
error_handler.setLevel(logging.ERROR)
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(logging.INFO)
formatter = logging.Formatter(
    "%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s",
    datefmt="%Y-%m-%d %I:%M:%S %p",
)
for _h in (main_handler, error_handler, console_handler):
    _h.setFormatter(formatter)

logging.basicConfig(level=logging.INFO, handlers=[main_handler, error_handler, console_handler], force=True)
logger = logging.getLogger("bot3")

for _noisy in ("aiogram", "aiogram.event", "aiogram.dispatcher", "aiohttp", "asyncio"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
for _ultra_noisy in ("pymongo", "pymongo.client", "pymongo.pool", "pymongo.topology"):
    logging.getLogger(_ultra_noisy).setLevel(logging.CRITICAL)

# ==========================================
# 🕐 TIMEZONE & SAFE FORMATTING HELPERS
# ==========================================
try:
    _BOT3_TZ = ZoneInfo(DAILY_REPORT_TIMEZONE)
except Exception:
    _BOT3_TZ = ZoneInfo("Asia/Kolkata")


def now_local() -> datetime:
    """Return current time as a naive datetime in the configured local timezone."""
    return datetime.now(_BOT3_TZ).replace(tzinfo=None)


def safe_parse_dt(val):
    if not val:
        return None
    if isinstance(val, datetime):
        # Convert aware values to local time instead of just dropping the offset
        return val.astimezone(_BOT3_TZ).replace(tzinfo=None) if val.tzinfo else val
    if isinstance(val, str):
        val = val.strip()
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %I:%M:%S %p",
            "%Y-%m-%d %I:%M %p",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y",
            "%b %d, %Y %I:%M %p",
            "%B %d, %Y %I:%M %p",
            "%A, %B %d, %Y",
            "%Y-%m-%d_%H-%M-%S",
        ):
            try:
                return datetime.strptime(val, fmt)
            except (ValueError, TypeError):
                continue
        try:
            _dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return _dt.astimezone(_BOT3_TZ).replace(tzinfo=None) if _dt.tzinfo else _dt
        except Exception:
            pass
    return None


def safe_format_date(val, fmt="%b %d, %Y  %I:%M %p", default="Unknown"):
    dt = safe_parse_dt(val)
    if dt:
        try:
            return dt.strftime(fmt)
        except Exception:
            return default
    if val:
        return str(val)
    return default


def _escape_md(text) -> str:
    if not text:
        return ""
    out = str(text)
    for ch in ("_", "*", "[", "]", "`"):
        out = out.replace(ch, f"\\{ch}")
    return out


def _html_escape(text) -> str:
    if not text:
        return ""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ==========================================
# 🤖 BOT & DISPATCHER INSTANCES (MongoDB FSM!)
# ==========================================
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MongoFSMStorage())

# Resend as plain text when legacy Markdown/HTML fails to parse (instead of losing the message)
from bot3.middlewares.telegram_safety import TelegramSafetyRequestMiddleware  # noqa: E402

bot.session.middleware(TelegramSafetyRequestMiddleware())
