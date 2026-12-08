"""«🏗 Проекты»: one card for every finished piece, whichever way it was made: from ready schemes by
buttons (piece_desk), by the engineer from a plan (maker_desk), or by the first way, whose projects now
continue with the engineer.

The card shows the piece and the documents it has: a button appears only when its file is there, so an
older piece without ЕСКД drawings has no «📐 Чертежи» rather than one that answers "no such file". What is
useful but not needed every time waits behind «⋯ Ещё»: shopping, prices, a similar piece, versions, the
name, «🔨 Собрано», the archive.

Versions are never rewritten. Making an earlier one current copies it as the newest, together with what
it was built from, so a later change goes on from it and nothing built since is lost.
"""

import contextlib
import csv
import io
import json
import logging
import time
import zipfile
from collections.abc import Awaitable, Callable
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

from lunagpt.assistant import model_files
from lunagpt.assistant.telegram import remove_menu, send_long
from lunagpt.cad import buying, kinds, naming, sizes, store
from lunagpt.cad.store import Project, Version
from lunagpt.config import settings
from lunagpt.models import AssistantMember

logger = logging.getLogger("lunagpt.assistant.card")

PREFIX = "pj"
LIST = "pj:l:a:0"
CAPTION_LIMIT = 1024
UNMET_CHARS = 240
# The files a version may have, by what they are for; the first name found wins. The names after the
# first are those of the first way of building, kept so its projects open with everything they had.
FILES: dict[str, tuple[str, ...]] = {
    "passport": ("_passport.pdf", "_albom.pdf"),
    "drawings": ("_drawings.pdf",),
    "cut": ("_cut.csv",),
    "spec": ("_spec.csv",),
    "drawing": ("_drawing.json",),
    "picture": ("_show.png", "_look_1.png", "_vid-1.png", "_albom.png", "_eskiz.png"),
    "model.glb": ("_model.glb", ".glb"),
    "model.usdz": ("_model.usdz", ".usdz"),
    "model.step": ("_model.step", ".step"),
}

PASSPORT = (
    "📄 Паспорт «{title}»: как выглядит, размеры, детали для распила, что купить и как собрать. "
    "Распечатай или покажи мастеру; перед распилом сверь размеры на месте."
)
ALBUM = (
    "📄 Альбом «{title}»: картинки, виды с размерами, детали для цеха, что купить и порядок сборки. "
    "Перед распилом сверь размеры на месте."
)
DRAWINGS = "📐 Чертежи «{title}» по ЕСКД: сборочный чертёж, спецификация и чертежи деталей. Это для мастера."
CUT_LIST = "📋 Таблица деталей для распила: открывается в Excel и Google Таблицах."
SHOP_FILES = (
    "📋 Для цеха: таблица деталей, контур каждой детали (DXF) и общая модель (STEP). Таблица открывается в "
    "Excel и Google Таблицах."
)
NO_FILE = "У этой версии «{title}» такого файла нет."
STALE = "Эта кнопка уже не действует. Вот проект сейчас."
SHOPPING_WHERE = "🛒 В какой список добавить покупки для «{title}»?"
NO_SHOPPING = "Для «{title}» нечего покупать готовым: всё делается из деталей по таблице распила."
SHOPPING_SUFFIX = " — для «{title}»"
PRICE_PROMPT = (
    "Оцени, во сколько обойдётся самому сделать эту вещь. Найди в интернете (не больше двух запросов) "
    "сегодняшние цены в месте, где живёт человек: материал, распил и кромка в цеху, крепёж и фурнитура. "
    "Ответь коротко и простыми словами: вилка «от и до» в местной валюте, из чего она сложилась, и что цены "
    "примерные и взяты из интернета. Если цен найти не удалось, честно скажи это и дай только количество, "
    "ничего не выдумывай. Обращайся на «ты», о себе говори в женском роде: «нашла», «посчитала». Ничего не "
    "спрашивай: ответить на это сообщение человек не сможет. Площадь и число листов уже посчитаны по таблице "
    "распила, бери их как есть; где сказано про обрезок, целый лист не считай.\n\n"
    "Изделие: {title}, {overall}.\nНужно:\n{items}\nГде живёт человек: {place}."
)
NO_PLACE = (
    "💰 Чтобы найти цены, мне нужен твой город: «🗓 Мой день» → «☀️ Утренняя сводка» → «🏙 Город для погоды». "
    "Потом нажми «💰 Цены» ещё раз.\n\nЧто купить для «{title}»:\n{items}"
)
NO_PRICE = "Не получилось узнать цены: поиск или модели сейчас недоступны. Что купить — в паспорте."
BUILT_NOTE = "🔨 Отлично, «{title}» собрано! Если захочешь похожую вещь, нажми «⋯ Ещё» → «🧬 Похожую»."
ARCHIVED = "📥 «{title}» в архиве. Вернуть можно здесь или в «🏗 Проекты» → «Архив»."
UNARCHIVED = "↩️ Вернула «{title}» из архива."
VERSIONS = "🗂 Версии «{title}»"
VERSION = "Версия {number} «{title}»"
RESTORED = "↩️ Версия {number} снова текущая: теперь это версия {new}. Всё, что было после, осталось в «🗂 Версии»."
STAGES = {"final": "готовая", "sketch": "эскиз"}
STATUS = {"done": "✅ готов", "built": "🔨 собрано"}
WAITING = "🖼 ждёт твоего «✅ Делаем»"

AddToListFn = Callable[[AssistantMember, str, list[str], bool], Awaitable[str]]
ChatFn = Callable[[str, str], Awaitable[str]]  # (system prompt, question) -> an answer that may search the web


def _button(text: str, *parts: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=":".join([PREFIX, *map(str, parts)]))


def _keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _rows(buttons: list[InlineKeyboardButton], width: int = 2) -> list[list[InlineKeyboardButton]]:
    return [buttons[i : i + width] for i in range(0, len(buttons), width)]


def fit(text: str, limit: int = CAPTION_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def sizes_line(plan: dict[str, Any]) -> str:
    """The sizes in the words a person uses: centimetres, width × depth × height."""
    return sizes.overall(*(float(plan[key]) for key in ("width_mm", "depth_mm", "height_mm")))


def report_lines(report: dict[str, Any]) -> list[str]:
    """What the checker said of the engineer's final build, in a few lines."""
    if not report:
        return []
    total, met = int(report.get("total") or 0), int(report.get("met") or 0)
    lines = []
    if total and met == total:
        lines.append(f"Проверено по плану: все {total} пунктов ✅")
    elif total:
        lines.append(f"⚠️ Подтверждено {met} из {total}. Не подтверждено:")
        lines += [f"• {miss['point']}" for miss in report.get("missed", [])[:4]]
    if report.get("unmet"):  # what the engineer itself says it could not do: told, never hidden
        said = str(report["unmet"])
        lines.append("Инженер: " + (said if len(said) <= UNMET_CHARS else said[:UNMET_CHARS].rstrip() + "…"))
    if report.get("fit_for"):
        lines.append(f"Годится: {report['fit_for']}")
    if report.get("not_fit_for"):
        lines.append(f"Нельзя: {report['not_fit_for']}")
    return lines


def way(project: Project) -> str:
    """Whose buttons change the piece: the ready schemes' ("pz") or the engineer's ("mk")."""
    return "pz" if project.piece is not None else "mk"


GENERIC_NOTES = {"эскиз", "готовый вариант", "новая версия", "по размерам"}  # said nothing of the version


def said(version: Version) -> str:
    """What tells a version from the others in the list: the person's words or its sizes, not its stage again."""
    note = version.note.split(" (", 1)[0].strip()
    return "" if note in GENERIC_NOTES else note


def shown(project: Project) -> Version | None:
    """The version the card stands for: the last finished one, or the last built while none is finished."""
    built = store.built_versions(project)
    final = [v for v in built if v.stage == "final"]
    return final[-1] if final else built[-1] if built else None


def path(root: Path, project: Project, version: int, role: str) -> Path | None:
    folder = store.version_path(root, project.id, version)
    for suffix in FILES[role]:
        found = folder / naming.version_file(project.id, version, suffix)
        if found.is_file():
            return found
    return None


def shopping(root: Path, project: Project, version: int) -> list[str]:
    """What to buy for a version: the board by material and what is bought ready, from what the build
    measured. An older piece has no such record; its board is counted from its cut list."""
    drawing_file = path(root, project, version, "drawing")
    if drawing_file is not None:
        try:
            drawing = json.loads(drawing_file.read_text(encoding="utf-8"))
            return [*buying.boards(drawing), *buying.bought(drawing)]
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            logger.warning("could not read what to buy for %s", project.id)
            return []
    spec = path(root, project, version, "spec")
    if spec is None:
        return []
    copies = max(project.brief.copies, 1)
    total: dict[str, float] = {}
    with contextlib.suppress(OSError, ValueError, KeyError, IndexError):
        rows = csv.reader(io.StringIO(spec.read_text(encoding="utf-8-sig")), delimiter=";")
        next(rows, None)
        for row in rows:
            total[row[2]] = total.get(row[2], 0.0) + float(row[3]) * float(row[4]) * int(row[7]) * copies / 1e6
    boards = [buying.area_line(material, area) for material, area in total.items() if area > 0]
    return [*boards, "Крепёж и фурнитура — по альбому, лист «Что купить»"] if boards else []


class Card:
    def __init__(
        self,
        bot: Bot,
        root: Path,
        add_to_list: AddToListFn | None = None,
        search_chat: ChatFn | None = None,
        place_of: Callable[[AssistantMember], str] | None = None,
    ) -> None:
        self._bot = bot
        self._root = root
        self._add_to_list = add_to_list
        self._search_chat = search_chat
        self._place_of = place_of

    # ------------------------------------------------------------------ what the card is

    def _has(self, project: Project, version: Version | None, role: str) -> bool:
        return version is not None and path(self._root, project, version.number, role) is not None

    def markup(self, project: Project, more: bool = False) -> InlineKeyboardMarkup:
        number = project.number
        version = shown(project)
        if more:
            extra = [_button("🛒 Покупки", "sh", number), _button("💰 Цены", "pr", number)]
            extra.append(InlineKeyboardButton(text="🧬 Похожую", callback_data=f"{way(project)}:sim:{number}"))
            if len(store.built_versions(project)) > 1:
                extra.append(_button("🗂 Версии", "vs", number))
            extra.append(_button("🏷 Название", "rn", number))
            if project.status != "built" and self._agreed(project):
                extra.append(_button("🔨 Собрано", "bt", number))
            if not project.archived:
                extra.append(_button("📥 В архив", "ar", number, 1))
            return _keyboard([*_rows(extra), [_button("← Назад", "mb", number)]])
        rows: list[list[InlineKeyboardButton]] = []
        if version is not None and not self._agreed(project):
            # Built but not yet agreed to: without this the piece could never reach «Готовые».
            rows.append([InlineKeyboardButton(text="✅ Делаем", callback_data=f"pz:ok:{number}:{version.number}")])
        papers = [_button("📄 Паспорт", "pdf", number)] if self._has(project, version, "passport") else []
        if self._has(project, version, "drawings"):
            papers.append(_button("📐 Чертежи", "dwg", number))
        files = []
        if self._has(project, version, "cut") or self._has(project, version, "spec"):
            files.append(_button("📋 Распил", "cut", number))
        if any(self._has(project, version, name) for name in model_files.NAMES):
            files.append(_button(model_files.BUTTON, "3d", number))
        change = InlineKeyboardButton(text="✏️ Изменить", callback_data=f"{way(project)}:ch:{number}")
        rows += [row for row in (papers, files) if row]
        rows.append([change, _button("⋯ Ещё", "mo", number)])
        if project.archived:
            rows.append([_button("↩️ Вернуть из архива", "ar", number, 0)])
        rows.append([InlineKeyboardButton(text="← Проекты", callback_data=LIST)])
        return _keyboard(rows)

    @staticmethod
    def _agreed(project: Project) -> bool:
        """A piece from ready schemes is finished once its picture is agreed to; the others at the final."""
        version = shown(project)
        if project.piece is None:
            return version is not None and version.stage == "final"
        return project.status in ("done", "built") and version is not None and version.approved

    def text(self, project: Project, note: str = "") -> str:
        version = shown(project)
        kind = kinds.kind_of(kinds.Draft.load(project.piece).kind) if project.piece else None
        head = [note, ""] if note else []
        head.append(f"{kind.icon if kind else '🏗'} {project.title}")
        plan = project.contract or {}
        if all(isinstance(plan.get(k), int | float) for k in ("width_mm", "depth_mm", "height_mm")):
            head.append(sizes_line(plan))
        if project.summary:
            head.append(sizes.restated(project.summary))
        state = "📥 в архиве" if project.archived else STATUS.get(project.status, "")
        if not self._agreed(project):
            state = WAITING
        when = time.strftime("%d.%m.%Y", time.gmtime(project.updated + settings.luna_utc_offset_hours * 3600))
        head.append(" · ".join(part for part in (state, f"версия {version.number}" if version else "") if part))
        head[-1] += f" · изменён {when}"
        tail = report_lines(project.report) if project.piece is None else []
        tail += [f"⚠️ {line}" for line in project.brief.warnings] if project.piece is not None else []
        while True:  # what does not fit under a picture goes from the end, never the head
            text = "\n".join([*head, *(["", *tail] if tail else [])])
            if len(text) <= CAPTION_LIMIT or not tail:
                return fit(text)
            tail = tail[:-1]

    async def show(self, chat_id: int, project: Project, note: str = "", message: Message | None = None) -> None:
        """The card as a new message under the piece's picture; a list it was opened from goes away."""
        if message is not None and message.text is not None:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.delete_message(chat_id, message.message_id)
        version = shown(project)
        picture = path(self._root, project, version.number, "picture") if version is not None else None
        text, markup = self.text(project, note), self.markup(project)
        if picture is not None:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.send_photo(chat_id, FSInputFile(picture), caption=text, reply_markup=markup)
                return
        await send_long(self._bot, chat_id, text, markup)

    async def redraw(self, message: Message | None, project: Project, note: str = "") -> bool:
        """The card in place of the picture it was pressed under; False when that message has no picture."""
        if message is None or message.caption is None:
            return False
        try:
            await message.edit_caption(caption=self.text(project, note), reply_markup=self.markup(project))
        except TelegramAPIError:
            return False
        return True

    # ------------------------------------------------------------------ the buttons

    CODES = frozenset(
        {"mo", "mb", "pdf", "vp", "dwg", "cut", "3d", "f3", "sh", "shl", "pr", "vs", "v", "vc", "bt", "ar"}
    )

    async def handle(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, code: str, args: list[str]
    ) -> None:
        chat_id = member.telegram_id
        message = callback.message if isinstance(callback.message, Message) else None
        arg = args[2] if len(args) > 2 else ""
        version = shown(project)
        if version is None:
            await send_long(
                self._bot, chat_id, STALE, _keyboard([[InlineKeyboardButton(text="← Проекты", callback_data=LIST)]])
            )
            return
        if code in ("mo", "mb"):
            if message is not None:
                with contextlib.suppress(TelegramAPIError):
                    await message.edit_reply_markup(reply_markup=self.markup(project, more=code == "mo"))
        elif code in ("pdf", "vp"):
            number = int(arg) if code == "vp" and arg.isdigit() else version.number
            await self._passport(chat_id, project, number)
        elif code == "dwg":
            await self._send_file(chat_id, project, version.number, "drawings", "_chertezhi.pdf", DRAWINGS)
        elif code == "cut":
            await self._cut(chat_id, project, version.number)
        elif code == "3d":
            rows = [[_button(f.button, "f3", project.number, f.code)] for f in model_files.FORMATS]
            await send_long(self._bot, chat_id, model_files.CHOOSE.format(title=project.title), _keyboard(rows))
        elif code == "f3":
            await remove_menu(callback)
            chosen = model_files.format_of(arg)
            if chosen is not None:
                await self._send_file(chat_id, project, version.number, chosen.name, chosen.suffix, chosen.hint)
        elif code == "sh":
            rows = [
                [_button("🏠 В семейные «Покупки»", "shl", project.number, "f")],
                [_button("👤 В мой личный список", "shl", project.number, "p")],
            ]
            await send_long(self._bot, chat_id, SHOPPING_WHERE.format(title=project.title), _keyboard(rows))
        elif code == "shl":
            await remove_menu(callback)
            await self._shopping(member, project, version.number, family=arg == "f")
        elif code == "pr":
            await self._price(member, project, version.number)
        elif code == "vs":
            if arg == "b" and message is not None:  # back from one version: its picture gives way to the list
                with contextlib.suppress(TelegramAPIError):
                    await self._bot.delete_message(chat_id, message.message_id)
            await send_long(self._bot, chat_id, *self._versions(project))
        elif code == "v":
            await self._version(chat_id, project, int(arg) if arg.isdigit() else -1, message)
        elif code == "vc":
            await self._restore(chat_id, project, int(arg) if arg.isdigit() else -1, message)
        elif code == "bt":
            await _drop_buttons(message)
            if self._agreed(project):
                project.status = "built"
                store.save(self._root, project)
            await self.show(chat_id, project, BUILT_NOTE.format(title=project.title))
        elif code == "ar":
            await _drop_buttons(message)
            project.archived = arg != "0"
            store.save(self._root, project)
            note = ARCHIVED if project.archived else UNARCHIVED
            await self.show(chat_id, project, note.format(title=project.title))

    # ------------------------------------------------------------------ files

    async def _send_file(
        self, chat_id: int, project: Project, version: int, role: str, suffix: str, caption: str
    ) -> None:
        found = path(self._root, project, version, role)
        if found is None:
            missing = model_files.MISSING if role in model_files.NAMES else NO_FILE
            await send_long(self._bot, chat_id, missing.format(title=project.title))
            return
        name = naming.version_file(project.id, version, suffix)
        document = BufferedInputFile(found.read_bytes(), filename=name)
        await self._bot.send_document(chat_id, document, caption=caption.format(title=project.title))

    async def _passport(self, chat_id: int, project: Project, version: int) -> None:
        found = path(self._root, project, version, "passport")
        caption = ALBUM if found is not None and found.name.endswith("_albom.pdf") else PASSPORT
        await self._send_file(chat_id, project, version, "passport", ".pdf", caption)

    async def _cut(self, chat_id: int, project: Project, version: int) -> None:
        """The cut list; an older piece's comes as it was made: the table, every part's outline, the model."""
        if path(self._root, project, version, "cut") is not None:
            await self._send_file(chat_id, project, version, "cut", "_raskroy.csv", CUT_LIST)
            return
        folder = store.version_path(self._root, project.id, version)
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            for part in sorted((folder / "dxf").glob("*.dxf")):
                archive.write(part, f"dxf/{part.name}")
            for role in ("spec", "model.step"):
                found = path(self._root, project, version, role)
                if found is not None:
                    archive.write(found, found.name)
        name = naming.version_file(project.id, version, "_dlya-tseha.zip")
        await self._bot.send_document(chat_id, BufferedInputFile(packed.getvalue(), filename=name), caption=SHOP_FILES)

    # ------------------------------------------------------------------ what comes after

    async def _shopping(self, member: AssistantMember, project: Project, version: int, family: bool) -> None:
        lines = shopping(self._root, project, version)
        if not lines or self._add_to_list is None:
            await send_long(self._bot, member.telegram_id, NO_SHOPPING.format(title=project.title))
            return
        items = [line + SHOPPING_SUFFIX.format(title=project.title) for line in lines]
        said = await self._add_to_list(member, "Покупки" if family else "Мои дела", items, not family)
        await send_long(self._bot, member.telegram_id, said)

    async def _price(self, member: AssistantMember, project: Project, version: int) -> None:
        lines = shopping(self._root, project, version)
        if not lines or self._search_chat is None:
            await send_long(self._bot, member.telegram_id, NO_PRICE)
            return
        plan = project.contract or {}
        overall = sizes.restated(project.summary)
        if all(isinstance(plan.get(k), int | float) for k in ("width_mm", "depth_mm", "height_mm")):
            overall = sizes_line(plan)
        place = self._place_of(member) if self._place_of is not None else ""
        items = "\n".join(f"- {x}" for x in lines)
        if not place:  # prices without a place are guesses, and the person cannot answer a question here
            await send_long(self._bot, member.telegram_id, NO_PLACE.format(title=project.title, items=items))
            return
        question = PRICE_PROMPT.format(
            title=project.title, overall=overall or "размеры в паспорте", items=items, place=place
        )
        async with ChatActionSender.typing(chat_id=member.telegram_id, bot=self._bot):
            try:
                answer = await self._search_chat("Ты помогаешь оценить стоимость самодельной мебели.", question)
            except Exception:
                logger.warning("could not estimate the price", exc_info=True)
                answer = ""
        await send_long(self._bot, member.telegram_id, f"💰 {answer}" if answer else NO_PRICE)

    # ------------------------------------------------------------------ versions

    def _versions(self, project: Project) -> tuple[str, InlineKeyboardMarkup]:
        current = shown(project)
        lines = [VERSIONS.format(title=project.title), ""]
        buttons = []
        for version in store.built_versions(project):
            mark = " · текущая" if current is not None and version.number == current.number else ""
            note = f": {said(version)}" if said(version) else ""
            lines.append(f"Версия {version.number} — {STAGES.get(version.stage, 'эскиз')}{note}{mark}")
            buttons.append(_button(f"Версия {version.number}", "v", project.number, version.number))
        rows = [*_rows(buttons, 3), [_button("← К проекту", "o", project.number)]]
        return "\n".join(lines), _keyboard(rows)

    def _restorable(self, project: Project, version: Version) -> bool:
        """An older piece's sketch cannot be finished today: its model script is of the first way."""
        current = shown(project)
        if current is not None and current.number == version.number:
            return False
        return version.stage == "final" or not store.legacy(self._root, project.id, version.number)

    async def _version(self, chat_id: int, project: Project, number: int, message: Message | None) -> None:
        version = project.version(number)
        if version is None or not version.ok:
            await self.show(chat_id, project, STALE)
            return
        rows = []
        if path(self._root, project, number, "passport") is not None:
            rows.append([_button("📄 Паспорт этой версии", "vp", project.number, number)])
        if self._restorable(project, version):
            rows.append([_button("↩️ Сделать текущей", "vc", project.number, number)])
        rows.append([_button("← Версии", "vs", project.number, "b")])
        note = f": {said(version)}" if said(version) else ""
        caption = VERSION.format(number=number, title=project.title) + f" — {STAGES.get(version.stage, 'эскиз')}{note}"
        if message is not None:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.delete_message(chat_id, message.message_id)
        picture = path(self._root, project, number, "picture")
        if picture is not None:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.send_photo(
                    chat_id, FSInputFile(picture), caption=fit(caption), reply_markup=_keyboard(rows)
                )
                return
        await send_long(self._bot, chat_id, caption, _keyboard(rows))

    async def _restore(self, chat_id: int, project: Project, number: int, message: Message | None) -> None:
        version = project.version(number)
        if version is None or not version.ok or project.job is not None or not self._restorable(project, version):
            await self.show(chat_id, project, STALE)
            return
        await _drop_buttons(message)
        made = store.restore(self._root, project, number)
        if made is None:
            await self.show(chat_id, project, STALE)
            return
        folder = store.version_path(self._root, project.id, made.number)
        with contextlib.suppress(OSError, ValueError):  # what it was built from comes back with it
            if project.piece is not None:
                project.piece = json.loads((folder / store.DRAFT_FILE).read_text(encoding="utf-8"))
            else:
                plan = json.loads((folder / store.PLAN_FILE).read_text(encoding="utf-8"))
                project.contract = plan
                if made.stage == "final":
                    project.made = dict(plan)
        if project.piece is not None:
            project.status = "done" if made.approved else "brief"
        else:
            project.status = "done" if made.stage == "final" else "sketch"
        project.question, project.failure = None, ""
        store.save(self._root, project)
        await self.show(chat_id, project, RESTORED.format(number=number, new=made.number))


async def _drop_buttons(message: Message | None) -> None:
    """A card whose button was pressed keeps its picture; its buttons go, a fresh card comes below."""
    if message is None:
        return
    with contextlib.suppress(TelegramAPIError):
        await message.edit_reply_markup(reply_markup=None)
