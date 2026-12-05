"""The project's passport: sheets a person who is not an engineer can read, and build from.

The strict set in eskd.py speaks to a design office: a title block with approvals, position numbers, a
specification form. Someone making a cabinet at home needs the same facts told the other way round: a
colour picture of the finished piece first, then the views with the few sizes that matter, the materials
shown as colours, what to buy, and what to watch out for, in words. What stays from the drawing office
is what keeps it true: real projections at a standard scale, sizes in millimetres outside the outline
with the overall size outermost, and the same numbers as the cut list.

The sheets are landscape A4. They do not claim to follow ЕСКД; the strict set remains for whoever asks.
"""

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
from lunagpt.cad.sheets import LOGO_DEFAULT, LOGO_FILE, _fonts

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
    size: str = ""  # «1200 × 2000 × 416 мм»
    author: str = ""
    date: str = ""
    notes: list[str] = field(default_factory=list)  # what to watch out for, in plain words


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
    for dim in view["dims"]:
        _size(c, dim, x0, y0, k, width, height)
    if view.get("title"):
        _text(c, view["title"], x0 + width / 2, y0 + height + _pad_above(view) - 4.0, H_BODY, SOFT, anchor="middle")


def _pad_above(view: dict[str, Any]) -> float:
    rows = eskd._rows(view)["above"]
    return (eskd.DIM_FIRST + eskd.DIM_STEP * (rows - 1) + 5.0 if rows else 2.0) + (8.0 if view.get("title") else 0.0)


def _size(c: Canvas, dim: dict[str, Any], x0: float, y0: float, k: float, width: float, height: float) -> None:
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
    if upright:
        _text(c, label, mx - 0.9, my, H_BODY, SIZE_INK, anchor="middle", angle=90)
    else:
        _text(c, label, mx, my + 0.9, H_BODY, SIZE_INK, anchor="middle")


def _picture(c: Canvas, picture: Path, x: float, y: float, w: float, h: float) -> None:
    """The colour picture, cut down to the piece itself so it fills its place on the sheet."""
    image = Image.open(picture).convert("RGBA")
    box = image.getchannel("A").getbbox()  # the piece stands on nothing: what is not empty is the piece
    if box is not None:
        image = image.crop(box)
    scale = min(w / image.width, h / image.height)
    draw_w, draw_h = image.width * scale, image.height * scale
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
        image.save(handle.name)
    try:
        c.drawImage(ImageReader(handle.name), x + (w - draw_w) / 2, y + (h - draw_h) / 2, draw_w, draw_h, mask="auto")
    finally:
        os.unlink(handle.name)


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


def shopping(drawing: dict[str, Any]) -> list[str]:
    """What is bought ready, each with how many; a count that is only an estimate says so."""
    lines = []
    for line in drawing["specification"]:
        if line.get("bought"):
            lines.append(f"{line['name']} — {line['quantity']} шт.")
    for item in drawing.get("items", []):
        note = f" ({item['note']})" if item.get("note") else ""
        lines.append(f"{item['name']} — {eskd.number(float(item['quantity']))} шт.{note}")
    return lines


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


def overview(c: Canvas, drawing: dict[str, Any], info: Info, picture: Path | None, sheet: int, of: int) -> str:
    """The first sheet: the finished piece in colour, its views with the overall sizes, what it is made
    of, what to buy and what to watch out for. Returns the scale the views were drawn at."""
    _page(c)
    left, right, top = EDGE + 6.0, PAGE_W - EDGE - 6.0, PAGE_H - EDGE - 6.0
    floor = EDGE + STRIP + 5.0
    column = 118.0  # the picture's column; the views take the rest
    _text(c, info.title, left, top - H_TITLE, H_TITLE, INK, bold=True)
    if info.size:
        _text(c, info.size, left, top - H_TITLE - 6.0, H_HEAD, SOFT)
    lower = floor + 44.0  # where the picture and the views end and the lists begin
    if picture is not None and picture.is_file():
        _picture(c, picture, left, lower + 2.0, column, top - H_TITLE - 12.0 - lower)
    views = [dict(view, marks=[], labels=[]) for view in drawing["sheets"][0]["views"]]
    for view in views:
        eskd.order_rows(view["dims"])
    room_x, room_w, room_h = left + column + 8.0, right - left - column - 8.0, top - lower - 2.0
    k, places = eskd.layout(views, room_w, room_h, all(view.get("whole", True) for view in views))
    for view, (x, y) in zip(views, places, strict=True):
        _view(c, view, room_x + x, lower + 2.0 + y, k)
    # The lists along the bottom: materials under the picture, shopping and warnings under the views.
    y = _heading(c, "Материалы", left, lower - 5.0, column)
    for material in materials(drawing)[:5]:
        c.setFillColorRGB(*[float(v) for v in material["color"]])
        c.setStrokeColorRGB(*RULE)
        c.roundRect(left, y - 1.2, 6.0, 4.4, 0.8, stroke=1, fill=1)
        _text(c, material["name"], left + 8.5, y, H_BODY, INK, bold=True)
        used = ", ".join(dict.fromkeys(material["parts"]))
        room = column - 8.5 - _width(material["name"], H_BODY, bold=True) - 3.0
        while used and _width(f"— {used}", H_BODY) > room:
            used = used.rsplit(",", 1)[0] + "…" if "," in used else ""
        if used:
            _text(c, f"— {used}", left + 8.5 + _width(material["name"], H_BODY, bold=True) + 2.0, y, H_BODY, SOFT)
        y -= LINE_STEP + 1.4
    buy_w = (room_w - 8.0) * 0.42
    y = _heading(c, "Что купить", room_x, lower - 5.0, buy_w)
    for line in shopping(drawing):
        for index, wrapped in enumerate(_wrap(line, H_BODY, buy_w - 3.0)):
            if y < floor + 1.0:
                break
            _text(c, wrapped, room_x + (3.0 if index else 0.0), y, H_BODY, INK)
            y -= LINE_STEP
    if info.notes:
        x, note_w = room_x + buy_w + 8.0, room_w - buy_w - 8.0
        y = _heading(c, "Обратите внимание", x, lower - 5.0, note_w)
        for note in info.notes:
            lines = _wrap(note, H_BODY, note_w - 5.0)
            if y - LINE_STEP * (len(lines) - 1) < floor + 1.0:
                break  # a warning is printed whole or not at all, never cut short
            c.setFillColorRGB(*WARN)
            c.circle(x + 1.2, y + 1.1, 1.2, stroke=0, fill=1)
            for wrapped in lines:
                _text(c, wrapped, x + 4.2, y, H_BODY, INK)
                y -= LINE_STEP
            y -= 1.2
    _text(c, CAREFUL, left, floor - 2.4, H_NOTE, SOFT)
    scale = eskd.scale_text(k)
    _strip(c, info, sheet, of, scale)
    c.showPage()
    return scale


def album(path: Path, drawing: dict[str, Any], info: Info, picture: Path | None = None) -> list[dict[str, str]]:
    """Write the passport. For now it is the first sheet alone."""
    _fonts()
    c = Canvas(str(path), pagesize=(PAGE_W * mm, PAGE_H * mm))
    c.setTitle(info.title)
    c.setAuthor(info.author or "Luna")
    scale = overview(c, drawing, info, picture, 1, 1)
    c.save()
    return [{"document": "Паспорт", "title": "Общий вид", "scale": scale}]
