"""The printable side of a project: A4 pages with a frame, a title, the views drawn as vector lines with
their sizes, the cut list, what to buy and how to assemble it.

Two documents share one look, so the album is the sketch grown up:

- the sketch, made before the person agrees: the overview sheet and each view on its own page;
- the album, made after: a cover with the realistic picture, more pictures, the same view pages, the
  cut list for a cutting shop, the shopping list, the assembly steps and what the files are for.

Every page says which sheet of how many it is. Views come from FreeCAD as lines (in_freecad.py), so
they print sharp at any size; only the realistic pictures are raster.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from lunagpt.cad.jobs import Part
from lunagpt.cad.kit import Kit
from lunagpt.cad.materials import SHEETS

FONT_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu", "/usr/share/fonts/TTF")
FONT, BOLD = "LunaSans", "LunaSans-Bold"
SCALES = (1, 2, 2.5, 4, 5, 10, 15, 20, 25, 40, 50, 75, 100)  # 1:n, the usual drawing scales
MARGIN = 10 * mm
HEADER = 12 * mm
FOOTER = 9 * mm
INK = colors.Color(0.1, 0.1, 0.1)
FAINT = colors.Color(0.62, 0.62, 0.62)
ROWS_PER_PAGE = 26
VIEW_TITLES = {"front": "Вид спереди", "side": "Вид сбоку", "top": "Вид сверху", "iso": "Объёмный вид"}
NOT_A_SPECIALIST = (
    "Проект составлен автоматически и не заменяет профильного специалиста. Перед покупкой материалов и "
    "сборкой, а для нагруженных и детских изделий обязательно, проконсультируйтесь с мебельщиком или инженером."
)
ESTIMATE = "Количество крепежа и листов примерное: его считают по стыкам модели, цех уточнит раскрой."
FILES_HELP = (
    ("…_albom.pdf", "этот альбом: напечатать и взять с собой в цех и в магазин"),
    ("…_spec.csv", "список деталей таблицей: открыть в Excel, отправить в цех на распил"),
    ("dxf/…", "контур каждой детали для станка, если цех их принимает"),
    ("….step", "точная 3D-модель для инженера"),
    ("….usdz", "3D для iPhone и iPad: сохранить в «Файлы», открыть, нажать «AR» и примерить на месте"),
    ("….glb", "3D для Android и для просмотра в браузере"),
)


def _fonts() -> None:
    if FONT in pdfmetrics.getRegisteredFontNames():
        return
    for folder in FONT_DIRS:
        regular, bold = Path(folder) / "DejaVuSans.ttf", Path(folder) / "DejaVuSans-Bold.ttf"
        if regular.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont(FONT, str(regular)))
            pdfmetrics.registerFont(TTFont(BOLD, str(bold)))
            return
    raise RuntimeError("DejaVu Sans is not installed: the sheets need a font with Cyrillic letters")


def pick_scale(size_mm: tuple[float, float], room_pt: tuple[float, float]) -> float:
    """The largest usual scale 1:n at which a view of this size fits the room on the page."""
    for n in SCALES:
        if size_mm[0] * mm / n <= room_pt[0] and size_mm[1] * mm / n <= room_pt[1]:
            return n
    return SCALES[-1]


@dataclass(frozen=True)
class Info:
    """What every page says about the project."""

    title: str  # as the person named it
    project: str  # P007-shkaf-prihozhaya
    version: int
    date: str  # 04.12.2026
    width_mm: float
    height_mm: float
    depth_mm: float
    decor: str  # Дуб светлый
    summary: str = ""  # one or two sentences in plain words
    author: str = ""  # the person whose project it is, as Luna calls them

    @property
    def overall(self) -> str:
        return f"{self.width_mm:g} × {self.height_mm:g} × {self.depth_mm:g} мм (ширина × высота × глубина)"


Draw = Callable[[Canvas, float, float], None]  # draws inside the frame of a page of this width and height


@dataclass
class _Page:
    title: str
    draw: Draw
    wide: bool = True  # landscape
    scale: float | None = None


@dataclass
class _Book:
    info: Info
    pages: list[_Page] = field(default_factory=list)

    def add(self, title: str, draw: Draw, wide: bool = True, scale: float | None = None) -> None:
        self.pages.append(_Page(title, draw, wide, scale))

    def write(self, path: Path, document: str) -> int:
        _fonts()
        canvas = Canvas(str(path), pagesize=A4)
        canvas.setTitle(f"{self.info.title}: {document}, версия {self.info.version}")
        canvas.setAuthor(self.info.author or "Luna")
        canvas.setCreator("Luna")
        for number, page in enumerate(self.pages, start=1):
            width, height = landscape(A4) if page.wide else A4
            canvas.setPageSize((width, height))
            canvas.setStrokeColor(INK)
            canvas.setFillColor(INK)
            canvas.setLineWidth(0.8)
            canvas.rect(MARGIN, MARGIN, width - 2 * MARGIN, height - 2 * MARGIN)
            canvas.line(MARGIN, height - MARGIN - HEADER, width - MARGIN, height - MARGIN - HEADER)
            canvas.line(MARGIN, MARGIN + FOOTER, width - MARGIN, MARGIN + FOOTER)
            after_logo = _logo(canvas, MARGIN + 4 * mm, height - MARGIN - HEADER / 2)
            canvas.setFont(BOLD, 12)
            canvas.drawString(after_logo + 5 * mm, height - MARGIN - 8 * mm, self.info.title)
            canvas.setFont(FONT, 11)
            canvas.drawRightString(width - MARGIN - 4 * mm, height - MARGIN - 8 * mm, page.title)
            canvas.setFont(FONT, 8.5)
            left = f"{document} · {self.info.project} · версия {self.info.version} · {self.info.date}"
            if self.info.author:
                left = f"Автор: {self.info.author} · {left}"
            if page.scale is not None:
                left += f" · масштаб 1:{page.scale:g}"
            canvas.drawString(MARGIN + 4 * mm, MARGIN + 3 * mm, left)
            canvas.drawRightString(width - MARGIN - 4 * mm, MARGIN + 3 * mm, f"Лист {number} из {len(self.pages)}")
            canvas.saveState()
            canvas.translate(MARGIN, MARGIN + FOOTER)
            page.draw(canvas, width - 2 * MARGIN, height - 2 * MARGIN - HEADER - FOOTER)
            canvas.restoreState()
            canvas.showPage()
        canvas.save()
        return len(self.pages)


LOGO_NIGHT = colors.Color(0.16, 0.19, 0.36)
LOGO_FILE = "CAD_LOGO"  # the environment variable naming Luna's picture; scripts/cad-logo.py fetches it
LOGO_DEFAULT = "/opt/brand/logo.png"


def _logo(canvas: Canvas, x: float, middle: float) -> float:
    """Luna's mark in the header: her picture in a circle, or a drawn crescent where the picture is
    not installed, then the name. Returns where it ends."""
    radius = 4.2 * mm
    picture = Path(os.environ.get(LOGO_FILE, LOGO_DEFAULT))
    canvas.saveState()
    if picture.is_file():
        canvas.saveState()
        clip = canvas.beginPath()
        clip.circle(x + radius, middle, radius)
        canvas.clipPath(clip, stroke=0, fill=0)
        canvas.drawImage(ImageReader(str(picture)), x, middle - radius, 2 * radius, 2 * radius)
        canvas.restoreState()
    else:
        canvas.setFillColor(LOGO_NIGHT)
        canvas.circle(x + radius, middle, radius * 0.75, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.circle(x + radius + 1.25 * mm, middle + 0.9 * mm, radius * 0.65, stroke=0, fill=1)
    canvas.setFillColor(LOGO_NIGHT)
    canvas.setStrokeColor(LOGO_NIGHT)
    canvas.setFont(BOLD, 12.5)
    canvas.drawString(x + 2 * radius + 1.5 * mm, middle - 1.6 * mm, "Luna")
    end = x + 2 * radius + 1.5 * mm + pdfmetrics.stringWidth("Luna", BOLD, 12.5)
    canvas.setLineWidth(0.5)
    canvas.line(end + 2.5 * mm, middle - 3.5 * mm, end + 2.5 * mm, middle + 3.5 * mm)
    canvas.restoreState()
    return float(end)


def _arrow_line(canvas: Canvas, x1: float, y1: float, x2: float, y2: float) -> None:
    """A dimension line with a short slanted tick at each end, as on a building drawing."""
    canvas.line(x1, y1, x2, y2)
    tick = 1.4 * mm
    for x, y in ((x1, y1), (x2, y2)):
        canvas.line(x - tick, y - tick, x + tick, y + tick)


def _view(canvas: Canvas, view: dict[str, Any], x: float, y: float, n: float, sizes: bool = True) -> None:
    """One view with its bottom left corner at x, y, at scale 1:n, with its two overall sizes."""
    unit = mm / n
    canvas.saveState()
    canvas.setLineCap(1)
    canvas.setStrokeColor(FAINT)
    canvas.setLineWidth(0.35)
    canvas.setDash(2.2, 1.6)
    for line in view["hidden"]:
        path = canvas.beginPath()
        path.moveTo(x + line[0][0] * unit, y + line[0][1] * unit)
        for px, py in line[1:]:
            path.lineTo(x + px * unit, y + py * unit)
        canvas.drawPath(path)
    canvas.setDash()
    canvas.setStrokeColor(INK)
    canvas.setLineWidth(0.9)
    for line in view["visible"]:
        path = canvas.beginPath()
        path.moveTo(x + line[0][0] * unit, y + line[0][1] * unit)
        for px, py in line[1:]:
            path.lineTo(x + px * unit, y + py * unit)
        canvas.drawPath(path)
    if sizes:
        width, height = view["size"][0] * unit, view["size"][1] * unit
        gap = 7 * mm
        canvas.setLineWidth(0.35)
        canvas.setFillColor(INK)
        canvas.setFont(FONT, 9)
        canvas.line(x, y - 1 * mm, x, y - gap - 1.5 * mm)
        canvas.line(x + width, y - 1 * mm, x + width, y - gap - 1.5 * mm)
        _arrow_line(canvas, x, y - gap, x + width, y - gap)
        canvas.drawCentredString(x + width / 2, y - gap + 1.2 * mm, f"{view['size'][0]:g}")
        canvas.line(x - 1 * mm, y, x - gap - 1.5 * mm, y)
        canvas.line(x - 1 * mm, y + height, x - gap - 1.5 * mm, y + height)
        _arrow_line(canvas, x - gap, y, x - gap, y + height)
        canvas.saveState()
        canvas.translate(x - gap - 1.2 * mm, y + height / 2)
        canvas.rotate(90)
        canvas.drawCentredString(0, 0, f"{view['size'][1]:g}")
        canvas.restoreState()
    canvas.restoreState()


SIZE_ROOM = 12 * mm  # what the size lines and numbers need left of and below a view


def _picture(canvas: Canvas, path: Path, x: float, y: float, width: float, height: float) -> None:
    """A raster picture fitted into a box, centred, keeping its proportions."""
    image = ImageReader(str(path))
    iw, ih = image.getSize()
    ratio = min(width / iw, height / ih)
    canvas.drawImage(
        image, x + (width - iw * ratio) / 2, y + (height - ih * ratio) / 2, iw * ratio, ih * ratio, mask="auto"
    )


def _text(canvas: Canvas, text: str, x: float, top: float, width: float, size: float = 10, bold: bool = False) -> float:
    """Wrapped text from `top` downwards; returns where it ended."""
    style = ParagraphStyle("p", fontName=BOLD if bold else FONT, fontSize=size, leading=size * 1.35, textColor=INK)
    paragraph = Paragraph(text.replace("&", "&amp;").replace("<", "&lt;"), style)
    _, height = paragraph.wrap(width, 10_000)
    paragraph.drawOn(canvas, x, top - height)
    return float(top - height)


def _overview(book: _Book, drawing: dict[str, Any], thumbnail: Path | None) -> None:
    """Front and side side by side, the top under the front, all at one scale; facts on the right."""
    info = book.info
    front, side, top = drawing["front"], drawing["side"], drawing["top"]
    width, height = landscape(A4)[0] - 2 * MARGIN, landscape(A4)[1] - 2 * MARGIN - HEADER - FOOTER
    column = 78 * mm  # the facts and the small picture
    between = 16 * mm
    room = (width - column - 2 * SIZE_ROOM - between - 12 * mm, height - 2 * SIZE_ROOM - between - 14 * mm)
    n = pick_scale((front["size"][0] + side["size"][0], front["size"][1] + top["size"][1]), room)
    unit = mm / n

    def draw(canvas: Canvas, width: float, height: float) -> None:
        left = 6 * mm + SIZE_ROOM
        upper = height - 8 * mm - front["size"][1] * unit  # the bottom of the front view
        canvas.setFont(FONT, 8.5)
        canvas.setFillColor(FAINT)
        for view, x, y, name in (
            (front, left, upper, "front"),
            (side, left + front["size"][0] * unit + SIZE_ROOM + between, upper, "side"),
            (top, left, upper - between - SIZE_ROOM - top["size"][1] * unit, "top"),
        ):
            _view(canvas, view, x, y, n)
            canvas.setFont(FONT, 8.5)
            canvas.setFillColor(FAINT)
            canvas.drawString(x, y + view["size"][1] * unit + 1.5 * mm, VIEW_TITLES[name])
        canvas.setFillColor(INK)
        x = width - column
        canvas.setLineWidth(0.5)
        canvas.line(x - 4 * mm, 0, x - 4 * mm, height)
        y = height - 6 * mm
        if thumbnail is not None and thumbnail.exists():
            _picture(canvas, thumbnail, x, y - 62 * mm, column - 4 * mm, 62 * mm)
            y -= 68 * mm
        y = _text(canvas, "Габариты", x, y, column - 4 * mm, 9, bold=True)
        y = _text(canvas, info.overall, x, y - 1 * mm, column - 4 * mm, 10) - 4 * mm
        y = _text(canvas, "Материал", x, y, column - 4 * mm, 9, bold=True)
        y = _text(canvas, info.decor, x, y - 1 * mm, column - 4 * mm, 10) - 4 * mm
        if info.summary:
            y = _text(canvas, "Что это", x, y, column - 4 * mm, 9, bold=True)
            _text(canvas, info.summary, x, y - 1 * mm, column - 4 * mm, 10)

    book.add("Общий лист", draw, wide=True, scale=n)


def _single(book: _Book, drawing: dict[str, Any], name: str) -> None:
    """One view as large as the page allows; the page turns to suit a tall or a wide view."""
    view = drawing[name]
    wide = view["size"][0] > view["size"][1]
    page = landscape(A4) if wide else A4
    width, height = page[0] - 2 * MARGIN, page[1] - 2 * MARGIN - HEADER - FOOTER
    sizes = name != "iso"  # the sizes of a turned view are not sizes of the furniture
    edge = SIZE_ROOM + 8 * mm
    n = pick_scale((view["size"][0], view["size"][1]), (width - 2 * edge, height - 2 * edge))

    def draw(canvas: Canvas, width: float, height: float) -> None:
        x = (width - view["size"][0] * mm / n) / 2 + (SIZE_ROOM / 2 if sizes else 0)
        y = (height - view["size"][1] * mm / n) / 2 + (SIZE_ROOM / 2 if sizes else 0)
        _view(canvas, view, x, y, n, sizes)

    book.add(VIEW_TITLES[name], draw, wide=wide, scale=n if sizes else None)


def sketch_pdf(path: Path, info: Info, drawing: dict[str, Any], thumbnail: Path | None = None) -> int:
    """The sketch the person looks at before agreeing; returns the number of pages."""
    book = _Book(info)
    _overview(book, drawing, thumbnail)
    for name in ("front", "side", "top"):
        _single(book, drawing, name)
    return book.write(path, "Эскиз")


def _table(book: _Book, title: str, header: list[str], rows: list[list[str]], widths: list[float], note: str) -> None:
    for start in range(0, max(len(rows), 1), ROWS_PER_PAGE):
        chunk = rows[start : start + ROWS_PER_PAGE]
        more = f" (продолжение, строки {start + 1}–{start + len(chunk)})" if start else ""

        def draw(canvas: Canvas, width: float, height: float, chunk: list[list[str]] = chunk) -> None:
            table = Table([header, *chunk], colWidths=[w * mm for w in widths], rowHeights=6.2 * mm)
            table.setStyle(
                TableStyle(
                    [
                        ("FONT", (0, 0), (-1, 0), BOLD, 9),
                        ("FONT", (0, 1), (-1, -1), FONT, 9),
                        ("GRID", (0, 0), (-1, -1), 0.4, INK),
                        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.9, 0.9, 0.9)),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("ALIGN", (0, 0), (0, -1), "CENTER"),
                    ]
                )
            )
            _, table_height = table.wrap(width, height)
            table.drawOn(canvas, 6 * mm, height - 6 * mm - table_height)
            if note:
                _text(canvas, note, 6 * mm, height - 12 * mm - table_height, width - 12 * mm, 9)

        book.add(title + more, draw, wide=True)


def _lines(book: _Book, title: str, lines: list[str], numbered: bool) -> None:
    """A list of sentences, wrapped, flowing onto as many pages as it needs."""
    width, height = landscape(A4)[0] - 2 * MARGIN - 12 * mm, landscape(A4)[1] - 2 * MARGIN - HEADER - FOOTER - 12 * mm
    _fonts()
    style = ParagraphStyle("p", fontName=FONT, fontSize=11, leading=15)
    pages: list[list[str]] = [[]]
    used = 0.0
    for index, line in enumerate(lines, start=1):
        text = f"{index}. {line}" if numbered else line
        needed = Paragraph(text.replace("&", "&amp;").replace("<", "&lt;"), style).wrap(width, 10_000)[1] + 3 * mm
        if used + needed > height and pages[-1]:
            pages.append([])
            used = 0.0
        pages[-1].append(text)
        used += needed
    for number, chunk in enumerate(pages, start=1):

        def draw(canvas: Canvas, width: float, height: float, chunk: list[str] = chunk) -> None:
            y = height - 6 * mm
            for text in chunk:
                y = _text(canvas, text, 6 * mm, y, width - 12 * mm, 11) - 3 * mm

        book.add(title if number == 1 else f"{title} (продолжение)", draw, wide=True)


def shopping_lines(kit: Kit) -> list[str]:
    """The shopping list in the words of a hardware shop."""
    lines = [f"{SHEETS[code].title}: {count} лист(а) размером {SHEETS[code].sheet_mm[0]}×{SHEETS[code].sheet_mm[1]} мм"
             for code, count in kit.sheets.items()]  # fmt: skip
    if kit.edge_m:
        lines.append(f"Кромка в цвет плиты: {kit.edge_m:g} м (с запасом 10%)".replace(".", ","))
    for count, name in (
        (kit.confirmats, "Конфирмат (евровинт) 7×50 мм и столько же заглушек в цвет"),
        (kit.shelf_supports, "Полкодержатель"),
        (kit.back_nails, "Гвоздь или саморез 3×16 мм для задней стенки"),
        (kit.hinges, "Петля мебельная накладная с доводчиком"),
        (kit.handles, "Ручка мебельная"),
    ):
        if count:
            lines.append(f"{name}: {count} шт.")
    return lines


def album_pdf(
    path: Path,
    info: Info,
    drawing: dict[str, Any],
    photos: list[Path],
    parts: list[Part],
    kit: Kit,
    assembly: list[str],
) -> int:
    """The finished project to print and take to the shop; returns the number of pages."""
    book = _Book(info)
    shown = [p for p in photos if p.exists()]

    def cover(canvas: Canvas, width: float, height: float) -> None:
        text_width = 86 * mm
        if shown:
            _picture(canvas, shown[0], 4 * mm, 4 * mm, width - text_width - 12 * mm, height - 8 * mm)
        x = width - text_width
        y = _text(canvas, info.title, x, height - 10 * mm, text_width - 6 * mm, 18, bold=True) - 6 * mm
        y = _text(canvas, info.overall, x, y, text_width - 6 * mm, 11) - 3 * mm
        y = _text(canvas, f"Материал: {info.decor}", x, y, text_width - 6 * mm, 11) - 3 * mm
        y = _text(canvas, f"Деталей: {len(parts)}", x, y, text_width - 6 * mm, 11) - 3 * mm
        if info.author:
            y = _text(canvas, f"Автор: {info.author}", x, y, text_width - 6 * mm, 11) - 3 * mm
        y -= 3 * mm
        if info.summary:
            _text(canvas, info.summary, x, y, text_width - 6 * mm, 10.5)

    book.add("Проект", cover, wide=True)
    for start in range(1, len(shown), 2):
        pair = shown[start : start + 2]

        def more(canvas: Canvas, width: float, height: float, pair: list[Path] = pair) -> None:
            each = (width - 12 * mm) / len(pair)
            for index, photo in enumerate(pair):
                _picture(canvas, photo, 4 * mm + index * (each + 4 * mm), 4 * mm, each, height - 8 * mm)

        book.add("Как это выглядит", more, wide=True)
    _overview(book, drawing, None)
    for name in ("iso", "front", "side", "top"):
        _single(book, drawing, name)
    rows = [
        [str(i), p.title, SHEETS[p.material].title, f"{p.length_mm:g}", f"{p.width_mm:g}",
         str(p.edges_long), str(p.edges_short), str(p.quantity)]
        for i, p in enumerate(parts, start=1)
    ]  # fmt: skip
    _table(
        book,
        "Список деталей для цеха",
        ["№", "Деталь", "Материал", "Длина, мм", "Ширина, мм", "Кромка по длине", "Кромка по ширине", "Кол-во"],
        rows,
        [10, 64, 52, 26, 26, 36, 36, 15],
        "Кромка: на сколько длинных и коротких сторон детали её клеят. Отдайте этот лист в цех на распил и кромление.",
    )
    _lines(book, "Что купить", [*shopping_lines(kit), "", ESTIMATE], numbered=False)
    if assembly:
        _lines(book, "Порядок сборки", assembly, numbered=True)
    _lines(
        book,
        "Файлы проекта",
        [*(f"{name} — {what}" for name, what in FILES_HELP), "", NOT_A_SPECIALIST],
        numbered=False,
    )
    return book.write(path, "Альбом проекта")
