"""Bot 3 module: `bot3.services.core_services`."""
import pickle
from pymongo.errors import DuplicateKeyError
from aiogram import types
from aiogram.fsm.state import State
from aiogram.fsm.state import StatesGroup
from aiogram.types import KeyboardButton
from aiogram.types import ReplyKeyboardMarkup
from datetime import datetime
import logging
import os
import psutil
import random
import re
import string
import traceback

from bot3.config import ALERT_HIGH_CPU_PERCENT, ALERT_HIGH_MEMORY_MB, AUTO_RESUME_ON_STARTUP, CRITICAL_ERROR_NOTIFY_IMMEDIATELY, ERROR_NOTIFICATION_ENABLED, HEALTH_CHECK_CRITICAL_THRESHOLD, MASTER_ADMIN_ID, MONGO_DB_NAME, OWNER_ID, RATE_LIMIT_SPAM_THRESHOLD, RATE_LIMIT_SPAM_WINDOW_SECONDS, STATE_BACKUP_ENABLED, STATE_BACKUP_LOCATION, _html_escape, bot, logger, now_local
from bot3.database import client, col_admins, col_banned_users, col_ig_content, col_live_logs, col_pdfs, col_rewards, col_settings, col_user_activity, connect_db, db

_BOT3_LOG_MAX = 100  # Keep last 100 bot3 entries


def log_to_terminal(action_type: str, user_id: int = 0, details: str = "", user_name: str = "", channel: str = ""):
    """Write a bot3 log entry to the shared live terminal collection (viewable in Bot 2 Terminal)."""
    try:
        _now = now_local()
        timestamp = _now.strftime('%b %d  %I:%M:%S %p')
        entry = {
            "timestamp": timestamp,
            "created_at": _now,
            "bot": "bot3",
            "action": action_type,
            "user_id": user_id,
            "user_name": user_name,
            "channel": channel,
            "details": details,
        }
        col_live_logs.insert_one(entry)
        # Trim: keep newest _BOT3_LOG_MAX entries for bot3
        count = col_live_logs.count_documents({"bot": "bot3"})
        if count > _BOT3_LOG_MAX:
            oldest = list(col_live_logs.find({"bot": "bot3"}, {"_id": 1}).sort("created_at", 1).limit(count - _BOT3_LOG_MAX))
            if oldest:
                col_live_logs.delete_many({"_id": {"$in": [d["_id"] for d in oldest]}})
    except Exception:
        pass  # Never let logging crash the bot


class HealthMonitor:
    """Enterprise-grade health monitoring and auto-healing system"""
    
    # Per-level alert cooldown (seconds): how long to suppress duplicate alerts of the same type
    ALERT_COOLDOWNS = {
        "SUCCESS":  0,       # Never suppressed
        "INFO":     300,     # 5 min between same INFO alert
        "WARNING":  1800,    # 30 min between same WARNING alert
        "ERROR":    600,     # 10 min between same ERROR alert
        "CRITICAL": 600,     # 10 min between CRITICAL alerts (was 2 min — caused spam during SSL outages)
    }
    # Consecutive high readings required before firing a WARNING (avoids transient spikes)
    CPU_SUSTAINED_THRESHOLD = 3   # 3 × 60 s = 3 minutes sustained
    MEM_SUSTAINED_THRESHOLD = 2   # 2 × 60 s = 2 minutes sustained

    def __init__(self):
        self.health_checks_failed = 0
        self.last_health_check = now_local()
        self.error_count = 0
        self.warning_count = 0
        self.last_error_notification = None
        # Cooldown tracking: {alert_key: last_sent_datetime}
        self.last_alert_sent: dict = {}
        # Consecutive high-resource counters
        self.consecutive_cpu_high: int = 0
        self.consecutive_mem_high: int = 0
        self.system_metrics = {
            "uptime_start": now_local(),
            "total_requests": 0,
            "total_errors": 0,
            "db_errors": 0,
            "api_errors": 0
        }
        self.is_healthy = True
        logger.info("✅ Health Monitor initialized")
    
    async def check_system_health(self):
        """Perform comprehensive system health check"""
        try:
            # Check memory usage
            memory_mb = psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
            if memory_mb > ALERT_HIGH_MEMORY_MB:
                self.consecutive_mem_high += 1
                if self.consecutive_mem_high >= self.MEM_SUSTAINED_THRESHOLD:
                    await self.send_alert(
                        "WARNING",
                        f"High Memory Usage: {memory_mb:.2f} MB (Threshold: {ALERT_HIGH_MEMORY_MB} MB)"
                    )
            else:
                self.consecutive_mem_high = 0
            
            # Check CPU usage — use non-blocking call (interval=0 uses last known value)
            # CRITICAL: Do NOT use interval=1 as it blocks the event loop for 1 second
            # This was causing 100% CPU when handlers ran during the block
            cpu_percent = psutil.cpu_percent(interval=0)
            if cpu_percent > ALERT_HIGH_CPU_PERCENT:
                self.consecutive_cpu_high += 1
                if self.consecutive_cpu_high >= self.CPU_SUSTAINED_THRESHOLD:
                    await self.send_alert(
                        "WARNING",
                        f"High CPU Usage: {cpu_percent:.1f}% (Threshold: {ALERT_HIGH_CPU_PERCENT}%)"
                    )
            else:
                self.consecutive_cpu_high = 0
            
            # Check database connection (async, non-blocking)
            try:
                client.admin.command('ping')
                self.health_checks_failed = 0
                self.is_healthy = True
            except Exception as e:
                self.health_checks_failed += 1
                logger.error(f"Database health check failed: {e}")
                
                if self.health_checks_failed >= HEALTH_CHECK_CRITICAL_THRESHOLD:
                    await self.send_alert(
                        "CRITICAL",
                        f"Database connection failed {self.health_checks_failed} times! Attempting auto-heal..."
                    )
                    await self.auto_heal_database()
            
            self.last_health_check = now_local()
            
        except Exception as e:
            logger.error(f"Health check error: {e}")
            await self.send_error_notification("Health Check Failed", str(e), traceback.format_exc())
    
    async def auto_heal_database(self):
        """Attempt to auto-heal database connection (CRITICAL: Only on confirmed failures)"""
        try:
            logger.info("🔧 Attempting database auto-heal...")
            
            # SAFETY: Verify old collections still work before healing
            try:
                test_count = col_pdfs.count_documents({})
                logger.warning(f"⚠️ Auto-heal triggered but col_pdfs is still responsive ({test_count} docs). Skipping heal.")
                return
            except Exception:
                logger.error("✅ Confirmed: Database connection is truly broken. Proceeding with auto-heal.")
            
            # Use unified resilient reconnect
            success = connect_db(is_reconnect=True)
            if not success:
                logger.error("❌ Auto-heal reconnection failed.")
                return
            
            # Verify collections are responsive
            try:
                pdf_count = col_pdfs.count_documents({})
                logger.info(f"✅ Collections reinitialized. PDFs: {pdf_count}")
            except Exception as e:
                logger.error(f"❌ New collections not responding: {e}")
                return
            
            self.health_checks_failed = 0
            self.consecutive_errors = 0
            logger.info("✅ Database auto-heal completed successfully!")
            await self.send_success_notification(
                "Database Auto-Healed",
                f"Successfully restored MongoDB connection to {MONGO_DB_NAME}\nPDFs accessible: {pdf_count}"
            )
            return True
            
            self.health_checks_failed = 0
            self.is_healthy = True
            logger.info("✅ Database connection auto-healed successfully!")
            
            await self.send_alert("SUCCESS", "Database connection auto-healed successfully!")
            
        except Exception as e:
            logger.error(f"Auto-heal failed: {e}")
            self.is_healthy = False
            await self.send_alert(
                "CRITICAL",
                f"Auto-heal FAILED! Manual intervention required!\nError: {str(e)}"
            )
    
    async def send_alert(self, level: str, message: str):
        """Send alert notification to admin, with per-type cooldown to prevent spam"""
        try:
            if not ERROR_NOTIFICATION_ENABLED:
                return

            # --- Cooldown / deduplication ---
            cooldown_secs = self.ALERT_COOLDOWNS.get(level, 1800)
            if cooldown_secs > 0:
                # Key on level + first 40 chars — so "failed N times" variants
                # all map to the same cooldown slot and don't spam on Atlas SSL outages
                alert_key = f"{level}:{message[:40]}"
                last_sent = self.last_alert_sent.get(alert_key)
                if last_sent:
                    elapsed = (now_local() - last_sent).total_seconds()
                    if elapsed < cooldown_secs:
                        logger.debug(
                            f"[HealthMonitor] Suppressing {level} alert (cooldown {cooldown_secs - elapsed:.0f}s left)"
                        )
                        return
                self.last_alert_sent[alert_key] = now_local()
            # --- end cooldown ---

            emoji_map = {
                "INFO": "ℹ️",
                "WARNING": "⚠️",
                "ERROR": "❌",
                "CRITICAL": "🚨",
                "SUCCESS": "✅"
            }
            
            emoji = emoji_map.get(level, "📢")
            timestamp = now_local().strftime("%Y-%m-%d %I:%M:%S %p")
            
            alert_msg = f"{emoji} <b>BOT 3 HEALTH ALERT</b>\n\n"
            alert_msg += f"<b>Level:</b> {level}\n"
            alert_msg += f"<b>Time:</b> {timestamp}\n\n"
            alert_msg += f"<b>Message:</b>\n{message}\n\n"
            alert_msg += "🤖 <b>Source:</b> Bot 3 Auto-Healer"
            
            await bot.send_message(MASTER_ADMIN_ID, alert_msg, parse_mode="HTML")
            
        except Exception as e:
            logger.error(f"Failed to send alert: {e}")
    
    async def send_error_notification(self, error_title: str, error_message: str, stack_trace: str = None):
        """Send instant error notification"""
        try:
            if not ERROR_NOTIFICATION_ENABLED:
                return
            
            # Rate limit error notifications (max 1 per minute for same error)
            now = now_local()
            if self.last_error_notification:
                time_diff = (now - self.last_error_notification).total_seconds()
                if time_diff < 60:
                    return
            
            self.last_error_notification = now
            self.error_count += 1
            
            timestamp = now.strftime("%Y-%m-%d %I:%M:%S %p")
            
            error_msg = "🚨 <b>BOT 3 ERROR ALERT</b>\n\n"
            error_msg += f"<b>Error #{self.error_count}</b>\n"
            error_msg += f"<b>Time:</b> {timestamp}\n\n"
            error_msg += f"<b>Title:</b> {error_title}\n\n"
            error_msg += f"<b>Message:</b>\n`{error_message[:500]}`\n\n"
            
            if stack_trace and CRITICAL_ERROR_NOTIFY_IMMEDIATELY:
                error_msg += f"<b>Stack Trace:</b>\n```\n{stack_trace[:500]}\n```\n\n"
            
            error_msg += f"💡 <b>System Status:</b> {'Healthy' if self.is_healthy else 'Degraded'}\n"
            error_msg += f"📊 <b>Total Errors:</b> {self.error_count}"
            
            await bot.send_message(MASTER_ADMIN_ID, error_msg, parse_mode="HTML")
            
        except Exception as e:
            logger.error(f"Failed to send error notification: {e}")
    
    async def log_system_metrics(self):
        """Log system metrics periodically"""
        try:
            uptime = now_local() - self.system_metrics["uptime_start"]
            memory_mb = psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
            cpu_percent = psutil.cpu_percent(interval=1)
            
            logger.info(
                f"📊 System Metrics - Uptime: {uptime}, "
                f"Memory: {memory_mb:.2f}MB, CPU: {cpu_percent}%, "
                f"Requests: {self.system_metrics['total_requests']}, "
                f"Errors: {self.system_metrics['total_errors']}"
            )
        except Exception as e:
            logger.error(f"Failed to log metrics: {e}")


health_monitor = HealthMonitor()


class StatePersistence:
    """Persistent state management for bot recovery"""
    
    def __init__(self):
        self.state_file = os.path.join(STATE_BACKUP_LOCATION, "bot3_state.pkl")
        os.makedirs(STATE_BACKUP_LOCATION, exist_ok=True)
        logger.info("✅ State Persistence initialized")
    
    async def save_state(self):
        """Save bot state to disk"""
        try:
            if not STATE_BACKUP_ENABLED:
                return
            
            state_data = {
                "timestamp": now_local().isoformat(),
                "health_metrics": health_monitor.system_metrics,
                "error_count": health_monitor.error_count,
                "last_backup": now_local().isoformat()
            }
            
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            with open(self.state_file, 'wb') as f:
                pickle.dump(state_data, f)
            
            logger.debug(f"State saved at {now_local()}")
            
        except Exception as e:
            logger.error(f"Failed to save state: {e}")
    
    async def load_state(self):
        """Load bot state from disk"""
        try:
            if not AUTO_RESUME_ON_STARTUP or not os.path.exists(self.state_file):
                return None
            
            with open(self.state_file, 'rb') as f:
                state_data = pickle.load(f)
            
            logger.info(f"✅ State restored from {state_data['timestamp']}")
            return state_data
            
        except Exception as e:
            logger.error(f"Failed to load state: {e}")
            return None


state_persistence = StatePersistence()


def log_user_action(user, action, details=None):
    """Log user action to file AND shared live terminal collection (bot3)."""
    try:
        username = user.username or user.first_name or "Unknown"
        log_msg = f"User: {username} ({user.id}) | Action: {action}"
        if details:
            log_msg += f" | Details: {details}"
        logging.info(log_msg)
        log_to_terminal(str(action), user_id=getattr(user, "id", 0), details=str(details or ""), user_name=str(username))
    except Exception as e:
        logging.error(f"Error logging action: {e}")


PERMISSIONS = {
    "can_list": "📋 LIST",
    "can_add": "➕ ADD",
    "can_search": "🔍 SEARCH",
    "can_links": "🔗 LINKS",
    "can_analytics": "📊 ANALYTICS",
    "can_diagnosis": "🩺 DIAGNOSIS",
    "can_terminal": "🖥️ TERMINAL",
    "can_backup": "💾 BACKUP DATA",
    "can_manage_admins": "👥 ADMINS",
    "can_credit": "💳 CREDIT MANAGEMENT"
}


PERMISSION_KEYS = {v: k for k, v in PERMISSIONS.items()}


DEFAULT_SAFE_PERMISSIONS = [
    k for k in PERMISSIONS.keys() 
    if k not in ["can_manage_admins", "can_reset"]
]


ROLES = {
    "OWNER": list(PERMISSIONS.keys()), # Full Access
    "MANAGER": [
        "can_list", "can_add", "can_search", "can_links", 
        "can_analytics", "can_manage_admins", "can_backup",
        "can_credit"
        # No Reset, No Diagnosis, No Terminal
    ],
    "ADMIN": [
        "can_list", "can_add", "can_search", "can_links",
        "can_analytics" 
        # No Admin Management
    ],
    "MODERATOR": [
        "can_list", "can_add", "can_search", "can_links"
        # No Admin/Analytics
    ],
    "SUPPORT": [
        "can_list", "can_search"
        # Read Only
    ]
}


def is_admin(user_id: int) -> bool:
    """Check if user is MASTER_ADMIN or in bot3_admins collection"""
    pass # Allow global update
    if user_id == MASTER_ADMIN_ID:
        return True
    
    admin = col_admins.find_one({"user_id": user_id})
    if admin:
        # CRITICAL FIX: Respect Lock Status
        if admin.get("is_locked", False):
            return False
            
        # Check if this admin is marked as OWNER in DB
        if admin.get("is_owner", False):
            # If DB says owner, but Env Var doesn't match, trust DB logic (Bot restart might reset Env)
            # But effectively this user IS an admin.
            return True
        return True
    return False


def has_permission(user_id: int, required_perm: str) -> bool:
    """
    Check if admin has specific permission.
    MASTER_ADMIN always has ALL permissions.
    """
    if user_id == MASTER_ADMIN_ID:
        return True
        
    admin = col_admins.find_one({"user_id": user_id})
    if not admin:
        return False
        
    # If no permissions array exists, default to ALL ALLOWED (for backward compatibility/initial setup)
    # OR change to False if you want strict default deny. 
    # User requested: "if clicked permission please display available admin... selected menu buttons will be only available"
    # This implies we should default to Empty or All? 
    # Let's default to ALL permissions if the field is missing, so we don't break existing admins immediately.
    # The permission editor will allow revoking.
    current_perms = admin.get("permissions")
    
    if current_perms is None:
        return True # Default allow if not configured yet
        
    return required_perm in current_perms  # FIXED: Was required_permission


def is_banned(user_id: int) -> bool:
    """Check if user is banned"""
    if user_id == MASTER_ADMIN_ID or user_id == OWNER_ID:
        return False
    
    # Exempt all admins from bans (prevents auto-ban from locking them out)
    # To ban an admin, first remove them from admin list.
    if is_admin(user_id):
        return False
        
    banned = col_banned_users.find_one({"user_id": user_id})
    return banned is not None


def ban_user(user_id: int, user_name: str, username: str, reason: str):
    """Ban a user and log the action"""
    try:
        col_banned_users.insert_one({
            "user_id": user_id,
            "user_name": user_name,
            "username": username,
            "banned_by": "SYSTEM",
            "banned_at": now_local(),
            "reason": reason,
            "status": "banned"
        })
        logger.info(f"User {user_id} banned: {reason}")
    except Exception as e:
        logger.error(f"Failed to ban user {user_id}: {e}")


def format_datetime_12h(dt: datetime) -> str:
    """Format datetime to 12-hour AM/PM format in local timezone"""
    if not dt:
        return "N/A"
    return dt.strftime("%b %d, %Y %I:%M %p")


async def check_spam_and_ban(user_id: int, user_name: str, username: str, action: str) -> tuple:
    """
    Check if user is spamming and auto-ban if threshold exceeded.
    Returns (was_banned: bool, attempt_count: int)
    Uses environment variables: RATE_LIMIT_SPAM_THRESHOLD, RATE_LIMIT_SPAM_WINDOW_SECONDS
    """
    from datetime import timedelta
    
    try:
        # Record this attempt
        col_user_activity.insert_one({
            "user_id": user_id,
            "timestamp": now_local(),
            "action": action
        })
        
        # Count attempts in configured window
        window_ago = now_local() - timedelta(seconds=RATE_LIMIT_SPAM_WINDOW_SECONDS)
        attempt_count = col_user_activity.count_documents({
            "user_id": user_id,
            "timestamp": {"$gte": window_ago}
        })
        
        # Auto-ban if threshold exceeded
        if attempt_count >= RATE_LIMIT_SPAM_THRESHOLD:
            # Check if already banned
            if not is_banned(user_id):
                reason = f"Automated: Spam detection ({attempt_count} unauthorized attempts in {RATE_LIMIT_SPAM_WINDOW_SECONDS} seconds)"
                ban_user(user_id, user_name, username, reason)
                
                # Notify admin about auto-ban
                await notify_admin_auto_ban(user_id, user_name, username, attempt_count)
                
                return True, attempt_count
        
        return False, attempt_count
        
    except Exception as e:
        logger.error(f"Error in spam check: {e}")
        await health_monitor.send_error_notification(
            "Spam Detection Error",
            str(e),
            traceback.format_exc()
        )
        return False, 0


async def log_unauthorized_access(user, action: str, attempt_count: int):
    """Log unauthorized access attempt and notify admin"""
    try:
        # Log to file
        log_user_action(user, f"UNAUTHORIZED ACCESS: {action}", f"Attempt #{attempt_count}")
        
        # Notify admin
        await notify_admin_unauthorized_access(user, action, attempt_count)
    except Exception as e:
        logger.error(f"Failed to log unauthorized access: {e}")


async def notify_admin_unauthorized_access(user, action: str, attempt_count: int):
    """Send unauthorized access report to master admin"""
    try:
        timestamp = format_datetime_12h(now_local())
        username = user.username or "No username"
        full_name = user.full_name or "Unknown"
        
        msg = (
            f"🚨 <b>UNAUTHORIZED ACCESS ATTEMPT</b>\n\n"
            f"👤 <b>User ID</b>: `{user.id}`\n"
            f"📝 <b>Username</b>: @{username}\n"
            f"👨 <b>Name</b>: {_html_escape(full_name)}\n"
            f"🕐 <b>Time</b>: {timestamp}\n"
            f"🎯 <b>Action</b>: {action}\n"
            f"🔢 <b>Attempt</b>: #{attempt_count}\n\n"
            f"⚠️ <b>Status</b>: Access denied (non-admin)"
        )
        
        await bot.send_message(MASTER_ADMIN_ID, msg, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Failed to notify admin about unauthorized access: {e}")


async def notify_admin_auto_ban(user_id: int, user_name: str, username: str, spam_count: int):
    """Notify admin about auto-ban"""
    try:
        timestamp = format_datetime_12h(now_local())
        
        msg = (
            f"🚫 <b>AUTO-BAN TRIGGERED</b>\n\n"
            f"👤 <b>User ID</b>: `{user_id}`\n"
            f"📝 <b>Username</b>: @{username or 'None'}\n"
            f"👨 <b>Name</b>: {user_name or 'Unknown'}\n"
            f"🕐 <b>Time</b>: {timestamp}\n"
            f"⚠️ <b>Reason</b>: Spam detected\n"
            f"📊 <b>Attempts</b>: {spam_count} in 30 seconds\n\n"
            f"🔇 User will receive NO responses (silent ban)"
        )
        
        await bot.send_message(MASTER_ADMIN_ID, msg, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Failed to notify admin about auto-ban: {e}")


async def check_authorization_user(user: types.User, message: types.Message, action_name: str = "access bot", required_perm: str = None) -> bool:
    """
    Same as check_authorization but accepts a User object directly.
    Use this for callback handlers where message.from_user is the bot itself.
    """
    # Temporarily swap message.from_user by delegating with user_id override
    user_id = user.id

    # 0. Master Admin / Owner Bypass
    if user_id == MASTER_ADMIN_ID or user_id == OWNER_ID:
        return True

    admin_doc = col_admins.find_one({"user_id": user_id})
    if admin_doc:
        if admin_doc.get("is_locked", False):
            return False
        if required_perm:
            perms = admin_doc.get("permissions")
            if perms is not None and required_perm not in perms:
                await message.answer("⛔ <b>ACCESS DENIED</b>\n\nYou do not have permission to access this feature.", parse_mode="HTML")
                return False
        return True

    banned = col_banned_users.find_one({"user_id": user_id})
    if banned:
        return False

    was_banned, attempt_count = await check_spam_and_ban(user_id, user.full_name, user.username, action_name)
    if was_banned:
        return False

    await log_unauthorized_access(user, action_name, attempt_count)
    return False


async def check_authorization(message: types.Message, action_name: str = "access bot", required_perm: str = None) -> bool:
    """
    Universal authorization check for all handlers.
    OPTIMIZED: Single DB query for admins.
    
    Checks:
    1. Master/Owner -> Bypass
    2. Fetch Admin Doc -> Check Lock, Update Info, Check Perms
    3. If Not Admin -> Check Ban, Check Spam/Log
    """
    user_id = message.from_user.id
    
    # 0. Master Admin / Owner Bypass (Always allowed, never banned)
    if user_id == MASTER_ADMIN_ID or user_id == OWNER_ID:
        return True
    
    # 1. Fetch Admin Doc ONCE
    admin_doc = col_admins.find_one({"user_id": user_id})

    # 2. Process Admin
    if admin_doc:
        # A. Check Lock Status
        if admin_doc.get("is_locked", False):
            # Locked admins cannot access anything.
            return False
            
        # B. Update Admin Info (Keep DB Fresh)
        # Check against current to minimize writes (optimization)
        current_name = admin_doc.get("full_name")
        current_username = admin_doc.get("username")
        
        if current_name != message.from_user.full_name or current_username != message.from_user.username:
            try:
                col_admins.update_one(
                    {"user_id": user_id},
                    {"$set": {
                        "full_name": message.from_user.full_name,
                        "username": message.from_user.username,
                        "last_active": now_local()
                    }}
                )
            except Exception as e:
                logger.error(f"Failed to update admin info: {e}")

        # C. Check Permission (if required)
        if required_perm:
            # If permissions not set, allow all (backward compatibility)
            perms = admin_doc.get("permissions")
            if perms is not None and required_perm not in perms:
                await message.answer("⛔ <b>ACCESS DENIED</b>\n\nYou do not have permission to access this feature.", parse_mode="HTML")
                logger.warning(f"Admin {user_id} denied access to {action_name} (Missing: {required_perm})")
                return False
        
        # Log successful authorized access to shared live terminal
        try:
            log_to_terminal(
                action_type=f"✅ {action_name}",
                user_id=user_id,
                user_name=message.from_user.full_name or "",
                details=f"@{message.from_user.username}" if message.from_user.username else f"ID:{user_id}"
            )
        except Exception:
            pass
        return True

    # 3. Process Non-Admin (If we are here, admin_doc is None)
    
    # A. Check ban status
    # We only check this for non-admins because admins are exempt in is_banned() anyway
    banned = col_banned_users.find_one({"user_id": user_id})
    if banned:
        return False  # No response at all for banned users

    # B. Non-admin unauthorized access logic
    was_banned, attempt_count = await check_spam_and_ban(
        user_id,
        message.from_user.full_name,
        message.from_user.username,
        action_name
    )
    
    if was_banned:
        return False  # Silent ban, no response
    
    # Log unauthorized access attempt
    await log_unauthorized_access(
        message.from_user,
        action_name,
        attempt_count
    )
    
    return False  # BLOCK - No access for non-admins


class PDFStates(StatesGroup):
    waiting_for_add_name = State()
    waiting_for_add_link = State()
    waiting_for_edit_search = State()
    waiting_for_edit_field = State()
    waiting_for_edit_value = State()
    waiting_for_delete_search = State()
    waiting_for_delete_confirm = State()
    viewing_list = State()


class AffiliateStates(StatesGroup):
    waiting_for_pdf_selection = State()
    waiting_for_link = State()
    waiting_for_delete_confirm = State()
    viewing_list = State()


class AffiliateDeleteStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_confirm = State()


class MSACodeStates(StatesGroup):
    waiting_for_pdf_selection = State()
    waiting_for_code = State()
    viewing_list = State()


class MSACodeEditStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_new_code = State()


class MSACodeDeleteStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_confirm = State()


class YTStates(StatesGroup):
    waiting_for_title = State()
    waiting_for_link = State()
    waiting_for_pdf_selection = State()
    viewing_list = State()


class YTEditStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_field = State()
    waiting_for_value = State()


class YTDeleteStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_confirm = State()


class IGStates(StatesGroup):
    waiting_for_content_name = State()


class IGEditStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_new_name = State()


class IGDeleteStates(StatesGroup):
    waiting_for_selection = State()
    waiting_for_confirm = State()


class IGListStates(StatesGroup):
    viewing = State()


class IGLinkStates(StatesGroup):
    viewing = State()


class IGAffiliateStates(StatesGroup):
    waiting_for_ig_selection = State()  # Select IG content for affiliate
    waiting_for_link = State()           # Enter affiliate link


class IGAffiliateEditStates(StatesGroup):
    waiting_for_selection = State()      # Select IG content to edit
    waiting_for_new_link = State()       # Enter new affiliate link


class IGAffiliateDeleteStates(StatesGroup):
    waiting_for_selection = State()      # Select IG content to delete affiliate
    waiting_for_confirm = State()        # Confirm deletion


class TutorialPKStates(StatesGroup):
    waiting_for_link = State()            # ADD step 1: waiting for URL input
    waiting_for_link_confirm = State()    # ADD step 2: waiting for reply-KB confirm
    waiting_for_edit_link = State()       # EDIT step 1: waiting for new URL input
    waiting_for_edit_confirm = State()    # EDIT step 2: waiting for reply-KB confirm
    waiting_for_delete_confirm = State()  # DELETE: waiting for reply-KB confirm


class ListStates(StatesGroup):
    viewing_all = State()  # For viewing ALL PDFs
    viewing_ig = State()   # For viewing IG content


class SearchStates(StatesGroup):
    viewing_pdf_list = State()           # Viewing paginated PDF list
    waiting_for_pdf_input = State()      # Waiting for PDF index/name
    viewing_ig_list = State()            # Viewing paginated IG list
    waiting_for_ig_input = State()       # Waiting for IG index/CC code
    waiting_for_reward_input = State()   # Waiting for RW index/code in search


class PDFActionStates(StatesGroup):
    waiting_for_action = State()


class ResetStates(StatesGroup):
    waiting_for_confirm_button = State()
    waiting_for_confirm_text = State()
    waiting_for_final_wipe_code = State()


class BackupResetStates(StatesGroup):
    waiting_for_confirm_button = State()
    waiting_for_confirm_text = State()


class RewardStates(StatesGroup):
    waiting_for_content = State()           # ADD: waiting for reward text/link
    edit_waiting_for_selection = State()    # EDIT: select reward by RW number
    edit_waiting_for_new_content = State()  # EDIT: enter new content
    delete_waiting_for_selection = State()  # DELETE: select reward to remove
    delete_waiting_for_confirm = State()    # DELETE: confirm removal
    viewing_list = State()                  # LIST: paginated browsing state


class MilestoneStates(StatesGroup):
    waiting_for_refs       = State()   # ADD: referral count
    waiting_for_name       = State()   # ADD: milestone name
    waiting_for_badge      = State()   # ADD: badge emoji
    waiting_for_credits    = State()   # ADD: bonus credits
    waiting_for_reward_txt = State()   # ADD: reward text
    edit_select            = State()   # EDIT: select milestone
    edit_field             = State()   # EDIT: choose field
    edit_value             = State()   # EDIT: enter new value
    delete_select          = State()   # DELETE: select
    delete_confirm         = State()   # DELETE: confirm


class StoreStates(StatesGroup):
    waiting_for_name       = State()   # ADD: item name
    waiting_for_desc       = State()   # ADD: description
    waiting_for_cost       = State()   # ADD: credit cost
    waiting_for_btn_name   = State()   # ADD: reply keyboard button label
    waiting_for_reward_txt = State()   # ADD: reward text
    edit_select            = State()   # EDIT: select item
    edit_field             = State()   # EDIT: choose field
    edit_value             = State()   # EDIT: new value
    delete_select          = State()   # DELETE: select
    delete_confirm         = State()   # DELETE: confirm
    list_select            = State()   # LIST: select item to view content
    viewing_detail         = State()   # LIST: full-detail view of a single reward


class ScheduleStates(StatesGroup):
    waiting_for_pdf     = State()   # SCHEDULE: PDF index / MSA code
    waiting_for_ig      = State()   # SCHEDULE: IG CC code / number
    waiting_for_time    = State()   # SCHEDULE: go-live date/time
    release_select      = State()   # VIEW: pick a scheduled item to release now


class AnalyticsStates(StatesGroup):
    viewing_analytics = State()
    viewing_category = State()


class BackupStates(StatesGroup):
    viewing_backup_menu      = State()
    waiting_for_json_file    = State()  # UPLOAD DATA restore
    viewing_history          = State()  # paginated backup history
    selecting_download       = State()  # browse MSANodeBackups to download
    selecting_gdrive_upload  = State()  # browse MSANodeBackups to GDrive-upload


class Bot3BackupStates(StatesGroup):
    # 📊 BACKUP STATUS
    status_viewing        = State()
    # 💾 DOWNLOAD BACKUP
    dl_month_select       = State()
    dl_format_select      = State()
    # 📤 UPLOAD BACKUP
    upload_db_choice      = State()
    upload_file_wait      = State()
    upload_restore_choice = State()  # Choose: restore previous codes or assign new
    # 📜 HISTORY
    history_viewing       = State()
    # ☁️ GDRIVE SYSTEM
    gdrive_month_select   = State()
    gdrive_ttl_confirm    = State()
    # ⏳ ACTIVATE TTL
    ttl_month_select      = State()
    ttl_active_toggle     = State()
    # 🗑️ RESET BACKUP DATA
    reset_target_select   = State()
    reset_confirm1        = State()
    reset_confirm2        = State()
    # 🔄 RESTORE DATA
    restore_confirm1      = State()
    restore_confirm2      = State()


class AdminManagementStates(StatesGroup):
    waiting_for_new_admin_id = State()
    waiting_for_remove_admin_id = State()
    viewing_admin_list = State()
    waiting_for_ban_user_id = State()
    waiting_for_unban_user_id = State()


class AdminPermissionStates(StatesGroup):
    waiting_for_admin_selection = State()
    configuring_permissions = State()


class AdminRoleStates(StatesGroup):
    waiting_for_admin_selection = State()
    waiting_for_role_selection = State()
    waiting_for_owner_password = State() # For Ownership Transfer
    waiting_for_owner_confirm = State() # For Ownership Transfer Confirm
    waiting_for_owner_second_confirm = State() # For Double Confirmation


class AdminAuthStates(StatesGroup):
    """Password gate states — used once per session when owner sends /start"""
    pw_first  = State()   # First password entry
    pw_second = State()   # Confirmation entry


def get_cancel_keyboard():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ CANCEL")]], resize_keyboard=True)


async def reindex_all_pdfs():
    """
    Re-index all PDFs to have sequential indices starting from 1, with no gaps.
    This ensures proper ordering after deletions.
    """
    try:
        # Get all PDFs sorted by current index
        all_pdfs = list(col_pdfs.find().sort("index", 1))
        
        # Re-assign indices sequentially
        for new_index, pdf in enumerate(all_pdfs, start=1):
            if pdf["index"] != new_index:
                col_pdfs.update_one(
                    {"_id": pdf["_id"]},
                    {"$set": {"index": new_index}}
                )
        
        logger.info(f"Re-indexed {len(all_pdfs)} PDFs successfully")
        return len(all_pdfs)
    except Exception as e:
        logger.error(f"Error re-indexing PDFs: {e}")
        return 0


async def reindex_all_ig_cc():
    """
    Re-number all IG CC entries sequentially (CC1, CC2, CC3…) with no gaps.
    Sorted by existing cc_number so the relative order is preserved.
    Uses a two-phase approach to avoid unique-index conflicts:
      Phase 1 — shift all existing cc_numbers to a safe high range (10000+)
      Phase 2 — assign the final sequential numbers
    This guarantees no duplicate key violation during reindexing.
    """
    try:
        all_ig = list(col_ig_content.find().sort("cc_number", 1))
        if not all_ig:
            return 0

        # Phase 1: move every document to a guaranteed-unique temporary number
        # (10000 + original position) so no two docs share a cc_number during the swap
        for temp_idx, item in enumerate(all_ig, start=10001):
            col_ig_content.update_one(
                {"_id": item["_id"]},
                {"$set": {"cc_number": temp_idx, "cc_code": f"CC{temp_idx}"}}
            )

        # Phase 2: assign the final sequential numbers CC1, CC2, CC3…
        for new_num, item in enumerate(all_ig, start=1):
            col_ig_content.update_one(
                {"_id": item["_id"]},
                {"$set": {"cc_number": new_num, "cc_code": f"CC{new_num}"}}
            )

        logger.info(f"Reindexed {len(all_ig)} IG CC entries successfully")
        return len(all_ig)
    except Exception as e:
        logger.error(f"Error reindexing IG CC: {e}")
        return 0


async def get_next_pdf_index():
    latest = col_pdfs.find_one(sort=[("index", -1)])
    return (latest["index"] + 1) if latest else 1


def validate_msa_code(code):
    """
    Validates MSA code format: MSA + exactly 4 digits.
    Returns (is_valid: bool, error_msg: str)
    """
    code = (code or "").strip().upper()
    if not code:
        return False, "⚠️ Code cannot be empty."
    
    if not re.fullmatch(r'^MSA\d{4}$', code):
        return False, "⚠️ Invalid format. Use exactly 4 digits, e.g. MSA1234"
    
    return True, ""


def is_msa_code_duplicate(code, exclude_pdf_id=None):
    """
    Check if MSA code already exists in database
    exclude_pdf_id: ObjectId to exclude from check (for edit operations)
    """
    query = {"msa_code": code}
    if exclude_pdf_id:
        from bson.objectid import ObjectId
        query["_id"] = {"$ne": ObjectId(exclude_pdf_id)}
    
    return col_pdfs.find_one(query) is not None


def generate_unique_msa_code():
    """Generate a random unique MSA code (non-sequential, no repeats)."""
    rng = random.SystemRandom()

    # Strict pool: 4-digit auto IDs (MSA1000..MSA9999).
    for _ in range(30000):
        code = f"MSA{rng.randint(1000, 9999)}"
        if not is_msa_code_duplicate(code):
            return code

    raise RuntimeError("MSA code pool exhausted (MSA1000-MSA9999)")


def repair_missing_duplicate_msa_codes():
    """Backfill missing/invalid/duplicate MSA codes at startup."""
    repaired = 0
    seen = set()

    docs = list(col_pdfs.find({}, {"_id": 1, "msa_code": 1}))
    for doc in docs:
        code = (doc.get("msa_code") or "").strip().upper()
        valid = bool(re.fullmatch(r"^MSA\d{4}$", code))

        if valid and code not in seen:
            seen.add(code)
            continue

        for _ in range(20):
            new_code = generate_unique_msa_code()
            try:
                res = col_pdfs.update_one(
                    {"_id": doc["_id"]},
                    {"$set": {"msa_code": new_code}}
                )
                if res.modified_count:
                    repaired += 1
                seen.add(new_code)
                break
            except DuplicateKeyError:
                continue

    return repaired


def randomize_non_4_digit_msa_codes():
    """Replace non-4-digit legacy MSA IDs with strict random 4-digit IDs."""
    migrated = 0
    docs = list(col_pdfs.find({"msa_code": {"$exists": True, "$not": {"$regex": r"^MSA\d{4}$"}}}, {"_id": 1, "msa_code": 1}))
    for doc in docs:
        for _ in range(20):
            new_code = generate_unique_msa_code()
            try:
                res = col_pdfs.update_one({"_id": doc["_id"]}, {"$set": {"msa_code": new_code}})
                if res.modified_count:
                    migrated += 1
                break
            except DuplicateKeyError:
                continue
    return migrated


def ensure_unique_msa_code_index():
    """Ensure DB-level uniqueness for msa_code so duplicates can never persist."""
    try:
        col_pdfs.create_index("msa_code", unique=True, sparse=True, name="pdf_msa_code_unique")
        return
    except Exception as first_err:
        msg = str(first_err).lower()
        if "already exists" not in msg and "indexkeyspecsconflict" not in msg and "equivalent" not in msg:
            raise

    for idx_name in ("pdf_msa_code", "pdf_msa_code_1", "pdf_msa_code_unique"):
        try:
            col_pdfs.drop_index(idx_name)
        except Exception:
            pass

    col_pdfs.create_index("msa_code", unique=True, sparse=True, name="pdf_msa_code_unique")


async def attempt_db_recovery():
    """
    Emergency recovery function: called when handlers detect empty collections.
    Attempts to reconnect to MongoDB and verify data accessibility.
    Returns (success, pdf_count, ig_count)
    """
    logger.info("[RECOVERY] Attempting database recovery...")
    print("[RECOVERY] Attempting database recovery...")
    
    try:
        # Verify and reconnect if needed
        try:
            client.admin.command('ping')
            logger.info("[RECOVERY] ✅ Database ping successful")
        except Exception:
            logger.info("[RECOVERY] Ping failed, cycling connection pool...")
            connect_db(is_reconnect=True)
        
        # Verify collections exist
        collections = db.list_collection_names()
        logger.info(f"[RECOVERY] Available collections: {collections}")
        
        # Count documents in critical collections
        pdf_count = col_pdfs.count_documents({})
        ig_count = col_ig_content.count_documents({})
        
        logger.info(f"[RECOVERY] bot3_pdfs: {pdf_count} documents")
        logger.info(f"[RECOVERY] bot3_ig_content: {ig_count} documents")
        
        if pdf_count > 0 and ig_count > 0:
            logger.info("[RECOVERY] ✅ Data recovery successful!")
            print("[RECOVERY] ✅ Data recovery successful!")
            return (True, pdf_count, ig_count)
        else:
            logger.warning(f"[RECOVERY] ⚠️ Collections still empty after recovery. PDF:{pdf_count}, IG:{ig_count}")
            print(f"[RECOVERY] ⚠️ Collections still empty. PDF:{pdf_count}, IG:{ig_count}")
            return (False, pdf_count, ig_count)
            
    except Exception as recovery_err:
        logger.error(f"[RECOVERY] ❌ Recovery failed: {recovery_err}")
        print(f"[RECOVERY] ❌ Recovery failed: {recovery_err}")
        return (False, 0, 0)


async def find_latest_backup_file():
    """
    Find the most recent backup ZIP file in /backups folder
    Returns (backup_path, creation_timestamp) or (None, None) if not found
    """
    from pathlib import Path
    
    backups_dir = Path("backups")
    if not backups_dir.exists():
        return None, None
    
    backup_files = sorted(
        backups_dir.glob("Backup_*.zip"),
        key=lambda p: p.stat().st_mtime,
        reverse=True
    )
    
    if backup_files:
        latest = backup_files[0]
        mtime = latest.stat().st_mtime
        from datetime import datetime
        created = datetime.fromtimestamp(mtime)
        logger.info(f"[RECOVERY] Found latest backup: {latest.name} (created {created})")
        return str(latest), created
    
    return None, None


def get_next_cc_code():
    """
    Generate next CC code (CC1, CC2, CC3...) with no gaps
    Finds the highest existing CC number and returns next
    """
    # Get all IG content sorted by CC code
    all_content = list(col_ig_content.find().sort("cc_number", 1))
    
    if not all_content:
        return "CC1", 1
    
    # Get the highest CC number
    highest = max(content['cc_number'] for content in all_content)
    next_number = highest + 1
    return f"CC{next_number}", next_number


def get_next_rw_code():
    """
    Generate next RW code filling the lowest available gap.
    Examples: RW1,RW3 exist → returns RW2. RW1,RW2,RW3 exist → returns RW4.
    """
    existing = sorted([r["rw_number"] for r in col_rewards.find({}, {"rw_number": 1})])
    # Walk from 1 upward, find first gap
    for i, n in enumerate(existing, 1):
        if n != i:
            return f"RW{i}", i
    next_num = len(existing) + 1
    return f"RW{next_num}", next_num


def is_ig_name_duplicate(name, exclude_id=None):
    """
    Check if IG content name already exists
    exclude_id: ObjectId to exclude from check (for edit operations)
    """
    query = {"name": {"$regex": f"^{re.escape(name)}$", "$options": "i"}}  # Case-insensitive exact match
    if exclude_id:
        from bson.objectid import ObjectId
        query["_id"] = {"$ne": ObjectId(exclude_id)}
    
    return col_ig_content.find_one(query) is not None


def split_text_chunks(text: str, chunk_size: int = 3800):
    """Split text into Telegram-safe chunks, preferring line boundaries."""
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    current = ""

    for line in text.splitlines(keepends=True):
        if len(line) > chunk_size:
            if current:
                chunks.append(current)
                current = ""
            for i in range(0, len(line), chunk_size):
                chunks.append(line[i:i + chunk_size])
            continue

        if len(current) + len(line) > chunk_size:
            chunks.append(current)
            current = line
        else:
            current += line

    if current:
        chunks.append(current)

    return chunks


async def send_chunked_message(
    message: types.Message,
    text: str,
    reply_markup=None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = False,
    chunk_size: int = 3800,
):
    """Send long text safely; only the final chunk keeps the reply keyboard.
    If HTML parse fails (unclosed tags from user content), auto-retries as plain text."""
    from aiogram.exceptions import TelegramBadRequest
    import re as _re
    parts = split_text_chunks(text, chunk_size=chunk_size)
    for i, part in enumerate(parts):
        kb = reply_markup if i == len(parts) - 1 else None
        try:
            await message.answer(
                part,
                reply_markup=kb,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            )
        except TelegramBadRequest as _html_err:
            if "can't parse entities" in str(_html_err).lower() or "bad request" in str(_html_err).lower():
                # Strip all HTML tags and retry as plain text
                plain = _re.sub(r'<[^>]+>', '', part)
                try:
                    await message.answer(
                        plain,
                        reply_markup=kb,
                        parse_mode=None,
                        disable_web_page_preview=disable_web_page_preview,
                    )
                except Exception:
                    pass  # Silent fail on last resort
            else:
                raise


async def send_ig_list_view(message: types.Message, page=0, mode="list"):
    """
    Display paginated IG content list
    modes: 'list', 'edit', 'delete', 'ig_affiliate_select', 'ig_affiliate_edit', 'ig_affiliate_delete'
    """
    limit = 5  # Changed to 5 items per page
    skip = page * limit
    
    # Filter based on mode
    if mode == "ig_affiliate_select":
        # Show ONLY content that does NOT have an affiliate link
        query = {"$or": [{"affiliate_link": {"$exists": False}}, {"affiliate_link": ""}]}
    elif mode in ["ig_affiliate_edit", "ig_affiliate_delete"]:
        query = {"affiliate_link": {"$exists": True, "$ne": ""}}
    else:
        query = {}
    
    total = col_ig_content.count_documents(query)
    cursor = col_ig_content.find(query).sort("cc_number", 1).skip(skip).limit(limit)
    contents = list(cursor)
    
    # Header & Keyboard Setup
    if mode == "edit":
        title = "✏️ <b>EDIT IG CONTENT</b> - Select by Index or CC Code"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "delete":
        title = "🗑️ <b>DELETE IG CONTENT</b> - Select by Index or CC Code"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "ig_affiliate_select":
        title = "📎 <b>SELECT IG FOR AFFILIATE</b> - Select by Index or CC Code"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "ig_affiliate_edit":
        title = "✏️ <b>EDIT AFFILIATE LINK</b> - Select by Index or CC Code"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "ig_affiliate_delete":
        title = "🗑️ <b>DELETE AFFILIATE LINK</b> - Select by Index or CC Code"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    else:
        title = "📸 <b>IG CONTENT LIST</b>"
        cancel_btn = KeyboardButton(text="⬅️ BACK TO IG MENU")
    
    if not contents:
        msg = "⚠️ <b>No IG Content found.</b>\nAdd one first!"
        await message.answer(msg, reply_markup=ReplyKeyboardMarkup(keyboard=[[cancel_btn]], resize_keyboard=True), parse_mode="HTML")
        return
    
    text = f"{title} (Page {page+1})\nResult {skip+1}-{min(skip+len(contents), total)} of {total}\n━━━━━━━━━━━━━━━━━━━━\n"
    for idx, content in enumerate(contents, start=1):
        display_index = skip + idx
        # Display index, CC code, and content name
        content_name = content.get('name', 'Unnamed')
        if len(content_name) > 25:
            content_name = content_name[:25] + "..."
        text += f"{display_index}. {content['cc_code']} - {content_name}"
        
        # Affiliate Status Logic
        has_affiliate = content.get("affiliate_link", "") != ""
        if mode in ["ig_affiliate_select", "ig_affiliate_edit", "ig_affiliate_delete"]:
             text += f" {'🔗' if has_affiliate else '⚠️'}"
        else:
             # Normal modes: Show explicit status
             status = "✅" if has_affiliate else "❌"
             text += f" | Aff: {status}"
        
        text += "\n"
    
    # Pagination — each mode gets its OWN prefix so NEXT/PREV buttons
    # never collide with the pdf_pagination_handler (which catches bare NEXT/PREV).
    _IG_PREFIX_MAP = {
        "list":               "_IG",
        "delete":             "_IGDEL",
        "edit":               "_IGEDIT",
        "ig_affiliate_select": "_IGAFFS",
        "ig_affiliate_edit":   "_IGAFFE",
        "ig_affiliate_delete": "_IGAFFD",
    }
    nav_prefix = _IG_PREFIX_MAP.get(mode, "_IG")
    buttons = []
    if page > 0: buttons.append(KeyboardButton(text=f"⬅️ PREV{nav_prefix} {page}"))
    if (skip + limit) < total: buttons.append(KeyboardButton(text=f"➡️ NEXT{nav_prefix} {page+2}"))
    
    keyboard = []
    if buttons: keyboard.append(buttons)
    keyboard.append([cancel_btn])
    
    await send_chunked_message(
        message,
        text,
        reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def send_pdf_list_view(message: types.Message, page=0, mode="list"):
    """
    Helper to display paginated PDF list.
    modes: 'list', 'edit', 'delete', 'affiliate_select', 'affiliate_delete', 
           'msa_add_select', 'msa_edit_select', 'msa_delete', 'list_msa',
           'yt_add_select', 'yt_edit_select', 'yt_delete', 'list_yt'
    """
    limit = 5  # User requested 5 at a time
    skip = page * limit
    
    # query modification based on mode
    query = {}
    if mode == "affiliate_delete" or mode == "list_affiliate" or mode == "affiliate_edit_select":
        query = {"affiliate_link": {"$exists": True, "$ne": ""}}
    elif mode == "affiliate_add_select":
        # PDFs that DO NOT have an affiliate link (field missing, null, or empty string)
        query = {"$or": [
            {"affiliate_link": {"$exists": False}},
            {"affiliate_link": None},
            {"affiliate_link": ""}
        ]}
    elif mode == "msa_add_select":
        # Since all PDFs now auto-generate MSA codes, we display ALL PDFs so users can Replace/Override them.
        query = {}
    elif mode == "msa_edit_select" or mode == "msa_delete" or mode == "list_msa":
        # PDFs that HAVE MSA code
        query = {"msa_code": {"$exists": True, "$ne": ""}}
    elif mode == "yt_add_select":
        # PDFs that DO NOT have YT data
        query = {"$or": [
            {"yt_title": {"$exists": False}},
            {"yt_title": None},
            {"yt_title": ""}
        ]}
    elif mode == "yt_add_select":
        # PDFs that DO NOT have YT data
        query = {"$or": [
            {"yt_title": {"$exists": False}},
            {"yt_title": None},
            {"yt_title": ""}
        ]}
    elif mode == "yt_edit_select" or mode == "yt_delete" or mode == "list_yt":
        # PDFs that HAVE YT data
        query = {"yt_title": {"$exists": True, "$ne": ""}}

    total = col_pdfs.count_documents(query)
    
    cursor = col_pdfs.find(query).sort("index", 1).skip(skip).limit(limit)
    pdfs = list(cursor)
    
    # Header & Keyboard Setup
    if mode == "edit":
        title = "✏️ <b>EDIT PDF</b> - Select by Index or Name"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "delete":
        title = "🗑️ <b>DELETE PDF</b> - Select by Index or Name"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "affiliate_add_select":
        title = "💸 <b>ADD AFFILIATE LINK</b> - Select PDF (No Link)"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "affiliate_edit_select":
        title = "✏️ <b>EDIT AFFILIATE LINK</b> - Select PDF"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "affiliate_delete":
        title = "🗑️ <b>DELETE AFFILIATE LINK</b> - Select PDF"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "list_affiliate":
        title = "💸 <b>AFFILIATE LINKS LIST</b>"
        cancel_btn = KeyboardButton(text="⬅️ BACK TO AFFILIATE MENU")
    elif mode == "msa_add_select":
        title = "🔑 <b>REPLACE MSA CODE</b> - Select PDF to Override"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "msa_edit_select":
        title = "✏️ <b>EDIT MSA CODE</b> - Select PDF"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "msa_delete":
        title = "🗑️ <b>DELETE MSA CODE</b> - Select PDF"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "list_msa":
        title = "🔑 <b>MSA CODES LIST</b>"
        cancel_btn = KeyboardButton(text="⬅️ BACK TO CODE MENU")
    elif mode == "yt_add_select":
        title = "▶️ <b>ADD YT LINK</b> - Select PDF (No YT)"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "yt_add_select":
        title = "▶️ <b>ADD YT LINK</b> - Select PDF (No YT)"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "yt_edit_select":
        title = "✏️ <b>EDIT YT LINK</b> - Select PDF"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "yt_delete":
        title = "🗑️ <b>DELETE YT LINK</b> - Select PDF"
        cancel_btn = KeyboardButton(text="❌ CANCEL")
    elif mode == "list_yt":
        title = "▶️ <b>YT LINKS LIST</b>"
        cancel_btn = KeyboardButton(text="⬅️ BACK TO YT MENU")
    else:
        title = "📂 <b>PDF LIST</b>"
        cancel_btn = KeyboardButton(text="⬅️ BACK TO PDF MENU")

    if not pdfs:
        msg = f"📂 No PDFs found matching criteria.\nTotal: {total}"
        if mode == "affiliate_add_select":
            msg = "⚠️ <b>All existing PDFs already have Affiliate Links!</b>\nPlease add a new PDF first."
        elif mode == "affiliate_edit_select":
            msg = "⚠️ <b>No Affiliate Links found to edit.</b>\nAdd one first!"
        elif mode == "msa_add_select":
            msg = "⚠️ <b>All existing PDFs already have MSA Codes!</b>\nPlease add a new PDF first."
        elif mode == "msa_edit_select":
            msg = "⚠️ <b>No MSA Codes found to edit.</b>\nAdd one first!"
        elif mode == "msa_delete" or mode == "list_msa":
            msg = "⚠️ <b>No MSA Codes found.</b>\nAdd one first!"
        elif mode == "yt_add_select":
            msg = "⚠️ <b>All existing PDFs already have YT Links!</b>\nPlease add a new PDF first."
        elif mode == "yt_edit_select":
            msg = "⚠️ <b>No YT Links found to edit.</b>\nAdd one first!"
        elif mode == "yt_delete" or mode == "list_yt":
            msg = "⚠️ <b>No YT Links found.</b>\nAdd one first!"
            
        await message.answer(msg, reply_markup=ReplyKeyboardMarkup(keyboard=[[cancel_btn]], resize_keyboard=True), parse_mode="HTML")
        return

    text = f"<b>{title} (Page {page+1})</b>\nTotal: {total}\n━━━━━━━━━━━━━━━━━━━━\n"
    
    # Use sequential numbering for list modes, actual index for others
    use_sequential = mode in ["list_affiliate", "list_msa", "list_yt", "yt_delete"]
    
    for idx, pdf in enumerate(pdfs, start=1):
        # Display index: sequential for list modes, actual for operation modes
        display_index = skip + idx if use_sequential else pdf['index']
        
        clean_name = pdf['name'].replace('<', '&lt;').replace('>', '&gt;')
        text += f"<b>{display_index}.</b> <code>{clean_name}</code>\n"
        text += f"🔗 Link: {pdf['link']}\n"
        
        # Show different fields based on mode
        if mode.startswith("yt_") or mode == "list_yt":
            # YT modes: Show ONLY Index, PDF Name, PDF Link (NO affiliate or MSA code)
            yt_title = pdf.get('yt_title', 'Not Set')
            yt_link = pdf.get('yt_link', 'Not Set')
            # Always show YT Title and Link (even if "Not Set")
            text += f"▶️ YT Title: {yt_title}\n"
            text += f"🔗 YT Link: {yt_link}\n\n"
        elif mode.startswith("msa_") or mode == "list_msa":
            aff_link = pdf.get('affiliate_link', 'Not Set')
            text += f"💸 AFF LINK: {aff_link}\n"
            
            # Show MSA Code if it exists
            msa_code = pdf.get('msa_code', 'Not Set')
            text += f"🔑 MSA CODE: {msa_code}\n\n"
        else:
            # Show Affiliate Link (Always, as requested)
            aff_link = pdf.get('affiliate_link', 'Not Set')
            text += f"💸 AFF LINK: {aff_link}\n\n"
    
    # Pagination
    buttons = []
    # Prefix mapping for different modes to handle callbacks/text correctly if needed
    # But since we use text-based handling, we just need unique text or state-based handling.
    # We will use "PREV" and "NEXT" generally, and the handlers will interpret based on state.
    # EXCEPT for strict list modes where there is no state.
    
    nav_prefix = ""
    if mode == "list_affiliate":
        nav_prefix = "_AFF"
    elif mode == "list_msa":
        nav_prefix = "_MSA"
    elif mode == "list_yt":
        nav_prefix = "_YT"
    
    if page > 0: buttons.append(KeyboardButton(text=f"⬅️ PREV{nav_prefix} {page}"))
    if (skip + limit) < total: buttons.append(KeyboardButton(text=f"➡️ NEXT{nav_prefix} {page+2}"))
    
    keyboard = []
    if buttons: keyboard.append(buttons)
    keyboard.append([cancel_btn])
    
    await send_chunked_message(
        message,
        text,
        reply_markup=ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def get_main_menu(user_id: int):
    """Bot 3 Main Menu Structure - Dynamically Filtered"""
    
    # 1. Master Admin sees EVERYTHING
    if user_id == MASTER_ADMIN_ID:
        keyboard = [
            [KeyboardButton(text="📋 LIST"), KeyboardButton(text="➕ ADD")],
            [KeyboardButton(text="🔍 SEARCH"), KeyboardButton(text="🔗 LINKS")],
            [KeyboardButton(text="📊 ANALYTICS"), KeyboardButton(text="🩺 DIAGNOSIS")],
            [KeyboardButton(text="🖥️ TERMINAL"), KeyboardButton(text="💾 BACKUP DATA")],
            [KeyboardButton(text="👥 ADMINS"), KeyboardButton(text="💳 CREDIT MANAGEMENT")],
            [KeyboardButton(text="📚 BOT GUIDE")]
        ]
        return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

    # 2. Check Admin Permissions
    admin = col_admins.find_one({"user_id": user_id})
    if not admin:
        # Fallback for non-admins (Access Control should block them anyway)
        return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📚 BOT GUIDE")]], resize_keyboard=True)
        
    perms = admin.get("permissions")
    
    # If permissions are NOT set (None) -> Default to SAFE ACCESS (No Admin/Reset)
    if perms is None:
        perms = DEFAULT_SAFE_PERMISSIONS
        
    # 3. Filter Buttons based on Permissions
    buttons = []
    
    # Define mapping and order
    # Row 1
    if "can_list" in perms: buttons.append("📋 LIST")
    if "can_add" in perms: buttons.append("➕ ADD")
    
    # Row 2
    if "can_search" in perms: buttons.append("🔍 SEARCH")
    if "can_links" in perms: buttons.append("🔗 LINKS")
    
    # Row 3
    if "can_analytics" in perms: buttons.append("📊 ANALYTICS")
    if "can_diagnosis" in perms: buttons.append("🩺 DIAGNOSIS")
    
    # Row 4
    if "can_terminal" in perms: buttons.append("🖥️ TERMINAL")
    if "can_backup" in perms: buttons.append("💾 BACKUP DATA")
    
    # Row 5 (Admins / Reset)
    if "can_manage_admins" in perms: buttons.append("👥 ADMINS")
    if "can_credit" in perms: buttons.append("💳 CREDIT MANAGEMENT")
    
    # Always add Guide
    buttons.append("📚 BOT GUIDE")
    
    # Build Keyboard (Two columns)
    keyboard = []
    row = []
    for btn_text in buttons:
        row.append(KeyboardButton(text=btn_text))
        if len(row) == 2:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
        
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_add_menu():
    """Add Menu Structure"""
    keyboard = [
        [KeyboardButton(text="📄 PDF"), KeyboardButton(text="💸 AFFILIATE")],
        [KeyboardButton(text="🔑 CODE"), KeyboardButton(text="▶️ YT")],
        [KeyboardButton(text="📸 IGCC"), KeyboardButton(text="🎁 REWARD")],
        [KeyboardButton(text="🎬 TUTORIAL")],
        [KeyboardButton(text="⬅️ BACK TO MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_pdf_menu():
    """PDF Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="➕ ADD PDF"), KeyboardButton(text="✏️ EDIT PDF")],
        [KeyboardButton(text="🗑️ DELETE PDF"), KeyboardButton(text="📋 LIST PDF")],
        [KeyboardButton(text="⏰ SCHEDULED DROPS"), KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_affiliate_menu():
    """Affiliate Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="➕ ADD AFFILIATE"), KeyboardButton(text="✏️ EDIT AFFILIATE")],
        [KeyboardButton(text="🗑️ DELETE AFFILIATE"), KeyboardButton(text="📋 LIST AFFILIATE")],
        [KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_code_menu():
    """Code Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="✏️ EDIT CODE"), KeyboardButton(text="🗑️ DELETE CODE")],
        [KeyboardButton(text="📋 LIST CODE"), KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_yt_menu():
    """YT Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="➕ ADD YT LINK"), KeyboardButton(text="✏️ EDIT YT LINK")],
        [KeyboardButton(text="🗑️ DELETE YT LINK"), KeyboardButton(text="📋 LIST YT LINK")],
        [KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_links_menu():
    """Links Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="\U0001f4d1 ALL PDF"), KeyboardButton(text="\U0001f4f8 IG CC")],
        [KeyboardButton(text="\U0001f3e0 HOME YT")],
        [KeyboardButton(text="\u2b05\ufe0f BACK TO MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_admin_config_menu():
    """Admin Configuration Menu Structure"""
    keyboard = [
        [KeyboardButton(text="➕ NEW ADMIN"), KeyboardButton(text="➖ REMOVE ADMIN")],
        [KeyboardButton(text="🔐 PERMISSIONS"), KeyboardButton(text="👔 ROLES")],
        [KeyboardButton(text="🔒 LOCK/UNLOCK"), KeyboardButton(text="🚫 BAN CONFIG")],
        [KeyboardButton(text="📋 LIST ADMINS")],
        [KeyboardButton(text="🏠 MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_ban_config_menu():
    """Ban Configuration Menu Structure"""
    keyboard = [
        [KeyboardButton(text="🚫 BAN USER"), KeyboardButton(text="✅ UNBAN USER")],
        [KeyboardButton(text="📋 LIST BANNED")],
        [KeyboardButton(text="⬅️ BACK TO ADMIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_roles_menu():
    """Roles Menu Structure"""
    keyboard = [
        [KeyboardButton(text="👑 OWNER")],
        [KeyboardButton(text="👨‍💼 MANAGER"), KeyboardButton(text="👔 ADMIN")],
        [KeyboardButton(text="🛡️ MODERATOR"), KeyboardButton(text="👨‍💻 SUPPORT")],
        [KeyboardButton(text="❌ CANCEL")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_analytics_menu():
    """Analytics Menu Structure — upgraded with Top Content & Affiliate Revenue reports."""
    keyboard = [
        [KeyboardButton(text="📊 OVERVIEW"), KeyboardButton(text="🔥 TOP CONTENT")],
        [KeyboardButton(text="💰 AFFILIATE REPORT"), KeyboardButton(text="🏷️ TAG SEARCH")],
        [KeyboardButton(text="📄 PDF Clicks"), KeyboardButton(text="💸 Affiliate Clicks")],
        [KeyboardButton(text="📸 IG Start Clicks"), KeyboardButton(text="▶️ YT Start Clicks")],
        [KeyboardButton(text="📸 IG CC Start Clicks"), KeyboardButton(text="🔑 YT Code Start Clicks")],
        [KeyboardButton(text="🤝 Referral Overview"), KeyboardButton(text="🆔 MSA ID POOL")],
        [KeyboardButton(text="⬅️ BACK TO MAIN MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_backup_menu():
    """Bot 3 Backup menu — exact 6-row parity with Bot 2 Backup menu."""
    keyboard = [
        [KeyboardButton(text="🔥 FORCE BACKUP NOW"),  KeyboardButton(text="🔄 RESTORE DATA")],
        [KeyboardButton(text="💾 DOWNLOAD BACKUP"),   KeyboardButton(text="📤 UPLOAD BACKUP")],
        [KeyboardButton(text="☁️ GDRIVE SYSTEM"),     KeyboardButton(text="📊 BACKUP STATUS")],
        [KeyboardButton(text="📜 HISTORY"),            KeyboardButton(text="⏳ ACTIVATE TTL")],
        [KeyboardButton(text="🔄 REORGANISE GDRIVE"), KeyboardButton(text="🗑️ RESET BACKUP DATA")],
        [KeyboardButton(text="📖 BACKUP GUIDE"),      KeyboardButton(text="⬅️ MAIN MENU")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def generate_alphanumeric(length=8):
    chars = string.ascii_letters + string.digits
    return "".join(random.SystemRandom().choice(chars) for _ in range(length))


def generate_digits(length=8):
    return "".join(random.SystemRandom().choice(string.digits) for _ in range(length))


def parse_multi_selection_tokens(raw_text: str, max_items: int = 15) -> list[str]:
    """
    Parse single or multi-item selections like '1, 2, 3', '1 2 3', '1-4', 'CC1, CC3', 'MSA101, MSA202'
    into an ordered, deduplicated list of tokens (capped at max_items).
    If input is a plain multi-word title/keyword, returns [raw_text.strip()].
    """
    text = (raw_text or "").strip()
    if not text:
        return []
    # Split on commas, semicolons, newlines, or whitespace
    parts = [p.strip() for p in re.split(r"[,;\s]+", text) if p.strip()]
    if len(parts) == 1:
        # Check single range like "1-5"
        m = re.match(r"^(\d+)\s*-\s*(\d+)$", parts[0])
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo <= hi:
                return [str(n) for n in range(lo, min(hi + 1, lo + max_items))]
        return [text]

    # Only treat as multi-item selection if EVERY token looks like a number, range (1-3), or code (CC1 / MSA101 / RW1 / PK1)
    token_rx = re.compile(r"^(\d+|\d+-\d+|(?:CC|MSA|RW|PK)\d+)$", re.IGNORECASE)
    if not all(token_rx.match(p) for p in parts):
        return [text]

    expanded: list[str] = []
    seen: set[str] = set()
    for p in parts:
        m = re.match(r"^(\d+)-(\d+)$", p)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            for n in range(lo, min(hi + 1, lo + max_items)):
                k = str(n)
                if k not in seen:
                    seen.add(k)
                    expanded.append(k)
                    if len(expanded) >= max_items:
                        return expanded
        else:
            key = p.upper()
            if key not in seen:
                seen.add(key)
                expanded.append(p)
                if len(expanded) >= max_items:
                    return expanded
    return expanded


def generate_unique_pdf_start_code(field_name: str, length: int = 8, alphanumeric: bool = False) -> str:
    """Generate a DB-unique start code for a specific PDF code field."""
    chars = (string.ascii_letters + string.digits) if alphanumeric else string.digits
    rng = random.SystemRandom()
    for _ in range(5000):
        candidate = "".join(rng.choice(chars) for _ in range(length))
        exists = col_pdfs.find_one({field_name: candidate}, {"_id": 1})
        if not exists:
            return candidate
    raise RuntimeError(f"Unable to allocate unique code for field '{field_name}'")


async def ensure_pdf_codes(pdf):
    """Ensure PDF has all start codes"""
    updates = {}
    if not pdf.get("ig_start_code"):
        updates["ig_start_code"] = generate_unique_pdf_start_code("ig_start_code", length=8, alphanumeric=True)
    if not pdf.get("yt_start_code"):
        updates["yt_start_code"] = generate_unique_pdf_start_code("yt_start_code", length=8, alphanumeric=False)
    if not pdf.get("aff_start_code"):
        updates["aff_start_code"] = generate_unique_pdf_start_code("aff_start_code", length=8, alphanumeric=False)
    if not pdf.get("orig_start_code"):
        updates["orig_start_code"] = generate_unique_pdf_start_code("orig_start_code", length=8, alphanumeric=False)
    
    if updates:
        col_pdfs.update_one({"_id": pdf["_id"]}, {"$set": updates})
        return {**pdf, **updates}
    return pdf


async def ensure_pdf_msa_code(pdf) -> str:
    """Ensure a PDF has a valid unique MSA code and return it.

    Uses count_documents instead of exclude_pdf_id to avoid false-duplicate
    detection when the in-memory _id is a string but MongoDB stores ObjectId.
    """
    code = (pdf.get("msa_code") or "").strip().upper()
    is_valid = bool(re.fullmatch(r"^MSA\d{4}$", code))

    if is_valid:
        # Exactly 1 doc has this code → it is uniquely this PDF → keep it.
        count = col_pdfs.count_documents({"msa_code": code})
        if count == 1:
            return code
        if count == 0:
            # Not yet written to DB — write it now and return
            try:
                col_pdfs.update_one({"_id": pdf["_id"]}, {"$set": {"msa_code": code}})
                return code
            except Exception:
                pass  # Conflict → fall through to generate new

    # Generate a fresh unique code (genuine duplicate or invalid/missing)
    for _ in range(20):
        candidate = generate_unique_msa_code()
        try:
            col_pdfs.update_one({"_id": pdf["_id"]}, {"$set": {"msa_code": candidate}})
            return candidate
        except DuplicateKeyError:
            continue

    raise RuntimeError("Unable to allocate unique MSA code for PDF")


async def ensure_ig_cc_code(content):
    """Ensure IG content has start_code"""
    if not content.get("start_code"):
        code = generate_digits(8)
        col_ig_content.update_one({"_id": content["_id"]}, {"$set": {"start_code": code}})
        return {**content, "start_code": code}
    return content


async def get_home_yt_code():
    """Get or create Home YT code"""
    setting = col_settings.find_one({"key": "home_yt_code"})
    if not setting:
        code = generate_digits(8)
        col_settings.insert_one({"key": "home_yt_code", "value": code})
        return code
    return setting["value"]


def get_ig_menu():
    """IG Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="➕ ADD IG"), KeyboardButton(text="✏️ EDIT IG")],
        [KeyboardButton(text="🗑️ DELETE IG"), KeyboardButton(text="📎 ADD AFFILIATE")],
        [KeyboardButton(text="📋 LIST IG"), KeyboardButton(text="⏰ SCHEDULED DROPS")],
        [KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_schedule_menu():
    """Scheduled content drops submenu (content stays hidden in Bot 1 until it goes live)."""
    keyboard = [
        [KeyboardButton(text="⏰ SCHEDULE PDF"), KeyboardButton(text="⏰ SCHEDULE IG")],
        [KeyboardButton(text="📋 VIEW SCHEDULED")],
        [KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_reward_menu():
    """Reward Content Submenu — Store Manager only (Milestones and RW deprecated)"""
    keyboard = [
        [KeyboardButton(text="🛒 STORE MANAGER")],
        [KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_milestone_menu():
    """Milestone submenu keyboard."""
    keyboard = [
        [KeyboardButton(text="➕ ADD MILESTONE"), KeyboardButton(text="✏️ EDIT MILESTONE")],
        [KeyboardButton(text="🗑️ DELETE MILESTONE"), KeyboardButton(text="📋 LIST MILESTONES")],
        [KeyboardButton(text="⬅️ BACK TO REWARD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_store_menu():
    """Store Manager submenu keyboard."""
    keyboard = [
        [KeyboardButton(text="➕ ADD STORE ITEM"), KeyboardButton(text="✏️ EDIT STORE ITEM")],
        [KeyboardButton(text="🗑️ DELETE STORE ITEM"), KeyboardButton(text="📋 LIST STORE ITEMS")],
        [KeyboardButton(text="⬅️ BACK TO REWARD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


RW_PAGE_SIZE = 8  # Rewards per page in list view


def get_ig_affiliate_menu():
    """IG Affiliate Submenu Structure"""
    keyboard = [
        [KeyboardButton(text="📎 Add"), KeyboardButton(text="✏️ Edit")],
        [KeyboardButton(text="🗑️ Delete"), KeyboardButton(text="📋 List")],
        [KeyboardButton(text="◀️ Back")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_tutorial_pk_menu():
    """Tutorial Submenu — universal tutorial link management."""
    keyboard = [
        [KeyboardButton(text="➕ ADD TUTORIAL"), KeyboardButton(text="✏️ EDIT TUTORIAL")],
        [KeyboardButton(text="🗑️ DELETE TUTORIAL"), KeyboardButton(text="📋 LIST TUTORIAL")],
        [KeyboardButton(text="⬅️ BACK TO ADD MENU")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def _get_tutorial_confirm_kb(confirm_text: str) -> ReplyKeyboardMarkup:
    """One-shot confirm/cancel reply keyboard for tutorial confirmation prompts."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=confirm_text), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True,
        one_time_keyboard=True
    )

