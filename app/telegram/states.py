from aiogram.fsm.state import State, StatesGroup


class OriginalsStates(StatesGroup):
    waiting_for_title = State()


class AutoCopyStates(StatesGroup):
    # New target for a queued category (data: entry_id).
    waiting_for_target = State()
    # Adding a category: game name, then the target of the chosen subcategory.
    waiting_for_game_query = State()
    waiting_for_new_target = State()
    # Everything chosen (data: category_id, target), waiting for the confirm button.
    confirming_new_category = State()
    # A criteria number (data: entry_id, code) and the seller blocklist (data: entry_id).
    waiting_for_criteria_value = State()
    waiting_for_blocklist = State()
    # Copy price multiplier and one pacing value (data: code).
    waiting_for_multiplier = State()
    waiting_for_pacing_value = State()
