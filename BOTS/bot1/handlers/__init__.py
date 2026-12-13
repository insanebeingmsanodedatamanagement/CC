"""
Bot 1 — Handler Router Registration.
Includes all domain routers in the EXACT priority order of the original specification
so stateful handlers and the universal vault-lock fallback preserve 100% identical behavior.
"""
from aiogram import Dispatcher

from bot1.handlers.store import router as store_router
from bot1.handlers.referrals import leaderboard_router, referral_router
from bot1.handlers.reviews import router as reviews_router
from bot1.handlers.start import router as start_router
from bot1.handlers.vault_join import router as vault_join_router
from bot1.handlers.dashboard import router as dashboard_router
from bot1.handlers.search import router as search_router
from bot1.handlers.menu import router as menu_router
from bot1.handlers.support import router as support_router
from bot1.handlers.admin import router as admin_router
from bot1.handlers.fallback import router as fallback_router

_REGISTERED = False


def register_all_handlers(dp: Dispatcher) -> None:
    """Attach all Bot 1 routers to the dispatcher once, in exact priority sequence."""
    global _REGISTERED
    if _REGISTERED:
        return
    dp.include_routers(
        store_router,
        leaderboard_router,
        reviews_router,
        referral_router,
        start_router,
        vault_join_router,
        dashboard_router,
        search_router,
        menu_router,
        support_router,
        admin_router,
        fallback_router,
    )
    _REGISTERED = True
