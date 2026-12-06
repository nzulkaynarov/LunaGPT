"""A wall of furniture: zones side by side, each built up from the floor, fitted to the place.

The hall in a photo is not one box: wall cabinets run along the top, a bench with cabinets under it runs
along the bottom, and between them open niches with a slatted back and hooks. Here such a wall is a row
of columns, each a stack of tiers from the floor up, and every tier is either a box the cabinet scheme
already builds (carcass.py: a cabinet, drawers, a wardrobe, open shelves) or the few parts a niche needs:
the uprights at its sides, a back of boards or slats, hooks. A seat may lie over the bottom row.

The heights are not read off a picture: they are set by norms and practice, the same for every column, so
the rows line up: the seat at sitting height, hooks no higher than the norm allows, wall cabinets above a
standing person's head up to the ceiling. Only the widths follow the proportions of what was seen.
"""

from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from lunagpt.cad import carcass
from lunagpt.cad.carcass import Advice, Board, Carcass, Holds

Part = Literal["base_cabinet", "drawers", "open", "niche", "wall_cabinet", "tall_cabinet", "hanging", "open_shelves"]
BOXES: dict[str, str] = {  # what each boxed tier is called in the parts list
    "base_cabinet": "Тумба", "drawers": "Комод", "wall_cabinet": "Верхний шкаф", "tall_cabinet": "Шкаф",
    "hanging": "Шкаф для одежды", "open_shelves": "Стеллаж",
}  # fmt: skip
UNDER_SEAT = ("base_cabinet", "drawers", "open", "open_shelves")

SEAT_HEIGHT_MM = 460.0  # practice: a hall bench's seat; the chair norm (ГОСТ 13025.2) was not read for benches
SEAT_MM = 30.0
SEAT_OVERHANG_MM = 20.0
UPPER_FROM_MM = 1950.0  # practice: wall cabinets start above a standing person's head
UPPER_MAX_MM, UPPER_MIN_MM = 900.0, 300.0
CEILING_GAP_MM = 10.0  # practice: room to tilt a cabinet up onto its hangers
HOOK_TOP_MM = 1800.0  # ГОСТ 13025.1-85, п. 2.3: the top hook no higher than 1900 mm from the floor
HOOK_MM = (14.0, 60.0)  # diameter, reach
SLAT_MM = (30.0, 12.0, 15.0)  # width, thickness, the gap between two
MIN_COLUMN_MM = 250.0


class Tier(BaseModel):
    part: Part
    doors: int = Field(default=0, ge=0, le=4)
    drawers: int = Field(default=0, ge=0, le=6)
    shelves: int = Field(default=0, ge=0, le=8)
    hooks: int = Field(default=0, ge=0, le=12)
    back: Literal["wall", "plain", "slats"] = "wall"  # what is behind a niche
    share: float = Field(default=1.0, gt=0)  # of the height left for the middle tiers


class Column(BaseModel):
    share: float = Field(default=1.0, gt=0)  # of the wall's width
    tiers: list[Tier] = Field(min_length=1)  # from the floor up


class Wall(BaseModel):
    """The wall as it is to be built: the place's sizes, the columns, and how it is finished."""

    title: str
    width: float = Field(ge=500, le=6000)
    height: float = Field(ge=1000, le=3200)  # of the place, floor to ceiling
    depth: float = Field(ge=250, le=700)  # what may be taken from the room by what stands on the floor
    upper_depth: float = Field(default=350.0, ge=250, le=600)
    board: float = Field(default=16.0, ge=10, le=25)
    columns: list[Column] = Field(min_length=1, max_length=8)
    bench: bool = False
    plinth: float = Field(default=80.0, ge=0, le=150)
    fronts: Literal["flat", "frame"] = "flat"
    handle: Literal["bar", "knob", "none"] = "bar"
    holds: Holds = "things"
    material: str = "ЛДСП 16 мм"
    color: tuple[float, float, float] = (0.82, 0.71, 0.55)
    door_material: str | None = None
    door_color: tuple[float, float, float] | None = None
    seat_material: str = "массив дуба 30 мм"
    seat_color: tuple[float, float, float] = (0.72, 0.52, 0.32)
    handle_color: tuple[float, float, float] = (0.12, 0.12, 0.13)
    not_built: list[str] = Field(default_factory=list)  # what was in the picture but is not furniture

    @model_validator(mode="after")
    def _fits(self) -> "Wall":
        if self.upper_depth > self.depth:
            self.upper_depth = self.depth
        return self


def widths(wall: Wall) -> list[float]:
    """Each column's width in whole millimetres, in the proportions seen, adding up to the wall's."""
    total = sum(column.share for column in wall.columns)
    out = [float(round(wall.width * column.share / total)) for column in wall.columns]
    out[-1] = wall.width - sum(out[:-1])
    if min(out) < MIN_COLUMN_MM:
        raise ValueError("a column comes out narrower than 250 mm: fewer columns or a wider wall")
    return out


def upper_bottom(wall: Wall) -> float:
    """Where wall cabinets start: above a standing person's head, and no more than 900 mm tall."""
    top = wall.height - CEILING_GAP_MM
    return top - max(UPPER_MIN_MM, min(UPPER_MAX_MM, top - UPPER_FROM_MM))


def seat_top(wall: Wall) -> float:
    return SEAT_HEIGHT_MM if wall.bench else 0.0


def bands(wall: Wall, column: Column) -> list[tuple[float, float]]:
    """Where each tier of a column starts and ends, from the floor. The seat's tier, the wall cabinets and
    a tall cabinet have their heights by the rules; the tiers between share what is left."""
    top = wall.height - CEILING_GAP_MM
    tiers, low, high = column.tiers, 0.0, top
    fixed: dict[int, tuple[float, float]] = {}
    if wall.bench and tiers[0].part in UNDER_SEAT:
        fixed[0] = (0.0, SEAT_HEIGHT_MM - SEAT_MM)
        low = SEAT_HEIGHT_MM
    if len(tiers) > 1 and tiers[-1].part == "wall_cabinet":
        fixed[len(tiers) - 1] = (upper_bottom(wall), top)
        high = upper_bottom(wall)
    middle = [i for i in range(len(tiers)) if i not in fixed]
    shares = sum(tiers[i].share for i in middle) or 1.0
    at, out = low, []
    for index in range(len(tiers)):
        if index in fixed:
            out.append(fixed[index])
            continue
        size = (high - low) * tiers[index].share / shares
        out.append((at, at + size))
        at += size
    return out


def _module(wall: Wall, tier: Tier, width: float, low: float, high: float, title: str) -> Carcass:
    """A boxed tier as the cabinet scheme builds it, split into sections where one shelf would be too
    long for what it holds."""
    spec = _box(wall, tier, width, low, high, title, 0)
    limit = carcass.shelf_limit(spec) if spec.shelves else None
    partitions = 0
    while limit is not None and partitions < 6 and carcass.section_width(spec) > limit:
        partitions += 1
        spec = _box(wall, tier, width, low, high, title, partitions)
    return spec


def _box(wall: Wall, tier: Tier, width: float, low: float, high: float, title: str, partitions: int) -> Carcass:
    upper = tier.part == "wall_cabinet"
    return Carcass(
        title=title, width=width, height=high - low, depth=wall.upper_depth if upper else wall.depth,
        board=wall.board, material=wall.material, color=wall.color, door_material=wall.door_material,
        door_color=wall.door_color, doors=0 if tier.part == "drawers" else tier.doors,
        drawers=max(1, tier.drawers) if tier.part == "drawers" else 0,
        shelves=(max(1, tier.shelves) if upper else tier.shelves) if tier.part != "drawers" else 0,
        rail=tier.part == "hanging", plinth=wall.plinth if low == 0 else 0.0, holds=wall.holds, partitions=partitions,
        fronts=wall.fronts, handle=wall.handle, handle_color=wall.handle_color,
    )  # fmt: skip


def _moved(boards: list[Board], prefix: str, dx: float, dy: float, dz: float) -> list[Board]:
    """A module's parts where the module stands, named after it, so its doors move on their own."""
    out = []
    for board in boards:
        x, y, z = board.at
        name = f"{prefix} {board.name[:1].lower()}{board.name[1:]}"
        group = f"{prefix} {board.group[:1].lower()}{board.group[1:]}" if board.group else ""
        out.append(replace(board, name=name, at=(x + dx, y + dy, z + dz), group=group))
    return out


def layout(wall: Wall) -> list[tuple[Carcass | None, list[Board]]]:
    """Every part of the wall, grouped by the module it belongs to; the parts of niches, the seat and the
    uprights belong to no module (None)."""
    t, d, out = wall.board, wall.depth, []
    xs, loose = widths(wall), []
    starts = [sum(xs[:i]) for i in range(len(xs))]
    open_bands = [
        [band for tier, band in zip(column.tiers, bands(wall, column), strict=True) if tier.part in ("open", "niche")]
        for column in wall.columns
    ]
    for index, column in enumerate(wall.columns):
        x0, width = starts[index], xs[index]
        for tier, (low, high) in zip(column.tiers, bands(wall, column), strict=True):
            if tier.part in BOXES:
                title = f"{BOXES[tier.part]} {index + 1}"
                spec = _module(wall, tier, width, low, high, title)
                dy = d - wall.upper_depth if tier.part == "wall_cabinet" else 0.0
                out.append((spec, _moved(carcass.boards(spec), title, x0, dy, low)))
                continue
            # A niche or the open space under a seat: uprights at its sides, shared with a neighbour's.
            left_shared = index > 0 and (low, high) in open_bands[index - 1]
            if not left_shared:
                loose.append(Board("Стойка", (t, d, high - low), (x0, 0.0, low), wall.material))
            loose.append(Board("Стойка", (t, d, high - low), (x0 + width - t, 0.0, low), wall.material))
            inner_x = x0 + (0.0 if left_shared else t)
            inner = x0 + width - t - inner_x
            face = d
            if tier.part == "niche" and tier.back != "wall":
                loose.append(Board("Панель ниши", (inner, t, high - low), (inner_x, d - t, low), wall.material))
                face = d - t
                if tier.back == "slats":
                    slat_w, slat_t, gap = SLAT_MM
                    count = max(1, int((inner + gap) // (slat_w + gap)))
                    spread = count * slat_w + (count - 1) * gap
                    for n in range(count):
                        x = inner_x + (inner - spread) / 2 + n * (slat_w + gap)
                        loose.append(
                            Board(
                                "Рейка", (slat_w, slat_t, high - low), (x, d - t - slat_t, low), wall.material, "slat"
                            )
                        )
                    face = d - t - slat_t
            for n in range(tier.shelves if tier.part in ("niche", "open") else 0):
                z = low + (high - low) * (n + 1) / (tier.shelves + 1)
                loose.append(Board("Полка ниши", (inner, face, t), (inner_x, 0.0, z), wall.material))
            if tier.hooks and high > HOOK_TOP_MM - 100 > low:
                step = inner / tier.hooks
                for n in range(tier.hooks):
                    x = inner_x + step * (n + 0.5) - HOOK_MM[0] / 2
                    at = (x, face - HOOK_MM[1], HOOK_TOP_MM - HOOK_MM[0])
                    loose.append(Board("Крючок", (HOOK_MM[0], HOOK_MM[1], HOOK_MM[0]), at, "металл", "hook", knob=True))
    if wall.bench:
        proud = t + (carcass.FRAME_MM[1] if wall.fronts == "frame" else 0.0)
        run: list[int] = []
        for index in range(len(wall.columns) + 1):
            if index < len(wall.columns) and wall.columns[index].tiers[0].part in UNDER_SEAT:
                run.append(index)
                continue
            if run:
                x0, x1 = starts[run[0]], starts[run[-1]] + xs[run[-1]]
                size = (x1 - x0, d + proud + SEAT_OVERHANG_MM, SEAT_MM)
                at = (x0, -proud - SEAT_OVERHANG_MM, SEAT_HEIGHT_MM - SEAT_MM)
                loose.append(Board("Сиденье", size, at, wall.seat_material, "seat"))
                run = []
    return [*out, (None, loose)]


def boards(wall: Wall) -> list[Board]:
    return [board for _, parts in layout(wall) for board in parts]


def facts(wall: Wall) -> list[str]:
    every = boards(wall)
    count = {kind: sum(b.kind == kind for b in every) for kind in ("door", "front", "hook")}
    out = [f"{wall.width:g} × {wall.height - CEILING_GAP_MM:g} × {wall.depth:g} мм, {len(wall.columns)} зоны по ширине"]
    parts = []
    if count["door"]:
        parts.append(f"дверей {count['door']}")
    if count["front"]:
        parts.append(f"ящиков {count['front']}")
    if count["hook"]:
        parts.append(f"крючков {count['hook']}")
    if parts:
        out.append(", ".join(parts).capitalize())
    if wall.bench:
        out.append(f"Скамья, сиденье на высоте {SEAT_HEIGHT_MM:g} мм")
    if any(column.tiers[-1].part == "wall_cabinet" for column in wall.columns):
        out.append(f"Верхние шкафы от {upper_bottom(wall):g} мм до потолка")
    if wall.fronts == "frame":
        out.append("Фасады с рамкой")
    return out


def advice(wall: Wall) -> list[Advice]:
    """What the wall's own modules say, once each, and what a wall of furniture adds."""
    out: list[Advice] = []
    for spec, _ in layout(wall):
        if spec is None:
            continue
        for note in carcass.advice(spec):
            if "Вещь высокая" not in note.text and note.text not in [a.text for a in out]:
                out.append(note)
    if any(column.tiers[-1].part == "wall_cabinet" for column in wall.columns):
        out.append(
            Advice(
                "Верхние шкафы вешают на монтажную шину или навесы в бетон или кирпич; "
                "в гипсокартон — только на закладные.",
                "практика",
                "practice",
            )
        )
    if wall.fronts == "frame":
        out.append(
            Advice(
                "Рамка — полосы МДФ 6 мм, их клеят на гладкий фасад. "
                "Фрезерованные фасады, как на фото, делают в цехе на станке.",
                "практика",
                "practice",
            )
        )
    if wall.height >= carcass.TALL_MM:
        out.append(
            Advice(
                "Высокие части прикрепите к стене, чтобы не опрокинулись. Это совет, а не норма.",
                "практика",
                "practice",
            )
        )
    return out


def script(wall: Wall) -> str:
    """The model script for the CAD worker: the parts, how the wall is shown in use, and its sheets."""
    t, w, top = wall.board, wall.width, wall.height - CEILING_GAP_MM
    colors = carcass.colors_of(
        Carcass(title="", width=600, height=600, depth=300, color=wall.color, door_color=wall.door_color,
                worktop_color=wall.seat_color, handle_color=wall.handle_color)
    )  # fmt: skip
    lines = [f"# {wall.title}: {w:g} × {top:g} × {wall.depth:g} мм. Собрано по размерам места, без догадок."]
    groups = layout(wall)
    for _, parts in groups:
        lines += carcass.show_lines(parts, colors)
    for spec, parts in groups:
        if spec is not None:
            lines += carcass.pose_lines(parts, spec)
    xs = widths(wall)
    starts = [sum(xs[:i]) for i in range(len(xs))]
    chain = 1 if len(wall.columns) > 1 else 0  # the overall width stands outside the columns' chain
    overall = [f"dim((0, 0, 0), ({w:g}, 0, 0), row={chain})", f"dim((0, 0, 0), (0, 0, {top:g}), side='left')"]
    if len(xs) > 1:
        overall += [f"dim(({x:g}, 0, 0), ({x + width:g}, 0, 0))" for x, width in zip(starts, xs, strict=True)]
    uppers = any(column.tiers[-1].part == "wall_cabinet" for column in wall.columns)
    stops = [0.0, *([SEAT_HEIGHT_MM] if wall.bench else []), *([upper_bottom(wall)] if uppers else []), top]
    rights = [
        f"dim(({w:g}, 0, {a:g}), ({w:g}, 0, {b:g}), side='right')" for a, b in zip(stops, stops[1:], strict=False)
    ]
    side = ["view('left', title='Вид сбоку')", f"dim((0, {-t:g}, 0), (0, {wall.depth:g}, 0))"]
    hide = "['дверь', 'ручка', 'фасад', 'рамка']"
    lines += ["sheet('Общий вид')", "view('front', title='Вид спереди')", *overall, *rights, *side]
    lines += ["sheet('Внутри')", f"view('front', hide={hide}, title='Внутри, двери сняты')"]
    doors = sum(b.kind == "door" for b in boards(wall))
    if doors:
        lines.append(f"item('Петля накладная', {2 * doors}, 'число уточнить')")
    if uppers:
        lines.append("item('Навес для шкафа или монтажная шина', 1, 'по числу верхних шкафов')")
    lines.append("item('Конфирмат 7×50', 60, 'оценка')")
    lines.append("require('Кромки деталей из плиты облицевать кромкой.')")
    lines.append(f"require('Верхние шкафы ставить с зазором {CEILING_GAP_MM:g} мм до потолка.')")
    return "\n".join(lines) + "\n"
