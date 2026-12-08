"""Proven blocks the engineer may build with: a cabinet and a table frame.

A free engineer writes every board itself, and on big pieces it cut corners: the galley kitchen of
2026-12-07 came without shelves, backs, hinges or hangers. These blocks are the schemes' own code
(carcass.py), proven on every scheme build, offered to the engineer as functions in its model script.
A block shows its parts, poses its doors and drawers for the picture in use, and puts its hardware on
the shopping list. A block is a tool, not a limit: what it does not cover the engineer builds itself, and
it may mix blocks with parts of its own.

This file only plans: the parts as script lines in the block's own place (left at x=0, front facing −Y
at y=0, on z=0). run_freecad.py turns and moves them where the engineer asked. Plain Python, so the plans
are tested without FreeCAD.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from lunagpt.cad import carcass
from lunagpt.cad.carcass import Board, Carcass

TURNS = (0, 90, 180, 270)  # about the vertical, counter-clockwise seen from above: the front faces −Y, +X, +Y, −X

# A table frame: practice of the trade, not a norm (no table standard was read for these).
TOP_MM = 28.0  # a solid wood panel
LEG_MM = 50.0
APRON_MM = (90.0, 20.0)  # height, thickness
OVERHANG_MM = 20.0  # the top beyond the legs
SETBACK_MM = 10.0  # an apron's face behind the leg's
RAIL_MM = 50.0  # a lower rail's height; as thick as the aprons
METAL = ("профиль", "труба", "металл", "сталь")


@dataclass(frozen=True)
class Plan:
    """A block in its own place: its parts, the script lines that make them, and points worth a size."""

    parts: list[Board]
    lines: list[str]
    openings: list[tuple[tuple[float, float, float], tuple[float, float, float]]] = field(default_factory=list)
    shelves_z: list[float] = field(default_factory=list)  # tops of shelves, from the block's floor
    top_z: float = 0.0
    knee_mm: float = 0.0  # clear height under a table's aprons


def _check_turn(turn: float) -> int:
    if int(turn) != turn or int(turn) % 360 not in TURNS:
        raise ValueError(f"turn must be one of {TURNS} degrees")
    return int(turn) % 360


def turned(point: tuple[float, float, float], turn: float) -> tuple[float, float, float]:
    """A point or a direction turned about the vertical through the origin."""
    x, y, z = (float(v) for v in point)
    for _ in range(_check_turn(turn) // 90):
        x, y = -y, x
    return (x, y, z)


def _box(parts: list[Board]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    low = tuple(min(b.at[i] for b in parts) for i in range(3))
    high = tuple(max(b.at[i] + b.size[i] for b in parts) for i in range(3))
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


def offset(plan: Plan, at: tuple[float, float, float], turn: float) -> tuple[float, float, float]:
    """Where the block's own origin goes, so that its overall box, turned, has its lowest corner at `at`."""
    low, high = _box(plan.parts)
    corners = [turned((x, y, low[2]), turn) for x in (low[0], high[0]) for y in (low[1], high[1])]
    return (
        float(at[0]) - min(c[0] for c in corners),
        float(at[1]) - min(c[1] for c in corners),
        float(at[2]) - low[2],
    )


def moved(point: tuple[float, float, float], shift: tuple[float, float, float], turn: float) -> tuple[float, ...]:
    x, y, z = turned(point, turn)
    return (round(x + shift[0], 3), round(y + shift[1], 3), round(z + shift[2], 3))


def info(plan: Plan, shift: tuple[float, float, float], turn: float) -> dict[str, Any]:
    """What the engineer gets back, in the model's coordinates, to place sizes and neighbours by."""
    low, high = _box(plan.parts)
    xs, ys, zs = (low[0], high[0]), (low[1], high[1]), (low[2], high[2])
    corners = [moved((x, y, z), shift, turn) for x in xs for y in ys for z in zs]
    out: dict[str, Any] = {
        "box_min": [min(c[i] for c in corners) for i in range(3)],
        "box_max": [max(c[i] for c in corners) for i in range(3)],
        "parts": sorted({b.name for b in plan.parts}),
    }
    if plan.openings:
        out["openings"] = [[moved(a, shift, turn), moved(b, shift, turn)] for a, b in plan.openings]
    if plan.shelves_z:
        out["shelves_z"] = [round(z + shift[2], 1) for z in plan.shelves_z]
    if plan.top_z:
        out["top_z"] = round(plan.top_z + shift[2], 1)
    if plan.knee_mm:
        out["knee_mm"] = round(plan.knee_mm, 1)
    return out


def cabinet(title: str, hung: bool = False, **options: Any) -> Plan:
    """A cabinet as the schemes build it (all options of carcass.Carcass): sides, top and bottom,
    partitions, shelves, back, plinth, doors or drawers, a clothes rail, a worktop. `hung` adds the
    hangers of a wall cabinet to the shopping list."""
    try:
        spec = Carcass(title=title, **options)
        own = carcass.boards(spec)
    except ValidationError as exc:
        said = [(".".join(str(p) for p in e["loc"]), e["msg"].removeprefix("Value error, ")) for e in exc.errors()]
        problems = "; ".join(f"{where}: {msg}" if where else msg for where, msg in said)
        raise ValueError(f"cabinet {title!r}: {problems}") from None
    except ValueError as exc:
        raise ValueError(f"cabinet {title!r}: {exc}") from None
    parts = carcass.placed(own, title)
    lines = carcass.show_lines(parts, carcass.colors_of(spec))
    lines += carcass.pose_lines(parts, spec)
    lines += carcass.item_lines(carcass.hardware(parts, hung=1 if hung else 0))
    floor = spec.plinth + spec.board
    openings = [((x, 0.0, floor), (x + clear, 0.0, floor)) for x, clear, _, _ in carcass._sections(spec)]
    shelves = [z + spec.board for z in carcass.shelf_heights(spec)]
    return Plan(parts, lines, openings, shelves, top_z=spec.height + spec.worktop)


def table(
    title: str,
    width: float,
    depth: float,
    height: float,
    top: float = TOP_MM,
    leg: float = LEG_MM,
    apron: tuple[float, float] = APRON_MM,
    overhang: float = OVERHANG_MM,
    setback: float = SETBACK_MM,
    rail_z: float = 0.0,
    material: str = "Брус сосна 50×50",
    apron_material: str = "Доска сосна 20 мм",
    top_material: str = "Мебельный щит сосна 28 мм",
    color: tuple[float, float, float] = (0.78, 0.62, 0.42),
    top_color: tuple[float, float, float] | None = None,
) -> Plan:
    """A table frame: four square legs, an apron between every two, a top lying on them with an
    overhang, and lower rails at `rail_z` (their underside) when it is given. Height is to the top's
    upper face. Each part touches the next and none runs through another."""
    apron_h, apron_t = apron
    inner_w, inner_d = width - 2 * (overhang + leg), depth - 2 * (overhang + leg)
    frame_h = height - top
    problems = []
    if min(width, depth, height, top, leg, apron_h, apron_t) <= 0 or overhang < 0 or setback < 0:
        problems.append("sizes must be positive")
    if inner_w < 100 or inner_d < 100:
        problems.append("the top is too small for its legs and overhang")
    if setback + apron_t > leg:
        problems.append(f"an apron {apron_t:g} mm set back {setback:g} mm does not fit a leg of {leg:g} mm")
    if frame_h - apron_h < 100:
        problems.append("the table is too low for its top and aprons")
    if rail_z and not 0 < rail_z < frame_h - apron_h - RAIL_MM:
        problems.append(f"rail_z must be between 0 and {frame_h - apron_h - RAIL_MM:g}")
    if problems:
        raise ValueError(f"table {title!r}: " + "; ".join(problems))
    x0, y0 = overhang, overhang
    x1, y1 = width - overhang - leg, depth - overhang - leg
    own = [
        Board(f"Ножка {n}", (leg, leg, frame_h), (x, y, 0.0), material)
        for n, (x, y) in enumerate(((x0, y0), (x1, y0), (x0, y1), (x1, y1)), start=1)
    ]
    levels = [("Царга", frame_h - apron_h, apron_h)] + ([("Нижняя царга", rail_z, RAIL_MM)] if rail_z else [])
    back, right = y1 + leg - setback - apron_t, x1 + leg - setback - apron_t  # the far aprons' faces
    for name, z, tall in levels:
        long, short = (inner_w, apron_t, tall), (apron_t, inner_d, tall)
        own += [
            Board(f"{name} передняя", long, (x0 + leg, y0 + setback, z), apron_material),
            Board(f"{name} задняя", long, (x0 + leg, back, z), apron_material),
            Board(f"{name} левая", short, (x0 + setback, y0 + leg, z), apron_material),
            Board(f"{name} правая", short, (right, y0 + leg, z), apron_material),
        ]
    own.append(Board("Столешница", (width, depth, top), (0.0, 0.0, frame_h), top_material, "worktop"))
    parts = carcass.placed(own, title)
    colors = {"body": color, "worktop": top_color or color}
    lines = carcass.show_lines(parts, colors)
    metal = any(word in material.lower() for word in METAL)
    bought: list[tuple[str, float, str]] = []
    if metal:
        lines.append("require('Каркас сварить, швы зачистить, покрасить.')")
        bought.append(("Саморез по металлу для столешницы", 8, "оценка"))
    else:
        bought += [
            ("Уголок-стяжка для царги", 4, "по одному на ножку"),
            ("Крепление столешницы (уголок или Z-клипса)", 2 * 4, ""),
        ]
        if rail_z:
            bought.append(("Шкант 8×40", 8, "на клей, по два на конец нижней царги"))
    lines += carcass.item_lines(bought)
    knee = frame_h - apron_h
    return Plan(parts, lines, top_z=height, knee_mm=knee)
