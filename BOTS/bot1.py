"""
MSA NODE Agent V2 — Bot 1 Entrypoint (`bot1.py`).

Thin backwards-compatible launcher delegating to the modular `bot1/` package.
Keeps `python bot1.py` (local dev, Docker, and Render start commands) 100% unchanged.
"""
from bot1.config import (
    APP_ENV,
    BOT_TOKEN,
    CHANNEL_ID,
    CHANNEL_LINK,
    IS_TEST_ENV,
    MONGO_DB_NAME,
    OWNER_ID,
    TZ,
    bot,
    dp,
    get_bot_fallback_link,
    get_bot_link_username,
    health_stats,
    make_bot_link,
    normalize_local_dt,
    now_local,
    now_utc,
)
from bot1.database import connect_db, db, init_database_indexes
from bot1.handlers import register_all_handlers
from bot1.app import main, run_forever

register_all_handlers(dp)

__all__ = [
    "APP_ENV",
    "BOT_TOKEN",
    "CHANNEL_ID",
    "CHANNEL_LINK",
    "IS_TEST_ENV",
    "MONGO_DB_NAME",
    "OWNER_ID",
    "TZ",
    "bot",
    "connect_db",
    "db",
    "dp",
    "get_bot_fallback_link",
    "get_bot_link_username",
    "health_stats",
    "init_database_indexes",
    "main",
    "make_bot_link",
    "normalize_local_dt",
    "now_local",
    "now_utc",
    "register_all_handlers",
    "run_forever",
]

if __name__ == "__main__":
    run_forever()
