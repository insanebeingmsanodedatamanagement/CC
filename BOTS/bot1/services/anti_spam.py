"""Bot 1 module: `bot1.services.anti_spam`."""
import functools
import time
from aiogram import types

from bot1.config import COMMAND_COOLDOWN, _FREEZE_TRIGGER, _FREEZE_WINDOW, _WARNING_1_DURATION, _WARNING_2_DURATION, _freeze_tracker, logger, user_last_command, user_processing

async def safe_delete_message(message: types.Message):
    """Safely delete a message without raising exceptions"""
    try:
        await message.delete()
    except Exception as e:
        logger.debug(f"Could not delete message: {e}")
        pass


def is_user_processing(user_id: int) -> bool:
    """Check if user is currently processing a command"""
    return user_id in user_processing


def set_user_processing(user_id: int, command: str):
    """Mark user as processing a command"""
    user_processing[user_id] = command
    logger.debug(f"User {user_id} started processing: {command}")


def clear_user_processing(user_id: int):
    """Clear user's processing state"""
    if user_id in user_processing:
        command = user_processing.pop(user_id)
        logger.debug(f"User {user_id} finished processing: {command}")


def rate_limit(cooldown: float = COMMAND_COOLDOWN):
    """Decorator to enforce cooldown between commands (no duplicate notices)."""
    def decorator(handler):
        @functools.wraps(handler)
        async def wrapper(message: types.Message, *args, **kwargs):
            user_id = message.from_user.id
            now = time.time()
            state = _freeze_tracker.get(user_id, {})
            if now < state.get("frozen_until", 0):
                return  # Middleware already handled freeze notice
            last_time = user_last_command.get(user_id, 0)
            if now - last_time < cooldown:
                # Silently ignore rapid tap within cooldown — AntiFloodMiddleware tracks flood
                return
            user_last_command[user_id] = now
            return await handler(message, *args, **kwargs)
        return wrapper
    return decorator


def anti_spam(command_name: str):
    """Decorator to prevent command spam without duplicate messages."""
    def decorator(handler):
        @functools.wraps(handler)
        async def wrapper(message: types.Message, *args, **kwargs):
            user_id = message.from_user.id
            state = _freeze_tracker.get(user_id, {})
            if time.time() < state.get("frozen_until", 0):
                return  # Middleware already handled freeze notice
            if is_user_processing(user_id):
                return
            set_user_processing(user_id, command_name)
            try:
                return await handler(message, *args, **kwargs)
            except Exception as e:
                # Full traceback (was a one-line message that hid the failing line)
                logger.exception(f"Error in {command_name} for user {user_id}: {e}")
                try:
                    await message.answer("⚠️ Something went wrong on our side. Please try again in a moment.")
                except Exception:
                    pass
            finally:
                clear_user_processing(user_id)
        return wrapper
    return decorator


def _record_spam_tap(user_id: int) -> tuple[bool, int]:
    """Compatibility helper for manual tap recording."""
    now = time.time()
    state = _freeze_tracker.setdefault(user_id, {
        "warnings": 0, "frozen_until": 0.0, "freeze_duration": 0,
        "taps": 0, "window_start": now, "last_tap": now, "last_notice_at": 0.0
    })
    if now < state["frozen_until"]:
        return False, 0
    if now - state.get("window_start", 0) > _FREEZE_WINDOW:
        state["taps"] = 1
        state["window_start"] = now
    else:
        state["taps"] += 1
    if state["taps"] >= _FREEZE_TRIGGER:
        state["taps"] = 0
        state["window_start"] = now
        state["warnings"] = state.get("warnings", 0) + 1
        dur = _WARNING_2_DURATION if state["warnings"] >= 2 else _WARNING_1_DURATION
        state["frozen_until"] = now + dur
        return True, dur
    return False, 0


async def _guard_flood_from_wrapper(message: types.Message, source: str, record_tap: bool = False) -> bool:
    """Decorator-level flood guard (delegates to centralized freeze tracker)."""
    user_id = message.from_user.id
    now = time.time()
    state = _freeze_tracker.get(user_id, {})
    return now < state.get("frozen_until", 0)


async def _check_freeze(message: types.Message) -> bool:
    """
    Handler-level safety guard.
    Returns True if user is currently frozen (AntiFloodMiddleware handles the warning/countdown).
    Returns False when user is clean to proceed.
    """
    user_id = message.from_user.id
    now = time.time()
    state = _freeze_tracker.get(user_id, {})
    return now < state.get("frozen_until", 0)
