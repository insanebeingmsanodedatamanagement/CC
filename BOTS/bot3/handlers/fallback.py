"""Bot 3 module: `bot3.handlers.fallback`."""
from aiogram import Router
from aiogram import types

from bot3.services.core_services import check_authorization

router = Router(name="bot3_fallback")

@router.message()
async def debug_catch_all(message: types.Message):
    # Apply authorization check
    if not await check_authorization(message, f"message: {message.text or 'media'}"):
        return
    
    print(f"⚠️ UNHANDLED MESSAGE: '{message.text}'")
    await message.answer(f"⚠️ Unhandled command: {message.text}\nPlease run /start to update your menu.")

