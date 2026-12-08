"""A piece from sizes in Luna's chat: what to make, three sizes, a few taps, the picture, the passport.
Telegram is a fake and the CAD worker is a stand-in that answers with files; no model is asked."""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from telegram_fakes import fake_bot, last_sent, pressed

from lunagpt.assistant import piece_desk
from lunagpt.assistant.project_desk import ProjectDesk
from lunagpt.cad import jobs, kinds, passport, store
from lunagpt.cad.carcass import Carcass
from lunagpt.cad.jobs import Paper, RunJob, RunResult
from lunagpt.models import AssistantMember

OWNER = 7
DRAWING = {
    "sheets": [],
    "details": [],
    "items": [],
    "specification": [
        {"position": 1, "name": "Боковина", "material": "ЛДСП 16 мм, дуб светлый", "size_mm": [2100.0, 396.0, 16.0],
         "quantity": 2, "bought": False},
        {"position": 2, "name": "Ручка", "material": "металл", "size_mm": [160.0, 26.0, 12.0], "quantity": 2,
         "bought": True},
    ],
}  # fmt: skip


def member(telegram_id: int = OWNER) -> AssistantMember:
    return AssistantMember(telegram_id=telegram_id, name="Мария", role="owner")


def titles(markup: Any) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bot = fake_bot()
        self.bot.send_photo = AsyncMock()
        self.bot.send_document = AsyncMock()
        self.bot.send_chat_action = AsyncMock()
        self.bot.delete_message = AsyncMock()
        self.bot.send_message = AsyncMock(return_value=MagicMock(message_id=500))
        self.reading: Any = None  # what the scripted model answers about a photo, or an error to raise
        # What the engineer's planner answers: a tool name and its arguments.
        self.planned: tuple[str, dict[str, Any]] = ("advise", {"title": "Совет", "text": "Совет инженера"})
        self.planner_saw: list[Any] = []
        self.count = AsyncMock()
        self.desk = ProjectDesk(
            self.bot, root, call=self._model, count=self.count, may_ask=AsyncMock(return_value=True)
        )
        self.built: list[RunJob] = []
        self.fail = False
        jobs.prepare(root)
        jobs.beat(root)

    async def _model(self, model: str, messages: Any, tools: Any, meta: Any, tokens: int, timeout: float) -> Any:
        if tools[0]["function"]["name"] != "reading":
            self.planner_saw.append(messages)
            name, args = self.planned
            return {"tool_calls": [{"id": "p", "function": {"name": name, "arguments": json.dumps(args)}}]}
        self.asked: Any = (model, messages, tools, meta)
        if isinstance(self.reading, Exception):
            raise self.reading
        return {"tool_calls": [{"id": "r", "function": {"name": "reading", "arguments": json.dumps(self.reading)}}]}

    async def settle(self) -> None:
        """The stand-in worker answers every run with the files a real one leaves."""
        for _ in range(400):
            job = jobs.claim(self.root)
            if job is not None:
                assert isinstance(job, RunJob)
                self.built.append(job)
                folder = jobs.work_dir(self.root, job.id)
                folder.mkdir(parents=True, exist_ok=True)
                for name, data in (
                    ("passport.pdf", b"%PDF-1.4"),
                    ("show.png", b"\x89PNG"),
                    ("show_open.png", b"\x89PNG"),
                    ("model.usdz", b"PK"),
                    ("drawings.pdf", b"%PDF-1.4"),
                    ("model.glb", b"glTF"),
                ):
                    (folder / name).write_bytes(data)
                (folder / "drawing.json").write_text(json.dumps(DRAWING), encoding="utf-8")
                (folder / "cut.csv").write_text(passport.cut_csv(DRAWING), encoding="utf-8")
                paper = Paper(passport=str((folder / "passport.pdf").relative_to(self.root)))
                result = RunResult(job=job.id, ok=not self.fail, folder=str(folder.relative_to(self.root)), paper=paper)
                jobs.finish(self.root, result)
            pending = [t for t in self.desk._tasks if not t.done()]
            if job is None and not pending:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the desk did not come to rest")

    async def press(self, markup: Any, text: str, caption: str | None = None) -> MagicMock:
        _, prefix, args = pressed(markup, text)
        callback = MagicMock(spec=CallbackQuery)
        callback.message = MagicMock(
            spec=Message, text=None if caption is not None else "экран", caption=caption, message_id=900,
            edit_text=AsyncMock(), edit_reply_markup=AsyncMock(), edit_caption=AsyncMock(), delete=AsyncMock(),
        )  # fmt: skip
        await self.desk.handle(callback, member(), prefix, args)
        await self.settle()
        return callback

    def screen(self, callback: MagicMock) -> tuple[str, InlineKeyboardMarkup]:
        """What a redrawn screen shows now."""
        call = callback.message.edit_text.call_args
        return str(call.args[0]), call.kwargs["reply_markup"]

    def photo(self) -> tuple[str, InlineKeyboardMarkup]:
        call = self.bot.send_photo.call_args
        return str(call.kwargs["caption"]), call.kwargs["reply_markup"]

    def project(self, number: int = 1) -> store.Project:
        return next(p for p in store.projects(self.root) if p.number == number)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


async def walk(w: World, kind: str, *answers: str) -> MagicMock:
    """From the projects list: «➕ Новая вещь», the kind, then one button per answer."""
    callback = await w.press(w.desk.library(member())[1], "➕ Новая вещь")
    text, markup = w.screen(callback)
    assert text == piece_desk.CHOOSE
    callback = await w.press(markup, kind)
    for answer in answers:
        callback = await w.press(w.screen(callback)[1], answer)
    return callback


async def test_a_wardrobe_from_sizes_to_its_passport(world: World) -> None:
    w = world
    callback = await walk(w, "🚪 Шкаф с дверями", "800")
    text, markup = w.screen(callback)
    assert text.startswith("🚪 Шкаф с дверями · 2 из 9") and "📏 Высота, мм?" in text
    callback = await w.press(markup, "✍️ Другая")  # a size of one's own is typed
    callback.message.delete.assert_awaited()  # the question gives way to the prompt
    prompt, _ = last_sent(w.bot)
    assert prompt == piece_desk.TYPE_SIZE and w.desk.in_session(OWNER)
    assert await w.desk.on_input(member(), "два метра")
    assert "😿 Нужно число в миллиметрах, например 900." in last_sent(w.bot)[0]  # asked again, with why
    assert await w.desk.on_input(member(), "210 см")
    w.bot.delete_message.assert_awaited()  # the answered prompt goes away
    text, markup = last_sent(w.bot)
    assert "📏 Глубина, мм?" in text and not w.desk.in_session(OWNER)
    callback = await w.press(markup, "400")
    for answer in ("1", "4", "2", "📚 Книги", "Дуб светлый", "Олива"):
        callback = await w.press(w.screen(callback)[1], answer)
    # Described: the piece is built and shown with what goes against a norm, and the question.
    (job,) = w.built
    spec = Carcass(**w.project().piece["settings"])  # type: ignore[index]
    assert (spec.width, spec.height, spec.depth, spec.partitions, spec.shelves, spec.doors) == (800, 2100, 400, 0, 4, 2)
    assert spec.material == "ЛДСП 16 мм, дуб светлый" and spec.door_material == "ЛДСП 16 мм, олива"
    assert job.title == "Шкаф с дверями" and job.author == "Мария" and job.code == "P001"
    caption, markup = w.photo()
    assert caption.startswith("🚪 Шкаф с дверями\n800 × 416 × 2100 мм (ширина × глубина × высота)")
    assert "⚠️ Полка 768 мм под «книги» прогнётся" in caption and "⚠️ Вещь высокая" in caption
    assert caption.endswith("Собираем так?") and titles(markup) == ["✅ Делаем", "✏️ Изменить", "← Проекты"]
    project = w.project()
    assert project.status == "brief" and project.summary == "800 × 416 × 2100 мм (ширина × глубина × высота)"
    assert (store.version_path(w.root, project.id, 1) / "P001-shkaf-s-dveryami_v01_passport.pdf").is_file()

    done = await w.press(markup, "✅ Делаем", caption=caption)
    card = done.message.edit_caption.call_args.kwargs  # the picture becomes the piece's card
    assert card["caption"].startswith(piece_desk.AGREED) and "✅ готов · версия 1" in card["caption"]
    assert titles(card["reply_markup"]) == [
        "📄 Паспорт", "📐 Чертежи", "📋 Распил", "📱 3D-модель", "✏️ Изменить", "⋯ Ещё", "← Проекты",
    ]  # fmt: skip
    document = w.bot.send_document.call_args
    assert document.kwargs["caption"].startswith("📄 Паспорт «Шкаф с дверями»")
    assert document.args[1].filename == "P001-shkaf-s-dveryami_v01.pdf"
    assert w.project().status == "done" and w.project().versions[0].approved
    after_passport = card["reply_markup"]

    # The 3D model, in the form a phone opens; the question about the form goes once it is answered.
    await w.press(after_passport, "📱 3D-модель")
    text, choose = last_sent(w.bot)
    assert text == "📱 В каком виде прислать 3D-модель «Шкаф с дверями»?"
    assert titles(choose) == ["iPhone и iPad (.usdz)", "Android и браузер (.glb)", "Для инженера (.step)"]
    picked = await w.press(choose, "iPhone и iPad (.usdz)")
    picked.message.delete.assert_awaited()
    sent = w.bot.send_document.call_args
    assert sent.args[1].filename == "P001-shkaf-s-dveryami_v01.usdz" and "AR" in sent.kwargs["caption"]
    await w.press(choose, "Для инженера (.step)")  # this version has no .step: said plainly, not a dead button
    assert last_sent(w.bot)[0].startswith("У этой версии «Шкаф с дверями» нет такого 3D-файла")

    await w.press(after_passport, "📐 Чертежи")  # the strict set for a craftsman, made with every version
    drawings = w.bot.send_document.call_args
    assert drawings.args[1].filename == "P001-shkaf-s-dveryami_v01_chertezhi.pdf"
    assert drawings.kwargs["caption"].startswith("📐 Чертежи «Шкаф с дверями» по ЕСКД")

    await w.press(after_passport, "📋 Распил")
    table = w.bot.send_document.call_args.args[1]
    text = table.data.decode("utf-8")
    assert table.filename == "P001-shkaf-s-dveryami_v01_raskroy.csv"
    assert text.startswith("﻿Буква;Деталь;Длина, мм") and "А;Боковина;2100;396;16;ЛДСП 16 мм, дуб светлый;2" in text
    assert "Ручка" not in text  # bought, not sawn

    # The list shows it finished, with its size; it opens as its picture and what can be done with it.
    lines, library = w.desk.library(member(), "d")
    assert "• Шкаф с дверями — ✅ готов · 800 × 416 × 2100 мм" in lines
    await w.press(library, "Шкаф с дверями")
    caption, markup = w.photo()
    assert titles(markup) == [
        "📄 Паспорт", "📐 Чертежи", "📋 Распил", "📱 3D-модель", "✏️ Изменить", "⋯ Ещё", "← Проекты",
    ]  # fmt: skip
    assert pressed(markup, "✏️ Изменить")[0] == "pz:ch:1"


async def test_a_draft_can_be_deleted_and_a_piece_left_at_its_picture_can_still_be_agreed_to(world: World) -> None:
    w = world
    callback = await walk(w, "📚 Стеллаж", "800")
    text, markup = w.screen(callback)
    assert titles(markup)[-2:] == ["⏸ Отложить", "🗑 Удалить"]  # nothing built: started by mistake, it can go
    asked = await w.press(markup, "🗑 Удалить")
    sure = w.screen(asked)[1]
    assert w.screen(asked)[0].startswith("🗑 Удалить черновик «Стеллаж»?")
    gone = await w.press(sure, "🗑 Да, удалить")
    assert w.screen(gone)[0].startswith("🗑 Черновик «Стеллаж» удалён.") and store.projects(w.root) == []

    callback = await walk(w, "📚 Стеллаж", "800", "1800", "300", "1", "4", "🧺 Вещи", "Белый")
    caption, _ = w.photo()
    project = w.project()
    assert project.status == "brief" and len(project.versions) == 1
    # The person left at the picture and came back from the list: the piece can still be agreed to.
    opened = await w.press(w.desk.library(member())[1], "Стеллаж")
    caption, card = w.photo()
    assert titles(card)[0] == "✅ Делаем" and "🗑 Удалить" not in titles(card)
    await w.press(card, "✅ Делаем", caption=caption)
    assert w.project().status == "done" and w.project().versions[0].approved
    await w.press(w.desk.library(member(), "d")[1], "Стеллаж")
    assert "✅ Делаем" not in titles(w.photo()[1])  # agreed to: nothing left to agree to
    assert opened is not None


async def test_changing_one_thing_asks_only_about_it_and_builds_a_new_version(world: World) -> None:
    w = world
    await walk(w, "📚 Стеллаж", "800", "1800", "300", "2", "4", "📚 Книги", "Белый")
    caption, markup = w.photo()
    callback = await w.press(markup, "✏️ Изменить", caption=caption)
    text, change = last_sent(w.bot)
    assert text == "✏️ Что поменять в «Стеллаж»?" and titles(change) == [
        "📏 Размеры",
        "🗂 Внутри",
        "🎨 Цвета",
        "← Проекты",
    ]
    callback = await w.press(change, "🎨 Цвета")
    text, markup = w.screen(callback)
    assert "🎨 Цвет корпуса?" in text and "1 из 1" in text  # a shelf unit has no fronts to colour
    await w.press(markup, "Орех")
    project = w.project()
    assert [v.number for v in store.built_versions(project)] == [1, 2] and len(w.built) == 2
    assert project.piece["settings"]["material"] == "ЛДСП 16 мм, орех"  # type: ignore[index]
    assert kinds.current(kinds.Draft.load(project.piece)) is None  # type: ignore[arg-type]


async def test_a_similar_piece_starts_from_the_answers_given(world: World) -> None:
    w = world
    await walk(w, "🗄 Комод", "900", "850", "450", "2", "3", "Белый", "Серо-голубой")
    caption, markup = w.photo()
    done = await w.press(markup, "✅ Делаем", caption=caption)
    card = done.message.edit_caption.call_args.kwargs["reply_markup"]
    more = await w.press(card, "⋯ Ещё", caption=caption)
    await w.press(more.message.edit_reply_markup.call_args.kwargs["reply_markup"], "🧬 Похожую")
    text, markup = last_sent(w.bot)
    assert text == "🧬 «Комод — вариант» — новый проект на основе «Комод». Что поменяем?"
    await w.press(markup, "Ничего — собрать")
    copy = w.project(2)
    assert copy.based_on is not None and copy.based_on.title == "Комод" and len(store.built_versions(copy)) == 1
    assert w.built[-1].title == "Комод — вариант"


async def test_answers_are_kept_when_the_worker_is_away_or_the_sizes_cannot_be_built(world: World) -> None:
    w = world
    (w.root / jobs.QUEUE / jobs.HEARTBEAT).unlink()
    await walk(w, "📺 Тумба", "1200", "500", "400", "1", "1", "2", "Белый", "Как корпус")
    text, markup = last_sent(w.bot)
    assert text == piece_desk.AWAY and titles(markup) == ["🔁 Собрать", "← Проекты"] and w.built == []
    jobs.beat(w.root)
    await w.press(markup, "🔁 Собрать")
    assert len(w.built) == 1 and w.photo()[0].startswith("📺 Тумба")

    callback = await walk(w, "🗄 Комод", "600")
    await w.press(w.screen(callback)[1], "✍️ Другая")
    assert await w.desk.on_input(member(), "400")  # too low for five drawers
    callback = await w.press(last_sent(w.bot)[1], "400")
    for answer in ("1", "5", "Белый", "Как корпус"):
        callback = await w.press(w.screen(callback)[1], answer)
    text, markup = last_sent(w.bot)
    assert "😿 Ящики выходят слишком низкими" in text and "🗂 Внутри" in titles(markup)


async def test_a_piece_cut_off_by_a_restart_is_built_again_by_itself(world: World) -> None:
    w = world
    await walk(w, "📺 Тумба", "1200", "500", "400", "1", "1", "2", "Белый", "Как корпус")
    assert len(w.built) == 1 and w.project().job is None  # the mark of a build under way goes once it is done
    project = w.project()
    project.job = store.Job(id="piece", stage="sketch", version=0, message=321)
    store.save(w.root, project)
    assert await w.desk.resume(AsyncMock(return_value=member())) == 1
    await w.settle()
    w.bot.delete_message.assert_any_await(OWNER, 321)
    assert len(w.built) == 2 and w.project().job is None and len(w.project().versions) == 2
    project = w.project()
    project.job = store.Job(id="piece", stage="sketch", version=0, attempt=2)  # cut off once more
    store.save(w.root, project)
    assert await w.desk.resume(AsyncMock(return_value=member())) == 1
    text, again = last_sent(w.bot)
    assert text == piece_desk.INTERRUPTED.format(title=project.title) and "🔁 Собрать" in titles(again)
    assert len(w.built) == 2 and w.project().job is None


async def test_a_build_that_fails_says_so_with_a_way_on(world: World) -> None:
    w = world
    w.fail = True
    await walk(w, "🍳 Кухонная тумба", "600", "860", "560", "3", "Белый", "Олива")
    text, markup = last_sent(w.bot)
    assert text.startswith("😿 Собрать не получилось: чертёж не построился") and "🔁 Собрать" in titles(markup)
    spec = Carcass(**w.project().piece["settings"])  # type: ignore[index]
    assert spec.height == 822 and spec.worktop == 38  # the height asked was to the worktop's top


async def test_someone_elses_piece_cannot_be_touched(world: World) -> None:
    w = world
    other = store.create(w.root, "Чужой комод", 99)
    other.piece = kinds.start("chest").dump()
    store.save(w.root, other)
    callback = MagicMock(spec=CallbackQuery)
    callback.message = MagicMock(spec=Message, text="x", edit_text=AsyncMock())
    await w.desk.handle(callback, member(), piece_desk.PREFIX, ["ok", str(other.number)])
    assert callback.message.edit_text.call_args.args[0] == piece_desk.NOT_YOURS


# ----------------------------------------------------------------- the questions themselves


def test_every_kind_answered_with_its_first_buttons_makes_a_sound_piece() -> None:
    for code, kind in kinds.KINDS.items():
        draft = kinds.start(code)
        while (step := kinds.current(draft)) is not None:
            options = kinds.question(draft).options
            kinds.answer(
                draft, options[min(1, len(options) - 2)][1] if step in ("width", "height", "depth") else options[0][1]
            )
        spec = kinds.piece(draft)
        assert spec.title == kind.title, code


def test_sizes_are_read_the_way_people_write_them() -> None:
    assert [kinds.number(text, "width") for text in ("900", "90 см", "0,9 м", " 1200мм ")] == [900, 900, 900, 1200]
    with pytest.raises(ValueError, match="Нужно от 200 до 3000 мм"):
        kinds.number("5000", "width")
    with pytest.raises(ValueError, match="Нужно число"):
        kinds.number("широкий", "width")


def test_the_buttons_prefix_belongs_to_no_other_feature() -> None:
    from lunagpt.assistant import bot, people

    assert piece_desk.PREFIX not in people.PEOPLE_PREFIXES  # "pc" is the people section's: a press went astray
    assert bot.LunaBot._callback_allowed("owner", piece_desk.PREFIX) and not bot.LunaBot._callback_allowed(
        "kid", piece_desk.PREFIX
    )


READING = {
    "is_furniture": True, "what": "прихожая со скамьёй", "bench_seat": True, "fronts": "frame", "handles": "knob",
    "columns": [
        {"width_share": 0.4, "tiers": [{"part": "open_niche", "height_share": 0.2},
                                       {"part": "open_niche", "height_share": 0.5, "hooks": 3, "back": "slats"},
                                       {"part": "wall_cabinet", "height_share": 0.3, "doors": 2}]},
        {"width_share": 0.6, "tiers": [{"part": "base_cabinet", "height_share": 0.2, "doors": 2},
                                       {"part": "open_niche", "height_share": 0.5},
                                       {"part": "wall_cabinet", "height_share": 0.3, "doors": 2}]},
    ],
    "colors": {"body": "#a8a08c", "fronts": "#a8a08c", "seat": "#b98a55", "handles": "#c9a56a"},
    "color_names": {"body": "серо-бежевый", "fronts": "серо-бежевый", "seat": "дуб"},
    "not_furniture": ["зеркало"],
}  # fmt: skip


async def send_photo(w: World) -> tuple[str, InlineKeyboardMarkup]:
    """«➕ Новая вещь» → «📷 По фото», then a photo by reply: what Luna says she saw."""
    callback = await w.press(w.desk.library(member())[1], "➕ Новая вещь")
    await w.press(w.screen(callback)[1], "📷 Фото или описание")
    assert last_sent(w.bot)[0] == piece_desk.SEND_PHOTO and w.desk.in_session(OWNER)
    assert await w.desk.on_input(member(), "", b"jpeg-bytes", "image/jpeg")
    return last_sent(w.bot)


async def test_a_hall_from_a_photo_is_read_once_said_back_and_built_to_the_place(world: World) -> None:
    w = world
    w.reading = READING
    callback = await w.press(w.desk.library(member())[1], "➕ Новая вещь")
    await w.press(w.screen(callback)[1], "📷 Фото или описание")
    assert await w.desk.on_input(member(), " ")  # neither words nor a photo: asked again
    assert last_sent(w.bot)[0] == f"{piece_desk.NEED_PHOTO}\n{piece_desk.SEND_PHOTO}"
    assert await w.desk.on_input(member(), "", b"jpeg-bytes", "image/jpeg")
    model, messages, _, meta = w.asked
    assert model == "luna-smart" and "feature:piece-photo" in meta["tags"]
    assert messages[0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    text, markup = last_sent(w.bot)
    assert text.startswith(
        "📷 Я поняла так:\nВо всю стену, до потолка\n1. Снизу вверх: открыто → открытая ниша (рейки, крючков 3)"
    )
    assert "Не строю: зеркало" in text and text.endswith(piece_desk.TO_SIZES["wall"])
    assert titles(markup) == [
        "✅ Верно, к размерам", "✏️ Поправить", "🔁 Посмотреть ещё раз", "🛠 Не то — сделать иначе", "🏗 Кнопками",
        "← Проекты",
    ]  # fmt: skip
    assert store.projects(w.root) == []  # nothing is kept until the person agrees

    callback = await w.press(markup, "✅ Верно, к размерам")
    project = w.project()
    assert project.title == "Прихожая со скамьёй" and project.photos == ["refs/01.jpg"]
    text, sizes = w.screen(callback)
    assert text.startswith("📷 Прихожая со скамьёй · 1 из 4") and "📏 Ширина, мм?" in text
    for answer in ("2400", "2600", "450"):
        callback = await w.press(w.screen(callback)[1] if answer != "2400" else sizes, answer)
    text, held = w.screen(callback)  # a photo does not show what lies on the shelves: it is asked
    assert "📦 Что будет на полках?" in text and titles(held)[:4] == ["📚 Книги", "🍽 Посуда", "🧺 Вещи", "👕 Бельё"]
    callback = await w.press(held, "🧺 Вещи")
    (job,) = w.built
    assert "Part.makeCylinder" in job.script and "'Сиденье'" in job.script
    assert job.facts[0].startswith("240 × 45 × 259 см")
    caption, markup = w.photo()
    assert caption.startswith("📷 Прихожая со скамьёй\n240 × 45 × 259 см (ширина × глубина × высота), 2 зоны по ширине")
    assert "⚠️ Верхние шкафы вешают на монтажную шину" in caption and titles(markup)[0] == "✅ Делаем"

    # The look of a piece from a photo may be changed like any other's.
    await w.press(markup, "✏️ Изменить", caption=caption)
    card_text, card = last_sent(w.bot)
    assert card_text == "✏️ Что поменять в «Прихожая со скамьёй»?"
    assert titles(card) == ["📏 Размеры", "🗂 Внутри", "🎨 Цвета", "🚪 Ручки и фасады", "← Проекты"]
    callback = await w.press(card, "🚪 Ручки и фасады")
    callback = await w.press(w.screen(callback)[1], "Скобы")
    await w.press(w.screen(callback)[1], "Гладкие")
    assert len(w.built) == 2 and "'Верхний шкаф 1 ручка 1'" in w.built[-1].script
    assert w.built[-1].facts[-1] != "Фасады с рамкой"


async def test_a_reading_is_corrected_with_buttons_before_anything_is_built(world: World) -> None:
    w = world
    w.reading = READING
    text, markup = await send_photo(w)
    callback = await w.press(markup, "✏️ Поправить")
    text, edit = w.screen(callback)
    assert text.startswith(piece_desk.EDIT) and titles(edit)[:3] == ["✓ Стена до потолка", "Кухня", "Отдельная вещь"]
    callback = await w.press(edit, "Зона 2")
    text, zone = w.screen(callback)
    assert text == "Зона 2, снизу вверх. Что поправить?" and titles(zone)[0] == "1. тумба, дверей 2"
    callback = await w.press(zone, "1. тумба, дверей 2")
    callback = await w.press(w.screen(callback)[1], "🗄 Ящики")
    text, counts = w.screen(callback)
    assert text == "🗄 Сколько ящиков?"
    callback = await w.press(counts, "3")
    assert titles(w.screen(callback)[1])[0] == "1. ящики, ящиков 3"
    callback = await w.press(w.screen(callback)[1], "← Назад")
    callback = await w.press(w.screen(callback)[1], "✅ Готово")
    text, markup = w.screen(callback)
    assert "2. Снизу вверх: ящики (ящиков 3)" in text and w.asked  # said back as corrected, not read again
    await w.press(markup, "✅ Верно, к размерам")
    assert w.project().piece["reading"]["columns"][1]["tiers"][0]["part"] == "drawers"  # type: ignore[index]


async def test_a_piece_from_a_photo_is_measured_itself_not_to_the_ceiling(world: World) -> None:
    w = world
    w.reading = {
        **READING, "what": "комод", "layout": "piece", "piece": "chest", "bench_seat": False,
        "columns": [{"width_share": 1, "tiers": [{"part": "drawers", "height_share": 1, "drawers": 6}]}],
    }  # fmt: skip
    text, markup = await send_photo(w)
    assert "Отдельная вещь" in text and text.endswith(piece_desk.TO_SIZES["piece"])
    callback = await w.press(markup, "✅ Верно, к размерам")
    callback = await w.press(w.screen(callback)[1], "800")
    text, heights = w.screen(callback)
    assert "Высота самой вещи" in text and titles(heights)[:3] == ["750", "850", "1000"]  # a chest's heights
    callback = await w.press(heights, "1000")
    await w.press(w.screen(callback)[1], "450")
    assert w.built[-1].facts[0] == "80 × 45 × 100 см (ширина × глубина × высота)" and "Ящиков 6" in w.built[-1].facts


async def test_a_second_tap_does_not_do_the_work_twice(world: World) -> None:
    w = world
    callback = await w.press(w.desk.library(member())[1], "➕ Новая вещь")
    menu = w.screen(callback)[1]
    await w.press(menu, "🗄 Комод")
    await w.press(menu, "🗄 Комод")  # a double tap: one project
    assert len(store.projects(w.root)) == 1
    w.desk.pieces._taps.clear()
    callback = await walk(w, "🗄 Комод")
    widths = w.screen(callback)[1]
    callback = await w.press(widths, "800")
    w.desk.pieces._taps.clear()  # a late tap on the answered question...
    late = await w.press(widths, "900")
    text, _ = w.screen(late)
    assert "📏 Высота, мм?" in text  # ...shows the question now and answers nothing
    project = max(store.projects(w.root), key=lambda p: p.number)
    assert project.piece["settings"]["width"] == 800 and project.piece["step"] == 1  # type: ignore[index]


async def test_a_button_pressed_elsewhere_stops_waiting_for_a_typed_answer(world: World) -> None:
    w = world
    callback = await walk(w, "🗄 Комод")
    await w.press(w.screen(callback)[1], "✍️ Другая")
    assert w.desk.in_session(OWNER)
    await w.press(w.desk.library(member())[1], "➕ Новая вещь")
    assert not w.desk.in_session(OWNER)  # a size typed now is an ordinary message again
    await w.settle()
    assert w.bot.delete_message.await_count >= 1  # and its prompt left the chat


async def test_a_malformed_reading_goes_to_the_engineer_with_the_photo(world: World) -> None:
    w = world
    w.reading = {**READING, "columns": "две зоны", "colors": "бежевый"}
    text, markup = await send_photo(w)
    assert text == "Совет инженера" and store.projects(w.root) == []  # advice leaves no project behind
    assert w.planner_saw[-1][1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg")
    w.reading = {**READING, "columns": [{"width_share": [1], "tiers": [{"part": "drawers", "height_share": "x"}]}]}
    text, _ = await send_photo(w)
    assert text.startswith(piece_desk.UNDERSTOOD)  # odd numbers are taken as even shares, not a crash


async def test_a_photo_that_cannot_be_read_says_so_and_one_of_no_boxes_goes_to_the_engineer(world: World) -> None:
    import httpx

    w = world
    w.reading = httpx.ConnectError("down")
    await w.desk.pieces._ask_photo(OWNER)
    assert await w.desk.on_input(member(), "", b"jpeg", "image/jpeg")
    text, markup = last_sent(w.bot)
    assert text == piece_desk.READ_FAILED and titles(markup) == ["📷 Другое фото", "🏗 Собрать кнопками", "← Проекты"]
    assert w.planner_saw == []
    w.reading = {**READING, "is_furniture": False, "what": "письменный стол"}
    await w.desk.pieces._ask_photo(OWNER)
    assert await w.desk.on_input(member(), "хочу такой", b"jpeg", "image/jpeg")
    opening = w.planner_saw[-1][1]["content"][1]["text"]
    assert "хочу такой" in opening and "письменный стол" in opening  # the words and what was seen go along
    assert store.projects(w.root) == []  # nothing is kept from a photo that was not agreed on
    # A clothes rack on a steel frame looked like open shelves to the reader and got boxes of boards with
    # no frame and no rail (2026-12-09). Not of boards only: the engineer takes it.
    w.reading = {**READING, "boards_only": False, "what": "стеллаж-гардероб на металлическом каркасе"}
    await w.desk.pieces._ask_photo(OWNER)
    assert await w.desk.on_input(member(), "хочу такой", b"jpeg", "image/jpeg")
    assert "стеллаж-гардероб на металлическом каркасе" in w.planner_saw[-1][1]["content"][1]["text"]


def test_books_on_a_bookcase_from_a_photo_get_a_partition_that_lighter_things_do_not_need() -> None:
    from lunagpt.cad import carcass, photo, wall

    reading = {
        "is_furniture": True, "what": "шкаф-стеллаж", "layout": "piece", "piece": "cab",
        "columns": [{"width_share": 1, "tiers": [
            {"part": "base_cabinet", "height_share": 0.4, "doors": 2},
            {"part": "open_shelves", "height_share": 0.6, "shelves": 2},
        ]}],
        "fronts": "flat", "handles": "bar", "colors": {"body": "#3a3d42"}, "color_names": {"body": "графит"},
    }  # fmt: skip

    def shelf_spans(holds: str) -> list[float]:
        draft = kinds.start("photo-cab")
        draft.reading = reading
        assert kinds.steps(draft) == ("width", "height", "depth", "holds")
        for value in ("800", "2000", "400", holds):
            kinds.answer(draft, value)
        built = piece_desk.look(photo.wall_of(reading, 800, 2000, 400), draft.settings)
        return [carcass.section_width(spec) for spec, _ in wall.layout(built) if spec is not None and spec.shelves]

    # 768 mm of 16 mm chipboard sags under books (the norm allows about 560): the shelves are halved.
    assert shelf_spans("books") == [376.0] and shelf_spans("things") == [768.0]
    books = kinds.start("photo-cab")
    books.reading = reading
    for value in ("800", "2000", "400", "books"):
        kinds.answer(books, value)
    notes = piece_desk.PieceDesk._made(books)[2]
    assert "В «Стеллаж 1» поставила перегородку, которой нет на фото: полка 768 мм под «книги» прогнулась бы" in (
        " ".join(notes)
    )
    assert len(notes) == len(set(notes))  # a module's advice once, though several of its parts repeat it
    shelves = kinds.start("photo-rack")
    shelves.reading = {**reading, "columns": [{"width_share": 1, "tiers": [
        {"part": "open_shelves", "height_share": 0.3, "shelves": 1},
        {"part": "open_shelves", "height_share": 0.3, "shelves": 1},
        {"part": "open_shelves", "height_share": 0.4, "shelves": 1},
    ]}]}  # fmt: skip
    for value in ("600", "1200", "250", "books"):
        kinds.answer(shelves, value)
    notes = piece_desk.PieceDesk._made(shelves)[2]
    assert notes and len(notes) == len(set(notes))  # three tiers alike said the same twice (2026-12-09)
    plain = kinds.start("photo-chest")
    plain.reading = {**reading, "columns": [{"tiers": [{"part": "drawers", "drawers": 4}]}]}
    assert kinds.steps(plain) == ("width", "height", "depth")  # nothing lies on drawers: not asked
