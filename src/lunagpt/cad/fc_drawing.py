"""Runs inside FreeCAD, imported by run_freecad.py: turns a model and the engineer's wishes into the data
of its drawings. Only the standard library and FreeCAD. Laying the data out on paper is eskd.py's work.

Whoever will cut and assemble the piece must find every part and see where it goes. So the data has
three layers, and only the first is the engineer's to plan:

- sheets: the views the engineer asked for, each with the sizes a maker needs, e.g. the elevation of a
  kitchen wall with the widths of its modules. In the model script:

      sheet("Стена А")
      view("front", parts=["Тумба 1", "Тумба 2"])       # or parts=None for everything
      dim((0, 0, 0), (600, 0, 0))                        # between two points of the model, in mm
      dim((0, 0, 0), (0, 0, 720), side="left")
      label((300, 0, 400), "Ниша под духовку")          # a note on a leader

- positions: identical parts are one line of the specification with a quantity, and get one number. A
  view marks a position only where one of its parts can really be seen, so a shelf behind a door is not
  "shown" by a view of the closed cabinet. Nobody plans this: it follows from the model.
- details: a part that is not a plain rectangle or disc is drawn alone with its sizes and holes. Also
  automatic; detail(name) lets the engineer add the sizes only it knows the meaning of.

A script that asks for no sheets still gets the three standard views with overall sizes, so a model
never goes out without drawings.
"""

import math
import re
from typing import Any

import FreeCAD as App
import Part
import TechDraw

# Where the viewer stands (a vector from the piece towards the eye) and which way is up on the sheet.
LOOKS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "front": ((0, -1, 0), (0, 0, 1)),
    "back": ((0, 1, 0), (0, 0, 1)),
    "left": ((-1, 0, 0), (0, 0, 1)),
    "right": ((1, 0, 0), (0, 0, 1)),
    "top": ((0, 0, 1), (0, 1, 0)),
    "iso": ((-0.55, -1.0, 0.5), (0, 0, 1)),
}
LOOK_TITLES = {
    "front": "Вид спереди",
    "back": "Вид сзади",
    "left": "Вид слева",
    "right": "Вид справа",
    "top": "Вид сверху",
    "iso": "Общий вид",
}
SIDES = ("auto", "below", "above", "left", "right", "along")
CURVE_STEP_MM = 0.3
MAX_VIEWS = 40
MAX_DIMS_PER_VIEW = 40
MAX_LABELS_PER_VIEW = 12
MAX_ITEMS = 60
MAX_REQUIREMENTS = 12
MAX_POSES = 200  # a kitchen run: every door, its handle and its frame strips move on their own
SAME_MM = 0.5  # parts whose sizes agree this closely are the same part of the specification
PLATE_VOLUME = 0.01  # a plate's volume is its largest face times its thickness, this closely
OUTLINE_AREA = 0.002  # and a plain rectangle or disc fills its own outline this closely
FACING = 0.2  # a face looks at the viewer when its normal leans towards the eye at least this much
FACES_TRIED = 4  # faces of one part tried when looking for a spot the viewer can see
# Where on a face to look, as fractions of its two parameters: the middle first, then around it.
SPOTS = (
    (0.5, 0.5), (0.2, 0.5), (0.8, 0.5), (0.5, 0.2), (0.5, 0.8), (0.2, 0.2), (0.8, 0.8), (0.0, 0.5), (0.35, 0.5),
    (0.65, 0.5), (0.1, 0.5), (0.9, 0.5), (0.43, 0.5), (0.57, 0.5), (0.27, 0.5), (0.73, 0.5), (0.47, 0.35),
    (0.53, 0.65), (0.39, 0.5), (0.61, 0.5),
)  # fmt: skip
RAYS_PER_PART = 20  # a panel behind slats is seen only through the gaps: it takes some looking
MAX_STOPS = 10  # corners and holes dimensioned along one side of a plate before the chain is unreadable


def _new_view(look: str, parts: list[str] | None, title: str, hidden: bool) -> dict[str, Any]:
    return {"look": look, "parts": parts, "title": title, "hidden": hidden, "dims": [], "labels": []}


class Drafting:
    """What the model script asked to be drawn; filled by sheet(), view(), dim() and the rest."""

    def __init__(self) -> None:
        self.sheets: list[dict[str, Any]] = []
        self.details: dict[str, dict[str, Any]] = {}  # part name -> the sizes and notes asked for it
        self.items: list[dict[str, Any]] = []
        self.requirements: list[str] = []
        self.poses: list[dict[str, Any]] = []
        self._target: dict[str, Any] | None = None

    def sheet(self, title: str) -> None:
        self.sheets.append({"title": str(title)[:80], "views": []})
        self._target = None

    def view(
        self,
        look: str = "front",
        parts: list[str] | None = None,
        title: str = "",
        hidden: bool = False,
        hide: list[str] | None = None,
    ) -> None:
        if look not in LOOKS:
            raise ValueError(f"view: look {look!r} is unknown; choose from {sorted(LOOKS)}")
        if not self.sheets:
            self.sheet(title or LOOK_TITLES[look])
        if sum(len(s["views"]) for s in self.sheets) >= MAX_VIEWS:
            raise ValueError(f"too many views: at most {MAX_VIEWS}")
        names = None if parts is None else [str(p) for p in parts]
        self._target = _new_view(look, names, str(title)[:60], bool(hidden))
        self._target["hide"] = [str(word) for word in hide or []]
        self.sheets[-1]["views"].append(self._target)

    def detail(self, name: str) -> None:
        """What follows (dim, label) goes onto the drawing of this one part."""
        self._target = self.details.setdefault(str(name), _new_view("flat", [str(name)], "", True))

    def dim(
        self, a: tuple[float, float, float], b: tuple[float, float, float], side: str = "auto", row: int = 0
    ) -> None:
        if self._target is None:
            raise ValueError("dim: call view(...) or detail(...) first; a size belongs to a view")
        if side not in SIDES:
            raise ValueError(f"dim: side {side!r} is unknown; choose from {list(SIDES)}")
        dims = self._target["dims"]
        if len(dims) >= MAX_DIMS_PER_VIEW:
            raise ValueError(f"too many sizes on one view: at most {MAX_DIMS_PER_VIEW}")
        dims.append({"a": [float(v) for v in a], "b": [float(v) for v in b], "side": side, "row": max(0, int(row))})

    def label(self, point: tuple[float, float, float], text: str) -> None:
        if self._target is None:
            raise ValueError("label: call view(...) or detail(...) first; a note belongs to a view")
        labels = self._target["labels"]
        if len(labels) >= MAX_LABELS_PER_VIEW:
            raise ValueError(f"too many notes on one view: at most {MAX_LABELS_PER_VIEW}")
        labels.append({"at": [float(v) for v in point], "text": str(text)[:60]})

    def item(self, name: str, quantity: float = 1, note: str = "") -> None:
        """Something bought, not made: hinges, screws, legs. It goes into the specification. The same thing
        said again (by every cabinet of a kitchen) adds to the count already there."""
        same = next((i for i in self.items if i["name"] == str(name)[:80] and i["note"] == str(note)[:40]), None)
        if same is not None:
            same["quantity"] += quantity
            return
        if len(self.items) >= MAX_ITEMS:
            raise ValueError(f"too many bought items: at most {MAX_ITEMS}")
        self.items.append({"name": str(name)[:80], "quantity": quantity, "note": str(note)[:40]})

    def pose(
        self,
        name: str,
        point: tuple[float, float, float] = (0.0, 0.0, 0.0),
        axis: tuple[float, float, float] = (0.0, 0.0, 1.0),
        degrees: float = 0.0,
        shift: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        """How a part moves when the piece is shown in use: a door swung open about its hinge line, a
        drawer pulled out by `shift`. Only the picture for people uses it; the model, its sizes and its
        drawings stay as built."""
        if len(self.poses) >= MAX_POSES:
            raise ValueError(f"too many poses: at most {MAX_POSES}")
        self.poses.append(
            {
                "name": str(name),
                "point": [float(v) for v in point],
                "axis": [float(v) for v in axis],
                "degrees": float(degrees),
                "shift": [float(v) for v in shift],
            }
        )

    def require(self, text: str) -> None:
        """One line of the technical requirements printed on the first sheet; a line said twice is kept once."""
        if str(text)[:200] in self.requirements:
            return
        if len(self.requirements) >= MAX_REQUIREMENTS:
            raise ValueError(f"too many requirements: at most {MAX_REQUIREMENTS}")
        self.requirements.append(str(text)[:200])


def body(shape: Any) -> Any:
    """The solid to ask about mass and principal axes. A part cut from another comes back from the kernel
    as a compound holding one solid, and a compound answers neither question."""
    solids = shape.Solids
    if not solids:
        return shape
    return max(solids, key=lambda solid: solid.Volume)


def tight_box(shape: Any) -> Any:
    """The box a shape really fills. The plain BoundBox of a curved surface or edge is the box of its
    control points: a lofted leg 50 mm across came out 62 × 67 mm, and a round leg seen from above
    57 × 63 mm for its 52, and those sizes went onto the sheet and to the checker."""
    try:
        return shape.optimalBoundingBox(False, False)
    except Exception:  # noqa: BLE001 - a shape the kernel cannot bound exactly keeps the plain box
        return shape.BoundBox


def curve_of(edge: Any) -> str:
    """What kind of line an edge is. The seam of a sphere and other degenerate edges have no curve at
    all, and asking for it raises."""
    try:
        return str(edge.Curve.__class__.__name__)
    except Exception:
        return ""


def own_axes(shape: Any) -> list[Any]:
    """A part's own three directions: across its largest flat face, along its longest straight edge, and
    the third square to both. A board cut at an angle or pierced off-centre keeps the directions it was
    sawn in; the axes of inertia, used when a part has no flat face, drift with every hole."""
    flat = [face for face in shape.Faces if face.Surface.__class__.__name__ == "Plane"]
    straight = [edge for edge in shape.Edges if curve_of(edge) == "Line" and edge.Length > 1e-6]
    if flat and straight:
        across = max(flat, key=lambda face: face.Area).normalAt(0, 0)
        for edge in sorted(straight, key=lambda e: e.Length, reverse=True):
            along = edge.Vertexes[1].Point - edge.Vertexes[0].Point
            along = along - across * along.dot(across)
            if along.Length > 1e-6:
                along.normalize()
                return [along, across.cross(along), across]
    props = body(shape).PrincipalProperties
    return [props[k] for k in ("FirstAxisOfInertia", "SecondAxisOfInertia", "ThirdAxisOfInertia")]


def extents(shape: Any, axes: list[Any]) -> list[float]:
    points = shape.tessellate(max(0.5, shape.BoundBox.DiagonalLength / 300))[0]
    return [max(p.dot(a) for p in points) - min(p.dot(a) for p in points) for a in axes]


def _frame(look: str) -> tuple[Any, Any, Any]:
    """The sheet's own axes for a look: right, up, and towards the eye."""
    towards, up_hint = LOOKS[look]
    eye = App.Vector(*towards).normalize()
    hint = App.Vector(*up_hint)
    up = (hint - eye * hint.dot(eye)).normalize()
    return up.cross(eye), up, eye


def _lines(edges: list[Any], x0: float, y0: float) -> list[list[list[float]]]:
    found = []
    for edge in edges:
        if curve_of(edge) == "Line":
            points = [v.Point for v in edge.Vertexes]
        else:
            points = edge.discretize(Deflection=CURVE_STEP_MM)
        if len(points) >= 2:
            found.append([[round(p.x - x0, 2), round(p.y - y0, 2)] for p in points])
    return found


def _project(shapes: list[Any], right: Any, up: Any, eye: Any) -> dict[str, Any] | None:
    """Line work of some shapes seen along `eye`, hidden lines found by the kernel. Sheet X is the
    viewer's right and Y is up, in millimetres from the bottom left corner of what is seen."""
    turn = App.Matrix(
        right.x, right.y, right.z, 0,
        up.x, up.y, up.z, 0,
        eye.x, eye.y, eye.z, 0,
        0, 0, 0, 1,
    )  # fmt: skip
    groups = TechDraw.projectEx(Part.makeCompound(shapes).transformGeometry(turn), App.Vector(0, 0, 1))
    visible = [edge for index in (0, 1, 3) for edge in groups[index].Edges]
    hidden = [edge for index in (5, 6, 8) for edge in groups[index].Edges]
    if not visible:
        return None
    box = tight_box(Part.makeCompound(visible))
    return {
        "size": [round(box.XLength, 2), round(box.YLength, 2)],
        "origin": [box.XMin, box.YMin],
        "visible": _lines(visible, box.XMin, box.YMin),
        "hidden": _lines(hidden, box.XMin, box.YMin),
    }


def _stem(name: str) -> str:
    """«Боковина левая, секция 3» and «Полка 2» without what only tells copies apart."""
    stem = re.sub(r"[,;]?\s*(секция|ряд|модуль|№)\s*[\w-]+", "", name, flags=re.IGNORECASE)
    stem = re.sub(r"\s+\d+$", "", stem.strip())
    return stem.strip() or name


SIDE_WORDS = frozenset(
    [
        "левая",
        "правая",
        "левый",
        "правый",
        "левое",
        "правое",
        "передняя",
        "задняя",
        "передний",
        "задний",
        "верхняя",
        "нижняя",
        "верхний",
        "нижний",
    ]
)


def common_name(names: list[str]) -> str:
    """What to call parts that are the same but were named apart, as «Тумба 1 боковина» and «Тумба 2
    боковина» are: the words all the names share. Parts that share none are listed by their own words."""
    if len(set(names)) == 1:  # one name: kept whole but for copy numbers, «Шкаф 1 полка 2» → «Шкаф полка»
        words = names[0].split()
        kept = [w for i, w in enumerate(words) if not w.isdigit() or words[i + 1 : i + 2] in (["мм"], ["см"], ["м"])]
        whole = " ".join(kept) or names[0]
        return whole[:1].upper() + whole[1:]
    split = [re.findall(r"[^\s,;]+", name) for name in names]
    shared = [word for word in split[0] if not re.search(r"\d", word) and all(word in other for other in split[1:])]
    if shared and len(names) > 1:
        # What tells the parts apart after the shared words is kept when every part has it, unless it only
        # says which side: «Ряд 1 низ 1 дно» and «Ряд 2 низ 1 крышка» are «Ряд низ дно / крышка», never «Ряд
        # низ», while «Боковина левая» and «правая» are «Боковина», and a door's handle and a drawer's
        # («Тумба 1 ручка», «Ящики 1 ручка ящика 1») are «Ручка».
        apart: list[str] = []
        for words in split:
            last = max(i for i, w in enumerate(words) if w == shared[-1])
            kept = [w for w in words[last + 1 :] if w.lower() not in SIDE_WORDS and not re.search(r"\d", w)]
            if not kept:
                apart = []
                break
            if " ".join(kept) not in apart:
                apart.append(" ".join(kept))
        apart = apart if len(apart) > 1 else []
        text = " ".join(shared) + (" " + " / ".join(apart[:3]) if apart else "")
    else:
        own: list[str] = []
        for words in split:
            plain = " ".join(w for w in words if not re.search(r"\d", w) and not w.endswith(".")) or " ".join(words)
            if plain not in own:
                own.append(plain)
        text = " / ".join(own[:3])
    return text[:1].upper() + text[1:]


def positions(made: list[dict[str, Any]], sizes: list[list[float]]) -> tuple[list[dict[str, Any]], list[int]]:
    """Identical parts as one line with a quantity, whatever they were called: whoever cuts them needs
    to know there are eight of this board, not which cabinet each goes to. The same means the same own
    size, material, volume and number of faces. Returns the lines, numbered from 1 in the order the
    parts first appear, and for every part the number of its line."""
    lines: list[dict[str, Any]] = []
    of_part: list[int] = []
    for part, size in zip(made, sizes, strict=True):
        true = sorted(size, reverse=True)
        shape = part["obj"].Shape
        volume, faces = shape.Volume, len(shape.Faces)
        found = None
        for line in lines:
            if (
                all(abs(a - b) <= SAME_MM for a, b in zip(line["size_mm"], true, strict=True))
                and line["material"] == part["material"]
                and line["bought"] == part.get("bought", False)
                and line["faces"] == faces
                and abs(line["volume"] - volume) <= 0.001 * max(volume, 1.0)
            ):
                found = line
                break
        if found is None:
            found = {
                "position": len(lines) + 1,
                "material": part["material"],
                "color": [round(float(c), 3) for c in part.get("color", (0.8, 0.8, 0.8))],
                "bought": bool(part.get("bought", False)),
                "size_mm": [round(v, 1) for v in true],
                "quantity": 0,
                "first": len(of_part),
                "names": [],
                "listed": [],
                "faces": faces,
                "volume": volume,
            }
            lines.append(found)
        found["quantity"] += 1
        found["names"].append(part["name"])
        # A bought part of a block is listed without its module: «Ручка», not «Тумба ручка».
        found["listed"].append(part.get("listed") or part["name"])
        of_part.append(found["position"])
    for line in lines:
        line["name"] = common_name(sorted(set(line["listed"]), key=line["listed"].index))
    return lines, of_part


def round_holes(shape: Any, across: Any) -> list[dict[str, Any]]:
    """Round holes that go through a plate square to its face: where their centres are and how wide."""
    found: dict[tuple[float, float, float, float], dict[str, Any]] = {}
    solid = body(shape)
    for face in shape.Faces:
        if face.Surface.__class__.__name__ != "Cylinder":
            continue
        u0, u1, v0, v1 = face.ParameterRange
        axis, radius = face.Surface.Axis, face.Surface.Radius
        if abs(axis.dot(across)) < 0.999:
            continue
        middle = face.Surface.Center + axis * ((v0 + v1) / 2)
        if solid.isInside(middle, 1e-3, False):
            continue  # a rod or a rounded corner, not a hole
        key = (round(radius, 2), round(middle.x, 1), round(middle.y, 1), round(middle.z, 1))
        entry = found.setdefault(key, {"at": middle, "diameter_mm": round(radius * 2, 2), "turn": 0.0})
        entry["turn"] += abs(u1 - u0)
    return [hole for hole in found.values() if hole["turn"] > 2 * math.pi - 0.01]


def kind_of(shape: Any) -> dict[str, Any]:
    """What a maker needs to be told about a part. A plate is cut from sheet or bar: one flat view and
    its thickness say everything. A plain rectangle or disc needs no drawing at all, only its sizes in
    the specification (ГОСТ 2.109-73, п. 2.1 а). Anything else is drawn."""
    axes = own_axes(shape)
    sizes = extents(shape, axes)
    flat = [face for face in shape.Faces if face.Surface.__class__.__name__ == "Plane"]
    volume = shape.Volume or 1.0
    area = max((face.Area for face in flat), default=0.0)
    plate = bool(flat) and abs(volume - area * sizes[2]) <= PLATE_VOLUME * volume
    outline = "other"
    if plate and len(shape.Faces) == 6 and abs(area - sizes[0] * sizes[1]) <= OUTLINE_AREA * area:
        outline = "rectangle"
    elif plate and len(shape.Faces) == 3 and abs(area - math.pi * sizes[0] * sizes[1] / 4) <= OUTLINE_AREA * area:
        outline = "disc"
    return {"axes": axes, "sizes": sizes, "plate": plate, "outline": outline}


def _seen_at(index: int, chosen: list[int], shapes: list[Any], boxes: list[Any], eye: Any, reach: float) -> Any:
    """A spot on this part that the viewer really sees: on a face turned towards the eye, with no other
    part of the view between it and the eye. None when the part is hidden in this view. Several spots
    of a face are tried, since the middle of a drawer front is just where its handle sits and the
    middle of a round leg's side may look away."""
    tried = 0

    def facing(face: Any) -> bool:
        """Some of the face looks at the viewer: on a rod's round face only a strip of it does."""
        try:
            u0, u1, v0, v1 = face.ParameterRange
            return any(face.normalAt(u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv).dot(eye) >= FACING for fu, fv in SPOTS)
        except Exception:
            return False

    # Only faces turned towards the viewer are worth a ray: the thin front edge of a drawer's bottom
    # is the only face of it a front view shows, and it is the smallest.
    turned = [face for face in shapes[index].Faces if facing(face)]
    for face in sorted(turned, key=lambda f: f.Area, reverse=True)[:FACES_TRIED]:
        u0, u1, v0, v1 = face.ParameterRange
        for fu, fv in SPOTS:
            try:
                u, v = u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv
                point, normal = face.valueAt(u, v), face.normalAt(u, v)
                if normal.dot(eye) < FACING or not face.isInside(point, 0.01, True):
                    continue
                ray = Part.makeLine(point + eye * 0.5, point + eye * reach)
            except Exception:  # noqa: S112 - a spot that cannot be asked is simply not a candidate
                continue
            tried += 1
            around = ray.BoundBox
            around.enlarge(0.5)
            if not any(
                other != index and boxes[other].intersect(around) and shapes[other].distToShape(ray)[0] < 0.01
                for other in chosen
            ):
                return point
            if tried >= RAYS_PER_PART:
                return None
    return None


def _fills(shapes: list[Any], colors: list[Any], frame: tuple[Any, Any, Any], x0: float, y0: float) -> list[Any]:
    """The faces that look at the viewer, as flat outlines in their part's colour, the far ones first:
    painted in this order under the line work they make a view a person reads at a glance, where bare
    lines make them guess which board is which."""
    right, up, eye = frame
    found = []
    for shape, color in zip(shapes, colors, strict=True):
        for face in shape.Faces:
            try:
                u0, u1, v0, v1 = face.ParameterRange
                if face.normalAt((u0 + u1) / 2, (v0 + v1) / 2).dot(eye) < 0.05:
                    continue
                rim = face.OuterWire
                inner = [wire for wire in face.Wires if not wire.isSame(rim)]
                loops = [wire.discretize(Deflection=CURVE_STEP_MM) for wire in (rim, *inner)]
            except Exception:  # noqa: S112 - a face that cannot be outlined is left unpainted
                continue
            outer, holes = loops[0], [loop for loop in loops[1:] if len(loop) > 2]
            if len(outer) < 3:
                continue
            flat = [[[round(p.dot(right) - x0, 1), round(p.dot(up) - y0, 1)] for p in loop] for loop in (outer, *holes)]
            depth = max(p.dot(eye) for p in outer)
            found.append((depth, {"color": [round(c, 3) for c in color], "outer": flat[0], "holes": flat[1:]}))
    return [fill for _, fill in sorted(found, key=lambda pair: pair[0])]


def _drawn(
    shapes: list[Any],
    frame: tuple[Any, Any, Any],
    asked: dict[str, Any],
    overall: bool = True,
    colors: list[Any] | None = None,
) -> tuple[dict[str, Any], Any] | None:
    """Some shapes seen in a frame, with the sizes and notes asked for them brought onto the sheet.
    Also returns how a point of the model lands on this view."""
    right, up, eye = frame
    drawn = _project(shapes, right, up, eye)
    if drawn is None:
        return None
    x0, y0 = drawn.pop("origin")
    drawn["fills"] = _fills(shapes, colors, frame, x0, y0) if colors is not None else []

    def flat(point: Any) -> list[float]:
        vector = App.Vector(*point)
        return [round(vector.dot(right) - x0, 2), round(vector.dot(up) - y0, 2)]

    dims = []
    for dim in asked["dims"]:
        a, b = flat(dim["a"]), flat(dim["b"])
        side = dim["side"]
        if side == "auto":
            side = "below" if abs(a[0] - b[0]) >= abs(a[1] - b[1]) else "left"
        if side == "along":
            value = math.hypot(a[0] - b[0], a[1] - b[1])
        else:
            value = abs(a[0] - b[0]) if side in ("below", "above") else abs(a[1] - b[1])
        if value > 0.05:
            dims.append({"a": a, "b": b, "side": side, "row": dim["row"], "value": round(value, 1)})
    if not dims and overall and asked["look"] != "iso":  # nothing asked: at least the overall sizes
        width, height = drawn["size"]
        dims = [
            {"a": [0, 0], "b": [width, 0], "side": "below", "row": 0, "value": round(width, 1)},
            {"a": [0, 0], "b": [0, height], "side": "left", "row": 0, "value": round(height, 1)},
        ]
    if not asked.get("hidden"):
        drawn["hidden"] = []
    drawn.update(
        look=asked["look"],
        title=asked["title"],
        dims=dims,
        labels=[{"at": flat(label["at"]), "text": label["text"]} for label in asked["labels"]],
        marks=[],
    )
    return drawn, flat


def _flat_face(shape: Any, across: Any) -> Any:
    """The largest flat face of a plate that lies square to its thickness."""
    flat = [
        face
        for face in shape.Faces
        if face.Surface.__class__.__name__ == "Plane" and abs(face.normalAt(0, 0).dot(across)) > 0.999
    ]
    return max(flat, key=lambda face: face.Area) if flat else None


def _stops(shape: Any, across: Any, flat: Any, width: float, height: float) -> tuple[list[float], list[float]]:
    """Where a plate's outline turns and where its openings are, measured from its left and bottom
    edges: the corners of the outline and of every cut-out, and the centres of round holes. With the
    overall sizes these are what whoever cuts the plate marks out. The far edge is left to the overall
    size, so no chain closes; an outline with more stops than a sheet can carry gets none."""
    face = _flat_face(shape, across)
    if face is None:
        return [], []
    points = []
    for wire in face.Wires:
        for edge in wire.Edges:
            if curve_of(edge) == "Circle" and len(edge.Vertexes) == 1:
                points.append(flat(edge.Curve.Center))
            else:
                points += [flat(vertex.Point) for vertex in edge.Vertexes]
    xs = sorted({round(x, 1) for x, _ in points if 0.5 < x < width - 0.5})
    ys = sorted({round(y, 1) for _, y in points if 0.5 < y < height - 0.5})
    return (xs if len(xs) <= MAX_STOPS else []), (ys if len(ys) <= MAX_STOPS else [])


def _solid_spot(shape: Any, across: Any, right: Any, up: Any) -> Any:
    """A point of a plate's face that is material, not an opening: where the note of its thickness points."""
    face = _flat_face(shape, across)
    if face is None:
        return None
    box = extents(shape, [right, up])
    points = shape.tessellate(max(0.5, shape.BoundBox.DiagonalLength / 300))[0]
    low = (min(p.dot(right) for p in points), min(p.dot(up) for p in points))
    level = face.CenterOfMass.dot(across)
    for fx, fy in ((0.3, 0.6), (0.7, 0.4), (0.5, 0.5), (0.15, 0.5), (0.85, 0.5), (0.5, 0.15), (0.5, 0.85)):
        point = right * (low[0] + box[0] * fx) + up * (low[1] + box[1] * fy) + across * level
        if face.isInside(point, 0.01, True):
            return (point.x, point.y, point.z)
    return None


def _turned(axis: Any) -> Any:
    """An axis pointing the way of the model's own +X, +Y or +Z, whichever it runs along most."""
    strongest = max((axis.x, axis.y, axis.z), key=abs)
    return axis if strongest >= 0 else axis * -1


def _detail(shape: Any, kind: dict[str, Any], asked: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The drawing of one part. A plate is seen flat, its long side along the sheet, with its overall
    sizes and its holes placed from the left and bottom edges. Any other part is shown as it stands in
    the model, from the front, from above and from the left."""
    asked = asked or _new_view("flat", None, "", True)
    if not kind["plate"]:
        views = []
        for look in ("front", "top", "left"):
            wanted = asked if look == "front" else _new_view(look, None, "", True)
            found = _drawn([shape], _frame(look), {**wanted, "look": look, "hidden": True})
            if found is not None:
                views.append(found[0])
        return views
    axes, sizes = kind["axes"], kind["sizes"]
    right, up = (axes[0], axes[1]) if sizes[0] >= sizes[1] else (axes[1], axes[0])
    # Turned the way the part lies in the model, so "left" and "bottom" mean what they do there.
    right, up = _turned(App.Vector(right)), _turned(App.Vector(up))
    found = _drawn([shape], (right, up, right.cross(up)), {**asked, "look": "flat"}, overall=False)
    if found is None:
        return []
    view, flat = found
    width, height = view["size"]
    xs, ys = _stops(shape, axes[2], flat, width, height)
    auto = []
    for stops, side in ((xs, "below"), (ys, "left")):
        chain = [0.0, *stops]
        for start, end in zip(chain, chain[1:], strict=False):
            a, b = ([start, 0], [end, 0]) if side == "below" else ([0, start], [0, end])
            auto.append({"a": a, "b": b, "side": side, "row": 0, "value": round(end - start, 1)})
    auto.append({"a": [0, 0], "b": [width, 0], "side": "below", "row": 1 if xs else 0, "value": round(width, 1)})
    auto.append({"a": [0, 0], "b": [0, height], "side": "left", "row": 1 if ys else 0, "value": round(height, 1)})
    for dim in view["dims"]:  # the engineer's own sizes go outside the automatic ones
        if dim["side"] in ("below", "left"):
            dim["row"] += 2 if (xs if dim["side"] == "below" else ys) else 1
    view["dims"] = [*auto, *view["dims"]]
    by_width: dict[float, list[list[float]]] = {}
    for hole in round_holes(shape, axes[2]):
        by_width.setdefault(hole["diameter_mm"], []).append(flat(hole["at"]))
    for diameter, places in sorted(by_width.items()):
        text = f"Ø{diameter:g}".replace(".", ",")
        view["labels"].append({"at": places[0], "text": text if len(places) == 1 else f"{len(places)} отв. {text}"})
    solid = _solid_spot(shape, axes[2], right, up)
    if solid is not None:  # ГОСТ 2.307-2011, п. 5.57, рисунок 78: the thickness of a part drawn in one view
        thickness = f"{round(sizes[2], 1):g}".replace(".", ",")
        view["labels"].append({"at": flat(solid), "text": f"s{thickness}"})
    view["thickness_mm"] = round(sizes[2], 1)
    return [view]


def build(drafting: Drafting, made: list[dict[str, Any]], true_sizes: list[list[float]]) -> dict[str, Any]:
    """Everything the sheets need: the views with their sizes and position marks, the specification
    lines, and a drawing of each part that needs one."""
    lines, of_part = positions(made, true_sizes)
    shapes = [part["obj"].Shape for part in made]
    boxes = [shape.BoundBox for shape in shapes]
    reach = Part.makeCompound(shapes).BoundBox.DiagonalLength + 10
    by_name: dict[str, list[int]] = {}
    for index, part in enumerate(made):
        by_name.setdefault(part["name"], []).append(index)
        by_name.setdefault(_stem(part["name"]), []).append(index)
    asked_sheets = drafting.sheets or [
        {"title": "Общий вид", "views": [_new_view(look, None, "", False) for look in ("front", "top", "left")]}
    ]
    sheets = []
    drawn_by_engineer: set[int] = set()
    for sheet in asked_sheets:
        views, shown_here, whole = [], set(), False
        for view in sheet["views"]:
            chosen = list(range(len(made)))
            if view["parts"] is not None:
                unknown = [name for name in view["parts"] if name not in by_name]
                if unknown:
                    raise ValueError(f"view: no such parts: {unknown[:5]}")
                chosen = sorted({i for name in view["parts"] for i in by_name[name]})
            hide = view.get("hide") or []
            chosen = [i for i in chosen if not any(word in made[i]["name"] for word in hide)]
            if not chosen:
                raise ValueError(f"view {view['title'] or view['look']!r}: nothing is left to show")
            whole = whole or len(chosen) == len(made)
            frame = _frame(view["look"])
            found = _drawn([shapes[i] for i in chosen], frame, view, colors=[made[i]["color"] for i in chosen])
            if found is None:
                continue
            drawn, flat = found
            drawn["title"] = view["title"] or LOOK_TITLES[view["look"]]
            drawn["whole"] = len(chosen) == len(made)
            marks: dict[int, list[float]] = {}
            for i in chosen:  # one mark per specification line, on the first of its parts that is seen
                if of_part[i] in marks:
                    continue
                point = _seen_at(i, chosen, shapes, boxes, frame[2], reach)
                if point is not None:
                    marks[of_part[i]] = flat(point)
            drawn["marks"] = [{"position": position, "at": at} for position, at in sorted(marks.items())]
            shown_here |= {of_part[i] for i in chosen}
            views.append(drawn)
        if not views:
            continue
        entry: dict[str, Any] = {"title": sheet["title"], "views": views}
        if not whole and len(shown_here) == 1:  # a sheet about one part is that part's own drawing
            entry["detail_of"] = next(iter(shown_here))
            drawn_by_engineer.add(entry["detail_of"])
            for drawn in views:
                drawn["marks"] = []
        sheets.append(entry)
    details = []
    for line in lines:
        kind = kind_of(shapes[line["first"]])
        line["plate"] = kind["plate"]
        line["drawn"] = kind["outline"] == "other" and not line["bought"]
        line["outline"] = kind["outline"]
        named = (line["name"], *line["names"], *(_stem(name) for name in line["names"]))
        asked = next((drafting.details[name] for name in named if name in drafting.details), None)
        if asked is not None and not line["bought"]:
            line["drawn"] = True  # sizes or notes were asked for it: they need a drawing to stand on
        if not line["drawn"] or line["position"] in drawn_by_engineer:
            continue
        views = _detail(shapes[line["first"]], kind, asked)
        if views:
            details.append({"position": line["position"], "views": views})
        else:
            line["drawn"] = False
    unknown = [name for name in drafting.details if name not in by_name]
    if unknown:
        raise ValueError(f"detail: no such parts: {unknown[:5]}")
    for line in lines:
        for key in ("first", "names", "listed", "faces", "volume"):
            line.pop(key)
    return {
        "sheets": sheets,
        "specification": lines,
        "items": drafting.items,
        "requirements": drafting.requirements,
        "details": details,
    }
