"""«🏗 Проекты» as a person lives it: from a photo and a wish to the album, with every way things go
wrong on the way. The models and the CAD worker are scripted; the store, the queue and the flow are real."""

import asyncio
import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from telegram_fakes import fake_bot, last_sent, pressed

from lunagpt.assistant import project_desk, project_llm
from lunagpt.assistant.project_desk import ProjectDesk
from lunagpt.cad import flow, gate, jobs, naming, store
from lunagpt.cad.jobs import BuildJob, BuildResult, Check, Contact, Part
from lunagpt.models import AssistantMember

OWNER, OTHER = 11, 22
ASK = ("ask", {"title": "Шкаф в прихожую", "lead": "Вижу открытый шкаф с полками.", "question": "Какая ширина места?",
               "options": ["60 см", "80 см", "100 см"], "recommended": 2, "why": "По ней считаю детали."})  # fmt: skip
PROPOSE = ("propose", {"title": "Шкаф в прихожую", "kind": "шкаф", "room": "прихожая", "width_mm": 800,
                       "height_mm": 2000, "depth_mm": 400, "material": "LDSP16", "decor": "oak",
                       "description": "Открытый шкаф с четырьмя полками.",
                       "simplifications": ["без дверей: так проще собрать"],
                       "warnings": ["прикрепи к стене"]})  # fmt: skip
SCRIPT = "panel('bok', 'Боковина', (16, 396, 2000))"
BUILD = ("build", {"script": SCRIPT, "width_mm": 800, "height_mm": 2000, "depth_mm": 400,
                   "summary": "Открытый шкаф из светлого дуба.",
                   "assembly": ["Соберите корпус.", "Прибейте заднюю стенку."]})  # fmt: skip


def member(telegram_id: int = OWNER, role: str = "owner", name: str = "Мария") -> AssistantMember:
    return AssistantMember(telegram_id=telegram_id, name=name, role=role)


class Models:
    """The gateway, scripted: each call takes the next reply; an exception in the script is raised."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def __call__(
        self, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], meta: dict[str, Any],
        max_tokens: int, timeout: float,
    ) -> dict[str, Any]:  # fmt: skip
        self.calls.append((model, messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        name, args = reply
        return {
            "tool_calls": [{"id": "1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]
        }

    def said_to_model(self, index: int = -1) -> str:
        return "\\n".join(str(m["content"]) for m in self.calls[index][1])


def built(job: BuildJob, root: Path, ok: bool = True, **more: Any) -> BuildResult:
    """What the worker would answer, with the files a person is later sent."""
    folder = store.version_path(root, job.project, job.version)
    files = {}
    if ok:
        (folder / "dxf").mkdir(exist_ok=True)
        (folder / "dxf" / "P001_v01_D01-bok_LDSP16_x1.dxf").write_text("dxf")
        names = {"step": ".step", "spec": "_spec.csv", "sketch": "_eskiz.png", "sketch_pdf": "_eskiz.pdf"}
        if job.quality == "final":
            names |= {"album": "_albom.png", "album_pdf": "_albom.pdf", "glb": ".glb", "usdz": ".usdz",
                      "view_1": "_vid-1.png"}  # fmt: skip
        for role, suffix in names.items():
            files[role] = naming.version_file(job.project, job.version, suffix)
            (folder / files[role]).write_bytes(b"file")
    result = BuildResult(
        job=job.id, project=job.project, version=job.version, ok=ok, files=files,
        measured={"width_mm": 800.0, "height_mm": 2000.0, "depth_mm": 400.0},
        parts=[Part(code="bok", title="Боковина", material="LDSP16", kind="panel", length_mm=2000, width_mm=396,
                    thickness_mm=16, edges_long=1, quantity=job.copies),
               Part(code="dno", title="Дно", material="LDSP16", kind="panel", length_mm=768, width_mm=396,
                    thickness_mm=16, quantity=job.copies)],
        contacts=[Contact(a="bok", b="dno", length_mm=396)],
        **more,
    )  # fmt: skip
    (folder / "result.json").write_text(result.model_dump_json())
    return result


DESK_ASK = ("ask", {"title": "Письменный стол", "question": "Какой ширины стол?", "options": ["100 см", "120 см"],
                    "recommended": 2})  # fmt: skip


class World:
    """The desk with a fake Telegram, scripted models and a worker that answers as the test says."""

    def __init__(self, root: Path, models: Models) -> None:
        self.root = root
        self.models = models
        self.bot = fake_bot()
        self.bot.send_photo = AsyncMock()
        self.bot.send_document = AsyncMock()
        self.bot.send_chat_action = AsyncMock()
        self.bot.delete_message = AsyncMock()
        self.count = AsyncMock()
        self.add_to_list = AsyncMock(return_value="Добавила в список.")
        self.ask_reminder = AsyncMock()
        self.search_chat = AsyncMock(return_value="От 900 тысяч до 1,3 млн сумов.")
        self.outcomes: list[Callable[[BuildJob], BuildResult]] = []  # one per job; then every job succeeds
        self.jobs: list[BuildJob] = []
        self.desk = ProjectDesk(
            self.bot, root, call=models, count=self.count, may_ask=AsyncMock(return_value=True),
            add_to_list=self.add_to_list, ask_reminder=self.ask_reminder, search_chat=self.search_chat,
            place_of=lambda who: "Ташкент",
        )  # fmt: skip
        jobs.prepare(root)

    async def settle(self) -> None:
        """Let the worker answer every job and the desk finish what it started."""
        for _ in range(400):
            job = jobs.claim(self.root)
            if job is not None:
                assert isinstance(job, BuildJob)
                self.jobs.append(job)
                outcome = self.outcomes.pop(0) if self.outcomes else (lambda j: built(j, self.root))
                jobs.finish(self.root, outcome(job))
            pending = [t for t in [*self.desk._tasks, *self.desk._watching.values()] if not t.done()]
            if job is None and not pending:
                return
            await asyncio.sleep(0.005)
        raise AssertionError("the desk did not come to rest")

    def sent(self) -> tuple[str, InlineKeyboardMarkup]:
        text, markup = last_sent(self.bot)
        return text, markup

    def photo(self) -> tuple[str, InlineKeyboardMarkup]:
        call = self.bot.send_photo.call_args
        return str(call.kwargs["caption"]), call.kwargs["reply_markup"]

    async def press(
        self, markup: Any, text: str, who: AssistantMember | None = None, shown: str | None = "экран"
    ) -> MagicMock:
        _, prefix, args = pressed(markup, text)
        callback = MagicMock(spec=CallbackQuery)
        callback.message = MagicMock(
            spec=Message, text=shown, edit_text=AsyncMock(), edit_reply_markup=AsyncMock(), delete=AsyncMock()
        )
        callback.message.chat = MagicMock(id=(who or member()).telegram_id)
        await self.desk.handle(callback, who or member(), prefix, args)
        await self.settle()
        return callback

    async def more(self, markup: Any) -> Any:
        """Open «Ещё» under a project's message and return the buttons that appear in its place."""
        title = next(t for t in titles(markup) if t in ("⋯ Ещё", "➡️ Что дальше"))
        callback = await self.press(markup, title)
        return callback.message.edit_reply_markup.call_args.kwargs["reply_markup"]

    def project(self, number: int = 1) -> store.Project:
        found = next(p for p in store.projects(self.root) if p.number == number)
        return found


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., World]:
    monkeypatch.setattr(project_desk, "POLL_SECONDS", 0.005)
    return lambda *replies: World(tmp_path, Models(*replies))


def titles(markup: Any) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


async def start(
    w: World, text: str = "хочу сама собрать такой шкаф, что мне надо?", image: bytes | None = b"jpeg"
) -> None:
    w.desk._enter(OWNER, "new")
    assert await w.desk.on_input(member(), text, image)
    await w.settle()


# ------------------------------------------------------------------------------------- the whole path


async def test_from_a_photo_and_a_wish_to_the_album(world: Callable[..., World]) -> None:
    w = world(ASK, PROPOSE, BUILD)
    await start(w)

    # the consultant looked at the photo, said what it saw and asked one question with options
    text, markup = w.sent()
    assert "Вижу открытый шкаф" in text and "Какая ширина места?" in text and "Зачем спрашиваю" in text
    assert titles(markup)[:3] == ["60 см", "⭐ 80 см", "100 см"] and "⏸ Отложить" in titles(markup)
    project = w.project()
    assert (project.id, project.owner, project.status) == ("P001-shkaf-v-prihozhuyu", OWNER, "talk")
    assert project.photos == ["refs/01.jpg"] and (w.root / project.id / "refs/01.jpg").read_bytes() == b"jpeg"
    assert w.models.calls[0][0] == "luna-smart" and isinstance(
        w.models.calls[0][1][-1]["content"], list
    )  # with the photo
    assert not w.jobs  # nothing was built for a question

    # an option is an answer; the proposal comes with the agreed sizes and no build yet
    await w.press(markup, "⭐ 80 см")
    text, markup = w.sent()
    assert "Предлагаю: Шкаф в прихожую" in text and "800 × 2000 × 400 мм" in text
    assert "ЛДСП 16 мм, дуб светлый" in text and "без дверей" in text and "прикрепи к стене" in text
    assert titles(markup) == ["✅ Делаем эскиз", "✏️ Изменить", "⋯ Ещё", "⏸ Отложить"]
    assert "Какая ширина места?" in w.models.said_to_model() and "80 см" in w.models.said_to_model()
    assert w.project().status == "brief" and not w.jobs

    # the agreement starts the engineer and the cheap build; the sketch arrives by itself
    await w.press(markup, "✅ Делаем эскиз")
    assert [j.quality for j in w.jobs] == ["sketch"] and w.jobs[0].script == SCRIPT
    assert (w.jobs[0].title, w.jobs[0].author, w.jobs[0].decor) == ("Шкаф в прихожую", "Мария", "oak")
    assert "Изделие: Шкаф в прихожую (шкаф)" in w.models.said_to_model() and "ширина 800" in w.models.said_to_model()
    caption, markup = w.photo()
    assert "Эскиз «Шкаф в прихожую», версия 1" in caption and "Открытый шкаф из светлого дуба." in caption
    assert "800 × 2000 × 400 мм, деталей: 2" in caption
    assert titles(markup)[:3] == ["✅ Делаем альбом", "✏️ Изменить", "🖨 Эскиз PDF"]
    project = w.project()
    assert project.status == "sketch" and project.job is None and project.versions[0].stage == "sketch"
    assert store.script_of(w.root, project.id, 1) == SCRIPT

    # the expensive build runs only now, with the same model, and ends in the album
    await w.press(markup, "✅ Делаем альбом", shown=None)
    assert [j.quality for j in w.jobs] == ["sketch", "final"] and w.jobs[1].script == SCRIPT
    assert w.jobs[1].assembly == ["Соберите корпус.", "Прибейте заднюю стенку."]
    assert len(w.models.calls) == 3  # the album needed no model
    caption, markup = w.photo()
    assert "Альбом «Шкаф в прихожую» готов" in caption
    assert w.bot.send_photo.call_args.args[1].path.name.endswith("_v01_vid-1.png")  # the piece, not a page of A4
    assert titles(markup) == ["🖨 Альбом PDF", "📱 3D-модель", "✏️ Изменить", "🔨 Собрано", "➡️ Что дальше", "← Проекты"]
    later = await w.more(markup)
    assert titles(later) == ["💰 Цены", "🛒 Покупки", "⏰ Напомнить", "📦 Для цеха", "🧬 На основе", "🏷 Название",
                             "📥 В архив", "← Назад"]  # fmt: skip
    callback = await w.press(later, "← Назад")
    assert titles(callback.message.edit_reply_markup.call_args.kwargs["reply_markup"]) == titles(markup)
    assert w.project().status == "done" and w.project().versions[0].stage == "final"
    assert (
        sum(call.args[2] for call in w.count.call_args_list if call.args[1] == "projects") == 0
    )  # scripted models are free


async def test_a_refused_model_goes_back_to_the_engineer_with_the_reason(world: Callable[..., World]) -> None:
    w = world(PROPOSE, BUILD, BUILD, BUILD)
    await start(w, image=None)
    refuse = [Check(name="requested_size", ok=False, detail="width_mm: asked 800, built 832")]
    w.outcomes = [
        lambda j: built(j, w.root, ok=False, checks=refuse),
        lambda j: built(j, w.root, ok=False, error="NameError: x"),
    ]
    await w.press(w.sent()[1], "✅ Делаем эскиз")
    assert len(w.jobs) == 3
    assert "requested_size: width_mm: asked 800, built 832" in w.models.said_to_model(2)
    assert "Скрипт не выполнился: NameError: x" in w.models.said_to_model(3)
    project = w.project()
    assert project.status == "sketch" and not project.failure
    assert [(v.number, v.ok) for v in project.versions] == [(1, False), (2, False), (3, True)]
    assert "версия 3" in w.photo()[0]
    assert flow.VERSIONS.title not in titles(w.photo()[1])  # the refused attempts are not versions to show


async def test_when_nothing_works_the_person_is_told_why_and_can_try_again_or_change(
    world: Callable[..., World],
) -> None:
    w = world(PROPOSE, BUILD, BUILD, BUILD, BUILD)
    await start(w, image=None)
    crossing = [Check(name="no_intersections", ok=False, detail="bok x dno: 500 mm3")]
    w.outcomes = [lambda j: built(j, w.root, ok=False, checks=crossing)] * 3
    await w.press(w.sent()[1], "✅ Делаем эскиз")
    text, markup = w.sent()
    assert "не получилось: детали наложились друг на друга" in text and "упростить" in text
    assert titles(markup)[:2] == ["🔁 Попробовать снова", "✏️ Изменить"] and "← Проекты" in titles(markup)
    project = w.project()
    assert flow.situation(project) == "failed" and project.job is None and project.status == "brief"

    await w.press(markup, "🔁 Попробовать снова")  # this time the worker accepts the model
    assert w.project().status == "sketch" and not w.project().failure
    assert "Эскиз" in w.photo()[0]


async def test_models_down_leaves_the_project_where_it_was(world: Callable[..., World]) -> None:
    w = world(ASK, httpx.ConnectError("down"), PROPOSE)
    await start(w)
    await w.press(w.sent()[1], "60 см")
    text, markup = w.sent()
    assert text == project_desk.MODELS_DOWN and "⏸ Отложить" in titles(markup)
    project = w.project()
    assert project.status == "talk" and project.question is not None and project.question.text == "Какая ширина места?"
    assert await w.desk.on_input(member(), "60 сантиметров")  # the same question, answered again
    assert "Предлагаю" in w.sent()[0]


async def test_engineer_down_is_a_failure_with_a_way_on_not_a_silence(world: Callable[..., World]) -> None:
    w = world(PROPOSE, httpx.ReadTimeout("slow"))
    await start(w, image=None)
    await w.press(w.sent()[1], "✅ Делаем эскиз")
    text, markup = w.sent()
    assert "модели сейчас недоступны" in text and "🔁 Попробовать снова" in titles(markup)
    assert w.project().job is None and not w.jobs


# ------------------------------------------------------------------------------------- leaving and returning


async def test_a_message_about_something_else_pauses_the_project_and_goes_to_the_chat(
    world: Callable[..., World],
) -> None:
    w = world(ASK, ("aside", {}), PROPOSE)
    await start(w)
    assert not await w.desk.on_input(member(), "какая завтра погода?")  # False: the bot answers it as usual
    text, markup = w.sent()
    assert "поставила на паузу" in text and titles(markup) == ["↩️ Вернуться к проекту"]
    assert not w.desk.in_session(OWNER)
    assert not await w.desk.on_input(member(), "а послезавтра?")  # an ordinary message again

    await w.press(markup, "↩️ Вернуться к проекту")
    text, markup = w.sent()
    assert "Продолжаем «Шкаф в прихожую»" in text and "Какая ширина места?" in text  # the same question
    assert w.desk.in_session(OWNER)
    assert await w.desk.on_input(member(), "80 см") and "Предлагаю" in w.sent()[0]


async def test_a_put_down_project_waits_in_the_list_and_resumes_on_its_question(world: Callable[..., World]) -> None:
    w = world(ASK)
    await start(w)
    await w.press(w.sent()[1], "⏸ Отложить")
    assert "отложен" in w.sent()[0] and not w.desk.in_session(OWNER)
    text, markup = w.desk.library(member())
    assert "В работе (1)" in text and "Шкаф в прихожую — 💬 ждёт твоего ответа" in text
    callback = await w.press(markup, "Шкаф в прихожую")
    card_markup = callback.message.edit_text.call_args.kwargs["reply_markup"]
    assert titles(card_markup)[0] == "▶️ Продолжить"
    await w.press(card_markup, "▶️ Продолжить")
    assert "Какая ширина места?" in w.sent()[0]


async def test_a_long_silence_and_a_menu_tap_both_end_the_conversation_without_losing_it(
    world: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world(ASK)
    await start(w)
    assert w.desk.in_session(OWNER)
    w.desk.leave(OWNER)  # what a tap on the main menu does
    assert not w.desk.in_session(OWNER) and w.project().question is not None
    w.desk._enter(OWNER, "talk", 1)
    monkeypatch.setattr("time.monotonic", lambda: 10**9)
    assert not w.desk.in_session(OWNER)  # half an hour of silence: the next message is an ordinary one


async def test_luna_restarted_mid_build_picks_the_result_up(world: Callable[..., World]) -> None:
    w = world(PROPOSE, BUILD)
    await start(w, image=None)
    project = w.project()
    version = store.add_version(w.root, project, SCRIPT, "первая версия")
    job = BuildJob(id="lostjob", project=project.id, version=version.number, script=SCRIPT)
    project.job = store.Job(id=job.id, stage="sketch", version=version.number)
    store.save(w.root, project)
    jobs.submit(w.root, job)

    again = World(w.root, Models())  # a new process: nothing in memory
    assert await again.desk.resume() == 1
    await again.settle()
    assert again.project().status == "sketch" and "Эскиз" in again.photo()[0]

    # a build that had not reached the worker when Luna stopped is given back, not left hanging
    project = again.project()
    project.job = store.Job(id="", stage="sketch", version=0)
    store.save(w.root, project)
    third = World(w.root, Models())
    assert await third.desk.resume() == 0
    assert "работа прервалась" in third.sent()[0] and "🔁 Попробовать снова" in titles(third.sent()[1])
    assert third.project().job is None


async def test_a_busy_server_and_an_absent_worker_are_said_once_and_the_build_still_arrives(
    world: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world(PROPOSE, BUILD)
    await start(w, image=None)
    monkeypatch.setattr(project_desk, "QUEUE_NOTICE_AFTER_SECONDS", -1)
    monkeypatch.setattr(jobs, "HEARTBEAT_STALE_SECONDS", -1.0)
    callback = MagicMock(spec=CallbackQuery)
    callback.message = MagicMock(spec=Message, text="x", edit_text=AsyncMock(), edit_reply_markup=AsyncMock())
    _, prefix, args = pressed(w.sent()[1], "✅ Делаем эскиз")
    await w.desk.handle(callback, member(), prefix, args)
    for _ in range(60):
        await asyncio.sleep(0.005)
    said = [str(call.args[1]) for call in w.bot.send_message.call_args_list]
    assert said.count(project_desk.WORKER_AWAY) == 1  # once, however long it lasts
    assert w.project().job is not None  # still waiting, not failed
    await w.settle()
    assert w.project().status == "sketch"


# ----------------------------------------------------------------- changing, versions, the next project


async def to_sketch(w: World) -> Any:
    await start(w, image=None)
    await w.press(w.sent()[1], "✅ Делаем эскиз")
    return w.photo()[1]


async def test_a_change_makes_a_new_version_from_the_last_and_keeps_the_old(world: Callable[..., World]) -> None:
    deeper = (
        "build",
        {**BUILD[1], "script": SCRIPT.replace("396", "446"), "depth_mm": 450, "changed": "Глубина 400 → 450 мм."},
    )
    w = world(PROPOSE, BUILD, deeper)
    markup = await to_sketch(w)
    await w.press(markup, "✏️ Изменить", shown=None)
    assert w.sent()[0] == project_desk.CHANGE_PROMPT
    assert await w.desk.on_input(member(), "сделай глубже на 5 см")
    await w.settle()
    said = w.models.said_to_model()
    assert "Человек просит изменить: сделай глубже на 5 см" in said and SCRIPT in said  # it starts from the last model
    caption, markup = w.photo()
    assert "версия 2" in caption and "Что изменилось: Глубина 400 → 450 мм." in caption
    assert "800 × 2000 × 450 мм" in caption  # the agreed size moved because the person asked
    project = w.project()
    assert [(v.number, v.ok, v.note) for v in project.versions] == [
        (1, True, "первая версия"),
        (2, True, "сделай глубже на 5 см"),
    ]
    assert store.script_of(w.root, project.id, 1) == SCRIPT  # version 1 is as it was
    assert "🗂 Версии" in titles(await w.more(markup))


async def test_an_earlier_version_can_be_taken_up_again_without_losing_the_later_one(
    world: Callable[..., World],
) -> None:
    deeper = ("build", {**BUILD[1], "script": "panel('bok', 'Боковина', (16, 446, 2000))", "depth_mm": 450})
    w = world(PROPOSE, BUILD, deeper)
    markup = await to_sketch(w)
    await w.press(markup, "✏️ Изменить", shown=None)
    await w.desk.on_input(member(), "глубже")
    await w.settle()

    callback = await w.press(await w.more(w.photo()[1]), "🗂 Версии")
    listing = callback.message.edit_text.call_args
    assert "Версия 1 — эскиз: первая версия" in listing.args[0] and "Версия 2 — эскиз: глубже" in listing.args[0]
    await w.press(listing.kwargs["reply_markup"], "Версия 1")
    caption, markup = w.photo()
    assert "Версия 1 «Шкаф в прихожую»" in caption and titles(markup)[0] == "▶️ Продолжить с этой версии"

    await w.press(markup, "▶️ Продолжить с этой версии", shown=None)
    project = w.project()
    assert [(v.number, v.base) for v in project.versions] == [(1, None), (2, None), (3, 1)]
    assert store.script_of(w.root, project.id, 3) == SCRIPT and store.script_of(w.root, project.id, 2) != SCRIPT
    assert w.jobs[-1].requirements.width_mm is None  # rebuilt as it was: no size is demanded of it
    assert project.requirements.depth_mm == 400  # and its own sizes are the project's again
    assert len(w.models.calls) == 3  # no model was needed to go back


async def test_a_new_project_made_from_a_finished_one_starts_from_its_model(world: Callable[..., World]) -> None:
    w = world(PROPOSE, BUILD)
    markup = await to_sketch(w)
    await w.press(markup, "✅ Делаем альбом", shown=None)
    later = await w.more(w.photo()[1])

    # the press alone creates nothing: cancelling it leaves no empty project in the list
    await w.press(later, "🧬 На основе", shown=None)
    text, prompt = w.sent()
    assert text == project_desk.FORK_PROMPT and len(store.projects(w.root)) == 1
    await w.press(prompt, "✖ Отмена")
    assert len(store.projects(w.root)) == 1 and not w.desk.in_session(OWNER)

    # saying what should differ makes the new project and discusses the change first
    await w.press(later, "🧬 На основе", shown=None)
    w.models.replies.append(("propose", {**PROPOSE[1], "title": "Шкаф в детскую", "width_mm": 600}))
    assert await w.desk.on_input(member(), "такой же, но шириной 60 см")
    copy = w.project(2)
    assert copy.title == "Шкаф в прихожую — вариант" and copy.based_on is not None and copy.based_on.version == 1
    assert "сделан на основе «Шкаф в прихожую»" in w.models.said_to_model() and w.project(1).status == "done"

    narrower = {**BUILD[1], "script": SCRIPT + " # 600", "width_mm": 600, "changed": "Ширина 800 → 600 мм."}
    w.models.replies.append(("build", narrower))
    await w.press(w.sent()[1], "✅ Делаем эскиз")
    said = w.models.said_to_model()
    assert SCRIPT in said and "Приведи модель в соответствие" in said  # the engineer starts from the source's model
    assert w.project(2).status == "sketch" and w.project(2).requirements.width_mm == 600
    assert len(w.project(1).versions) == 1  # the source is untouched


# ------------------------------------------------------------------------------------- the library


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

    await w.press(markup, "🔎 Найти")
    assert w.sent()[0] == project_desk.SEARCH_PROMPT
    assert await w.desk.on_input(member(), "шкаф")
    text, markup = w.sent()
    assert "Нашла по слову «шкаф»" in text and titles(markup) == ["Шкаф в прихожую — ✅ готов", "← Проекты"]
    assert await w.desk.show_found(member(), "кровать") == "Проектов по этому слову нет."

    # the other person's project cannot be opened even with its number
    callback = MagicMock(spec=CallbackQuery)
    callback.message = MagicMock(spec=Message, text="x", edit_text=AsyncMock())
    await w.desk.handle(callback, member(), "pj", ["o", "10"])
    assert callback.message.edit_text.call_args.args[0] == project_desk.NOT_YOURS
    assert "Чужая тумба" in w.desk.library(member(OTHER, "adult", "Тимур"))[0]


async def test_archive_puts_a_project_away_and_brings_it_back(world: Callable[..., World]) -> None:
    w = world(PROPOSE)
    await start(w, image=None)
    callback = await w.press(await w.more(w.sent()[1]), "📥 В архив")
    assert "в архиве" in callback.message.edit_text.call_args.args[0]
    assert "В работе (0)" in w.desk.library(member())[0]
    text, markup = w.desk.library(member(), "x")
    assert "Архив (1)" in text
    callback = await w.press(markup, "Шкаф в прихожую")
    card = callback.message.edit_text.call_args
    assert "📥 в архиве" in card.args[0] and titles(card.kwargs["reply_markup"]) == ["↩️ Вернуть из архива", "← Проекты"]
    await w.press(card.kwargs["reply_markup"], "↩️ Вернуть из архива")
    assert not w.project().archived and "В работе (1)" in w.desk.library(member())[0]


async def test_a_button_of_an_old_message_changes_nothing_and_shows_the_project_as_it_is(
    world: Callable[..., World],
) -> None:
    w = world(PROPOSE, BUILD)
    await start(w, image=None)
    brief = w.sent()[1]
    await w.press(brief, "✅ Делаем эскиз")
    await w.press(brief, "✅ Делаем эскиз")  # the same button again, from the old message
    assert len(w.jobs) == 1 and len(w.project().versions) == 1
    text, markup = w.sent()
    assert project_desk.STALE in text and "📐 эскиз готов" in text and "✅ Делаем альбом" in titles(markup)


async def test_what_is_left_out_is_said_before_building_and_identical_pieces_are_counted(
    world: Callable[..., World],
) -> None:
    """The owner asked for a whole kitchen and got one row called «Кухня ✅ готов» (2026-12-05)."""
    rows = ("propose", {**PROPOSE[1], "title": "Нижние тумбы для кухни", "kind": "тумба", "copies": 2,
                        "not_included": ["верхние шкафы до потолка", "столешница",
                                         "тумба под мойку с вырезом"]})  # fmt: skip
    w = world(rows, BUILD)
    await start(w, "хочу кухню как на фото, по 3 метра с обеих сторон", image=None)
    text, markup = w.sent()
    assert "Предлагаю: Нижние тумбы для кухни" in text
    assert "❗ В этот проект не входит:" in text and "• верхние шкафы до потолка" in text and "• столешница" in text
    assert "Количество: 2 одинаковых" in text and "посчитаю на все" in text
    assert "следующим шагом" not in text

    await w.press(markup, "✅ Делаем эскиз")
    assert w.jobs[0].copies == 2
    assert "В модель не входит, не строй это: верхние шкафы до потолка" in w.models.said_to_model()
    await w.press(w.photo()[1], "✅ Делаем альбом", shown=None)
    caption, markup = w.photo()
    assert "В этот проект не вошло: верхние шкафы до потолка; столешница" in caption
    assert "«➕ Новый проект»" in caption

    await w.press(await w.more(markup), "🛒 Покупки", shown=None)
    await w.press(w.sent()[1], "👤 В мой личный список")
    items = w.add_to_list.call_args.args[2]
    assert any("Конфирмат" in item and "4 шт." in item for item in items)  # two joints' worth: one per piece
    callback = await w.press(w.desk.library(member(), "d")[1], "Нижние тумбы для кухни")
    card = callback.message.edit_text.call_args.args[0]
    assert "Количество: 2 одинаковых" in card and "Не входит: верхние шкафы до потолка" in card


async def test_two_quick_presses_start_one_build(world: Callable[..., World]) -> None:
    """Both presses are read before either has started anything: only the first may start the build."""
    w = world(PROPOSE, BUILD, BUILD)
    await start(w, image=None)
    _, prefix, args = pressed(w.sent()[1], "✅ Делаем эскиз")

    async def telegram(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(0)  # a real call to Telegram lets the other press run meanwhile

    def press() -> MagicMock:
        callback = MagicMock(spec=CallbackQuery)
        callback.message = MagicMock(spec=Message, text="x", edit_text=telegram, edit_reply_markup=telegram)
        return callback

    await asyncio.gather(w.desk.handle(press(), member(), prefix, args), w.desk.handle(press(), member(), prefix, args))
    await w.settle()
    assert len(w.jobs) == 1 and len(w.project().versions) == 1 and len(w.models.calls) == 2

    _, prefix, args = pressed(w.photo()[1], "✅ Делаем альбом")
    await asyncio.gather(w.desk.handle(press(), member(), prefix, args), w.desk.handle(press(), member(), prefix, args))
    await w.settle()
    assert [j.quality for j in w.jobs] == ["sketch", "final"]


# ------------------------------------------------------------------------------------- after the album


async def to_album(w: World) -> Any:
    markup = await to_sketch(w)
    await w.press(markup, "✅ Делаем альбом", shown=None)
    return w.photo()[1]


async def test_files_come_in_the_format_the_person_chose_with_the_hint_that_format_needs(
    world: Callable[..., World],
) -> None:
    w = world(PROPOSE, BUILD)
    markup = await to_album(w)
    await w.press(markup, "🖨 Альбом PDF", shown=None)
    assert w.bot.send_document.call_args.args[1].filename == "P001-shkaf-v-prihozhuyu_v01_albom.pdf"

    await w.press(markup, "📱 3D-модель", shown=None)
    text, choose = w.sent()
    assert "В каком виде" in text and titles(choose) == [
        "iPhone и iPad (.usdz)",
        "Android и браузер (.glb)",
        "Для инженера (.step)",
    ]
    await w.press(choose, "iPhone и iPad (.usdz)")
    sent = w.bot.send_document.call_args
    assert sent.args[1].filename.endswith("_v01.usdz") and "сохрани файл в «Файлы»" in sent.kwargs["caption"]
    await w.press(choose, "Android и браузер (.glb)")
    assert w.bot.send_document.call_args.args[1].filename.endswith("_v01.glb")

    await w.press(await w.more(markup), "📦 Для цеха", shown=None)
    packed = w.bot.send_document.call_args.args[1]
    assert packed.filename == "P001-shkaf-v-prihozhuyu_v01_dlya-tseha.zip"
    names = zipfile.ZipFile(io.BytesIO(packed.data)).namelist()
    assert names == [
        "dxf/P001_v01_D01-bok_LDSP16_x1.dxf",
        "P001-shkaf-v-prihozhuyu_v01_spec.csv",
        "P001-shkaf-v-prihozhuyu_v01.step",
    ]


async def test_after_the_album_the_project_leads_into_real_life(world: Callable[..., World]) -> None:
    w = world(PROPOSE, BUILD)
    markup = await to_album(w)

    later = await w.more(markup)
    await w.press(later, "🛒 Покупки", shown=None)
    text, choose = w.sent()
    assert titles(choose) == ["🏠 В семейные «Покупки»", "👤 В мой личный список"]
    await w.press(choose, "👤 В мой личный список")
    who, list_name, items, personal = w.add_to_list.call_args.args
    assert (list_name, personal) == ("Мои дела", True)
    assert items[0] == "ЛДСП 16 мм: 1 лист(а) размером 2750×1830 мм — для «Шкаф в прихожую»"
    assert any("Конфирмат" in item and "2 шт." in item for item in items)
    assert w.sent()[0] == "Добавила в список."

    await w.press(later, "💰 Цены", shown=None)
    system, question = w.search_chat.call_args.args
    assert "Шкаф в прихожую, 800 × 2000 × 400 мм" in question and "Ташкент" in question and "Конфирмат" in question
    assert "ничего не выдумывай" in question
    assert w.sent()[0] == "💰 От 900 тысяч до 1,3 млн сумов."

    await w.press(later, "⏰ Напомнить", shown=None)
    w.ask_reminder.assert_awaited_once_with(OWNER)

    await w.press(markup, "🔨 Собрано", shown=None)
    text, markup = w.sent()
    assert "собрано!" in text and w.project().status == "built"
    assert "🧬 На основе" in titles(markup) and "✏️ Изменить" in titles(markup)  # a built piece still leads on


async def test_price_says_so_when_it_cannot_be_found(world: Callable[..., World]) -> None:
    w = world(PROPOSE, BUILD)
    markup = await to_album(w)
    w.search_chat.side_effect = httpx.ConnectError("search down")
    await w.press(await w.more(markup), "💰 Цены", shown=None)
    text, markup = w.sent()
    assert text == project_desk.NO_PRICE and "🖨 Альбом PDF" in titles(markup)


# ------------------------------------------------------------------------------------- from the ordinary chat


async def test_a_wish_in_the_ordinary_chat_becomes_a_project_with_its_photo(world: Callable[..., World]) -> None:
    w = world(ASK)
    said = await w.desk.offer(member(), "хочу такой шкаф в прихожую", (b"photo-bytes", "image/png"))
    assert "под твоим ответом" in said
    w.bot.send_message.assert_not_called()  # no message of its own: the button goes under Luna's reply
    markup = w.desk.offer_markup(OWNER)
    assert titles(markup) == ["🏗 Начать проект"] and w.desk.offer_markup(OWNER) is None  # under one reply only
    w.models.replies = [("reading", {"is_furniture": False, "what": "письменный стол"}), DESK_ASK]
    await w.press(markup, "🏗 Начать проект")  # the photo is read; not furniture of boxes, so the engineer asks
    text, answers = w.sent()
    assert "Какой ширины" in text and "⭐ 120 см" in titles(answers)
    opening = w.models.calls[-1][1][1]["content"]
    assert opening[0]["image_url"]["url"].startswith("data:image/png") and "хочу такой шкаф" in opening[1]["text"]
    [project] = store.projects(w.root)
    assert project.title == "Письменный стол" and project.photos and project.contract == {}


async def test_without_the_cad_part_the_section_says_so_and_offers_nothing(tmp_path: Path) -> None:
    w = World(tmp_path, Models())
    w.desk._root = tmp_path / "absent"
    await w.desk.view(member())
    assert w.sent()[0] == project_desk.NOT_INSTALLED
    assert await w.desk.offer(member(), "шкаф", None) == "Раздел проектов не установлен."


# ----------------------------------------------------------------- what the models are told and may answer


async def test_the_consultant_gets_what_is_known_and_a_proposal_without_sizes_is_refused() -> None:
    models = Models(
        ("propose", {**PROPOSE[1], "width_mm": 0}),
        ("ask", {"title": "Шкаф", "question": "?", "options": ["а"] * 9, "recommended": 99}),
    )
    with pytest.raises(project_llm.ModelsDown):
        await project_llm.consult(models, None, "шкаф", {})
    asked = await project_llm.consult(models, None, "шкаф", {})
    assert len(asked.args["options"]) == project_llm.MAX_OPTIONS and asked.args["recommended"] is None
    prompt = project_llm.CONSULTANT_PROMPT
    for rule in ("не инженер", "по одному вопросу", "Размеры по фото определить нельзя", "проще или дешевле купить",
                 "`aside`", "в женском роде", "Кухню, гардеробную или гарнитур целиком пока построить нельзя",
                 "Не обещай сделать это «следующим шагом»", "то, что будет построено на самом деле"):  # fmt: skip
        assert rule in prompt


async def test_the_engineer_is_given_the_helper_the_rules_and_every_refusal_of_this_attempt() -> None:
    project = store.Project(id="P001-x", number=1, title="Шкаф", owner=OWNER)
    project.requirements = jobs.Requirements(width_mm=800, height_mm=2000, depth_mm=400)
    models = Models(BUILD, ("build", {**BUILD[1], "script": ""}))
    made = await project_llm.engineer(
        models, project, {}, previous_script="old()", change="шире", rejected=[("bad()", "Проверка не прошла: x")]
    )
    assert made.script == SCRIPT and made.requirements.depth_mm == 400 and len(made.assembly) == 2
    said = models.said_to_model()
    for part in (
        "panel(code, title, size=",
        "перёд изделия на y=0",
        "HDF4 (4 мм)",
        "old()",
        "Человек просит изменить: шире",
        "bad()",
        "Проверка не прошла: x",
    ):
        assert part in said
    with pytest.raises(project_llm.ModelsDown):  # an empty script is not a model
        await project_llm.engineer(models, project, {})


def test_the_priority_switch_is_not_in_luna(tmp_path: Path) -> None:
    """The owner's switch lives in HomeSec; nothing in this section offers it."""
    w = World(tmp_path, Models())
    project = store.create(tmp_path, "Шкаф", OWNER)
    everything = (
        " ".join(move.title for where in flow.SITUATIONS for move in flow.moves(project)) + w.desk.library(member())[0]
    )
    assert "риоритет" not in everything and gate.mode(tmp_path) == "others"


# ----------------------------------------------------------------- in the bot: who has the section


def test_the_section_is_on_the_owners_menu_only_while_it_is_being_tried() -> None:
    from lunagpt.assistant import about, menu
    from lunagpt.assistant.bot import LunaBot

    assert project_desk.PROJECT_ROLES == ("owner",)
    assert project_desk.BTN_PROJECTS in [b for row in menu.menu_layout("owner") for b in row]
    for role in ("adult", "kid", "guest"):
        assert project_desk.BTN_PROJECTS not in [b for row in menu.menu_layout(role) for b in row]
        assert project_desk.BTN_PROJECTS not in menu.help_text(role)
        assert project_desk.BTN_PROJECTS not in about.about_luna(role, None)  # Luna does not promise it to them
        assert not LunaBot._callback_allowed(role, project_desk.PREFIX)  # nor does a forwarded button work
    assert LunaBot._callback_allowed("owner", project_desk.PREFIX)
    assert "хочу такой шкаф" in menu.help_text("owner") and "видишь только ты" in menu.help_text("owner")
    assert "«⚡ Приоритет ПК»" in about.about_luna("owner", None)


async def test_the_chat_model_may_offer_or_find_a_project_only_for_who_has_the_section(tmp_path: Path) -> None:
    from lunagpt.assistant.chat_context import ChatContext

    w = World(tmp_path, Models(ASK))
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

    for other in (member(OTHER, "adult", "Тимур"), member(33, "kid", "Аня")):
        assert not {"offer_project", "find_project"} & {a.name for a in await context.actions(other)}
