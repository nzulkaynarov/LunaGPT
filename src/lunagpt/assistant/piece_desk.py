"""«🏗 Проекты» → «➕ Новая вещь»: a piece built from the sizes a person gives, by buttons alone.

The value a person gets: a picture of the finished piece in a room, closed and in use; a warning
wherever it goes against a norm, in plain words; and a passport to build it from, with the cut list to
take to the saw. The way there is short and the same every time: pick what to make, three sizes, a few
taps for what is inside and the colours, then the picture with «✅ Делаем» or «✏️ Изменить».

Nothing here asks a model, so it costs nothing and cannot misunderstand: the questions come from
lunagpt.cad.kinds and the piece from lunagpt.cad.carcass. One question at a time, one message for it,
redrawn in place; a typed size answers a prompt that goes away once answered.
"""

import base64
import contextlib
import json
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

from lunagpt.assistant import project_llm
from lunagpt.assistant.project_llm import CallFn
from lunagpt.assistant.telegram import edit_screen, remove_menu, send_long, send_prompt
from lunagpt.cad import carcass, jobs, kinds, naming, passport, photo, runner, store, wall
from lunagpt.cad.kinds import Draft
from lunagpt.cad.store import Project
from lunagpt.models import AssistantMember

logger = logging.getLogger("lunagpt.assistant.pieces")

PREFIX = "pz"  # "pc" belongs to the people buttons
LIST = "pj:l:a:0"  # back to the projects list, which project_desk draws
PROMPT_IDLE_SECONDS = 30 * 60

CHOOSE = "🏗 Что делаем?\nПришли фото понравившейся мебели или выбери вещь, дальше — размеры места."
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
SEND_PHOTO = "📷 Пришли фото мебели, которую хочешь повторить, ответом на это сообщение."
NEED_PHOTO = "Нужна фотография."
LOOKING = "🔍 Смотрю на фото…"
READ_FAILED = "😿 Не получилось разобрать фото. Пришли другое или собери вещь кнопками."
NOT_FURNITURE = "😿 На фото не вижу корпусной мебели, которую могу повторить. Пришли другое или собери кнопками."
UNDERSTOOD = "📷 Я поняла так:"
TO_SIZES = "Дальше — размеры места: ширина, высота до потолка и глубина."
READING_TIMEOUT_SECONDS = 120.0
CAPTION_LIMIT = 1024
CountFn = Callable[[int, str, float], Awaitable[None]]
CallerFn = Callable[[list[float]], CallFn]  # a gateway call that adds what it cost to the list given
VERSION_FILES = ("passport.pdf", "show.png", "show_open.png", "drawings.pdf", "drawing.json", "model.step")


def _button(text: str, *parts: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=":".join([PREFIX, *map(str, parts)]))


def _keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _rows(buttons: list[InlineKeyboardButton], width: int) -> list[list[InlineKeyboardButton]]:
    return [buttons[i : i + width] for i in range(0, len(buttons), width)]


@dataclass
class Waiting:
    """A typed size Luna waits for: which project, and the prompt to take away once it comes."""

    project: int
    prompt: int
    at: float
    what: str = "size"  # or "photo": a photo of furniture to repeat


def choose_screen() -> tuple[str, InlineKeyboardMarkup]:
    buttons = [_button(f"{kind.icon} {kind.title}", "k", kind.code) for kind in kinds.KINDS.values()]
    rows = [[_button("📷 По фото — как на картинке", "ph")], *_rows(buttons, 2), [_list()]]
    return CHOOSE, _keyboard(rows)


def question_screen(project: Project, draft: Draft) -> tuple[str, InlineKeyboardMarkup]:
    """The next question, with the answers as buttons and where the person is on the way."""
    kind, asked = kinds.kind_of(draft.kind), kinds.question(draft)
    total = len(kinds.steps(draft))
    lead = f"{kind.icon} {project.title} · {draft.step + 1} из {total}"
    buttons = [_button(label, "a", project.number, index) for index, (label, _) in enumerate(asked.options)]
    rows = [*_rows(buttons, asked.width), [InlineKeyboardButton(text="⏸ Отложить", callback_data=LIST)]]
    return f"{lead}\n\n{asked.text}", _keyboard(rows)


def caption(project: Project, facts: list[str], notes: list[str], ending: str = "") -> str:
    """What stands under the picture: the piece in a few lines, each warning in one, then the question."""
    kind = kinds.kind_of(Draft.load(project.piece).kind) if project.piece else None
    lines = [f"{kind.icon if kind else '🏗'} {project.title}", *facts]
    if notes:
        lines += ["", *(f"⚠️ {note}" for note in notes)]
    if ending:
        lines += ["", ending]
    text = "\n".join(lines)
    return text if len(text) <= CAPTION_LIMIT else text[: CAPTION_LIMIT - 1] + "…"


class PieceDesk:
    def __init__(
        self,
        bot: Bot,
        root: Path,
        spawn: Callable[[Awaitable[None]], None],
        caller: CallerFn | None = None,
        count: CountFn | None = None,
    ) -> None:
        self._bot = bot
        self._root = root
        self._spawn = spawn
        self._caller = caller
        self._count = count
        self._waiting: dict[int, Waiting] = {}

    # ------------------------------------------------------------------ where a message goes

    def waiting(self, user_id: int) -> bool:
        wait = self._waiting.get(user_id)
        if wait is not None and time.monotonic() - wait.at > PROMPT_IDLE_SECONDS:
            del self._waiting[user_id]
            return False
        return wait is not None

    def drop(self, user_id: int) -> None:
        self._waiting.pop(user_id, None)

    def _mine(self, member: AssistantMember, number: int) -> Project | None:
        return next((p for p in store.projects(self._root, member.telegram_id) if p.number == number), None)

    async def _forget(self, chat_id: int, message_id: int) -> None:
        with contextlib.suppress(TelegramAPIError):
            await self._bot.delete_message(chat_id, message_id)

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
        if code == "new":
            self.drop(user_id)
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
        project = self._mine(member, number)
        if project is None or project.piece is None:
            await self._say(user_id, message, NOT_YOURS, _keyboard([[_list()]]))
            return
        draft = Draft.load(project.piece)
        if code == "pv":  # the reading is right: on to the place's sizes
            await self._ask(user_id, project, draft, message)
            return
        if code == "rr":  # read the same photo again
            await remove_menu(callback)
            await self._reread(member, project, draft)
            return
        if code == "a":
            await self._answer_button(callback, member, project, draft, args)
        elif code == "x":  # «✖ Отмена» under a size prompt: the question comes back
            self.drop(user_id)
            await remove_menu(callback)
            await self._ask(user_id, project, draft)
        elif code == "b":  # build again what is described, after the worker was away
            await remove_menu(callback)
            self._start_build(member, project)
        elif code == "ok":
            await self._approve(callback, member, project)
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
        elif code == "sim":
            await self._drop_buttons(callback)
            await self._copy(member, project, draft)
        elif code == "arc":
            project.archived = not project.archived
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
        await self._say(chat_id, message, *question_screen(project, draft))

    async def _answer_button(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, draft: Draft, args: list[str]
    ) -> None:
        user_id = member.telegram_id
        message = callback.message if isinstance(callback.message, Message) else None
        if kinds.current(draft) is None:
            await self.open(user_id, project, message, STALE)
            return
        options = kinds.question(draft).options
        index = int(args[2]) if len(args) > 2 and args[2].isdigit() else -1
        if not 0 <= index < len(options):
            await self._ask(user_id, project, draft, message)
            return
        value = options[index][1]
        if value == kinds.OTHER:
            await remove_menu(callback)
            prompt = await send_prompt(self._bot, user_id, TYPE_SIZE, f"{PREFIX}:x:{project.number}")
            self._waiting[user_id] = Waiting(project.number, prompt.message_id, time.monotonic())
            return
        kinds.answer(draft, value)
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
            if image is None:
                await self._ask_photo(user_id, NEED_PHOTO)
            else:
                await self._from_photo(member, image, image_type)
            return True
        project = self._mine(member, wait.project)
        if project is None or project.piece is None:
            return True
        draft = Draft.load(project.piece)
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

    async def _read(
        self, member: AssistantMember, project: Project | None, image: bytes, image_type: str
    ) -> dict[str, Any] | None:
        """What a model sees in the photo: one call, paid, its cost counted to the person. None when the
        model could not be asked or gave nothing usable."""
        if self._caller is None:
            return None
        costs: list[float] = []
        messages, tools = photo.request(base64.b64encode(image).decode(), image_type)
        meta = project_llm.metadata(member.telegram_id, member.role, project, "piece-photo")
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

    async def _from_photo(self, member: AssistantMember, image: bytes, image_type: str) -> None:
        user_id = member.telegram_id
        status = await self._bot.send_message(user_id, LOOKING)
        try:
            reading = await self._read(member, None, image, image_type)
        finally:
            await self._forget(user_id, status.message_id)
        await self._show_reading(member, None, reading, (image, image_type))

    async def _reread(self, member: AssistantMember, project: Project, draft: Draft) -> None:
        stored = store.project_dir(self._root, project.id) / project.photos[0] if project.photos else None
        if stored is None or not stored.is_file():
            await self._ask_photo(member.telegram_id)
            return
        kind = "image/png" if stored.suffix == ".png" else "image/jpeg"
        status = await self._bot.send_message(member.telegram_id, LOOKING)
        try:
            reading = await self._read(member, project, stored.read_bytes(), kind)
        finally:
            await self._forget(member.telegram_id, status.message_id)
        await self._show_reading(member, project, reading, None)

    async def _show_reading(
        self,
        member: AssistantMember,
        project: Project | None,
        reading: dict[str, Any] | None,
        image: tuple[bytes, str] | None,
    ) -> None:
        """What was seen, said back in plain words, with the way on: to the sizes, or try again."""
        user_id = member.telegram_id
        again = _keyboard([[_button("📷 Другое фото", "ph")], [_button("🏗 Собрать кнопками", "new")], [_list()]])
        if reading is None:
            await send_long(self._bot, user_id, READ_FAILED, again)
            return
        kind = kinds.PHOTO
        try:
            seen = photo.wall_of(reading, float(kind.width), float(kind.heights[1]), float(kind.depths[1]))
        except ValueError:
            await send_long(self._bot, user_id, NOT_FURNITURE, again)
            return
        if project is None:
            project = store.create(self._root, seen.title, user_id)
            if image is not None:
                store.add_photo(self._root, project, image[0], "png" if image[1] == "image/png" else "jpg")
            draft = kinds.start("photo")
        else:
            draft = Draft.load(project.piece or kinds.start("photo").dump())
            project.title = seen.title
        draft.reading, draft.step = reading, 0
        draft.settings["title"] = seen.title
        project.piece = draft.dump()
        project.status = "talk"
        store.save(self._root, project)
        lines = [UNDERSTOOD, *photo.told(seen), "", TO_SIZES]
        markup = _keyboard(
            [
                [_button("✅ Верно, к размерам", "pv", project.number)],
                [_button("🔁 Посмотреть ещё раз", "rr", project.number), _button("🏗 Кнопками", "new")],
                [_list()],
            ]
        )
        await send_long(self._bot, user_id, "\n".join(lines), markup)

    # ------------------------------------------------------------------ building

    def _start_build(self, member: AssistantMember, project: Project) -> None:
        self._spawn(self._build(member, project.number))

    async def _build(self, member: AssistantMember, number: int) -> None:
        user_id = member.telegram_id
        project = self._mine(member, number)
        if project is None or project.piece is None:
            return
        draft = Draft.load(project.piece)
        draft.back, draft.asked = False, ()
        draft.step = len(kinds.steps(draft))  # every question is answered, whichever were asked again
        try:
            script, facts, notes = self._made(draft)
        except ValueError as exc:
            await self._offer_changes(user_id, project, draft, f"😿 {exc}")
            return
        if not jobs.worker_alive(self._root):
            await send_long(self._bot, user_id, AWAY, _keyboard([[_button("🔁 Собрать", "b", number)], [_list()]]))
            return
        status = await self._bot.send_message(user_id, BUILDING.format(title=project.title))
        try:
            async with ChatActionSender.upload_photo(chat_id=user_id, bot=self._bot):
                result, _ = await runner.run_script(
                    self._root, script, title=project.title, author=member.name, code=project.id.split("-", 1)[0],
                    facts=facts, notes=notes,
                )  # fmt: skip
        finally:
            await self._forget(user_id, status.message_id)
        project = self._mine(member, number) or project
        if not result.ok or not result.paper.passport:
            why = "служба не ответила" if "did not answer" in result.error else "модель не собралась"
            logger.warning("piece %s failed: %s %s", project.id, result.error, result.paper.passport_error)
            again = _keyboard([[_button("🔁 Собрать", "b", number)], [_list()]])
            await send_long(self._bot, user_id, FAILED.format(why=why), again)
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
        markup = _keyboard([[_button("✅ Делаем", "ok", number), _button("✏️ Изменить", "ch", number)], [_list()]])
        text = caption(project, facts, project.brief.warnings, ASK_BUILD)
        if picture is not None:
            await self._bot.send_photo(user_id, FSInputFile(picture), caption=text, reply_markup=markup)
        else:
            await send_long(self._bot, user_id, text, markup)

    @staticmethod
    def _made(draft: Draft) -> tuple[str, list[str], list[str]]:
        """What to build, as the worker's script, the piece in a few lines and its warnings. Raises
        ValueError with a reason a person understands."""
        if draft.kind == kinds.PHOTO.code:
            settings = draft.settings
            try:
                built = photo.wall_of(draft.reading or {}, settings["width"], settings["height"], settings["depth"])
                wall.boards(built)
            except (KeyError, ValueError) as exc:
                raise ValueError("Под эти размеры собрать не получается. Проверь ширину, высоту и глубину.") from exc
            return wall.script(built), wall.facts(built), [note.text for note in wall.advice(built)]
        spec = kinds.piece(draft)
        return carcass.script(spec), carcass.facts(spec), [note.text for note in carcass.advice(spec)]

    def _file(self, project: Project, version: int, name: str) -> Path | None:
        folder = store.version_path(self._root, project.id, version)
        path = folder / naming.version_file(project.id, version, f"_{name}")
        return path if path.is_file() else None

    def _latest(self, project: Project) -> int | None:
        built = store.built_versions(project)
        return built[-1].number if built else None

    # ------------------------------------------------------------------ after the picture

    async def _approve(self, callback: CallbackQuery, member: AssistantMember, project: Project) -> None:
        await self._drop_buttons(callback, "\n\n✅ Делаем")
        latest = project.latest()
        if latest is not None:
            latest.approved = True
        project.status = "done"
        store.save(self._root, project)
        await self._passport(member.telegram_id, project)

    async def _passport(self, chat_id: int, project: Project) -> None:
        version = self._latest(project)
        path = self._file(project, version, "passport.pdf") if version is not None else None
        if path is None:
            await self.open(chat_id, project, None, STALE)
            return
        markup = _keyboard(
            [
                [_button("📋 Таблица для распила", "cut", project.number)],
                [_button("🧬 Похожую", "sim", project.number), _list()],
            ]
        )
        name = naming.version_file(project.id, version or 0, ".pdf")
        await self._bot.send_document(
            chat_id, FSInputFile(path, filename=name), caption=PASSPORT.format(title=project.title), reply_markup=markup
        )

    async def _cut_list(self, chat_id: int, project: Project) -> None:
        version = self._latest(project)
        path = self._file(project, version, "drawing.json") if version is not None else None
        if path is None:
            await self.open(chat_id, project, None, STALE)
            return
        table = passport.cut_csv(json.loads(path.read_text(encoding="utf-8")))
        name = naming.version_file(project.id, version or 0, "_raskroy.csv")
        document = BufferedInputFile(table.encode("utf-8"), filename=name)
        await self._bot.send_document(chat_id, document, caption=CUT_LIST)

    async def _offer_changes(self, chat_id: int, project: Project, draft: Draft, lead: str) -> None:
        buttons = [_button(label, "cg", project.number, code) for label, code in kinds.changes(draft)]
        await send_long(self._bot, chat_id, lead, _keyboard([buttons, [_list()]]))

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
        await send_long(self._bot, member.telegram_id, lead, _keyboard([buttons, [go], [_list()]]))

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
            await self._ask(chat_id, project, draft, message)
            return
        if message is not None:
            await self._forget(chat_id, message.message_id)
        rows = [
            [_button("📄 Паспорт", "pdf", project.number), _button("✏️ Изменить", "ch", project.number)],
            [
                _button("🧬 Похожую", "sim", project.number),
                _button("↩️ Вернуть" if project.archived else "📥 В архив", "arc", project.number),
            ],
            [_list()],
        ]  # fmt: skip
        facts = [project.summary] if project.summary else []
        text = caption(project, facts, project.brief.warnings, note)
        picture = self._file(project, version, "show.png")
        if picture is not None:
            await self._bot.send_photo(chat_id, FSInputFile(picture), caption=text, reply_markup=_keyboard(rows))
        else:
            await send_long(self._bot, chat_id, text, _keyboard(rows))


def _list() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="← Проекты", callback_data=LIST)
