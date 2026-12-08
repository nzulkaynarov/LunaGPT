"""A photo of furniture read into a wall Luna can build: what is in it, never how big it is.

A model looks at the photo once and says, in a fixed form, what the piece is made of: zones side by side,
each a stack from the floor up (a cabinet, drawers, an open niche with a slatted back and hooks, wall
cabinets), whether a seat runs along the bottom, the style of the fronts and handles, and the colours. It
gives proportions, not sizes: a photo has no scale. The sizes come from the place, which the person
measures; the heights come from norms. The reading is shown back in plain words before anything is built,
because a model mistakes three doors for three drawers.
"""

import json
import re
from typing import Any, Literal

from lunagpt.cad import wall as walls
from lunagpt.cad.wall import Column, Layout, Part, Tier, Wall

READING_MODEL = "luna-smart"
READING_TOKENS = 3000

LAYOUTS: list[Layout] = ["wall", "kitchen", "piece"]
PIECES = ["chest", "stand", "rack", "robe", "cab"]  # the kinds of kinds.py a piece's sizes are suggested from
TIER_PARTS = ["wall_cabinet", "base_cabinet", "drawers", "open_shelves", "open_niche", "tall_cabinet", "hanging"]
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_furniture": {"type": "boolean", "description": "На фото корпусная мебель, которую можно повторить"},
        "boards_only": {
            "type": "boolean",
            "description": "Вещь целиком из плит: боковины и стойки — сплошные плиты. false, если есть каркас из "
            "металла или бруса, тонкие стойки, ножки, открытая штанга без шкафа",
        },
        "what": {"type": "string", "description": "Что это, по-русски, 2-5 слов: «прихожая со скамьёй»"},
        "layout": {
            "type": "string",
            "enum": LAYOUTS,
            "description": (
                "wall — мебель во всю стену, до потолка или почти: прихожая, встроенный шкаф или стеллаж; "
                "kitchen — кухня со столешницей; piece — отдельная вещь, которая до потолка не доходит: "
                "комод, тумба, стеллаж, шкаф"
            ),
        },
        "piece": {
            "type": "string",
            "enum": PIECES,
            "description": "Для piece: chest — комод, stand — низкая тумба, rack — стеллаж, robe — шкаф для "
            "одежды, cab — шкаф с дверями и полками",
        },
        "columns": {
            "type": "array",
            "description": "Слева направо: вертикальные зоны мебели",
            "items": {
                "type": "object",
                "properties": {
                    "width_share": {"type": "number", "description": "Доля общей ширины, 0..1"},
                    "tiers": {
                        "type": "array",
                        "description": "Снизу вверх: из чего состоит зона. Сиденье скамьи — не ярус, см. bench_seat",
                        "items": {
                            "type": "object",
                            "properties": {
                                "part": {
                                    "type": "string",
                                    "enum": TIER_PARTS,
                                    "description": (
                                        "wall_cabinet — навесной шкаф с дверями; base_cabinet — тумба с дверями "
                                        "на полу или под сиденьем; drawers — выдвижные ящики; open_shelves — "
                                        "открытые полки; open_niche — открытое место без дверей: с крючками, "
                                        "рейками, зеркалом на стене или пустое; tall_cabinet — шкаф с дверями от "
                                        "пола; hanging — шкаф для одежды со штангой за дверями"
                                    ),
                                },
                                "height_share": {"type": "number"},
                                "doors": {"type": "integer"},
                                "drawers": {"type": "integer", "description": "Только выдвижные ящики, не двери"},
                                "shelves": {"type": "integer"},
                                "hooks": {"type": "integer", "description": "Крючков в этом ярусе этой зоны"},
                                "back": {"type": "string", "enum": ["wall", "plain", "slats"]},
                            },
                            "required": ["part", "height_share"],
                        },
                    },
                },
                "required": ["width_share", "tiers"],
            },
        },
        "bench_seat": {"type": "boolean", "description": "Сплошное сиденье поверх нижнего яруса"},
        "fronts": {"type": "string", "enum": ["flat", "frame", "glass", "slatted"]},
        "handles": {"type": "string", "enum": ["knob", "bar", "none"]},
        "colors": {
            "type": "object",
            "properties": {
                key: {"type": "string", "description": "#rrggbb; seat — сиденье скамьи или столешница"}
                for key in ("body", "fronts", "seat", "handles")
            },
        },
        "color_names": {
            "type": "object",
            "description": "Цвета словами, как их назовёт продавец плит: «серо-бежевый матовый», «дуб натуральный»",
            "properties": {key: {"type": "string"} for key in ("body", "fronts", "seat")},
        },
        "not_furniture": {"type": "array", "items": {"type": "string"}, "description": "Что на фото не строится"},
    },
    "required": ["is_furniture", "what", "layout", "columns", "fronts", "handles", "colors"],
}
PROMPT = (
    "Ты мебельщик. Посмотри на фото и опиши, из чего состоит эта корпусная мебель, сеткой: вертикальные "
    "зоны слева направо, в каждой ярусы снизу вверх. Нижний ярус под сиденьем скамьи — это тумба, ящики или "
    "открытое место (open_niche). Двери и выдвижные ящики не путай: у ящика фасад шире, чем высота, и ручка "
    "посередине. Крючки и рейки без дверей — это открытая ниша (open_niche), не шкаф. Каждую зону опиши от "
    "пола до верха целиком: открытое место у стены между нижним и верхним ярусом — тоже ярус (open_niche). "
    "Открытая дверь — всё равно шкаф с дверями: посчитай и её, а что видно внутри (штанга, полки) — "
    "это его содержимое, не открытые полки. Крючки считай только там, где они висят: полка с крючками над "
    "скамьёй — это одна зона, не повторяй её крючки в каждой зоне. Скажи, что это: стена до потолка, кухня "
    "или отдельная вещь (layout). Стол, стул, кровать, диван — не корпусная мебель. Стеллаж или вешалка на "
    "каркасе из металлических или деревянных стоек — тоже не из плит: boards_only=false. "
    "Размеров на фото нет: давай доли. Верни ответ вызовом reading."
)
PARTS: dict[str, Part] = {
    "open_niche": "niche", "wall_cabinet": "wall_cabinet", "base_cabinet": "base_cabinet", "drawers": "drawers",
    "open_shelves": "open_shelves", "tall_cabinet": "tall_cabinet", "hanging": "hanging",
}  # fmt: skip
WORDS = {  # how each tier is said back to the person
    "wall_cabinet": "верхний шкаф", "base_cabinet": "тумба", "drawers": "ящики", "open_shelves": "открытые полки",
    "niche": "открытая ниша", "open": "открыто", "tall_cabinet": "шкаф", "hanging": "шкаф для одежды",
}  # fmt: skip
BACKS: dict[str, Literal["wall", "plain", "slats"]] = {"wall": "wall", "plain": "plain", "slats": "slats"}
WHAT = {"wall": "Во всю стену, до потолка", "kitchen": "Кухня со столешницей", "piece": "Отдельная вещь"}
HANDLES = {"knob": "круглые ручки", "bar": "ручки-скобы", "none": "без ручек"}


def request(image: str, image_type: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The messages and the tool of the one call that reads a photo; `image` is base64."""
    tool = {"type": "function", "function": {"name": "reading", "description": "Что на фото", "parameters": SCHEMA}}
    content = [
        {"type": "text", "text": PROMPT},
        {"type": "image_url", "image_url": {"url": f"data:{image_type};base64,{image}"}},
    ]
    return [{"role": "user", "content": content}], [tool]


def reading_of(message: dict[str, Any]) -> dict[str, Any]:
    """The reading in a model's answer; ValueError when there is none."""
    for call in message.get("tool_calls") or []:
        if call["function"]["name"] == "reading":
            raw = call["function"].get("arguments")
            found = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            if isinstance(found, dict):
                return found
    raise ValueError("the model gave no reading")


def _rgb(value: Any, fallback: tuple[float, float, float]) -> tuple[float, float, float]:
    found = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value or "").strip())
    if not found:
        return fallback
    code = found.group(1)
    return (int(code[0:2], 16) / 255, int(code[2:4], 16) / 255, int(code[4:6], 16) / 255)


def _count(value: Any, high: int) -> int:
    try:
        return max(0, min(high, int(value)))
    except (TypeError, ValueError):
        return 0


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def items(value: Any) -> list[dict[str, Any]]:
    """The objects in a list the model gave; anything else in it, or no list at all, is nothing."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _share(value: Any) -> float:
    try:
        share = float(value)
    except (TypeError, ValueError):
        return 1.0
    return share if share > 0 else 1.0


def layout_of(reading: dict[str, Any]) -> tuple[Layout, str]:
    """What the photo shows, by how it is built: a wall to the ceiling, a kitchen or a piece on its own;
    and for a piece, the kind its sizes are suggested from."""
    layout = reading.get("layout")
    kind = reading.get("piece") if reading.get("piece") in PIECES else "cab"
    return (layout if layout in LAYOUTS else "wall"), str(kind)


def wall_of(reading: dict[str, Any], width: float, height: float, depth: float) -> Wall:
    """The wall the reading describes, fitted to the sizes the person gave. Raises ValueError when the
    photo is not of furniture this can build, or the sizes cannot hold it."""
    if not isinstance(reading, dict) or not reading.get("is_furniture", True):
        raise ValueError("not furniture")
    if reading.get("boards_only") is False:  # a frame of posts: the boxes of boards here would not be it
        raise ValueError("not furniture of boards")
    layout, _ = layout_of(reading)
    bench = layout == "wall" and bool(reading.get("bench_seat"))
    columns = []
    for column in items(reading.get("columns")):
        tiers = []
        for index, tier in enumerate(items(column.get("tiers"))):
            part = PARTS.get(str(tier.get("part")))
            if part is None:
                continue
            if bench and index == 0 and part == "niche":
                part = "open"  # the open space under a seat
            if part in ("hanging", "tall_cabinet", "base_cabinet", "wall_cabinet") and not tier.get("doors"):
                part = "niche" if index else "open"  # without doors it is an open place, whatever it was called
            if layout == "piece" and part in ("niche", "open"):
                part = "open_shelves"  # a piece on its own has no wall behind it: an open place is a box
            tiers.append(
                Tier(
                    part=part,
                    doors=_count(tier.get("doors"), 4),
                    drawers=_count(tier.get("drawers"), 6),
                    shelves=_count(tier.get("shelves"), 8),
                    hooks=_count(tier.get("hooks"), 12),
                    back=BACKS.get(str(tier.get("back")), "wall"),
                    share=_share(tier.get("height_share")),
                )  # fmt: skip
            )
        legs = len(tiers) > 1 and tiers[0].part in ("open", "niche") and tiers[1].part in ("base_cabinet", "drawers")
        if layout == "kitchen" and legs:
            tiers.pop(0)  # the space under a base on legs is its legs, not a niche
        if tiers:
            if tiers[0].part == "drawers" and not tiers[0].drawers:
                tiers[0].drawers = max(1, tiers[0].doors)  # a model that counted drawers as doors
            columns.append(Column(share=_share(column.get("width_share")), tiers=tiers))
    if not columns:
        raise ValueError("nothing to build")
    colors, names = _dict(reading.get("colors")), _dict(reading.get("color_names"))
    body = _rgb(colors.get("body"), (0.92, 0.91, 0.88))
    fronts = _rgb(colors.get("fronts"), body)
    handles = reading.get("handles")
    top = names.get("seat") or ("дерево" if bench else "цвет по фото")
    return Wall(
        title=(str(reading.get("what") or "").strip()[:60] or "Мебель по фото").capitalize(),
        layout=layout, width=width, height=height, depth=depth, columns=walls.fitted(columns, width), bench=bench,
        plinth=walls.KITCHEN_PLINTH_MM if layout == "kitchen" else 80.0,
        fronts="frame" if reading.get("fronts") == "frame" else "flat",
        handle=handles if handles in ("knob", "none") else "bar",
        material=f"ЛДСП 16 мм, {names.get('body') or 'цвет по фото'}", color=body,
        door_material=f"МДФ 16 мм, {names.get('fronts') or 'цвет по фото'}", door_color=fronts,
        seat_material=f"массив 30 мм, {top}", worktop_material=f"столешница 38 мм, {top}",
        seat_color=_rgb(colors.get("seat"), (0.72, 0.52, 0.32)),
        handle_color=_rgb(colors.get("handles"), (0.12, 0.12, 0.13)),
        not_built=[str(item) for item in reading.get("not_furniture") or [] if isinstance(item, str)][:6],
    )  # fmt: skip


def told(wall: Wall) -> list[str]:
    """The reading said back in plain words, one line per zone, before anything is built."""
    lines = [WHAT[wall.layout]]
    for index, column in enumerate(wall.columns, start=1):
        said = []
        for tier in column.tiers:
            word = WORDS[tier.part]
            extra = []
            if tier.doors:
                extra.append(f"дверей {tier.doors}")
            if tier.drawers:
                extra.append(f"ящиков {tier.drawers}")
            if tier.back == "slats":
                extra.append("рейки")
            if tier.hooks:
                extra.append(f"крючков {tier.hooks}")
            said.append(word + (f" ({', '.join(extra)})" if extra else ""))
        lines.append(f"{index}. Снизу вверх: " + " → ".join(said))
    style = ["фасады с рамкой" if wall.fronts == "frame" else "гладкие фасады", HANDLES[wall.handle]]
    if wall.bench:
        style.insert(0, "скамья с сиденьем")
    lines.append(", ".join(style).capitalize())
    if wall.not_built:
        lines.append("Не строю: " + ", ".join(wall.not_built))
    return lines
