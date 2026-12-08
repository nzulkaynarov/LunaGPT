"""The engineer and the checker with scripted models: what goes back and forth, and that the person is
never told "done" on the engineer's word alone."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from lunagpt.assistant import engineer
from lunagpt.assistant.engineer import Contract, Verdict
from lunagpt.cad import jobs, runner, skills
from lunagpt.cad.jobs import RunResult, Shown
from lunagpt.cad.skills import Skill

CONTRACT = Contract(
    title="Кашпо",
    task="Квадратное бетонное кашпо, сужается книзу.",
    criteria=["Вверху 400 × 400 мм, высота 450 мм", "В дне дренажное отверстие 20 мм"],
    making="Отливка в опалубке",
    not_included=["поддон"],
)
SKILLS = (Skill("concrete-casting", "Отливка из бетона в опалубке", "Стенки не тоньше 25 мм."),)


def call_of(tool: str, **args: Any) -> dict[str, Any]:
    return {"tool_calls": [{"id": tool, "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}


def verdict(*met: str) -> dict[str, Any]:
    points = [{"number": n, "met": m, "evidence": f"замер {n}"} for n, m in enumerate(met, start=1)]
    return call_of("verdict", points=points)


FINISH = call_of(
    "finish", summary="Кашпо готово.", how_to_make="Собрать опалубку.", bom=[{"item": "Цемент", "quantity": 1}],
    fit_for="Для цветов на улице.", not_fit_for="Не для переноски с землёй одному человеку.",
)  # fmt: skip


class Models:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, list[dict[str, Any]], list[str]]] = []

    async def __call__(
        self, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], meta: dict[str, Any],
        max_tokens: int, timeout: float,
    ) -> dict[str, Any]:  # fmt: skip
        self.calls.append((model, [dict(m) for m in messages], [t["function"]["name"] for t in tools]))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply  # type: ignore[no-any-return]

    def text(self, index: int = -1) -> str:
        return json.dumps(self.calls[index][1], ensure_ascii=False)


def ran(
    ok: bool = True, crossing: list[str] | None = None, valid: bool = True, error: str = "",
    floating: list[str] | None = None,
) -> RunResult:  # fmt: skip
    return RunResult(
        job="j", ok=ok, error=error, overall_mm={"x": 400.0, "y": 400.0, "z": 450.0},
        parts=[Shown(name="Кашпо", size_mm=[400, 400, 450], at_mm=[0, 0, 0], material="бетон", valid=valid)],
        intersections=crossing or [], floating=floating or [],
    )  # fmt: skip


class Worker:
    def __init__(self, *results: RunResult) -> None:
        self.results = list(results)
        self.scripts: list[str] = []

    async def __call__(self, script: str) -> tuple[RunResult, list[bytes]]:
        self.scripts.append(script)
        result = self.results.pop(0) if self.results else ran()
        return result, ([b"png-1", b"png-2", b"png-3"] if result.ok else [])


async def test_the_engineer_builds_looks_and_the_checker_decides() -> None:
    models = Models(call_of("run_model", script="show(a)"), FINISH, verdict("yes", "yes"))
    worker = Worker()
    outcome = await engineer.design(models, CONTRACT, worker, {}, SKILLS)

    assert outcome.accepted and outcome.met == 5 and (outcome.rounds, outcome.reviews) == (1, 0)
    assert outcome.script == "show(a)" and outcome.summary == "Кашпо готово." and outcome.bom[0]["item"] == "Цемент"
    kernel = [engineer.NO_INTERSECTIONS, engineer.HELD, engineer.SOUND]
    assert [v.point for v in outcome.verdicts] == [*CONTRACT.criteria, *kernel]

    # the engineer is told the contract and the skills that exist, and nothing about what may be built
    first = models.text(0)
    assert "Квадратное бетонное кашпо" in first and "1. Вверху 400 × 400 мм, высота 450 мм" in first
    assert "В работу не входит: поддон" in first and "concrete-casting: Отливка из бетона" in first
    assert models.calls[0][2] == ["run_model", "read_skill", "finish", "see_drawings"]
    for forbidden in ("panel(", "ЛДСП", "шкаф"):  # no craft is built into the engineer itself
        assert forbidden not in engineer.ENGINEER_PROMPT
    # after a run it gets the kernel's numbers and the three pictures
    second = models.calls[1][1]
    assert '"overall_mm": {"x": 400.0' in second[-2]["content"] and second[-2]["role"] == "tool"
    assert [part["type"] for part in second[-1]["content"]] == ["text", "image_url", "image_url", "image_url"]

    # the checker is a separate conversation: the contract, the numbers, the pictures, none of the engineer's words
    model, messages, tools = models.calls[2]
    assert tools == ["verdict"] and len(messages) == 2 and "Кашпо готово." not in models.text(2)
    assert "на слово ему не веришь" in messages[0]["content"] and "Замеры ядра" in models.text(2)


async def test_a_refusal_goes_back_and_the_fixed_model_is_checked_again() -> None:
    models = Models(
        call_of("run_model", script="v1"), FINISH, verdict("yes", "no"),
        call_of("run_model", script="v2"), FINISH, verdict("yes", "yes"),
    )  # fmt: skip
    outcome = await engineer.design(models, CONTRACT, Worker(), {}, SKILLS)
    assert outcome.accepted and outcome.script == "v2" and (outcome.rounds, outcome.reviews) == (2, 1)
    told = models.text(3)
    assert "Контролёр не принял работу" in told and "В дне дренажное отверстие 20 мм — не выполнено: замер 2" in told
    assert "Вверху 400" not in told.split("Контролёр не принял работу")[1].split("Исправь")[0]  # only what failed


async def test_what_the_checker_never_confirms_is_reported_as_not_done() -> None:
    """The engineer says "finished" three times; the person still sees which point is not met."""
    rounds = [call_of("run_model", script="v"), FINISH, verdict("yes", "no")] * (engineer.MAX_REVIEWS + 1)
    outcome = await engineer.design(Models(*rounds), CONTRACT, Worker(), {}, SKILLS)
    assert not outcome.accepted and outcome.reviews == engineer.MAX_REVIEWS
    assert [(v.point, v.met) for v in outcome.verdicts][:2] == [
        (CONTRACT.criteria[0], "yes"),
        (CONTRACT.criteria[1], "no"),
    ]
    assert outcome.result is not None and outcome.summary == "Кашпо готово."  # the work is kept, with its report


async def test_the_kernel_answers_what_needs_no_judgement() -> None:
    again = [FINISH, verdict("yes", "yes")] * engineer.MAX_REVIEWS
    models = Models(call_of("run_model", script="v"), FINISH, verdict("yes", "yes"), *again)
    worker = Worker(ran(crossing=["Ножка x Полка: 12.0 cm3"], valid=False))
    outcome = await engineer.design(models, CONTRACT, worker, {}, SKILLS)
    by_point = {v.point: v for v in outcome.verdicts}
    assert (
        by_point[engineer.NO_INTERSECTIONS].met == "no"
        and "Ножка x Полка" in by_point[engineer.NO_INTERSECTIONS].evidence
    )
    assert by_point[engineer.SOUND].met == "no" and not outcome.accepted  # the checker's two "yes" do not outvote it
    assert "Детали не проходят друг сквозь друга — не выполнено" in models.text(3)


async def test_a_part_held_by_nothing_fails_the_work_and_is_named_to_the_engineer() -> None:
    again = [FINISH, verdict("yes", "yes")] * engineer.MAX_REVIEWS
    models = Models(call_of("run_model", script="v"), FINISH, verdict("yes", "yes"), *again)
    worker = Worker(*[ran(floating=["Ящик левый"])] * (engineer.MAX_REVIEWS + 2))
    outcome = await engineer.design(models, CONTRACT, worker, {}, SKILLS)
    held = next(v for v in outcome.verdicts if v.point == engineer.HELD)
    assert held.met == "no" and "Ящик левый" in held.evidence and not outcome.accepted
    report = json.loads(engineer.facts(ran(floating=["Ящик левый"])))
    assert report["floating_parts_held_by_nothing"] == ["Ящик левый"] and report["count_by_name"] == {"Кашпо": 1}
    assert "висит в воздухе" in engineer.ENGINEER_PROMPT


async def test_a_point_the_checker_skipped_or_could_not_judge_is_unclear_never_passed() -> None:
    result = ran()
    skipped = await engineer.check(Models(verdict("yes")), CONTRACT, result, [b"p"], {})
    assert [v.met for v in skipped[:2]] == ["yes", "unclear"]
    down = await engineer.check(Models(httpx.ConnectError("down")), CONTRACT, result, [b"p"], {})
    assert [v.met for v in down[:2]] == ["unclear", "unclear"] and "не ответил" in down[0].evidence
    maybe = call_of("verdict", points=[{"number": 1, "met": "maybe"}])
    nonsense = await engineer.check(Models(maybe, maybe), CONTRACT, result, [], {})
    assert nonsense[0].met == "unclear"


async def test_a_failing_script_is_told_back_and_running_out_of_rounds_still_ends_in_a_report() -> None:
    models = Models(call_of("run_model", script="bad"), call_of("run_model", script="good"), verdict("yes", "unclear"))
    worker = Worker(ran(ok=False, error="NameError: x File model.py, line 3"))
    outcome = await engineer.design(models, CONTRACT, worker, {}, SKILLS, max_rounds=2)
    assert "Скрипт не выполнился: NameError: x" in models.text(1)
    assert outcome.script == "good" and outcome.rounds == 2 and not outcome.accepted
    assert "не закончил" in outcome.note and [v.met for v in outcome.verdicts[:2]] == ["yes", "unclear"]


async def test_nothing_built_is_said_plainly() -> None:
    silent = await engineer.design(Models(httpx.ReadTimeout("slow")), CONTRACT, Worker(), {}, SKILLS)
    assert silent.result is None and not silent.accepted and silent.verdicts == [] and "не ответила" in silent.note
    eager = await engineer.design(Models(FINISH, httpx.ReadTimeout("slow")), CONTRACT, Worker(), {}, SKILLS)
    assert eager.result is None and not eager.accepted  # "finish" before any model exists finishes nothing


async def test_a_skill_is_read_only_when_asked_for_and_an_unknown_one_stops_nothing() -> None:
    models = Models(
        call_of("read_skill", name="concrete-casting"), call_of("read_skill", name="glassblowing"),
        call_of("run_model", script="v"), FINISH, verdict("yes", "yes"),
    )  # fmt: skip
    outcome = await engineer.design(models, CONTRACT, Worker(), {}, SKILLS)
    assert (
        outcome.accepted and outcome.skills_read == ["concrete-casting"] and outcome.rounds == 1
    )  # reading costs no round
    assert "Стенки не тоньше 25 мм." in models.text(1) and "Стенки не тоньше 25 мм." not in models.text(0)
    assert "Такого навыка нет. Работай от общих принципов." in models.text(2)


def test_the_first_skill_is_knowledge_of_one_craft_not_a_list_of_what_may_be_built() -> None:
    found = skills.all_skills()
    cabinet = next(s for s in found if s.name == "cabinet-sheet-goods")
    assert "ЛДСП" in cabinet.description and "Конфирмат 7×50" in cabinet.body and "Знания, а не правила" in cabinet.body
    assert "cabinet-sheet-goods: Корпусная мебель" in skills.index(found)
    assert skills.body_of(found, " cabinet-sheet-goods ") == cabinet.body and skills.body_of(found, "нет") is None


def test_a_photo_and_what_is_left_out_are_part_of_the_contract_text() -> None:
    text = CONTRACT.text()
    assert text.index("Как будут изготавливать") < text.index("Пункты, по которым примут работу")
    assert "2. В дне дренажное отверстие 20 мм" in text and "В работу не входит: поддон" in text


async def test_a_run_goes_through_the_queue_and_brings_back_the_pictures(tmp_path: Path) -> None:
    jobs.prepare(tmp_path)

    async def worker() -> None:
        import asyncio

        while (job := jobs.claim(tmp_path)) is None:
            await asyncio.sleep(0.01)
        assert isinstance(job, jobs.RunJob) and job.script == "show(x)"
        folder = jobs.work_dir(tmp_path, job.id)
        folder.mkdir(parents=True)
        (folder / "look_1.png").write_bytes(b"picture")
        looks = [str((folder / "look_1.png").relative_to(tmp_path)), ".work/gone.png"]
        jobs.finish(tmp_path, RunResult(job=job.id, ok=True, looks=looks))

    import asyncio

    (result, looks), _ = await asyncio.gather(runner.run_script(tmp_path, "show(x)", poll=0.01), worker())
    assert result.ok and looks == [b"picture"]  # a picture that is gone is skipped, not an error
    lost, none = await runner.run_script(tmp_path, "show(y)", poll=0.01, limit=0.05)
    assert not lost.ok and "did not answer" in lost.error and none == []


def test_run_jobs_and_probe_jobs_share_one_queue(tmp_path: Path) -> None:
    jobs.submit(tmp_path, jobs.RunJob(id="r1", script="show(x)"))
    jobs.submit(tmp_path, jobs.ProbeJob(id="p1", folder=".work/r1", script="print(1)"))
    kinds = {type(jobs.claim(tmp_path)).__name__, type(jobs.claim(tmp_path)).__name__}
    assert kinds == {"RunJob", "ProbeJob"} and jobs.claim(tmp_path) is None
    assert jobs.recover(tmp_path) == 2 and jobs.take_run(tmp_path, "r1") is not None  # a cut-off run is reported


@pytest.mark.parametrize("met,accepted", [(["yes", "yes"], True), (["yes", "unclear"], False), ([], False)])
def test_accepted_means_every_point_confirmed(met: list[str], accepted: bool) -> None:
    outcome = engineer.Outcome(verdicts=[Verdict("п", m) for m in met])  # type: ignore[arg-type]
    assert outcome.accepted is accepted


def test_the_benchmark_spans_the_ways_things_are_made_and_every_task_can_be_checked() -> None:
    from lunagpt.evals.cad_tasks import TASKS

    assert len(TASKS) >= 12
    for name, contract in TASKS.items():
        assert len(contract.criteria) >= 4, name  # enough points for "accepted" to mean something
        assert contract.making, name  # how it is made decides what a good model of it is
        assert any(ch.isdigit() for ch in " ".join(contract.criteria)), name  # at least one point is a number
    ways = " ".join(contract.making for contract in TASKS.values()).lower()
    for way in ("распил", "бетон", "принтер", "сварка", "доска", "фанера"):  # not one craft with many names
        assert way in ways
    assert "kitchen-galley" in TASKS  # the request the first version failed stays in the set


def test_old_scratch_folders_are_swept_and_fresh_ones_kept(tmp_path: Path) -> None:
    import os

    from lunagpt.cad import worker

    old, fresh = jobs.work_dir(tmp_path, "old"), jobs.work_dir(tmp_path, "fresh")
    for folder in (old, fresh):
        folder.mkdir(parents=True)
        (folder / "model.py").write_text("x")
    long_ago = old.stat().st_mtime - worker.RUN_KEPT_SECONDS - 60
    os.utime(old, (long_ago, long_ago))
    assert worker.sweep(tmp_path) == 1 and not old.exists() and fresh.exists()
    assert worker.sweep(tmp_path / "nowhere") == 0


async def test_the_checker_measures_for_itself_what_the_report_does_not_give() -> None:
    measured: list[tuple[str, str]] = []

    async def probe(folder: str, script: str) -> str:
        measured.append((folder, script))
        return "300.0"

    result = ran()
    result.folder = ".work/j"
    models = Models(
        call_of("measure", script="print(parts['Кашпо'].slice(App.Vector(0,0,1), 5)[0].BoundBox.XLength)"),
        verdict("yes", "yes"),
    )
    verdicts = await engineer.check(models, CONTRACT, result, [b"p"], {}, probe)
    assert [v.met for v in verdicts[:2]] == ["yes", "yes"] and measured[0][0] == ".work/j"
    assert models.calls[0][0] == "luna-pro" and models.calls[0][2] == ["measure", "verdict"]
    assert '"300.0"' in models.text(1)  # what it measured is in front of it when it answers
    for told in ("на слово ему не веришь", "true_size_mm", "Сначала назови факт", "без «но»"):
        assert told in models.calls[0][1][0]["content"]

    # without a way to measure it is not offered one, and it cannot measure forever
    plain = Models(verdict("yes", "unclear"))
    await engineer.check(plain, CONTRACT, result, [b"p"], {})
    assert plain.calls[0][2] == ["verdict"]
    endless = Models(*[call_of("measure", script="print(1)")] * engineer.MAX_MEASURES, verdict("yes", "yes"))
    verdicts = await engineer.check(endless, CONTRACT, result, [b"p"], {}, probe)
    assert endless.calls[-1][2] == ["verdict"] and [v.met for v in verdicts[:2]] == ["yes", "yes"]


def test_the_report_gives_what_a_bounding_box_hides_and_lists_every_part() -> None:
    tilted = Shown(
        name="Брусок спинки", size_mm=[1500, 55, 95.6], at_mm=[0, 0, 0],
        features={"true_size_mm": [1500.0, 90.0, 40.0], "long_side_from_vertical_deg": 90.0, "center_mm": [1, 2, 3]},
    )  # fmt: skip
    planter = Shown(
        name="Кашпо", size_mm=[400, 400, 450], at_mm=[0, 0, 0],
        features={"true_size_mm": [450.0, 400.0, 400.0], "center_mm": [200, 200, 240],
                  "round": [{"kind": "hole", "diameter_mm": 20.0, "at_mm": [200, 200, 15], "length_mm": 30.0}],
                  "sections": [{"z_mm": 9.0, "outlines_xy_mm": [[302.0, 302.0], [20.0, 20.0]]}]},
    )  # fmt: skip
    many = [Shown(name=f"Деталь {n}", size_mm=[16, 300, 600], at_mm=[n, 0, 0]) for n in range(120)]
    text = engineer.facts(RunResult(job="j", ok=True, overall_mm={"x": 1.0}, parts=[tilted, planter, *many]))
    report = json.loads(text)
    by_name = {part["name"]: part for part in report["parts"]}
    assert by_name["Брусок спинки"]["true_size_mm"] == [1500.0, 90.0, 40.0]  # the bar is 40 x 90, whatever its box
    assert by_name["Кашпо"]["round"][0]["diameter_mm"] == 20.0 and by_name["Кашпо"]["sections"][0]["z_mm"] == 9.0
    assert "true_size_mm" not in by_name["Кашпо"] and "center_mm" in by_name["Кашпо"]  # no repeating the box
    assert "center_mm" not in by_name["Брусок спинки"]
    assert len(report["parts"]) == 122 and "parts_not_listed" not in report  # a kitchen of 93 parts is shown whole


async def test_the_purpose_is_part_of_the_contract_and_the_result_says_what_it_is_fit_for() -> None:
    """A foam fireplace is absurd as a fireplace and right as a decoration: the purpose decides."""
    prop = Contract(
        title="Декоративный камин", task="Фальш-камин из пенопласта.", criteria=["Цвет белый", "Высота 1000 мм"],
        purpose="Декорация для фотозоны, без огня", making="Листы пенопласта 50 мм",
    )  # fmt: skip
    text = prop.text()
    assert text.index("Для чего: Декорация для фотозоны, без огня") < text.index("Как будут изготавливать")
    finish = call_of("finish", summary="Камин.", how_to_make="Клеить.", bom=[{"item": "Пенопласт", "quantity": 4}],
                     fit_for="Для фотозоны.", not_fit_for="Рядом нельзя ставить свечи и обогреватель.")  # fmt: skip
    models = Models(call_of("run_model", script="v"), finish, verdict("yes", "yes"))
    outcome = await engineer.design(models, prop, Worker(), {}, SKILLS)
    assert outcome.accepted and outcome.fit_for == "Для фотозоны." and "свечи" in outcome.not_fit_for
    assert "Для чего: Декорация для фотозоны, без огня" in models.text(0)  # the engineer is told
    assert "Для чего: Декорация для фотозоны, без огня" in models.text(2)  # and so is the checker
    for rule in ("Не заменяй материал", "камин из пенопласта нелеп как камин и уместен как декорация"):
        assert rule in engineer.ENGINEER_PROMPT
    assert "От макета и декорации не требуй того, что нужно настоящей вещи" in engineer.CHECKER_PROMPT
    finish_tool: dict[str, Any] = engineer.ENGINEER_TOOLS[2]
    assert set(finish_tool["function"]["parameters"]["required"]) >= {"fit_for", "not_fit_for"}


# ----------------------------------------------------------------- documentation is part of the work


def drawn(not_shown: list[str] | None = None, error: str = "") -> RunResult:
    result = ran()
    result.paper = jobs.Paper(
        file="" if error else ".work/j/drawings.pdf", pages=[] if error else [".work/j/page-1.png"], positions=3,
        sheets=[{"document": "Сборочный чертёж", "title": "Общий вид", "scale": "1:10"}],
        not_shown=not_shown or [], drawn=["2 Полка"], plain=2, error=error,
    )  # fmt: skip
    return result


def sheets_of(result: RunResult) -> list[bytes]:
    return [b"page-1", b"page-2"] if result.paper.pages else []


async def test_the_checker_judges_the_sheets_as_someone_who_must_build_from_them() -> None:
    models = Models(call_of("run_model", script="v"), FINISH, verdict("yes", "yes", "yes", "no", "yes"), FINISH,
                    verdict("yes", "yes", "yes", "yes", "yes"))  # fmt: skip
    outcome = await engineer.design(models, CONTRACT, Worker(drawn()), {}, SKILLS, pages=sheets_of)
    assert outcome.accepted and outcome.reviews == 1
    points = [v.point for v in outcome.verdicts]
    assert points[:2] == CONTRACT.criteria and points[2:5] == engineer.DOC_POINTS
    assert points[-1] == engineer.DOC_FOUND and outcome.verdicts[-1].evidence == "все 3 позиций отмечены"
    asked = models.text(2)  # the checker's first call: the sheets are there, and the points about them
    assert "Листы документации, 2 из 2:" in asked and asked.count("data:image/png;base64") == 5
    assert "5. Листы читаются" in asked and "4. По документации можно изготовить каждую деталь" in asked
    back = models.text(3)  # what the engineer hears: which point about the drawings was refused
    assert "По документации можно изготовить каждую деталь" in back and "замер 4" in back
    for rule in ("Прямоугольная деталь без чертежа — это норма", "Назови лист и что именно не так"):
        assert rule in engineer.CHECKER_PROMPT


async def test_a_part_nobody_can_find_on_the_drawings_fails_the_work_without_asking_a_model() -> None:
    models = Models(call_of("run_model", script="v"), FINISH, verdict(*["yes"] * 5), FINISH, verdict(*["yes"] * 5))
    lost = drawn(not_shown=["3 Полка"])
    outcome = await engineer.design(models, CONTRACT, Worker(lost), {}, SKILLS, max_reviews=1, pages=sheets_of)
    assert not outcome.accepted
    found = outcome.verdicts[-1]
    assert (found.point, found.met, found.evidence) == (engineer.DOC_FOUND, "no", "не видны: 3 Полка")
    told = json.loads(engineer.facts(lost))["drawings"]  # and the engineer saw it after the run, before finishing
    assert told["positions_not_visible_on_any_view"] == ["3 Полка"]
    assert told["sheets"] == ["Сборочный чертёж — Общий вид — 1:10"] and told["parts_with_own_drawing"] == ["2 Полка"]


async def test_drawings_that_could_not_be_made_are_a_failure_not_a_silence() -> None:
    models = Models(call_of("run_model", script="v"), FINISH, verdict("yes", "yes"))
    broken = drawn(error="ValueError: the views do not fit a sheet even at 1:100")
    outcome = await engineer.design(models, CONTRACT, Worker(broken), {}, SKILLS, max_reviews=0, pages=sheets_of)
    assert not outcome.accepted
    assert (outcome.verdicts[-1].point, outcome.verdicts[-1].met) == (engineer.DOC_MADE, "no")
    assert json.loads(engineer.facts(broken))["drawings"] == {"error": broken.paper.error}
    assert len(outcome.verdicts) == 6  # no sheets, so no points about them were put to the checker


async def test_the_engineer_may_look_at_its_own_sheets_before_finishing() -> None:
    models = Models(call_of("run_model", script="v"), call_of("see_drawings"), FINISH, verdict(*["yes"] * 5))
    outcome = await engineer.design(models, CONTRACT, Worker(drawn()), {}, SKILLS, pages=sheets_of)
    assert outcome.accepted and outcome.rounds == 1  # looking is not a run
    after = models.calls[2][1]
    assert after[-2]["content"] == "Листов: 2. Они в следующем сообщении."
    assert json.dumps(after[-1], ensure_ascii=False).count("data:image/png;base64") == 2
    for rule in ("Каждая позиция должна быть видна хотя бы на одном виде", "Фасады не показаны", "bought=True"):
        assert rule in engineer.ENGINEER_PROMPT
    nothing = Models(call_of("see_drawings"), call_of("run_model", script="v"), FINISH, verdict("yes", "yes"))
    await engineer.design(nothing, CONTRACT, Worker(), {}, SKILLS, pages=sheets_of)
    assert nothing.calls[1][1][-1]["content"] == "Листов нет."


def test_the_norms_the_engineer_reads_name_their_sources() -> None:
    by_name = {skill.name: skill for skill in skills.all_skills()}
    furniture, drawings = by_name["furniture-norms"].body, by_name["drawing-norms"].body
    for source in ("ГОСТ 13025.1-85", "ГОСТ 16371-2014", "ГОСТ 19882", "ГОСТ IEC 60335-2-31-2014"):
        assert source in furniture
    for label in ("**НОРМА**", "**ПРОИЗВОДИТЕЛЬ**", "**ПРАКТИКА**", "**РАСЧЁТ**"):
        assert label in furniture
    assert "850–900 мм" in furniture and "не более 5 мм на 1 м" in furniture
    for source in ("ГОСТ 2.307-2011", "ГОСТ 2.109, п. 2.1 а", "ГОСТ 2.305-2008", "ГОСТ 2.316-2008", "п. 4.13"):
        assert source in drawings
    assert "furniture-norms" in by_name["cabinet-sheet-goods"].body  # craft defers to the norms, not to memory
    assert "850" not in by_name["cabinet-sheet-goods"].body


async def test_a_verdict_with_no_points_is_asked_for_again_and_never_read_as_agreement() -> None:
    empty = call_of("verdict", points=[])
    models = Models(empty, verdict("yes", "no"))
    verdicts = await engineer.check(models, CONTRACT, ran(), [b"png"], {})
    assert [v.met for v in verdicts[:2]] == ["yes", "no"]
    assert "нет ни одного пункта. Ответь по всем 2 пунктам" in models.text(1)
    silent = Models(empty, empty)
    verdicts = await engineer.check(silent, CONTRACT, ran(), [b"png"], {})
    assert [v.met for v in verdicts[:2]] == ["unclear", "unclear"] and len(silent.calls) == 2
    assert engineer.CHECKER_TOKENS >= 12000  # thirteen points and six sheets did not fit a third of this


async def test_only_the_latest_run_stays_in_the_conversation() -> None:
    models = Models(call_of("run_model", script="one"), call_of("see_drawings"), call_of("run_model", script="two"),
                    FINISH, verdict(*["yes"] * 5))  # fmt: skip
    first, second = drawn(), drawn()
    first.overall_mm = {"x": 111.0, "y": 111.0, "z": 111.0}
    outcome = await engineer.design(models, CONTRACT, Worker(first, second), {}, SKILLS, pages=sheets_of)
    assert outcome.accepted and outcome.script == "two"
    before = json.dumps(models.calls[2][1], ensure_ascii=False)  # the call after the first run and its sheets
    assert "111.0" in before and before.count("data:image/png;base64") == 5
    after = json.dumps(models.calls[3][1], ensure_ascii=False)  # the call after the second run
    assert "111.0" not in after and after.count("data:image/png;base64") == 3  # only the second run's pictures
    assert after.count(engineer.OUTDATED) == 3  # the first run's measurements, pictures and sheets
    assert "400.0" in after


def test_what_the_engineer_writes_for_the_person_is_in_lunas_voice_without_coordinates() -> None:
    """A sketch came back with «Я сделал» and «у стены y=0» (2026-12-08): the person reads it as Luna."""
    for rule in ("о себе в женском роде", "Координат и осей там нет", "«у ближней стены»"):
        assert rule in engineer.ENGINEER_PROMPT
