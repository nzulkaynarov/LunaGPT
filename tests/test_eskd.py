"""The sheets of a document set: laid out by the drawing standards, from data alone (no FreeCAD here)."""

import shutil
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from lunagpt.cad import eskd

INFO = eskd.Info(title="Тумба с полками", code="P007", author="Автор", date="05.12.26")
SQUARE = [[[0, 0], [600, 0], [600, 900], [0, 900], [0, 0]]]


def view(look: str = "front", size: tuple[float, float] = (600, 900), **more: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "look": look, "title": "", "size": list(size), "visible": SQUARE, "hidden": [], "dims": [], "labels": [],
        "marks": [], "whole": True,
    }  # fmt: skip
    return {**base, **more}


def dim(a: float, b: float, side: str = "below", row: int = 0) -> dict[str, Any]:
    along = side in ("below", "above")
    return {
        "a": [a, 0] if along else [0, a], "b": [b, 0] if along else [0, b], "side": side, "row": row,
        "value": abs(b - a),
    }  # fmt: skip


def line(position: int, name: str, drawn: bool = False, **more: Any) -> dict[str, Any]:
    base = {
        "position": position, "name": name, "material": "ЛДСП 16 мм", "size_mm": [900.0, 400.0, 16.0], "quantity": 2,
        "bought": False, "plate": True, "drawn": drawn, "outline": "other" if drawn else "rectangle",
    }  # fmt: skip
    return {**base, **more}


def drawing(**more: Any) -> dict[str, Any]:
    front = view(
        dims=[dim(0, 600), dim(0, 900, "left")],
        marks=[{"position": 1, "at": [8, 450]}, {"position": 2, "at": [300, 300]}],
    )
    base: dict[str, Any] = {
        "sheets": [{"title": "Общий вид", "views": [front, view("left", (400, 900)), view("top", (600, 400))]}],
        "specification": [line(1, "Боковина"), line(2, "Полка", drawn=True)],
        "items": [{"name": "Конфирмат 7×50", "quantity": 8, "note": ""}],
        "requirements": ["Кромки облицевать кромкой."],
        "details": [{"position": 2, "views": [view("flat", (568, 380), dims=[dim(0, 568), dim(0, 380, "left")])]}],
    }
    return {**base, **more}


def text_of(path: Path) -> list[str]:
    return [page.extract_text() for page in PdfReader(str(path)).pages]


def test_sizes_and_scales_are_written_as_a_drawing_writes_them() -> None:
    assert [eskd.number(v) for v in (600, 599.96, 236.7, 0.4)] == ["600", "600", "236,7", "0,4"]
    assert [eskd.scale_text(k) for k in (1, 1 / 20, 1 / 2.5, 2.5)] == ["1:1", "1:20", "1:2,5", "2,5:1"]


def test_the_scale_is_the_largest_standard_one_that_fits_and_never_one_between() -> None:
    k, _ = eskd.layout([view(size=(600, 900))], 175, 200, True)
    assert k == 1 / 5  # 900 mm in 200 mm of room: 1:4 would need 225, and there is no 1:4,5
    k, _ = eskd.layout([view(size=(3000, 2700))], 175, 200, True)
    assert k == 1 / 20  # 1:15 would need 200 mm of width
    assert 1 / k in eskd.REDUCE
    k, _ = eskd.layout([view(size=(30, 20))], 175, 200, True)
    assert k == 5.0  # a small thing is enlarged, by a standard scale too
    with pytest.raises(ValueError, match="do not fit"):
        eskd.layout([view(size=(900_000, 900_000))], 175, 200, True)


def test_views_of_one_thing_stand_in_projection() -> None:
    views = [view("front"), view("top", (600, 400)), view("left", (400, 900))]
    _, ((fx, fy), (tx, ty), (lx, ly)) = eskd.layout(views, 175, 220, True)
    assert tx == fx and ty < fy  # the view from above is under the main view, on the same vertical
    assert ly == fy and lx > fx  # the view from the left is to its right, on the same level
    _, ((ax, ay), (bx, by)) = eskd.layout([view("front"), view("left", (400, 900))], 175, 260, False)
    assert ay > by or bx > ax  # unrelated views are only set apart, in the order given


def test_the_overall_size_goes_outside_the_chain_whatever_rows_were_asked() -> None:
    dims = [dim(0, 600, row=0), dim(0, 200, row=1), dim(200, 600, row=1)]
    eskd.order_rows(dims)
    assert [d["row"] for d in dims] == [1, 0, 0]


def test_a_closed_chain_gets_its_longest_size_marked_as_reference() -> None:
    closed = [dim(0, 200), dim(200, 600), dim(0, 600, row=1)]
    assert eskd.mark_reference(closed)
    assert [bool(d.get("reference")) for d in closed] == [False, False, True]
    open_chain = [dim(0, 200), dim(0, 600, row=1), dim(0, 380, "left")]
    assert not eskd.mark_reference(open_chain)
    assert not any(d.get("reference") for d in open_chain)


def test_a_view_marks_only_as_many_positions_as_it_can_show_legibly() -> None:
    crowded = view(marks=[{"position": n, "at": [n * 5, n * 8]} for n in range(1, 101)])
    sides = eskd._marks(crowded, 1 / 10)
    placed = [mark["position"] for side in sides.values() for mark in side]
    assert 0 < len(placed) < 100 and placed == sorted(placed)  # the first asked are the ones kept
    mark = {"position": 1, "at": [250, 450]}  # 25 mm from the left edge on paper, 35 mm from the right
    assert eskd._marks(view(marks=[mark]), 1 / 10)["left"] == [mark]
    busy = view(dims=[dim(0, 900, "left")], marks=[mark])
    assert eskd._marks(busy, 1 / 10)["right"] == [mark]  # not through the size numbers when another side is near


def test_notes_at_one_place_do_not_lie_over_each_other() -> None:
    crowded = view(labels=[{"at": [300, 450], "text": text} for text in ("Шпиль", "(25)", "Ø8", "Арка")])
    boxes = [box for _, _, _, box in eskd.label_spots(crowded, 50, 50, 1 / 10)]
    for index, a in enumerate(boxes):
        for b in boxes[index + 1 :]:
            assert not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def test_the_set_is_an_assembly_drawing_a_specification_and_the_drawings_of_parts(tmp_path: Path) -> None:
    pages, shown = eskd.album(tmp_path / "set.pdf", drawing(), INFO)
    assert [page["document"] for page in pages] == ["Сборочный чертёж", "Спецификация", "Чертёж детали"]
    assert pages[0]["scale"].startswith("1:") and shown == {1, 2}
    first, spec, part = text_of(tmp_path / "set.pdf")
    reader = PdfReader(str(tmp_path / "set.pdf"))
    assert [round(float(v) / 72 * 25.4) for v in reader.pages[0].mediabox[2:]] == [210, 297]  # upright A4
    for expected in ("P007.000 СБ", "Тумба с полками", "Сборочный чертёж", "Разраб.", "Автор", "05.12.26", "Luna"):
        assert expected in first
    assert "1. Размеры для справок." in first and "2. Кромки облицевать кромкой." in first
    assert "покажите проект профильному специалисту" in first
    assert "600" in first and "900" in first
    for expected in ("Документация", "Детали", "Прочие изделия", "БЧ", "Боковина 900×400×16", "ЛДСП 16 мм"):
        assert expected in spec
    assert "P007.002" in spec and "Конфирмат 7×50" in spec and "Обозначение" in spec
    for expected in ("P007.002", "Полка", "ЛДСП 16 мм", "568", "380"):
        assert expected in part
    assert "Размеры для справок" not in part  # a part's own sizes are the ones to make it by


def test_a_position_no_view_had_room_or_sight_for_is_not_reported_as_shown(tmp_path: Path) -> None:
    unseen = drawing()
    unseen["sheets"][0]["views"][0]["marks"] = [{"position": 1, "at": [8, 450]}]
    _, shown = eskd.album(tmp_path / "set.pdf", unseen, INFO)
    assert shown == {1}


def test_a_sheet_the_engineer_gave_to_one_part_is_that_parts_drawing(tmp_path: Path) -> None:
    own = drawing(details=[])
    own["sheets"].append({"title": "Полка", "detail_of": 2, "views": [view(size=(568, 380), dims=[dim(0, 568)])]})
    pages, _ = eskd.album(tmp_path / "set.pdf", own, INFO)
    assert [page["document"] for page in pages] == ["Сборочный чертёж", "Спецификация", "Чертёж детали"]
    assert "P007.002" in text_of(tmp_path / "set.pdf")[2]


def test_a_long_specification_never_splits_an_entry_or_leaves_a_heading_at_the_foot() -> None:
    entries: list[list[dict[str, Any]]] = [[{"head": "Детали"}, {}]]
    entries += [[{"pos": str(n), "name": f"Деталь {n}"}, {"name": "ЛДСП 16 мм белый шагрень"}] for n in range(1, 40)]
    entries += [[{}, {"head": "Прочие изделия"}, {}], [{"pos": "40", "name": "Петля"}]]
    pages = eskd.spec_pages(entries)
    assert len(pages) > 1 and len(pages[0]) <= eskd.SPEC_ROWS_FIRST
    assert all(len(page) <= eskd.SPEC_ROWS_NEXT for page in pages[1:])
    for page in pages:
        assert "pos" in page[0] or "head" in page[0] or page[0] == {}  # no page opens on the tail of an entry
        assert "head" not in page[-1] and page[-1] != {}  # and none ends on a heading or its blank row
    assert sum(1 for page in pages for row in page if "pos" in row) == 40


def test_bought_parts_of_the_model_are_listed_to_buy_not_to_make(tmp_path: Path) -> None:
    with_handle = drawing()
    with_handle["specification"].append(line(3, "Ручка", bought=True, material="металл", size_mm=[120.0, 12.0, 10.0]))
    eskd.album(tmp_path / "set.pdf", with_handle, INFO)
    spec = text_of(tmp_path / "set.pdf")[1]
    assert spec.index("Прочие изделия") < spec.index("Ручка, металл") < spec.index("Конфирмат")
    assert "120×12×10" not in spec


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="poppler is not installed")
def test_the_pages_come_as_pictures_for_whoever_checks_by_eye(tmp_path: Path) -> None:
    eskd.album(tmp_path / "set.pdf", drawing(), INFO)
    pictures = eskd.rasterize(tmp_path / "set.pdf", tmp_path)
    assert [p.name for p in pictures] == ["page-1.png", "page-2.png", "page-3.png"]
    assert all(p.read_bytes().startswith(b"\x89PNG") for p in pictures)
    assert len(eskd.rasterize(tmp_path / "set.pdf", tmp_path, limit=2)) == 2  # old pages do not linger
