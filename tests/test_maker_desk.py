"""The engineer's way in Luna's chat: words or a photo, the questions, the plan, the sketch, the final.
Telegram is a fake, the models are scripted by role and the CAD worker is a stand-in that leaves files."""

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from telegram_fakes import fake_bot, last_sent, pressed

from lunagpt.assistant import engineer, maker_desk, project_card, project_desk
from lunagpt.assistant.project_desk import ProjectDesk
from lunagpt.cad import jobs, store
from lunagpt.cad.jobs import RunResult, Shown
from lunagpt.models import AssistantMember

OWNER = 7
ASK = ("ask", {"title": "Письменный стол", "lead": "Вижу стол с двумя ящиками.", "question": "Какой ширины?",
               "options": ["100 см", "120 см", "140 см"], "recommended": 2})  # fmt: skip
PLAN = ("plan", {
    "title": "Письменный стол", "what": "Столешница, под ней два ящика, четыре ножки.",
    "width_mm": 1200, "depth_mm": 600, "height_mm": 750, "materials": "мебельный щит дуб 18 мм, брус 50 × 50",
    "making": "распил по списку, сборка дома", "purpose": "работать за компьютером",
    "points": ["Два ящика рядом под столешницей", "Под ящиками не меньше 600 мм для коленей"],
    "not_included": ["стул"], "warnings": ["Расчёта прочности нет"],
})  # fmt: skip
FINISH = {"summary": "Стол 120 × 60 с двумя ящиками.", "how_to_make": "1. Собрать подстолье\n2. Прикрутить ножки",
          "bom": [{"item": "Ножка", "quantity": 4}], "fit_for": "работы за компьютером",
          "not_fit_for": "сидеть на столе"}  # fmt: skip


def member() -> AssistantMember:
    return AssistantMember(telegram_id=OWNER, name="Мария", role="owner")


def titles(markup: Any) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"tool_calls": [{"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bot = fake_bot()
        self.bot.send_photo = AsyncMock()
        self.bot.send_document = AsyncMock()
        self.bot.send_chat_action = AsyncMock()
        self.bot.delete_message = AsyncMock()
        self.bot.send_message = AsyncMock(return_value=MagicMock(message_id=500))
        self.planner: list[Any] = []  # what the planner answers, in turn
        self.checker_says = "yes"
        self.no_passport = False  # the worker made the drawings but not the passport
        self.engineer_calls = 0
        self.checker_calls = 0
        self.planner_saw: list[Any] = []
        self.engineer_saw: list[Any] = []
        self.runs: list[str] = []
        self.progress_at_finish: list[str] = []
        self.count = AsyncMock()
        self.desk = ProjectDesk(
            self.bot, root, call=self._model, count=self.count, may_ask=AsyncMock(return_value=True)
        )
        self.desk.maker._run = self._run  # the stand-in worker
        jobs.prepare(root)
        jobs.beat(root)

    async def _model(self, model: str, messages: Any, tools: Any, meta: Any, tokens: int, timeout: float) -> Any:
        names = {tool["function"]["name"] for tool in tools}
        if "plan" in names:
            self.planner_saw.append(messages)
            reply = self.planner.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return call(*reply)
        if "verdict" in names:
            self.checker_calls += 1
            points = [{"number": n, "met": self.checker_says, "evidence": "замер"} for n in range(1, 4)]
            return call("verdict", {"points": points})
        self.engineer_calls += 1  # the engineer: a model first, then done
        self.engineer_saw.append(messages)
        ran = sum(m.get("role") == "tool" and "overall_mm" in str(m.get("content")) for m in messages)
        if not ran:
            return call("run_model", {"script": f"show(stol_{self.engineer_calls})"})
        self.progress_at_finish = [path.read_text() for path in self.root.glob(f"*/{store.PROGRESS_FILE}")]
        return call("finish", FINISH)

    async def _run(self, root: Path, script: str, **told: Any) -> tuple[RunResult, list[bytes]]:
        self.runs.append(script)
        folder = jobs.work_dir(root, f"run{len(self.runs)}")
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("show.png", "look_1.png", "passport.pdf", "drawings.pdf", "model.glb", "model.usdz", "model.step"):
            if name != "passport.pdf" or not self.no_passport:
                (folder / name).write_bytes(b"file")
        (folder / "cut.csv").write_text("деталь;размер", encoding="utf-8")
        part = Shown(name="Столешница", size_mm=[1200, 600, 18], at_mm=[0, 0, 732])
        result = RunResult(
            job=f"run{len(self.runs)}", ok=True, overall_mm={"x": 1200, "y": 600, "z": 750}, parts=[part],
            folder=str(folder.relative_to(root)),
        )  # fmt: skip
        return result, [b"look"]

    async def settle(self) -> None:
        for _ in range(400):
            if not [t for t in self.desk._tasks if not t.done()]:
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

    def photo(self) -> tuple[str, InlineKeyboardMarkup]:
        sent = self.bot.send_photo.call_args
        return str(sent.kwargs["caption"]), sent.kwargs["reply_markup"]

    def project(self) -> store.Project:
        [project] = store.projects(self.root)
        return project


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


async def to_plan(w: World) -> InlineKeyboardMarkup:
    """Words in, one question answered by a button, the plan shown."""
    w.planner = [ASK, PLAN]
    await w.desk.maker.start(member(), "письменный стол с двумя ящиками")
    text, answers = last_sent(w.bot)
    assert text.startswith("Вижу стол с двумя ящиками.") and "Какой ширины?" in text
    assert titles(answers)[:3] == ["100 см", "⭐ 120 см", "140 см"]
    assert w.project().status == "talk" and w.desk.in_session(OWNER)
    await w.press(answers, "⭐ 120 см")
    text, plan = last_sent(w.bot)
    assert text.startswith("📋 План: Письменный стол") and "120 × 60 × 75 см" in text and "Не входит: стул" in text
    assert w.planner_saw[-1][-1] == {"role": "user", "content": "120 см"}  # the answer went on as said
    assert isinstance(plan, InlineKeyboardMarkup)
    return plan


async def test_from_words_to_the_final_with_the_checker_report_and_files(world: World) -> None:
    w = world
    plan = await to_plan(w)
    assert w.project().status == "brief" and titles(plan) == ["✅ Делаем", "✏️ Поправить", "← Проекты", "🗑 Удалить"]
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    assert caption.startswith("📐 Эскиз «Письменный стол», версия 1") and "Получилось: 120 × 60 × 75 см" in caption
    assert w.checker_calls == 0 and len(w.runs) == 1  # a sketch is the model alone: no checker yet
    project = w.project()
    assert project.status == "sketch" and project.versions[0].stage == "sketch" and project.job is None
    await w.press(sketch, "✅ Делаем", caption=caption)
    caption, done = w.photo()
    assert caption.startswith("✅ «Письменный стол» готов") and "все 6 пунктов ✅" in caption
    assert "Нельзя: сидеть на столе" in caption
    assert titles(done) == [
        "📄 Паспорт",
        "📐 Чертежи",
        "📋 Распил",
        "📱 3D-модель",
        "✏️ Изменить",
        "⋯ Ещё",
        "← Проекты",
    ]
    assert pressed(done, "✏️ Изменить")[0] == "mk:ch:1" and "1200 × 600 × 750" not in caption
    assert "120 × 60 × 75 см" in caption and "✅ готов · версия 2" in caption
    assert w.checker_calls == 1 and len(w.runs) == 3  # the final's run, then once more with the passport words
    project = w.project()
    assert project.status == "done" and project.versions[-1].stage == "final" and project.versions[-1].approved
    assert project.report["met"] == 6 and project.assembly == ["1. Собрать подстолье", "2. Прикрутить ножки"]
    for button, name in (("📄 Паспорт", ".pdf"), ("📐 Чертежи", "_chertezhi.pdf"), ("📋 Распил", "_raskroy.csv")):
        await w.press(done, button, caption=caption)
        assert w.bot.send_document.call_args.args[1].filename.endswith(name)
    await w.press(done, "📱 3D-модель", caption=caption)
    choose = w.bot.send_message.call_args.kwargs["reply_markup"]
    for button, name in (
        ("iPhone и iPad (.usdz)", ".usdz"),
        ("Android и браузер (.glb)", ".glb"),
        ("Для инженера (.step)", ".step"),
    ):
        await w.press(choose, button)
        assert (
            w.bot.send_document.call_args.args[1].filename == f"{project.id}_v{project.versions[-1].number:02d}{name}"
        )


async def test_the_plan_goes_with_the_sizes_and_points_to_the_engineer() -> None:
    plan = maker_desk.plan_of(PLAN[1])
    contract = maker_desk.contract_of(plan, b"photo")
    assert contract.criteria[0].startswith("Габариты 1200 × 600 × 750 мм") and len(contract.criteria) == 3
    assert contract.photo == b"photo" and contract.not_included == ["стул"] and "мебельный щит" in contract.task
    for wrong in (0, -5, 99999, "широкий"):
        with pytest.raises(ValueError):
            maker_desk.plan_of({**PLAN[1], "width_mm": wrong})


async def test_advice_leaves_no_project_and_a_message_about_something_else_goes_back_to_the_chat(world: World) -> None:
    w = world
    w.planner = [("advise", {"title": "Диван", "text": "Обивку делает перетяжчик мебели."})]
    await w.desk.maker.start(member(), "перетянуть диван")
    assert last_sent(w.bot)[0] == "Обивку делает перетяжчик мебели." and store.projects(w.root) == []
    w.planner = [ASK, ("aside", {})]
    await w.desk.maker.start(member(), "кашпо для фикуса")
    assert w.desk.in_session(OWNER)
    assert not await w.desk.on_input(member(), "какая завтра погода?")  # the bot answers it as usual
    assert not w.desk.in_session(OWNER) and w.project().status == "talk"  # the project keeps its place


async def test_a_photo_goes_with_the_words_to_the_planner_and_is_kept_in_the_project(world: World) -> None:
    w = world
    w.planner = [ASK, PLAN]
    await w.desk.maker.start(member(), "хочу такой", b"jpeg", "image/jpeg", seen="письменный стол")
    first = w.planner_saw[0][1]["content"]
    assert first[0]["image_url"]["url"].startswith("data:image/jpeg") and "письменный стол" in first[1]["text"]
    assert len(w.project().photos) == 1
    await w.desk.on_input(member(), "130 см", None, "image/jpeg")  # an answer of one's own words
    again = w.planner_saw[-1]
    assert again[1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg")  # the photo is seen every time
    assert again[-1] == {"role": "user", "content": "130 см"}


async def test_a_change_goes_back_through_the_plan_and_the_sketch_starts_from_the_last_model(world: World) -> None:
    w = world
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    await w.press(sketch, "✏️ Поправить", caption=caption)
    assert last_sent(w.bot)[0] == maker_desk.CHANGE_PROMPT
    wider = ("plan", {**PLAN[1], "width_mm": 1400})
    w.planner = [wider]
    assert await w.desk.on_input(member(), "шире, 140 см")
    text, plan = last_sent(w.bot)
    assert "140 × 60 × 75 см" in text and w.project().status == "brief"
    assert "Уже показанный план" in w.planner_saw[-1][0]["content"]  # the planner changes what was agreed
    await w.press(plan, "✅ Делаем")
    began = json.dumps(w.engineer_saw[-1][1]["content"], ensure_ascii=False)
    assert "Вот скрипт прошлой версии" in began and "show(stol_" in began and "1400 × 600 × 750" in began
    assert w.project().versions[-1].number == 2
    caption, sketch = w.photo()
    assert "версия 2" in caption


async def test_a_double_tap_builds_once_and_a_stale_button_shows_where_the_project_is(world: World) -> None:
    w = world
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    w.desk.maker._taps.clear()
    await w.press(plan, "✅ Делаем")  # the plan's button again, after the sketch was made
    assert len(w.runs) == 1 and len(w.project().versions) == 1


async def test_a_planner_that_fails_says_so_and_the_question_waits(world: World) -> None:
    import httpx

    w = world
    w.planner = [ASK, httpx.ConnectError("down")]
    await w.desk.maker.start(member(), "скамейка во двор")
    assert await w.desk.on_input(member(), "150 см")
    assert last_sent(w.bot)[0] == maker_desk.MODELS_DOWN and w.desk.in_session(OWNER)


async def test_a_planner_that_fails_before_anything_is_kept_does_not_say_it_was_saved(world: World) -> None:
    import httpx

    w = world
    w.planner = [httpx.ConnectError("down")]
    await w.desk.maker.start(member(), "скамейка во двор")
    text, again = last_sent(w.bot)
    assert text == maker_desk.NOT_STARTED and titles(again) == ["➕ Новая вещь", "← Проекты"]
    assert store.projects(w.root) == [] and not w.desk.in_session(OWNER)


async def test_a_draft_can_be_deleted_after_one_question_and_what_was_built_cannot(world: World) -> None:
    w = world
    plan = await to_plan(w)
    asked = await w.press(plan, "🗑 Удалить")  # the button belongs to the projects list: routed there by prefix
    text, sure = asked.message.edit_text.call_args.args[0], asked.message.edit_text.call_args.kwargs["reply_markup"]
    assert text == "🗑 Удалить черновик «Письменный стол»? Ответы и фото в нём пропадут."
    assert titles(sure) == ["🗑 Да, удалить", "← Нет, оставить"] and w.project().title == "Письменный стол"
    kept = await w.press(sure, "← Нет, оставить")
    assert kept.message.edit_text.call_args.args[0].startswith("📋 План: Письменный стол")
    gone = await w.press(sure, "🗑 Да, удалить")
    assert gone.message.edit_text.call_args.args[0].startswith("🗑 Черновик «Письменный стол» удалён.")
    assert store.projects(w.root) == [] and not list(w.root.glob("P0*"))

    w.desk.maker._taps.clear()  # the next project gets the same number, so its buttons carry the same data
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    assert titles(sketch) == ["✅ Делаем", "✏️ Поправить", "← Проекты", "📥 В архив"]  # built: put away, never deleted
    w.desk.maker._taps.clear()
    refused = await w.press(sure, "🗑 Да, удалить")  # the old confirmation, pressed again on the new project
    assert refused.message.edit_text.call_args.args[0] == project_desk.STALE and w.project().versions
    put_away = await w.press(sketch, "📥 В архив", caption=caption)
    put_away.message.edit_reply_markup.assert_awaited()
    assert w.project().archived and "↩️ Вернуть" in titles(w.photo()[1])


async def test_a_change_to_a_finished_piece_that_is_not_liked_leaves_it_as_it_was(world: World) -> None:
    w = world
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    await w.press(sketch, "✅ Делаем", caption=caption)
    caption, done = w.photo()
    assert w.project().made == w.project().contract and "↩️ Оставить как было" not in titles(done)
    await w.press(done, "✏️ Изменить", caption=caption)
    w.planner = [("plan", {**PLAN[1], "width_mm": 1400})]
    assert await w.desk.on_input(member(), "шире, 140 см")
    text, changed = last_sent(w.bot)
    assert "140 × 60 × 75 см" in text and w.project().status == "brief"
    assert titles(changed) == ["✅ Делаем", "✏️ Поправить", "↩️ Оставить как было", "← Проекты", "📥 В архив"]
    await w.press(changed, "↩️ Оставить как было")
    project = w.project()
    assert project.status == "done" and project.contract is not None and project.contract == project.made
    assert project.contract["width_mm"] == 1200
    caption, done = w.photo()
    assert caption.startswith("↩️ Оставила «Письменный стол» как было.") and "📄 Паспорт" in titles(done)


async def test_work_cut_off_by_a_restart_is_told_with_a_way_to_start_again(world: World) -> None:
    w = world
    await to_plan(w)
    project = w.project()
    project.job = store.Job(id="engineer", stage="sketch", version=0)
    store.save(w.root, project)
    assert await w.desk.resume() == 1  # its person is told
    text, again = last_sent(w.bot)
    assert text == maker_desk.INTERRUPTED.format(title="Письменный стол") and "🔁 Ещё раз" in titles(again)
    assert w.project().job is None and w.project().failure
    await w.press(again, "🔁 Ещё раз")
    assert w.photo()[0].startswith("📐 Эскиз") and w.project().failure == ""


def cut_off(w: World, stage: str, version: int, progress: str | None, attempt: int = 1) -> None:
    """What a restart leaves on disk: the build under way, its message in the chat, its last model."""
    project = w.project()
    project.job = store.Job(id="engineer", stage=stage, version=version, attempt=attempt, message=321)  # type: ignore[arg-type]
    store.save(w.root, project)
    if progress is not None:
        store.keep_progress(w.root, project.id, progress)


async def test_a_sketch_cut_off_by_a_restart_goes_on_by_itself_from_the_last_model_it_ran(world: World) -> None:
    w = world
    await to_plan(w)
    cut_off(w, "sketch", 0, "show(stol_before_the_restart)")
    assert await w.desk.resume(AsyncMock(return_value=member())) == 1
    await w.settle()
    w.bot.delete_message.assert_any_await(OWNER, 321)  # the old "building" message goes from the chat
    status = [c.args[1] for c in w.bot.send_message.call_args_list if c.args[1].startswith(maker_desk.RESUMED)]
    assert status and maker_desk.SKETCHING.format(title="Письменный стол") in status[0]
    began = json.dumps(w.engineer_saw[0][1]["content"], ensure_ascii=False)
    assert "show(stol_before_the_restart)" in began and "Вот скрипт прошлой версии" in began
    caption, _ = w.photo()
    project = w.project()
    assert caption.startswith("📐 Эскиз «Письменный стол», версия 1") and project.job is None and not project.failure
    assert w.progress_at_finish == ["show(stol_1)"]  # each model that ran was kept while the work went on
    assert store.progress_of(w.root, project.id) is None  # and is gone once the sketch is a version


async def test_a_final_cut_off_by_a_restart_goes_on_from_its_last_model(world: World) -> None:
    w = world
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    cut_off(w, "final", 1, "show(stol_final_half_done)")
    assert await w.desk.resume(AsyncMock(return_value=member())) == 1
    await w.settle()
    began = json.dumps(w.engineer_saw[-2][1]["content"], ensure_ascii=False)
    assert "show(stol_final_half_done)" in began and "Человек одобрил эскиз" in began
    caption, done = w.photo()
    assert caption.startswith("✅ «Письменный стол» готов") and "📄 Паспорт" in titles(done)
    assert w.project().status == "done" and w.project().job is None


async def test_a_build_cut_off_twice_or_without_its_person_is_given_back(world: World) -> None:
    w = world
    await to_plan(w)
    cut_off(w, "sketch", 0, "show(stol_x)", attempt=2)  # it already went on once after a restart
    assert await w.desk.resume(AsyncMock(return_value=member())) == 1
    text, again = last_sent(w.bot)
    assert text == maker_desk.INTERRUPTED.format(title="Письменный стол") and "🔁 Ещё раз" in titles(again)
    assert w.engineer_calls == 0 and w.project().job is None and store.progress_of(w.root, w.project().id) is None
    cut_off(w, "sketch", 0, None)
    assert await w.desk.resume(AsyncMock(side_effect=OSError("database is not up"))) == 1
    assert last_sent(w.bot)[0] == maker_desk.INTERRUPTED.format(title="Письменный стол") and w.engineer_calls == 0
    await w.press(again, "🔁 Ещё раз")  # pressed, it starts from what was agreed, not from a model cut off
    assert w.photo()[0].startswith("📐 Эскиз") and "Вот скрипт" not in json.dumps(w.engineer_saw[0], ensure_ascii=False)


async def test_a_checker_that_does_not_confirm_everything_is_said_plainly(world: World) -> None:
    w = world
    w.checker_says = "no"
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    await w.press(sketch, "✅ Делаем", caption=caption)
    caption, _ = w.photo()
    assert caption.startswith("⚠️ «Письменный стол»: документы готовы, но проверка подтвердила не всё")
    assert "⚠️ Подтверждено 3 из 6" in caption and "• Габариты 1200" in caption  # the kernel's two stand
    assert w.checker_calls == engineer.MAX_REVIEWS + 1  # every refusal went back to the engineer first


async def test_a_final_whose_passport_failed_says_so_and_keeps_the_cut_list(world: World) -> None:
    """The owner's workbench, 2026-12-07: «готов», all points checked, and no passport nor cut list on the card."""
    w = world
    w.no_passport = True
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    await w.press(sketch, "✅ Делаем", caption=caption)
    caption, done = w.photo()
    assert caption.startswith("✅ «Письменный стол» готов") and maker_desk.NO_PASSPORT in caption
    assert "📄 Паспорт" not in titles(done) and "📋 Распил" in titles(done) and "📐 Чертежи" in titles(done)
    assert "120 × 60 × 75 см" in w.project().versions[-1].note  # the versions list tells them apart by size


async def test_the_library_opens_an_engineer_project_where_it_stands(world: World) -> None:
    w = world
    await to_plan(w)
    library = w.desk.library(member())[1]
    callback = await w.press(library, "Письменный стол")
    assert callback.message.edit_text.call_args.args[0].startswith("📋 План: Письменный стол")


def test_the_planner_is_told_to_build_what_is_asked_whole() -> None:
    prompt = maker_desk.PLANNER_PROMPT
    for rule in ("целиком: обе стороны проходной кухни", "Не урезай задачу", "не предлагай «начать с части»",
                 "Размеров на фото нет", "Один вопрос за раз", "Текстуру, фактуру и блеск"):  # fmt: skip
        assert rule in prompt, rule


def test_what_the_engineer_could_not_do_is_said_under_the_final() -> None:
    lines = project_card.report_lines({"met": 5, "total": 5, "unmet": "Ручек на верхних шкафах нет. " * 20})
    said = next(line for line in lines if line.startswith("Инженер: "))
    assert said.endswith("…") and len(said) <= len("Инженер: ") + maker_desk.UNMET_CHARS + 1


async def test_a_project_of_the_first_way_is_changed_by_the_engineer_from_its_plan(world: World) -> None:
    w = world
    old = store.create(w.root, "Слесарный стол", OWNER)
    old.requirements = jobs.Requirements(width_mm=1500, height_mm=900, depth_mm=600)
    old.brief = store.Brief(kind="стол", material="LDSP18", description="Рабочий стол с открытыми полками.")
    old.decor, old.status = "sonoma", "done"
    version = store.add_version(w.root, old, "panel('bok', 'Боковина', (18, 596, 864))")
    folder = store.version_path(w.root, old.id, 1)
    for suffix in ("_albom.pdf", "_vid-1.png", ".glb"):
        (folder / f"{old.id}_v01{suffix}").write_bytes(b"file")
    (folder / store.LEGACY_RESULT).write_text("{}", encoding="utf-8")
    version.ok, version.stage = True, "final"
    store.save(w.root, old)

    await w.press(w.desk.library(member(), "d")[1], "Слесарный стол")
    caption, card = w.photo()
    assert "150 × 60 × 90 см" in caption and "📄 Паспорт" in titles(card)
    await w.press(card, "✏️ Изменить", caption=caption)
    w.planner = [("plan", {**PLAN[1], "title": "Слесарный стол", "width_mm": 1800, "depth_mm": 600})]
    assert await w.desk.on_input(member(), "шире, 180 см")
    shown = w.planner_saw[-1][0]["content"]
    assert "Уже показанный план" in shown and "Рабочий стол с открытыми полками." in shown and "1500" in shown
    text, plan = last_sent(w.bot)
    assert "180 × 60 × 75 см" in text and "↩️ Оставить как было" in titles(plan)
    await w.press(plan, "✅ Делаем")
    # the old script is of the first way, which today's engineer cannot run: it builds anew from the plan
    assert "panel(" not in json.dumps(w.engineer_saw[0], ensure_ascii=False)
    caption, sketch = w.photo()
    assert caption.startswith("📐 Эскиз «Слесарный стол», версия 2")


async def test_a_similar_piece_starts_from_the_plan_and_the_model_of_the_finished_one(world: World) -> None:
    w = world
    plan = await to_plan(w)
    await w.press(plan, "✅ Делаем")
    caption, sketch = w.photo()
    await w.press(sketch, "✅ Делаем", caption=caption)
    caption, done = w.photo()
    more = await w.press(done, "⋯ Ещё", caption=caption)
    await w.press(more.message.edit_reply_markup.call_args.kwargs["reply_markup"], "🧬 Похожую", caption=caption)
    source, copy = sorted(store.projects(w.root), key=lambda p: p.number)
    assert copy.title == "Письменный стол — вариант" and copy.status == "brief" and copy.based_on is not None
    assert (
        copy.contract
        and copy.contract["width_mm"] == 1200
        and copy.chat[: len(source.chat)] == source.chat
        and not source.based_on
    )
    text, buttons = last_sent(w.bot)
    assert text.startswith("🧬 «Письменный стол — вариант» — новый проект") and "✅ Делаем" in titles(buttons)
    final_script = store.script_of(w.root, source.id, source.versions[-1].number)
    w.engineer_saw.clear()
    await w.press(buttons, "✅ Делаем")
    assert final_script and final_script in json.dumps(w.engineer_saw[0], ensure_ascii=False)


def test_steps_written_in_a_row_are_taken_apart_and_plain_lines_are_left_alone() -> None:
    row = "1. Распилить ЛДСП 16 мм (планки 568×100). 2. Нарезать ХДФ. 3. Собрать корпуса, низ на 1400 мм."
    assert maker_desk.steps_of(row) == [
        "1. Распилить ЛДСП 16 мм (планки 568×100).", "2. Нарезать ХДФ.", "3. Собрать корпуса, низ на 1400 мм.",
    ]  # fmt: skip
    assert maker_desk.steps_of("Сначала так: 1) пилим 2) клеим") == ["Сначала так:", "1) пилим", "2) клеим"]
    lines = "1. Пилим.\n\n2. Клеим 2 бруска по 1. 5 м.\nДай высохнуть."
    assert maker_desk.steps_of(lines) == ["1. Пилим.", "2. Клеим 2 бруска по 1. 5 м.", "Дай высохнуть."]
    assert maker_desk.steps_of("") == []


def test_the_planner_is_told_that_only_its_points_get_built_and_checked() -> None:
    """A galley's plan promised «ящики и дверцы вперемешку» in a warning; the engineer built twenty identical
    door cabinets and the checker, who reads only the points, passed them (2026-12-08)."""
    rules = (
        "Чего нет в points, того в модели не будет",
        "модуль под мойку и под плиту",
        "Не обещай в warnings",
        "Части плана не занимают одно место",
        "антресоль над высоким шкафом начинается выше его верха",
    )
    for rule in rules:
        assert rule in maker_desk.PLANNER_PROMPT
