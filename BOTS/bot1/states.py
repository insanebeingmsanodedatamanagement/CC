"""Bot 1 module: `bot1.states`."""
from aiogram.fsm.state import State
from aiogram.fsm.state import StatesGroup

class SearchCodeStates(StatesGroup):
    waiting_for_code = State()
    waiting_for_first_code = State()


class SupportStates(StatesGroup):
    waiting_for_issue = State()  # Waiting for user to describe their issue


class GuideStates(StatesGroup):
    viewing_bot1 = State()  # paginated Agent Guide


class RulesStates(StatesGroup):
    viewing_rules = State()  # paginated Rules


class ResetDataStates(StatesGroup):
    selecting_reset_target = State()   # Choose Bot 1 or Bot 2
    waiting_for_confirm1   = State()   # Type CONFIRM
    waiting_for_confirm2   = State()   # Type DELETE


class ReviewStates(StatesGroup):
    waiting_for_stars       = State()  # User is choosing 1–5 stars
    waiting_for_review_text = State()  # User is typing their review message


class RewardStoreStates(StatesGroup):
    browsing_store    = State()  # User sees store + reply item buttons
    confirm_purchase  = State()  # User confirms a specific item purchase
    browsing_vault    = State()  # User sees their vault + numbered item buttons
