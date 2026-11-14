from aiogram.fsm.state import State, StatesGroup


class OriginalsStates(StatesGroup):
    waiting_for_title = State()
