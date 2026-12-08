"""«🏗 Проекты» as a person lives it: the list, the search, and one card for every finished piece, whichever
way it was made, with the projects of the first way opening in it with everything they had. Telegram and
the models are fakes; the store and the files on disk are real."""

import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from telegram_fakes import fake_bot, last_sent, pressed

from lunagpt.assistant import project_card, project_desk
from lunagpt.assistant.project_desk import ProjectDesk
from lunagpt.cad import gate, jobs, naming, sizes, store
from lunagpt.cad.jobs import Requirements
from lunagpt.cad.store import Brief, Turn
from lunagpt.models import AssistantMember

OWNER, OTHER = 11, 22
OLD_SCRIPT = "panel('bok', 'Боковина', (18, 596, 864))"
SPEC = "﻿№;Деталь;Материал;Длина, мм;Ширина, мм;Кромка по длине;Кромка по ширине;Кол-во\n" \
       "1;Боковина;ЛДСП 18 мм;1000;500;1;0;2\n2;Столешница;ЛДСП 18 мм;1500;600;1;1;1\n"  # fmt: skip


def member(telegram_id: int = OWNER, role: str = "owner", name: str = "Мария") -> AssistantMember:
    return AssistantMember(telegram_id=telegram_id, name=name, role=role)


def titles(markup: Any) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


class Models:
    """The gateway, scripted: each call takes the next reply."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict[str, Any]]] = []

    async def __call__(
        self, model: str, messages: list[dict[str, Any]], tools: Any, meta: Any, max_tokens: int, timeout: float
    ) -> dict[str, Any]:
        self.calls.append(messages)
        name, args = self.replies.pop(0)
        return {
            "tool_calls": [{"id": "1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]
        }


def old_project(root: Path, stages: tuple[str, ...] = ("final",), owner: int = OWNER) -> store.Project:
    """A project of the first way as it lies on disk: an album, a cut list with outlines, the 3D files,
    the result of the old build and a model script today's engineer cannot run."""
    project = store.create(root, "Слесарный стол", owner)
    project.requirements = Requirements(width_mm=1500, height_mm=900, depth_mm=600)
    project.decor = "sonoma"
    project.brief = Brief(
        kind="стол", room="Гараж", material="LDSP18", description="Рабочий стол-тумба с открытыми полками.",
        warnings=["Столешница боится масла."],
    )  # fmt: skip
    project.summary = "Рабочий стол из ЛДСП 18 мм."
    project.chat = [Turn(role="user", text="хочу слесарный стол"), Turn(role="assistant", text="Предложение: стол")]
    for stage in stages:
        version = store.add_version(root, project, OLD_SCRIPT, "первая")
        folder = store.version_path(root, project.id, version.number)
        names = ["_eskiz.pdf", "_eskiz.png", ".step"]
        if stage == "final":
            names += ["_albom.pdf", "_albom.png", "_vid-1.png", ".glb", ".usdz"]
        for suffix in names:
            (folder / naming.version_file(project.id, version.number, suffix)).write_bytes(suffix.encode())
        (folder / naming.version_file(project.id, version.number, "_spec.csv")).write_text(SPEC, encoding="utf-8")
        (folder / "dxf").mkdir()
        (folder / "dxf" / f"P001_v{version.number:02d}_D01-bok_LDSP18_x2.dxf").write_text("dxf")
        (folder / store.LEGACY_RESULT).write_text("{}", encoding="utf-8")
        version.ok, version.stage = True, stage  # type: ignore[assignment]
    project.status = "done"
    store.save(root, project)
    return project


class World:
    def __init__(self, root: Path, models: Models) -> None:
        self.root = root
        self.models = models
        self.bot = fake_bot()
        self.bot.send_photo = AsyncMock()
        self.bot.send_document = AsyncMock()
        self.bot.send_chat_action = AsyncMock()
        self.bot.delete_message = AsyncMock()
        self.add_to_list = AsyncMock(return_value="Добавила в «Покупки».")
        self.search_chat = AsyncMock(return_value="От 900 тысяч до 1,3 млн сумов.")
        self.desk = ProjectDesk(
            self.bot, root, call=models, count=AsyncMock(), may_ask=AsyncMock(return_value=True),
            add_to_list=self.add_to_list, search_chat=self.search_chat, place_of=lambda who: "Ташкент",
        )  # fmt: skip
        jobs.prepare(root)

    def sent(self) -> tuple[str, InlineKeyboardMarkup]:
        text, markup = last_sent(self.bot)
        return text, markup

    def card(self) -> tuple[str, InlineKeyboardMarkup]:
        call = self.bot.send_photo.call_args
        return str(call.kwargs["caption"]), call.kwargs["reply_markup"]

    def document(self) -> tuple[str, bytes, str]:
        call = self.bot.send_document.call_args
        sent = call.args[1]
        data = sent.data if hasattr(sent, "data") else Path(sent.path).read_bytes()
        return str(sent.filename), data, str(call.kwargs.get("caption") or "")

    async def press(
        self, markup: Any, text: str, who: AssistantMember | None = None, shown: str | None = "экран"
    ) -> MagicMock:
        _, prefix, args = pressed(markup, text)
        callback = MagicMock(spec=CallbackQuery)
        callback.message = MagicMock(
            spec=Message, text=shown, caption=None if shown else "подпись", message_id=900, edit_text=AsyncMock(),
            edit_reply_markup=AsyncMock(), edit_caption=AsyncMock(), delete=AsyncMock(),
        )  # fmt: skip
        callback.message.chat = MagicMock(id=(who or member()).telegram_id)
        await self.desk.handle(callback, who or member(), prefix, args)
        return callback

    async def more(self, markup: Any) -> InlineKeyboardMarkup:
        callback = await self.press(markup, "⋯ Ещё", shown=None)
        found: InlineKeyboardMarkup = callback.message.edit_reply_markup.call_args.kwargs["reply_markup"]
        return found

    def project(self, number: int = 1) -> store.Project:
        return next(p for p in store.projects(self.root) if p.number == number)


@pytest.fixture
def world(tmp_path: Path) -> Callable[..., World]:
    return lambda *replies: World(tmp_path, Models(*replies))


async def opened(w: World, number: int = 1) -> tuple[str, InlineKeyboardMarkup]:
    _, markup = w.desk.library(member(), "d")
    title = next(t for t in titles(markup) if t == w.project(number).title)
    await w.press(markup, title)
    return w.card()


# ------------------------------------------------------------------------------------- the list


async def test_the_library_is_private_paged_shelved_and_searchable(world: Callable[..., World]) -> None:
    w = world()
    for index in range(8):
        store.create(w.root, f"Тумба {index}", OWNER)
    done = store.create(w.root, "Шкаф в прихожую", OWNER)
    done.status = "done"
    store.save(w.root, done)
    store.create(w.root, "Чужая тумба", OTHER)

    text, markup = w.desk.library(member())
    assert "В работе (8)" in text and text.count("•") == project_desk.PAGE_SIZE and "Чужая" not in text
    assert "→" in titles(markup) and "· В работе" in titles(markup) and "➕ Новая вещь" in titles(markup)
    callback = await w.press(markup, "→")
    assert callback.message.edit_text.call_args.args[0].count("•") == 2
    callback = await w.press(markup, "Готовые")
    assert "Готовые (1)" in callback.message.edit_text.call_args.args[0]
    callback = await w.press(markup, "Архив")
    assert project_desk.EMPTY_SHELF["archive"] in callback.message.edit_text.call_args.args[0]

    callback = await w.press(markup, "🔎 Найти")
    assert w.sent()[0] == project_desk.SEARCH_PROMPT
    assert await w.desk.on_input(member(), "шкаф")
    w.bot.delete_message.assert_called()  # the prompt goes once answered
    text, markup = w.sent()
    assert "Нашла по слову «шкаф»" in text and titles(markup) == ["Шкаф в прихожую — ✅ готов", "← Проекты"]
    assert await w.desk.show_found(member(), "кровать") == "Проектов по этому слову нет."

    # the other person's project cannot be opened even with its number
    callback = MagicMock(spec=CallbackQuery)
    callback.message = MagicMock(spec=Message, text="x", edit_text=AsyncMock())
    await w.desk.handle(callback, member(), "pj", ["o", "10"])
    assert callback.message.edit_text.call_args.args[0] == project_desk.NOT_YOURS
    assert "Чужая тумба" in w.desk.library(member(OTHER, "adult", "Тимур"))[0]


# ------------------------------------------------------------------------------------- the card


async def test_a_project_of_the_first_way_opens_in_the_card_with_everything_it_had(
    world: Callable[..., World],
) -> None:
    w = world()
    old_project(w.root)
    text, markup = await opened(w)
    project = w.project()
    assert project.contract is not None and project.contract["width_mm"] == 1500  # it goes on with the engineer
    assert project.made == project.contract and "Дуб сонома".lower() in project.contract["materials"]
    assert "🏗 Слесарный стол" in text and "150 × 60 × 90 см" in text and "✅ готов · версия 1" in text
    # no ЕСКД drawings were made then: no button that would answer "no such file"
    assert titles(markup) == ["📄 Паспорт", "📋 Распил", "📱 3D-модель", "✏️ Изменить", "⋯ Ещё", "← Проекты"]
    assert pressed(markup, "✏️ Изменить")[0] == "mk:ch:1"
    assert w.bot.send_photo.call_args.args[1].path.name.endswith("_vid-1.png")  # the picture, not a page

    await w.press(markup, "📄 Паспорт", shown=None)
    name, data, caption = w.document()
    assert name == "P001-slesarnyy-stol_v01.pdf" and data == b"_albom.pdf" and caption.startswith("📄 Альбом")
    await w.press(markup, "📋 Распил", shown=None)
    name, data, _ = w.document()
    assert name.endswith("_dlya-tseha.zip")
    packed = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert "dxf/P001_v01_D01-bok_LDSP18_x2.dxf" in packed and any(n.endswith("_spec.csv") for n in packed)
    await w.press(markup, "📱 3D-модель", shown=None)
    await w.press(w.sent()[1], "iPhone и iPad (.usdz)")
    name, data, caption = w.document()
    assert name == "P001-slesarnyy-stol_v01.usdz" and data == b".usdz" and "AR" in caption


async def test_what_is_useful_but_not_needed_every_time_waits_behind_more(world: Callable[..., World]) -> None:
    w = world()
    old_project(w.root)
    _, markup = await opened(w)
    more = await w.more(markup)
    assert titles(more) == [
        "🛒 Покупки", "💰 Цены", "🧬 Похожую", "🏷 Название", "🔨 Собрано", "📥 В архив", "← Назад",
    ]  # fmt: skip
    assert pressed(more, "🧬 Похожую")[0] == "mk:sim:1"
    back = await w.press(more, "← Назад", shown=None)
    assert titles(back.message.edit_reply_markup.call_args.kwargs["reply_markup"]) == titles(markup)

    await w.press(more, "🛒 Покупки", shown=None)
    text, where = w.sent()
    assert "В какой список" in text
    await w.press(where, "🏠 В семейные «Покупки»")
    _, list_name, items, personal = w.add_to_list.call_args.args
    # board counted from the old cut list: 2 × 1.0 × 0.5 + 1.5 × 0.6 m²
    assert list_name == "Покупки" and not personal
    board = "ЛДСП 18 мм — около 1,9 м² по таблице распила: 1 лист 2750 × 1830 мм с запасом на распил"
    assert items[0] == f"{board} — для «Слесарный стол»"
    assert "по альбому" in items[1]

    await w.press(more, "💰 Цены", shown=None)
    asked = w.search_chat.call_args.args[1]
    assert "ЛДСП 18 мм — около 1,9 м²" in asked and "Ташкент" in asked and "150 × 60 × 90 см" in asked
    assert w.sent()[0].startswith("💰 От 900 тысяч")
    prompt = w.search_chat.call_args.args[1]
    assert "Обращайся на «ты»" in prompt and "Ничего не спрашивай" in prompt
    w.desk.card._place_of = lambda who: ""  # no city known: no guessing, the way to give one
    asked_before = w.search_chat.await_count
    await w.press(more, "💰 Цены", shown=None)
    text = w.sent()[0]
    assert text.startswith("💰 Чтобы найти цены, мне нужен твой город") and "🏙 Город для погоды" in text
    assert board in text and w.search_chat.await_count == asked_before

    await w.press(more, "🔨 Собрано", shown=None)
    assert w.project().status == "built"
    text, markup = w.card()
    assert "собрано" in text and "🔨 Собрано" not in titles(await w.more(markup))

    await w.press(await w.more(markup), "📥 В архив", shown=None)
    text, markup = w.card()
    assert w.project().archived and "в архиве" in text and "↩️ Вернуть из архива" in titles(markup)
    assert "Архив (1)" in w.desk.library(member(), "x")[0]
    await w.press(markup, "↩️ Вернуть из архива", shown=None)
    assert not w.project().archived


async def test_a_new_name_is_typed_and_the_plan_keeps_it(world: Callable[..., World]) -> None:
    w = world()
    old_project(w.root)
    _, markup = await opened(w)
    await w.press(await w.more(markup), "🏷 Название", shown=None)
    assert "Напиши новое название «Слесарный стол»" in w.sent()[0]
    assert w.desk.in_session(OWNER)
    assert await w.desk.on_input(member(), "Верстак в гараж")
    project = w.project()
    assert project.title == "Верстак в гараж" and project.contract and project.contract["title"] == "Верстак в гараж"
    assert project.made and project.made["title"] == "Верстак в гараж"
    assert project_desk.RENAMED in w.card()[0] and not w.desk.in_session(OWNER)
    w.bot.delete_message.assert_called()  # the prompt went


async def test_versions_show_each_one_and_only_what_can_go_on_comes_back(world: Callable[..., World]) -> None:
    w = world()
    old_project(w.root, ("sketch", "final"))
    _, markup = await opened(w)
    more = await w.more(markup)
    await w.press(more, "🗂 Версии", shown=None)
    text, versions = w.sent()
    assert "Версия 1 — эскиз" in text and "Версия 2 — готовая: первая · текущая" in text
    await w.press(versions, "Версия 1")
    caption = w.bot.send_photo.call_args.kwargs["caption"]
    rows = titles(w.bot.send_photo.call_args.kwargs["reply_markup"])
    # a sketch of the first way cannot be finished today: no way to make it current
    assert caption.startswith("Версия 1 «Слесарный стол» — эскиз") and rows == ["← Версии"]


async def test_an_earlier_version_made_current_brings_its_plan_back(world: Callable[..., World]) -> None:
    w = world()
    project = store.create(w.root, "Стол", OWNER)
    for width in (1200, 1400):
        plan: dict[str, Any] = {
            "title": "Стол", "what": "стол", "width_mm": width, "depth_mm": 600, "height_mm": 750, "materials": "",
            "making": "", "purpose": "", "points": [], "not_included": [], "warnings": [],
        }  # fmt: skip
        version = store.add_version(w.root, project, f"show(stol_{width})", "готовый вариант")
        folder = store.version_path(w.root, project.id, version.number)
        (folder / store.PLAN_FILE).write_text(json.dumps(plan), encoding="utf-8")
        (folder / naming.version_file(project.id, version.number, "_show.png")).write_bytes(b"png")
        (folder / naming.version_file(project.id, version.number, "_passport.pdf")).write_bytes(b"pdf")
        version.ok, version.stage, version.approved = True, "final", True
        project.contract = project.made = plan
    project.status = "done"
    store.save(w.root, project)

    _, markup = await opened(w)
    await w.press(await w.more(markup), "🗂 Версии", shown=None)
    await w.press(w.sent()[1], "Версия 1")
    rows = w.bot.send_photo.call_args.kwargs["reply_markup"]
    assert titles(rows) == ["📄 Паспорт этой версии", "↩️ Сделать текущей", "← Версии"]
    await w.press(rows, "↩️ Сделать текущей", shown=None)
    project = w.project()
    assert [v.number for v in project.versions] == [1, 2, 3] and project.versions[-1].base == 1
    assert project.contract and project.contract["width_mm"] == 1200 and project.made == project.contract
    text, _ = w.card()
    assert "Версия 1 снова текущая: теперь это версия 3" in text and "120 × 60 × 75 см" in text
    assert store.script_of(w.root, project.id, 3) == "show(stol_1200)"


async def test_a_button_of_the_first_ways_messages_shows_the_project_as_it_is(world: Callable[..., World]) -> None:
    w = world()
    old_project(w.root)
    callback = MagicMock(spec=CallbackQuery)
    callback.message = MagicMock(spec=Message, text="x", edit_text=AsyncMock())
    await w.desk.handle(callback, member(), "pj", ["al", "1"])  # «✅ Делаем альбом» of an old message
    text, markup = w.card()
    assert text.startswith(project_desk.STALE) and "📄 Паспорт" in titles(markup)


async def test_after_a_restart_every_project_of_the_first_way_goes_on_with_the_engineer(
    world: Callable[..., World],
) -> None:
    w = world()
    old_project(w.root)
    talk = store.create(w.root, "Полка", OWNER)  # the first way's conversation, with no sizes agreed yet
    talk.chat = [Turn(role="user", text="хочу полку")]
    store.save(w.root, talk)
    await w.desk.resume()
    done, talking = w.project(1), w.project(2)
    assert done.contract and done.status == "done" and done.made
    assert talking.contract == {} and talking.status == "talk"


def test_what_to_buy_for_a_piece_of_the_new_ways_comes_from_its_measured_drawing(tmp_path: Path) -> None:
    project = store.create(tmp_path, "Тумба", OWNER)
    version = store.add_version(tmp_path, project, "show(x)")
    drawing = {
        "specification": [
            {"position": 1, "name": "Боковина", "material": "ЛДСП 16 мм, белый", "size_mm": [800, 400, 16],
             "quantity": 2},
            {"position": 2, "name": "Ручка", "material": "металл", "size_mm": [120, 10, 10], "quantity": 2,
             "bought": True},
        ],
        "items": [{"name": "Конфирмат 7×50", "quantity": 16, "note": "оценка"}],
    }  # fmt: skip
    folder = store.version_path(tmp_path, project.id, version.number)
    (folder / naming.version_file(project.id, 1, "_drawing.json")).write_text(json.dumps(drawing), encoding="utf-8")
    assert project_card.shopping(tmp_path, project, 1) == [
        "ЛДСП 16 мм, белый — около 0,6 м² по таблице распила: меньше четверти листа 2750 × 1830 мм, "
        "спроси в цеху обрезок или распил из их листа",
        "Ручка — 2 шт.",
        "Конфирмат 7×50 — 16 шт. (оценка)",
    ]
    assert project_card.shopping(tmp_path, project, 2) == []


async def test_without_the_cad_part_the_section_says_so_and_offers_nothing(tmp_path: Path) -> None:
    w = World(tmp_path, Models())
    w.desk._root = tmp_path / "absent"
    await w.desk.view(member())
    assert w.sent()[0] == project_desk.NOT_INSTALLED
    assert await w.desk.offer(member(), "шкаф", None) == "Раздел проектов не установлен."


def test_the_priority_switch_is_not_in_luna(tmp_path: Path) -> None:
    """The owner's switch lives in HomeSec; nothing in this section offers it."""
    w = World(tmp_path, Models())
    project = old_project(tmp_path)
    card = w.desk.card
    everything = " ".join(
        [*titles(card.markup(project)), *titles(card.markup(project, more=True)), w.desk.library(member())[0]]
    )
    assert "риоритет" not in everything and gate.mode(tmp_path) == "others"


# ----------------------------------------------------------------- in the bot: who has the section


DESK_ASK = ("ask", {"title": "Письменный стол", "question": "Какой ширины стол?", "options": ["100 см", "120 см"],
                    "recommended": 2})  # fmt: skip


async def test_a_wish_in_the_ordinary_chat_becomes_a_project_with_its_photo(world: Callable[..., World]) -> None:
    w = world()
    said = await w.desk.offer(member(), "хочу такой шкаф в прихожую", (b"photo-bytes", "image/png"))
    assert "под твоим ответом" in said
    w.bot.send_message.assert_not_called()  # no message of its own: the button goes under Luna's reply
    markup = w.desk.offer_markup(OWNER)
    assert titles(markup) == ["🏗 Начать проект"] and w.desk.offer_markup(OWNER) is None  # under one reply only
    w.models.replies = [("reading", {"is_furniture": False, "what": "письменный стол"}), DESK_ASK]
    w.bot.send_message = AsyncMock(return_value=MagicMock(message_id=500))
    await w.press(markup, "🏗 Начать проект")  # the photo is read; not furniture of boxes, so the engineer asks
    text, answers = w.sent()
    assert "Какой ширины" in text and "⭐ 120 см" in titles(answers)
    opening = w.models.calls[-1][1]["content"]
    assert opening[0]["image_url"]["url"].startswith("data:image/png") and "хочу такой шкаф" in opening[1]["text"]
    [project] = store.projects(w.root)
    assert project.title == "Письменный стол" and project.photos and project.contract == {}


def test_the_section_is_on_every_adults_menu_and_no_one_elses() -> None:
    from lunagpt.assistant import about, menu
    from lunagpt.assistant.bot import LunaBot

    assert project_desk.PROJECT_ROLES == ("owner", "adult")
    for role in ("owner", "adult"):
        assert project_desk.BTN_PROJECTS in [b for row in menu.menu_layout(role) for b in row], role
        assert "хочу такой шкаф" in menu.help_text(role) and "видишь только ты" in menu.help_text(role)
        assert "«🏗 Проекты» — я инженер-конструктор" in about.about_luna(role, None), role
        assert LunaBot._callback_allowed(role, project_desk.PREFIX), role
    for role in ("kid", "guest"):
        assert project_desk.BTN_PROJECTS not in [b for row in menu.menu_layout(role) for b in row]
        assert project_desk.BTN_PROJECTS not in menu.help_text(role)
        assert project_desk.BTN_PROJECTS not in about.about_luna(role, None)  # Luna does not promise it to them
        assert not LunaBot._callback_allowed(role, project_desk.PREFIX)  # nor does a forwarded button work
    assert "«⚡ Приоритет ПК»" in about.about_luna("owner", None)  # the PC's priority is set in the owner's bot
    assert "«⚡ Приоритет ПК»" not in about.about_luna("adult", None)


async def test_the_chat_model_may_offer_or_find_a_project_only_for_who_has_the_section(tmp_path: Path) -> None:
    from lunagpt.assistant.chat_context import ChatContext

    w = World(tmp_path, Models())
    w.bot.send_message = AsyncMock(return_value=MagicMock(message_id=500))
    store.create(tmp_path, "Тумба под телевизор", OWNER)
    reminders = MagicMock()
    context = ChatContext(
        MagicMock(), reminders=reminders, lists=MagicMock(names=AsyncMock(return_value=([], []))), school=MagicMock(),
        calendar=MagicMock(), stories=MagicMock(), phrases=MagicMock(), projects=w.desk,
        recent_photo=lambda user_id: (b"photo", "image/jpeg"),
    )  # fmt: skip
    names = {action.name: action for action in await context.actions(member())}
    assert {"offer_project", "find_project"} <= set(names)
    assert "«🏗 Проекты»" in names["offer_project"].prompt and "готовой мебели" in names["offer_project"].prompt

    assert "столы, кровати" in names["offer_project"].prompt  # not only furniture of boxes
    assert "Размеры по фото не угадываются" in names["offer_project"].prompt
    said = await names["offer_project"].run({"idea": "хочу такой шкаф"})
    assert said.startswith("Человеку показано:")
    w.models.replies = [("reading", {"is_furniture": False, "what": "шкаф-купе"}), DESK_ASK]
    await w.press(w.desk.offer_markup(OWNER), "🏗 Начать проект")
    assert "Какой ширины" in w.sent()[0]  # the photo read, then the engineer's first question

    said = await names["find_project"].run({"query": "тумба"})
    assert "показаны кнопками" in said and "Тумба под телевизор" in titles(w.sent()[1])[0]

    adult = {a.name for a in await context.actions(member(OTHER, "adult", "Тимур"))}
    assert {"offer_project", "find_project"} <= adult  # the second adult has the section since 2026-12-09
    for other in (member(33, "kid", "Аня"), member(34, "guest", "Гость")):
        assert not {"offer_project", "find_project"} & {a.name for a in await context.actions(other)}


def test_sizes_are_said_one_way_whichever_way_the_piece_was_made() -> None:
    """Both ways and the summaries kept before say width × depth × height, in centimetres when whole."""
    assert sizes.overall(1500, 600, 900) == "150 × 60 × 90 см (ширина × глубина × высота)"
    assert sizes.overall(800, 416, 2100) == "800 × 416 × 2100 мм (ширина × глубина × высота)"
    assert sizes.restated("800 × 2000 × 400 мм, 1 зона по ширине") == sizes.overall(800, 400, 2000)
    assert sizes.restated("2600 × 2590 × 420 мм, 3 зоны по ширине").endswith("высота), 3 зоны по ширине")
    kept = sizes.overall(801, 400, 2000)
    assert sizes.restated(kept) == kept and sizes.restated("Рабочий стол") == "Рабочий стол"
