"""The passport sheet: the same facts as the strict set, told for someone who is not an engineer."""

from pathlib import Path
from typing import Any

from PIL import Image
from pypdf import PdfReader

from lunagpt.cad import passport

SQUARE = [[[0, 0], [1200, 0], [1200, 2000], [0, 2000], [0, 0]]]


def view(look: str, size: tuple[float, float], title: str, dims: list[dict[str, Any]]) -> dict[str, Any]:
    fill = {"color": [0.45, 0.5, 0.3], "outer": [[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]], "holes": []}
    return {
        "look": look, "title": title, "size": list(size), "visible": SQUARE, "hidden": [], "dims": dims,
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
INFO = passport.Info(
    title="Шкаф для книг", size="1200 × 2000 × 416 мм", author="Автор", date="05.12.2026",
    notes=["Полка 576 мм под «книги» прогнётся: для плиты 16 мм предел около 560 мм. Добавьте перегородку."],
)  # fmt: skip


def test_materials_are_listed_once_per_colour_with_what_is_made_of_them() -> None:
    listed = passport.materials(DRAWING)
    assert [(m["name"], m["parts"]) for m in listed] == [
        ("ЛДСП 16 мм", ["боковина", "полка"]), ("ЛДСП 16 мм", ["дверь"]), ("ХДФ 4 мм", ["задняя стенка"]),
    ]  # fmt: skip
    assert listed[0]["color"] != listed[1]["color"]  # the same board in two colours is two lines
    assert passport.shopping(DRAWING) == ["Ножка — 4 шт.", "Петля накладная — 4 шт. (число уточнить)"]


def test_the_first_sheet_tells_the_piece_in_plain_words(tmp_path: Path) -> None:
    picture = tmp_path / "show.png"
    Image.new("RGBA", (200, 300), (0, 0, 0, 0)).save(picture)
    pages = passport.album(tmp_path / "passport.pdf", DRAWING, INFO, picture)
    assert pages == [{"document": "Паспорт", "title": "Общий вид", "scale": "1:20"}]
    reader = PdfReader(str(tmp_path / "passport.pdf"))
    assert [round(float(v) / 72 * 25.4) for v in reader.pages[0].mediabox[2:]] == [297, 210]  # landscape A4
    text = reader.pages[0].extract_text()
    for expected in (
        "Шкаф для книг", "1200 × 2000 × 416 мм", "Вид спереди", "Вид сбоку", "Материалы", "ЛДСП 16 мм", "— дверь",
        "Что купить", "Петля накладная — 4 шт.", "Обратите внимание", "Добавьте перегородку.", "Лист 1 из 1",
        "1:20", "Перед распилом сверьте размеры на месте", "2000", "416",
    ):  # fmt: skip
        assert expected in text, expected
    for jargon in ("Сборочный чертёж", "Разраб.", "Н. контр.", "Утв.", "БЧ", "СБ", "Размеры для справок", "Поз."):
        assert jargon not in text, jargon


def test_a_sheet_without_a_picture_or_warnings_still_goes_out(tmp_path: Path) -> None:
    plain = passport.Info(title="Полка", size="600 × 300 × 200 мм")
    passport.album(tmp_path / "passport.pdf", DRAWING, plain, None)
    text = PdfReader(str(tmp_path / "passport.pdf")).pages[0].extract_text()
    assert "Обратите внимание" not in text and "Материалы" in text
