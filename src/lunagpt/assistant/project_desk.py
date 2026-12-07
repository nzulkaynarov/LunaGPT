"""«🏗 Проекты»: an adult describes a piece of furniture, Luna asks and advises, proposes, and only
after an agreement has it built: first a quick sketch, then the album, then the 3D file on request.

Each project is its owner's alone. Nothing here is a dead end: the buttons under every message come
from lunagpt.cad.flow, a build that fails or waits says so with a way on, and a project that was put
down keeps its question, its place in the list and every version ever built.
"""

import asyncio
import contextlib
import io
import logging
import time
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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

from lunagpt.assistant import maker_desk, piece_desk, project_llm
from lunagpt.assistant.model_files import AR_HINT, GLB_HINT, STEP_HINT
from lunagpt.assistant.project_llm import CallFn, Consulted, ModelsDown
from lunagpt.assistant.telegram import Previews, edit_screen, remove_menu, send_long, send_prompt
from lunagpt.cad import flow, jobs, naming, store
from lunagpt.cad.jobs import BuildJob, BuildResult, Requirements
from lunagpt.cad.kit import kit, shopping_lines
from lunagpt.cad.materials import DECORS, SHEETS
from lunagpt.cad.store import Brief, Job, Project, Question
from lunagpt.config import settings
from lunagpt.models import AssistantMember

logger = logging.getLogger("lunagpt.assistant.projects")

BTN_PROJECTS = "🏗 Проекты"
# Who has the section. While the owner is trying the first version it is the owner alone; the other
# adult gets it by adding "adult" here, moving the «## owner» lines of about.md to «## adult» and adding
# a "Что нового" line, which is what tells the family.
PROJECT_ROLES: tuple[str, ...] = ("owner",)
PREFIX = "pj"
PROJECT_PREFIXES = {PREFIX, piece_desk.PREFIX, maker_desk.PREFIX}
PAGE_SIZE = 6
SESSION_IDLE_SECONDS = 30 * 60
MAX_ATTEMPTS = 3  # how many times the engineer may fix a model the checks refused
POLL_SECONDS = 1.5
QUEUE_NOTICE_AFTER_SECONDS = 30
BUILD_LIMIT_SECONDS = {"sketch": 30 * 60, "final": 45 * 60}  # a job lost for longer than this is given up
SHELVES: dict[str, tuple[store.Shelf, str]] = {
    "a": ("active", "В работе"),
    "d": ("done", "Готовые"),
    "x": ("archive", "Архив"),
}

NOT_INSTALLED = "Раздел проектов на этом сервере не установлен."
NEW_PROMPT = (
    "🏗 Опиши, что хочешь сделать, или пришли фото вещи, которая нравится: шкаф, тумбу, стеллаж, полку. "
    "Ответь на это сообщение."
)
CHANGE_PROMPT = "✏️ Напиши, что изменить в проекте, ответом на это сообщение."
SEARCH_PROMPT = "🔎 Напиши слово из названия проекта ответом на это сообщение: «тумба», «прихожая»."
RENAME_PROMPT = "🏷 Напиши новое название проекта ответом на это сообщение."
FORK_PROMPT = (
    "🧬 Сделаю новый проект на основе этого, оригинал не трону. Напиши, что в новом должно быть иначе, ответом "
    "на это сообщение: «такой же, но шириной 60 см», «с дверями»."
)
PROMPTS = {"new": NEW_PROMPT, "change": CHANGE_PROMPT, "search": SEARCH_PROMPT, "rename": RENAME_PROMPT}
CANCEL = "c"  # «✖ Отмена» under a prompt of this section
EMPTY_SHELF = {
    "active": "Здесь пока пусто. Нажми «➕ Новая вещь»: пришли фото, опиши словами или выбери готовую.",
    "done": "Готовых проектов пока нет.",
    "archive": "В архиве ничего нет.",
}
STALE = "Эта кнопка уже не действует: проект ушёл дальше. Вот он сейчас."
NOT_YOURS = "Этот проект не найден среди твоих."
PAUSED = "⏸ Проект «{title}» отложен. Он ждёт в «🏗 Проекты», продолжим с того же места."
ASIDE = "⏸ Проект «{title}» поставила на паузу."
MODELS_DOWN = "😿 Модели сейчас недоступны. Проект на месте, попробуй ещё раз чуть позже."
DESIGNING = "🛠 Строю эскиз «{title}». Обычно это меньше минуты, пришлю сюда."
BUILDING_ALBUM = (
    "🎨 Делаю альбом «{title}» с реалистичными картинками. Это около трёх минут, можно пока заняться другим: "
    "пришлю сюда."
)
QUEUED = "⏳ Сервер сейчас занят другими задачами, проект стоит в очереди. Пришлю, как только будет готово."
WORKER_AWAY = (
    "⚠️ Служба, которая строит модели, сейчас не отвечает. Проект не потеряется: дострою, как только она вернётся."
)
GAVE_UP = "служба, которая строит модели, не ответила"
CHECK_WORDS = {
    "requested_size": "размеры получились не те, что договорились",
    "no_intersections": "детали наложились друг на друга",
    "thickness": "толщина детали не совпала с плитой",
    "dxf_outlines": "не получился контур детали для цеха",
}
FAILED = (
    "⚠️ С проектом «{title}» не получилось: {why}.\n\n"
    "Можно попробовать снова или изменить задание, например упростить: меньше секций, без дверей."
)
SHOP_HINT = (
    "📦 Для цеха: список деталей (таблица), контур каждой детали (DXF) и общая модель (STEP). "
    "Обычно цеху хватает списка деталей из альбома."
)
PRICE_PROMPT = (
    "Оцени, во сколько обойдётся самому сделать эту мебель. Найди в интернете (не больше двух запросов) "
    "сегодняшние цены в месте, где живёт человек: лист плиты, распил и оклейка кромки в цеху, крепёж. "
    "Ответь коротко и простыми словами: вилка «от и до» в местной валюте, из чего она сложилась, и что цены "
    "примерные и взяты из интернета. Если цен найти не удалось, честно скажи это и дай только количество, "
    "ничего не выдумывай.\n\nИзделие: {title}, {overall}.\nНужно купить:\n{items}\nГде живёт человек: {place}."
)
NO_PRICE = (
    "Не получилось узнать цены: поиск или модели сейчас недоступны. Количество есть в альбоме, на листе «Что купить»."
)
OFFER_BUTTON = "🏗 Начать проект"
FOUND_NONE = "Не нашла проектов по слову «{query}». Все твои проекты — в «🏗 Проекты»."
BUILT_NOTE = "🔨 Отлично, «{title}» собрано! Если захочешь похожую вещь, нажми «🧬 На основе»."
REMOVE, REMOVE_YES = "del", "dely"  # «🗑 Удалить» on a draft of any way, and the answer to "are you sure"
REMOVE_ASK = "🗑 Удалить черновик «{title}»? Ответы и фото в нём пропадут."
REMOVED = "🗑 Черновик «{title}» удалён."
ARCHIVED_NOTE = "📥 «{title}» в архиве. Вернуть можно в «🏗 Проекты» → «Архив»."

CountFn = Callable[[int, str, float], Awaitable[None]]
MayAskFn = Callable[[AssistantMember], Awaitable[bool]]
ChatFn = Callable[[str, str], Awaitable[str]]  # (system prompt, question) -> an answer that may search the web
AddToListFn = Callable[[AssistantMember, str, list[str], bool], Awaitable[str]]


@dataclass
class Session:
    """What the next message from this person is: an answer in a project's conversation, or the answer to
    a prompt of this section."""

    mode: str  # talk, new, change, search, rename
    project: int | None = None
    at: float = 0.0


@dataclass(frozen=True)
class Seed:
    """What a person said in the ordinary chat that could become a project."""

    text: str
    image: bytes | None = None
    image_type: str = "image/jpeg"


def _button(text: str, *parts: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=":".join([PREFIX, *(str(p) for p in parts)]))


def _rows(buttons: list[InlineKeyboardButton], width: int = 2) -> list[list[InlineKeyboardButton]]:
    return [buttons[i : i + width] for i in range(0, len(buttons), width)]


def sizes_text(asked: Requirements) -> str:
    if not (asked.width_mm and asked.height_mm and asked.depth_mm):
        return ""
    return f"{asked.width_mm:g} × {asked.height_mm:g} × {asked.depth_mm:g} мм"


MORE, LESS = "mo", "mb"  # open «Ещё» under a project's message, and close it again


def moves_keyboard(project: Project, in_conversation: bool = False, more: bool = False) -> InlineKeyboardMarkup:
    """The buttons the project's situation allows. The few main choices are on the message itself, the
    main one on a row of its own; the rest wait behind one button, so no title is cut off on a phone."""
    allowed = flow.moves(project, in_conversation)
    later = [m for m in allowed if m.more]
    if more:
        rows = _rows([_button(m.title, m.code, project.number) for m in later])
        return InlineKeyboardMarkup(inline_keyboard=[*rows, [_button("← Назад", LESS, project.number)]])
    main = [m for m in allowed if not m.more]
    rows = [[_button(m.title, m.code, project.number)] for m in main if m.wide]
    small = [_button(m.title, m.code, project.number) for m in main if not m.wide]
    if later:
        title = "➡️ Что дальше" if project.status == "done" and flow.situation(project) == "done" else "⋯ Ещё"
        small.insert(max(len(small) - 1, 0), _button(title, MORE, project.number))  # the way out stays last
    return InlineKeyboardMarkup(inline_keyboard=[*rows, *_rows(small)])


def card_text(project: Project) -> str:
    lines = [f"🏗 {project.title}", flow.STATUS_LABELS[flow.situation(project)]]
    if sizes_text(project.requirements):
        lines.append(f"Габариты: {sizes_text(project.requirements)} (ширина × высота × глубина)")
    if project.status != "talk":
        decor = DECORS[project.decor].title.lower() if project.decor in DECORS else project.decor
        lines.append(f"Материал: {SHEETS[project.brief.material].title}, {decor}")
    if project.based_on is not None:
        lines.append(f"Сделан на основе «{project.based_on.title}», версия {project.based_on.version}")
    if store.built_versions(project):
        lines.append(f"Версий: {len(store.built_versions(project))}")
    if project.brief.copies > 1:
        lines.append(f"Количество: {project.brief.copies} одинаковых")
    if project.brief.not_included:
        lines.append("Не входит: " + "; ".join(project.brief.not_included))
    if project.failure:
        lines.append(f"Не получилось: {project.failure}")
    lines.append(
        time.strftime("Изменён %d.%m.%Y", time.gmtime(project.updated + settings.luna_utc_offset_hours * 3600))
    )
    return "\n".join(lines)


def brief_card(project: Project) -> str:
    brief = project.brief
    lines = [f"📋 Предлагаю: {project.title}", "", brief.description, ""]
    lines.append(f"Габариты: {sizes_text(project.requirements)} (ширина × высота × глубина)")
    decor = DECORS[project.decor].title.lower() if project.decor in DECORS else project.decor
    lines.append(f"Материал: {SHEETS[brief.material].title}, {decor}")
    if brief.simplifications:
        lines += ["", "Что упростила:", *(f"• {line}" for line in brief.simplifications)]
    if brief.copies > 1:
        lines.append(f"Количество: {brief.copies} одинаковых. Построю одно, а детали и покупки посчитаю на все.")
    if brief.not_included:
        lines += ["", "❗ В этот проект не входит:", *(f"• {line}" for line in brief.not_included)]
        lines.append("Это можно сделать отдельными проектами.")
    if brief.warnings:
        lines += ["", "Что важно учесть:", *(f"• {line}" for line in brief.warnings)]
    if project.based_on is not None:
        lines += ["", f"На основе «{project.based_on.title}», версия {project.based_on.version}."]
    lines += ["", "Если всё так, сделаю эскиз: три вида с размерами, меньше минуты."]
    return "\n".join(lines)


def why_failed(result: BuildResult) -> str:
    """A refused build in the person's words, not the checks' names."""
    if result.error:
        return "модель не собралась"
    reasons = [CHECK_WORDS.get(check.name, check.name) for check in result.failed_checks()]
    return ", ".join(dict.fromkeys(reasons)) or "проверка не прошла"


class ProjectDesk:
    def __init__(
        self,
        bot: Bot,
        root: Path,
        *,
        call: CallFn,
        count: CountFn,
        may_ask: MayAskFn,
        add_to_list: AddToListFn | None = None,
        ask_reminder: Callable[[int], Awaitable[None]] | None = None,
        search_chat: ChatFn | None = None,
        place_of: Callable[[AssistantMember], str] | None = None,
    ) -> None:
        self._bot = bot
        self._root = root
        self._call = call
        self._count = count
        self._may_ask = may_ask
        self._add_to_list = add_to_list
        self._ask_reminder = ask_reminder
        self._search_chat = search_chat
        self._place_of = place_of
        self._sessions: dict[int, Session] = {}
        self._seeds: Previews[Seed] = Previews()
        self._offers: dict[int, str] = {}  # an offer made during a reply that has not been sent yet
        self._watching: dict[str, asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        # A new piece: a ready scheme by buttons, or a photo read into one (piece_desk); anything else, from
        # a photo or words, goes to the engineer (maker_desk). The consultant above serves older projects.
        self.maker = maker_desk.MakerDesk(bot, root, self._spawn, self._with_cost, count, may_ask)
        self.pieces = piece_desk.PieceDesk(
            bot, root, self._spawn, self._with_cost, count, may_ask, to_engineer=self.maker.start
        )

    # ------------------------------------------------------------------ where a message goes

    @property
    def installed(self) -> bool:
        return self._root.is_dir()

    def _session(self, user_id: int) -> Session | None:
        session = self._sessions.get(user_id)
        if session is not None and time.monotonic() - session.at > SESSION_IDLE_SECONDS:
            del self._sessions[user_id]  # a long silence: the next message is an ordinary one again
            return None
        return session

    def in_session(self, user_id: int) -> bool:
        return self._session(user_id) is not None or self.pieces.waiting(user_id) or self.maker.waiting(user_id)

    def leave(self, user_id: int) -> None:
        """A tap on the main menu means the person moved on; the project keeps its place."""
        self._sessions.pop(user_id, None)
        self.pieces.drop(user_id)
        self.maker.drop(user_id)

    def _enter(self, user_id: int, mode: str, project: int | None = None) -> None:
        self._sessions[user_id] = Session(mode=mode, project=project, at=time.monotonic())

    def _mine(self, member: AssistantMember, number: int) -> Project | None:
        for project in store.projects(self._root, member.telegram_id):
            if project.number == number:
                return project
        return None

    async def _send(self, chat_id: int, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
        await send_long(self._bot, chat_id, text, markup)

    def _spawn(self, coroutine: Awaitable[None]) -> None:
        task: asyncio.Task[None] = asyncio.ensure_future(coroutine)
        self._tasks.add(task)  # the event loop keeps only weak references to tasks
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ the library

    def library(
        self, member: AssistantMember, shelf_code: str = "a", page: int = 0
    ) -> tuple[str, InlineKeyboardMarkup]:
        shelf, title = SHELVES.get(shelf_code, SHELVES["a"])
        found = store.listing(self._root, member.telegram_id, shelf)
        last_page = max(len(found) - 1, 0) // PAGE_SIZE
        page = max(0, min(page, last_page))
        shown = found[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        lines = [f"🏗 Проекты · {title} ({len(found)})", ""]
        keyboard: list[list[InlineKeyboardButton]] = []
        for project in shown:
            status = flow.STATUS_LABELS[flow.situation(project)]
            size = project.summary if project.piece is not None else sizes_text(project.requirements)
            lines.append(f"• {project.title} — {status}" + (f" · {size}" if size else ""))
            keyboard.append([_button(project.title, "o", project.number)])
        if not shown:
            lines.append(EMPTY_SHELF[shelf])
        navigation = []
        if page > 0:
            navigation.append(_button("←", "l", shelf_code, page - 1))
        if page < last_page:
            navigation.append(_button("→", "l", shelf_code, page + 1))
        if navigation:
            keyboard.append(navigation)
        keyboard.append(
            [_button(("· " if code == shelf_code else "") + name, "l", code, 0) for code, (_, name) in SHELVES.items()]
        )
        new = InlineKeyboardButton(text="➕ Новая вещь", callback_data=f"{piece_desk.PREFIX}:new")
        keyboard.append([new, _button("🔎 Найти", "s")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=keyboard)

    async def view(self, member: AssistantMember) -> None:
        """«🏗 Проекты» was pressed."""
        if not self.installed:
            await self._send(member.telegram_id, NOT_INSTALLED)
            return
        await self._send(member.telegram_id, *self.library(member))

    async def show_found(self, member: AssistantMember, query: str) -> str:
        """The projects that match a word, as buttons; returns what was shown, for the chat model."""
        found = store.find(self._root, member.telegram_id, query)[:PAGE_SIZE] if self.installed else []
        if not found:
            await self._send(member.telegram_id, FOUND_NONE.format(query=query))
            return "Проектов по этому слову нет."
        keyboard = [[_button(f"{p.title} — {flow.STATUS_LABELS[flow.situation(p)]}", "o", p.number)] for p in found]
        keyboard.append([_button("← Проекты", "l", "a", 0)])
        await self._send(
            member.telegram_id, f"🔎 Нашла по слову «{query}»:", InlineKeyboardMarkup(inline_keyboard=keyboard)
        )
        return "Найденные проекты показаны кнопками."

    async def _card(self, member: AssistantMember, project: Project, note: str = "") -> None:
        text = f"{note}\n\n{card_text(project)}" if note else card_text(project)
        await self._send(member.telegram_id, text, moves_keyboard(project))

    # ------------------------------------------------------------------ starting from the ordinary chat

    async def offer(self, member: AssistantMember, text: str, photo: tuple[bytes, str] | None) -> str:
        """The chat model saw a wish to make furniture: one button turns the message into a project."""
        if not self.installed:
            return "Раздел проектов не установлен."
        seed = Seed(text=text, image=photo[0] if photo else None, image_type=photo[1] if photo else "image/jpeg")
        self._offers[member.telegram_id] = self._seeds.keep(member.telegram_id, seed)
        return "Кнопка «🏗 Начать проект» появится под твоим ответом."

    def offer_markup(self, user_id: int) -> InlineKeyboardMarkup | None:
        """The button for an offer just made, once: the bot puts it under the reply that mentions it."""
        token = self._offers.pop(user_id, None)
        if token is None:
            return None
        return InlineKeyboardMarkup(inline_keyboard=[[_button(OFFER_BUTTON, "st", token)]])

    # ------------------------------------------------------------------ the conversation

    async def on_input(
        self, member: AssistantMember, text: str, image: bytes | None = None, image_type: str = "image/jpeg"
    ) -> bool:
        """A message while this section is waiting for one. False means it was not about the project, so
        the bot answers it as usual; the project is put on pause, never lost."""
        user_id = member.telegram_id
        if await self.pieces.on_input(member, text, image, image_type):
            return True
        if self.maker.waiting(user_id):
            return await self.maker.on_input(member, text, image, image_type)
        session = self._session(user_id)
        if session is None:
            return False
        session.at = time.monotonic()
        if session.mode == "search":
            self.leave(user_id)
            await self.show_found(member, text)
            return True
        project = self._mine(member, session.project) if session.project is not None else None
        if session.mode == "rename" and project is not None:
            self.leave(user_id)
            project.title = text.strip()[:60] or project.title
            store.save(self._root, project)
            await self._card(member, project, "🏷 Переименовала.")
            return True
        if session.mode == "fork" and project is not None:
            latest = store.built_versions(project)
            source, project = (
                project,
                store.fork(self._root, project, latest[-1].number if latest else 1, f"{project.title} — вариант"),
            )
            self._enter(user_id, "talk", project.number)
            await self._send(user_id, f"🧬 Новый проект «{project.title}» на основе «{source.title}».")
        if session.mode == "change" and project is not None and project.status != "talk" and project.versions:
            self.leave(user_id)
            await self._start_design(member, project, change=text)
            return True
        if session.mode != "new" and project is None:
            self.leave(user_id)
            return False
        if not await self._may_ask(member):
            return True  # too fast; the question stays to be answered in a minute
        async with ChatActionSender.typing(chat_id=user_id, bot=self._bot):
            return await self._consult(member, project, text, image, image_type)

    async def _consult(
        self, member: AssistantMember, project: Project | None, text: str, image: bytes | None, image_type: str
    ) -> bool:
        user_id = member.telegram_id
        costs: list[float] = []
        meta = project_llm.metadata(user_id, member.role, project, "project-consult")
        try:
            said = await project_llm.consult(self._with_cost(costs), project, text, meta, image, image_type)
        except ModelsDown:
            retry = moves_keyboard(project, in_conversation=True) if project is not None else None
            await self._send(user_id, MODELS_DOWN, retry)
            return True
        finally:
            await self._count(user_id, "projects", sum(costs))
        if said.kind == "aside":
            self.leave(user_id)
            if project is not None:
                back = InlineKeyboardMarkup(inline_keyboard=[[_button("↩️ Вернуться к проекту", "go", project.number)]])
                await self._send(user_id, ASIDE.format(title=project.title), back)
            return False
        if project is None:
            project = store.create(self._root, said.title or "Новый проект", user_id)
        if image is not None:
            store.add_photo(self._root, project, image, "png" if image_type.endswith("png") else "jpg")
        project.say("user", f"[фото] {text}".strip() if image is not None else text)
        self._enter(user_id, "talk", project.number)
        await self._show(member, project, said)
        return True

    async def _show(self, member: AssistantMember, project: Project, said: Consulted) -> None:
        """Store what the consultant decided and show it with the buttons that fit."""
        args = said.args
        if said.kind == "ask":
            project.question = Question(
                text=str(args["question"]).strip(),
                options=args["options"],
                recommended=args.get("recommended"),
                why=str(args.get("why") or "").strip(),
            )
            lead = str(args.get("lead") or "").strip()
            spoken = "\n\n".join(part for part in (lead, project.question.text) if part)
            project.say("assistant", spoken)
            store.save(self._root, project)
            await self._ask(member.telegram_id, project, lead)
            return
        if said.kind == "say":
            text = str(args.get("text") or "").strip()
            project.say("assistant", text)
            store.save(self._root, project)
            await self._send(member.telegram_id, text, moves_keyboard(project, in_conversation=True))
            return
        project.requirements = Requirements(
            width_mm=float(args["width_mm"]), height_mm=float(args["height_mm"]), depth_mm=float(args["depth_mm"])
        )
        project.decor = args["decor"]
        project.brief = Brief(
            kind=str(args.get("kind") or "").strip(),
            room=str(args.get("room") or "").strip(),
            material=args["material"],
            description=str(args.get("description") or "").strip(),
            simplifications=[str(s).strip() for s in args.get("simplifications") or [] if str(s).strip()],
            warnings=[str(s).strip() for s in args.get("warnings") or [] if str(s).strip()],
            not_included=[str(s).strip() for s in args.get("not_included") or [] if str(s).strip()],
            copies=int(args.get("copies") or 1),
        )
        if project.status == "talk":
            project.status = "brief"
        project.question = None
        project.failure = ""
        project.say("assistant", f"Предложение: {project.brief.description}")
        store.save(self._root, project)
        self.leave(member.telegram_id)  # the proposal is answered with a button, not with a message
        await self._send(member.telegram_id, brief_card(project), moves_keyboard(project, in_conversation=True))

    async def _ask(self, chat_id: int, project: Project, lead: str = "") -> None:
        question = project.question
        if question is None:
            return
        lines = [lead, question.text] if lead else [question.text]
        if question.why:
            lines.append(f"Зачем спрашиваю: {question.why}")
        lines.append("Выбери вариант или ответь своими словами.")
        keyboard = [
            [_button(("⭐ " if index == question.recommended else "") + option, "q", project.number, index)]
            for index, option in enumerate(question.options)
        ]
        keyboard += moves_keyboard(project, in_conversation=True).inline_keyboard
        await self._send(chat_id, "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=keyboard))

    def _with_cost(self, costs: list[float]) -> CallFn:
        async def call(
            model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], meta: dict[str, Any],
            max_tokens: int, timeout: float,
        ) -> dict[str, Any]:  # fmt: skip
            if self._call is project_llm.gateway_call:
                return await project_llm.gateway_call(model, messages, tools, meta, max_tokens, timeout, costs.append)
            return await self._call(model, messages, tools, meta, max_tokens, timeout)

        return call

    # ------------------------------------------------------------------ building

    async def _start_design(
        self, member: AssistantMember, project: Project, change: str = "", base: int | None = None
    ) -> None:
        """The engineer writes the model and the worker builds the sketch; both run after this returns."""
        # Read again and claim in one step, with no await between: of two presses that were both read
        # before either started anything, only the first finds the project free.
        project = store.load(self._root, project.id) or project
        if project.job is not None:
            return
        project.job = Job(id="", stage="sketch", version=0, change=change)
        project.failure = ""
        store.save(self._root, project)
        await self._send(member.telegram_id, DESIGNING.format(title=project.title))
        self._spawn(self._design(member, project.id, change, base))

    async def _design(self, member: AssistantMember, project_id: str, change: str, base: int | None) -> None:
        project = store.load(self._root, project_id)
        if project is None:
            return
        latest = project.latest()
        base_version = base if base is not None else (latest.number if latest is not None else None)
        previous = store.script_of(self._root, project.id, base_version) if base_version is not None else None
        if previous is None:
            previous = store.seed_of(self._root, project.id)
            if previous is not None and not change:
                change = "Приведи модель в соответствие с согласованным предложением."
        rejected: list[tuple[str, str]] = []
        costs: list[float] = []
        result: BuildResult | None = None
        try:
            for attempt in range(1, MAX_ATTEMPTS + 1):
                meta = project_llm.metadata(member.telegram_id, member.role, project, "project-engineer")
                made = await project_llm.engineer(self._with_cost(costs), project, meta, previous, change, rejected)
                note = change or made.changed or ("первая версия" if not project.versions else "новая версия")
                version = store.add_version(self._root, project, made.script, note, base=base)
                job = self._job(
                    project,
                    version.number,
                    made.script,
                    made.requirements,
                    "sketch",
                    member,
                    made.summary,
                    made.assembly,
                )
                project.job = Job(id=job.id, stage="sketch", version=version.number, attempt=attempt, change=change)
                store.save(self._root, project)
                jobs.submit(self._root, job)
                result = await self._wait(member.telegram_id, project)
                if result is None or result.ok:
                    break
                rejected.append((made.script, project_llm.failure_text(result)))
                project = store.load(self._root, project_id) or project
            if result is not None and result.ok:
                project = store.load(self._root, project_id) or project
                project.requirements, project.summary, project.assembly = made.requirements, made.summary, made.assembly
                store.save(self._root, project)
        except ModelsDown:
            await self._fail(member.telegram_id, project_id, "модели сейчас недоступны")
            return
        finally:
            await self._count(member.telegram_id, "projects", sum(costs))
        await self._finished(member.telegram_id, project_id, result, changed=made.changed if result else "")

    def _job(
        self, project: Project, version: int, script: str, asked: Requirements, quality: str,
        member: AssistantMember, summary: str, assembly: list[str],
    ) -> BuildJob:  # fmt: skip
        return BuildJob(
            project=project.id, version=version, script=script, requirements=asked, decor=project.decor,
            quality="final" if quality == "final" else "sketch", title=project.title, author=member.name,
            summary=summary, assembly=assembly, copies=project.brief.copies,
        )  # fmt: skip

    async def _start_album(self, member: AssistantMember, project: Project) -> None:
        project = store.load(self._root, project.id) or project  # as in _start_design: one press, one build
        latest = project.latest()
        script = store.script_of(self._root, project.id, latest.number) if latest is not None else None
        if project.job is not None or latest is None or script is None:
            return
        job = self._job(
            project, latest.number, script, project.requirements, "final", member, project.summary, project.assembly
        )
        project.job = Job(id=job.id, stage="final", version=latest.number)
        project.failure = ""
        store.save(self._root, project)
        jobs.submit(self._root, job)
        await self._send(member.telegram_id, BUILDING_ALBUM.format(title=project.title))
        self._watch(member.telegram_id, project.id)

    def _watch(self, chat_id: int, project_id: str) -> None:
        if project_id in self._watching and not self._watching[project_id].done():
            return

        async def run() -> None:
            project = store.load(self._root, project_id)
            if project is None or project.job is None:
                return
            result = await self._wait(chat_id, project)
            await self._finished(chat_id, project_id, result)

        self._watching[project_id] = asyncio.ensure_future(run())

    async def _wait(self, chat_id: int, project: Project) -> BuildResult | None:
        """The result of the project's job, however long the queue; None when the job was lost. While
        waiting the person is told once if the server is busy and once if the worker is away."""
        job = project.job
        if job is None:
            return None
        told_queue = told_away = False
        while True:
            result = jobs.take_result(self._root, job.id)
            if result is not None:
                return result
            waited = time.time() - job.submitted
            if waited > BUILD_LIMIT_SECONDS[job.stage]:
                return None
            if not told_away and waited > jobs.HEARTBEAT_STALE_SECONDS and not jobs.worker_alive(self._root):
                told_away = True
                await self._send(chat_id, WORKER_AWAY)
            elif (
                not told_queue and waited > QUEUE_NOTICE_AFTER_SECONDS and (jobs.position(self._root, job.id) or 0) > 0
            ):
                told_queue = True
                await self._send(chat_id, QUEUED)
            await asyncio.sleep(POLL_SECONDS)

    async def _fail(self, chat_id: int, project_id: str, why: str) -> None:
        project = store.load(self._root, project_id)
        if project is None:
            return
        project.job = None
        project.failure = why
        store.save(self._root, project)
        await self._send(chat_id, FAILED.format(title=project.title, why=why), moves_keyboard(project))

    async def _finished(self, chat_id: int, project_id: str, result: BuildResult | None, changed: str = "") -> None:
        """A build ended: keep what it made and show it, or say what went wrong and what can be done."""
        project = store.load(self._root, project_id)
        if project is None or project.job is None:
            return
        job = project.job
        if result is None or not result.ok:
            await self._fail(chat_id, project_id, GAVE_UP if result is None else why_failed(result))
            return
        version = project.version(job.version)
        if version is not None:
            version.ok = True
            version.stage = "final" if job.stage == "final" else "sketch"
        project.job = None
        project.failure = ""
        project.status = "done" if job.stage == "final" else "sketch"
        if job.restore and result.measured:
            project.requirements = Requirements(
                width_mm=round(result.measured["width_mm"]),
                height_mm=round(result.measured["height_mm"]),
                depth_mm=round(result.measured["depth_mm"]),
            )
        store.save(self._root, project)
        folder = store.version_path(self._root, project.id, job.version)
        if job.stage == "sketch":
            lines = [f"📐 Эскиз «{project.title}», версия {job.version}", project.summary]
            lines.append(f"Получилось: {sizes_text(project.requirements)}, деталей: {len(result.parts)}.")
            if changed:
                lines.append(f"Что изменилось: {changed}")
            lines.append("Если всё так, сделаю альбом с реалистичными картинками: около трёх минут.")
            picture = result.files.get("sketch")
        else:
            lines = [
                f"✅ Альбом «{project.title}» готов.",
                "В нём картинки, виды с размерами, список деталей для цеха, что купить и порядок сборки.",
            ]
            if project.brief.not_included:
                lines.append(
                    "В этот проект не вошло: " + "; ".join(project.brief.not_included) + ". Это отдельные проекты: "
                    "«🏗 Проекты» → «➕ Новая вещь»."
                )
            # The picture of the piece, not the album's first page: a page of A4 cannot be read in a chat.
            picture = result.files.get("view_1") or result.files.get("album")
        caption = "\n\n".join(line for line in lines if line)
        markup = moves_keyboard(project)
        try:
            if picture and (folder / picture).exists():
                await self._bot.send_photo(
                    chat_id, FSInputFile(folder / picture), caption=caption[:1024], reply_markup=markup
                )
                return
        except TelegramAPIError as exc:
            logger.warning("could not send a project picture: %s", type(exc).__name__)
        await self._send(chat_id, caption, markup)

    async def resume(self) -> int:
        """After a restart: watch again every build that was under way; one that had not reached the
        worker yet is given back to the person as something to try again."""
        resumed = 0
        if not self.installed:
            return 0
        await self.maker.resume()
        for project in store.projects(self._root):
            if project.job is None or project.contract is not None:
                continue
            if not project.job.id:
                await self._fail(project.owner, project.id, "работа прервалась")
                continue
            self._watch(project.owner, project.id)
            resumed += 1
        return resumed

    # ------------------------------------------------------------------ files and what comes after

    async def _document(self, chat_id: int, path: Path, caption: str = "") -> None:
        if not path.exists():
            await self._send(chat_id, "Этого файла у версии нет: его делает альбом.")
            return
        await self._bot.send_document(chat_id, FSInputFile(path, filename=path.name), caption=caption or None)

    def _version_file(self, project: Project, suffix: str, version: int | None = None) -> Path:
        number = version if version is not None else (project.latest().number if project.latest() else 1)  # type: ignore[union-attr]
        return store.version_path(self._root, project.id, number) / naming.version_file(project.id, number, suffix)

    async def _shop_files(self, chat_id: int, project: Project) -> None:
        latest = project.latest()
        if latest is None:
            return
        folder = store.version_path(self._root, project.id, latest.number)
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted((folder / "dxf").glob("*.dxf")):
                archive.write(path, f"dxf/{path.name}")
            for suffix in ("_spec.csv", ".step"):
                path = self._version_file(project, suffix)
                if path.exists():
                    archive.write(path, path.name)
        name = naming.version_file(project.id, latest.number, "_dlya-tseha.zip")
        await self._bot.send_document(chat_id, BufferedInputFile(packed.getvalue(), filename=name), caption=SHOP_HINT)

    def _result(self, project: Project) -> BuildResult | None:
        latest = project.latest()
        if latest is None:
            return None
        try:
            text = (store.version_path(self._root, project.id, latest.number) / "result.json").read_text(
                encoding="utf-8"
            )
            return BuildResult.model_validate_json(text)
        except (OSError, ValueError):
            return None

    async def _price(self, member: AssistantMember, project: Project) -> None:
        result = self._result(project)
        if result is None or self._search_chat is None:
            await self._send(member.telegram_id, NO_PRICE, moves_keyboard(project))
            return
        items = "\n".join(
            f"- {line}" for line in shopping_lines(kit(result.parts, result.contacts, project.brief.copies))
        )
        place = self._place_of(member) if self._place_of is not None else ""
        question = PRICE_PROMPT.format(
            title=project.title, overall=sizes_text(project.requirements), items=items, place=place or "не указано"
        )
        async with ChatActionSender.typing(chat_id=member.telegram_id, bot=self._bot):
            try:
                answer = await self._search_chat("Ты помогаешь оценить стоимость самодельной мебели.", question)
            except Exception:
                logger.warning("could not estimate the price", exc_info=True)
                answer = ""
        await self._send(member.telegram_id, f"💰 {answer}" if answer else NO_PRICE, moves_keyboard(project))

    # ------------------------------------------------------------------ buttons

    async def handle(self, callback: CallbackQuery, member: AssistantMember, prefix: str, args: list[str]) -> None:
        user_id = member.telegram_id
        if not self.installed:
            await self._edit(callback, NOT_INSTALLED, None)
            return
        if prefix == piece_desk.PREFIX:
            self._sessions.pop(user_id, None)
            self.maker.drop(user_id)
            await self.pieces.handle(callback, member, args)
            return
        if prefix == maker_desk.PREFIX:
            self._sessions.pop(user_id, None)
            self.pieces.drop(user_id)
            await self.maker.handle(callback, member, args)
            return
        code = args[0] if args else "l"
        if code == "l":
            shelf = args[1] if len(args) > 1 else "a"
            page = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
            self.leave(user_id)
            await self._edit(callback, *self.library(member, shelf, page))
            return
        if code == "st":  # an offer in the chat: what was said and sent there starts the piece
            self.leave(user_id)
            seed = self._seeds.take(user_id, args[1] if len(args) > 1 else None)
            await remove_menu(callback)
            if seed is None:
                await self.pieces.choose(user_id)
            else:
                await self.pieces.from_seed(member, seed.text, seed.image, seed.image_type)
            return
        if code == "n":  # an old button: the first screen of a new piece
            self.leave(user_id)
            await remove_menu(callback)
            await self.pieces.choose(user_id)
            return
        if code == "s":
            mode = "search"
            self._enter(user_id, mode)
            await remove_menu(callback)
            await send_prompt(self._bot, user_id, PROMPTS[mode], f"{PREFIX}:{CANCEL}")
            return
        if code == CANCEL:
            self.leave(user_id)
            await remove_menu(callback)
            await self._send(user_id, *self.library(member))
            return
        number = int(args[1]) if len(args) > 1 and args[1].isdigit() else -1
        project = self._mine(member, number)
        if project is None:
            await self._edit(callback, NOT_YOURS, None)
            return
        if code == "o":
            self.leave(user_id)
            message = callback.message if isinstance(callback.message, Message) else None
            if project.piece is not None:
                await self.pieces.open(user_id, project, message)
                return
            if project.contract is not None:
                await self.maker.open(user_id, project, message)
                return
            await self._edit(callback, card_text(project), moves_keyboard(project))
            return
        if code in (REMOVE, REMOVE_YES):
            await self._remove(callback, member, project, sure=code == REMOVE_YES)
            return
        if code in (MORE, LESS):
            if isinstance(callback.message, Message):
                with contextlib.suppress(TelegramAPIError):
                    await callback.message.edit_reply_markup(reply_markup=moves_keyboard(project, more=code == MORE))
            return
        if code == "q":
            await self._answer_option(callback, member, project, args)
            return
        if code in ("v", "vc", "f3", "shl"):
            await self._sub_action(callback, member, project, code, args)
            return
        if not flow.allowed(project, code):
            await self._card(member, project, STALE)
            return
        await self._move(callback, member, project, code)

    async def _remove(self, callback: CallbackQuery, member: AssistantMember, project: Project, sure: bool) -> None:
        """A draft nobody needs goes for good, after one question. What was built is never deleted."""
        user_id = member.telegram_id
        self.leave(user_id)
        back = _button("← Нет, оставить", "o", project.number)
        if not store.removable(project) or self.pieces.building(project.id) or self.maker.building(project.id):
            kept = InlineKeyboardMarkup(inline_keyboard=[[_button("← К проекту", "o", project.number)]])
            await self._edit(callback, STALE, kept)
        elif not sure:
            yes = _button("🗑 Да, удалить", REMOVE_YES, project.number)
            await self._edit(
                callback, REMOVE_ASK.format(title=project.title), InlineKeyboardMarkup(inline_keyboard=[[yes], [back]])
            )
        else:
            store.remove(self._root, project)
            text, markup = self.library(member)
            await self._edit(callback, f"{REMOVED.format(title=project.title)}\n\n{text}", markup)

    async def _answer_option(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, args: list[str]
    ) -> None:
        question = project.question
        index = int(args[2]) if len(args) > 2 and args[2].isdigit() else -1
        if question is None or not 0 <= index < len(question.options) or flow.situation(project) != "talk":
            await self._card(member, project, STALE)
            return
        await self._keep_without_buttons(callback, f"\n\n→ {question.options[index]}")
        self._enter(member.telegram_id, "talk", project.number)
        await self.on_input(member, question.options[index])

    async def _move(self, callback: CallbackQuery, member: AssistantMember, project: Project, code: str) -> None:
        user_id = member.telegram_id
        if code == flow.SKIP.code and project.question is not None and project.question.recommended is not None:
            chosen = project.question.options[project.question.recommended]
            await self._keep_without_buttons(callback, f"\n\n→ {chosen} (как советуешь)")
            self._enter(user_id, "talk", project.number)
            await self.on_input(member, f"{chosen} — на твоё усмотрение")
        elif code == flow.RESUME.code:
            self._enter(user_id, "talk", project.number)
            await remove_menu(callback)
            if project.question is not None:
                await self._ask(user_id, project, f"Продолжаем «{project.title}».")
            else:
                await self.on_input(member, "Давай продолжим.")
        elif code == flow.PAUSE.code:
            self.leave(user_id)
            await self._keep_without_buttons(callback)
            await self._send(user_id, PAUSED.format(title=project.title))
        elif code == flow.LIST.code:
            self.leave(user_id)
            await self._edit(callback, *self.library(member, "x" if project.archived else "a"))
        elif code == flow.SKETCH.code:
            await self._keep_without_buttons(callback)
            await self._start_design(member, project)
        elif code == flow.ALBUM.code:
            await self._keep_without_buttons(callback)
            await self._start_album(member, project)
        elif code == flow.RETRY.code:
            await self._keep_without_buttons(callback)
            latest = project.latest()
            if latest is not None and latest.stage == "sketch" and latest.ok:
                await self._start_album(member, project)
            else:
                await self._start_design(member, project)
        elif code == flow.CHANGE.code:
            mode = "change" if project.versions and project.status != "talk" else "talk"
            self._enter(user_id, mode, project.number)
            await send_prompt(self._bot, user_id, CHANGE_PROMPT, f"{PREFIX}:{CANCEL}")
        elif code == flow.RENAME.code:
            self._enter(user_id, "rename", project.number)
            await send_prompt(self._bot, user_id, RENAME_PROMPT, f"{PREFIX}:{CANCEL}")
        elif code == flow.VERSIONS.code:
            await self._edit(callback, *self._versions(project))
        elif code == flow.SKETCH_FILE.code:
            done = [v for v in project.versions if v.stage]
            await self._document(user_id, self._version_file(project, "_eskiz.pdf", done[-1].number if done else None))
        elif code == flow.ALBUM_FILE.code:
            await self._document(user_id, self._version_file(project, "_albom.pdf"))
        elif code == flow.MODEL_3D.code:
            choose = InlineKeyboardMarkup(
                inline_keyboard=[
                    [_button("iPhone и iPad (.usdz)", "f3", project.number, "u")],
                    [_button("Android и браузер (.glb)", "f3", project.number, "g")],
                    [_button("Для инженера (.step)", "f3", project.number, "s")],
                ]
            )
            await self._send(user_id, "📱 В каком виде прислать 3D-модель?", choose)
        elif code == flow.SHOP_FILES.code:
            await self._shop_files(user_id, project)
        elif code == flow.PRICE.code:
            await self._price(member, project)
        elif code == flow.SHOPPING.code:
            choose = InlineKeyboardMarkup(
                inline_keyboard=[
                    [_button("🏠 В семейные «Покупки»", "shl", project.number, "f")],
                    [_button("👤 В мой личный список", "shl", project.number, "p")],
                ]
            )
            await self._send(user_id, "🛒 В какой список добавить покупки для проекта?", choose)
        elif code == flow.REMIND.code and self._ask_reminder is not None:
            await self._ask_reminder(user_id)
        elif code == flow.BUILT.code:
            project.status = "built"
            store.save(self._root, project)
            await self._card(member, project, BUILT_NOTE.format(title=project.title))
        elif code == flow.FORK.code:
            # Nothing is created yet: a press followed by «✖ Отмена» must not leave an empty project behind.
            self._enter(user_id, "fork", project.number)
            await send_prompt(self._bot, user_id, FORK_PROMPT, f"{PREFIX}:{CANCEL}")
        elif code == flow.ARCHIVE.code:
            project.archived = True
            store.save(self._root, project)
            self.leave(user_id)
            await self._edit(
                callback,
                ARCHIVED_NOTE.format(title=project.title),
                InlineKeyboardMarkup(inline_keyboard=[[_button("← Проекты", "l", "a", 0)]]),
            )
        elif code == flow.RESTORE.code:
            project.archived = False
            store.save(self._root, project)
            await self._edit(callback, card_text(project), moves_keyboard(project))

    def _versions(self, project: Project) -> tuple[str, InlineKeyboardMarkup]:
        lines = [f"🗂 Версии «{project.title}»", ""]
        keyboard = []
        for version in store.built_versions(project):
            state = "альбом" if version.stage == "final" else "эскиз"
            lines.append(f"Версия {version.number} — {state}" + (f": {version.note}" if version.note else ""))
            keyboard.append([_button(f"Версия {version.number}", "v", project.number, version.number)])
        keyboard.append([_button("← К проекту", "o", project.number)])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=keyboard)

    async def _sub_action(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, code: str, args: list[str]
    ) -> None:
        user_id = member.telegram_id
        arg = args[2] if len(args) > 2 else ""
        if code == "f3":
            await remove_menu(callback)
            suffix, hint = {"u": (".usdz", AR_HINT), "g": (".glb", GLB_HINT), "s": (".step", STEP_HINT)}.get(
                arg, (".glb", "")
            )
            await self._document(user_id, self._version_file(project, suffix), hint)
            return
        if code == "shl":
            await remove_menu(callback)
            result = self._result(project)
            if result is None or self._add_to_list is None:
                await self._send(user_id, "Список покупок появится после альбома.", moves_keyboard(project))
                return
            items = [
                f"{line} — для «{project.title}»"
                for line in shopping_lines(kit(result.parts, result.contacts, project.brief.copies))
            ]
            said = await self._add_to_list(member, "Покупки" if arg == "f" else "Мои дела", items, arg != "f")
            await self._send(user_id, said, moves_keyboard(project))
            return
        number = int(arg) if arg.isdigit() else -1
        version = project.version(number)
        if version is None or not version.ok:
            await self._card(member, project, STALE)
            return
        if code == "v":
            folder = store.version_path(self._root, project.id, number)
            picture = folder / naming.version_file(
                project.id, number, "_albom.png" if version.stage == "final" else "_eskiz.png"
            )
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [_button("▶️ Продолжить с этой версии", "vc", project.number, number)],
                    [
                        _button("← Версии", flow.VERSIONS.code, project.number),
                        _button("← К проекту", "o", project.number),
                    ],
                ]
            )
            caption = f"Версия {number} «{project.title}»" + (f": {version.note}" if version.note else "")
            with contextlib.suppress(TelegramAPIError):
                if picture.exists():
                    await self._bot.send_photo(
                        user_id, FSInputFile(picture), caption=caption[:1024], reply_markup=keyboard
                    )
                    return
            await self._send(user_id, caption, keyboard)
            return
        # vc: an earlier version becomes the newest again, as a new version, so nothing built since is lost
        script = store.script_of(self._root, project.id, number)
        if script is None or project.job is not None or project.archived:
            await self._card(member, project, STALE)
            return
        await remove_menu(callback)
        fresh = store.add_version(self._root, project, script, f"как версия {number}", base=number)
        # No size is asked of it: the version is rebuilt as it was, and its sizes become the project's.
        job = self._job(
            project, fresh.number, script, Requirements(), "sketch", member, project.summary, project.assembly
        )
        project.job = Job(id=job.id, stage="sketch", version=fresh.number, restore=True)
        project.failure = ""
        store.save(self._root, project)
        jobs.submit(self._root, job)
        await self._send(user_id, DESIGNING.format(title=project.title))
        self._watch(user_id, project.id)

    async def _keep_without_buttons(self, callback: CallbackQuery, added: str = "") -> None:
        """A message whose button was pressed stays as the record of what was said, without its buttons."""
        message = callback.message
        if not isinstance(message, Message):
            return
        with contextlib.suppress(TelegramAPIError):
            if added and message.text:
                await message.edit_text(message.text + added, reply_markup=None)
            else:
                await message.edit_reply_markup(reply_markup=None)

    async def _edit(self, callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None) -> None:
        """Redraw the screen in place; under a picture or a file there is no text to redraw, so the
        picture keeps its place without buttons and the screen comes as a new message."""
        message = callback.message
        if not isinstance(message, Message):
            return
        if message.text is None:
            with contextlib.suppress(TelegramAPIError):
                await message.edit_reply_markup(reply_markup=None)
            await self._send(message.chat.id, text, markup)
            return
        await edit_screen(message, text, markup)
