"""Bot 1 module: `bot1.handlers.fallback`."""
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram import Router
from aiogram import types

from bot1.database import col_user_verification
from bot1.services.verification import _require_vault

router = Router(name="fallback")

@router.message(~F.text.startswith("/"))
async def vault_lock_catch_all(message: types.Message, state: FSMContext):
    """Universal fallback: blocks non-vault users from all unhandled messages."""
    user_id  = message.from_user.id
    user_rec = col_user_verification.find_one({"user_id": user_id}, {"vault_joined": 1, "ever_verified": 1})
    if user_rec and user_rec.get("vault_joined"):
        return  # Vault member — this message was unrecognised, silently ignore
    # Non-vault: send vault-lock
    await _require_vault(message)
