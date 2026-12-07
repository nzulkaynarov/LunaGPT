"""What a person can have built from sizes, and the few questions that take them there.

A kind is a piece people make at home: a cabinet with doors, a shelf unit, a chest of drawers, a
wardrobe, a kitchen base unit, a low stand. Each starts from sizes and settings that make a sound piece,
so a person who answers nothing but the three sizes still gets something that stands, holds and passes
the norms; every further question is one tap. The conversation itself lives in piece_desk.py; here is
only what is asked, what the answers mean, and the piece they make. No model is asked anything.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from lunagpt.cad import carcass
from lunagpt.cad.carcass import Carcass

OTHER = "other"  # the answer "a size of my own", typed as a number

# Board finishes a person picks by name; the colour is what the picture paints it with.
BODY = {
    "white": ("белый", (0.92, 0.91, 0.88)),
    "oak": ("дуб светлый", (0.8, 0.68, 0.5)),
    "walnut": ("орех", (0.55, 0.38, 0.24)),
    "graphite": ("графит", (0.25, 0.26, 0.28)),
}
FRONTS = {
    **BODY,
    "olive": ("олива", (0.45, 0.5, 0.3)),
    "blue": ("серо-голубой", (0.55, 0.62, 0.68)),
}
HOLDS = {"books": "📚 Книги", "dishes": "🍽 Посуда", "things": "🧺 Вещи", "clothes": "👕 Бельё"}
HANDLES = {"bar": "Скобы", "knob": "Круглые", "none": "Без ручек"}
PANELS = {"flat": "Гладкие", "frame": "С рамкой"}
Limits = dict[str, tuple[float, float]]
LIMITS: Limits = {"width": (200.0, 3000.0), "height": (200.0, 2800.0), "depth": (150.0, 900.0)}
WALL_LIMITS: Limits = {"width": (500.0, 6000.0), "height": (1800.0, 3200.0), "depth": (250.0, 700.0)}
PIECE_LIMITS: Limits = {"width": (300.0, 3000.0), "height": (300.0, 2800.0), "depth": (250.0, 700.0)}
STYLE = ("handle", "panel")  # how the fronts look: asked only when a person comes back to change it


@dataclass(frozen=True)
class Kind:
    code: str
    title: str
    icon: str
    base: dict[str, Any]  # the settings a sound piece of this kind starts from
    widths: tuple[int, ...]
    heights: tuple[int, ...]  # from the floor to the very top, worktop included
    depths: tuple[int, ...]
    steps: tuple[str, ...]  # the questions after the sizes, in order
    shelves: tuple[int, ...] = (2, 3, 4, 5)
    width: int = 800  # what the first screen suggests
    hint: str = ""  # one line under the kind's height question
    limits: Limits = field(default_factory=lambda: LIMITS)
    later: tuple[str, ...] = STYLE  # questions not asked on the way, only offered to change afterwards


KINDS: dict[str, Kind] = {
    kind.code: kind
    for kind in (
        Kind(
            "cab", "Шкаф с дверями", "🚪", {"doors": 2, "shelves": 4, "plinth": 80.0},
            (600, 800, 1000, 1200), (1800, 2000, 2200), (350, 400, 450, 600),
            ("sections", "shelves", "doors", "holds", "body", "fronts"),
        ),
        Kind(
            "rack", "Стеллаж", "📚", {"shelves": 4, "holds": "books"},
            (600, 800, 900, 1200), (1200, 1800, 2000), (250, 300, 350, 400),
            ("sections", "shelves", "holds", "body"),
            later=(),
        ),
        Kind(
            "chest", "Комод", "🗄", {"drawers": 3, "plinth": 60.0},
            (600, 800, 900, 1200), (750, 850, 1000), (400, 450, 500),
            ("sections", "drawers", "body", "fronts"),
        ),
        Kind(
            "robe", "Шкаф для одежды", "👔", {"doors": 2, "shelves": 1, "rail": True, "holds": "clothes"},
            (800, 1000, 1200, 1600), (2000, 2100, 2400), (550, 600, 650),
            ("sections", "hat", "body", "fronts"),
            width=1000,
        ),
        Kind(
            "kitchen", "Кухонная тумба", "🍳",
            {"drawers": 3, "plinth": 100.0, "worktop": 38.0, "worktop_material": "столешница 38 мм"},
            (400, 450, 500, 600, 800), (850, 860, 900), (560,),
            ("drawers", "body", "fronts"),
            width=600, hint="Высота — до верха столешницы.",
        ),
        Kind(
            "stand", "Тумба", "📺", {"doors": 2, "shelves": 1, "plinth": 60.0},
            (800, 1200, 1600), (450, 500, 600, 800), (350, 400, 450),
            ("sections", "shelves", "doors", "body", "fronts"),
            shelves=(0, 1, 2), width=1200,
        ),
    )
}  # fmt: skip

# Furniture read from a photo: what it is made of comes from the photo, so only sizes are asked, and
# which sizes depends on what it is. A wall and a kitchen are measured to the ceiling; a piece on its own
# is measured itself, with the sizes its kind suggests. The look may be changed afterwards.
PHOTO_LOOK = ("body", "fronts", *STYLE)
PHOTO = Kind(
    "photo",
    "По фото",
    "📷",
    {},
    (1800, 2000, 2400, 2600, 3000),
    (2500, 2600, 2700, 2800),
    (350, 400, 450, 500, 600),
    (),
    width=2400,
    hint="До потолка: верхние шкафы встанут под него.",
    limits=WALL_LIMITS,
    later=PHOTO_LOOK,
)
PHOTO_KINDS: dict[str, Kind] = {
    "photo": PHOTO,
    "photo-kitchen": Kind(
        "photo-kitchen", "По фото", "📷", {}, (1800, 2400, 3000, 3600), (2500, 2600, 2700, 2800), (560, 600, 650),
        (), width=2400, hint="До потолка. Столешница встанет на 860 мм, верхние шкафы — над ней.",
        limits=WALL_LIMITS, later=PHOTO_LOOK,
    ),
    **{
        f"photo-{code}": Kind(
            f"photo-{code}", "По фото", "📷", {}, kind.widths, kind.heights, kind.depths, (), width=kind.width,
            hint="Высота самой вещи, от пола до верха.", limits=PIECE_LIMITS, later=PHOTO_LOOK,
        )
        for code, kind in KINDS.items() if code in ("chest", "stand", "rack", "robe", "cab")
    },
}  # fmt: skip


# The parts of a photo that have shelves in them. What the shelves carry decides how long one may be,
# and a photo does not show whether it is books or towels, so it is asked.
SHELVED_PARTS = frozenset({"open_shelves", "open_niche", "wall_cabinet", "base_cabinet", "tall_cabinet"})


def shelved(reading: dict[str, Any] | None) -> bool:
    """Whether the furniture read from a photo has shelves."""
    columns = reading.get("columns") if isinstance(reading, dict) else None
    for column in columns if isinstance(columns, list) else []:
        tiers = column.get("tiers") if isinstance(column, dict) else None
        for tier in tiers if isinstance(tiers, list) else []:
            if isinstance(tier, dict) and (tier.get("part") in SHELVED_PARTS or tier.get("shelves")):
                return True
    return False


def photo_kind(layout: str, piece: str) -> str:
    """The kind whose sizes are asked for furniture read from a photo."""
    return "photo-kitchen" if layout == "kitchen" else f"photo-{piece}" if layout == "piece" else "photo"


def is_photo(code: str) -> bool:
    return code in PHOTO_KINDS


def kind_of(code: str) -> Kind:
    return PHOTO_KINDS[code] if code in PHOTO_KINDS else KINDS[code]


# What a person may come back to change, and the questions that belong to it.
CHANGES: dict[str, tuple[str, tuple[str, ...]]] = {
    "size": ("📏 Размеры", ("width", "height", "depth")),
    "inside": ("🗂 Внутри", ("sections", "shelves", "hat", "drawers", "doors", "holds")),
    "color": ("🎨 Цвета", ("body", "fronts")),
    "style": ("🚪 Ручки и фасады", STYLE),
}


@dataclass
class Draft:
    """A piece being described: its kind, the settings so far, and which question is next. `back` is
    set when a person returned to change one thing: after it, the piece is built again at once."""

    kind: str
    settings: dict[str, Any] = field(default_factory=dict)
    step: int = 0
    back: bool = False
    asked: tuple[str, ...] = ()  # when coming back: only these questions, then build
    reading: dict[str, Any] | None = None  # what a model saw in the photo, for a piece made from one

    def dump(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "settings": self.settings, "step": self.step, "back": self.back,
            "asked": list(self.asked), "reading": self.reading,
        }  # fmt: skip

    @classmethod
    def load(cls, data: dict[str, Any]) -> "Draft":
        return cls(data["kind"], dict(data.get("settings") or {}), int(data.get("step") or 0),
                   bool(data.get("back")), tuple(data.get("asked") or ()), data.get("reading"))  # fmt: skip


def start(code: str) -> Draft:
    kind = kind_of(code)
    settings = {"title": kind.title, **kind.base}
    if not is_photo(code):  # a photo's colours come from the photo until a person picks others
        settings.setdefault("holds", "things")
        _paint(settings, "body", "white")
    return Draft(code, settings)


def steps(draft: Draft) -> tuple[str, ...]:
    if draft.asked:
        return draft.asked
    return ("width", "height", "depth", *kind_of(draft.kind).steps, *_photo_steps(draft))


def _photo_steps(draft: Draft) -> tuple[str, ...]:
    return ("holds",) if is_photo(draft.kind) and shelved(draft.reading) else ()


def current(draft: Draft) -> str | None:
    """The question to ask now, or None when the piece is described."""
    all_steps = steps(draft)
    return all_steps[draft.step] if draft.step < len(all_steps) else None


@dataclass(frozen=True)
class Question:
    text: str
    options: list[tuple[str, str]]  # label, value; OTHER asks for a number
    width: int = 2  # buttons in a row


def question(draft: Draft) -> Question:
    kind, step = kind_of(draft.kind), current(draft)
    if step == "width":
        return Question("📏 Ширина, мм?", [*_sizes(kind.widths), ("✍️ Другая", OTHER)], 3)
    if step == "height":
        lead = "📏 Высота, мм?" + (f"\n{kind.hint}" if kind.hint else "")
        return Question(lead, [*_sizes(kind.heights), ("✍️ Другая", OTHER)], 3)
    if step == "depth":
        return Question("📏 Глубина, мм?", [*_sizes(kind.depths), ("✍️ Другая", OTHER)], 3)
    if step == "sections":
        return Question("🗂 Сколько секций по ширине?", [(str(n), str(n)) for n in (1, 2, 3, 4)], 4)
    if step == "shelves":
        return Question("🗂 Сколько полок в каждой секции?", [(str(n), str(n)) for n in kind.shelves], 4)
    if step == "hat":
        return Question("🧢 Полка над штангой, для шапок и коробок?", [("Да", "1"), ("Нет", "0")])
    if step == "drawers":
        return Question("🗄 Сколько ящиков в секции?", [(str(n), str(n)) for n in (2, 3, 4, 5)], 4)
    if step == "doors":
        return Question("🚪 Сколько дверей?", [(str(n), str(n)) for n in (1, 2, 3, 4)], 4)
    if step == "holds":
        return Question("📦 Что будет на полках?", [(label, code) for code, label in HOLDS.items()])
    if step == "body":
        return Question("🎨 Цвет корпуса?", [(name.capitalize(), code) for code, (name, _) in BODY.items()])
    if step == "fronts":
        options = [("Как корпус", "same"), *((name.capitalize(), code) for code, (name, _) in FRONTS.items())]
        return Question("🎨 Цвет фасадов?", options, 3)
    if step == "handle":
        return Question("🔘 Какие ручки?", [(label, code) for code, label in HANDLES.items()], 3)
    if step == "panel":
        return Question("🚪 Какие фасады?", [(label, code) for code, label in PANELS.items()])
    raise ValueError(f"no question at step {step!r}")


def _sizes(values: tuple[int, ...]) -> list[tuple[str, str]]:
    return [(f"{value}", str(value)) for value in values]


def _paint(settings: dict[str, Any], which: str, code: str) -> None:
    if which == "body":
        name, color = BODY[code]
        settings["material"], settings["color"] = f"ЛДСП 16 мм, {name}", color
    elif code == "same":
        settings["door_material"], settings["door_color"] = None, None
    else:
        name, color = FRONTS[code]
        settings["door_material"], settings["door_color"] = f"ЛДСП 16 мм, {name}", color


def number(text: str, step: str, limits: Limits = LIMITS) -> float:
    """A size typed by a person: «900», «90 см», «0,9 м». Raises ValueError with what to type instead."""
    cleaned = text.strip().lower().replace(",", ".").replace(" ", "")
    scale = 1.0
    for unit, factor in (("мм", 1.0), ("см", 10.0), ("м", 1000.0)):
        if cleaned.endswith(unit):
            cleaned, scale = cleaned[: -len(unit)], factor
            break
    try:
        value = float(cleaned) * scale
    except ValueError:
        raise ValueError("Нужно число в миллиметрах, например 900.") from None
    low, high = limits[step]
    if not low <= value <= high:
        raise ValueError(f"Нужно от {low:g} до {high:g} мм.")
    return round(value)


def answer(draft: Draft, value: str) -> None:
    """Take an answer to the current question and move on. Raises ValueError for one that cannot be."""
    step, settings = current(draft), draft.settings
    if step in ("width", "height", "depth"):
        size = number(value, step, kind_of(draft.kind).limits)
        if step == "height" and settings.get("worktop"):
            size -= float(settings["worktop"])  # the body stands under the worktop
        settings[step] = size
    elif step == "sections":
        settings["partitions"] = int(value) - 1
    elif step in ("shelves", "hat"):
        settings["shelves"] = int(value)
    elif step in ("drawers", "doors"):
        settings[step] = int(value)
    elif step == "holds":
        settings["holds"] = value if value in HOLDS else "things"
    elif step in ("body", "fronts"):
        if value not in (FRONTS if step == "fronts" else BODY) and value != "same":
            raise ValueError("Такого цвета нет в списке.")
        _paint(settings, step, value)
    elif step == "handle":
        if value not in HANDLES:
            raise ValueError("Таких ручек нет в списке.")
        settings["handle"] = value
    elif step == "panel":
        if value not in PANELS:
            raise ValueError("Таких фасадов нет в списке.")
        settings["fronts"] = value
    draft.step += 1


def revisit(draft: Draft, change: str) -> None:
    """Go back to change one group of answers; after them the piece is built again."""
    wanted = CHANGES[change][1]
    draft.asked = tuple(step for step in _all(draft) if step in wanted)
    draft.step, draft.back = 0, True


def _all(draft: Draft) -> tuple[str, ...]:
    kind = kind_of(draft.kind)
    return ("width", "height", "depth", *kind.steps, *_photo_steps(draft), *kind.later)


def changes(draft: Draft) -> list[tuple[str, str]]:
    """The groups a person may return to for this kind: label and code."""
    have = _all(draft)
    return [(label, code) for code, (label, wanted) in CHANGES.items() if any(step in have for step in wanted)]


# What a refused piece tells a person: the scheme's reasons, said plainly, with what to do.
REASONS = {
    "sections come out too small": "Секции выходят слишком узкими или полки — слишком частыми. Убери секцию или полку.",
    "drawers come out too low": "Ящики выходят слишком низкими. Сделай ящиков меньше или вещь выше.",
    "too shallow for drawers": "Для ящиков мелко: нужна глубина хотя бы 270 мм.",
}


def piece(draft: Draft) -> Carcass:
    """The piece the answers describe. Raises ValueError with a reason a person understands."""
    try:
        spec = Carcass.model_validate(draft.settings)
        carcass.boards(spec)
    except ValidationError as exc:
        raise ValueError("Такие размеры не подходят. Проверь ширину, высоту и глубину.") from exc
    except ValueError as exc:
        said = next((text for key, text in REASONS.items() if key in str(exc)), "Так собрать не получится.")
        raise ValueError(said) from exc
    return spec
