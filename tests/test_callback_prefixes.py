"""Every button prefix belongs to one desk: the bot routes by prefix, so a shared one misroutes a press."""

from itertools import combinations

from lunagpt.assistant import maker_desk, piece_desk, project_desk, updates
from lunagpt.assistant.calendar_desk import CALENDAR_PREFIXES
from lunagpt.assistant.internet_desk import INTERNET_PREFIXES
from lunagpt.assistant.list_desk import LIST_PREFIXES
from lunagpt.assistant.memory_desk import FAMILY_MEMORY_PREFIXES, MEMORY_PREFIXES
from lunagpt.assistant.people import PEOPLE_PREFIXES
from lunagpt.assistant.phrases import PHRASE_PREFIXES
from lunagpt.assistant.reminder_desk import REMINDER_PREFIXES
from lunagpt.assistant.school_desk import SCHOOL_PREFIXES
from lunagpt.assistant.stories import STORY_PREFIXES

DESKS: dict[str, set[str]] = {
    "update": {updates.UPDATE_PREFIX},
    "memory": set(MEMORY_PREFIXES) | set(FAMILY_MEMORY_PREFIXES),
    "people": set(PEOPLE_PREFIXES),
    "reminders": set(REMINDER_PREFIXES),
    "school": set(SCHOOL_PREFIXES),
    "calendar": set(CALENDAR_PREFIXES),
    "phrases": set(PHRASE_PREFIXES),
    "stories": set(STORY_PREFIXES),
    "lists": set(LIST_PREFIXES),
    "internet": set(INTERNET_PREFIXES),
    "projects": {project_desk.PREFIX},
    "pieces": {piece_desk.PREFIX},
    "maker": {maker_desk.PREFIX},
}


def test_no_two_desks_share_a_button_prefix() -> None:
    shared = {(a, b): DESKS[a] & DESKS[b] for a, b in combinations(DESKS, 2) if DESKS[a] & DESKS[b]}
    assert shared == {}


def test_every_project_desk_is_routed_to_projects() -> None:
    assert {project_desk.PREFIX, piece_desk.PREFIX, maker_desk.PREFIX} <= project_desk.PROJECT_PREFIXES
