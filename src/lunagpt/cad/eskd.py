"""Sheets laid out by the drawing standards (ЕСКД), from the data fc_drawing.py took off the model.

What a maker is handed is one PDF of A4 sheets holding three kinds of document:

- the assembly drawing: the engineer's views with their sizes, every part marked with its position;
- the specification: one line per position with its quantity; a plain rectangle or disc has its sizes
  here and no drawing of its own;
- a drawing of every part that is not a plain rectangle or disc.

Every number below that comes from a standard names its clause. The interstate editions are used (they
are the ones in force outside Russia); the texts were read on 2026-12-05. Where the standards leave a
choice, the choice is said to be ours. What is knowingly not done: limit deviations on sizes
(ГОСТ 2.307-2011, п. 4.14) are whatever the engineer writes into the requirements, the designation is
our own numbering and not a ГОСТ 2.201 code, and nobody signs the title block.
"""

import math
import os
import subprocess  # noqa: S404 - runs poppler's pdftoppm on a file this module wrote
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from lunagpt.cad.buying import number as number
from lunagpt.cad.fonts import BOLD, FONT, LOGO_DEFAULT, LOGO_FILE, _fonts

# ГОСТ 2.301-68, п. 4: A4 is 210 x 297. ГОСТ 2.104-2006, п. 5.3: on A4 the title block runs along the
# short side, so an A4 drawing is always upright.
SHEET_W, SHEET_H = 210.0, 297.0
# ГОСТ 2.104-2006, форма 1: the frame is 20 mm from the left edge and 5 mm from the others.
FRAME_LEFT, FRAME_OTHER = 20.0, 5.0
FIELD_W = SHEET_W - FRAME_LEFT - FRAME_OTHER  # 185: also the width of every title block
FORM_1, FORM_2, FORM_2A = 55.0, 40.0, 15.0  # heights of the title blocks, ГОСТ 2.104-2006
# ГОСТ 2.302-68, п. 2: the only scales a drawing may use. Enlargement is tried for small things only.
ENLARGE = (5.0, 4.0, 2.5, 2.0)
REDUCE = (1.0, 2.0, 2.5, 4.0, 5.0, 10.0, 15.0, 20.0, 25.0, 40.0, 50.0, 75.0, 100.0)
SMALL_MM = 60.0  # a view smaller than this at 1:1 may be enlarged
# ГОСТ 2.303-68: the main line is 0,5-1,4 mm (п. 5), a thin one a third to a half of it, and no line
# on a small sheet is thinner than 0,2 mm (п. 6). Hidden outlines are dashes of 2-8 mm, 1-2 mm apart.
MAIN, THIN = 0.5, 0.2
DASH = (3.0, 1.5)
# ГОСТ 2.304-81, п. 2.2: letter heights come from the row 2,5; 3,5; 5; 7; 10. The height is that of a
# capital. п. 2.1 lets a machine-made document use a computer font; DejaVu Sans is ours, drawn narrower
# to come nearer the drawing letters.
H_SMALL, H_TEXT, H_NAME, H_CODE = 2.5, 3.5, 5.0, 7.0
CAP = 0.729  # the height of a DejaVu capital in ems
NARROW = 0.8
# ГОСТ 2.307-2011, п. 5.11: a size line is at least 10 mm from the outline and 7 mm from the next one.
# п. 5.10: extension lines pass the arrows by 1-5 mm. Рисунок 25: an arrow is at least 2,5 mm long with
# an angle of about 20 degrees. п. 5.22: where arrows have no room in a chain, strokes at 45 degrees.
DIM_FIRST, DIM_STEP, DIM_PAST = 10.0, 7.0, 2.0
ARROW, ARROW_HALF = 3.0, math.tan(math.radians(10)) * 3.0
ARROWS_NEED = 7.0
# ГОСТ 2.109-73, п. 3.2: position numbers stand on the shelves of leaders, outside the outline, in a
# column or a row, in letters one or two sizes larger than the size numbers.
MARK_PITCH, MARK_ROOM, MARK_ROW = 6.5, 13.0, 9.0
BUSY_SIDE = 30.0  # how much further a side with sizes counts when a position number picks its side
GAP = 6.0  # between views; ours
# ГОСТ 2.106-96, приложение А: the columns of a specification and its 15 mm head; rows of at least 8 mm.
SPEC_COLUMNS = (6.0, 6.0, 8.0, 70.0, 63.0, 10.0, 22.0)
SPEC_HEAD, SPEC_ROW = 15.0, 8.0
SPEC_ROWS_FIRST, SPEC_ROWS_NEXT = 28, 31
RASTER_DPI = 110
ASK_A_SPECIALIST = "Перед изготовлением покажите проект профильному специалисту."


@dataclass(frozen=True)
class Info:
    """What the title blocks say."""

    title: str
    code: str = "ПР"  # our own number of the piece; documents are numbered from it
    author: str = ""
    date: str = ""  # ДД.ММ.ГГ


def scale_text(k: float) -> str:
    """ГОСТ 2.302-68, п. 5: written as 1:2, 2:1."""
    if k >= 1:
        return f"{number(k)}:1"
    return f"1:{number(1 / k)}"


def _width(text: str, h: float, bold: bool = False, narrow: float = NARROW) -> float:
    _fonts()
    return float(pdfmetrics.stringWidth(text, BOLD if bold else FONT, h / CAP)) * narrow


def _put(
    c: Canvas,
    text: str,
    x: float,
    y: float,
    h: float,
    anchor: str = "start",
    angle: float = 0.0,
    bold: bool = False,
    narrow: float = NARROW,
) -> None:
    """Text with its baseline at x, y; `h` is the height of its capitals in mm."""
    width = _width(text, h, bold, narrow)
    shift = {"start": 0.0, "middle": -width / 2, "end": -width}[anchor]
    c.saveState()
    c.translate(x, y)
    c.rotate(angle)
    line = c.beginText()
    line.setFont(BOLD if bold else FONT, h / CAP)
    line.setHorizScale(narrow * 100)
    line.setTextOrigin(shift, 0)
    line.textOut(text)
    c.drawText(line)
    c.restoreState()


def _fit(
    c: Canvas,
    text: str,
    x: float,
    y: float,
    w: float,
    h_box: float,
    heights: tuple[float, ...],
    anchor: str = "middle",
    bold: bool = False,
) -> None:
    """Text centred in a cell at the largest standard height that fits, squeezed before it is cut."""
    if not text:
        return
    for h in heights:
        for narrow in (NARROW, 0.7, 0.6, 0.5):
            if _width(text, h, bold, narrow) <= w - 0.8 and h <= h_box - 1.2:
                at = {"start": x + 0.8, "middle": x + w / 2, "end": x + w - 0.8}[anchor]
                _put(c, text, at, y + (h_box - h) / 2, h, anchor, bold=bold, narrow=narrow)
                return
    h = heights[-1]
    while text and _width(text + "…", h, bold, 0.6) > w - 1.6:
        text = text[:-1]
    _put(c, text + "…", x + 0.8, y + (h_box - h) / 2, h, narrow=0.6, bold=bold)


def _wrap(text: str, h: float, width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            trial = f"{line} {word}".strip()
            if line and _width(trial, h) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
    return lines


def _line(c: Canvas, x1: float, y1: float, x2: float, y2: float, width: float = THIN) -> None:
    c.setLineWidth(width)
    c.line(x1, y1, x2, y2)


def _logo(c: Canvas, x: float, y: float, w: float, h: float) -> None:
    """Luna's mark in the cell for the organisation: her picture in a circle and her name."""
    radius = h / 2 - 2.0
    name_w = _width("Luna", H_NAME, bold=True)
    left = x + (w - 2 * radius - 2.5 - name_w) / 2
    middle = y + h / 2
    picture = Path(os.environ.get(LOGO_FILE, LOGO_DEFAULT))
    if picture.is_file():
        c.saveState()
        clip = c.beginPath()
        clip.circle(left + radius, middle, radius)
        c.clipPath(clip, stroke=0, fill=0)
        c.drawImage(ImageReader(str(picture)), left, middle - radius, 2 * radius, 2 * radius)
        c.restoreState()
    else:
        c.circle(left + radius, middle, radius * 0.8, stroke=1, fill=0)
    _put(c, "Luna", left + 2 * radius + 2.5, middle - H_NAME / 2, H_NAME, bold=True)


def _frame(c: Canvas) -> None:
    c.setLineWidth(MAIN)
    c.rect(FRAME_LEFT, FRAME_OTHER, FIELD_W, SHEET_H - 2 * FRAME_OTHER)


LEFT_COLUMNS = (7.0, 10.0, 23.0, 15.0, 10.0)  # Изм., Лист, № докум., Подп., Дата: 65 mm
LEFT_HEAD = ("Изм.", "Лист", "№ докум.", "Подп.", "Дата")


def _left_block(c: Canvas, x: float, y: float, roles: tuple[str, ...], changes: int, info: Info) -> None:
    """The left 65 mm of a title block: role rows at the bottom, the head of the change table above
    them, the change rows on top. The line between «Изм.» and «Лист» stops at the head row."""
    rows = len(roles) + 1 + changes
    head_y = y + 5 * len(roles)
    for row in range(1, rows):
        thick = row in (len(roles), len(roles) + 1)
        _line(c, x, y + 5 * row, x + 65, y + 5 * row, MAIN if thick else THIN)
    at = x
    for index, width in enumerate(LEFT_COLUMNS):
        _fit(c, LEFT_HEAD[index], at, head_y, width, 5, (H_SMALL,))
        at += width
        if index == 0:
            _line(c, at, head_y, at, y + 5 * rows, MAIN)
        elif index < 4:
            _line(c, at, y, at, y + 5 * rows, MAIN)
    for index, role in enumerate(roles):
        row_y = head_y - 5 * (index + 1)
        _fit(c, role, x, row_y, 17, 5, (H_SMALL,), "start")
        if role == "Разраб.":
            _fit(c, info.author, x + 17, row_y, 23, 5, (H_SMALL,), "start")
            _fit(c, info.date, x + 55, row_y, 10, 5, (H_SMALL,))


def _form_1(
    c: Canvas, info: Info, name: str, kind: str, code: str, material: str, scale: str, sheet: int, of: int
) -> None:
    """ГОСТ 2.104-2006, форма 1: the title block of a drawing's first sheet, 185 x 55."""
    x, y = FRAME_LEFT, FRAME_OTHER
    c.setLineWidth(MAIN)
    c.rect(x, y, FIELD_W, FORM_1)
    _left_block(c, x, y, ("Разраб.", "Пров.", "Т. контр.", "", "Н. контр.", "Утв."), 4, info)
    _line(c, x + 65, y, x + 65, y + 55, MAIN)
    _line(c, x + 65, y + 40, x + 185, y + 40, MAIN)  # under графа 2, the designation
    _line(c, x + 65, y + 15, x + 185, y + 15, MAIN)  # over графа 3 (material) and графа 9 (organisation)
    _line(c, x + 135, y, x + 135, y + 40, MAIN)
    _line(c, x + 135, y + 35, x + 185, y + 35, MAIN)
    _line(c, x + 135, y + 20, x + 185, y + 20, MAIN)
    _line(c, x + 150, y + 20, x + 150, y + 40, MAIN)
    _line(c, x + 167, y + 20, x + 167, y + 40, MAIN)
    _line(c, x + 140, y + 20, x + 140, y + 35)
    _line(c, x + 145, y + 20, x + 145, y + 35)
    _line(c, x + 155, y + 15, x + 155, y + 20, MAIN)
    for caption, at, width in (("Лит.", 135, 15), ("Масса", 150, 17), ("Масштаб", 167, 18)):
        _fit(c, caption, x + at, y + 35, width, 5, (H_SMALL,))
    _fit(c, code, x + 65, y + 40, 120, 15, (H_CODE, H_NAME, H_TEXT))
    title = _wrap(name, H_NAME, 66)[:2] if _width(name, H_NAME) > 66 else [name]
    top = y + 40 - (25 - (len(title) * 7 + (6 if kind else 0))) / 2
    for index, line in enumerate(title):
        _fit(c, line, x + 65, top - 7 * (index + 1), 70, 7, (H_NAME, H_TEXT, H_SMALL))
    _fit(c, kind, x + 65, top - 7 * len(title) - 6, 70, 6, (H_TEXT, H_SMALL))
    _fit(c, material, x + 65, y, 70, 15, (H_NAME, H_TEXT, H_SMALL))
    _fit(c, scale, x + 167, y + 20, 18, 15, (H_NAME, H_TEXT))
    # ГОСТ 2.104-2006, п. 6.1: a one-sheet document leaves the sheet number empty.
    _fit(c, "Лист" if of == 1 else f"Лист {sheet}", x + 135, y + 15, 20, 5, (H_SMALL,), "start")
    _fit(c, f"Листов {of}", x + 155, y + 15, 30, 5, (H_SMALL,), "start")
    _logo(c, x + 135, y, 50, 15)


def _form_2(c: Canvas, info: Info, name: str, code: str, sheet: int, of: int) -> None:
    """ГОСТ 2.104-2006, форма 2: the title block of a text document's first sheet, 185 x 40."""
    x, y = FRAME_LEFT, FRAME_OTHER
    c.setLineWidth(MAIN)
    c.rect(x, y, FIELD_W, FORM_2)
    _left_block(c, x, y, ("Разраб.", "Пров.", "", "Н. контр.", "Утв."), 2, info)
    _line(c, x + 65, y, x + 65, y + 40, MAIN)
    _line(c, x + 65, y + 25, x + 185, y + 25, MAIN)
    _line(c, x + 135, y, x + 135, y + 25, MAIN)
    _line(c, x + 135, y + 20, x + 185, y + 20, MAIN)
    _line(c, x + 135, y + 15, x + 185, y + 15, MAIN)
    _line(c, x + 150, y + 15, x + 150, y + 25, MAIN)
    _line(c, x + 165, y + 15, x + 165, y + 25, MAIN)
    _line(c, x + 140, y + 15, x + 140, y + 20)
    _line(c, x + 145, y + 15, x + 145, y + 20)
    for caption, at, width in (("Лит.", 135, 15), ("Лист", 150, 15), ("Листов", 165, 20)):
        _fit(c, caption, x + at, y + 20, width, 5, (H_SMALL,))
    _fit(c, "" if of == 1 else str(sheet), x + 150, y + 15, 15, 5, (H_SMALL,))
    _fit(c, str(of), x + 165, y + 15, 20, 5, (H_SMALL,))
    _fit(c, code, x + 65, y + 25, 120, 15, (H_CODE, H_NAME, H_TEXT))
    lines = _wrap(name, H_NAME, 66)[:3]
    top = y + 25 - (25 - len(lines) * 7) / 2
    for index, line in enumerate(lines):
        _fit(c, line, x + 65, top - 7 * (index + 1), 70, 7, (H_NAME, H_TEXT, H_SMALL))
    _logo(c, x + 135, y, 50, 15)


def _form_2a(c: Canvas, info: Info, code: str, sheet: int) -> None:
    """ГОСТ 2.104-2006, форма 2а: the title block of every following sheet, 185 x 15."""
    x, y = FRAME_LEFT, FRAME_OTHER
    c.setLineWidth(MAIN)
    c.rect(x, y, FIELD_W, FORM_2A)
    _left_block(c, x, y, (), 2, info)
    _line(c, x + 65, y, x + 65, y + 15, MAIN)
    _line(c, x + 175, y, x + 175, y + 15, MAIN)
    _line(c, x + 175, y + 8, x + 185, y + 8, MAIN)
    _fit(c, "Лист", x + 175, y + 8, 10, 7, (H_SMALL,))
    _fit(c, str(sheet), x + 175, y, 10, 8, (H_TEXT,))
    _fit(c, code, x + 65, y, 110, 15, (H_CODE, H_NAME, H_TEXT))


def _arrow(c: Canvas, x: float, y: float, ux: float, uy: float) -> None:
    """A filled arrow with its tip at x, y, pointing along (ux, uy)."""
    bx, by = x - ux * ARROW, y - uy * ARROW
    path = c.beginPath()
    path.moveTo(x, y)
    path.lineTo(bx - uy * ARROW_HALF, by + ux * ARROW_HALF)
    path.lineTo(bx + uy * ARROW_HALF, by - ux * ARROW_HALF)
    path.close()
    c.drawPath(path, stroke=0, fill=1)


def mark_reference(dims: list[dict[str, Any]]) -> bool:
    """ГОСТ 2.307-2011, п. 4.13: sizes may not close a chain unless one of them is given for reference.
    Where the sizes of a view close one, the longest in it is marked, as п. 4.3 says, with a star.
    Returns whether any was."""
    any_marked = False
    for sides in (("below", "above"), ("left", "right")):
        axis = 0 if sides[0] == "below" else 1
        group = sorted((d for d in dims if d["side"] in sides), key=lambda d: float(d["value"]))
        joined: dict[float, float] = {}

        def root(stop: float, joined: dict[float, float] = joined) -> float:
            while joined.setdefault(stop, stop) != stop:
                stop = joined[stop]
            return stop

        for dim in group:
            a, b = root(round(dim["a"][axis], 1)), root(round(dim["b"][axis], 1))
            if a == b:
                dim["reference"] = True
                any_marked = True
            else:
                joined[a] = b
    return any_marked


def _rows(view: dict[str, Any]) -> dict[str, int]:
    rows = {"below": 0, "above": 0, "left": 0, "right": 0}
    for dim in view["dims"]:
        if dim["side"] in rows:
            rows[dim["side"]] = max(rows[dim["side"]], int(dim["row"]) + 1)
    return rows


def _marks(view: dict[str, Any], k: float) -> dict[str, list[dict[str, Any]]]:
    """Which side of the view each position number goes to: the column on the nearer side, then the row
    above the view, then the other column. A view marks only as many positions as it has room to mark
    legibly, in the order given; the rest must be shown on another view."""
    width, height = view["size"][0] * k, view["size"][1] * k
    column = max(3, int(height / MARK_PITCH) + 1)
    row = max(1, int(width / MARK_ROW))
    sides: dict[str, list[dict[str, Any]]] = {"left": [], "right": [], "top": []}
    rows = _rows(view)
    busy = {"left": rows["left"] > 0, "right": rows["right"] > 0, "top": rows["above"] > 0}
    for mark in view["marks"]:
        x, y = mark["at"][0] * k, mark["at"][1] * k
        # The nearest side, with a side that carries sizes counted as further away: a short leader
        # reads best, and one that runs through size lines reads worst.
        reach = {"left": x, "right": width - x, "top": height - y}
        rooms = {"left": column, "right": column, "top": row}
        for side in sorted(reach, key=lambda side: reach[side] + (BUSY_SIDE if busy[side] else 0.0)):
            if len(sides[side]) < rooms[side]:
                sides[side].append(mark)
                break
    return sides


def _pads(view: dict[str, Any], k: float) -> dict[str, float]:
    """The room a view needs around its line work for sizes, position numbers and its title."""
    rows, marks = _rows(view), _marks(view, k)
    pads = {side: (DIM_FIRST + DIM_STEP * (count - 1) + 5.0 if count else 2.0) for side, count in rows.items()}
    pads["left"] += MARK_ROOM if marks["left"] else 0.0
    pads["right"] += MARK_ROOM if marks["right"] else 0.0
    pads["above"] += MARK_ROW if marks["top"] else 0.0
    if any(d["side"] == "along" for d in view["dims"]) or view["labels"]:
        pads = {side: max(pad, 12.0) for side, pad in pads.items()}
    pads["above"] += 8.0 if view.get("title") else 0.0
    return pads


def _grid(views: list[dict[str, Any]], related: bool) -> list[list[tuple[int, int]]]:
    """Ways to arrange the views, as (row, column) for each. Views of one thing stand in projection
    (ГОСТ 2.305-2008, п. 4.3: the view from above goes under the main one, the view from the left to its
    right, the view from the right to its left); unrelated views are stacked or set two abreast."""
    looks = [view["look"] for view in views]
    if (
        related
        and "front" in looks
        and len(set(looks)) == len(looks)
        and set(looks) <= {"front", "top", "left", "right"}
    ):
        column = {"right": 0, "front": 1, "top": 1, "left": 2}
        return [[(1 if look == "top" else 0, column[look]) for look in looks]]
    stacked = [(index, 0) for index in range(len(views))]
    abreast = [(index // 2, index % 2) for index in range(len(views))]
    return [stacked, abreast] if len(views) > 1 else [stacked]


def layout(
    views: list[dict[str, Any]], room_w: float, room_h: float, related: bool
) -> tuple[float, list[tuple[float, float]]]:
    """The largest standard scale at which the views fit the room, and where each view's line work
    starts, from the room's bottom left corner."""
    largest = max(max(view["size"]) for view in views)
    scales = [*(ENLARGE if largest < SMALL_MM else ()), *(1 / n for n in REDUCE)]
    for k in scales:
        for cells in _grid(views, related):
            pads = [_pads(view, k) for view in views]
            columns = max(cell[1] for cell in cells) + 1
            rows = max(cell[0] for cell in cells) + 1
            left = [
                max((p["left"] for p, cell in zip(pads, cells, strict=True) if cell[1] == col), default=0.0)
                for col in range(columns)
            ]
            below = [
                max((p["below"] for p, cell in zip(pads, cells, strict=True) if cell[0] == row), default=0.0)
                for row in range(rows)
            ]
            wide = [
                max(
                    (
                        v["size"][0] * k + p["right"]
                        for v, p, cell in zip(views, pads, cells, strict=True)
                        if cell[1] == col
                    ),
                    default=0.0,
                )
                for col in range(columns)
            ]
            tall = [
                max(
                    (
                        v["size"][1] * k + p["above"]
                        for v, p, cell in zip(views, pads, cells, strict=True)
                        if cell[0] == row
                    ),
                    default=0.0,
                )
                for row in range(rows)
            ]
            total_w = sum(left) + sum(wide) + GAP * (columns - 1)
            total_h = sum(below) + sum(tall) + GAP * (rows - 1)
            if total_w > room_w or total_h > room_h:
                continue
            x0, top = (room_w - total_w) / 2, room_h - (room_h - total_h) / 2
            column_x = [x0 + sum(left[: col + 1]) + sum(wide[:col]) + GAP * col for col in range(columns)]
            row_y = [top - sum(tall[: row + 1]) - sum(below[:row]) - GAP * row for row in range(rows)]
            return k, [(column_x[col], row_y[row]) for row, col in cells]
    raise ValueError("the views do not fit a sheet even at 1:100")


def _dimension(
    c: Canvas, dim: dict[str, Any], x0: float, y0: float, k: float, size: tuple[float, float], chained: bool, edge: str
) -> None:
    """One size: extension lines from the two points, the size line with its arrows, the number above
    its middle (ГОСТ 2.307-2011, п. 5.24), to the left of an upright line and reading upwards (п. 5.27)."""
    ax, ay = x0 + dim["a"][0] * k, y0 + dim["a"][1] * k
    bx, by = x0 + dim["b"][0] * k, y0 + dim["b"][1] * k
    width, height = size
    off = DIM_FIRST + DIM_STEP * dim["row"]
    side = dim["side"]
    if side in ("below", "above"):
        ux, uy = 1.0, 0.0
        qx, qy = 0.0, (y0 - off if side == "below" else y0 + height + off)
    elif side in ("left", "right"):
        ux, uy = 0.0, 1.0
        qx, qy = (x0 - off if side == "left" else x0 + width + off), 0.0
    else:
        length = math.hypot(bx - ax, by - ay) or 1.0
        ux, uy = (bx - ax) / length, (by - ay) / length
        nx, ny = -uy, ux
        if (
            (ax + bx) / 2 + nx - (x0 + width / 2) < 0
            and nx != 0
            or ((ay + by) / 2 + ny - (y0 + height / 2) < 0 and nx == 0)
        ):
            nx, ny = -nx, -ny
        qx, qy = ax + nx * 8.0, ay + ny * 8.0
    # The feet of the two points on the size line.
    ta, tb = (ax - qx) * ux + (ay - qy) * uy, (bx - qx) * ux + (by - qy) * uy
    if side in ("below", "above"):
        fa, fb = (ax, qy), (bx, qy)
    elif side in ("left", "right"):
        fa, fb = (qx, ay), (qx, by)
    else:
        fa, fb = (qx + ux * ta, qy + uy * ta), (qx + ux * tb, qy + uy * tb)
    if ta > tb:
        fa, fb, (ax, ay), (bx, by) = fb, fa, (bx, by), (ax, ay)
    c.setLineWidth(THIN)
    for (px, py), (fx, fy) in (((ax, ay), fa), ((bx, by), fb)):
        reach = math.hypot(fx - px, fy - py) or 1.0
        c.line(px, py, fx + (fx - px) / reach * DIM_PAST, fy + (fy - py) / reach * DIM_PAST)
    length = math.hypot(fb[0] - fa[0], fb[1] - fa[1])
    text = number(dim["value"]) + ("*" if dim.get("reference") else "")
    text_w = _width(text, H_SMALL)
    if length >= ARROWS_NEED:
        c.line(fa[0], fa[1], fb[0], fb[1])
        _arrow(c, fa[0], fa[1], -ux, -uy)
        _arrow(c, fb[0], fb[1], ux, uy)
    elif chained:  # п. 5.22: strokes at 45 degrees where arrows have no room in a chain
        c.line(fa[0], fa[1], fb[0], fb[1])
        for fx, fy in (fa, fb):
            c.line(fx - (ux - uy) * 1.2, fy - (uy + ux) * 1.2, fx + (ux - uy) * 1.2, fy + (uy + ux) * 1.2)
    else:  # п. 5.21: the line is carried past the extension lines and the arrows stand outside
        c.line(fa[0] - ux * 5, fa[1] - uy * 5, fb[0] + ux * 5, fb[1] + uy * 5)
        _arrow(c, fa[0], fa[1], ux, uy)
        _arrow(c, fb[0], fb[1], -ux, -uy)
    angle = math.degrees(math.atan2(uy, ux))
    mx, my = (fa[0] + fb[0]) / 2, (fa[1] + fb[1]) / 2
    lift = 0.9
    if text_w > length - 1.0:
        if edge == "end":  # п. 5.30: no room, so the number goes on the continuation of the line
            c.line(fb[0], fb[1], fb[0] + ux * (text_w + 7), fb[1] + uy * (text_w + 7))
            mx, my = fb[0] + ux * (text_w / 2 + 6), fb[1] + uy * (text_w / 2 + 6)
        elif edge == "start":
            c.line(fa[0], fa[1], fa[0] - ux * (text_w + 7), fa[1] - uy * (text_w + 7))
            mx, my = fa[0] - ux * (text_w / 2 + 6), fa[1] - uy * (text_w / 2 + 6)
        else:  # п. 5.26: numbers in a tight run are set in turns at two levels
            lift = 0.9 + (H_SMALL + 0.9) * (dim.get("turn", 0) % 2)
    nx, ny = -uy, ux
    # п. 5.31: no line may cross a size number, so whatever passes here is broken off under it.
    c.saveState()
    c.translate(mx + nx * lift, my + ny * lift)
    c.rotate(angle)
    c.setFillColorRGB(1, 1, 1)
    c.rect(-text_w / 2 - 0.4, -0.3, text_w + 0.8, H_SMALL + 0.6, stroke=0, fill=1)
    c.restoreState()
    _put(c, text, mx + nx * lift, my + ny * lift, H_SMALL, "middle", angle)


def _span(dim: dict[str, Any], axis: int) -> tuple[float, float]:
    ends = sorted((float(dim["a"][axis]), float(dim["b"][axis])))
    return ends[0], ends[1]


def _apart(one: dict[str, Any], other: dict[str, Any], axis: int) -> bool:
    """Whether two sizes on one side can stand on one line: they meet at most at an end."""
    (a0, a1), (b0, b1) = _span(one, axis), _span(other, axis)
    return a1 <= b0 + 0.5 or b1 <= a0 + 0.5


def order_rows(dims: list[dict[str, Any]]) -> None:
    """ГОСТ 2.307-2011, п. 5.12: size and extension lines should not cross, so on each side the run of
    shorter sizes stands nearer the outline and the overall size outermost, whatever rows were asked."""
    for side in ("below", "above", "left", "right"):
        axis = 1 if side in ("left", "right") else 0
        asked: dict[int, list[dict[str, Any]]] = {}
        for dim in dims:
            if dim["side"] == side:
                asked.setdefault(int(dim["row"]), []).append(dim)
        # Sizes asked for one row that overlap cannot share it (a workbench's 900 and 350 stood on one
        # line, their numbers on top of each other): each goes to the first run of that row it clears.
        runs: list[list[dict[str, Any]]] = []
        for _row, wanted in sorted(asked.items()):
            mine: list[list[dict[str, Any]]] = []
            for dim in sorted(wanted, key=lambda d: _span(d, axis)):
                free = next((run for run in mine if all(_apart(dim, other, axis) for other in run)), None)
                if free is None:
                    mine.append([dim])
                else:
                    free.append(dim)
            runs += mine
        ordered = sorted(runs, key=lambda run: (max(float(d["value"]) for d in run), -len(run)))
        for row, run in enumerate(ordered):
            for dim in run:
                dim["row"] = row


def _dimensions(c: Canvas, view: dict[str, Any], x0: float, y0: float, k: float) -> None:
    size = (view["size"][0] * k, view["size"][1] * k)
    runs: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for dim in view["dims"]:
        runs.setdefault((dim["side"], int(dim["row"])), []).append(dim)
    for (side, _row), run in runs.items():
        axis = 1 if side in ("left", "right") else 0
        run.sort(key=lambda d: min(d["a"][axis], d["b"][axis]))
        for index, dim in enumerate(run):
            dim["turn"] = index
            edge = "end" if index == len(run) - 1 else ("start" if index == 0 else "middle")
            _dimension(c, dim, x0, y0, k, size, len(run) > 1, edge if side != "along" else "end")


def _uncross(pairs: list[tuple[tuple[float, float], tuple[float, float]]]) -> list[int]:
    """Which shelf each mark takes so that no two leaders cross (ГОСТ 2.316-2008, п. 4.8): start in
    order along the shelves and swap any pair that crosses until none does."""
    order = list(range(len(pairs)))

    def crosses(i: int, j: int) -> bool:
        (p1, q1), (p2, q2) = (pairs[i][0], pairs[order[i]][1]), (pairs[j][0], pairs[order[j]][1])

        def turn(a: tuple[float, float], b: tuple[float, float], d: tuple[float, float]) -> float:
            return (b[0] - a[0]) * (d[1] - a[1]) - (b[1] - a[1]) * (d[0] - a[0])

        return turn(p1, q1, p2) * turn(p1, q1, q2) < 0 and turn(p2, q2, p1) * turn(p2, q2, q1) < 0

    for _ in range(len(pairs) * 3):
        swapped = False
        for i in range(len(pairs)):
            for j in range(i + 1, len(pairs)):
                if crosses(i, j):
                    order[i], order[j] = order[j], order[i]
                    swapped = True
        if not swapped:
            break
    return order


def _positions(c: Canvas, view: dict[str, Any], x0: float, y0: float, k: float) -> None:
    """Position numbers on the shelves of leaders that end in a dot on the part."""
    width, height = view["size"][0] * k, view["size"][1] * k
    rows, sides = _rows(view), _marks(view, k)
    dims_left = DIM_FIRST + DIM_STEP * (rows["left"] - 1) + 5.0 if rows["left"] else 2.0
    dims_right = DIM_FIRST + DIM_STEP * (rows["right"] - 1) + 5.0 if rows["right"] else 2.0
    dims_above = DIM_FIRST + DIM_STEP * (rows["above"] - 1) + 5.0 if rows["above"] else 2.0
    groups: list[tuple[str, list[dict[str, Any]], list[tuple[float, float]]]] = []
    marks = sorted(sides["left"], key=lambda m: m["at"][1])
    top = y0 + height / 2 + MARK_PITCH * (len(marks) - 1) / 2
    groups.append(("left", marks, [(x0 - dims_left - 3.0, top - MARK_PITCH * i) for i in range(len(marks))][::-1]))
    marks = sorted(sides["right"], key=lambda m: m["at"][1])
    top = y0 + height / 2 + MARK_PITCH * (len(marks) - 1) / 2
    right_x = x0 + width + dims_right + 3.0
    groups.append(("right", marks, [(right_x, top - MARK_PITCH * i) for i in range(len(marks))][::-1]))
    marks = sorted(sides["top"], key=lambda m: m["at"][0])
    start_x = x0 + width / 2 - MARK_ROW * (len(marks) - 1) / 2
    groups.append(("top", marks, [(start_x + MARK_ROW * i, y0 + height + dims_above + 3.0) for i in range(len(marks))]))
    c.setLineWidth(THIN)
    for side, marks, shelves in groups:
        if not marks:
            continue
        dots = [(x0 + m["at"][0] * k, y0 + m["at"][1] * k) for m in marks]
        order = _uncross(list(zip(dots, shelves, strict=True)))
        for index, mark in enumerate(marks):
            (dx, dy), (sx, sy) = dots[index], shelves[order[index]]
            text = str(mark["position"])
            shelf = _width(text, H_TEXT) + 2.0
            c.circle(dx, dy, 0.5, stroke=0, fill=1)
            if side == "left":
                c.line(dx, dy, sx, sy)
                c.line(sx - shelf, sy, sx, sy)
                _put(c, text, sx - shelf / 2, sy + 0.8, H_TEXT, "middle")
            else:
                c.line(dx, dy, sx, sy)
                c.line(sx, sy, sx + shelf, sy)
                _put(c, text, sx + shelf / 2, sy + 0.8, H_TEXT, "middle")


LABEL_REACH = ((6.0, 6.0), (6.0, -6.0), (10.0, 11.0), (10.0, -11.0), (14.0, 16.0), (14.0, -16.0))


Box = tuple[float, float, float, float]


def label_spots(view: dict[str, Any], x0: float, y0: float, k: float) -> list[tuple[float, float, bool, Box]]:
    """Where each note's shelf starts, which way it runs, and the room it takes: the first spot around
    its point where it does not lie over a note placed before it."""
    width = view["size"][0] * k
    taken: list[Box] = []
    placed = []
    for label in view["labels"]:
        px, py = x0 + label["at"][0] * k, y0 + label["at"][1] * k
        shelf = _width(label["text"], H_SMALL) + 2.0
        prefer_right = px + 6 + shelf <= x0 + width + 14 or px < x0 + width / 2
        spots: list[tuple[float, float, bool, Box]] = []
        for dx, dy in LABEL_REACH:
            for to_right in (prefer_right, not prefer_right):
                ex, ey = px + (dx if to_right else -dx), py + dy
                left = ex if to_right else ex - shelf
                spots.append((ex, ey, to_right, (left - 1.0, ey - 1.0, left + shelf + 1.0, ey + H_SMALL + 2.0)))
        free = [
            spot
            for spot in spots
            if not any(
                spot[3][0] < box[2] and box[0] < spot[3][2] and spot[3][1] < box[3] and box[1] < spot[3][3]
                for box in taken
            )
        ]
        chosen = (free or spots)[0]
        taken.append(chosen[3])
        placed.append(chosen)
    return placed


def _labels(c: Canvas, view: dict[str, Any], x0: float, y0: float, k: float) -> None:
    """Notes on leaders with shelves: a hole's width, a thickness, a word about a place."""
    c.setLineWidth(THIN)
    for label, (ex, ey, to_right, box) in zip(view["labels"], label_spots(view, x0, y0, k), strict=True):
        px, py = x0 + label["at"][0] * k, y0 + label["at"][1] * k
        shelf = box[2] - box[0] - 2.0
        c.circle(px, py, 0.4, stroke=0, fill=1)
        c.line(px, py, ex, ey)
        c.line(ex, ey, ex + (shelf if to_right else -shelf), ey)
        c.saveState()
        c.setFillColorRGB(1, 1, 1)
        c.rect(box[0] + 1.0, ey + 0.4, shelf, H_SMALL + 1.0, stroke=0, fill=1)
        c.restoreState()
        _put(c, label["text"], ex + (shelf / 2 if to_right else -shelf / 2), ey + 0.8, H_SMALL, "middle")


def _view(c: Canvas, view: dict[str, Any], x0: float, y0: float, k: float) -> None:
    c.setLineCap(1)
    c.setLineJoin(1)
    for lines, width, dash in ((view.get("hidden") or [], THIN, DASH), (view["visible"], MAIN, ())):
        c.setLineWidth(width)
        c.setDash(*([list(dash)] if dash else [[]]))
        for points in lines:
            path = c.beginPath()
            path.moveTo(x0 + points[0][0] * k, y0 + points[0][1] * k)
            for px, py in points[1:]:
                path.lineTo(x0 + px * k, y0 + py * k)
            c.drawPath(path, stroke=1, fill=0)
    c.setDash([])
    _positions(c, view, x0, y0, k)
    _labels(c, view, x0, y0, k)
    _dimensions(c, view, x0, y0, k)
    if view.get("title"):
        pads = _pads(view, k)
        _put(
            c,
            view["title"],
            x0 + view["size"][0] * k / 2,
            y0 + view["size"][1] * k + pads["above"] - 6.0,
            H_TEXT,
            "middle",
        )


def _requirements(c: Canvas, lines: list[str], bottom: float) -> float:
    """The technical requirements: above the title block, numbered through, each from a new line, with
    no heading (ГОСТ 2.316-2008, п. 4.10, 4.13, 4.14). Returns the height taken."""
    wrapped: list[str] = []
    for index, line in enumerate(lines, start=1):
        text = _wrap(f"{index}. {line}" if len(lines) > 1 else line, H_TEXT, FIELD_W - 12)
        wrapped += text
    y = bottom + 3.0 + (len(wrapped) - 1) * 5.5
    for line in wrapped:
        _put(c, line, FRAME_LEFT + 6, y, H_TEXT)
        y -= 5.5
    return 3.0 + len(wrapped) * 5.5 + 2.0 if wrapped else 0.0


def _spec_entries(drawing: dict[str, Any], info: Info) -> list[list[dict[str, Any]]]:
    """The specification as entries of one or more rows, in the order of its sections (ГОСТ 2.106-96,
    п. 3.3): documents, parts, bought things. A part without a drawing is «БЧ» and carries what is
    needed to make it in the name column (п. 3.17): its sizes, and its material beside or under them."""
    name_w, note_w = SPEC_COLUMNS[4] - 2, SPEC_COLUMNS[6] - 1.6

    def entry(first: dict[str, Any], names: list[str]) -> list[dict[str, Any]]:
        return [{**first, "name": names[0]}, *({"name": more} for more in names[1:])]

    entries: list[list[dict[str, Any]]] = [[{"head": "Документация"}, {}]]
    entries.append([{"format": "А4", "code": f"{info.code}.000 СБ", "name": "Сборочный чертёж"}])
    entries.append([{}, {"head": "Детали"}, {}])
    for line in drawing["specification"]:
        if line.get("bought"):
            continue
        first = {"pos": str(line["position"]), "qty": str(line["quantity"])}
        if line["drawn"]:
            first.update(format="А4", code=f"{info.code}.{line['position']:03d}")
            entries.append(entry(first, _wrap(line["name"], H_SMALL, name_w)))
            continue
        long, mid, short = line["size_mm"]
        sizes = (
            f"Ø{number(long)}×{number(short)}"
            if line["outline"] == "disc"
            else f"{number(long)}×{number(mid)}×{number(short)}"
        )
        text = f"{line['name']} {sizes}"
        if _width(line["material"], H_SMALL, narrow=0.6) <= note_w:
            first["note"] = line["material"]
        elif line["material"]:
            text += "\n" + line["material"]
        entries.append(entry({**first, "format": "БЧ"}, _wrap(text, H_SMALL, name_w)))
    bought = [line for line in drawing["specification"] if line.get("bought")]
    if bought or drawing.get("items"):
        entries.append([{}, {"head": "Прочие изделия"}, {}])
    for line in bought:
        names = _wrap(", ".join(part for part in (line["name"], line["material"]) if part), H_SMALL, name_w)
        entries.append(entry({"pos": str(line["position"]), "qty": str(line["quantity"])}, names))
    position = len(drawing["specification"])
    for item in drawing.get("items", []):
        position += 1
        first = {"pos": str(position), "qty": number(float(item["quantity"])), "note": item.get("note", "")}
        entries.append(entry(first, _wrap(item["name"], H_SMALL, name_w)))
    return entries


def spec_pages(entries: list[list[dict[str, Any]]]) -> list[list[dict[str, Any]]]:
    """The rows of each sheet of the specification. An entry is never split between two sheets, and a
    section's heading never ends a sheet."""
    pages: list[list[dict[str, Any]]] = [[]]
    for index, rows in enumerate(entries):
        room = SPEC_ROWS_FIRST if len(pages) == 1 else SPEC_ROWS_NEXT
        needed = len(rows)
        if any("head" in row for row in rows) and index + 1 < len(entries):
            needed += len(entries[index + 1])
        if pages[-1] and len(pages[-1]) + needed > room:
            pages.append([])
            rows = [row for row in rows if row] if any("head" in row for row in rows) else rows
        pages[-1] += rows
    return pages


SPEC_HEADS = ("Формат", "Зона", "Поз.", "Обозначение", "Наименование", "Кол.", "Приме-\nчание")


def _spec_page(c: Canvas, rows: list[dict[str, Any]], first: bool) -> None:
    """ГОСТ 2.106-96, формы 1 и 1а: the head with «Формат», «Зона», «Поз.» and «Кол.» written upright."""
    top = SHEET_H - FRAME_OTHER
    count = SPEC_ROWS_FIRST if first else SPEC_ROWS_NEXT
    bottom = top - SPEC_HEAD - SPEC_ROW * count
    x = FRAME_LEFT
    for index, width in enumerate(SPEC_COLUMNS):
        caption = SPEC_HEADS[index]
        if width <= 10:
            _put(c, caption, x + width / 2 + H_SMALL / 2, top - SPEC_HEAD / 2, H_SMALL, "middle", 90)
        else:
            for line_index, line in enumerate(caption.split("\n")):
                lines = caption.count("\n") + 1
                _put(
                    c,
                    line,
                    x + width / 2,
                    top - SPEC_HEAD / 2 - H_TEXT / 2 + (lines - 1) * 2.5 - line_index * 5,
                    H_TEXT,
                    "middle",
                )
        x += width
        if index < len(SPEC_COLUMNS) - 1:
            _line(c, x, bottom, x, top, MAIN)
    _line(c, FRAME_LEFT, top - SPEC_HEAD, FRAME_LEFT + FIELD_W, top - SPEC_HEAD, MAIN)
    _line(c, FRAME_LEFT, bottom, FRAME_LEFT + FIELD_W, bottom, MAIN)
    starts = [FRAME_LEFT + sum(SPEC_COLUMNS[:i]) for i in range(len(SPEC_COLUMNS))]
    for index in range(count):
        y = top - SPEC_HEAD - SPEC_ROW * (index + 1)
        _line(c, FRAME_LEFT, y, FRAME_LEFT + FIELD_W, y)
        row = rows[index] if index < len(rows) else {}
        if "head" in row:  # п. 3.3: a section's name is a heading in the name column, underlined
            width = _width(row["head"], H_TEXT)
            middle = starts[4] + SPEC_COLUMNS[4] / 2
            _put(c, row["head"], middle, y + 2.6, H_TEXT, "middle")
            _line(c, middle - width / 2, y + 1.6, middle + width / 2, y + 1.6)
            continue
        for key, column, anchor in (
            ("format", 0, "middle"),
            ("pos", 2, "middle"),
            ("code", 3, "start"),
            ("name", 4, "start"),
            ("qty", 5, "middle"),
            ("note", 6, "start"),
        ):
            _fit(c, row.get(key, ""), starts[column], y, SPEC_COLUMNS[column], SPEC_ROW, (H_SMALL,), anchor)


def _page(c: Canvas) -> None:
    c.scale(mm, mm)
    c.setStrokeColorRGB(0, 0, 0)
    c.setFillColorRGB(0, 0, 0)
    _frame(c)


def album(path: Path, drawing: dict[str, Any], info: Info) -> tuple[list[dict[str, str]], set[int]]:
    """Write the whole set as one PDF. Returns what each page is, and which positions a maker can find
    on the assembly drawing: those that got a number on some view."""
    _fonts()
    c = Canvas(str(path), pagesize=(SHEET_W * mm, SHEET_H * mm))
    c.setTitle(info.title)
    c.setAuthor(info.author or "Luna")
    pages: list[dict[str, str]] = []
    marked: set[int] = set()
    by_position = {line["position"]: line for line in drawing["specification"]}
    assembly = [sheet for sheet in drawing["sheets"] if "detail_of" not in sheet]
    code = f"{info.code}.000 СБ"
    for index, sheet in enumerate(assembly, start=1):
        _page(c)
        block = FORM_1 if index == 1 else FORM_2A
        taken = 0.0
        if index == 1:  # ГОСТ 2.316-2008, п. 4.16: the text part stands on the first sheet only
            # ГОСТ 2.307-2011, п. 4.3 and 4.4 е: sizes carried onto an assembly drawing from the parts
            # are for reference, and when all are, the sheet says so once and no size is starred.
            notes = ["Размеры для справок.", *drawing.get("requirements", []), ASK_A_SPECIALIST]
            taken = _requirements(c, notes, FRAME_OTHER + block)
        room = (FIELD_W - 10, SHEET_H - 2 * FRAME_OTHER - block - taken - 10)
        for view in sheet["views"]:
            order_rows(view["dims"])
            # Positions no earlier view has marked come first: they are the ones still to be found.
            view["marks"].sort(key=lambda m: (m["position"] in marked, m["position"]))
        related = all(view.get("whole", True) for view in sheet["views"])
        k, places = layout(sheet["views"], room[0], room[1], related)
        for view in sheet["views"]:
            marked |= {mark["position"] for side in _marks(view, k).values() for mark in side}
        for view, (x, y) in zip(sheet["views"], places, strict=True):
            _view(c, view, FRAME_LEFT + 5 + x, FRAME_OTHER + block + taken + 5 + y, k)
        if index == 1:
            _form_1(c, info, info.title, "Сборочный чертёж", code, "", scale_text(k), index, len(assembly))
        else:
            _form_2a(c, info, code, index)
        pages.append({"document": "Сборочный чертёж", "title": sheet["title"], "scale": scale_text(k)})
        c.showPage()
    chunks = spec_pages(_spec_entries(drawing, info))
    for index, chunk in enumerate(chunks, start=1):
        _page(c)
        _spec_page(c, chunk, index == 1)
        if index == 1:
            _form_2(c, info, info.title, f"{info.code}.000", index, len(chunks))
        else:
            _form_2a(c, info, f"{info.code}.000", index)
        pages.append({"document": "Спецификация", "title": f"лист {index}", "scale": ""})
        c.showPage()
    own = {sheet["detail_of"]: sheet["views"] for sheet in drawing["sheets"] if "detail_of" in sheet}
    own.update({detail["position"]: detail["views"] for detail in drawing["details"]})
    for position in sorted(own):
        views, line = own[position], by_position[position]
        _page(c)
        notes = []
        for view in views:
            order_rows(view["dims"])
            if mark_reference(view["dims"]):
                notes = ["*Размеры для справок."]
        taken = _requirements(c, notes, FRAME_OTHER + FORM_1)
        room = (FIELD_W - 10, SHEET_H - 2 * FRAME_OTHER - FORM_1 - taken - 10)
        k, places = layout(views, room[0], room[1], True)
        for view, (x, y) in zip(views, places, strict=True):
            _view(c, {**view, "title": ""}, FRAME_LEFT + 5 + x, FRAME_OTHER + FORM_1 + taken + 5 + y, k)
        _form_1(c, info, line["name"], "", f"{info.code}.{position:03d}", line["material"], scale_text(k), 1, 1)
        pages.append({"document": "Чертёж детали", "title": f"поз. {position}, {line['name']}", "scale": scale_text(k)})
        c.showPage()
    c.save()
    return pages, marked


def rasterize(pdf: Path, folder: Path, limit: int = 12) -> list[Path]:
    """The pages as pictures, for whoever checks the drawings by eye."""
    for old in folder.glob("page-*.png"):
        old.unlink()
    subprocess.run(  # noqa: S603
        ["pdftoppm", "-png", "-r", str(RASTER_DPI), "-l", str(limit), str(pdf), str(folder / "page")],  # noqa: S607
        check=True,
        timeout=120,
    )
    return sorted(folder.glob("page-*.png"))
