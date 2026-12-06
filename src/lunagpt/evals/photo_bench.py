"""python -m lunagpt.evals.photo_bench [case ...]: how well a photo of furniture is read, measured.

Every photo in the set is read RUNS times by the same model and with the same prompt a person's photo
gets, and each reading is held against what is really in the photo: is it furniture at all, how many
zones, which parts, how many doors, drawers and hooks, a bench, the handles. A reading passes when every
check holds. The table says, per photo, how many readings passed and how many different readings the
runs gave: the first is accuracy, the second is how much the same photo can come out differently.

The photos are not in the repository (one is of the family's own hall); they live in
/data/photo-bench/photos. Every reading is kept, so the rules that turn a reading into a wall can be
changed and scored again for free:

    make photo-bench                          # read every photo, RUNS times each (paid, ~1 cent a reading)
    make photo-bench CASES="hall-owner"       # some
    make photo-bench FROM=/data/photo-bench/runs/20261206-150000   # score kept readings again, free
"""

import asyncio
import base64
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lunagpt.assistant import project_llm
from lunagpt.cad import photo, wall
from lunagpt.cad.wall import Wall
from lunagpt.config import settings

RUNS = 3
PARALLEL = 4
TIMEOUT_SECONDS = 120.0
Span = tuple[int, int]


@dataclass(frozen=True)
class Case:
    """What a right reading of one photo says. Only what can be told from the photo is checked, and
    the place is the one a person measures: the width of the wall, floor to ceiling, the depth."""

    photo: str
    furniture: bool = True
    zones: Span = (1, 9)
    parts: frozenset[str] = frozenset()  # each of these must be somewhere
    only: frozenset[str] = frozenset()  # when given: no part outside these
    doors: Span | None = None  # over the whole piece
    drawers: Span | None = None
    hooks: Span | None = None
    bench: bool | None = None
    handle: str | None = None
    fronts: str | None = None
    place: tuple[float, float, float] = (2400.0, 2600.0, 450.0)  # the place measured: wall, to the ceiling
    own: tuple[float, float, float] | None = None  # the piece itself measured, when it is read as a piece
    layout: str | None = None  # how it must be read: wall, kitchen or piece; None takes either
    top: Span | None = None  # how high the built piece may stand, mm: a chest is not built to the ceiling
    counter: bool = False  # a kitchen: a worktop at working height, 850–910 mm (ГОСТ Р 50782 practice)
    note: str = ""


def _set(*names: str) -> frozenset[str]:
    return frozenset(names)


HALL = _set("open_shelves", "niche", "open")
ROBE = _set("hanging", "tall_cabinet")
CASES: dict[str, Case] = {
    case.photo: case
    for case in (
        Case("hall-owner", zones=(2, 3), layout="wall",
             parts=_set("base_cabinet", "niche", "wall_cabinet"), doors=(6, 10),
             hooks=(3, 6), bench=True, handle="knob", fronts="frame",
             note="bench over a cabinet, mirror niche on the left, slatted niche with 4 hooks, wall cabinets above"),
        Case("hall-red-cubbies", zones=(1, 3), layout="wall", place=(1000.0, 2600.0, 400.0), only=HALL, doors=(0, 0),
             hooks=(2, 4), bench=True, note="wall shelf with 3 cubbies and 3 hooks; a bench with basket cubbies"),
        Case("hall-log-hooks", zones=(1, 2), layout="wall", place=(1600.0, 2600.0, 400.0), only=_set("niche", "open"),
             doors=(0, 0), hooks=(3, 7), bench=True, note="a row of hooks on a plank wall over a log bench"),
        Case("chest-white-6", zones=(1, 2), place=(800.0, 2600.0, 480.0), own=(800.0, 1230.0, 480.0), layout="piece",
             top=(1000, 1250),
             parts=_set("drawers"), only=_set("drawers"), drawers=(5, 6), doors=(0, 0), handle="none",
             note="2 small drawers over 4 wide ones, no handles"),
        Case("chest-wide-double", zones=(2, 4), place=(1600.0, 2600.0, 480.0), own=(1600.0, 1230.0, 480.0),
             layout="piece", top=(1000, 1250),
             parts=_set("drawers"), only=_set("drawers"), drawers=(10, 12), doors=(0, 0), handle="none",
             note="two chests side by side, each 2 small over 4 wide"),
        Case("cubes-white", zones=(1, 4), place=(1470.0, 2600.0, 390.0), own=(1470.0, 770.0, 390.0), layout="piece",
             top=(700, 800), only=HALL,
             doors=(0, 0), note="a 4 x 2 cube shelf, all open"),
        Case("builtin-bookcase-doors", zones=(2, 3), layout="wall",
             parts=_set("base_cabinet", "open_shelves"), doors=(3, 6),
             drawers=(0, 0), handle="bar", note="built-in: base cabinets with doors, open shelves above"),
        Case("builtin-bookcase-tall", zones=(3, 4), layout="wall",
             parts=_set("open_shelves", "base_cabinet"), doors=(2, 2),
             drawers=(0, 0), note="4 tall open columns, one with a 2-door cabinet at the bottom"),
        Case("kitchen-cream", zones=(2, 9), layout="kitchen", place=(3000.0, 2600.0, 600.0),
             parts=_set("wall_cabinet", "base_cabinet"), fronts="frame", counter=True,
             note="corner kitchen, raised-panel fronts, some glass upper doors"),
        Case("kitchen-varde", zones=(2, 3), layout="kitchen", place=(1800.0, 2600.0, 600.0),
             parts=_set("drawers", "wall_cabinet"),
             drawers=(3, 3), counter=True,
             note="tall cabinet, wall cabinet with 2 flaps, base with 3 drawers, sink base"),
        Case("tv-besta-white", zones=(2, 5), place=(2400.0, 2600.0, 420.0), own=(2400.0, 1300.0, 420.0),
             layout="piece", top=(1100, 1350),
             parts=_set("drawers"), drawers=(2, 2), handle="none",
             note="low bench: door, 2 drawers, door; a cabinet with a glass top door on the left"),
        Case("tv-hemnes", zones=(1, 2), place=(1250.0, 2600.0, 470.0), own=(1250.0, 570.0, 470.0), layout="piece",
             top=(500, 650),
             parts=_set("drawers", "open_shelves"), drawers=(2, 2), doors=(0, 0), handle="knob",
             note="2 open shelves over 2 drawers, knobs"),
        Case("wardrobe-3doors", zones=(1, 3), place=(1500.0, 2600.0, 580.0), own=(1500.0, 2360.0, 580.0),
             top=(2000, 2590), only=ROBE,
             doors=(3, 3), drawers=(0, 0), handle="bar", note="3-door wardrobe, bar handles"),
        Case("wardrobe-builtin-6", zones=(1, 9), only=ROBE, doors=(6, 10), drawers=(0, 0),
             note="built-in corner wardrobe, 6 + 2 doors"),
        Case("wardrobe-open-inside", zones=(1, 3), place=(1500.0, 2600.0, 600.0), own=(1500.0, 2360.0, 600.0),
             only=ROBE, doors=(3, 5),
             handle="bar", note="wardrobe with a door open: hanging rail and shoe shelves; doors run off the frame"),
        Case("no-corridor", furniture=False, note="an empty corridor"),
        Case("no-door", furniture=False, note="an entrance door"),
        Case("no-table", furniture=False, note="a coffee table: furniture, but not a carcass to repeat"),
    )
}  # fmt: skip


@dataclass
class Scored:
    case: str
    failed: list[str]
    told: str
    cost: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.failed


def _within(name: str, value: int, span: Span | None) -> list[str]:
    if span is None or span[0] <= value <= span[1]:
        return []
    want = str(span[0]) if span[0] == span[1] else f"{span[0]}–{span[1]}"
    return [f"{name} {value}, нужно {want}"]


def check(case: Case, reading: dict[str, Any] | None) -> tuple[list[str], str]:
    """What is wrong with a reading of the case's photo, and the reading said in one line."""
    if reading is None:
        return ["нет ответа"], "—"
    try:
        sizes = case.place
        if photo.layout_of(reading)[0] == "piece":
            sizes = case.own or case.place  # a piece is measured itself, as the chat asks
        built = photo.wall_of(reading, *sizes)
    except ValueError as exc:
        if "not furniture" not in str(exc) and "nothing to build" not in str(exc):
            return ["не собирается" if case.furniture else "увидела мебель"], f"ошибка: {type(exc).__name__}"
        return ([] if not case.furniture else ["не увидела мебель"]), "не мебель"
    told = " | ".join(line for line in photo.told(built) if not line.startswith("Не строю"))
    if not case.furniture:
        return ["увидела мебель"], told
    return _failed(case, built), told


def _failed(case: Case, built: Wall) -> list[str]:
    tiers = [tier for column in built.columns for tier in column.tiers]
    parts = {tier.part for tier in tiers}
    failed = _within("зон", len(built.columns), case.zones)
    if case.layout is not None and built.layout != case.layout:
        failed.append(f"это {built.layout}, нужно {case.layout}")
    seen = parts | ({"open_shelves"} if "niche" in parts else set())  # an empty niche is an open shelf
    failed += [f"нет «{part}»" for part in sorted(case.parts - seen)]
    if case.only:
        failed += [f"лишнее «{part}»" for part in sorted(parts - case.only)]
    failed += _within("дверей", sum(tier.doors for tier in tiers), case.doors)
    failed += _within("ящиков", sum(tier.drawers for tier in tiers if tier.part == "drawers"), case.drawers)
    failed += _within("крючков", sum(tier.hooks for tier in tiers), case.hooks)
    if case.bench is not None and built.bench != case.bench:
        failed.append("скамья" if case.bench else "лишняя скамья")
    if case.handle is not None and built.handle != case.handle:
        failed.append(f"ручки {built.handle}, нужно {case.handle}")
    if case.fronts is not None and built.fronts != case.fronts:
        failed.append(f"фасады {built.fronts}, нужно {case.fronts}")
    try:
        made = wall.boards(built)
    except ValueError:
        return [*failed, "не собирается"]
    if case.top is not None:
        top = max(board.at[2] + board.size[2] for board in made if board.kind not in ("hook", "slat"))
        failed += _within("высота", round(top), case.top)
    if case.counter:
        tops = [board.at[2] + board.size[2] for board in made if board.kind == "worktop"]
        failed += ["нет столешницы"] if not tops else _within("столешница на", round(max(tops)), (850, 910))
    return failed


async def read(path: Path, label: str) -> tuple[dict[str, Any] | None, float]:
    """One reading, exactly as a person's photo is read; None when the model gave nothing usable."""
    costs: list[float] = []
    kind = "image/png" if path.suffix == ".png" else "image/jpeg"
    messages, tools = photo.request(base64.b64encode(path.read_bytes()).decode(), kind)
    meta = {
        "source": "luna_assistant",
        "session_id": "photo-bench",
        "tags": ["client:luna-assistant", "feature:photo-bench", f"case:{label}"],
    }
    try:
        answer = await project_llm.gateway_call(
            photo.READING_MODEL, messages, tools, meta, photo.READING_TOKENS, TIMEOUT_SECONDS, costs.append
        )
        return photo.reading_of(answer), sum(costs)
    except Exception as exc:  # a failed reading is a result to count, not a reason to stop the run
        print(f"  {label}: {type(exc).__name__}", file=sys.stderr)
        return None, sum(costs)


@dataclass
class Row:
    case: Case
    runs: list[Scored] = field(default_factory=list)

    @property
    def cells(self) -> list[str]:
        passed = sum(run.ok for run in self.runs)
        distinct = len({run.told for run in self.runs})
        problems = Counter(problem for run in self.runs for problem in run.failed)
        said = "; ".join(f"{problem} ×{times}" if times > 1 else problem for problem, times in problems.items())
        return [self.case.photo, f"{passed}/{len(self.runs)}", str(distinct), said or "—"]


HEADER = ["Фото", "Верно", "Разных чтений", "Ошибки"]


async def main(names: list[str], source: Path | None) -> int:
    base = Path(settings.cad_projects_dir).parent / "photo-bench"
    unknown = [name for name in names if name not in CASES]
    if unknown:
        print(f"error: no such case: {', '.join(unknown)}", file=sys.stderr)
        return 2
    chosen = [CASES[name] for name in names] if names else list(CASES.values())
    out = source or base / "runs" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    gate = asyncio.Semaphore(PARALLEL)

    async def one(case: Case, run: int) -> Scored:
        kept = out / f"{case.photo}-{run}.json"
        cost = 0.0
        if source is not None:
            reading = json.loads(kept.read_text(encoding="utf-8")) if kept.is_file() else None
        else:
            async with gate:
                reading, cost = await read(base / "photos" / f"{case.photo}.jpg", f"{case.photo}-{run}")
            kept.write_text(json.dumps(reading, ensure_ascii=False, indent=1), encoding="utf-8")
        failed, told = check(case, reading)
        return Scored(case.photo, failed, told, cost)

    scored = await asyncio.gather(*(one(case, run) for case in chosen for run in range(1, RUNS + 1)))
    rows = [Row(case, [s for s in scored if s.case == case.photo]) for case in chosen]
    lines = ["| " + " | ".join(HEADER) + " |", "|" + "---|" * len(HEADER)]
    lines += ["| " + " | ".join(row.cells) + " |" for row in rows]
    passed = sum(s.ok for s in scored)
    firsts = sum(row.runs[0].ok for row in rows if row.runs)
    steady = sum(len({run.told for run in row.runs}) == 1 for row in rows)
    summary = (
        f"Верных чтений: {passed} из {len(scored)}. Первое чтение верно: {firsts} из {len(rows)}. "
        f"Одинаково во всех прогонах: {steady} из {len(rows)}. Стоимость: ${sum(s.cost for s in scored):.3f}."
    )
    readings = ["", "Как прочитано:"]
    for row in rows:
        readings += [f"- {row.case.photo}:"] + [f"  {i}. {run.told}" for i, run in enumerate(row.runs, start=1)]
    report = "\n".join([*lines, "", summary, *readings])
    (out / "report.md").write_text(report + "\n", encoding="utf-8")
    print(report)
    print(f"\nПапка: {out}")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    source = None
    if args and args[0] == "--from":
        source, args = Path(args[1]), args[2:]
    sys.exit(asyncio.run(main(args, source)))
