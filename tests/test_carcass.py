"""A box of boards from the sizes a person gave: the same numbers always give the same piece."""

import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from lunagpt.cad import carcass, jobs, runner
from lunagpt.cad.carcass import Carcass
from lunagpt.cad.jobs import RunJob, RunResult

SHELVING = Carcass(title="Стеллаж", width=900, height=1800, depth=300, partitions=1, shelves=4, holds="books")
CABINET = Carcass(title="Тумба", width=800, height=850, depth=500, shelves=1, doors=2, plinth=100, holds="dishes")


def by_name(spec: Carcass) -> dict[str, carcass.Board]:
    return {board.name: board for board in carcass.boards(spec)}


def test_the_boards_fill_the_sizes_asked_exactly() -> None:
    boards = by_name(SHELVING)
    assert boards["Боковина левая"].size == (16, 296, 1800) and boards["Боковина правая"].at == (884, 0, 0)
    assert boards["Дно"].size == boards["Крышка"].size == (868, 296, 16)
    assert boards["Крышка"].at == (16, 0, 1784)
    clear = carcass.section_width(SHELVING)
    assert clear == 426 and 2 * 16 + 2 * clear + 16 == 900  # sides, two sections and the partition
    assert boards["Перегородка 1"].size == (16, 296, 1768) and boards["Перегородка 1"].at == (442, 0, 16)
    gap = carcass.shelf_gap(SHELVING)
    assert 2 * 16 + 5 * gap + 4 * 16 == 1800  # top, bottom, five gaps and four shelves
    shelves = [board for name, board in boards.items() if name.startswith("Полка")]
    assert len(shelves) == 8 and all(board.size == (426, 296, 16) for board in shelves)
    assert boards["Задняя стенка"].size == (896, 4, 1796) and boards["Задняя стенка"].at[1] == 296  # depth 300 in all


def test_doors_and_a_plinth_change_only_what_they_must() -> None:
    boards = by_name(CABINET)
    assert boards["Дно"].at == (16, 0, 100) and boards["Боковина левая"].size == (16, 496, 850)  # sides to the floor
    assert boards["Цоколь"].size == (768, 16, 100) and boards["Цоколь"].at == (16, 50, 0)
    assert boards["Полка 1"].size == (768, 476, 16) and boards["Полка 1"].at[1] == 20  # short of the doors
    left, right = boards["Дверь 1"], boards["Дверь 2"]
    assert left.size == (397, 16, 746) and left.at == (2, -16, 102)
    assert right.at[0] - (left.at[0] + left.size[0]) == 2 and right.at[0] + right.size[0] == 798  # 2 mm gaps
    assert left.kind == "door" and boards["Задняя стенка"].material == "ХДФ 4 мм"
    # Doors hang in a pair that opens from the middle; each has a handle by its opening edge, near the top
    # of a low door, standing off its face.
    assert (left.hinge, right.hinge) == ("left", "right")
    grip_left, grip_right = boards["Ручка 1"], boards["Ручка 2"]
    assert grip_left.size == (12, 26, 160) and grip_left.material == "металл" and grip_left.kind == "handle"
    assert grip_left.at == (2 + 397 - 45 - 12, -42, 102 + 746 - 45 - 160) and grip_right.at[0] == 401 + 45
    tall = by_name(CABINET.model_copy(update={"height": 2000}))
    assert tall["Ручка 1"].at[2] == 920  # a tall door is pulled at hand height: the handle's middle at 1000


def test_the_piece_is_told_in_a_few_lines_and_shown_with_its_doors_open() -> None:
    said = [
        "800 × 516 × 850 мм (ширина × глубина × высота)",
        "Полок: 1, между ними 351 мм",
        "Дверей: 2",
        "Цоколь 100 мм",
    ]
    assert carcass.facts(CABINET) == said
    sections = "Секций: 2, каждая 426 мм шириной"
    assert carcass.facts(SHELVING)[:2] == ["90 × 30 × 180 см (ширина × глубина × высота)", sections]
    text = carcass.script(CABINET)
    for pose in (
        "pose('Дверь 1', (2, -16, 0), (0, 0, 1), -112)", "pose('Ручка 1', (2, -16, 0), (0, 0, 1), -112)",
        "pose('Дверь 2', (798, -16, 0), (0, 0, 1), 112)", "pose('Ручка 2', (798, -16, 0), (0, 0, 1), 112)",
    ):  # fmt: skip
        assert pose in text, pose
    assert "pose(" not in carcass.script(SHELVING)
    oak = CABINET.model_copy(update={"material": "ЛДСП 16 мм, дуб", "door_material": "МДФ 16 мм, олива"})
    doors = [b.material for b in carcass.boards(oak) if b.kind == "door"]
    assert doors == ["МДФ 16 мм, олива"] * 2 and by_name(oak)["Дно"].material == "ЛДСП 16 мм, дуб"


def test_sizes_that_cannot_be_built_are_refused_with_the_reason() -> None:
    with pytest.raises(ValueError, match="too small"):
        carcass.boards(Carcass(title="Тесно", width=300, height=400, depth=200, partitions=3))
    with pytest.raises(ValidationError):
        Carcass(title="Огромный", width=9000, height=1800, depth=300)


def test_a_shelf_that_would_sag_is_named_with_its_limit_and_what_to_do() -> None:
    assert carcass.shelf_limit(SHELVING) == 560 and carcass.shelf_limit(CABINET) == 700  # books and dishes on 16 mm
    assert carcass.shelf_limit(SHELVING.model_copy(update={"board": 18.0})) == 630
    assert carcass.shelf_limit(SHELVING.model_copy(update={"board": 30.0})) is None  # no modulus given: no claim
    assert [a.kind for a in carcass.advice(SHELVING)] == ["practice"]  # 426 mm of books holds; it is tall
    wide = SHELVING.model_copy(update={"partitions": 0})
    sag = carcass.advice(wide)[0]
    assert sag.kind == "calculation" and "868 мм" in sag.text and "около 560 мм" in sag.text
    assert "Добавьте перегородку" in sag.text and "ГОСТ 16371-2014" in sag.source


def test_what_goes_against_a_norm_is_said_with_the_norm() -> None:
    cramped = SHELVING.model_copy(update={"shelves": 12, "height": 1900})
    norm = next(a for a in carcass.advice(cramped) if a.kind == "norm")
    assert "Для книг норма — от 180 до 390 мм" in norm.text and norm.source == "ГОСТ 13025.1-85, п. 5"
    deep = SHELVING.model_copy(update={"depth": 600})
    assert any("от 140 до 440 мм" in a.text for a in carcass.advice(deep))
    assert [a.kind for a in carcass.advice(CABINET)] == ["calculation"]  # 768 mm of dishes is over the 700 limit
    narrow = CABINET.model_copy(update={"width": 600})
    assert carcass.advice(narrow) == []  # nothing to say about a low cabinet with a short shelf of dishes
    fix = carcass.advice(SHELVING)[-1]
    assert "прикрепите её к стене" in fix.text and "Это совет, а не норма" in fix.text and fix.source == "практика"


def test_the_script_is_the_boards_and_the_sheets_a_maker_needs() -> None:
    text = carcass.script(CABINET)
    assert carcass.script(CABINET) == text  # the same numbers, the same piece
    assert text.count("show(Part.makeBox(") == len(carcass.boards(CABINET)) == 11
    assert text.count("bought=True") == 2  # the handles are bought, not made
    assert "show(Part.makeBox(397, 16, 746, App.Vector(2, -16, 102)), 'Дверь 1'" in text
    for line in (
        "sheet('Общий вид')", "view('front', title='Вид спереди')", "dim((0, 0, 0), (800, 0, 0))",
        "dim((0, 0, 0), (0, 0, 850), side='left')", "dim((0, -16, 0), (0, 500, 0))",
        "view('front', hide=['Дверь', 'Ручка', 'Фасад', 'Столешница'], title='Внутри, двери сняты')",
        "dim((800, 0, 0), (800, 0, 100), side='right')", "item('Петля накладная', 4, 'число уточнить')",
        "item('Конфирмат 7×50', 12, 'оценка')", "item('Полкодержатель', 4)", "view('left', title='Вид сбоку')",
        "require('Кромки деталей из плиты облицевать кромкой.')",
        "require('Предельные отклонения габаритных размеров ±4 мм.')",
    ):  # fmt: skip
        assert line in text, line
    open_shelving = carcass.script(SHELVING)
    assert "hide=" not in open_shelving and "Петля" not in open_shelving and "sheet('Внутри')" not in open_shelving
    assert "side='above'" not in open_shelving and open_shelving.count("side='right'") == 4
    assert "dim((16, 0, 0), (442, 0, 0))" in open_shelving and "dim((458, 0, 0), (884, 0, 0))" in open_shelving


async def test_a_piece_is_built_from_sizes_through_the_queue_with_its_facts_and_warnings(tmp_path: Path) -> None:
    async def worker() -> None:  # stands in for the CAD worker: takes the job, answers it
        while (job := jobs.claim(tmp_path)) is None:
            await asyncio.sleep(0.01)
        assert isinstance(job, RunJob)
        seen.append(job)
        jobs.finish(tmp_path, RunResult(job=job.id, ok=True))

    seen: list[RunJob] = []
    answered = asyncio.create_task(worker())
    result, notes = await runner.build_piece(tmp_path, SHELVING, author="Автор", code="P003")
    await answered
    (job,) = seen
    assert result.ok and job.title == "Стеллаж" and job.author == "Автор" and job.code == "P003"
    assert job.script == carcass.script(SHELVING) and job.facts == carcass.facts(SHELVING)
    assert job.notes == [note.text for note in notes] and "прикрепите её к стене" in job.notes[-1]


CHEST = Carcass(title="Комод", width=900, height=850, depth=450, partitions=1, drawers=3, plinth=60)
WARDROBE = Carcass(title="Шкаф", width=1000, height=2100, depth=600, shelves=1, rail=True, doors=2, holds="clothes")
KITCHEN = Carcass(title="Тумба", width=600, height=822, depth=560, drawers=3, plinth=100, worktop=38)


def test_drawers_are_boxes_on_slides_under_fronts_laid_over_the_body() -> None:
    boards = by_name(CHEST)
    assert carcass.slide_length(CHEST) == 400  # 446 mm of body: the longest slide that fits is 400
    clear = carcass.section_width(CHEST)
    assert clear == 426
    bottom = boards["Дно ящика 1"]
    assert bottom.size == (426 - 26, 400, 4) and bottom.at[0] == 16 + 13  # 13 mm for the slide at each side
    sides = [b for b in carcass.boards(CHEST) if b.name == "Бок ящика 1"]
    assert len(sides) == 2 and sides[1].at[0] + sides[1].size[0] == 16 + 13 + 400
    slot = (850 - 60 - 32) / 3
    assert bottom.at[2] == 60 + 16 + 20 and boards["Бок ящика 1"].size[2] == slot - 40 - 4
    fronts = [b for b in carcass.boards(CHEST) if b.kind == "front"]
    assert len(fronts) == 6 and fronts[0].at == (2, -16, 62)
    assert fronts[0].at[0] + fronts[0].size[0] == 450 - 1  # to the partition's middle, less half a gap
    assert fronts[3].at[0] == 450 + 1 and fronts[3].at[0] + fronts[3].size[0] == 898
    handles = [b for b in carcass.boards(CHEST) if b.kind == "handle"]
    assert len(handles) == 6 and handles[0].size == (160, 26, 12)  # lying across the front
    groups = {b.group for b in carcass.boards(CHEST) if b.group}
    assert groups == {f"Ящик {n}" for n in range(1, 7)}
    text = carcass.script(CHEST)
    # The top drawer of each section is pulled out: its bottom, sides, walls, front and handle, each name once.
    assert text.count("pose(") == 2 * 5 and text.count("pose('Бок ящика 3', shift=(0, -280, 0))") == 1
    assert (
        "pose('Фасад ящика 3', shift=(0, -280, 0))" in text and "item('Направляющие шариковые 400 мм, пара', 6)" in text
    )
    assert "view('front', hide=['Дверь', 'Ручка', 'Фасад', 'Столешница'], title='Внутри, фасады сняты')" in text
    assert "Ящиков: 6, на направляющих 400 мм" in carcass.facts(CHEST)
    said = [a.text for a in carcass.advice(CHEST)]
    assert any("Сверьте с паспортом купленных направляющих" in text for text in said)


def test_a_rail_hangs_under_the_hat_shelf_at_the_heights_the_norm_allows() -> None:
    (shelf,) = [b for b in carcass.boards(WARDROBE) if b.name.startswith("Полка")]
    assert shelf.at[2] == 2100 - 16 - 300 - 16  # 300 mm of clear room for hats over it
    assert carcass.rod_top(WARDROBE) == 1768 - 60  # 60 mm under the shelf: the norm asks at least 50
    (rod,) = [b for b in carcass.boards(WARDROBE) if b.kind == "rail"]
    assert rod.rod and rod.name == "Штанга Ø25 × 966 мм" and rod.at[1] == (596 - 25) / 2  # halfway back
    assert carcass.advice(WARDROBE)[0].text.endswith("Это совет, а не норма.")  # a hat shelf is not overloaded
    low = WARDROBE.model_copy(update={"height": 1300, "shelves": 0})
    said = [a.text for a in carcass.advice(low)]
    assert any("только для короткой одежды" in text for text in said)
    shallow = WARDROBE.model_copy(update={"depth": 450})
    assert any("плечики встанут косо" in a.text for a in carcass.advice(shallow))
    tall = WARDROBE.model_copy(update={"height": 2500})
    assert carcass.rod_top(tall) == 1900  # no higher than a hand reaches, by the norm
    text = carcass.script(WARDROBE)
    assert "Part.makeCylinder(12.5, 966, App.Vector(17, 298, 1695.5), App.Vector(1, 0, 0))" in text
    assert "'Штанга Ø25 × 966 мм'" in text and "bought=True" in text and "item('Штангодержатель', 2)" in text
    assert "Штанга для одежды на высоте 1708 мм, над ней полка" in carcass.facts(WARDROBE)


def test_a_worktop_lies_over_the_fronts_and_its_height_is_checked() -> None:
    (top,) = [b for b in carcass.boards(KITCHEN) if b.kind == "worktop"]
    assert top.size == (600, 596, 38) and top.at == (0, -36, 822)  # 20 mm in front of the drawer fronts
    assert carcass.facts(KITCHEN)[0] == "600 × 596 × 860 мм (ширина × глубина × высота)"
    assert not any("столешницы" in a.text for a in carcass.advice(KITCHEN))  # 860 is within 850-900
    high = KITCHEN.model_copy(update={"height": 900})
    assert any("Для кухни норма — от 850 до 900 мм" in a.text for a in carcass.advice(high))
    assert "dim((0, 0, 0), (0, 0, 860), side='left')" in carcass.script(KITCHEN)


def test_fronts_of_different_kinds_are_not_mixed_in_one_section() -> None:
    with pytest.raises(ValidationError, match="drawers fill their section"):
        Carcass(title="Нельзя", width=800, height=800, depth=400, drawers=2, doors=2)
    with pytest.raises(ValidationError, match="at most one shelf"):
        Carcass(title="Нельзя", width=800, height=2000, depth=600, rail=True, shelves=3)
    with pytest.raises(ValueError, match="too shallow"):
        carcass.boards(Carcass(title="Мелко", width=600, height=800, depth=200, drawers=2))
