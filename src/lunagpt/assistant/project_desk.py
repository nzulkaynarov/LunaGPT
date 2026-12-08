"""«🏗 Проекты»: a person's pieces, each their own. A new piece is made from ready schemes by buttons or
from a photo (piece_desk), or by the engineer from a plan (maker_desk); a finished one, whichever way it
was made, has one card (project_card). This module is the list, the search, the name and the way in.

Nothing here is a dead end: a project that was put down keeps its question, its place in the list and
every version ever built; a draft nobody needs can be deleted, what was built only put away.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from lunagpt.assistant import maker_desk, piece_desk, project_card, project_llm
from lunagpt.assistant.project_card import Card, sizes_line
from lunagpt.assistant.project_llm import CallFn
from lunagpt.assistant.telegram import Previews, edit_screen, remove_menu, send_long, send_prompt
from lunagpt.cad import sizes, store
from lunagpt.cad.store import Project
from lunagpt.models import AssistantMember

logger = logging.getLogger("lunagpt.assistant.projects")

BTN_PROJECTS = "🏗 Проекты"
# Who has the section. While the owner is trying the first version it is the owner alone; the other
# adult gets it by adding "adult" here, moving the «## owner» lines of about.md to «## adult» and adding
# a "Что нового" line, which is what tells the family.
PROJECT_ROLES: tuple[str, ...] = ("owner", "adult")  # opened to the second adult 2026-12-09
PREFIX = "pj"
PROJECT_PREFIXES = {PREFIX, piece_desk.PREFIX, maker_desk.PREFIX}
PAGE_SIZE = 6
SESSION_IDLE_SECONDS = 30 * 60
SHELVES: dict[str, tuple[store.Shelf, str]] = {
    "a": ("active", "В работе"),
    "d": ("done", "Готовые"),
    "x": ("archive", "Архив"),
}

NOT_INSTALLED = "Раздел проектов на этом сервере не установлен."
SEARCH_PROMPT = "🔎 Напиши слово из названия проекта ответом на это сообщение: «тумба», «прихожая»."
RENAME_PROMPT = "🏷 Напиши новое название «{title}» ответом на это сообщение."
RENAMED = "🏷 Переименовала."
CANCEL = "c"  # «✖ Отмена» under a prompt of this section
EMPTY_SHELF = {
    "active": "Здесь пока пусто. Нажми «➕ Новая вещь»: пришли фото, опиши словами или выбери готовую.",
    "done": "Готовых проектов пока нет.",
    "archive": "В архиве ничего нет.",
}
STALE = "Эта кнопка уже не действует: проект ушёл дальше. Вот он сейчас."
NOT_YOURS = "Этот проект не найден среди твоих."
BUSY = "⏳ «{title}» сейчас строится. Пришлю, как будет готово."
OFFER_BUTTON = "🏗 Начать проект"
FOUND_NONE = "Не нашла проектов по слову «{query}». Все твои проекты — в «🏗 Проекты»."
REMOVE, REMOVE_YES = "del", "dely"  # «🗑 Удалить» on a draft of any way, and the answer to "are you sure"
REMOVE_ASK = "🗑 Удалить черновик «{title}»? Ответы и фото в нём пропадут."
REMOVED = "🗑 Черновик «{title}» удалён."
STATUS_LABELS = {
    "archived": "📥 в архиве",
    "building": "⏳ строится",
    "failed": "⚠️ не получилось, нужен твой выбор",
    "talk": "💬 ждёт твоего ответа",
    "brief": "📋 план готов",
    "sketch": "📐 эскиз готов",
    "done": "✅ готов",
    "built": "🔨 собрано",
}

CountFn = Callable[[int, str, float], Awaitable[None]]
MayAskFn = Callable[[AssistantMember], Awaitable[bool]]


def situation(project: Project) -> str:
    """Where the project stands, as the person sees it in the list. Being put away, a build under way and
    a build that failed come before the milestone, because they decide what can be done now."""
    if project.archived:
        return "archived"
    if project.job is not None:
        return "building"
    if project.failure:
        return "failed"
    return project.status


def label(project: Project) -> str:
    return STATUS_LABELS[situation(project)]


def size_of(project: Project) -> str:
    if project.piece is not None:
        return sizes.restated(project.summary).split(" (", 1)[0]
    plan = project.contract or {}
    if all(isinstance(plan.get(k), int | float) for k in ("width_mm", "depth_mm", "height_mm")):
        return sizes_line(plan).split(" (", 1)[0]
    return ""


@dataclass
class Session:
    """What the next message from this person is: the answer to a prompt of this section."""

    mode: str  # search, rename
    project: int | None = None
    at: float = 0.0
    prompt: int | None = None


@dataclass(frozen=True)
class Seed:
    """What a person said in the ordinary chat that could become a project."""

    text: str
    image: bytes | None = None
    image_type: str = "image/jpeg"


def _button(text: str, *parts: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=":".join([PREFIX, *(str(p) for p in parts)]))


class ProjectDesk:
    def __init__(
        self,
        bot: Bot,
        root: Path,
        *,
        call: CallFn,
        count: CountFn,
        may_ask: MayAskFn,
        add_to_list: project_card.AddToListFn | None = None,
        search_chat: project_card.ChatFn | None = None,
        place_of: Callable[[AssistantMember], str] | None = None,
    ) -> None:
        self._bot = bot
        self._root = root
        self._call = call
        self._sessions: dict[int, Session] = {}
        self._seeds: Previews[Seed] = Previews()
        self._offers: dict[int, str] = {}  # an offer made during a reply that has not been sent yet
        self._tasks: set[asyncio.Task[None]] = set()
        self.card = Card(bot, root, add_to_list, search_chat, place_of)
        # A new piece: a ready scheme by buttons, or a photo read into one (piece_desk); anything else, from
        # a photo or words, goes to the engineer (maker_desk).
        self.maker = maker_desk.MakerDesk(bot, root, self._spawn, self._with_cost, count, may_ask, card=self.card)
        self.pieces = piece_desk.PieceDesk(
            bot, root, self._spawn, self._with_cost, count, may_ask, to_engineer=self.maker.start, card=self.card
        )

    # ------------------------------------------------------------------ where a message goes

    @property
    def installed(self) -> bool:
        return self._root.is_dir()

    def _session(self, user_id: int) -> Session | None:
        session = self._sessions.get(user_id)
        if session is not None and time.monotonic() - session.at > SESSION_IDLE_SECONDS:
            self.leave(user_id)  # a long silence: the next message is an ordinary one again
            return None
        return session

    def in_session(self, user_id: int) -> bool:
        return self._session(user_id) is not None or self.pieces.waiting(user_id) or self.maker.waiting(user_id)

    def leave(self, user_id: int) -> None:
        """A tap on the main menu means the person moved on; the project keeps its place."""
        session = self._sessions.pop(user_id, None)
        if session is not None and session.prompt is not None:
            self._spawn(self._forget(user_id, session.prompt))
        self.pieces.drop(user_id)
        self.maker.drop(user_id)

    async def _forget(self, chat_id: int, message_id: int) -> None:
        with contextlib.suppress(TelegramAPIError):  # too old to delete, or already gone
            await self._bot.delete_message(chat_id, message_id)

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

    def _with_cost(self, costs: list[float]) -> CallFn:
        async def call(
            model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], meta: dict[str, Any],
            max_tokens: int, timeout: float,
        ) -> dict[str, Any]:  # fmt: skip
            if self._call is project_llm.gateway_call:
                return await project_llm.gateway_call(model, messages, tools, meta, max_tokens, timeout, costs.append)
            return await self._call(model, messages, tools, meta, max_tokens, timeout)

        return call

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
            size = size_of(project)
            lines.append(f"• {project.title} — {label(project)}" + (f" · {size}" if size else ""))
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
        keyboard = [[_button(f"{p.title} — {label(p)}", "o", p.number)] for p in found]
        keyboard.append([_button("← Проекты", "l", "a", 0)])
        await self._send(
            member.telegram_id, f"🔎 Нашла по слову «{query}»:", InlineKeyboardMarkup(inline_keyboard=keyboard)
        )
        return "Найденные проекты показаны кнопками."

    async def _open(self, member: AssistantMember, project: Project, message: Message | None, note: str = "") -> None:
        """A project as it stands now, drawn by the way it was made."""
        maker_desk.adopt(self._root, project)  # a project of the first way goes on with the engineer
        if project.piece is not None:
            await self.pieces.open(member.telegram_id, project, message, note)
        else:
            await self.maker.open(member.telegram_id, project, message, note)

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

    # ------------------------------------------------------------------ typed answers

    async def on_input(
        self, member: AssistantMember, text: str, image: bytes | None = None, image_type: str = "image/jpeg"
    ) -> bool:
        """A message while this section is waiting for one. False means it was not about the project, so
        the bot answers it as usual; the project keeps its place."""
        user_id = member.telegram_id
        if await self.pieces.on_input(member, text, image, image_type):
            return True
        if self.maker.waiting(user_id):
            return await self.maker.on_input(member, text, image, image_type)
        session = self._sessions.pop(user_id, None) if self._session(user_id) is not None else None
        if session is None:
            return False
        if session.prompt is not None:  # answered: the prompt goes from the chat
            await self._forget(user_id, session.prompt)
        if session.mode == "search":
            await self.show_found(member, text)
            return True
        project = self._mine(member, session.project) if session.project is not None else None
        if session.mode == "rename" and project is not None and text.strip():
            project.title = text.strip()[:60]
            for plan in (project.contract, project.made):  # what the planner reads keeps the new name too
                if plan:
                    plan["title"] = project.title
            store.save(self._root, project)
            await self._open(member, project, None, RENAMED)
            return True
        return False

    async def resume(self, member_of: maker_desk.MemberFn | None = None) -> int:
        """After a restart: projects of the first way go on with the engineer, and builds a restart cut
        off go on by themselves (`member_of` says whom for). Returns how many builds there were."""
        if not self.installed:
            return 0
        for project in store.projects(self._root):
            maker_desk.adopt(self._root, project)
        return await self.maker.resume(member_of) + await self.pieces.resume(member_of)

    # ------------------------------------------------------------------ buttons

    async def handle(self, callback: CallbackQuery, member: AssistantMember, prefix: str, args: list[str]) -> None:
        user_id = member.telegram_id
        if not self.installed:
            await self._edit(callback, NOT_INSTALLED, None)
            return
        if prefix in (piece_desk.PREFIX, maker_desk.PREFIX):
            self._sessions.pop(user_id, None)
            if prefix == piece_desk.PREFIX:
                self.maker.drop(user_id)
                await self.pieces.handle(callback, member, args)
            else:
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
            self.leave(user_id)
            await remove_menu(callback)
            prompt = await send_prompt(self._bot, user_id, SEARCH_PROMPT, f"{PREFIX}:{CANCEL}")
            self._sessions[user_id] = Session("search", None, time.monotonic(), prompt.message_id)
            return
        if code == CANCEL:
            session = self._sessions.pop(user_id, None)
            await remove_menu(callback)
            if session is not None and session.mode == "search":
                await self._send(user_id, *self.library(member))
            return
        number = int(args[1]) if len(args) > 1 and args[1].isdigit() else -1
        project = self._mine(member, number)
        if project is None:
            await self._edit(callback, NOT_YOURS, None)
            return
        message = callback.message if isinstance(callback.message, Message) else None
        if code == "o":
            self.leave(user_id)
            await self._open(member, project, message)
        elif code in (REMOVE, REMOVE_YES):
            await self._remove(callback, member, project, sure=code == REMOVE_YES)
        elif code == "rn":
            self.leave(user_id)
            prompt = await send_prompt(
                self._bot, user_id, RENAME_PROMPT.format(title=project.title), f"{PREFIX}:{CANCEL}"
            )
            self._sessions[user_id] = Session("rename", project.number, time.monotonic(), prompt.message_id)
        elif code in Card.CODES:
            if self.pieces.building(project.id) or self.maker.building(project.id) or project.job is not None:
                await self._send(user_id, BUSY.format(title=project.title))
                return
            maker_desk.adopt(self._root, project)
            await self.card.handle(callback, member, project, code, args)
        else:  # a button of a message from before: the project as it is now
            await self._open(member, project, None, STALE)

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
