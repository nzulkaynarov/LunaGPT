"""A box of boards built from the sizes a person gave: a cabinet, a shelf unit, a wardrobe, a kitchen module.

Nothing here is designed by a model. The person says what the piece is and how big; this turns the
numbers into boards by one fixed scheme, says where the result goes against a norm, and writes the model
script the CAD worker runs, with the sheets a maker needs already planned. The same numbers always give
the same piece.

The scheme: two sides the full height; the top and the bottom between them; upright partitions between
the top and the bottom; shelves between the uprights; a thin back nailed on behind; doors laid over the
front; an optional plinth board under the bottom, set back from the front.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

BACK_MM = 4.0  # the hardboard back
DOOR_GAP_MM = 2.0  # ГОСТ 16371-2014, п. 5.2.2: a door's gap is at most 2 mm a side
HANDLE_MM = (12.0, 26.0, 160.0)  # a plain bar handle: across, standing off the door, tall
HANDLE_EDGE_MM = 45.0  # from the door's opening edge, and from its top on a low door
OPEN_DEGREES = 112.0
SHELF_SETBACK_MM = 20.0  # a shelf behind a door stops short of it
PLINTH_SETBACK_MM = 50.0  # ГОСТ 13025.1-85, п. 10: a plinth is set back at least 50 mm
# What a shelf carries, as ГОСТ 19882 loads it, in newtons per square metre.
LOADS = {"books": 1200.0, "dishes": 600.0, "clothes": 600.0, "things": 200.0}
HOLDS = {"books": "книги", "dishes": "посуда", "clothes": "одежда и бельё", "things": "лёгкие вещи"}
# ГОСТ 10632-2014, табл. 4: chipboard 13-20 mm thick bends with a modulus of at least 1600 MPa.
CHIPBOARD_PA, CHIPBOARD_MM = 1.6e9, (13.0, 20.0)
SAG = 1 / 200  # ГОСТ 16371-2014, п. 5.2.30: a shelf may sag 5 mm per metre
TALL_MM = 1500.0

Holds = Literal["books", "dishes", "clothes", "things"]


class Carcass(BaseModel):
    """The piece as the person described it. Sizes are overall, in millimetres; the depth is that of
    the body with its back, doors come on top of it."""

    title: str
    width: float = Field(ge=200, le=3000)
    height: float = Field(ge=200, le=2800)
    depth: float = Field(ge=150, le=900)
    board: float = Field(default=16.0, ge=10, le=40)  # thickness of the boards
    material: str = "ЛДСП 16 мм"
    door_material: str | None = None  # when the doors are of another board or finish than the body
    partitions: int = Field(default=0, ge=0, le=6)  # uprights inside; sections are one more
    shelves: int = Field(default=0, ge=0, le=12)  # in every section
    back: bool = True
    doors: int = Field(default=0, ge=0, le=6)
    plinth: float = Field(default=0.0, ge=0, le=200)
    holds: Holds = "things"
    color: tuple[float, float, float] = (0.82, 0.71, 0.55)
    door_color: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class Board:
    name: str
    size: tuple[float, float, float]  # along the width, the depth and the height
    at: tuple[float, float, float]
    material: str
    kind: Literal["body", "back", "door", "handle"] = "body"
    hinge: Literal["", "left", "right"] = ""  # the side a door hangs on; a handle goes with its door


@dataclass(frozen=True)
class Advice:
    """Where the piece goes against a norm or good practice, in words for someone who is not a joiner."""

    text: str
    source: str  # the norm with its clause, or «практика», or «расчёт»
    kind: Literal["norm", "calculation", "practice"]


def _body_depth(spec: Carcass) -> float:
    return spec.depth - (BACK_MM if spec.back else 0.0)


def section_width(spec: Carcass) -> float:
    """The clear width between two uprights."""
    return (spec.width - 2 * spec.board - spec.partitions * spec.board) / (spec.partitions + 1)


def shelf_gap(spec: Carcass) -> float:
    """The clear height between two shelves, or between a shelf and the top or bottom."""
    inside = spec.height - spec.plinth - 2 * spec.board
    return (inside - spec.shelves * spec.board) / (spec.shelves + 1)


def boards(spec: Carcass) -> list[Board]:
    """Every board of the piece, where it stands. X runs along the width, Y from the front to the back,
    Z up from the floor; doors stand in front of Y = 0."""
    t, w, h, d = spec.board, spec.width, spec.height, _body_depth(spec)
    clear, gap = section_width(spec), shelf_gap(spec)
    if clear < 100 or gap < 60:
        raise ValueError("the sections come out too small: fewer partitions or shelves, or a larger piece")
    out = [
        Board("Боковина левая", (t, d, h), (0, 0, 0), spec.material),
        Board("Боковина правая", (t, d, h), (w - t, 0, 0), spec.material),
        Board("Дно", (w - 2 * t, d, t), (t, 0, spec.plinth), spec.material),
        Board("Крышка", (w - 2 * t, d, t), (t, 0, h - t), spec.material),
    ]
    if spec.plinth:
        out.append(Board("Цоколь", (w - 2 * t, t, spec.plinth), (t, PLINTH_SETBACK_MM, 0), spec.material))
    for index in range(spec.partitions):
        x = t + (index + 1) * clear + index * t
        upright = (t, d, h - spec.plinth - 2 * t)
        out.append(Board(f"Перегородка {index + 1}", upright, (x, 0, spec.plinth + t), spec.material))
    setback = SHELF_SETBACK_MM if spec.doors else 0.0
    for section in range(spec.partitions + 1):
        x = t + section * (clear + t)
        for index in range(spec.shelves):
            z = spec.plinth + t + (index + 1) * gap + index * t
            name = f"Полка {section * spec.shelves + index + 1}"
            out.append(Board(name, (clear, d - setback, t), (x, setback, z), spec.material))
    if spec.back:
        size = (w - 4, BACK_MM, h - spec.plinth - 4)
        out.append(Board("Задняя стенка", size, (2, d, spec.plinth + 2), "ХДФ 4 мм", "back"))
    if spec.doors:
        door_w = (w - DOOR_GAP_MM * (spec.doors + 1)) / spec.doors
        door_h = h - spec.plinth - 2 * DOOR_GAP_MM
        for index in range(spec.doors):
            x = DOOR_GAP_MM + index * (door_w + DOOR_GAP_MM)
            at = (x, -t, spec.plinth + DOOR_GAP_MM)
            # Doors hang in pairs that open away from each other; a single door hangs on the left.
            hinge: Literal["left", "right"] = "left" if index % 2 == 0 else "right"
            board = spec.door_material or spec.material
            out.append(Board(f"Дверь {index + 1}", (door_w, t, door_h), at, board, "door", hinge))
            # A tall door is pulled at hand height, a low one near its top edge.
            low = 1000.0 - HANDLE_MM[2] / 2 if door_h > 1200 else at[2] + door_h - HANDLE_EDGE_MM - HANDLE_MM[2]
            from_edge = door_w - HANDLE_EDGE_MM - HANDLE_MM[0] if hinge == "left" else HANDLE_EDGE_MM
            grip = (x + from_edge, -t - HANDLE_MM[1], low)
            out.append(Board(f"Ручка {index + 1}", HANDLE_MM, grip, "металл", "handle", hinge))
    return out


def facts(spec: Carcass) -> list[str]:
    """What the piece is, in a few short lines a person takes in at a glance."""
    sections = spec.partitions + 1
    out = [f"{spec.width:g} × {spec.height:g} × {spec.depth + (spec.board if spec.doors else 0):g} мм"]
    if sections > 1:
        out.append(f"Секций: {sections}, каждая {section_width(spec):.0f} мм шириной")
    if spec.shelves:
        out.append(f"Полок: {spec.shelves * sections}, между ними {shelf_gap(spec):.0f} мм")
    if spec.doors:
        out.append(f"Дверей: {spec.doors}")
    if spec.plinth:
        out.append(f"Цоколь {spec.plinth:g} мм")
    return out


def shelf_limit(spec: Carcass) -> float | None:
    """The longest shelf of this board that sags no more than the norm allows under what it holds:
    a freely lying shelf under an even load, 5·q·L⁴ / (384·E·I) ≤ L/200. Creep is not counted, so the
    real limit is somewhat shorter. None when the board is not chipboard of a thickness the standard
    gives a modulus for."""
    if not CHIPBOARD_MM[0] <= spec.board <= CHIPBOARD_MM[1]:
        return None
    thickness = spec.board / 1000
    limit = (384 * CHIPBOARD_PA * thickness**3 * SAG / (60 * LOADS[spec.holds])) ** (1 / 3)
    return float(round(limit * 100) * 10)  # in mm, to the nearest centimetre


def advice(spec: Carcass) -> list[Advice]:
    out = []
    clear, gap, limit = section_width(spec), shelf_gap(spec), shelf_limit(spec)
    if spec.shelves and limit is not None and clear > limit:
        out.append(
            Advice(
                f"Полка {clear:.0f} мм под «{HOLDS[spec.holds]}» прогнётся: для плиты {spec.board:.0f} мм предел "
                f"около {limit:.0f} мм. Добавьте перегородку или возьмите плиту толще.",
                "расчёт по норме прогиба ГОСТ 16371-2014, п. 5.2.30",
                "calculation",
            )
        )
    if spec.shelves and spec.holds == "books" and not 180 <= gap <= 390:
        out.append(
            Advice(
                f"Между полками {gap:.0f} мм. Для книг норма — от 180 до 390 мм.",
                "ГОСТ 13025.1-85, п. 5",
                "norm",
            )
        )
    if spec.holds == "books" and not 140 <= _body_depth(spec) <= 440:
        out.append(
            Advice(
                f"Глубина {_body_depth(spec):.0f} мм. Для книг норма — от 140 до 440 мм.",
                "ГОСТ 13025.1-85, п. 5",
                "norm",
            )
        )
    if spec.shelves and spec.holds == "clothes" and gap < 170:
        out.append(
            Advice(
                f"Между полками {gap:.0f} мм. Для белья норма — не меньше 170 мм.", "ГОСТ 13025.1-85, п. 3.1", "norm"
            )
        )
    if spec.height >= TALL_MM:
        out.append(
            Advice(
                "Вещь высокая: прикрепите её к стене, чтобы не опрокинулась. Это совет, а не норма.",
                "практика",
                "practice",
            )
        )
    return out


def _vector(point: tuple[float, float, float]) -> str:
    return "(" + ", ".join(f"{value:g}" for value in point) + ")"


def script(spec: Carcass) -> str:
    """The model script for the CAD worker: the boards, then the sheets, sizes, bought things and
    requirements a maker needs. It is plain text a person can open and change by hand."""
    t, w, h = spec.board, spec.width, spec.height
    body, door = spec.color, spec.door_color or spec.color
    colors = {"body": body, "back": (0.93, 0.93, 0.9), "door": door, "handle": (0.12, 0.12, 0.13)}
    lines = [f"# {spec.title}: {w:g} × {h:g} × {spec.depth:g} мм. Собрано по размерам, без догадок."]
    for board in boards(spec):
        dx, dy, dz = board.size
        bought = ", bought=True" if board.kind == "handle" else ""
        lines.append(
            f"show(Part.makeBox({dx:g}, {dy:g}, {dz:g}, App.Vector{_vector(board.at)}), {board.name!r}, "
            f"color={colors[board.kind]!r}, material={board.material!r}{bought})"
        )
    for board in boards(spec):  # how the doors stand when the piece is shown in use
        if not board.hinge:
            continue
        leaf = next(b for b in boards(spec) if b.kind == "door" and b.name.split()[-1] == board.name.split()[-1])
        edge = leaf.at[0] if board.hinge == "left" else leaf.at[0] + leaf.size[0]
        swing = -OPEN_DEGREES if board.hinge == "left" else OPEN_DEGREES
        lines.append(f"pose({board.name!r}, {_vector((edge, -t, 0))}, (0, 0, 1), {swing:g})")
    clear, gap = section_width(spec), shelf_gap(spec)
    inner: list[str] = []
    if spec.partitions:  # the clear width of every section
        for section in range(spec.partitions + 1):
            x = t + section * (clear + t)
            inner.append(f"dim({_vector((x, 0, 0))}, {_vector((x + clear, 0, 0))})")
    if spec.plinth:
        inner.append(f"dim({_vector((w, 0, 0))}, {_vector((w, 0, spec.plinth))}, side='right')")
    if spec.shelves:  # from the bottom board up, the step from one shelf's top to the next
        stops = [spec.plinth + t] + [spec.plinth + t + (i + 1) * (gap + t) for i in range(spec.shelves)]
        for low, high in zip(stops, stops[1:], strict=False):
            inner.append(f"dim({_vector((w, 0, low))}, {_vector((w, 0, high))}, side='right')")
    overall = [
        f"dim({_vector((0, 0, 0))}, {_vector((w, 0, 0))})",
        f"dim({_vector((0, 0, 0))}, {_vector((0, 0, h))}, side='left')",
    ]
    front = -t if spec.doors else 0.0
    side_view = ["view('left', title='Вид сбоку')", f"dim({_vector((0, front, 0))}, {_vector((0, spec.depth, 0))})"]
    lines.append("sheet('Общий вид')")
    if spec.doors:
        lines += ["view('front', title='Вид спереди')", *overall, *side_view]
        lines += ["sheet('Внутри')", "view('front', hide=['Дверь', 'Ручка'], title='Внутри, двери сняты')", *inner]
    else:
        lines += ["view('front', title='Вид спереди')", *overall, *inner, *side_view]
    joints = 2 * (2 + spec.partitions) + (2 if spec.plinth else 0)  # ends of boards that meet an upright
    lines.append(f"item('Конфирмат 7×50', {joints * 2}, 'оценка')")
    if spec.shelves:
        lines.append(f"item('Полкодержатель', {4 * spec.shelves * (spec.partitions + 1)})")
    if spec.doors:
        lines.append(f"item('Петля накладная', {2 * spec.doors}, 'число уточнить')")
    lines.append("require('Кромки деталей из плиты облицевать кромкой.')")
    if spec.doors:
        lines.append("require('Зазоры дверей по краям и между собой 2 мм.')")
    tolerance = 4 if max(w, h) <= 2000 else 5  # ГОСТ 16371-2014, табл. 1
    lines.append(f"require('Предельные отклонения габаритных размеров ±{tolerance} мм.')")
    return "\n".join(lines) + "\n"
