"""Bot 1 module: `bot1.keyboards`."""
from aiogram.types import InlineKeyboardButton
from aiogram.types import InlineKeyboardMarkup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup

from bot1.config import CHANNEL_LINK, YOUTUBE_LINK
from bot1.database import col_banned_users, col_suspended_features, col_user_verification

def get_verification_keyboard(user_id: int, user_data: dict, show_all: bool = True) -> InlineKeyboardMarkup:
    """Create inline keyboard - All 3 are URL buttons, no callbacks"""
    if show_all:
        # For NEW users - show all buttons
        keyboard = [
            [InlineKeyboardButton(text="1️⃣ JOIN YOUTUBE & UNLOCK NOW", url=YOUTUBE_LINK)],
            [InlineKeyboardButton(text="2️⃣ JOIN VAULT & UNLOCK NOW", url=CHANNEL_LINK)]
        ]
    else:
        # For OLD users who left - show ONLY rejoin button
        keyboard = [
            [InlineKeyboardButton(text="2️⃣ JOIN VAULT & UNLOCK NOW", url=CHANNEL_LINK)]
        ]
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_main_menu():
    """Create the main menu keyboard — 2-column grid for vault members"""
    keyboard = [
        [KeyboardButton(text="📊 DASHBOARD"), KeyboardButton(text="🤝 REFERRAL")],
        [KeyboardButton(text="🛍️ REWARD STORE"), KeyboardButton(text="🔍 SEARCH CODE")],
        [KeyboardButton(text="📖 AGENT GUIDE"), KeyboardButton(text="⭐ RATE AGENT")],
        [KeyboardButton(text="📺 WATCH TUTORIAL"), KeyboardButton(text="📜 RULES")],
        [KeyboardButton(text="📞 SUPPORT")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_user_menu(user_id: int):
    """Create menu based on user's ban/suspension status"""
    from aiogram.types import ReplyKeyboardRemove
    
    # Check if user is banned (only bans that apply to Bot 1, not bot2-only admin bans)
    ban_doc = col_banned_users.find_one({"user_id": user_id, "scope": {"$ne": "bot2"}})
    
    if ban_doc:
        ban_type = ban_doc.get("ban_type", "permanent")
        
        # Temporary ban: Show only SUPPORT button
        if ban_type == "temporary":
            keyboard = [[KeyboardButton(text="📞 SUPPORT")]]
            return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
        
        # Permanent ban: Hide all buttons (no keyboard)
        else:
            return ReplyKeyboardRemove()
    
    # Check suspended features
    suspend_doc = col_suspended_features.find_one({"user_id": user_id})
    
    if suspend_doc:
        suspended = suspend_doc.get("bot1_suspended_features", [])
        
        # Build flat list of available buttons in professional logical order
        avail = []
        user_rec = col_user_verification.find_one({"user_id": user_id}, {"vault_joined": 1})
        is_vault = user_rec and user_rec.get("vault_joined")
        
        if "DASHBOARD" not in suspended:
            avail.append("📊 DASHBOARD")
            
        if is_vault and "REFERRAL" not in suspended:
            avail.append("🤝 REFERRAL")
            
        if is_vault and "REWARD_STORE" not in suspended:
            avail.append("🛍️ REWARD STORE")
            
        if "SEARCH_CODE" not in suspended:
            avail.append("🔍 SEARCH CODE")
            
        if "GUIDE" not in suspended:
            avail.append("📖 AGENT GUIDE")
            
        if is_vault and "RATE_AGENT" not in suspended:
            avail.append("⭐ RATE AGENT")
            
        if "TUTORIAL" not in suspended:
            avail.append("📺 WATCH TUTORIAL")
            
        if "RULES" not in suspended:
            avail.append("📜 RULES")
        
        # Always show SUPPORT
        avail.append("📞 SUPPORT")
        
        # Pair into 2-column rows
        keyboard = []
        for i in range(0, len(avail), 2):
            row = [KeyboardButton(text=b) for b in avail[i:i+2]]
            keyboard.append(row)
        
        if not keyboard:
            keyboard = [[KeyboardButton(text="📞 SUPPORT")]]
        return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
    
    # No restrictions — check vault status
    user_rec = col_user_verification.find_one({"user_id": user_id}, {"vault_joined": 1})
    if user_rec and user_rec.get("vault_joined"):
        return get_main_menu()  # Full menu for vault members
    else:
        # Non-vault user: ZERO buttons — menu is locked until they join
        return ReplyKeyboardRemove()


def get_banned_user_keyboard(ban_type="permanent"):
    """Create keyboard for banned users based on ban type"""
    from aiogram.types import ReplyKeyboardRemove
    
    if ban_type == "temporary":
        # Temporary ban: Show only SUPPORT button
        keyboard = [[KeyboardButton(text="📞 SUPPORT")]]
        return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
    else:
        # Permanent ban: No buttons at all
        return ReplyKeyboardRemove()


def get_support_menu():
    """Create the support menu with issue categories"""
    keyboard = [
        [KeyboardButton(text="📄 PDF/LINK ISSUES")],
        [KeyboardButton(text="🔧 TROUBLESHOOTING")],
        [KeyboardButton(text="❓ OTHER ISSUES")],
        [KeyboardButton(text="🎫 RAISE A TICKET"), KeyboardButton(text="📋 MY TICKET")],
        [KeyboardButton(text="🔙 BACK TO MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_resolution_keyboard():
    """Create resolution keyboard after showing help"""
    keyboard = [
        [KeyboardButton(text="✅ RESOLVED")],
        [KeyboardButton(text="🔍 CHECK OTHER")],
        [KeyboardButton(text="🎫 RAISE A TICKET")],
        [KeyboardButton(text="🏠 MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
