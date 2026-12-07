"""«🏗 Проекты» → «➕ Новая вещь»: a piece built from the sizes a person gives, by buttons alone.

The value a person gets: a picture of the finished piece in a room, closed and in use; a warning
wherever it goes against a norm, in plain words; and a passport to build it from, with the cut list to
take to the saw. The way there is short and the same every time: pick what to make, three sizes, a few
taps for what is inside and the colours, then the picture with «✅ Делаем» or «✏️ Изменить».

The questions come from lunagpt.cad.kinds and the piece from lunagpt.cad.carcass, so the way by buttons
asks no model and cannot misunderstand. A photo of furniture is the one exception: one paid reading says
what it is made of (lunagpt.cad.photo), that is said back in plain words and may be corrected zone by
zone with buttons, and only once the person agrees does it become a project. One question at a time,
one message for it, redrawn in place; a typed size answers a prompt that goes away once answered.

A button carries what it answers, so a second tap on a button that has already done its work changes
nothing: an answer names its question, «✅ Делаем» its version, «📥 В архив» the state it asks for.
"""

import base64
import contextlib
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender

from lunagpt.assistant import model_files, project_llm
from lunagpt.assistant.project_llm import CallFn
from lunagpt.assistant.telegram import edit_screen, remove_menu, send_long, send_prompt
from lunagpt.cad import carcass, jobs, kinds, naming, photo, runner, store, wall
from lunagpt.cad.kinds import Draft
from lunagpt.cad.store import Project
from lunagpt.cad.wall import Wall
from lunagpt.models import AssistantMember

logger = logging.getLogger("lunagpt.assistant.pieces")

PREFIX = "pz"  # "pc" belongs to the people buttons
LIST = "pj:l:a:0"  # back to the projects list, which project_desk draws
REMOVE = "pj:del:{number}"  # delete a draft, which project_desk asks about and does
PROMPT_IDLE_SECONDS = 30 * 60
PENDING_IDLE_SECONDS = 6 * 60 * 60  # a reading not yet agreed to is forgotten after this
TAP_REPEAT_SECONDS = 3.0  # the same button pressed again within this is one press

CHOOSE = (
    "🏗 Что делаем?\nПришли фото или опиши словами — сделаю что угодно из плиты, дерева, металла. "
    "Или выбери готовую вещь, дальше только размеры."
)
BUILDING = "🛠 Собираю «{title}». Обычно это 15–30 секунд."
TYPE_SIZE = "✍️ Напиши размер в миллиметрах ответом на это сообщение, например 900."
AWAY = "⚠️ Служба, которая строит вещи, сейчас не отвечает. Ответы сохранены: нажми «🔁 Собрать», когда она вернётся."
FAILED = "😿 Собрать не получилось: {why}. Ответы сохранены."
ASK_BUILD = "Собираем так?"
PASSPORT = (
    "📄 Паспорт «{title}»: как выглядит, размеры и что внутри, детали для распила.\n"
    "Распечатай или покажи мастеру. Перед распилом сверь размеры на месте."
)
CUT_LIST = "📋 Таблица деталей для распила: открывается в Excel и Google Таблицах."
CHANGE = "✏️ Что поменять в «{title}»?"
COPIED = "🧬 «{title}» — новый проект на основе «{source}». Что поменяем?"
NOT_YOURS = "Этот проект не найден среди твоих."
STALE = "Эта кнопка уже не действует. Вот проект сейчас."
DRAWINGS = "📐 Чертежи «{title}» по ЕСКД: сборочный чертёж, спецификация и чертежи деталей. Это для мастера."
SEND_PHOTO = (
    "📷 Пришли фото или опиши словами, что хочешь сделать, ответом на это сообщение: «письменный стол с двумя "
    "ящиками», «кровать с ящиками под матрас 160 × 200»."
)
NEED_PHOTO = "Нужно фото или пара слов о том, что сделать."
LOOKING = "🔍 Смотрю на фото…"
READ_FAILED = "😿 Не получилось разобрать фото. Пришли другое или собери вещь кнопками."
UNDERSTOOD = "📷 Я поняла так:"
TO_SIZES = {
    "wall": "Дальше — размеры места: ширина, высота до потолка и глубина.",
    "kitchen": "Дальше — размеры места: ширина, высота до потолка и глубина тумб.",
    "piece": "Дальше — размеры самой вещи: ширина, высота и глубина.",
}
CANNOT_BUILD = "⚠️ Так собрать не получится: {why}. Поправь зоны или пришли другое фото."
FORGOTTEN = "Это фото я уже не помню. Пришли его ещё раз."
EDIT = "✏️ Что поправить? Сначала — что это, потом зоны слева направо."
ZONE = "Зона {number}, снизу вверх. Что поправить?"
TIER = "Зона {zone}, ярус {tier}: {said}. Что здесь?"
HOW_MANY = {"d": "🚪 Сколько дверей?", "w": "🗄 Сколько ящиков?", "h": "🪝 Сколько крючков?"}
COUNTS = {"d": (1, 2, 3, 4), "w": (1, 2, 3, 4, 5, 6), "h": (2, 3, 4, 5, 6, 8)}
LAYOUT_BUTTONS = {"wall": "Стена до потолка", "kitchen": "Кухня", "piece": "Отдельная вещь"}
PIECE_BUTTONS = {"chest": "Комод", "stand": "Тумба", "rack": "Стеллаж", "robe": "Шкаф для одежды", "cab": "Шкаф"}
WHY = {  # what a builder's refusal means, said plainly
    "too narrow": "зоны выходят слишком узкими",
    "ceiling": "для стены нужна высота до потолка, от 1800 мм",
    "drawers come out too low": "ящики выходят слишком низкими",
    "sections come out too small": "отделения выходят слишком маленькими",
}
READING_TIMEOUT_SECONDS = 120.0
CAPTION_LIMIT = 1024
CountFn = Callable[[int, str, float], Awaitable[None]]
CallerFn = Callable[[list[float]], CallFn]  # a gateway call that adds what it cost to the list given
# Hand a request to the engineer's way: (person, words, photo, its type, what the reading saw).
EngineerFn = Callable[[AssistantMember, str, bytes | None, str, str], Awaitable[None]]
MayAskFn = Callable[[AssistantMember], Awaitable[bool]]
VERSION_FILES = (
    "passport.pdf",
    "cut.csv",
    "show.png",
    "show_open.png",
    "drawings.pdf",
    "drawing.json",
    *model_files.NAMES,
)
IMAGE_SUFFIXES = {"image/png": "png", "image/webp": "webp"}


def _button(text: str, *parts: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=":".join([PREFIX, *map(str, parts)]))


def _keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _rows(buttons: list[InlineKeyboardButton], width: int) -> list[list[InlineKeyboardButton]]:
    return [buttons[i : i + width] for i in range(0, len(buttons), width)]


def why(exc: Exception) -> str:
    return next((said for key, said in WHY.items() if key in str(exc)), "детали не сходятся")


@dataclass
class Waiting:
    """A typed size or a photo Luna waits for: which project, and the prompt to take away once it comes."""

    project: int
    prompt: int
    at: float
    what: str = "size"  # or "photo": a photo of furniture to repeat


@dataclass
class Pending:
    """A photo read but not yet agreed to: it becomes a project on «✅ Верно», and only then."""

    reading: dict[str, Any]
    image: bytes
    image_type: str
    at: float
    text: str = ""  # what the person wrote with the photo


def choose_screen() -> tuple[str, InlineKeyboardMarkup]:
    buttons = [_button(f"{kind.icon} {kind.title}", "k", kind.code) for kind in kinds.KINDS.values()]
    rows = [[_button("📷 Фото или описание", "ph")], *_rows(buttons, 2), [_list()]]
    return CHOOSE, _keyboard(rows)


def question_screen(project: Project, draft: Draft) -> tuple[str, InlineKeyboardMarkup]:
    """The next question, with the answers as buttons and where the person is on the way. Each answer
    names the question it answers, so a late or second tap cannot answer the next one."""
    kind, asked = kinds.kind_of(draft.kind), kinds.question(draft)
    total = len(kinds.steps(draft))
    lead = f"{kind.icon} {project.title} · {draft.step + 1} из {total}"
    buttons = [_button(label, "a", project.number, draft.step, index) for index, (label, _) in enumerate(asked.options)]
    leave = [InlineKeyboardButton(text="⏸ Отложить", callback_data=LIST)]
    if store.removable(project):  # nothing built yet: a draft started by mistake can go
        leave.append(InlineKeyboardButton(text="🗑 Удалить", callback_data=REMOVE.format(number=project.number)))
    rows = [*_rows(buttons, asked.width), leave]
    return f"{lead}\n\n{asked.text}", _keyboard(rows)


def caption(project: Project, facts: list[str], notes: list[str], ending: str = "") -> str:
    """What stands under the picture: the piece in a few lines, each warning in one, then the question.
    When it is too long, warnings are dropped whole from the end, never the question."""
    kind = kinds.kind_of(Draft.load(project.piece).kind) if project.piece else None
    head = [f"{kind.icon if kind else '🏗'} {project.title}", *facts]
    warned = [f"⚠️ {note}" for note in notes]
    while True:
        lines = [*head, *(["", *warned] if warned else []), *(["", ending] if ending else [])]
        text = "\n".join(lines)
        if len(text) <= CAPTION_LIMIT - 40 or not warned:  # room for «✅ Делаем» added on approval
            return text[: CAPTION_LIMIT - 40]
        warned = warned[:-1]


def reference(reading: dict[str, Any]) -> tuple[float, float, float]:
    """Sizes to try a reading at before the person gives theirs: what the kind's first screen suggests."""
    kind = kinds.kind_of(kinds.photo_kind(*photo.layout_of(reading)))
    return float(kind.width), float(kind.heights[len(kind.heights) // 2]), float(kind.depths[len(kind.depths) // 2])


def look(built: Wall, settings: dict[str, Any]) -> Wall:
    """The wall with the colours, handles and fronts a person chose instead of the photo's, and what its
    shelves carry, which the photo cannot show."""
    chosen: dict[str, Any] = {
        key: settings[key] for key in ("material", "door_material", "handle", "fronts", "holds") if key in settings
    }
    for key in ("color", "door_color"):
        if key in settings:
            chosen[key] = tuple(settings[key]) if settings[key] is not None else None
    return Wall.model_validate({**built.model_dump(), **chosen}) if chosen else built


class PieceDesk:
    def __init__(
        self,
        bot: Bot,
        root: Path,
        spawn: Callable[[Awaitable[None]], None],
        caller: CallerFn | None = None,
        count: CountFn | None = None,
        may_ask: MayAskFn | None = None,
        to_engineer: EngineerFn | None = None,
    ) -> None:
        self._bot = bot
        self._to_engineer = to_engineer
        self._root = root
        self._spawn = spawn
        self._caller = caller
        self._count = count
        self._may_ask = may_ask
        self._waiting: dict[int, Waiting] = {}
        self._pending: dict[int, Pending] = {}
        self._taps: dict[int, tuple[int | None, str, float]] = {}
        self._reading: set[int] = set()  # people whose photo is being read now
        self._building: set[str] = set()  # projects being built now

    # ------------------------------------------------------------------ where a message goes

    def waiting(self, user_id: int) -> bool:
        wait = self._waiting.get(user_id)
        if wait is not None and time.monotonic() - wait.at > PROMPT_IDLE_SECONDS:
            self.drop(user_id)
            return False
        return wait is not None

    def building(self, project_id: str) -> bool:
        return project_id in self._building

    def drop(self, user_id: int) -> None:
        """Luna stops waiting for a typed answer; its prompt goes from the chat."""
        wait = self._waiting.pop(user_id, None)
        if wait is not None:
            self._spawn(self._forget(user_id, wait.prompt))

    def _mine(self, member: AssistantMember, number: int) -> Project | None:
        return next((p for p in store.projects(self._root, member.telegram_id) if p.number == number), None)

    async def _forget(self, chat_id: int, message_id: int) -> None:
        with contextlib.suppress(TelegramAPIError):
            await self._bot.delete_message(chat_id, message_id)

    def _repeated(self, user_id: int, message: Message | None, data: str) -> bool:
        """Whether this is the same button pressed again at once: a double tap is one press."""
        now = time.monotonic()
        key = getattr(message, "message_id", None)
        last = self._taps.get(user_id)
        self._taps[user_id] = (key, data, now)
        return last is not None and last[0] == key and last[1] == data and now - last[2] < TAP_REPEAT_SECONDS

    # ------------------------------------------------------------------ the way

    async def choose(self, chat_id: int, message: Message | None = None) -> None:
        """The first screen: what to make."""
        if message is not None:
            await edit_screen(message, *choose_screen())
        else:
            await send_long(self._bot, chat_id, *choose_screen())

    async def handle(self, callback: CallbackQuery, member: AssistantMember, args: list[str]) -> None:
        user_id = member.telegram_id
        message = callback.message if isinstance(callback.message, Message) else None
        code = args[0] if args else "new"
        if self._repeated(user_id, message, ":".join(args)):
            return
        self.drop(user_id)  # any button means the typed answer is no longer awaited
        if code == "new":
            await self.choose(user_id, message)
            return
        if code == "ph":  # a photo of furniture to repeat: it is asked for by reply
            await remove_menu(callback)
            await self._ask_photo(user_id)
            return
        if code == "k":
            kind = args[1] if len(args) > 1 else ""
            if kind not in kinds.KINDS:
                await self.choose(user_id, message)
                return
            draft = kinds.start(kind)
            created = store.create(self._root, kinds.KINDS[kind].title, user_id)
            created.piece = draft.dump()
            store.save(self._root, created)
            await self._ask(user_id, created, draft, message)
            return
        number = int(args[1]) if len(args) > 1 and args[1].isdigit() else -1
        if code in ("pv", "rr", "ed", "en") and number == 0:  # about a reading not yet agreed to
            await self._on_reading(callback, member, code, args[2:])
            return
        project = self._mine(member, number)
        if project is None or project.piece is None:
            await self._say(user_id, message, NOT_YOURS, _keyboard([[_list()]]))
            return
        draft = Draft.load(project.piece)
        if code == "a":
            await self._answer_button(callback, member, project, draft, args)
        elif code == "x":  # «✖ Отмена» under a size prompt: the question comes back
            await remove_menu(callback)
            await self._ask(user_id, project, draft)
        elif code == "b":  # build again what is described, after the worker was away
            await remove_menu(callback)
            self._start_build(member, project)
        elif code == "ok":
            version = int(args[2]) if len(args) > 2 and args[2].isdigit() else None
            await self._approve(callback, member, project, version)
        elif code == "ch":
            await self._drop_buttons(callback)
            await self._offer_changes(user_id, project, draft, CHANGE.format(title=project.title))
        elif code == "cg":
            group = args[2] if len(args) > 2 else ""
            if group not in kinds.CHANGES:
                await self.open(user_id, project, message, STALE)
                return
            kinds.revisit(draft, group)
            project.piece = draft.dump()
            store.save(self._root, project)
            await self._ask(user_id, project, draft, message)
        elif code == "go":  # nothing to change in a copy: build it as it is
            await remove_menu(callback)
            self._start_build(member, project)
        elif code == "cut":
            await self._cut_list(user_id, project)
        elif code == "pdf":
            await self._passport(user_id, project)
        elif code == "dwg":
            await self._drawings(user_id, project)
        elif code == "3d":
            rows = [[_button(f.button, "f3", project.number, f.code)] for f in model_files.FORMATS]
            await send_long(self._bot, user_id, model_files.CHOOSE.format(title=project.title), _keyboard(rows))
        elif code == "f3":
            await remove_menu(callback)
            await self._model(user_id, project, args[2] if len(args) > 2 else "")
        elif code == "sim":
            await self._drop_buttons(callback)
            await self._copy(member, project, draft)
        elif code == "arc":
            wanted = args[2] == "1" if len(args) > 2 else not project.archived
            if project.archived != wanted:
                project.archived = wanted
                store.save(self._root, project)
            await self._drop_buttons(callback)
            await self.open(user_id, project, None, "📥 В архиве." if project.archived else "↩️ Вернула из архива.")
        elif code == "o":
            await self.open(user_id, project, message)
        else:
            await self.open(user_id, project, message, STALE)

    async def _say(self, chat_id: int, message: Message | None, text: str, markup: InlineKeyboardMarkup) -> None:
        if message is not None and message.text is not None:
            await edit_screen(message, text, markup)
        else:
            await send_long(self._bot, chat_id, text, markup)

    async def _ask(self, chat_id: int, project: Project, draft: Draft, message: Message | None = None) -> None:
        if kinds.current(draft) is None:  # nothing left to ask: what the project is now
            await self.open(chat_id, project, message)
            return
        await self._say(chat_id, message, *question_screen(project, draft))

    async def _answer_button(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, draft: Draft, args: list[str]
    ) -> None:
        user_id = member.telegram_id
        message = callback.message if isinstance(callback.message, Message) else None
        if kinds.current(draft) is None:
            await self.open(user_id, project, message, STALE)
            return
        step = int(args[2]) if len(args) > 3 and args[2].isdigit() else -1
        if step != draft.step:  # an answer to a question already answered: the question now, again
            await self._ask(user_id, project, draft, message)
            return
        options = kinds.question(draft).options
        index = int(args[3]) if args[3].isdigit() else -1
        if not 0 <= index < len(options):
            await self._ask(user_id, project, draft, message)
            return
        value = options[index][1]
        if value == kinds.OTHER:
            await remove_menu(callback)
            prompt = await send_prompt(self._bot, user_id, TYPE_SIZE, f"{PREFIX}:x:{project.number}")
            self._waiting[user_id] = Waiting(project.number, prompt.message_id, time.monotonic())
            return
        try:
            kinds.answer(draft, value)
        except ValueError:
            await self._ask(user_id, project, draft, message)
            return
        await self._next(member, project, draft, message)

    async def on_input(
        self, member: AssistantMember, text: str, image: bytes | None = None, image_type: str = "image/jpeg"
    ) -> bool:
        """A size typed, or a photo sent, in answer to a prompt. False when Luna was not waiting for one."""
        user_id = member.telegram_id
        if not self.waiting(user_id):
            return False
        wait = self._waiting.pop(user_id)
        await self._forget(user_id, wait.prompt)
        if wait.what == "photo":
            await self.from_seed(member, text, image, image_type)
            return True
        project = self._mine(member, wait.project)
        if project is None or project.piece is None:
            return True
        draft = Draft.load(project.piece)
        if kinds.current(draft) is None:
            await self.open(user_id, project, None, STALE)
            return True
        try:
            kinds.answer(draft, text)
        except ValueError as exc:
            prompt = await send_prompt(self._bot, user_id, TYPE_SIZE, f"{PREFIX}:x:{project.number}", f"😿 {exc}")
            self._waiting[user_id] = Waiting(project.number, prompt.message_id, time.monotonic())
            return True
        await self._next(member, project, draft, None)
        return True

    async def _next(self, member: AssistantMember, project: Project, draft: Draft, message: Message | None) -> None:
        """After an answer: the next question, or, when the piece is described, its building."""
        project.piece = draft.dump()
        if not store.built_versions(project):
            project.status = "talk"  # still being described; a built one keeps its place until rebuilt
        store.save(self._root, project)
        if kinds.current(draft) is not None:
            await self._ask(member.telegram_id, project, draft, message)
            return
        if message is not None:
            await self._forget(member.telegram_id, message.message_id)
        self._start_build(member, project)

    # ------------------------------------------------------------------ from a photo

    async def _ask_photo(self, chat_id: int, problem: str = "") -> None:
        prompt = await send_prompt(self._bot, chat_id, SEND_PHOTO, f"{PREFIX}:new", problem)
        self._waiting[chat_id] = Waiting(-1, prompt.message_id, time.monotonic(), "photo")

    async def from_seed(self, member: AssistantMember, text: str, image: bytes | None, image_type: str) -> None:
        """A new piece from what the person sent: a photo is read first, since furniture of boxes has its
        own fast way; words alone, or a photo of anything else, go to the engineer."""
        if image is not None:
            await self._from_photo(member, image, image_type, text)
        elif text.strip() and self._to_engineer is not None:
            await self._to_engineer(member, text, None, image_type, "")
        else:
            await self._ask_photo(member.telegram_id, NEED_PHOTO)

    async def _read(self, member: AssistantMember, image: bytes, image_type: str) -> dict[str, Any] | None:
        """What a model sees in the photo: one call, paid, its cost counted to the person. None when the
        model could not be asked or gave nothing usable."""
        if self._caller is None:
            return None
        costs: list[float] = []
        messages, tools = photo.request(base64.b64encode(image).decode(), image_type)
        meta = project_llm.metadata(member.telegram_id, member.role, None, "piece-photo")
        try:
            async with ChatActionSender.typing(chat_id=member.telegram_id, bot=self._bot):
                answer = await self._caller(costs)(
                    photo.READING_MODEL, messages, tools, meta, photo.READING_TOKENS, READING_TIMEOUT_SECONDS
                )
            return photo.reading_of(answer)
        except (httpx.HTTPError, project_llm.ModelsDown, ValueError, KeyError, TypeError) as exc:
            logger.warning("reading a photo failed: %s", type(exc).__name__)
            return None
        finally:
            if self._count is not None and costs:
                await self._count(member.telegram_id, "projects", sum(costs))

    async def _looked(self, member: AssistantMember, image: bytes, image_type: str) -> dict[str, Any] | None | bool:
        """A reading, one at a time; False when it was not made."""
        user_id = member.telegram_id
        if user_id in self._reading:
            return False  # one is under way: a second photo or tap waits for it
        if self._may_ask is not None and not await self._may_ask(member):
            return False
        self._reading.add(user_id)
        status = await self._bot.send_message(user_id, LOOKING)
        try:
            return await self._read(member, image, image_type)
        finally:
            self._reading.discard(user_id)
            await self._forget(user_id, status.message_id)

    async def _from_photo(self, member: AssistantMember, image: bytes, image_type: str, text: str = "") -> None:
        reading = await self._looked(member, image, image_type)
        if reading is False:
            return
        await self._show_reading(member, reading if isinstance(reading, dict) else None, image, image_type, text)

    async def _show_reading(
        self, member: AssistantMember, reading: dict[str, Any] | None, image: bytes, image_type: str, text: str = ""
    ) -> None:
        """What was seen, said back in plain words, with the way on: to the sizes, a correction, or again.
        Nothing is kept until the person agrees. What is not furniture of boxes goes to the engineer."""
        user_id = member.telegram_id
        again = _keyboard([[_button("📷 Другое фото", "ph")], [_button("🏗 Собрать кнопками", "new")], [_list()]])
        if reading is None:
            await send_long(self._bot, user_id, READ_FAILED, again)
            return
        try:
            photo.wall_of(reading, *reference(reading))
        except ValueError as exc:
            if "not furniture" in str(exc) or "nothing to build" in str(exc):
                await self._elsewhere(member, reading, image, image_type, text, again)
                return
        except (TypeError, AttributeError):
            await self._elsewhere(member, reading, image, image_type, text, again)
            return
        self._pending[user_id] = Pending(reading, image, image_type, time.monotonic(), text)
        await send_long(self._bot, user_id, *self._reading_screen(reading))

    async def _elsewhere(
        self, member: AssistantMember, reading: dict[str, Any], image: bytes, image_type: str, text: str,
        again: InlineKeyboardMarkup,
    ) -> None:  # fmt: skip
        """Not furniture of boxes: a desk, a bed, a planter. The engineer takes it, with what was seen."""
        if self._to_engineer is None:
            await send_long(self._bot, member.telegram_id, READ_FAILED, again)
            return
        await self._to_engineer(member, text, image, image_type, str(reading.get("what") or ""))

    def _reading_screen(self, reading: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
        layout, _ = photo.layout_of(reading)
        told: list[str] = []
        try:
            seen = photo.wall_of(reading, *reference(reading))
            told = photo.told(seen)
            wall.boards(seen)
            problem = ""
        except ValueError as exc:
            problem = CANNOT_BUILD.format(why=why(exc))
        lines = [UNDERSTOOD, *told, "", problem or TO_SIZES[layout]]
        rows = [] if problem else [[_button("✅ Верно, к размерам", "pv", 0)]]
        rows += [
            [_button("✏️ Поправить", "ed", 0), _button("🔁 Посмотреть ещё раз", "rr", 0)],
            [_button("🛠 Не то — сделать иначе", "en", 0)],
            [_button("🏗 Кнопками", "new"), _list()],
        ]
        return "\n".join(lines), _keyboard(rows)

    async def _on_reading(self, callback: CallbackQuery, member: AssistantMember, code: str, rest: list[str]) -> None:
        user_id = member.telegram_id
        message = callback.message if isinstance(callback.message, Message) else None
        pending = self._pending.get(user_id)
        if pending is None or time.monotonic() - pending.at > PENDING_IDLE_SECONDS:
            self._pending.pop(user_id, None)
            await remove_menu(callback)
            await self._ask_photo(user_id, FORGOTTEN)
            return
        if code == "rr":  # read the same photo again
            reading = await self._looked(member, pending.image, pending.image_type)
            if reading is False:
                return
            await remove_menu(callback)
            await self._show_reading(
                member, reading if isinstance(reading, dict) else None, pending.image, pending.image_type, pending.text
            )
        elif code == "ed":
            await self._edit(user_id, message, pending, rest)
        elif code == "en" and self._to_engineer is not None:  # not furniture of boxes after all: the engineer
            self._pending.pop(user_id, None)
            await remove_menu(callback)
            seen = str(pending.reading.get("what") or "")
            await self._to_engineer(member, pending.text, pending.image, pending.image_type, seen)
        else:  # «✅ Верно»: now it is a project, with the photo kept in it
            await self._agreed(member, pending, message)

    async def _agreed(self, member: AssistantMember, pending: Pending, message: Message | None) -> None:
        user_id = member.telegram_id
        self._pending.pop(user_id, None)
        seen = photo.wall_of(pending.reading, *reference(pending.reading))
        project = store.create(self._root, seen.title, user_id)
        store.add_photo(self._root, project, pending.image, IMAGE_SUFFIXES.get(pending.image_type, "jpg"))
        draft = kinds.start(kinds.photo_kind(*photo.layout_of(pending.reading)))
        draft.reading = pending.reading
        draft.settings["title"] = seen.title
        project.piece = draft.dump()
        project.status = "talk"
        store.save(self._root, project)
        await self._ask(user_id, project, draft, message)

    # ------------------------------------------------------------------ a reading corrected by buttons

    async def _edit(self, user_id: int, message: Message | None, pending: Pending, rest: list[str]) -> None:
        """«✏️ Поправить»: what the furniture is, then zone by zone and tier by tier, every change one tap.
        The reading itself is changed, so what is said back and built is what the person set."""
        reading = pending.reading
        columns = photo.items(reading.get("columns"))
        reading["columns"] = columns
        what = rest[0] if rest else ""
        numbers = [int(x) for x in rest[1:] if x.isdigit()]
        zone = numbers[0] if numbers else -1
        tiers = photo.items(columns[zone].get("tiers")) if 0 <= zone < len(columns) else []
        if 0 <= zone < len(columns):
            columns[zone]["tiers"] = tiers
        tier = numbers[1] if len(numbers) > 1 else -1
        if what == "l" and len(rest) > 1 and rest[1] in LAYOUT_BUTTONS:
            reading["layout"] = rest[1]
        elif what == "k" and len(rest) > 1 and rest[1] in PIECE_BUTTONS:
            reading["layout"], reading["piece"] = "piece", rest[1]
        elif what == "dz" and 0 <= zone < len(columns) and len(columns) > 1:
            columns.pop(zone)
        elif what == "dt" and 0 <= tier < len(tiers) and len(tiers) > 1:
            tiers.pop(tier)
            await self._say(user_id, message, *self._zone_screen(reading, zone))
            return
        elif what == "z" and tiers:
            await self._say(user_id, message, *self._zone_screen(reading, zone))
            return
        elif what == "t" and 0 <= tier < len(tiers):
            await self._say(user_id, message, *self._tier_screen(reading, zone, tier))
            return
        elif what == "p" and 0 <= tier < len(tiers) and len(rest) > 3:
            choice = rest[3]
            if choice in COUNTS:
                buttons = [_button(str(n), "ed", 0, "n", zone, tier, choice, n) for n in COUNTS[choice]]
                rows = [*_rows(buttons, 3), [_button("← Назад", "ed", 0, "t", zone, tier)]]
                await self._say(user_id, message, HOW_MANY[choice], _keyboard(rows))
                return
            _set_part(tiers, tier, choice, 0)
            await self._say(user_id, message, *self._zone_screen(reading, zone))
            return
        elif what == "n" and 0 <= tier < len(tiers) and len(rest) > 4 and rest[4].isdigit():
            _set_part(tiers, tier, rest[3], int(rest[4]))
            await self._say(user_id, message, *self._zone_screen(reading, zone))
            return
        elif what == "done":
            await self._say(user_id, message, *self._reading_screen(reading))
            return
        await self._say(user_id, message, *self._edit_screen(reading))

    def _edit_screen(self, reading: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
        layout, piece = photo.layout_of(reading)
        mark = {code: ("✓ " if code == layout else "") + label for code, label in LAYOUT_BUTTONS.items()}
        rows = [[_button(mark[code], "ed", 0, "l", code) for code in LAYOUT_BUTTONS]]
        if layout == "piece":
            pieces = [
                _button(("✓ " if code == piece else "") + label, "ed", 0, "k", code)
                for code, label in PIECE_BUTTONS.items()
            ]
            rows += _rows(pieces, 3)
        zones = photo.items(reading.get("columns"))
        rows += _rows([_button(f"Зона {i + 1}", "ed", 0, "z", i) for i in range(len(zones))], 4)
        rows.append([_button("✅ Готово", "ed", 0, "done")])
        lines = [EDIT, "", *self._said(reading)]
        return "\n".join(lines), _keyboard(rows)

    def _zone_screen(self, reading: dict[str, Any], zone: int) -> tuple[str, InlineKeyboardMarkup]:
        columns = photo.items(reading.get("columns"))
        if not 0 <= zone < len(columns):
            return self._edit_screen(reading)
        tiers = photo.items(columns[zone].get("tiers"))
        buttons = [
            [_button(f"{j + 1}. {_tier_words(tier, j, reading)}", "ed", 0, "t", zone, j)]
            for j, tier in enumerate(tiers)
        ]
        tail = [_button("← Назад", "ed", 0)]
        if len(columns) > 1:
            tail.insert(0, _button("🗑 Убрать зону", "ed", 0, "dz", zone))
        return ZONE.format(number=zone + 1), _keyboard([*buttons, tail])

    def _tier_screen(self, reading: dict[str, Any], zone: int, tier: int) -> tuple[str, InlineKeyboardMarkup]:
        tiers = photo.items(photo.items(reading.get("columns"))[zone].get("tiers"))
        choices = [("🚪 Двери", "d"), ("🗄 Ящики", "w"), ("📚 Полки", "s"), ("⬜ Открыто", "o"), ("🪝 Крючки", "h")]
        buttons = [_button(label, "ed", 0, "p", zone, tier, code) for label, code in choices]
        tail = [_button("← Назад", "ed", 0, "z", zone)]
        if len(tiers) > 1:
            tail.insert(0, _button("🗑 Убрать ярус", "ed", 0, "dt", zone, tier))
        said = _tier_words(tiers[tier], tier, reading)
        return TIER.format(zone=zone + 1, tier=tier + 1, said=said), _keyboard([*_rows(buttons, 3), tail])

    @staticmethod
    def _said(reading: dict[str, Any]) -> list[str]:
        try:
            return photo.told(photo.wall_of(reading, *reference(reading)))
        except ValueError as exc:
            return [CANNOT_BUILD.format(why=why(exc))]

    # ------------------------------------------------------------------ building

    def _start_build(self, member: AssistantMember, project: Project) -> None:
        if project.id in self._building:
            return  # it is being built: a second tap waits for the first
        self._building.add(project.id)
        self._spawn(self._build(member, project.number, project.id))

    async def _build(self, member: AssistantMember, number: int, project_id: str) -> None:
        user_id = member.telegram_id
        again = _keyboard([[_button("🔁 Собрать", "b", number)], [_list()]])
        try:
            await self._build_now(member, number)
        except Exception:  # whatever went wrong, the person hears of it and may try again
            logger.exception("building piece %s failed", project_id)
            with contextlib.suppress(TelegramAPIError):
                await send_long(self._bot, user_id, FAILED.format(why="что-то пошло не так"), again)
        finally:
            self._building.discard(project_id)

    async def _build_now(self, member: AssistantMember, number: int) -> None:
        user_id = member.telegram_id
        project = self._mine(member, number)
        if project is None or project.piece is None:
            return
        draft = Draft.load(project.piece)
        draft.back, draft.asked = False, ()
        draft.step = len(kinds.steps(draft))  # every question is answered, whichever were asked again
        try:
            script, facts, notes, steps = self._made(draft)
        except ValueError as exc:
            await self._offer_changes(user_id, project, draft, f"😿 {exc}")
            return
        again = _keyboard([[_button("🔁 Собрать", "b", number)], [_list()]])
        if not jobs.worker_alive(self._root):
            await send_long(self._bot, user_id, AWAY, again)
            return
        status = await self._bot.send_message(user_id, BUILDING.format(title=project.title))
        try:
            async with ChatActionSender.upload_photo(chat_id=user_id, bot=self._bot):
                result, _ = await runner.run_script(
                    self._root, script, title=project.title, author=member.name, code=project.id.split("-", 1)[0],
                    facts=facts, notes=notes, steps=steps,
                )  # fmt: skip
        finally:
            await self._forget(user_id, status.message_id)
        project = self._mine(member, number) or project
        if not result.ok or not result.paper.passport:
            said = "служба не ответила" if "did not answer" in result.error else "чертёж не построился"
            logger.warning("piece %s failed: %s %s", project.id, result.error, result.paper.passport_error)
            await send_long(self._bot, user_id, FAILED.format(why=said), again)
            return
        version = store.add_version(self._root, project, script, note="по размерам")
        folder = store.version_path(self._root, project.id, version.number)
        made = self._root / result.folder
        for name in VERSION_FILES:
            if (made / name).is_file():
                shutil.copyfile(made / name, folder / naming.version_file(project.id, version.number, f"_{name}"))
        version.ok, version.stage = True, "sketch"
        project.summary = facts[0]
        project.brief.warnings = notes
        project.status = "brief"
        project.piece = draft.dump()
        store.save(self._root, project)
        picture = self._file(project, version.number, "show.png")
        markup = _keyboard(
            [
                [_button("✅ Делаем", "ok", number, version.number), _button("✏️ Изменить", "ch", number)],
                [_list()],
            ]
        )
        text = caption(project, facts, project.brief.warnings, ASK_BUILD)
        if picture is not None:
            await self._bot.send_photo(user_id, FSInputFile(picture), caption=text, reply_markup=markup)
        else:
            await send_long(self._bot, user_id, text, markup)

    @staticmethod
    def _made(draft: Draft) -> tuple[str, list[str], list[str], list[str]]:
        """What to build, as the worker's script, the piece in a few lines, its warnings and how to
        assemble it. Raises ValueError with a reason a person understands."""
        if kinds.is_photo(draft.kind):
            settings = draft.settings
            try:
                built = look(
                    photo.wall_of(draft.reading or {}, settings["width"], settings["height"], settings["depth"]),
                    settings,
                )
                wall.boards(built)
            except (KeyError, ValueError) as exc:
                raise ValueError(f"Под эти размеры собрать не получается: {why(exc)}. Проверь размеры.") from exc
            steps = carcass.assembly(wall.boards(built), built.height, wall.hung(built))
            return wall.script(built), wall.facts(built), [note.text for note in wall.advice(built)], steps
        spec = kinds.piece(draft)
        steps = carcass.assembly(carcass.boards(spec), spec.height)
        return carcass.script(spec), carcass.facts(spec), [note.text for note in carcass.advice(spec)], steps

    def _file(self, project: Project, version: int, name: str) -> Path | None:
        folder = store.version_path(self._root, project.id, version)
        path = folder / naming.version_file(project.id, version, f"_{name}")
        return path if path.is_file() else None

    def _latest(self, project: Project) -> int | None:
        built = store.built_versions(project)
        return built[-1].number if built else None

    # ------------------------------------------------------------------ after the picture

    async def _approve(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, number: int | None
    ) -> None:
        """«✅ Делаем» under a picture: that version, the one in the picture, is the one to make."""
        await self._drop_buttons(callback, "\n\n✅ Делаем")
        chosen = next((v for v in store.built_versions(project) if v.number == number), None) or project.latest()
        if chosen is not None:
            chosen.approved = True
        project.status = "done"
        store.save(self._root, project)
        await self._passport(member.telegram_id, project, chosen.number if chosen is not None else None)

    async def _passport(self, chat_id: int, project: Project, version: int | None = None) -> None:
        version = version if version is not None else self._latest(project)
        path = self._file(project, version, "passport.pdf") if version is not None else None
        if path is None:
            await self.open(chat_id, project, None, STALE)
            return
        markup = _keyboard(
            [
                [_button("📋 Распил", "cut", project.number), _button("📐 Чертежи", "dwg", project.number)],
                [_button(model_files.BUTTON, "3d", project.number), _button("🧬 Похожую", "sim", project.number)],
                [_list()],
            ]
        )
        name = naming.version_file(project.id, version or 0, ".pdf")
        await self._bot.send_document(
            chat_id, FSInputFile(path, filename=name), caption=PASSPORT.format(title=project.title), reply_markup=markup
        )

    async def _drawings(self, chat_id: int, project: Project) -> None:
        """The strict set for a craftsman: assembly drawing, specification, drawings of the parts."""
        version = self._latest(project)
        path = self._file(project, version, "drawings.pdf") if version is not None else None
        if path is None:
            await self.open(chat_id, project, None, STALE)
            return
        name = naming.version_file(project.id, version or 0, "_chertezhi.pdf")
        await self._bot.send_document(
            chat_id, FSInputFile(path, filename=name), caption=DRAWINGS.format(title=project.title)
        )

    async def _model(self, chat_id: int, project: Project, code: str) -> None:
        """The piece as a 3D file in the form asked for: AR on an iPhone, a browser, an engineer's program."""
        chosen = model_files.format_of(code)
        version = self._latest(project)
        if chosen is None or version is None:
            await self.open(chat_id, project, None, STALE)
            return
        path = self._file(project, version, chosen.name)
        if path is None:
            await send_long(self._bot, chat_id, model_files.MISSING.format(title=project.title))
            return
        name = naming.version_file(project.id, version, chosen.suffix)
        await self._bot.send_document(chat_id, FSInputFile(path, filename=name), caption=chosen.hint)

    async def _cut_list(self, chat_id: int, project: Project) -> None:
        version = self._latest(project)
        path = self._file(project, version, "cut.csv") if version is not None else None
        if path is None:
            await self.open(chat_id, project, None, STALE)
            return
        name = naming.version_file(project.id, version or 0, "_raskroy.csv")
        document = BufferedInputFile(path.read_bytes(), filename=name)
        await self._bot.send_document(chat_id, document, caption=CUT_LIST)

    async def _offer_changes(self, chat_id: int, project: Project, draft: Draft, lead: str) -> None:
        buttons = [_button(label, "cg", project.number, code) for label, code in kinds.changes(draft)]
        await send_long(self._bot, chat_id, lead, _keyboard([*_rows(buttons, 2), [_list()]]))

    async def _copy(self, member: AssistantMember, source: Project, draft: Draft) -> None:
        project = store.create(self._root, f"{source.title} — вариант", member.telegram_id)
        copy = Draft(draft.kind, dict(draft.settings), len(kinds.steps(Draft(draft.kind))), reading=draft.reading)
        copy.settings["title"] = project.title
        project.piece = copy.dump()
        project.based_on = store.BasedOn(project=source.id, version=self._latest(source) or 0, title=source.title)
        store.save(self._root, project)
        lead = COPIED.format(title=project.title, source=source.title)
        buttons = [_button(label, "cg", project.number, code) for label, code in kinds.changes(copy)]
        go = _button("Ничего — собрать", "go", project.number)
        await send_long(self._bot, member.telegram_id, lead, _keyboard([*_rows(buttons, 2), [go], [_list()]]))

    async def _drop_buttons(self, callback: CallbackQuery, added: str = "") -> None:
        """The buttons under a picture or a message go once one is pressed: the chat stays clean."""
        message = callback.message
        if not isinstance(message, Message):
            return
        with contextlib.suppress(TelegramAPIError):
            if added and message.caption is not None:
                await message.edit_caption(caption=(message.caption + added)[:CAPTION_LIMIT], reply_markup=None)
            else:
                await message.edit_reply_markup(reply_markup=None)

    async def open(self, chat_id: int, project: Project, message: Message | None, note: str = "") -> None:
        """A project's card: its picture and what can be done with it, or its next question if it is
        still being described."""
        if project.piece is None:
            return
        draft = Draft.load(project.piece)
        version = self._latest(project)
        if version is None:
            if kinds.current(draft) is None:
                draft.step = len(kinds.steps(draft)) - 1  # described but never built: the last question again
            await self._say(chat_id, message, *question_screen(project, draft))
            return
        if message is not None:
            await self._forget(chat_id, message.message_id)
        shown = project.version(version)
        rows: list[list[InlineKeyboardButton]] = []
        if project.status != "done" or shown is None or not shown.approved:
            # Built but not yet agreed to: without this the piece could never reach «Готовые».
            rows.append([_button("✅ Делаем", "ok", project.number, version)])
        rows += [
            [_button("📄 Паспорт", "pdf", project.number), _button("📐 Чертежи", "dwg", project.number)],
            [_button(model_files.BUTTON, "3d", project.number), _button("✏️ Изменить", "ch", project.number)],
            [
                _button("🧬 Похожую", "sim", project.number),
                _button("↩️ Вернуть", "arc", project.number, 0)
                if project.archived
                else _button("📥 В архив", "arc", project.number, 1),
            ],
            [_list()],
        ]
        facts = [project.summary] if project.summary else []
        text = caption(project, facts, project.brief.warnings, note)
        picture = self._file(project, version, "show.png")
        if picture is not None:
            await self._bot.send_photo(chat_id, FSInputFile(picture), caption=text, reply_markup=_keyboard(rows))
        else:
            await send_long(self._bot, chat_id, text, _keyboard(rows))


def _list() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="← Проекты", callback_data=LIST)


def _tier_words(tier: dict[str, Any], index: int, reading: dict[str, Any]) -> str:
    """One tier of a reading in the words the person sees."""
    part = photo.PARTS.get(str(tier.get("part")), "niche")
    if index == 0 and part == "niche" and reading.get("bench_seat"):
        part = "open"
    said = photo.WORDS[part]
    for key, word in (("doors", "дверей"), ("drawers", "ящиков"), ("hooks", "крючков")):
        if isinstance(tier.get(key), int) and tier[key] > 0:
            said += f", {word} {tier[key]}"
    return said


def _set_part(tiers: list[dict[str, Any]], index: int, choice: str, count: int) -> None:
    """A tier of a reading made what the person chose: doors, drawers, shelves, open, or hooks."""
    tier = tiers[index]
    tier.update(doors=0, drawers=0, hooks=0)
    if choice == "d":
        bottom, top = index == 0 and len(tiers) > 1, index == len(tiers) - 1 and len(tiers) > 1
        kept = tier.get("part") if tier.get("part") == "hanging" else None
        tier["part"] = kept or ("base_cabinet" if bottom else "wall_cabinet" if top else "tall_cabinet")
        tier["doors"] = max(1, count)
    elif choice == "w":
        tier["part"], tier["drawers"] = "drawers", max(1, count)
    elif choice == "s":
        tier["part"], tier["shelves"] = "open_shelves", tier.get("shelves") or 3
    elif choice == "h":
        tier["part"], tier["hooks"] = "open_niche", max(1, count)
    else:
        tier["part"] = "open_niche"
