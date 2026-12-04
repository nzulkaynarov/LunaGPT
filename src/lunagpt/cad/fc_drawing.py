"""Runs inside FreeCAD, imported by run_freecad.py: turns a model and the engineer's wishes into the data
of its drawings. Only the standard library and FreeCAD.

Whoever will cut and assemble the piece must find every part and see where it goes. So the data has
three layers, and only the first is the engineer's to plan:

- sheets: the views the engineer asked for, each with the dimension chains a maker needs, e.g. the
  elevation of a kitchen wall with the widths of its modules. In the model script:

      sheet("Развёртка стены А")
      view("front", parts=["Тумба 1", "Тумба 2"])       # or parts=None for everything
      dim((0, 0, 0), (600, 0, 0))                        # between two points of the model, in mm
      dim((0, 0, 0), (0, 0, 720), side="left")

- positions: identical parts are one line of the specification with a quantity, and get one number;
  every view marks the parts it shows with their numbers. Nobody plans this: it follows from the model.
- details: each unique part drawn alone, flat, with its sizes and its holes. Also automatic.

A script that asks for no sheets still gets the three standard views with overall sizes, so a model
never goes out without drawings.
"""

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
SIDES = ("below", "above", "left", "right")
CURVE_STEP_MM = 0.3
MAX_VIEWS = 24
MAX_DIMS_PER_VIEW = 40
SAME_MM = 0.5  # parts whose sizes agree this closely are the same part of the specification


class Drafting:
    """What the model script asked to be drawn; filled by sheet(), view() and dim()."""

    def __init__(self) -> None:
        self.sheets: list[dict[str, Any]] = []

    def sheet(self, title: str) -> None:
        self.sheets.append({"title": str(title)[:80], "views": []})

    def view(self, look: str = "front", parts: list[str] | None = None, title: str = "") -> None:
        if look not in LOOKS:
            raise ValueError(f"view: look {look!r} is unknown; choose from {sorted(LOOKS)}")
        if not self.sheets:
            self.sheet(title or LOOK_TITLES[look])
        if sum(len(s["views"]) for s in self.sheets) >= MAX_VIEWS:
            raise ValueError(f"too many views: at most {MAX_VIEWS}")
        names = None if parts is None else [str(p) for p in parts]
        self.sheets[-1]["views"].append({"look": look, "parts": names, "title": str(title)[:60], "dims": []})

    def dim(
        self, a: tuple[float, float, float], b: tuple[float, float, float], side: str = "below", row: int = 0
    ) -> None:
        if not self.sheets or not self.sheets[-1]["views"]:
            raise ValueError("dim: call view(...) first; a size belongs to a view")
        if side not in SIDES:
            raise ValueError(f"dim: side {side!r} is unknown; choose from {list(SIDES)}")
        dims = self.sheets[-1]["views"][-1]["dims"]
        if len(dims) >= MAX_DIMS_PER_VIEW:
            raise ValueError(f"too many sizes on one view: at most {MAX_DIMS_PER_VIEW}")
        dims.append({"a": [float(v) for v in a], "b": [float(v) for v in b], "side": side, "row": max(0, int(row))})


def body(shape: Any) -> Any:
    """The solid to ask about mass and principal axes. A part cut from another comes back from the kernel
    as a compound holding one solid, and a compound answers neither question."""
    solids = shape.Solids
    if not solids:
        return shape
    return max(solids, key=lambda solid: solid.Volume)


def own_axes(shape: Any) -> list[Any]:
    """A part's own three directions: across its largest flat face, along its longest straight edge, and
    the third square to both. A board cut at an angle or pierced off-centre keeps the directions it was
    sawn in; the axes of inertia, used when a part has no flat face, drift with every hole."""
    flat = [face for face in shape.Faces if face.Surface.__class__.__name__ == "Plane"]
    straight = [edge for edge in shape.Edges if edge.Curve.__class__.__name__ == "Line" and edge.Length > 1e-6]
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
        if edge.Curve.__class__.__name__ == "Line":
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
    box = Part.makeCompound(visible).BoundBox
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


def positions(made: list[dict[str, Any]], sizes: list[list[float]]) -> tuple[list[dict[str, Any]], list[int]]:
    """Identical parts as one line with a quantity. Returns the lines, numbered from 1 in the order the
    parts first appear, and for every part the number of its line."""
    lines: list[dict[str, Any]] = []
    of_part: list[int] = []
    for part, size in zip(made, sizes, strict=True):
        true = sorted(size, reverse=True)
        found = None
        for line in lines:
            same_size = all(abs(a - b) <= SAME_MM for a, b in zip(line["size_mm"], true, strict=True))
            if same_size and line["material"] == part["material"] and line["stem"] == _stem(part["name"]):
                found = line
                break
        if found is None:
            found = {
                "position": len(lines) + 1,
                "name": _stem(part["name"]),
                "stem": _stem(part["name"]),
                "material": part["material"],
                "size_mm": [round(v, 1) for v in true],
                "quantity": 0,
                "first": len(of_part),
            }
            lines.append(found)
        found["quantity"] += 1
        of_part.append(found["position"])
    return lines, of_part


def _detail(shape: Any) -> dict[str, Any] | None:
    """One part drawn alone, flat: seen along its thinnest side, its long side along the sheet."""
    try:
        axes = own_axes(shape)
        sizes = extents(shape, axes)
    except Exception:
        return None
    order = sorted(range(3), key=lambda i: sizes[i], reverse=True)
    right, up = App.Vector(axes[order[0]]), App.Vector(axes[order[1]])
    eye = right.cross(up)
    drawn = _project([shape], right, up, eye)
    if drawn is None:
        return None
    drawn.pop("origin")
    drawn["thickness_mm"] = round(sizes[order[2]], 1)
    return drawn


def build(drafting: Drafting, made: list[dict[str, Any]], true_sizes: list[list[float]]) -> dict[str, Any]:
    """Everything the sheets need: the views with their sizes and position marks, the specification
    lines, and a flat drawing of each unique part."""
    lines, of_part = positions(made, true_sizes)
    by_name: dict[str, list[int]] = {}
    for index, part in enumerate(made):
        by_name.setdefault(part["name"], []).append(index)
    asked = drafting.sheets or [
        {"title": LOOK_TITLES[look], "views": [{"look": look, "parts": None, "title": "", "dims": []}]}
        for look in ("front", "left", "top")
    ]
    sheets = []
    for sheet in asked:
        views = []
        for view in sheet["views"]:
            chosen = list(range(len(made)))
            if view["parts"] is not None:
                chosen = [i for name in view["parts"] for i in by_name.get(name, [])]
                unknown = [name for name in view["parts"] if name not in by_name]
                if unknown:
                    raise ValueError(f"view: no such parts: {unknown[:5]}")
            right, up, eye = _frame(view["look"])
            drawn = _project([made[i]["obj"].Shape for i in chosen], right, up, eye)
            if drawn is None:
                continue
            x0, y0 = drawn.pop("origin")

            def flat(point: Any, right: Any = right, up: Any = up, x0: float = x0, y0: float = y0) -> list[float]:
                vector = App.Vector(*point)
                return [round(vector.dot(right) - x0, 2), round(vector.dot(up) - y0, 2)]

            dims = []
            for dim in view["dims"]:
                a, b = flat(dim["a"]), flat(dim["b"])
                along = 0 if dim["side"] in ("below", "above") else 1
                value = abs(a[along] - b[along])
                if value > 0.05:
                    dims.append({"a": a, "b": b, "side": dim["side"], "row": dim["row"], "value": round(value, 1)})
            if not dims and view["look"] != "iso":  # nothing asked: at least the overall sizes of what is seen
                width, height = drawn["size"]
                dims = [
                    {"a": [0, 0], "b": [width, 0], "side": "below", "row": 0, "value": round(width, 1)},
                    {"a": [0, 0], "b": [0, height], "side": "left", "row": 0, "value": round(height, 1)},
                ]
            marks: dict[int, list[float]] = {}
            for i in chosen:  # one mark per specification line, on the first of its parts in this view
                centre = made[i]["obj"].Shape.BoundBox.Center
                marks.setdefault(of_part[i], flat((centre.x, centre.y, centre.z)))
            drawn.update(
                look=view["look"],
                title=view["title"] or LOOK_TITLES[view["look"]],
                dims=dims,
                marks=[{"position": position, "at": at} for position, at in sorted(marks.items())],
            )
            views.append(drawn)
        if views:
            sheets.append({"title": sheet["title"], "views": views})
    details = []
    for line in lines:
        drawn = _detail(made[line["first"]]["obj"].Shape)
        if drawn is not None:
            details.append({"position": line["position"], **drawn})
    for line in lines:
        line.pop("stem")
        line.pop("first")
    seen = {mark["position"] for sheet in sheets for view in sheet["views"] for mark in view["marks"]}
    return {
        "sheets": sheets,
        "specification": lines,
        "details": details,
        "positions_not_shown": sorted(set(range(1, len(lines) + 1)) - seen),
    }
