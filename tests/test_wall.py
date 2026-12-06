"""A wall of furniture from zones and tiers, and a photo's reading turned into one."""

import pytest

from lunagpt.cad import photo, wall
from lunagpt.cad.wall import Column, Tier, Wall

HALL = Wall(
    title="Прихожая", width=2600, height=2600, depth=420, bench=True, fronts="frame", handle="knob",
    columns=[
        Column(share=0.33, tiers=[Tier(part="open"), Tier(part="niche"), Tier(part="wall_cabinet", doors=2)]),
        Column(share=0.4, tiers=[Tier(part="base_cabinet", doors=2), Tier(part="niche", back="slats", hooks=4),
                                 Tier(part="wall_cabinet", doors=2)]),
        Column(share=0.27, tiers=[Tier(part="base_cabinet", doors=1), Tier(part="niche"),
                                  Tier(part="wall_cabinet", doors=1)]),
    ],
)  # fmt: skip
READING = {
    "is_furniture": True, "what": "прихожая со скамьёй", "bench_seat": True, "fronts": "frame", "handles": "knob",
    "columns": [
        {"width_share": 0.38, "tiers": [{"part": "open_niche", "height_share": 0.2},
                                        {"part": "open_niche", "height_share": 0.5},
                                        {"part": "wall_cabinet", "height_share": 0.3, "doors": 2}]},
        {"width_share": 0.62, "tiers": [{"part": "drawers", "height_share": 0.2, "doors": 3},
                                        {"part": "open_niche", "height_share": 0.45, "hooks": 4, "back": "slats"},
                                        {"part": "wall_cabinet", "height_share": 0.3, "doors": 3}]},
    ],
    "colors": {"body": "#a8a08c", "fronts": "#a8a08c", "seat": "#b98a55", "handles": "#c9a56a"},
    "color_names": {"body": "серо-бежевый", "fronts": "серо-бежевый", "seat": "дуб"},
    "not_furniture": ["зеркало", "куртка"],
}  # fmt: skip


def test_columns_follow_the_photo_and_rows_follow_the_norms() -> None:
    assert wall.widths(HALL) == [858, 1040, 702] and sum(wall.widths(HALL)) == 2600
    assert wall.upper_bottom(HALL) == 1950 and wall.seat_top(HALL) == 460
    for column in HALL.columns:  # every column's rows line up: the seat, then the niche, then the cabinets
        assert wall.bands(HALL, column) == [(0, 430), (460, 1950), (1950, 2590)]
    low = HALL.model_copy(update={"height": 2100})
    assert wall.upper_bottom(low) == 2090 - 300  # never less than 300 mm of cabinet
    with pytest.raises(ValueError, match="narrower than 250"):
        wall.widths(HALL.model_copy(update={"width": 700}))


def test_the_parts_of_a_hall() -> None:
    boards = wall.boards(HALL)
    names = [b.name for b in boards]
    assert names.count("Стойка") == 6  # two under the open seat; niches side by side share one upright
    assert names.count("Крючок") == 4 and names.count("Сиденье") == 1
    seat = next(b for b in boards if b.name == "Сиденье")
    assert seat.size == (2600, 420 + 22 + 20, 30) and seat.at[2] == 430  # over the fronts and their frames
    hooks = [b for b in boards if b.kind == "hook"]
    assert all(h.at[2] + h.size[2] <= 1900 for h in hooks)  # ГОСТ 13025.1-85, п. 2.3
    slats = [b for b in boards if b.kind == "slat"]
    assert len(slats) == 23 and all(b.size == (30, 12, 1490) for b in slats)
    knobs = [b for b in boards if b.kind == "handle"]
    assert len(knobs) == 8 and all(b.knob for b in knobs)
    frames = [b for b in boards if b.kind == "frame"]
    assert len(frames) == 8 * 4
    uppers = [b for b in boards if b.name.startswith("Верхний шкаф") and "боковина" in b.name]
    assert {b.at[1] for b in uppers} == {420 - 350}  # wall cabinets stand back against the wall
    text = wall.script(HALL)
    assert "pose('Верхний шкаф 1 дверь 1'," in text and "pose('Верхний шкаф 2 дверь 1'," in text
    assert "view('front', hide=['дверь', 'ручка', 'фасад', 'рамка'], title='Внутри, двери сняты')" in text
    assert (
        "dim((0, 0, 0), (2600, 0, 0), row=1)" in text and "dim((2600, 0, 460), (2600, 0, 1950), side='right')" in text
    )
    said = [note.text for note in wall.advice(HALL)]
    assert any("монтажную шину" in note for note in said) and any("делают в цехе на станке" in note for note in said)
    assert wall.facts(HALL)[:2] == ["2600 × 2590 × 420 мм, 3 зоны по ширине", "Дверей 8, крючков 4"]


def test_a_reading_becomes_a_wall_fitted_to_the_place() -> None:
    built = photo.wall_of(READING, 2400, 2700, 450)
    assert built.title == "Прихожая со скамьёй" and built.bench and built.fronts == "frame" and built.handle == "knob"
    assert [t.part for t in built.columns[0].tiers] == ["open", "niche", "wall_cabinet"]  # open under the seat
    assert built.columns[1].tiers[0].drawers == 3  # counted as doors by the model: three drawers
    assert built.color == pytest.approx((168 / 255, 160 / 255, 140 / 255))
    assert built.material == "ЛДСП 16 мм, серо-бежевый" and built.not_built == ["зеркало", "куртка"]
    assert built.width == 2400 and wall.boards(built)
    lines = photo.told(built)
    assert lines[0] == "1. Снизу вверх: открыто → открытая ниша → верхний шкаф (дверей 2)"
    assert "рейки" in lines[1] and "крючков 4" in lines[1]
    assert lines[2] == "Скамья с сиденьем, фасады с рамкой, кнобы" and lines[3] == "Не строю: зеркало, куртка"
    with pytest.raises(ValueError):
        photo.wall_of({**READING, "is_furniture": False}, 2400, 2700, 450)
    with pytest.raises(ValueError):
        photo.wall_of({**READING, "columns": []}, 2400, 2700, 450)


def test_a_models_answer_is_read_whether_its_arguments_are_text_or_not() -> None:
    call = {"function": {"name": "reading", "arguments": '{"what": "шкаф"}'}}
    assert photo.reading_of({"tool_calls": [call]}) == {"what": "шкаф"}
    with pytest.raises(ValueError):
        photo.reading_of({"content": "не вижу"})
    messages, tools = photo.request("QUJD", "image/png")
    assert messages[0]["content"][1]["image_url"]["url"] == "data:image/png;base64,QUJD"
    assert tools[0]["function"]["name"] == "reading"


def test_a_cabinet_seen_without_doors_is_an_open_niche() -> None:
    reading = {**READING, "columns": [{"width_share": 1, "tiers": [
        {"part": "base_cabinet", "height_share": 0.2, "doors": 2},
        {"part": "hanging", "height_share": 0.5, "hooks": 4, "back": "slats"},
        {"part": "wall_cabinet", "height_share": 0.3, "doors": 2},
    ]}]}  # fmt: skip
    built = photo.wall_of(reading, 1200, 2600, 450)
    assert [t.part for t in built.columns[0].tiers] == ["base_cabinet", "niche", "wall_cabinet"]
    assert built.columns[0].tiers[1].hooks == 4


def test_a_wide_cabinet_is_split_so_no_shelf_sags() -> None:
    wide = Wall(title="Стена", width=1700, height=2600, depth=450,
                columns=[Column(tiers=[Tier(part="base_cabinet", doors=3, shelves=1), Tier(part="niche"),
                                       Tier(part="wall_cabinet", doors=3)])])  # fmt: skip
    modules = [spec for spec, _ in wall.layout(wide) if spec is not None]
    assert all(spec.partitions >= 1 for spec in modules)
    assert not any("прогнётся" in note.text for note in wall.advice(wide))
