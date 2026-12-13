"""Register all Bot 2 domain routers in exact priority order (preserving all 270 handlers)."""
from aiogram import Dispatcher

from bot2.handlers.admins import router as admins_router
from bot2.handlers.backup import router as backup_router
from bot2.handlers.broadcasts import router as broadcasts_router
from bot2.handlers.core import router as core_router
from bot2.handlers.diagnosis import router as diagnosis_router
from bot2.handlers.power_tools import router as power_tools_router
from bot2.handlers.reports_guides import router as reports_guides_router
from bot2.handlers.shoot import router as shoot_router
from bot2.handlers.support import router as support_router
from bot2.handlers.terminal import router as terminal_router
from bot2.handlers.traffic_find import router as traffic_find_router

_REGISTERED = False


def register_all_handlers(dp: Dispatcher) -> None:
    """Attach all 11 Bot 2 routers in strict original priority order (idempotent)."""
    global _REGISTERED
    if _REGISTERED:
        return
    for r in (
        core_router,
        broadcasts_router,
        traffic_find_router,
        diagnosis_router,
        shoot_router,
        support_router,
        backup_router,
        terminal_router,
        admins_router,
        power_tools_router,
        reports_guides_router,
    ):
        dp.include_router(r)
    _REGISTERED = True
