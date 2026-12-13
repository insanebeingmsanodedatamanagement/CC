"""Bot 1 module: `bot1.services.msa_id`."""
from pymongo.errors import DuplicateKeyError
import secrets

from bot1.config import logger, now_local
from bot1.database import col_msa_ids, col_user_verification

def get_next_msa_id() -> tuple[str, int]:
    """Generate a candidate 9-digit MSA+ ID without scanning the entire collection into RAM."""
    candidate = secrets.randbelow(900_000_000) + 100_000_000
    return f"MSA{candidate:09d}", candidate


def allocate_msa_id(user_id: int, username: str, first_name: str) -> str:
    """Allocate MSA+ ID to a user (O(1), race-safe against both user_id and msa_number unique indexes).

    CRITICAL: Can only allocate to users who have vault_joined=True.
    This ensures MSA ID is never assigned before vault membership.
    """
    # Check if user is vault member - MUST be true to allocate
    from bot1.services.verification import update_verification_status
    user_data = col_user_verification.find_one({"user_id": user_id})
    if not user_data or not user_data.get("vault_joined", False):
        logger.warning(f"Cannot allocate MSA ID to user {user_id}: must join vault first")
        raise ValueError(f"User {user_id} must join vault before MSA ID allocation")

    # Check if user already has an MSA+ ID
    existing = col_msa_ids.find_one({"user_id": user_id})
    if existing:
        logger.info(f"User {user_id} already has MSA+ ID: {existing['msa_id']}")
        return existing['msa_id']

    now = now_local()
    for _ in range(50):
        msa_id, msa_number = get_next_msa_id()
        try:
            col_msa_ids.insert_one({
                "user_id": user_id,
                "msa_id": msa_id,
                "msa_number": msa_number,
                "assigned_at": now,
                "allocated_at": now,
                "username": username,
                "first_name": first_name
            })
            update_verification_status(user_id, msa_id=msa_id)
            logger.info(f"Allocated {msa_id} to user {user_id} ({first_name})")
            return msa_id
        except DuplicateKeyError:
            # Either concurrent allocation for the same user_id OR rare msa_number collision
            existing = col_msa_ids.find_one({"user_id": user_id})
            if existing:
                logger.info(f"Race condition handled: User {user_id} MSA+ ID already created concurrently.")
                return existing['msa_id']
            continue

    raise RuntimeError("Could not generate a unique MSA ID after 50 atomic attempts")


def get_user_msa_id(user_id: int) -> str | None:
    """Get user's MSA+ ID from database"""
    msa_record = col_msa_ids.find_one({"user_id": user_id})
    if msa_record:
        return msa_record['msa_id']
    return None
