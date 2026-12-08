"""The project's passport: sheets a person who is not an engineer can read, and build from.

The strict set in eskd.py speaks to a design office: a title block with approvals, position numbers, a
specification form. Someone making a cabinet at home needs the same facts told the other way round: a
colour picture of the finished piece first, then the views with the few sizes that matter, the materials
shown as colours, what to buy, and what to watch out for, in words. What stays from the drawing office
is what keeps it true: real projections at a standard scale, sizes in millimetres outside the outline
with the overall size outermost, and the same numbers as the cut list.

The sheets are landscape A4. They do not claim to follow ЕСКД; the strict set remains for whoever asks.
"""

import copy
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from lunagpt.cad import eskd
from lunagpt.cad.buying import bought
from lunagpt.cad.fonts import LOGO_DEFAULT, LOGO_FILE, _fonts

PAGE_W, PAGE_H = 297.0, 210.0
EDGE = 8.0  # the thin frame's distance from the paper's edge
STRIP = 12.0  # height of the strip along the bottom that says what the sheet is
INK = (0.13, 0.14, 0.16)
SOFT = (0.42, 0.45, 0.5)  # captions and secondary words
SIZE_INK = (0.2, 0.36, 0.56)  # size lines and their numbers: told apart from the piece at a glance
RULE = (0.78, 0.8, 0.83)
WARN = (0.78, 0.42, 0.1)
OUTLINE, FINE = 0.3, 0.18
H_TITLE, H_HEAD, H_BODY, H_NOTE = 5.0, 3.2, 2.6, 2.2
LINE_STEP = 4.6
PALE = 0.25  # how far a part's colour is lightened in a view, so lines and sizes stay readable over it
CAREFUL = "Размеры в миллиметрах. Перед распилом сверьте размеры на месте и покажите проект мастеру."


@dataclass(frozen=True)
class Info:
    title: str
    facts: list[str] = field(default_factory=list)  # what the piece is, in a few short lines
    author: str = ""
    date: str = ""
    notes: list[str] = field(default_factory=list)  # what to watch out for, in plain words
    steps: list[str] = field(default_factory=list)  # how to put it together, in order; no sheet when empty


def _text(
    c: Canvas, text: str, x: float, y: float, h: float, color: tuple[float, float, float] = INK, **how: Any
) -> None:
    c.setFillColorRGB(*color)
    eskd._put(c, text, x, y, h, narrow=1.0, **how)


def _width(text: str, h: float, bold: bool = False) -> float:
    return eskd._width(text, h, bold, narrow=1.0)


def _wrap(text: str, h: float, width: float) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and _width(trial, h) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return [*lines, line] if line else lines


def _pale(color: list[float]) -> tuple[float, float, float]:
    r, g, b = (float(v) + (1.0 - float(v)) * PALE for v in color[:3])
    return r, g, b


def _view(c: Canvas, view: dict[str, Any], x0: float, y0: float, k: float) -> None:
    """One view: its faces in their own colours, the line work over them, the sizes outside."""
    c.setLineJoin(1)
    c.setLineCap(1)
    for fill in view.get("fills") or []:
        path = c.beginPath()
        for loop in (fill["outer"], *fill["holes"]):
            path.moveTo(x0 + loop[0][0] * k, y0 + loop[0][1] * k)
            for px, py in loop[1:]:
                path.lineTo(x0 + px * k, y0 + py * k)
            path.close()
        c.setFillColorRGB(*_pale(fill["color"]))
        c.drawPath(path, stroke=0, fill=1, fillMode=0)  # even-odd: an opening in a face stays open
    c.setStrokeColorRGB(*INK)
    c.setLineWidth(OUTLINE)
    for points in view["visible"]:
        path = c.beginPath()
        path.moveTo(x0 + points[0][0] * k, y0 + points[0][1] * k)
        for px, py in points[1:]:
            path.lineTo(x0 + px * k, y0 + py * k)
        c.drawPath(path, stroke=1, fill=0)
    width, height = view["size"][0] * k, view["size"][1] * k
    runs: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for dim in view["dims"]:
        runs.setdefault((dim["side"], int(dim["row"])), []).append(dim)
    for (side, _row_index), run in runs.items():
        axis = 1 if side in ("left", "right") else 0
        run.sort(key=lambda d: min(d["a"][axis], d["b"][axis]))
        for turn, dim in enumerate(run):
            _size(c, dim, x0, y0, k, width, height, turn)
    if view.get("title"):  # above everything round the view: its sizes and the row of letters
        above = eskd._pads(view, k)["above"]
        _text(c, view["title"], x0 + width / 2, y0 + height + above - 4.0, H_BODY, SOFT, anchor="middle")


def _size(
    c: Canvas, dim: dict[str, Any], x0: float, y0: float, k: float, width: float, height: float, turn: int = 0
) -> None:
    """A size the way a builder's drawing shows it: a thin line with a short stroke at each end and
    the number over its middle, upright sizes read from the right."""
    off = eskd.DIM_FIRST + eskd.DIM_STEP * dim["row"]
    ax, ay = x0 + dim["a"][0] * k, y0 + dim["a"][1] * k
    bx, by = x0 + dim["b"][0] * k, y0 + dim["b"][1] * k
    side = dim["side"]
    if side in ("below", "above"):
        y = y0 - off if side == "below" else y0 + height + off
        ends, foots = ((ax, y), (bx, y)), ((ax, ay), (bx, by))
    elif side in ("left", "right"):
        x = x0 - off if side == "left" else x0 + width + off
        ends, foots = ((x, ay), (x, by)), ((ax, ay), (bx, by))
    else:
        return  # slanted sizes are not used on these sheets yet
    c.setStrokeColorRGB(*SIZE_INK)
    c.setLineWidth(FINE)
    for (px, py), (ex, ey) in zip(foots, ends, strict=True):
        reach = ((ex - px) ** 2 + (ey - py) ** 2) ** 0.5 or 1.0
        gap = min(1.5, reach / 2)  # the extension line starts a little off the piece
        c.line(
            px + (ex - px) / reach * gap,
            py + (ey - py) / reach * gap,
            ex + (ex - px) / reach * 1.5,
            ey + (ey - py) / reach * 1.5,
        )
    (sx, sy), (ex, ey) = ends
    c.line(sx, sy, ex, ey)
    c.setLineWidth(OUTLINE)
    for px, py in ends:
        c.line(px - 1.0, py - 1.0, px + 1.0, py + 1.0)
    label = eskd.number(dim["value"])
    upright = side in ("left", "right")
    mx, my = (sx + ex) / 2, (sy + ey) / 2
    tight = _width(label, H_BODY) > abs((ey - sy) if upright else (ex - sx)) - 1.5
    if upright and tight:  # no room along the line: the number lies flat beside it, away from the piece
        away = 1.5 if side == "right" else -1.5
        _text(c, label, mx + away, my - H_BODY / 2, H_BODY, SIZE_INK, anchor="start" if side == "right" else "end")
    elif upright:
        _text(c, label, mx - 0.9, my, H_BODY, SIZE_INK, anchor="middle", angle=90)
    else:  # numbers in a tight run stand at two levels in turn
        lift = 0.9 + ((H_BODY + 0.9) * (turn % 2) if tight else 0.0)
        _text(c, label, mx, my + lift, H_BODY, SIZE_INK, anchor="middle")


def _photo(c: Canvas, picture: Path, x: float, y: float, w: float, h: float) -> None:
    """A picture filling its frame, cut evenly from the sides it has too much of, corners rounded."""
    image = Image.open(picture).convert("RGB")
    wanted = w / h
    if image.width / image.height > wanted:
        keep = int(image.height * wanted)
        left = (image.width - keep) // 2
        image = image.crop((left, 0, left + keep, image.height))
    else:
        keep = int(image.width / wanted)
        top = int((image.height - keep) * 0.62)  # the floor matters more than the wall above the piece
        image = image.crop((0, top, image.width, top + keep))
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as handle:
        image.save(handle.name, quality=88)
    try:
        c.saveState()
        clip = c.beginPath()
        clip.roundRect(x, y, w, h, 2.5)
        c.clipPath(clip, stroke=0, fill=0)
        c.drawImage(ImageReader(handle.name), x, y, w, h)
        c.restoreState()
    finally:
        os.unlink(handle.name)


LETTERS = "АБВГДЕЖИКЛМНПРСТУФХЦЧШЭЮЯ"


def letters(drawing: dict[str, Any]) -> dict[int, str]:
    """A letter for every part that is made, in the order of the list: the same letter marks the part
    on the view and in the table, so nobody has to match numbers against a specification."""
    made = [line["position"] for line in drawing["specification"] if not line.get("bought")]
    return {position: LETTERS[index] for index, position in enumerate(made) if index < len(LETTERS)}


def materials(drawing: dict[str, Any]) -> list[dict[str, Any]]:
    """What the piece is made of, as a person would list it: each material in each colour once, with
    the parts made of it. Bought parts are not materials."""
    found: list[dict[str, Any]] = []
    for line in drawing["specification"]:
        if line.get("bought") or not line.get("material"):
            continue
        color = [round(float(v), 2) for v in line.get("color", (0.8, 0.8, 0.8))]
        entry = next((m for m in found if m["name"] == line["material"] and m["color"] == color), None)
        if entry is None:
            entry = {"name": line["material"], "color": color, "parts": []}
            found.append(entry)
        entry["parts"].append(line["name"].lower())
    return found


def _heading(c: Canvas, text: str, x: float, y: float, width: float) -> float:
    _text(c, text, x, y, H_HEAD, INK, bold=True)
    c.setStrokeColorRGB(*RULE)
    c.setLineWidth(FINE)
    c.line(x, y - 1.6, x + width, y - 1.6)
    return y - 1.6 - LINE_STEP


def _strip(c: Canvas, info: Info, sheet: int, of: int, scale: str) -> None:
    """One line along the bottom: what this is, how big, which sheet. Nobody signs it."""
    y = EDGE
    c.setStrokeColorRGB(*INK)
    c.setLineWidth(OUTLINE)
    c.line(EDGE, y + STRIP, PAGE_W - EDGE, y + STRIP)
    picture = Path(os.environ.get(LOGO_FILE, LOGO_DEFAULT))
    x = EDGE + 3.0
    if picture.is_file():
        c.saveState()
        clip = c.beginPath()
        clip.circle(x + 4.0, y + STRIP / 2, 4.0)
        c.clipPath(clip, stroke=0, fill=0)
        c.drawImage(ImageReader(str(picture)), x, y + STRIP / 2 - 4.0, 8.0, 8.0)
        c.restoreState()
        x += 10.0
    _text(c, "Luna", x, y + STRIP / 2 - H_HEAD / 2, H_HEAD, INK, bold=True)
    x += _width("Luna", H_HEAD, bold=True) + 6.0
    cells = [
        ("Изделие", info.title),
        ("Масштаб", scale),
        ("Автор", info.author),
        ("Дата", info.date),
    ]
    c.setStrokeColorRGB(*RULE)
    c.setLineWidth(FINE)
    for caption, value in cells:
        if not value:
            continue
        c.line(x - 3.0, y + 2.0, x - 3.0, y + STRIP - 2.0)
        _text(c, caption, x, y + STRIP - 4.2, H_NOTE, SOFT)
        _text(c, value, x, y + 2.4, H_BODY, INK)
        x += max(_width(caption, H_NOTE), _width(value, H_BODY)) + 7.0
    _text(c, f"Лист {sheet} из {of}", PAGE_W - EDGE - 3.0, y + STRIP / 2 - H_BODY / 2, H_BODY, INK, anchor="end")


def _page(c: Canvas) -> None:
    c.scale(mm, mm)
    c.setStrokeColorRGB(*INK)
    c.setLineWidth(OUTLINE)
    c.rect(EDGE, EDGE, PAGE_W - 2 * EDGE, PAGE_H - 2 * EDGE)


def _lines(c: Canvas, lines: list[str], x: float, y: float, width: float, floor: float, hang: float = 0.0) -> float:
    """Short lines of text, each wrapped to its column; stops at the floor rather than running over."""
    for line in lines:
        for index, wrapped in enumerate(_wrap(line, H_BODY, width - hang)):
            if y < floor:
                return y
            _text(c, wrapped, x + (hang if index else 0.0), y, H_BODY, INK)
            y -= LINE_STEP
    return y


def _swatches(c: Canvas, drawing: dict[str, Any], x: float, y: float, width: float) -> None:
    for material in materials(drawing)[:5]:
        c.setFillColorRGB(*[float(v) for v in material["color"]])
        c.setStrokeColorRGB(*RULE)
        c.roundRect(x, y - 1.2, 6.0, 4.4, 0.8, stroke=1, fill=1)
        _text(c, material["name"], x + 8.5, y, H_BODY, INK, bold=True)
        used = ", ".join(dict.fromkeys(material["parts"]))
        taken = _width(material["name"], H_BODY, bold=True)
        while used and _width(f"— {used}", H_BODY) > width - 8.5 - taken - 3.0:
            used = used.rsplit(",", 1)[0] + "…" if "," in used else ""
        if used:
            _text(c, f"— {used}", x + 8.5 + taken + 2.0, y, H_BODY, SOFT)
        y -= LINE_STEP + 1.4


def _warnings(c: Canvas, notes: list[str], x: float, y: float, width: float, floor: float) -> None:
    for note in notes:
        lines = _wrap(note, H_BODY, width - 5.0)
        if y - LINE_STEP * (len(lines) - 1) < floor:
            break  # a warning is printed whole or not at all, never cut short
        c.setFillColorRGB(*WARN)
        c.circle(x + 1.2, y + 1.1, 1.2, stroke=0, fill=1)
        for wrapped in lines:
            _text(c, wrapped, x + 4.2, y, H_BODY, INK)
            y -= LINE_STEP
        y -= 1.2


def _area() -> tuple[float, float, float, float]:
    """The working area of a sheet under its title: left, right, top and floor."""
    top = PAGE_H - EDGE - 6.0
    return EDGE + 6.0, PAGE_W - EDGE - 6.0, top - H_TITLE - 11.0, EDGE + STRIP + 7.0


def _top(c: Canvas, title: str, under: str) -> tuple[float, float, float, float]:
    """The frame, the sheet's title and what stands under it. Returns the working area's left, right,
    top and floor."""
    _page(c)
    left = EDGE + 6.0
    top = PAGE_H - EDGE - 6.0
    _text(c, title, left, top - H_TITLE, H_TITLE, INK, bold=True)
    if under:
        _text(c, under, left, top - H_TITLE - 6.0, H_HEAD, SOFT)
    return _area()


def look(c: Canvas, drawing: dict[str, Any], info: Info, pictures: list[Path], sheet: int, of: int) -> None:
    """The first sheet: what the piece looks like, as it stands and as it is used; what it is, in a few
    lines; what it is made of."""
    left, right, top, floor = _top(c, info.title, "Как это выглядит")
    lower = floor + 34.0
    shown = [picture for picture in pictures if picture.is_file()][:2]
    gap = 8.0
    for index, picture in enumerate(shown):
        width = (right - left - gap * (len(shown) - 1)) / len(shown)
        _photo(c, picture, left + index * (width + gap), lower + 3.0, width, top - lower - 3.0)
    third = (right - left - 16.0) / 3
    y = _heading(c, "Что это", left, lower - 5.0, third)
    _lines(c, info.facts, left, y, third, floor)
    x = left + third + 8.0
    y = _heading(c, "Материалы", x, lower - 5.0, third * 2 + 8.0)
    _swatches(c, drawing, x, y, third * 2 + 8.0)
    _text(c, "Картинки — визуализация модели, а не фотография.", left, floor - 4.6, H_NOTE, SOFT)
    _strip(c, info, sheet, of, "")
    c.showPage()


def _row(views: list[dict[str, Any]], room_w: float, room_h: float) -> tuple[float, list[tuple[float, float]]]:
    """Views side by side on one base line, at the largest standard scale they fit at together."""
    largest = max(max(view["size"]) for view in views)
    for k in [*(eskd.ENLARGE if largest < eskd.SMALL_MM else ()), *(1 / n for n in eskd.REDUCE)]:
        pads = [eskd._pads(view, k) for view in views]
        widths = [p["left"] + view["size"][0] * k + p["right"] for view, p in zip(views, pads, strict=True)]
        below = max(p["below"] for p in pads)
        tall = max(view["size"][1] * k + p["above"] for view, p in zip(views, pads, strict=True))
        spare = room_w - sum(widths)
        if spare < 6.0 * (len(views) - 1) or below + tall > room_h:
            continue
        gap = min(22.0, spare / (len(views) + 1))
        x, places = (spare - gap * (len(views) - 1)) / 2, []
        for width, p in zip(widths, pads, strict=True):
            places.append((x + p["left"], (room_h - below - tall) / 2 + below))
            x += width + gap
        return k, places
    raise ValueError("the views do not fit a sheet even at 1:100")


def _badges(c: Canvas, view: dict[str, Any], x0: float, y0: float, k: float, names: dict[int, str]) -> None:
    """A letter in a circle on a leader to every part the view marks."""
    width, height = view["size"][0] * k, view["size"][1] * k
    rows, sides = eskd._rows(view), eskd._marks(view, k)
    pad = {side: (eskd.DIM_FIRST + eskd.DIM_STEP * (count - 1) + 5.0 if count else 2.0) for side, count in rows.items()}
    groups: list[tuple[list[dict[str, Any]], list[tuple[float, float]]]] = []
    for side, x in (("left", x0 - pad["left"] - 5.0), ("right", x0 + width + pad["right"] + 5.0)):
        marks = sorted(sides[side], key=lambda m: m["at"][1])
        top = y0 + height / 2 + eskd.MARK_PITCH * (len(marks) - 1) / 2
        groups.append((marks, [(x, top - eskd.MARK_PITCH * i) for i in range(len(marks))][::-1]))
    marks = sorted(sides["top"], key=lambda m: m["at"][0])
    start = x0 + width / 2 - eskd.MARK_ROW * (len(marks) - 1) / 2
    groups.append((marks, [(start + eskd.MARK_ROW * i, y0 + height + pad["above"] + 5.0) for i in range(len(marks))]))
    for marks, spots in groups:
        if not marks:
            continue
        dots = [(x0 + m["at"][0] * k, y0 + m["at"][1] * k) for m in marks]
        order = eskd._uncross(list(zip(dots, spots, strict=True)))
        for index, mark in enumerate(marks):
            (dx, dy), (sx, sy) = dots[index], spots[order[index]]
            c.setStrokeColorRGB(*SOFT)
            c.setLineWidth(FINE)
            c.line(dx, dy, sx, sy)
            c.setFillColorRGB(*INK)
            c.circle(dx, dy, 0.45, stroke=0, fill=1)
            c.setFillColorRGB(1, 1, 1)
            c.setStrokeColorRGB(*INK)
            c.setLineWidth(OUTLINE)
            c.circle(sx, sy, 2.5, stroke=1, fill=1)
            _text(c, names[mark["position"]], sx, sy - H_BODY / 2, H_BODY, INK, anchor="middle", bold=True)


def _lettered(chosen: list[dict[str, Any]], names: dict[int, str]) -> list[dict[str, Any]]:
    """The views made ready to draw: every board lettered once, on the view of the inside first, and
    a size already given on an earlier view not repeated (the back view's width)."""
    views = [dict(copy.deepcopy(view), labels=[]) for view in chosen]
    lettered: set[int] = set()
    for view in sorted(views, key=lambda v: bool(v.get("whole", True))):
        view["marks"] = [m for m in view["marks"] if m["position"] in names and m["position"] not in lettered]
        lettered |= {m["position"] for m in view["marks"]}
    given: set[tuple[bool, float]] = set()
    for view in views:
        view["dims"] = [d for d in view["dims"] if (d["side"] in ("left", "right"), d["value"]) not in given]
        given |= {(d["side"] in ("left", "right"), d["value"]) for d in view["dims"]}
        eskd.order_rows(view["dims"])
    return views


def _fitting(
    every: list[dict[str, Any]], names: dict[int, str], room_w: float, room_h: float
) -> tuple[list[dict[str, Any]], float, list[tuple[float, float]]]:
    """As many of the views as fit the sheet side by side: a kitchen of two 3-metre rows does not fit
    four views even at 1:100, and a passport with fewer views is better than none."""
    for count in range(len(every), 0, -1):
        views = _lettered(every[:count], names)
        try:
            k, places = _row(views, room_w, room_h)
        except ValueError:
            continue
        return views, k, places
    raise ValueError("not even one view fits the sheet")


@dataclass
class SizesSheet:
    """One sheet of sizes as laid out before it is drawn: its views, their scale and places, and whether
    the lists of parts, purchases and warnings stand under them."""

    views: list[dict[str, Any]]
    k: float
    places: list[tuple[float, float]]
    lower: float  # where the views' room starts, above the lists or the note
    lists: bool


def _named(drawing: dict[str, Any], width: float) -> list[tuple[str, str]]:
    """The parts that are made, each on one line of the column: its letter and name with how many."""
    names = letters(drawing)
    listed = []
    for line in drawing["specification"]:
        if line["position"] not in names:
            continue
        text = f"{line['name']} — {line['quantity']} шт."
        while _width(text, H_BODY) > width:
            text = text[: -len(f" — {line['quantity']} шт.") - 2] + f"… — {line['quantity']} шт."
        listed.append((names[line["position"]], text))
    return listed


def size_sheets(drawing: dict[str, Any], info: Info) -> list[SizesSheet]:
    """How the sizes are laid out. A piece that stands large enough with the lists under it gets one
    sheet; a bigger one gets its views alone, on as many sheets as make them readable (one view a sheet
    at most), and its lists go to the sheet of what to buy and warnings: the owner's hallway stood at
    1:75 and a workbench at 1:100 under long lists, 2026-12-07."""
    left, right, top, floor = _area()
    names = letters(drawing)
    every = [view for s in drawing["sheets"] if "detail_of" not in s for view in s["views"]][:4]
    third = (right - left - 16.0) / 3
    listed = _named(drawing, third - 6.0)
    buy = [wrapped for line in bought(drawing) for wrapped in _wrap(line, H_BODY, third - 3.0)]
    warn = sum(len(_wrap(note, H_BODY, third - 5.0)) + 0.3 for note in info.notes)
    rows = max(min(len(listed), MAX_LISTED + 1), len(buy), warn)
    lower = floor + 9.0 + LINE_STEP * rows
    try:
        views, k, places = _fitting(every, names, right - left, top - lower)
        if k >= LEGIBLE_WITH_LISTS - 1e-9 and len(views) == len(every):
            return [SizesSheet(views, k, places, lower, True)]
    except ValueError:
        pass
    lettered = _lettered(every, names)
    lower = floor + 6.0
    best: tuple[float, list[SizesSheet]] | None = None
    for size in sorted({len(lettered), min(2, len(lettered)), 1}, reverse=True):
        sheets = []
        for start in range(0, len(lettered), size):
            group = lettered[start : start + size]
            try:
                k, places = _row(group, right - left, top - lower)
            except ValueError:
                if size > 1:
                    break  # this grouping does not stand; fewer views a sheet may
                continue  # one view alone too big even at 1:100: the others still go
            sheets.append(SizesSheet(group, k, places, lower, False))
        else:
            if not sheets:
                continue
            worst = min(sheet.k for sheet in sheets)
            if worst >= LEGIBLE - 1e-9:
                return sheets
            if best is None or worst > best[0] + 1e-9:
                best = (worst, sheets)
    if best is None:
        raise ValueError("not even one view fits the sheet")
    return best[1]


def sizes(
    c: Canvas, drawing: dict[str, Any], info: Info, layout: SizesSheet, sheet: int, of: int, part: str = ""
) -> str:
    """A sheet of sizes: the piece from outside with its overall sizes, and inside with the sizes that
    place every board, each board lettered; the letters, what to buy and what to watch out for below,
    when they fit there. Returns the scale."""
    under = "Размеры и что внутри" if layout.lists else "Размеры" + (f", {part}" if part else "")
    left, right, top, floor = _top(c, info.title, under)
    names = letters(drawing)
    for view, (x, y) in zip(layout.views, layout.places, strict=True):
        _view(c, view, left + x, layout.lower + y, layout.k)
        _badges(c, view, left + x, layout.lower + y, layout.k, names)
    if layout.lists:
        _lists(c, drawing, info, left, right, layout.lower, floor)
    else:
        moved = LISTS_ARE.format(sheet="Как собрать" if info.steps else LISTS_TITLE) if _to_tell(drawing, info) else ""
        _text(c, LETTERS_ARE + moved, left, floor, H_BODY, SOFT)
    _text(c, CAREFUL, left, floor - 4.6, H_NOTE, SOFT)
    scale = eskd.scale_text(layout.k)
    _strip(c, info, sheet, of, scale)
    c.showPage()
    return scale


def _to_tell(drawing: dict[str, Any], info: Info) -> bool:
    return bool(info.steps or info.notes or bought(drawing))


def _lists(
    c: Canvas, drawing: dict[str, Any], info: Info, left: float, right: float, lower: float, floor: float
) -> None:
    """Under the views: the lettered parts, what to buy and what to watch out for, in three columns."""
    third = (right - left - 16.0) / 3
    listed = _named(drawing, third - 6.0)
    y = _heading(c, "Детали", left, lower - 5.0, third)
    shown = listed if len(listed) <= MAX_LISTED + 1 else listed[:MAX_LISTED]
    for letter, text in shown:
        _text(c, letter, left + 1.6, y, H_BODY, INK, anchor="middle", bold=True)
        _text(c, text, left + 6.0, y, H_BODY, INK)
        y -= LINE_STEP
    if len(listed) > len(shown):
        _text(c, "Остальные — на листе «Детали».", left, y, H_BODY, SOFT)
    x = left + third + 8.0
    if bought(drawing):
        y = _heading(c, "Что купить", x, lower - 5.0, third)
        _lines(c, bought(drawing), x, y, third, floor, hang=3.0)
        x += third + 8.0
    if info.notes:
        y = _heading(c, "Обратите внимание", x, lower - 5.0, right - x)
        _warnings(c, info.notes, x, y, right - x if not bought(drawing) else third, floor)


MAX_LISTED = 8
LEGIBLE_WITH_LISTS = 1 / 10  # a piece shown smaller gets its views on sheets of their own
LEGIBLE = 1 / 20  # the scale wanted for views alone; more sheets are taken for it, one view a sheet at most
LISTS_TITLE = "Покупки и предупреждения"
LETTERS_ARE = "Буквы деталей — как в таблице «Детали для распила»."
LISTS_ARE = " Что купить и на что обратить внимание — на листе «{sheet}»."
TABLE = (
    ("", 10.0),
    ("Деталь", 78.0),
    ("Длина", 24.0),
    ("Ширина", 24.0),
    ("Толщина", 24.0),
    ("Материал", 80.0),
    ("Штук", 18.0),
)
TABLE_ROW = 7.2
TABLE_ROWS = 17


def parts(
    c: Canvas, drawing: dict[str, Any], info: Info, rows: list[dict[str, Any]], sheet: int, of: int, last: bool
) -> None:
    """The cut list: every board that is made, with its letter, sizes and material. The sheet to take
    to whoever saws."""
    left, right, top, floor = _top(c, info.title, "Детали для распила")
    names = letters(drawing)
    x = left
    for caption, width in TABLE:
        _text(
            c,
            caption,
            x + (width / 2 if width < 30 else 2.0),
            top - 4.0,
            H_BODY,
            SOFT,
            anchor="middle" if width < 30 else "start",
        )
        x += width
    c.setStrokeColorRGB(*INK)
    c.setLineWidth(OUTLINE)
    c.line(left, top - 6.0, x, top - 6.0)
    y = top - 6.0
    for line in rows:
        y -= TABLE_ROW
        long, mid, short = line["size_mm"]
        disc = line.get("outline") == "disc"
        cells = [
            names.get(line["position"], ""), line["name"], eskd.number(long), "Ø" if disc else eskd.number(mid),
            eskd.number(short), line["material"], str(line["quantity"]),
        ]  # fmt: skip
        at = left
        for index, ((_, width), cell) in enumerate(zip(TABLE, cells, strict=True)):
            centred = width < 30
            while cell and _width(cell, H_BODY) > width - 3.0:
                cell = cell[:-2] + "…"
            _text(
                c,
                cell,
                at + (width / 2 if centred else 2.0),
                y + 2.3,
                H_BODY,
                INK,
                anchor="middle" if centred else "start",
                bold=index == 0,
            )
            at += width
        c.setStrokeColorRGB(*RULE)
        c.setLineWidth(FINE)
        c.line(left, y, x, y)
    if last and y - 16.0 > floor + LINE_STEP:
        y = _heading(c, "Что купить", left, y - 12.0, x - left)
        _lines(c, bought(drawing), left, y, x - left, floor)
    note = "Размеры в миллиметрах, готовые, без припуска. Покажите этот лист тому, кто пилит."
    _text(c, note, left, floor - 4.6, H_NOTE, SOFT)
    _strip(c, info, sheet, of, "")
    c.showPage()


def cut_csv(drawing: dict[str, Any]) -> str:
    """The cut list as a table a saw shop opens in any spreadsheet: the same letters as the passport.
    Semicolons and a byte order mark, so a Russian Excel reads the columns and the letters."""
    names = letters(drawing)
    rows = ["Буква;Деталь;Длина, мм;Ширина, мм;Толщина, мм;Материал;Штук"]
    for line in drawing["specification"]:
        if line.get("bought"):
            continue
        long, mid, short = line["size_mm"]
        cells = [
            names.get(line["position"], ""), line["name"], eskd.number(long), eskd.number(mid), eskd.number(short),
            line["material"], str(line["quantity"]),
        ]  # fmt: skip
        rows.append(";".join(cell.replace(";", ",") for cell in cells))
    return "\ufeff" + "\r\n".join(rows) + "\r\n"


MAX_STEPS = 16


def assembly(c: Canvas, drawing: dict[str, Any], info: Info, sheet: int, of: int) -> None:
    """How to put it together, step by step, beside what to buy: the sheet a person keeps open while
    working. Parts are called by their names, as on the other sheets and in the cut list. Without steps
    it is the sheet of what to buy and what to watch out for, which the sizes sheets had no room for."""
    left, right, top, floor = _top(c, info.title, "Как собрать" if info.steps else LISTS_TITLE)
    wide = (right - left - 10.0) * 0.64 if info.steps else -10.0
    y = _heading(c, "По шагам", left, top - 2.0, wide) if info.steps else top
    for number, step in enumerate(info.steps[:MAX_STEPS], start=1):
        text = step.strip()
        if text[:2].rstrip(".").isdigit():  # a step that came numbered keeps one number, not two
            text = text.split(".", 1)[-1].strip() or text
        wrapped = _wrap(text, H_BODY, wide - 7.0)
        if y - LINE_STEP * (len(wrapped) - 1) < floor:
            break
        _text(c, f"{number}.", left, y, H_BODY, INK, bold=True)
        for line in wrapped:
            _text(c, line, left + 7.0, y, H_BODY, INK)
            y -= LINE_STEP
        y -= 1.0
    x = left + wide + 10.0
    y = _heading(c, "Что купить", x, top - 2.0, right - x)
    y = _lines(c, bought(drawing) or ["Только детали из таблицы распила."], x, y, right - x, floor, hang=3.0)
    if info.notes:
        y = _heading(c, "Внимание", x, y - 4.0, right - x)
        _warnings(c, info.notes, x, y, right - x, floor)
    _text(c, CAREFUL, left, floor - 4.6, H_NOTE, SOFT)
    _strip(c, info, sheet, of, "")
    c.showPage()


def album(path: Path, drawing: dict[str, Any], info: Info, pictures: list[Path] | None = None) -> list[dict[str, str]]:
    """Write the passport: how it looks, its sizes and what is inside, the cut list, how to assemble it."""
    _fonts()
    c = Canvas(str(path), pagesize=(PAGE_W * mm, PAGE_H * mm))
    c.setTitle(info.title)
    c.setAuthor(info.author or "Luna")
    made = [line for line in drawing["specification"] if not line.get("bought")]
    tables = [made[start : start + TABLE_ROWS] for start in range(0, len(made), TABLE_ROWS)] or [[]]
    shown = [picture for picture in pictures or [] if picture.is_file()]
    layouts = size_sheets(drawing, info)
    # The sheet of steps, or of what to buy and warnings when the sizes sheets had no room for them.
    last = info.steps or (not layouts[0].lists and _to_tell(drawing, info))
    total = (1 if shown else 0) + len(layouts) + len(tables) + (1 if last else 0)
    pages = []
    if shown:
        look(c, drawing, info, shown, 1, total)
        pages.append({"document": "Паспорт", "title": "Как это выглядит", "scale": ""})
    for index, layout in enumerate(layouts, start=1):
        part = f"{index} из {len(layouts)}" if len(layouts) > 1 else ""
        scale = sizes(c, drawing, info, layout, len(pages) + 1, total, part)
        title = "Размеры и что внутри" if layout.lists else "Размеры"
        pages.append({"document": "Паспорт", "title": title, "scale": scale})
    for index, rows in enumerate(tables):
        parts(c, drawing, info, rows, len(pages) + 1, total, index == len(tables) - 1)
        pages.append({"document": "Паспорт", "title": "Детали для распила", "scale": ""})
    if last:
        assembly(c, drawing, info, len(pages) + 1, total)
        pages.append({"document": "Паспорт", "title": "Как собрать" if info.steps else LISTS_TITLE, "scale": ""})
    c.save()
    return pages
