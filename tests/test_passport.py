"""The passport sheet: the same facts as the strict set, told for someone who is not an engineer."""

from pathlib import Path
from typing import Any

from PIL import Image
from pypdf import PdfReader

from lunagpt.cad import buying, passport


def view(look: str, size: tuple[float, float], title: str, dims: list[dict[str, Any]]) -> dict[str, Any]:
    outer: list[list[float]] = [[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]]
    fill = {"color": [0.45, 0.5, 0.3], "outer": outer, "holes": []}
    return {
        "look": look, "title": title, "size": list(size), "visible": [[*outer, [0, 0]]], "hidden": [],
        "dims": dims,
        "labels": [], "marks": [{"position": 1, "at": [8, 450]}], "whole": True, "fills": [fill],
    }  # fmt: skip


def line(position: int, name: str, material: str, color: tuple[float, float, float], **more: Any) -> dict[str, Any]:
    base = {
        "position": position, "name": name, "material": material, "color": list(color), "quantity": 2,
        "size_mm": [2000.0, 396.0, 16.0], "bought": False, "drawn": False, "outline": "rectangle",
    }  # fmt: skip
    return {**base, **more}


DRAWING: dict[str, Any] = {
    "sheets": [
        {
            "title": "Общий вид",
            "views": [
                view("front", (1200, 2000), "Вид спереди", [
                    {"a": [0, 0], "b": [1200, 0], "side": "below", "row": 0, "value": 1200.0},
                    {"a": [0, 0], "b": [0, 2000], "side": "left", "row": 0, "value": 2000.0},
                ]),
                view("left", (416, 2000), "Вид сбоку", [
                    {"a": [0, 0], "b": [416, 0], "side": "below", "row": 0, "value": 416.0}
                ]),
            ],
        }
    ],
    "specification": [
        line(1, "Боковина", "ЛДСП 16 мм", (0.82, 0.71, 0.55)),
        line(2, "Полка", "ЛДСП 16 мм", (0.82, 0.71, 0.55)),
        line(3, "Дверь", "ЛДСП 16 мм", (0.45, 0.5, 0.3)),
        line(4, "Задняя стенка", "ХДФ 4 мм", (0.93, 0.93, 0.9)),
        line(5, "Ножка", "пластик", (0.1, 0.1, 0.1), bought=True, quantity=4),
    ],
    "items": [{"name": "Петля накладная", "quantity": 4, "note": "число уточнить"}],
    "requirements": [],
    "details": [],
}  # fmt: skip
SMALL: dict[str, Any] = {  # a bedside cabinet: big enough on one sheet with its lists under it
    **DRAWING,
    "sheets": [
        {
            "title": "Общий вид",
            "views": [
                view("front", (600, 700), "Вид спереди", [
                    {"a": [0, 0], "b": [600, 0], "side": "below", "row": 0, "value": 600.0},
                    {"a": [0, 0], "b": [0, 700], "side": "left", "row": 0, "value": 700.0},
                ]),
                view("left", (400, 700), "Вид сбоку", [
                    {"a": [0, 0], "b": [400, 0], "side": "below", "row": 0, "value": 400.0}
                ]),
            ],
        }
    ],
}  # fmt: skip
INFO = passport.Info(
    title="Шкаф для книг", facts=["1200 × 2000 × 416 мм", "Полок: 8, между ними 365 мм"], author="Автор",
    date="05.12.2026",
    notes=[
        "Полка 576 мм под «книги» прогнётся: для плиты 16 мм предел около 560 мм. Добавьте перегородку.",
        "Вещь высокая: прикрепите её к стене, чтобы не опрокинулась. Это совет, а не норма.",
    ],
)  # fmt: skip


def picture(path: Path, shade: int = 170) -> Path:
    Image.new("RGB", (300, 300), (200, 190, shade)).save(path)
    return path


def pages_of(path: Path) -> list[str]:
    """The words of every page, with wrapped lines joined: a warning is found wherever it broke."""
    return [" ".join(page.extract_text().split()) for page in PdfReader(str(path)).pages]


def test_materials_are_listed_once_per_colour_with_what_is_made_of_them() -> None:
    listed = passport.materials(DRAWING)
    assert [(m["name"], m["parts"]) for m in listed] == [
        ("ЛДСП 16 мм", ["боковина", "полка"]), ("ЛДСП 16 мм", ["дверь"]), ("ХДФ 4 мм", ["задняя стенка"]),
    ]  # fmt: skip
    assert listed[0]["color"] != listed[1]["color"]  # the same board in two colours is two lines
    assert buying.bought(DRAWING) == ["Ножка — 4 шт.", "Петля накладная — 4 шт. (число уточнить)"]
    assert passport.letters(DRAWING) == {1: "А", 2: "Б", 3: "В", 4: "Г"}  # what is bought gets no letter


def test_the_passport_shows_the_piece_then_its_sizes_and_inside_then_the_cut_list(tmp_path: Path) -> None:
    shots = [picture(tmp_path / "show.png"), picture(tmp_path / "show_open.png", shade=90)]
    pages = passport.album(tmp_path / "passport.pdf", SMALL, INFO, shots)
    assert [page["title"] for page in pages] == ["Как это выглядит", "Размеры и что внутри", "Детали для распила"]
    assert pages[1]["scale"] == "1:10"
    reader = PdfReader(str(tmp_path / "passport.pdf"))
    assert [round(float(v) / 72 * 25.4) for v in reader.pages[0].mediabox[2:]] == [297, 210]  # landscape A4
    assert len(reader.pages[0].images) == 2  # the piece as it stands and as it is used
    look, sizes, cut = pages_of(tmp_path / "passport.pdf")
    for expected in ("Шкаф для книг", "Как это выглядит", "Что это", "Полок: 8", "Материалы", "— дверь", "Лист 1 из 3"):
        assert expected in look, expected
    assert "визуализация модели, а не фотография" in look
    for expected in (
        "Размеры и что внутри", "Вид спереди", "Вид сбоку", "700", "400", "Детали", "Боковина — 2 шт.",
        "Что купить", "Петля накладная — 4 шт.", "Обратите внимание", "Добавьте перегородку.",
        "Это совет, а не норма.", "1:10", "Перед распилом сверьте размеры на месте", "Лист 2 из 3",
    ):  # fmt: skip
        assert expected in sizes, expected
    for expected in ("Детали для распила", "Длина", "Толщина", "Задняя стенка", "ХДФ 4 мм", "Что купить", "Ножка"):
        assert expected in cut, expected
    assert "без припуска" in cut and "Лист 3 из 3" in cut
    for jargon in ("Сборочный чертёж", "Разраб.", "Н. контр.", "Утв.", "БЧ", "Размеры для справок", "Поз."):
        assert all(jargon not in text for text in (look, sizes, cut)), jargon


def test_every_warning_is_printed_whole_however_many_there_are(tmp_path: Path) -> None:
    many = passport.Info(
        title="Шкаф", notes=[f"Предупреждение номер {n}: проверьте это место заранее." for n in range(1, 7)]
    )
    passport.album(tmp_path / "passport.pdf", SMALL, many, None)
    every = " ".join(pages_of(tmp_path / "passport.pdf"))  # under the views, or on a sheet of their own
    assert all(f"номер {n}" in every for n in range(1, 7))


def test_a_passport_without_pictures_or_warnings_still_goes_out(tmp_path: Path) -> None:
    pages = passport.album(tmp_path / "passport.pdf", SMALL, passport.Info(title="Полка"), None)
    assert [page["title"] for page in pages] == ["Размеры и что внутри", "Детали для распила"]
    text = pages_of(tmp_path / "passport.pdf")[0]
    assert "Обратите внимание" not in text and "Лист 1 из 2" in text


def test_a_long_cut_list_runs_onto_more_sheets(tmp_path: Path) -> None:
    long = dict(SMALL, specification=[line(n, f"Деталь {n}", "ЛДСП 16 мм", (0.8, 0.7, 0.5)) for n in range(1, 41)])
    pages = passport.album(tmp_path / "passport.pdf", long, passport.Info(title="Кухня"), None)
    assert [page["title"] for page in pages].count("Детали для распила") == 3
    texts = pages_of(tmp_path / "passport.pdf")
    last = max(n for n, page in enumerate(pages) if page["title"] == "Детали для распила")
    assert "Деталь 40" in texts[last]


def test_a_big_piece_gets_its_views_alone_and_its_lists_on_a_sheet_of_their_own(tmp_path: Path) -> None:
    """The owner's hallway stood at 1:75 and a workbench at 1:100 under their lists, 2026-12-07."""
    pages = passport.album(tmp_path / "passport.pdf", DRAWING, INFO, None)
    titles = [page["title"] for page in pages]
    assert titles == ["Размеры", "Детали для распила", passport.LISTS_TITLE] and pages[0]["scale"] == "1:20"
    sizes, cut, lists = pages_of(tmp_path / "passport.pdf")
    assert "Вид спереди" in sizes and "2000" in sizes and "Обратите внимание" not in sizes
    assert "Буквы деталей — как в таблице «Детали для распила»." in sizes and f"«{passport.LISTS_TITLE}»" in sizes
    for expected in ("Что купить", "Петля накладная — 4 шт.", "Внимание", "Добавьте перегородку.", "Лист 3 из 3"):
        assert expected in lists, expected
    steps = passport.Info(title="Шкаф", notes=INFO.notes, steps=["Собрать корпус."])
    pages = passport.album(tmp_path / "passport.pdf", DRAWING, steps, None)
    assert [page["title"] for page in pages] == ["Размеры", "Детали для распила", "Как собрать"]
    assert "на листе «Как собрать»" in pages_of(tmp_path / "passport.pdf")[0]


def test_sizes_that_overlap_on_one_side_do_not_share_a_line() -> None:
    from lunagpt.cad import eskd

    dims = [
        {"a": [0, 0], "b": [0, 900], "side": "left", "row": 0, "value": 900.0},
        {"a": [0, 150], "b": [0, 500], "side": "left", "row": 0, "value": 350.0},
        {"a": [0, 500], "b": [0, 900], "side": "left", "row": 0, "value": 400.0},
    ]
    eskd.order_rows(dims)
    assert [d["row"] for d in dims] == [1, 0, 0]  # the chain nearer the outline, the overall size outside it


def test_a_size_given_on_one_view_is_not_repeated_on_the_next(tmp_path: Path) -> None:
    again = dict(DRAWING)
    back = view("back", (1200, 2000), "Вид сзади", [
        {"a": [0, 0], "b": [1200, 0], "side": "below", "row": 0, "value": 1200.0},
        {"a": [0, 0], "b": [0, 2000], "side": "left", "row": 0, "value": 2000.0},
    ])  # fmt: skip
    again["sheets"] = [{"title": "Общий вид", "views": [*DRAWING["sheets"][0]["views"], back]}]
    passport.album(tmp_path / "passport.pdf", again, passport.Info(title="Шкаф"), None)
    sizes = pages_of(tmp_path / "passport.pdf")[0]
    assert sizes.count("1200") == 1 and sizes.count("2000") == 1 and "Вид сзади" in sizes


def test_the_steps_get_a_sheet_of_their_own_with_what_to_buy_beside_them(tmp_path: Path) -> None:
    steps = ["1. Закажи распил по таблице.", "2. Собери корпус на конфирматы.", "Повесь двери и выставь зазоры."]
    info = passport.Info(title="Шкаф", steps=steps, notes=["Прикрепите к стене."])
    pages = passport.album(tmp_path / "passport.pdf", DRAWING, info, None)
    assert [page["title"] for page in pages][-1] == "Как собрать"
    text = pages_of(tmp_path / "passport.pdf")[-1]
    wanted = ["Как собрать", "По шагам", "1.", "Закажи распил по таблице.", "3.", "Повесь двери", "Что купить"]
    wanted += ["Петля накладная — 4 шт.", "Внимание", "Прикрепите к стене.", "Лист 3 из 3"]
    for expected in wanted:
        assert expected in text, expected
    assert "1. 1." not in text  # a step that came numbered is not numbered twice


def test_the_steps_follow_what_the_piece_is_made_of() -> None:
    from lunagpt.cad import carcass
    from lunagpt.cad.carcass import Carcass

    shelves = carcass.assembly(
        carcass.boards(Carcass(title="Стеллаж", width=800, height=1000, depth=300, shelves=3)), 1000
    )
    assert any("полкодержатели" in s for s in shelves) and not any("петл" in s for s in shelves)
    assert not any("к стене" in s for s in shelves)
    tall = Carcass(title="Шкаф", width=800, height=2000, depth=400, doors=2, shelves=4)
    told = carcass.assembly(carcass.boards(tall), tall.height)
    assert any("петли" in s for s in told) and any("ручки" in s for s in told) and "к стене" in told[-1]
    drawers = Carcass(title="Комод", width=800, height=900, depth=450, drawers=4)
    assert any("направляющие" in s for s in carcass.assembly(carcass.boards(drawers), 900))


def test_views_too_big_to_stand_four_in_a_row_take_a_sheet_each_rather_than_shrink(tmp_path: Path) -> None:
    width = [{"a": [0, 0], "b": [6000, 0], "side": "below", "row": 0, "value": 6000.0}]
    looks = ("front", "back", "top", "left")
    rows = [view(look, (6000, 2100), f"Ряд {n}", width) for n, look in enumerate(looks, start=1)]
    wide = {**DRAWING, "sheets": [{"title": "Общий вид", "views": rows}]}
    pages = passport.album(tmp_path / "passport.pdf", wide, passport.Info(title="Кухня"), None)
    assert [page["title"] for page in pages] == ["Размеры"] * 4 + ["Детали для распила", passport.LISTS_TITLE]
    texts = pages_of(tmp_path / "passport.pdf")
    assert all(f"Ряд {n}" in texts[n - 1] and f"Размеры, {n} из 4" in texts[n - 1] for n in range(1, 5))
    assert pages[0]["scale"] == "1:25"  # one row a sheet rather than four at 1:100


def test_a_tall_piece_with_long_warnings_keeps_its_views_and_every_warning(tmp_path: Path) -> None:
    """The owner's hall and workbench, 2026-12-07: the warnings took the sheet and no view was left room."""
    height = [{"a": [0, 0], "b": [0, 2490], "side": "left", "row": 0, "value": 2490.0}]
    tall = {
        **DRAWING,
        "sheets": [{"title": "Общий вид", "views": [view("front", (1800, 2490), "Вид спереди", height)]}],
    }
    said = "Верхние шкафы вешают на монтажную шину или навесы в бетон или кирпич; в гипсокартон — только на закладные."
    info = passport.Info(title="Прихожая", notes=[said] * 6, steps=["Собрать корпуса.", "Повесить верхние шкафы."])
    pages = passport.album(tmp_path / "passport.pdf", tall, info, None)
    assert [page["title"] for page in pages][0] == "Размеры" and pages[-1]["title"] == "Как собрать"
    texts = pages_of(tmp_path / "passport.pdf")
    assert "Вид спереди" in texts[0] and texts[-1].count("монтажную шину") == 6
