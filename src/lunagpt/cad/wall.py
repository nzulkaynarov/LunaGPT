"""A wall of furniture: zones side by side, each built up from the floor, fitted to the place.

The hall in a photo is not one box: wall cabinets run along the top, a bench with cabinets under it runs
along the bottom, and between them open niches with a slatted back and hooks. Here such a wall is a row
of columns, each a stack of tiers from the floor up, and every tier is either a box the cabinet scheme
already builds (carcass.py: a cabinet, drawers, a wardrobe, open shelves) or the few parts a niche needs:
the uprights at its sides, a back of boards or slats, hooks. A seat may lie over the bottom row.

The heights are not read off a picture: they are set by norms and practice, the same for every column, so
the rows line up: the seat at sitting height, hooks no higher than the norm allows, wall cabinets above a
standing person's head up to the ceiling. Only the widths follow the proportions of what was seen.

Three layouts share this: a wall to the ceiling (a hall, a built-in bookcase or wardrobe); a kitchen, where
the bottom row stands under one worktop at working height and the wall cabinets hang above the splash
zone; and a piece standing on its own (a chest, a TV stand, a shelf unit), whose height is its own and
whose tiers share it, with nothing hung on the wall.
"""

from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from lunagpt.cad import carcass, sizes
from lunagpt.cad.carcass import Advice, Board, Carcass, Holds

Layout = Literal["wall", "kitchen", "piece"]
Part = Literal["base_cabinet", "drawers", "open", "niche", "wall_cabinet", "tall_cabinet", "hanging", "open_shelves"]
BOXES: dict[str, str] = {  # what each boxed tier is called in the parts list
    "base_cabinet": "Тумба", "drawers": "Комод", "wall_cabinet": "Верхний шкаф", "tall_cabinet": "Шкаф",
    "hanging": "Шкаф для одежды", "open_shelves": "Стеллаж",
}  # fmt: skip
UNDER_SEAT = ("base_cabinet", "drawers", "open", "open_shelves")
UNDER_COUNTER = UNDER_SEAT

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
MIN_HANGING_MM = 400.0  # practice: narrower than this a clothes rail holds only a few hangers
COUNTER_MM = 860.0  # the worktop's top: ГОСТ Р 50782 and practice give 850–900 mm
WORKTOP_MM = 38.0
KITCHEN_PLINTH_MM = 100.0
SPLASH_MM = 600.0  # practice: 550–650 mm from the worktop to the wall cabinets
WALL_MIN_HEIGHT_MM = 1800.0  # a wall or a kitchen is measured to the ceiling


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
    layout: Layout = "wall"
    height: float = Field(ge=300, le=3200)  # of the place, floor to ceiling; of the piece itself for a piece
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
    worktop_material: str = f"столешница {WORKTOP_MM:g} мм"
    seat_color: tuple[float, float, float] = (0.72, 0.52, 0.32)
    handle_color: tuple[float, float, float] = (0.12, 0.12, 0.13)
    not_built: list[str] = Field(default_factory=list)  # what was in the picture but is not furniture

    @model_validator(mode="after")
    def _fits(self) -> "Wall":
        if self.upper_depth > self.depth:
            self.upper_depth = self.depth
        if self.layout != "piece" and self.height < WALL_MIN_HEIGHT_MM:
            raise ValueError("a wall is measured to the ceiling: at least 1800 mm")
        if self.layout != "wall":
            self.bench = False
        return self


def least(column: Column) -> float:
    """How narrow a column may be: a clothes rail needs room for hangers."""
    return MIN_HANGING_MM if any(tier.part == "hanging" for tier in column.tiers) else MIN_COLUMN_MM


def widths(wall: Wall) -> list[float]:
    """Each column's width in whole millimetres, in the proportions seen, adding up to the wall's."""
    total = sum(column.share for column in wall.columns)
    out = [float(round(wall.width * column.share / total)) for column in wall.columns]
    out[-1] = wall.width - sum(out[:-1])
    if any(width < least(column) for width, column in zip(out, wall.columns, strict=True)):
        raise ValueError("a column comes out too narrow: fewer columns or a wider wall")
    return out


def fitted(columns: list[Column], width: float) -> list[Column]:
    """The columns made to fit the width: a too narrow one is widened at its neighbours' expense, and
    when there is no room for all of them the narrowest is merged into the narrower neighbour."""
    columns = [column.model_copy(deep=True) for column in columns]
    while len(columns) > 1 and sum(least(column) for column in columns) > width:
        index = min(range(len(columns)), key=lambda i: columns[i].share)
        gone = columns.pop(index)
        neighbours = [i for i in (index - 1, index) if 0 <= i < len(columns)]
        keep = min(neighbours, key=lambda i: columns[i].share)
        columns[keep].share += gone.share
    total = sum(column.share for column in columns)
    sizes = [width * column.share / total for column in columns]
    for _ in range(len(columns)):
        short = sum(max(0.0, least(c) - size) for c, size in zip(columns, sizes, strict=True))
        if short <= 0:
            break
        spare = sum(max(0.0, size - least(c)) for c, size in zip(columns, sizes, strict=True))
        sizes = [
            max(least(c), size - short * max(0.0, size - least(c)) / spare) if spare else size
            for c, size in zip(columns, sizes, strict=True)
        ]
    for column, size in zip(columns, sizes, strict=True):
        column.share = size / width
    return columns


def top_of(wall: Wall) -> float:
    """How high the furniture stands: under the ceiling for a wall or a kitchen, its own for a piece."""
    return wall.height if wall.layout == "piece" else wall.height - CEILING_GAP_MM


def upper_bottom(wall: Wall) -> float:
    """Where wall cabinets start: above a standing person's head, and no more than 900 mm tall; in a
    kitchen, above the splash zone over the worktop."""
    top = top_of(wall)
    if wall.layout == "kitchen":
        return COUNTER_MM + SPLASH_MM
    return top - max(UPPER_MIN_MM, min(UPPER_MAX_MM, top - UPPER_FROM_MM))


def upper_top(wall: Wall) -> float:
    """Where wall cabinets end: at the ceiling gap, or in a kitchen no taller than 900 mm."""
    if wall.layout == "kitchen":
        return min(top_of(wall), upper_bottom(wall) + UPPER_MAX_MM)
    return top_of(wall)


def counter(column: Column) -> bool:
    """Whether a kitchen column's bottom stands under the worktop: a base cabinet or drawers always, an
    open place only when something is over it."""
    first = column.tiers[0].part
    return first in ("base_cabinet", "drawers") or (len(column.tiers) > 1 and first in UNDER_COUNTER)


def seat_top(wall: Wall) -> float:
    return SEAT_HEIGHT_MM if wall.bench else 0.0


def bands(wall: Wall, column: Column) -> list[tuple[float, float]]:
    """Where each tier of a column starts and ends, from the floor. The seat's tier, the wall cabinets and
    a tall cabinet have their heights by the rules; the tiers between share what is left."""
    tiers = column.tiers
    top = upper_top(wall) if wall.layout == "kitchen" else top_of(wall)
    low, high = 0.0, top
    fixed: dict[int, tuple[float, float]] = {}
    if wall.bench and tiers[0].part in UNDER_SEAT:
        fixed[0] = (0.0, SEAT_HEIGHT_MM - SEAT_MM)
        low = SEAT_HEIGHT_MM
    if wall.layout == "kitchen" and counter(column):
        fixed[0] = (0.0, COUNTER_MM - WORKTOP_MM)
        low = COUNTER_MM
    if wall.layout != "piece" and len(tiers) > 1 and tiers[-1].part == "wall_cabinet":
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
    # What was seen may not fit the height it gets: fewer shelves or drawers, never a refusal.
    while True:
        try:
            carcass.boards(spec)
            return spec
        except ValueError:
            if spec.shelves > (1 if tier.part == "wall_cabinet" else 0):
                spec = spec.model_copy(update={"shelves": spec.shelves - 1})
            elif spec.drawers > 1:
                spec = spec.model_copy(update={"drawers": spec.drawers - 1})
            elif spec.partitions:
                spec = spec.model_copy(update={"partitions": spec.partitions - 1})
            else:
                raise


def _box(wall: Wall, tier: Tier, width: float, low: float, high: float, title: str, partitions: int) -> Carcass:
    upper = tier.part == "wall_cabinet"
    return Carcass(
        title=title, width=width, height=high - low, depth=wall.upper_depth if upper else wall.depth,
        board=wall.board, material=wall.material, color=wall.color, door_material=wall.door_material,
        door_color=wall.door_color, doors=0 if tier.part == "drawers" else tier.doors,
        drawers=max(1, tier.drawers) if tier.part == "drawers" else 0,
        shelves=(min(1, tier.shelves) if tier.part == "hanging" else max(1, tier.shelves) if upper else tier.shelves)
        if tier.part != "drawers" else 0,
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
            if wall.layout == "kitchen" and tier.back == "wall" and not tier.shelves and not tier.hooks:
                continue  # over the worktop, or a gap for an appliance: the wall itself, nothing to build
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
    if wall.layout == "kitchen":
        proud = t + (carcass.FRAME_MM[1] if wall.fronts == "frame" else 0.0)
        run = []
        for index in range(len(wall.columns) + 1):
            if index < len(wall.columns) and counter(wall.columns[index]):
                run.append(index)
                continue
            if run:
                x0, x1 = starts[run[0]], starts[run[-1]] + xs[run[-1]]
                over = carcass.WORKTOP_OVERHANG_MM
                size = (x1 - x0, d + proud + over, WORKTOP_MM)
                at = (x0, -proud - over, COUNTER_MM - WORKTOP_MM)
                loose.append(Board("Столешница", size, at, wall.worktop_material, "worktop"))
                run = []
    return [*out, (None, loose)]


def boards(wall: Wall) -> list[Board]:
    return [board for _, parts in layout(wall) for board in parts]


def zones(count: int) -> str:
    """«1 зона», «3 зоны», «5 зон»."""
    tail = count % 100
    word = "зона" if tail % 10 == 1 and tail != 11 else "зоны" if tail % 10 in (2, 3, 4) and tail // 10 != 1 else "зон"
    return f"{count} {word}"


def hung(wall: Wall) -> bool:
    """Whether any cabinet hangs on the wall."""
    return wall.layout != "piece" and any(
        len(column.tiers) > 1 and column.tiers[-1].part == "wall_cabinet" for column in wall.columns
    )


def facts(wall: Wall) -> list[str]:
    every = boards(wall)
    count = {kind: sum(b.kind == kind for b in every) for kind in ("door", "front", "hook")}
    out = [sizes.overall(wall.width, wall.depth, top_of(wall))]
    if len(wall.columns) > 1:
        out[0] += f", {zones(len(wall.columns))} по ширине"
    parts = []
    if count["door"]:
        parts.append(f"дверей {count['door']}")
    if count["front"]:
        parts.append(f"ящиков {count['front']}")
    if count["hook"]:
        parts.append(f"крючков {count['hook']}")
    if parts:
        out.append(", ".join(parts).capitalize())
    if any(b.kind == "seat" for b in every):
        out.append(f"Скамья, сиденье на высоте {SEAT_HEIGHT_MM:g} мм")
    if any(b.kind == "worktop" for b in every):
        out.append(f"Столешница на высоте {COUNTER_MM:g} мм")
    if hung(wall):
        till = "до потолка" if upper_top(wall) >= top_of(wall) else f"до {upper_top(wall):g} мм"
        out.append(f"Верхние шкафы от {upper_bottom(wall):g} мм {till}")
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
        if spec.partitions and spec.shelves:  # not in the photo: put in so the shelves hold what they carry
            whole = carcass.section_width(spec.model_copy(update={"partitions": 0}))
            out.append(
                Advice(
                    f"В «{spec.title}» поставила перегородку, которой нет на фото: полка {whole:.0f} мм под "
                    f"«{carcass.HOLDS[spec.holds]}» прогнулась бы, для плиты {spec.board:.0f} мм предел около "
                    f"{carcass.shelf_limit(spec):.0f} мм.",
                    "расчёт по норме прогиба ГОСТ 16371-2014, п. 5.2.30",
                    "calculation",
                )
            )
    if hung(wall):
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
    if top_of(wall) >= carcass.TALL_MM:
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
    t, w, top = wall.board, wall.width, top_of(wall)
    colors = carcass.colors_of(
        Carcass(title="", width=600, height=600, depth=300, color=wall.color, door_color=wall.door_color,
                worktop_color=wall.seat_color, handle_color=wall.handle_color)
    )  # fmt: skip
    lines = [f"# {wall.title}: {w:g} × {top:g} × {wall.depth:g} мм. Собрано по размерам, без догадок."]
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
    uppers = hung(wall)
    made = boards(wall)
    seat = [SEAT_HEIGHT_MM] if any(b.kind == "seat" for b in made) else []
    counter = [COUNTER_MM] if any(b.kind == "worktop" for b in made) else []
    over = [upper_bottom(wall), upper_top(wall)] if uppers else []
    stops = sorted({0.0, *seat, *counter, *over, top})
    rights = [
        f"dim(({w:g}, 0, {a:g}), ({w:g}, 0, {b:g}), side='right')" for a, b in zip(stops, stops[1:], strict=False)
    ]
    side = ["view('left', title='Вид сбоку')", f"dim((0, {-t:g}, 0), (0, {wall.depth:g}, 0))"]
    hide = "['дверь', 'ручка', 'фасад', 'рамка']"
    lines += ["sheet('Общий вид')", "view('front', title='Вид спереди')", *overall, *rights, *side]
    lines += ["sheet('Внутри')", f"view('front', hide={hide}, title='Внутри, двери сняты')"]
    doors = sum(b.kind == "door" for b in made)
    if doors:
        lines.append(f"item('Петля накладная', {2 * doors}, 'число уточнить')")
    if uppers:
        lines.append("item('Навес для шкафа или монтажная шина', 1, 'по числу верхних шкафов')")
    lines.append("item('Конфирмат 7×50', 60, 'оценка')")
    lines.append("require('Кромки деталей из плиты облицевать кромкой.')")
    if wall.layout == "wall":
        lines.append(f"require('Верхние шкафы ставить с зазором {CEILING_GAP_MM:g} мм до потолка.')")
    return "\n".join(lines) + "\n"
