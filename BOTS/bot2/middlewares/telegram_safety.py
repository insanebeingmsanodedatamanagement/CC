"""
Bot 2 — Session-level Telegram request safety net (also wraps bot_1 used for delivery).

Registered once on `bot.session`, so it protects EVERY outgoing API call made
anywhere in Bot 2 (handlers, schedulers, broadcasts) without touching call sites:

  1. "can't parse entities"  → the message is re-sent as clean plain text
     (markup stripped) instead of being lost. Legacy Markdown breaks easily on
     user-supplied names / admin-authored text containing *, _, ` or [.
  2. "EFFECT_ID_INVALID"     → re-sent without the native message effect.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.exceptions import TelegramBadRequest

logger = logging.getLogger(__name__)

_MD_ESCAPE_RE = re.compile(r"\\(.)", re.DOTALL)
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_markup(text: str, parse_mode: Any) -> str:
    """Convert Markdown/HTML formatted text into readable plain text."""
    if not text:
        return text
    mode = str(getattr(parse_mode, "value", parse_mode) or "").lower()
    if mode == "html":
        return html.unescape(_HTML_TAG_RE.sub("", text))
    if mode.startswith("markdown"):
        # Protect escaped characters (\_ \* \. ...) so they survive marker removal
        placeholders: list[str] = []

        def _protect(m: re.Match) -> str:
            placeholders.append(m.group(1))
            return f"\x00{len(placeholders) - 1}\x00"

        out = _MD_ESCAPE_RE.sub(_protect, text)
        out = _MD_LINK_RE.sub(r"\1 (\2)", out)
        for marker in ("```", "`", "*", "__", "_", "~", "||"):
            out = out.replace(marker, "")
        return re.sub(r"\x00(\d+)\x00", lambda m: placeholders[int(m.group(1))], out)
    return text


class TelegramSafetyRequestMiddleware(BaseRequestMiddleware):
    """Retries rejected sends with degraded-but-delivered formatting."""

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Any, method: Any) -> Any:
        try:
            return await make_request(bot, method)
        except TelegramBadRequest as e:
            err = str(e)
            update: dict[str, Any] = {}

            if "EFFECT_ID_INVALID" in err and getattr(method, "message_effect_id", None):
                update["message_effect_id"] = None
                logger.warning(f"[TG-SAFETY] {type(method).__name__}: effect rejected — resending without effect")

            elif "can't parse entities" in err and getattr(method, "parse_mode", None):
                pm = method.parse_mode
                update["parse_mode"] = None
                for field in ("text", "caption"):
                    val = getattr(method, field, None)
                    if isinstance(val, str):
                        update[field] = strip_markup(val, pm)
                logger.warning(
                    f"[TG-SAFETY] {type(method).__name__}: {err.split('Bad Request:')[-1].strip()} "
                    f"— resending as plain text"
                )

            if not update:
                raise
            return await make_request(bot, method.model_copy(update=update))
