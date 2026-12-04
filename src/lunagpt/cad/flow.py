"""What a person can do with a project at each point of its life, so that no point is a dead end.

The rule the owner set: from the first message to the finished piece there is always a next step. Here
that rule is data. Every situation a project can be in lists its buttons, each marked by where it leads:

- "forward": towards the finished piece;
- "back":    change what was decided;
- "leave":   put it down and go elsewhere; the project keeps its place;
- "more":    something useful that does not move the project.

`moves` is the single source for the keyboards in Luna, and tests/test_cad_flow.py walks every situation
and fails when one has no way forward or no way to leave.
"""

from dataclasses import dataclass
from typing import Literal

from lunagpt.cad.store import Project, built_versions

Kind = Literal["forward", "back", "leave", "more"]


@dataclass(frozen=True)
class Move:
    code: str  # goes into the button's callback data
    title: str  # at most 12 characters after the emoji: two buttons share a row on a phone
    kind: Kind
    wide: bool = False  # the main thing to do now: a row of its own
    more: bool = False  # useful but not now: behind «⋯ Ещё», so the main choices stay few


# What may be pressed, by code. The titles are what the person reads on the button.
SKIP = Move("qs", "⏭ Пропустить", "forward")
SKETCH = Move("ok", "✅ Делаем эскиз", "forward", wide=True)
ALBUM = Move("al", "✅ Делаем альбом", "forward", wide=True)
RETRY = Move("rt", "🔁 Попробовать снова", "forward", wide=True)
RESUME = Move("go", "▶️ Продолжить", "forward", wide=True)
BUILT = Move("bt", "🔨 Собрано", "forward")
RESTORE = Move("un", "↩️ Вернуть из архива", "forward", wide=True)
CHANGE = Move("ch", "✏️ Изменить", "back")
VERSIONS = Move("vs", "🗂 Версии", "back", more=True)
PAUSE = Move("p", "⏸ Отложить", "leave")
LIST = Move("l", "← Проекты", "leave")
ARCHIVE = Move("ar", "📥 В архив", "leave", more=True)
SKETCH_FILE = Move("fe", "🖨 Эскиз PDF", "more")
ALBUM_FILE = Move("fa", "🖨 Альбом PDF", "more")
MODEL_3D = Move("3d", "📱 3D-модель", "more")
SHOP_FILES = Move("fs", "📦 Для цеха", "more", more=True)
PRICE = Move("pr", "💰 Цены", "more", more=True)
SHOPPING = Move("sh", "🛒 Покупки", "more", more=True)
REMIND = Move("rm", "⏰ Напомнить", "more", more=True)
FORK = Move("fk", "🧬 На основе", "more", more=True)
# Once the piece is built, the next step is the next piece: the same button, now the way forward.
NEXT = Move("fk", "🧬 На основе", "forward")
RENAME = Move("rn", "🏷 Название", "more", more=True)
MAX_TITLE = 12  # characters after the emoji in a button that shares its row

Situation = Literal["archived", "building", "failed", "talk", "brief", "sketch", "done", "built"]
SITUATIONS: tuple[Situation, ...] = ("archived", "building", "failed", "talk", "brief", "sketch", "done", "built")


def situation(project: Project) -> Situation:
    """Where the project stands, as the person experiences it. Being put away, a build under way and a
    build that failed each come before the milestone, because they decide what can be done now."""
    if project.archived:
        return "archived"
    if project.job is not None:
        return "building"
    if project.failure:
        return "failed"
    return project.status


def moves(project: Project, in_conversation: bool = False) -> list[Move]:
    """The buttons for this project now. `in_conversation` is true on a message of the dialogue itself,
    where "put it down" is «⏸ Отложить»; on the project's card the way out is «← Проекты»."""
    leave = PAUSE if in_conversation else LIST
    built = built_versions(project)
    has_versions = [VERSIONS] if len(built) > 1 else []
    has_sketch = [SKETCH_FILE] if built else []
    where = situation(project)
    if where == "archived":
        return [RESTORE, *has_sketch, LIST]
    if where == "building":
        return [LIST]  # the result arrives by itself; meanwhile the person is free to go
    if where == "failed":
        return [RETRY, CHANGE, *has_versions, leave, ARCHIVE]
    if where == "talk":
        skip = [SKIP] if project.question is not None and project.question.recommended is not None else []
        resume = [] if in_conversation else [RESUME]
        return [*resume, *skip, leave, *([] if in_conversation else [ARCHIVE])]
    if where == "brief":
        return [SKETCH, CHANGE, *has_versions, leave, ARCHIVE]
    if where == "sketch":
        return [ALBUM, CHANGE, SKETCH_FILE, *has_versions, leave, ARCHIVE]
    if where == "done":
        later = [PRICE, SHOPPING, REMIND, SHOP_FILES, FORK, *has_versions, RENAME, ARCHIVE]
        return [ALBUM_FILE, MODEL_3D, CHANGE, BUILT, *later, leave]
    return [ALBUM_FILE, MODEL_3D, CHANGE, NEXT, SHOP_FILES, *has_versions, RENAME, ARCHIVE, leave]


STATUS_LABELS: dict[Situation, str] = {
    "archived": "📥 в архиве",
    "building": "⏳ строится",
    "failed": "⚠️ не получилось, нужен твой выбор",
    "talk": "💬 ждёт твоего ответа",
    "brief": "📋 предложение готово",
    "sketch": "📐 эскиз готов",
    "done": "✅ готов",
    "built": "🔨 собрано",
}


def allowed(project: Project, code: str) -> bool:
    """Whether a button with this code belongs to the project now: an old message keeps its buttons, and
    pressing one that no longer applies must change nothing."""
    return any(move.code == code for move in moves(project)) or any(
        move.code == code for move in moves(project, in_conversation=True)
    )
