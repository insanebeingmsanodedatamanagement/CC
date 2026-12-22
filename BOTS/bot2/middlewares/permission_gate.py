"""
Bot 2 — central permission gate (runs right after the admin/ban gate).

The main menu only SHOWS the buttons an admin is permitted to use, but most handlers
never re-checked — any unlocked admin could simply TYPE "➕ NEW ADMIN", "🗑️ DELETE USER"
or "🚫 BAN USER" and it worked (privilege escalation). This gate enforces the same
permission names the menu uses, for every message and callback, based on:

  1. the FSM screen the admin is currently in   (e.g. ShootStates:* → "shoot")
  2. the button text they sent                   (e.g. "🗑️ DELETE USER" → "shoot")
  3. the inline-button callback prefix           (e.g. "b2_brd_dtl:" → "broadcast")

Master admin always passes. Menus, guides and navigation stay open to every admin.
"""
from typing import Any, Awaitable, Callable, Dict, Optional

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot2.config import MASTER_ADMIN_ID, logger
from bot2.services.core_services import has_permission

MASTER_ONLY = "__master__"

# ── 1) FSM screens → permission ─────────────────────────────────────────────
_STATE_GROUP_PERMS = {
    "ShootStates": "shoot",
    "SupportStates": "support",
    "BroadcastStates": "broadcast",
    "BroadcastWithButtonsStates": "broadcast",
    "FindStates": "find",
    "Bot1SettingsStates": "bot1",
    "AdminStates": "admins",
    "_RSBStates": "backup", "_RSTStates": "backup", "_DLStates": "backup", "_GDStates": "backup",
    "_HSTStates": "backup", "_STStates": "backup", "_TTLStates": "backup", "_ULStates": "backup",
}


def _state_perm(raw_state: Optional[str]) -> Optional[str]:
    if not raw_state:
        return None
    group, _, name = raw_state.partition(":")
    if group == "AdminStates":
        if name.startswith("owner_transfer"):
            return MASTER_ONLY
        if name.startswith("waiting_for_admin_pw"):
            return None  # master password prompt (core) — handled there
    if group == "PowerStates":
        if name.startswith(("sched_bc", "seg_bc")):
            return "broadcast"
        if name.startswith("dm_user"):
            return "support"
        if name.startswith("audit_log"):
            return "admins"
        return None
    return _STATE_GROUP_PERMS.get(group)


# ── 2) Button texts → permission ────────────────────────────────────────────
_TEXT_PERMS: Dict[str, str] = {}
for _perm, _texts in {
    "admins": ["➕ NEW ADMIN", "➖ REMOVE ADMIN", "👔 MANAGE ROLES", "📋 LIST ADMINS", "🔐 PERMISSIONS",
               "🔒 LOCK/UNLOCK USER", "🚫 BAN CONFIG", "👥 ADMINS", "📋 AUDIT LOG"],
    "bot1": ["➕ ADD TESTER", "➖ REMOVE TESTER", "🧪 ENABLE TESTING MODE", "🔴 DISABLE TESTING MODE",
             "🤖 BOT 1 SETTINGS", "🔴 TURN BOT OFF", "🟢 TURN BOT ON", "📊 BOT STATS", "📜 OFFLINE LOG"],
    "shoot": ["📸 SHOOT", "⬅️ SHOOT MENU", "🚫 BAN USER", "⏰ TEMPORARY BAN", "✅ UNBAN USER", "📜 BANNED LIST",
              "🗑️ DELETE USER", "🔄 RESET USER DATA", "⏸️ SUSPEND FEATURES", "▶️ UNSUSPEND",
              "🔍 SEARCH USER", "💬 DIRECT WARNING", "📜 SUSPENDED LIST", "🚫 BAN MANAGEMENT",
              "🚫 BAN MENU", "🚫 BAN OPTIONS", "⏸️ SUSPEND MANAGEMENT", "⏸️ SUSPEND MENU", "⏸️ SUSPEND OPTIONS"],
    "support": ["💬 SUPPORT", "🎫 PENDING TICKETS", "📋 ALL TICKETS", "✅ RESOLVE TICKET", "📨 REPLY",
                "🔍 SEARCH TICKETS", "🗑️ DELETE", "📊 MORE OPTIONS", "👁 VIEW CHANNEL", "📈 STATISTICS",
                "🚨 PRIORITY", "⏰ AUTO-CLOSE", "📤 EXPORT", "📨 SEND DM TO USER", "📋 EXPORT TICKETS"],
    "terminal": ["🖥️ TERMINAL", "🖥️ BOT 1 LOGS", "🖥️ BOT 2 LOGS", "📚 BOT 3 LOGS",
                 "🔄 REFRESH BOT 1", "🔄 REFRESH BOT 2", "🔄 REFRESH BOT 3"],
    "broadcast": ["📢 BROADCAST", "📤 SEND BROADCAST", "📢 IMMEDIATE BLAST", "📝 NORMAL BROADCAST",
                  "🔗 BROADCAST WITH BUTTONS", "✏️ EDIT BROADCAST", "🗑️ DELETE BROADCAST", "📋 LIST BROADCASTS",
                  "📅 SCHEDULE BROADCAST", "➕ ADD SCHEDULE", "✏️ EDIT SCHEDULE", "🗑️ DELETE SCHEDULE",
                  "📋 VIEW SCHEDULED", "🤖 SMART AUTO-ENGAGE", "🟢 ENABLE AUTO-ENGAGE",
                  "🔴 DISABLE AUTO-ENGAGE", "📊 RE-ENGAGEMENT STATS"],
    "traffic": ["📊 TRAFFIC", "🔄 REFRESH TRAFFIC", "🏆 TOP ANALYTICS", "💰 VAULT FUNNEL", "🔗 CHECK LINKS",
                "🏆 LEADERBOARD", "⭐ REVIEWS", "🤝 REFERRAL STATS", "📖 TRAFFIC GUIDE", "🌍 GEO ANALYTICS",
                "📈 GROWTH", "📈 GROWTH TRENDS", "📋 EXPORT USERS", "📋 EXPORT CSV"],
    "find": ["🔍 FIND", "🔍 USER SEARCH"],
    "diagnosis": ["🩺 DIAGNOSIS", "🩺 BOT 1 DIAGNOSIS", "🩺 BOT 2 DIAGNOSIS"],
    "backup": ["💾 BACKUP", "🔥 FORCE BACKUP NOW", "💾 DOWNLOAD BACKUP", "📤 UPLOAD BACKUP", "📤 UPLOAD DATA",
               "☁️ GDRIVE SYSTEM", "🔄 REORGANISE GDRIVE", "📊 BACKUP STATUS", "📜 HISTORY",
               "⏳ ACTIVATE TTL", "🗑️ RESET BACKUP DATA", "🔄 RESTORE DATA"],
}.items():
    for _t in _texts:
        _TEXT_PERMS[_t] = _perm

# ── 3) Inline callback prefixes → permission ────────────────────────────────
_CALLBACK_PERMS = [
    (("bkhist:", "gd_pg:", "hst_pg:", "rst_pg:", "st_pg:", "ttl_pg:", "ttlpage:", "ul_rep:"), "backup"),
    (("b2_brd_", "b8t_", "b8c_", "b2_sched_"), "broadcast"),
    (("audit_pg:", "audit_noop"), "admins"),
    (("adm_tkt:", "adm_noop", "tkt_noop", "pending_page_", "all_page_"), "support"),
    (("terminal_",), "terminal"),
    (("chk_lnk_", "lb_page_", "lb_noop", "rv_pg", "ref_stats_page_", "exp_trf_csv", "backup_page_"), "traffic"),
]


def _callback_perm(data: str) -> Optional[str]:
    for prefixes, perm in _CALLBACK_PERMS:
        if data.startswith(prefixes):
            return perm
    return None


class Bot2PermissionGateMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if not user or user.id == MASTER_ADMIN_ID:
            return await handler(event, data)

        required = _state_perm(data.get("raw_state"))
        if required is None:
            if isinstance(event, Message) and event.text:
                required = _TEXT_PERMS.get(event.text.strip())
            elif isinstance(event, CallbackQuery) and event.data:
                required = _callback_perm(event.data)

        if required is None:
            return await handler(event, data)  # menus, guides, navigation

        allowed = False if required == MASTER_ONLY else await has_permission(user.id, required)
        if allowed:
            return await handler(event, data)

        logger.warning(f"[PERM] Blocked admin {user.id}: needs '{required}' for {type(event).__name__}")
        state = data.get("state")
        if state is not None:
            try:
                await state.clear()
            except Exception:
                pass
        try:
            if isinstance(event, CallbackQuery):
                await event.answer("⛔ You don't have permission for this.", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("⛔ You don't have permission for this action.")
        except Exception:
            pass
        return None
