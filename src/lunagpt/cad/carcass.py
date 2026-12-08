"""A box of boards built from the sizes a person gave: a cabinet, a shelf unit, a wardrobe, a kitchen module.

Nothing here is designed by a model. The person says what the piece is and how big; this turns the
numbers into boards by one fixed scheme, says where the result goes against a norm, and writes the model
script the CAD worker runs, with the sheets a maker needs already planned. The same numbers always give
the same piece.

The scheme: two sides the full height; the top and the bottom between them; upright partitions between
the top and the bottom; shelves between the uprights; a thin back nailed on behind; doors laid over the
front; an optional plinth board under the bottom, set back from the front. A section may instead be
filled with drawers on ball-bearing slides, or carry a clothes rail under a hat shelf; a worktop may lie
on top.
"""

import math
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from lunagpt.cad import sizes

BACK_MM = 4.0  # the hardboard back
DOOR_GAP_MM = 2.0  # ГОСТ 16371-2014, п. 5.2.2: a door's gap is at most 2 mm a side
HANDLE_MM = (12.0, 26.0, 160.0)  # a plain bar handle: across, standing off the door, tall
HANDLE_EDGE_MM = 45.0  # from the door's opening edge, and from its top on a low door
KNOB_MM = (30.0, 25.0)  # a round knob: diameter, how far it stands off the front
FRAME_MM = (60.0, 6.0)  # the strips of a frame front: width, thickness; MDF glued on a flat front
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
# Drawers. Ball-bearing slides leave a gap at each side of the box and come in fixed lengths; both are
# the slide maker's numbers, so the passport says to check them against the slides bought.
SLIDE_GAP_MM = 13.0
SLIDE_LENGTHS = (250.0, 300.0, 350.0, 400.0, 450.0, 500.0, 550.0, 600.0)
DRAWER_CLEAR_MM = 40.0  # what a drawer box leaves free above and below it in its slot
DRAWER_PULL = 0.7  # how far a drawer is pulled out in the picture, of its length
# A clothes rail. ГОСТ 13025.1-85, п. 2: at least 50 mm from the rod's top to what is above it, the
# rod's top no higher than 1900 mm, at least 1400 mm below it for long clothes (900 for short), and a
# hanging compartment at least 560 mm deep.
ROD_MM = 25.0
ROD_HEADROOM_MM = 60.0
ROD_TOP_MAX_MM, LONG_CLOTHES_MM, SHORT_CLOTHES_MM, HANGING_DEPTH_MM = 1900.0, 1400.0, 900.0, 560.0
HAT_SHELF_MM = 300.0  # clear height over the hat shelf; ГОСТ 13025.1-85, п. 2 asks at least 170
WORKTOP_OVERHANG_MM = 20.0  # in front of the fronts; practice
# ГОСТ 13025.1-85, п. 10: the work surface of a kitchen base unit is 850-900 mm from the floor.
WORK_SURFACE_MM = (850.0, 900.0)
# ГОСТ 13025.1-85, п. 7: the top edge of the highest drawer front is no higher than 1250 mm.
DRAWER_TOP_MAX_MM = 1250.0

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
    drawers: int = Field(default=0, ge=0, le=6)  # in every section, filling it from the bottom to the top
    rail: bool = False  # a clothes rail in every section, under a hat shelf when there is one shelf
    worktop: float = Field(default=0.0, ge=0, le=60)  # thickness of a worktop on top; 0 is none
    worktop_material: str = "столешница 38 мм"
    holds: Holds = "things"
    color: tuple[float, float, float] = (0.82, 0.71, 0.55)
    door_color: tuple[float, float, float] | None = None
    worktop_color: tuple[float, float, float] = (0.86, 0.85, 0.82)
    fronts: Literal["flat", "frame"] = "flat"  # a frame front: a flat front with a frame glued on it
    handle: Literal["bar", "knob", "none"] = "bar"
    handle_color: tuple[float, float, float] = (0.12, 0.12, 0.13)

    @model_validator(mode="after")
    def _one_front(self) -> "Carcass":
        """A section is either shelves behind doors, drawers, or a rail; mixing them is not built yet."""
        if self.drawers and (self.doors or self.shelves or self.rail):
            raise ValueError("drawers fill their section: no doors, shelves or rail with them")
        if self.rail and self.shelves > 1:
            raise ValueError("a rail takes at most one shelf, the hat shelf above it")
        return self


@dataclass(frozen=True)
class Board:
    name: str
    size: tuple[float, float, float]  # along the width, the depth and the height
    at: tuple[float, float, float]
    material: str
    kind: Literal[
        "body", "back", "door", "handle", "drawer", "front", "rail", "worktop", "frame", "seat", "slat", "hook"
    ] = "body"
    hinge: Literal["", "left", "right"] = ""  # the side a door hangs on; a handle goes with its door
    group: str = ""  # parts that move together when the piece is shown in use: «Дверь 1», «Ящик 3»
    rod: bool = False  # round, along the width: its size's last two numbers are its diameter
    knob: bool = False  # round, standing off the front: its size's first number is its diameter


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


def shelf_heights(spec: Carcass) -> list[float]:
    """Where each shelf's underside is, from the floor, the same in every section. Under a rail the one
    shelf is the hat shelf, high up; otherwise the shelves share the height evenly."""
    top = spec.height - spec.board  # the underside of the top
    if spec.rail:
        return [top - HAT_SHELF_MM - spec.board] if spec.shelves else []
    gap = shelf_gap(spec)
    return [spec.plinth + spec.board + (i + 1) * gap + i * spec.board for i in range(spec.shelves)]


def rod_top(spec: Carcass) -> float:
    """The height of the rail's top from the floor."""
    above = (shelf_heights(spec) or [spec.height - spec.board])[0]
    return min(above - ROD_HEADROOM_MM, ROD_TOP_MAX_MM)


def slide_length(spec: Carcass) -> float:
    """The longest standard slide that fits the body's depth; the drawer box is as long as its slide."""
    fits = [length for length in SLIDE_LENGTHS if length <= _body_depth(spec) - 10]
    if not fits:
        raise ValueError("the body is too shallow for drawers: the shortest slide is 250 mm")
    return fits[-1]


def _sections(spec: Carcass) -> list[tuple[float, float, float, float]]:
    """For every section: where its clear opening starts and how wide it is, and where the fronts laid
    over it start and end (over the outer sides, and to the middle of a partition, less the gaps)."""
    t, w, clear = spec.board, spec.width, section_width(spec)
    out = []
    for index in range(spec.partitions + 1):
        x = t + index * (clear + t)
        left = DOOR_GAP_MM if index == 0 else x - t / 2 + DOOR_GAP_MM / 2
        right = w - DOOR_GAP_MM if index == spec.partitions else x + clear + t / 2 - DOOR_GAP_MM / 2
        out.append((x, clear, left, right))
    return out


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
    heights = shelf_heights(spec)
    for section, (x, _, _, _) in enumerate(_sections(spec)):
        for index, z in enumerate(heights):
            name = f"Полка {section * len(heights) + index + 1}"
            out.append(Board(name, (clear, d - setback, t), (x, setback, z), spec.material))
        if spec.rail:  # the rod runs between the uprights, halfway back, held by a holder at each end
            centre = rod_top(spec) - ROD_MM / 2
            at = (x + 1, d / 2 - ROD_MM / 2, centre - ROD_MM / 2)
            name = f"Штанга Ø{ROD_MM:g} × {clear - 2:g} мм"
            out.append(Board(name, (clear - 2, ROD_MM, ROD_MM), at, "металл", "rail", rod=True))
    if spec.drawers:
        out += _drawers(spec)
    if spec.worktop:
        front = t if spec.doors or spec.drawers else 0.0
        size = (w, spec.depth + front + WORKTOP_OVERHANG_MM, spec.worktop)
        at = (0.0, -front - WORKTOP_OVERHANG_MM, h)
        out.append(Board("Столешница", size, at, spec.worktop_material, "worktop"))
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
            group = f"Дверь {index + 1}"
            leaf = Board(group, (door_w, t, door_h), at, board, "door", hinge, group)
            out.append(leaf)
            out += _frame(spec, leaf, f"Рамка двери {index + 1}")
            # A tall door is pulled at hand height, a low one near its top edge, by its opening side.
            edge = x + door_w if hinge == "left" else x
            middle = 1000.0 if door_h > 1200 else at[2] + door_h - HANDLE_EDGE_MM - HANDLE_MM[2] / 2
            inward = -1.0 if hinge == "left" else 1.0
            # A bar stands 45 mm in from the opening edge; a knob on a frame sits on the frame's stile.
            if spec.handle == "knob":
                reach = FRAME_MM[0] / 2 if spec.fronts == "frame" else HANDLE_EDGE_MM
            else:
                reach = HANDLE_EDGE_MM + HANDLE_MM[0] / 2
            name = f"Ручка {index + 1}"
            out += _handle(spec, name, edge + inward * reach, middle, upright=True, hinge=hinge, group=group)
    return out


def _proud(spec: Carcass) -> float:
    """How far in front of the body a front's face stands: the front, and its frame when it has one."""
    return spec.board + (FRAME_MM[1] if spec.fronts == "frame" else 0.0)


def _frame(spec: Carcass, front: Board, name: str) -> list[Board]:
    """A frame front's frame: two stiles the full height and two rails between them, glued on the face.
    It is what a home workshop can make; a milled frame front is a job for a shop with a CNC router."""
    if spec.fronts != "frame":
        return []
    width, thick = FRAME_MM
    x, y, z = front.at
    w, _, h = front.size
    if w < 3 * width or h < 3 * width:
        return []  # too small a front for a frame: it stays flat
    face, material = y - thick, f"МДФ {thick:g} мм"
    group, hinge = front.group, front.hinge
    return [
        Board(name, (width, thick, h), (x, face, z), material, "frame", hinge, group),
        Board(name, (width, thick, h), (x + w - width, face, z), material, "frame", hinge, group),
        Board(name, (w - 2 * width, thick, width), (x + width, face, z), material, "frame", hinge, group),
        Board(name, (w - 2 * width, thick, width), (x + width, face, z + h - width), material, "frame", hinge, group),
    ]


def _handle(
    spec: Carcass,
    name: str,
    x: float,
    z: float,
    upright: bool,
    hinge: Literal["", "left", "right"] = "",
    group: str = "",
    flush: bool = False,
) -> list[Board]:
    """A handle centred on (x, z) in front of the face: a bar, upright on a door and across a drawer, or
    a round knob; none for push-to-open fronts. `flush` puts it on the front itself, not on its frame."""
    front = -spec.board if flush else -_proud(spec)
    if spec.handle == "none":
        return []
    if spec.handle == "knob":
        size = (KNOB_MM[0], KNOB_MM[1], KNOB_MM[0])
        at = (x - KNOB_MM[0] / 2, front - KNOB_MM[1], z - KNOB_MM[0] / 2)
        return [Board(name, size, at, "металл", "handle", hinge, group, knob=True)]
    across, out_of, tall = HANDLE_MM
    size = (across, out_of, tall) if upright else (tall, out_of, across)
    at = (x - size[0] / 2, front - out_of, z - size[2] / 2)
    return [Board(name, size, at, "металл", "handle", hinge, group)]


def _drawers(spec: Carcass) -> list[Board]:
    """Drawers filling every section from the bottom to the top: a box of four boards on a hardboard
    bottom running on slides, a front laid over the body, a handle across the front's middle."""
    t, out = spec.board, []
    length, slot = slide_length(spec), (spec.height - spec.plinth - 2 * t) / spec.drawers
    box_h = slot - DRAWER_CLEAR_MM
    if box_h < 60:
        raise ValueError("the drawers come out too low: fewer drawers or a taller piece")
    face_h = (spec.height - spec.plinth - DOOR_GAP_MM * (spec.drawers + 1)) / spec.drawers
    number = 0
    for x, clear, left, right in _sections(spec):
        box_w = clear - 2 * SLIDE_GAP_MM
        for index in range(spec.drawers):
            number += 1
            group = f"Ящик {number}"
            z = spec.plinth + t + index * slot + DRAWER_CLEAR_MM / 2
            bx, side_h, low = x + SLIDE_GAP_MM, box_h - BACK_MM, z + BACK_MM
            inner = box_w - 2 * t
            for name, size, at, material in (
                ("Дно", (box_w, length, BACK_MM), (bx, 0, z), "ХДФ 4 мм"),
                ("Бок", (t, length, side_h), (bx, 0, low), spec.material),
                ("Бок", (t, length, side_h), (bx + box_w - t, 0, low), spec.material),
                ("Стенка", (inner, t, side_h), (bx + t, 0, low), spec.material),
                ("Стенка", (inner, t, side_h), (bx + t, length - t, low), spec.material),
            ):
                out.append(Board(f"{name} ящика {number}", size, at, material, "drawer", group=group))
            fz = spec.plinth + DOOR_GAP_MM + index * (face_h + DOOR_GAP_MM)
            board = spec.door_material or spec.material
            face = Board(
                f"Фасад ящика {number}", (right - left, t, face_h), (left, -t, fz), board, "front", group=group
            )
            out.append(face)
            frame = _frame(spec, face, f"Рамка ящика {number}")
            out += frame
            # A centred handle sits on the front itself, inside its frame or where no frame fitted;
            # set in front of the frame's face it would hang in the air.
            reach = KNOB_MM[0] if spec.handle == "knob" else HANDLE_MM[2]
            inside = not frame or reach <= right - left - 2 * FRAME_MM[0] - 2 * DOOR_GAP_MM
            out += _handle(
                spec, f"Ручка ящика {number}", (left + right) / 2, fz + face_h / 2, upright=False, group=group,
                flush=inside,
            )  # fmt: skip
    return out


def facts(spec: Carcass) -> list[str]:
    """What the piece is, in a few short lines a person takes in at a glance."""
    sections = spec.partitions + 1
    front = spec.board if spec.doors or spec.drawers else 0.0
    deep = spec.depth + front + (WORKTOP_OVERHANG_MM if spec.worktop else 0.0)
    out = [sizes.overall(spec.width, deep, spec.height + spec.worktop)]
    if sections > 1:
        out.append(f"Секций: {sections}, каждая {section_width(spec):.0f} мм шириной")
    if spec.shelves and not spec.rail:
        out.append(f"Полок: {spec.shelves * sections}, между ними {shelf_gap(spec):.0f} мм")
    if spec.rail:
        out.append(f"Штанга для одежды на высоте {rod_top(spec):.0f} мм" + (", над ней полка" if spec.shelves else ""))
    if spec.drawers:
        out.append(f"Ящиков: {spec.drawers * sections}, на направляющих {slide_length(spec):g} мм")
    if spec.doors:
        out.append(f"Дверей: {spec.doors}")
    if spec.worktop:
        out.append(f"Столешница {spec.worktop:g} мм, высота стола {spec.height + spec.worktop:g} мм")
    if spec.plinth:
        out.append(f"Цоколь {spec.plinth:g} мм")
    return out


TALL_MM = 1500.0  # higher than this, furniture is fixed to the wall (practice; no norm was found)


def assembly(every: list[Board], height: float, hung: bool = False) -> list[str]:
    """How to put the boards together, in the order a person does it at home, from what is there: the
    same steps for one cabinet and for a wall of them. Plain words; the parts by their names."""
    kinds = {board.kind for board in every}
    names = " ".join(board.name.lower() for board in every)
    steps = [
        "Закажи в цеху распил и кромку по листу «Детали для распила»; попроси подписать детали буквами.",
        "Собери корпус: боковины (стойки) с дном и крышкой — на конфирматы или эксцентрики, по разметке "
        "из листа «Размеры».",
    ]
    if "перегородка" in names:
        steps.append("Поставь перегородки между дном и крышкой, проверь, что они стоят вертикально.")
    if "back" in kinds:
        steps.append(
            "Проверь, что диагонали корпуса равны, и прибей заднюю стенку гвоздиками или скобами через "
            "100–150 мм: она держит корпус ровным."
        )
    if "цоколь" in names:
        steps.append("Прикрути цоколь снизу, выставь корпус по уровню.")
    if "полка" in names:
        steps.append("Вставь полкодержатели на нужной высоте и положи полки.")
    if "rail" in kinds:
        steps.append("Закрепи штангу на штангодержателях.")
    if "drawer" in kinds:
        steps.append(
            "Прикрути направляющие к боковинам, собери ящики, вставь их и прикрути фасады с зазором 2–3 мм "
            "между соседними."
        )
    if "door" in kinds:
        steps.append("Засверли в дверях чашки под петли (∅35 мм), повесь двери и выставь зазоры регулировкой петель.")
    if "frame" in kinds:
        steps.append("Приклей рамки на фасады до того, как вешать их.")
    if "handle" in kinds:
        steps.append("Прикрути ручки по разметке.")
    if "worktop" in kinds:
        steps.append("Положи столешницу и прикрути её снизу через крышки тумб саморезами нужной длины.")
    if "seat" in kinds:
        steps.append("Прикрути сиденье снизу саморезами.")
    if "hook" in kinds:
        steps.append("Прикрути крючки.")
    if hung:
        steps.append("Повесь верхние шкафы на навесы и монтажную шину, выставь их по уровню.")
    if height > TALL_MM or hung:
        steps.append("Прикрепи мебель к стене уголками или анкерами: высокая вещь может упасть.")
    return steps


def placed(every: list[Board], prefix: str, dx: float = 0.0, dy: float = 0.0, dz: float = 0.0) -> list[Board]:
    """A module's parts where the module stands, named after it, so its doors move on their own."""
    out = []
    for board in every:
        x, y, z = board.at
        name = f"{prefix} {board.name[:1].lower()}{board.name[1:]}"
        group = f"{prefix} {board.group[:1].lower()}{board.group[1:]}" if board.group else ""
        out.append(replace(board, name=name, at=(x + dx, y + dy, z + dz), group=group))
    return out


# Hardware for the shopping list, practice of the trade (skill cabinet-sheet-goods), not a norm.
CONFIRMATS_BY_JOINT = ((450.0, 2), (800.0, 3))  # up to this length of joint, so many screws; longer: 4
HINGES_BY_DOOR = ((900.0, 2), (1600.0, 3), (2000.0, 4))  # up to this door height, so many hinges; taller: 5
BACK_NAIL_STEP_MM = 150.0
WORKTOP_SCREW_STEP_MM = 300.0  # a screw up through each cabinet top, every this much of a worktop or seat
# Board names (the last words after a module's title) and the edge they are fixed by: fixed boards are
# screwed to the uprights at both ends; a loose shelf lies on four pins.
FIXED_BY_DEPTH = ("дно", "крышка", "полка ниши")
FIXED_BY_HEIGHT = ("цоколь", "панель ниши")


def _base(name: str) -> str:
    """A part's own name without the module's title before it and without its number: «Комод 1 дно» → «дно»."""
    words = [word for word in name.lower().split() if not word.isdigit()]
    for size in (2, 1):
        if len(words) >= size:
            tail = " ".join(words[-size:])
            if tail in FIXED_BY_DEPTH + FIXED_BY_HEIGHT or tail in ("перегородка", "полка"):
                return tail
    return " ".join(words)


def _by_length(length: float, table: tuple[tuple[float, int], ...], longer: int) -> int:
    return next((count for limit, count in table if length <= limit), longer)


def hardware(every: list[Board], hung: int = 0) -> list[tuple[str, float, str]]:
    """What to buy besides the boards, counted from the parts themselves: screws for every fixed joint,
    pins for every loose shelf, hinges by each door's height, a pair of slides of the box's length for
    every drawer, holders for every rail, nails round every back, screws for worktops and seats, two
    hangers for every wall cabinet (`hung`). Handles are parts of the model and are listed with them."""
    confirmats = pins = nails = screws = 0
    hinges = rails = 0
    slides: dict[float, int] = {}
    for board in every:
        base = _base(board.name)
        if board.kind == "body" and base in FIXED_BY_DEPTH + ("перегородка",):
            confirmats += 2 * _by_length(board.size[1], CONFIRMATS_BY_JOINT, 4)
        elif board.kind == "body" and base in FIXED_BY_HEIGHT:
            confirmats += 2 * _by_length(board.size[2], CONFIRMATS_BY_JOINT, 4)
        elif board.kind == "body" and base == "полка":
            pins += 4
        elif board.kind == "drawer" and board.name.lower().split()[-3:-2] == ["стенка"]:
            confirmats += 2 * _by_length(board.size[2], CONFIRMATS_BY_JOINT, 4)  # a box's wall between its sides
        elif board.kind == "drawer" and board.name.lower().split()[-3:-2] == ["дно"]:
            slides[board.size[1]] = slides.get(board.size[1], 0) + 1
        elif board.kind == "door":
            hinges += _by_length(board.size[2], HINGES_BY_DOOR, 5)
        elif board.kind == "rail":
            rails += 2
        elif board.kind == "back":
            nails += math.ceil(2 * (board.size[0] + board.size[2]) / BACK_NAIL_STEP_MM)
        elif board.kind in ("worktop", "seat"):
            screws += 2 * math.ceil(board.size[0] / WORKTOP_SCREW_STEP_MM)
    out: list[tuple[str, float, str]] = []
    if confirmats:
        out += [("Конфирмат 7×50", confirmats, ""), ("Заглушка для конфирмата", confirmats, "в цвет корпуса")]
    if pins:
        out.append(("Полкодержатель", pins, ""))
    if hinges:
        out.append(("Петля накладная с ответной планкой", hinges, ""))
    for length, pairs in sorted(slides.items()):
        out.append((f"Направляющие шариковые {length:g} мм, пара", pairs, ""))
    if rails:
        out.append(("Штангодержатель", rails, ""))
    if nails:
        out.append(("Гвоздь или саморез 3×16 для задней стенки", nails, ""))
    if screws:
        out.append(("Саморез 4×30 для столешницы", screws, ""))
    if hung:
        out.append(("Навес для навесного шкафа", 2 * hung, "с монтажной шиной"))
    return out


def item_lines(bought: list[tuple[str, float, str]]) -> list[str]:
    return [f"item({name!r}, {quantity:g}" + (f", {note!r})" if note else ")") for name, quantity, note in bought]


def shelf_limit(spec: Carcass, holds: Holds | None = None) -> float | None:
    """The longest shelf of this board that sags no more than the norm allows under what it holds:
    a freely lying shelf under an even load, 5·q·L⁴ / (384·E·I) ≤ L/200. Creep is not counted, so the
    real limit is somewhat shorter. None when the board is not chipboard of a thickness the standard
    gives a modulus for."""
    if not CHIPBOARD_MM[0] <= spec.board <= CHIPBOARD_MM[1]:
        return None
    thickness = spec.board / 1000
    limit = (384 * CHIPBOARD_PA * thickness**3 * SAG / (60 * LOADS[holds or spec.holds])) ** (1 / 3)
    return float(round(limit * 100) * 10)  # in mm, to the nearest centimetre


def advice(spec: Carcass) -> list[Advice]:
    out = []
    on_shelf: Holds = "things" if spec.rail else spec.holds  # over a rail is the hat shelf: light things
    clear, gap, limit = section_width(spec), shelf_gap(spec), shelf_limit(spec, on_shelf)
    if spec.shelves and limit is not None and clear > limit:
        out.append(
            Advice(
                f"Полка {clear:.0f} мм под «{HOLDS[on_shelf]}» прогнётся: для плиты {spec.board:.0f} мм предел "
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
    if spec.shelves and spec.holds == "clothes" and not spec.rail and gap < 170:
        out.append(
            Advice(
                f"Между полками {gap:.0f} мм. Для белья норма — не меньше 170 мм.", "ГОСТ 13025.1-85, п. 3.1", "norm"
            )
        )
    if spec.rail:
        below = rod_top(spec) - (spec.plinth + spec.board)
        if below < SHORT_CLOTHES_MM:
            out.append(
                Advice(
                    f"Под штангой {below:.0f} мм: одежда не поместится. Норма — от 900 мм для короткой одежды.",
                    "ГОСТ 13025.1-85, п. 2",
                    "norm",
                )
            )
        elif below < LONG_CLOTHES_MM:
            out.append(
                Advice(
                    f"Под штангой {below:.0f} мм: только для короткой одежды. Для длинной норма — от 1400 мм.",
                    "ГОСТ 13025.1-85, п. 2",
                    "norm",
                )
            )
        if _body_depth(spec) < HANGING_DEPTH_MM:
            out.append(
                Advice(
                    f"Глубина {_body_depth(spec):.0f} мм: плечики встанут косо. Для одежды норма — от 560 мм.",
                    "ГОСТ 13025.1-85, п. 2",
                    "norm",
                )
            )
    if spec.drawers:
        out.append(
            Advice(
                f"Ящики рассчитаны на шариковые направляющие {slide_length(spec):g} мм с зазором 13 мм с каждой "
                "стороны. Сверьте с паспортом купленных направляющих.",
                "паспорт направляющих",
                "practice",
            )
        )
        top = spec.height - DOOR_GAP_MM
        if top > DRAWER_TOP_MAX_MM:
            out.append(
                Advice(
                    f"Верх верхнего ящика на высоте {top:.0f} мм: неудобно. Норма — не выше 1250 мм.",
                    "ГОСТ 13025.1-85, п. 7",
                    "norm",
                )
            )
    if spec.worktop and not WORK_SURFACE_MM[0] <= spec.height + spec.worktop <= WORK_SURFACE_MM[1]:
        out.append(
            Advice(
                f"Высота столешницы {spec.height + spec.worktop:.0f} мм. Для кухни норма — от 850 до 900 мм.",
                "ГОСТ 13025.1-85, п. 10",
                "norm",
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


def colors_of(spec: Carcass) -> dict[str, tuple[float, float, float]]:
    body, door = spec.color, spec.door_color or spec.color
    return {
        "body": body, "back": BACK_COLOR, "door": door, "front": door, "frame": door, "handle": spec.handle_color,
        "drawer": body, "rail": (0.72, 0.73, 0.75), "worktop": spec.worktop_color, "seat": spec.worktop_color,
        "slat": door, "hook": spec.handle_color,
    }  # fmt: skip


BACK_COLOR = (0.93, 0.93, 0.9)
BOUGHT = ("handle", "rail", "hook")


def show_lines(every: list[Board], colors: dict[str, tuple[float, float, float]]) -> list[str]:
    """One show() per part: a box, a rod along the width, or a knob standing off the front."""
    lines = []
    for board in every:
        dx, dy, dz = board.size
        x, y, z = board.at
        if board.rod:
            axis = (x, y + dy / 2, z + dz / 2)
            shape = f"Part.makeCylinder({dy / 2:g}, {dx:g}, App.Vector{_vector(axis)}, App.Vector(1, 0, 0))"
        elif board.knob:
            base = (x + dx / 2, y + dy, z + dz / 2)
            shape = f"Part.makeCylinder({dx / 2:g}, {dy:g}, App.Vector{_vector(base)}, App.Vector(0, -1, 0))"
        else:
            shape = f"Part.makeBox({dx:g}, {dy:g}, {dz:g}, App.Vector{_vector(board.at)})"
        bought = ", bought=True" if board.kind in BOUGHT else ""
        color = BACK_COLOR if board.material.startswith("ХДФ") else colors[board.kind]  # one hardboard, one colour
        lines.append(f"show({shape}, {board.name!r}, color={color!r}, material={board.material!r}{bought})")
    return lines


def pose_lines(every: list[Board], spec: Carcass) -> list[str]:
    """How the piece stands when it is shown in use: doors open about their hinge side, the top drawer
    of each section pulled out. A pose moves every part of its name, so each name is posed once."""
    lines, posed = [], set()
    for board in every:
        if board.name in posed:
            continue
        posed.add(board.name)
        if board.hinge:
            leaf = next(b for b in every if b.kind == "door" and b.group == board.group)
            edge = leaf.at[0] if board.hinge == "left" else leaf.at[0] + leaf.size[0]
            swing = -OPEN_DEGREES if board.hinge == "left" else OPEN_DEGREES
            lines.append(f"pose({board.name!r}, {_vector((edge, leaf.at[1], 0))}, (0, 0, 1), {swing:g})")
        elif spec.drawers and (number := _drawer_number(board.group)) > 0 and number % spec.drawers == 0:
            pull = slide_length(spec) * DRAWER_PULL
            lines.append(f"pose({board.name!r}, shift=(0, {-pull:g}, 0))")
    return lines


def _drawer_number(group: str) -> int:
    """The number of the drawer a part moves with: «Ящик 3», also as «Тумба 2 ящик 3» in a wall; -1 if none."""
    words = group.lower().split()
    return int(words[-1]) if len(words) >= 2 and words[-2] == "ящик" and words[-1].isdigit() else -1


def script(spec: Carcass) -> str:
    """The model script for the CAD worker: the boards, then the sheets, sizes, bought things and
    requirements a maker needs. It is plain text a person can open and change by hand."""
    t, w, h = spec.board, spec.width, spec.height
    lines = [f"# {spec.title}: {w:g} × {h:g} × {spec.depth:g} мм. Собрано по размерам, без догадок."]
    every = boards(spec)
    lines += show_lines(every, colors_of(spec))
    lines += pose_lines(every, spec)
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
    if spec.rail:  # where the rail is, from the bottom board's top
        inner.append(f"dim({_vector((w, 0, spec.plinth + t))}, {_vector((w, 0, rod_top(spec)))}, side='right')")
    overall = [
        f"dim({_vector((0, 0, 0))}, {_vector((w, 0, 0))})",
        f"dim({_vector((0, 0, 0))}, {_vector((0, 0, h + spec.worktop))}, side='left')",
    ]
    if spec.drawers:  # the fronts' heights, one chain on the right
        face = (h - spec.plinth - DOOR_GAP_MM * (spec.drawers + 1)) / spec.drawers
        for index in range(spec.drawers):
            low = spec.plinth + DOOR_GAP_MM + index * (face + DOOR_GAP_MM)
            overall.append(f"dim({_vector((w, 0, low))}, {_vector((w, 0, low + face))}, side='right')")
    front = -t if spec.doors or spec.drawers else 0.0
    side_view = ["view('left', title='Вид сбоку')", f"dim({_vector((0, front, 0))}, {_vector((0, spec.depth, 0))})"]
    lines.append("sheet('Общий вид')")
    if spec.doors or spec.drawers:
        covered = "двери сняты" if spec.doors else "фасады сняты"
        hide = "['Дверь', 'Ручка', 'Фасад', 'Столешница']"
        lines += ["view('front', title='Вид спереди')", *overall, *side_view]
        lines += ["sheet('Внутри')", f"view('front', hide={hide}, title='Внутри, {covered}')", *inner]
        if spec.drawers and spec.back:  # drawer boxes fill the inside: the back is seen only from behind
            lines.append("view('back', title='Вид сзади')")
    else:
        lines += ["view('front', title='Вид спереди')", *overall, *inner, *side_view]
    lines += item_lines(hardware(every))
    lines.append("require('Кромки деталей из плиты облицевать кромкой.')")
    if spec.doors:
        lines.append("require('Зазоры дверей по краям и между собой 2 мм.')")
    tolerance = 4 if max(w, h) <= 2000 else 5  # ГОСТ 16371-2014, табл. 1
    lines.append(f"require('Предельные отклонения габаритных размеров ±{tolerance} мм.')")
    return "\n".join(lines) + "\n"
