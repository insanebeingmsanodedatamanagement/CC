"""Register all Bot 3 domain routers in exact priority order (fallback_router strictly last)."""
from aiogram import Dispatcher

from bot3.handlers.admins import router as admins_router
from bot3.handlers.backup import router as backup_router
from bot3.handlers.content_pdfs import router as content_pdfs_router
from bot3.handlers.diagnosis_analytics import router as diagnosis_analytics_router
from bot3.handlers.fallback import router as fallback_router
from bot3.handlers.rewards_store import router as rewards_store_router
from bot3.handlers.tutorials_economy_power import router as tutorials_economy_power_router

_REGISTERED = False


def register_all_handlers(dp: Dispatcher) -> None:
    """Attach all 7 Bot 3 routers in strict original priority order (idempotent)."""
    global _REGISTERED
    if _REGISTERED:
        return
    for r in (
        backup_router,
        content_pdfs_router,
        rewards_store_router,
        diagnosis_analytics_router,
        admins_router,
        tutorials_economy_power_router,
        fallback_router,  # MUST remain strictly last!
    ):
        dp.include_router(r)
    _REGISTERED = True
