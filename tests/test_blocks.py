"""The engineer's blocks and the hardware every piece of boards gets: planned in plain Python."""

import itertools

import pytest

from lunagpt.cad import blocks, carcass, wall
from lunagpt.cad.carcass import Board, Carcass
from lunagpt.cad.wall import Column, Tier, Wall


def _crossing(parts: list[Board]) -> list[tuple[str, str]]:
    """Pairs of box-shaped parts that share volume, not only a face."""
    out = []
    for a, b in itertools.combinations(parts, 2):
        if all(a.at[i] < b.at[i] + b.size[i] - 1e-6 and b.at[i] < a.at[i] + a.size[i] - 1e-6 for i in range(3)):
            out.append((a.name, b.name))
    return out


def test_hardware_is_counted_from_the_parts_a_piece_has() -> None:
    door_cabinet = Carcass(title="Тумба", width=800, height=850, depth=500, shelves=1, doors=2, plinth=100)
    assert dict((n, q) for n, q, _ in carcass.hardware(carcass.boards(door_cabinet))) == {
        "Конфирмат 7×50": 16,  # bottom and top 496 deep: 3 a joint, two joints each; the plinth 2 a joint
        "Заглушка для конфирмата": 16,
        "Полкодержатель": 4,
        "Петля накладная с ответной планкой": 4,  # two doors 746 high: two hinges each
        "Гвоздь или саморез 3×16 для задней стенки": 21,
    }
    chest = Carcass(title="Комод", width=900, height=850, depth=450, partitions=1, drawers=3, plinth=60)
    bought = {n: q for n, q, _ in carcass.hardware(carcass.boards(chest))}
    assert bought["Направляющие шариковые 400 мм, пара"] == 6 and "Петля накладная с ответной планкой" not in bought
    tall = Carcass(title="Шкаф", width=1000, height=2100, depth=600, shelves=1, rail=True, doors=2)
    bought = {n: q for n, q, _ in carcass.hardware(carcass.boards(tall))}
    assert bought["Петля накладная с ответной планкой"] == 10 and bought["Штангодержатель"] == 2
    named = carcass.placed(carcass.boards(door_cabinet), "Тумба 3")
    assert carcass.hardware(named, hung=1)[:-1] == carcass.hardware(carcass.boards(door_cabinet))  # names do not matter
    assert carcass.hardware(named, hung=1)[-1] == ("Навес для навесного шкафа", 2, "с монтажной шиной")


def test_a_wall_of_furniture_lists_the_slides_of_its_drawers_and_the_hangers_of_its_upper_cabinets() -> None:
    hall = Wall(
        title="Тумба", width=800, height=1800, depth=400,
        columns=[Column(share=1, tiers=[Tier(part="drawers", drawers=1), Tier(part="open", shelves=1),
                                        Tier(part="wall_cabinet", doors=2)])],
    )  # fmt: skip
    text = wall.script(hall)
    assert "item('Направляющие шариковые" in text and "item('Навес для навесного шкафа', 2" in text
    assert "60, 'оценка'" not in text  # the old fixed guess for any piece


def test_a_cabinet_block_is_the_schemes_own_cabinet_named_after_its_title() -> None:
    plan = blocks.cabinet("Тумба 1", width=600, height=720, depth=560, shelves=1, doors=1, plinth=100)
    spec = Carcass(title="Тумба 1", width=600, height=720, depth=560, shelves=1, doors=1, plinth=100)
    assert [b.size for b in plan.parts] == [b.size for b in carcass.boards(spec)]
    assert all(b.name.startswith("Тумба 1 ") for b in plan.parts) and _crossing(plan.parts) == []
    text = "\n".join(plan.lines)
    assert "'Тумба 1 дверь 1'" in text and "pose('Тумба 1 дверь 1'" in text
    assert "item('Петля накладная с ответной планкой', 2)" in text and "item('Полкодержатель', 4)" in text
    assert plan.openings == [((16.0, 0.0, 116.0), (584.0, 0.0, 116.0))] and plan.top_z == 720
    drawers = blocks.cabinet("Ящики", width=450, height=720, depth=500, drawers=3, hung=True)
    text = "\n".join(drawers.lines)
    assert "item('Направляющие шариковые 450 мм, пара', 3)" in text and "Навес для навесного шкафа" in text
    assert "pose('Ящики фасад ящика 3', shift=(0, -315, 0))" in text


def test_a_block_with_wrong_options_says_what_is_wrong_in_words_the_engineer_can_fix() -> None:
    with pytest.raises(ValueError, match="cabinet 'Тумба': width: Input should be greater than or equal to 200"):
        blocks.cabinet("Тумба", width=100, height=720, depth=560)
    with pytest.raises(ValueError, match="cabinet 'Тумба': drawers fill their section"):
        blocks.cabinet("Тумба", width=600, height=720, depth=560, drawers=2, doors=1)
    with pytest.raises(ValueError, match="does not fit a leg of 25 mm"):
        blocks.table("Стол", width=1200, depth=600, height=750, leg=25)
    with pytest.raises(ValueError, match="turn must be one of"):
        blocks.offset(blocks.table("Стол", width=1200, depth=600, height=750), (0, 0, 0), 45)


def test_a_table_frame_stands_on_its_legs_with_nothing_running_through_anything() -> None:
    plan = blocks.table("Стол", width=1200, depth=600, height=750, rail_z=150)
    names = [b.name for b in plan.parts]
    assert names.count("Стол столешница") == 1 and sum(n.startswith("Стол ножка") for n in names) == 4
    assert sum("царга" in n for n in names) == 8 and _crossing(plan.parts) == []
    top = next(b for b in plan.parts if b.kind == "worktop")
    legs = [b for b in plan.parts if "ножка" in b.name]
    assert top.at[2] + top.size[2] == 750 and all(leg.size[2] == top.at[2] for leg in legs)  # the top lies on them
    aprons = [b for b in plan.parts if b.name.startswith("Стол царга")]
    assert all(a.at[2] + a.size[2] == top.at[2] for a in aprons) and plan.knee_mm == 750 - 28 - 90
    text = "\n".join(plan.lines)
    assert "item('Уголок-стяжка для царги', 4" in text and "Шкант 8×40" in text
    steel = blocks.table("Верстак", width=1500, depth=700, height=900, material="Профиль 40×40×2")
    assert "require('Каркас сварить" in "\n".join(steel.lines) and "Уголок" not in "\n".join(steel.lines)


def test_a_block_turned_and_placed_lands_where_it_was_asked_and_says_where_its_parts_are() -> None:
    plan = blocks.cabinet("Тумба", width=600, height=720, depth=560, doors=1, handle="none")
    for turn, size in ((0, (600, 576)), (90, (576, 600)), (180, (600, 576)), (270, (576, 600))):
        shift = blocks.offset(plan, (1000, 2000, 0), turn)
        where = blocks.info(plan, shift, turn)
        assert where["box_min"] == pytest.approx([1000, 2000, 0]), turn
        assert where["box_max"] == pytest.approx([1000 + size[0], 2000 + size[1], 720]), turn
    # the second row of a galley stands against the near wall and faces +Y: its back at the wall, its door
    # toward the aisle
    shift = blocks.offset(plan, (0, 0, 0), 180)
    back, door = (next(b for b in plan.parts if b.kind == kind) for kind in ("back", "door"))
    far_corner = (back.at[0] + back.size[0], back.at[1] + back.size[1], back.at[2])
    assert blocks.moved(far_corner, shift, 180)[1] == pytest.approx(0)
    assert blocks.moved(door.at, shift, 180)[1] == pytest.approx(576)
    assert blocks.turned((0, -1, 0), 180) == pytest.approx((0, 1, 0)) and blocks.turned((0, -1, 0), 90) == (1, 0, 0)
