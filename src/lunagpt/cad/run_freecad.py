"""Runs inside FreeCAD (`freecadcmd run_freecad.py`): executes ANY model script and measures what it made.

Nothing here knows what is being built: a cabinet, a planter and a model of a tower go the same way. The
script gives each finished part to `show`; this file then asks the geometry kernel for the facts an
engineer and a checker need: the overall size, every part's size, place, volume and validity, and which
parts run through each other. Only the standard library and FreeCAD: this is FreeCAD's own Python.

    show(shape, name, color=(r, g, b), material="", note="")

The same script may say what a maker needs to see on paper: sheet(title), view(look, parts) and
dim(point_a, point_b, side) are described in fc_drawing.py. What it leaves unsaid gets standard views.

Reads `model.py` from the folder in CAD_JOB_DIR, writes `build.json`, `model.FCStd`, `model.step` and
one STL per part there.
"""

import json
import math
import os
import sys
import time
import traceback
from typing import Any

import FreeCAD as App
import Part

# FreeCAD's Python does not know where Luna's code lives; this file's own place says it.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from lunagpt.cad import blocks, fc_drawing  # noqa: E402

# Pairs whose boxes do not meet are skipped, so the kernel is asked only about neighbours; a kitchen of
# 202 parts must not escape the check, as it did when this was 150.
MAX_PARTS_FOR_PAIRS = 1500
INTERSECTION_MM3 = 1.0
# A part held by nothing: no other part, the floor or the wall within this. Gaps a maker leaves on purpose
# (2 mm round a door on unmodelled hinges) stay inside it; a drawer box a centimetre from everything does not.
TOUCH_MM = 3.0
MAX_ERROR_CHARS = 1500


MAX_ROUND_FEATURES = 16
PLAIN_FACES = 6  # a plain block has six faces; anything with more gets its cross-sections reported


def _features(shape: Any) -> dict[str, Any]:
    """What a bounding box hides, as plain geometry: the true size of a part that is turned, round holes
    and rods with their diameters, the outline at three heights (which gives a taper and a wall's
    thickness), and the slope of slanted faces. Nothing here knows what the part is for."""
    out: dict[str, Any] = {}
    box = shape.BoundBox
    try:
        solid = fc_drawing.body(shape)
        centre = solid.CenterOfMass
        out["center_mm"] = [round(centre.x, 1), round(centre.y, 1), round(centre.z, 1)]
        axes = fc_drawing.own_axes(shape)
        extents = fc_drawing.extents(shape, axes)
        out["true_size_mm"] = sorted((round(e, 1) for e in extents), reverse=True)
        longest = axes[extents.index(max(extents))]
        out["long_side_from_vertical_deg"] = round(math.degrees(math.acos(min(1.0, abs(longest.z)))), 1)
    except Exception:  # noqa: S110 - a shape without mass properties simply has none to report
        pass
    rounds: dict[tuple[Any, ...], dict[str, Any]] = {}
    slopes: set[float] = set()
    area = shape.Area or 1.0
    for face in shape.Faces:
        kind = face.Surface.__class__.__name__
        if kind == "Cylinder":
            u0, u1, v0, v1 = face.ParameterRange
            if abs(u1 - u0) < math.pi:  # a rounded edge, not a hole or a rod
                continue
            axis, radius = face.Surface.Axis, face.Surface.Radius
            middle = face.Surface.Center + axis * ((v0 + v1) / 2)
            key = (round(radius, 1), round(middle.x), round(middle.y), round(middle.z))
            if key in rounds:
                rounds[key]["length_mm"] = round(rounds[key]["length_mm"] + abs(v1 - v0), 1)
                continue
            rounds[key] = {
                "kind": "rod" if fc_drawing.body(shape).isInside(middle, 1e-3, False) else "hole",
                "diameter_mm": round(radius * 2, 2),
                "at_mm": [round(middle.x, 1), round(middle.y, 1), round(middle.z, 1)],
                "axis": [round(abs(axis.x), 2), round(abs(axis.y), 2), round(abs(axis.z), 2)],
                "length_mm": round(abs(v1 - v0), 1),
            }
        elif kind == "Plane" and face.Area > area * 0.04:
            tilt = round(math.degrees(math.acos(min(1.0, abs(face.normalAt(0, 0).z)))), 1)
            if 1.0 < tilt < 89.0:
                slopes.add(tilt)
    if rounds:
        out["round"] = list(rounds.values())[:MAX_ROUND_FEATURES]
    if slopes:
        out["slanted_faces_deg_from_horizontal"] = sorted(slopes)[:8]
    if len(shape.Faces) > PLAIN_FACES and box.ZLength > 1:
        sections = []
        for fraction in (0.02, 0.5, 0.98):
            z = box.ZMin + box.ZLength * fraction
            try:
                wires = shape.slice(App.Vector(0, 0, 1), z)
            except Exception:  # noqa: S112 - no outline at this height
                continue
            outlines = sorted(
                ([round(w.BoundBox.XLength, 1), round(w.BoundBox.YLength, 1)] for w in wires), reverse=True
            )
            if outlines:
                sections.append({"z_mm": round(z, 1), "outlines_xy_mm": outlines[:4]})
        if sections:
            out["sections"] = sections
    return out


def _floating(made: list[dict[str, Any]], whole: Any) -> list[str]:
    """The parts that hang in the air: not held, through any chain of touching parts, by the floor (z=0,
    where every model stands) or a wall. A side of the overall box is a wall when what stands on the floor
    reaches it: a galley kitchen hangs its two rows of wall cabinets on the walls its base units stand
    against, while a table top lifted off its legs touches only the edge of the box and hangs. A piece
    with nothing on the floor (a shelf, a bracket) hangs on the wall behind it, its back. Nothing here
    knows what holds what; it only asks the kernel which parts touch."""
    shapes = [m["obj"].Shape for m in made]
    boxes = [fc_drawing.tight_box(shape) for shape in shapes]
    group = list(range(len(made)))

    def root(i: int) -> int:
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for i, box in enumerate(boxes):
        near = App.BoundBox(box)
        near.enlarge(TOUCH_MM)
        for j in range(i + 1, len(made)):
            if root(i) == root(j) or not near.intersect(boxes[j]):
                continue
            try:
                touching = shapes[i].distToShape(shapes[j])[0] <= TOUCH_MM
            except Exception:  # noqa: BLE001 - a pair the kernel cannot measure is taken as touching
                touching = True
            if touching:
                group[root(j)] = root(i)

    def sides(box: Any) -> set[str]:
        return {
            side for side, on in (
                ("x-", box.XMin <= whole.XMin + TOUCH_MM), ("x+", box.XMax >= whole.XMax - TOUCH_MM),
                ("y-", box.YMin <= whole.YMin + TOUCH_MM), ("y+", box.YMax >= whole.YMax - TOUCH_MM),
            ) if on
        }  # fmt: skip

    standing = {root(i) for i, box in enumerate(boxes) if box.ZMin <= TOUCH_MM}
    reached = [sides(box) for i, box in enumerate(boxes) if root(i) in standing]
    walls = set().union(*reached) if standing else {"y+"}
    held = standing | {root(i) for i, box in enumerate(boxes) if sides(box) & walls}
    return [m["name"] for i, m in enumerate(made) if root(i) not in held]


def _measure(folder: str, made: list[dict[str, Any]]) -> dict[str, Any]:
    whole = fc_drawing.tight_box(Part.makeCompound([m["obj"].Shape for m in made]))
    os.makedirs(os.path.join(folder, "parts"), exist_ok=True)
    parts = []
    for index, m in enumerate(made, start=1):
        shape = m["obj"].Shape
        box = fc_drawing.tight_box(shape)
        stl = f"parts/{index:03d}.stl"
        shape.exportStl(os.path.join(folder, stl))
        parts.append(
            {
                "name": m["name"],
                "color": m["color"],
                "material": m["material"],
                "note": m["note"],
                "stl": stl,
                "size_mm": [round(box.XLength, 1), round(box.YLength, 1), round(box.ZLength, 1)],
                "at_mm": [round(box.XMin, 1), round(box.YMin, 1), round(box.ZMin, 1)],
                "volume_cm3": round(shape.Volume / 1000, 1),
                "valid": bool(shape.isValid()),
                "solids": len(shape.Solids),
                "features": _features(shape),
            }
        )
    crossing = []
    if len(made) <= MAX_PARTS_FOR_PAIRS:
        for i, a in enumerate(made):
            box_a = a["obj"].Shape.BoundBox
            for b in made[i + 1 :]:
                if box_a.intersect(b["obj"].Shape.BoundBox):
                    volume = a["obj"].Shape.common(b["obj"].Shape).Volume
                    if volume > INTERSECTION_MM3:
                        crossing.append(f"{a['name']} x {b['name']}: {volume / 1000:.1f} cm3")
    checked = len(made) <= MAX_PARTS_FOR_PAIRS
    return {
        "floating": _floating(made, whole) if checked else [],
        "overall_mm": {
            "x": round(whole.XLength, 1),
            "y": round(whole.YLength, 1),
            "z": round(whole.ZLength, 1),
            "min": [round(whole.XMin, 1), round(whole.YMin, 1), round(whole.ZMin, 1)],
        },
        "part_count": len(parts),
        "parts": parts,
        "intersections": crossing,
        "pairs_checked": len(made) <= MAX_PARTS_FOR_PAIRS,
    }


def _block(make: Any, scope: dict[str, Any], made: list[dict[str, Any]]) -> Any:
    """A block for the model script: blocks.py plans its parts in its own place; here they are turned
    about the vertical and moved so the block's overall box starts at `at`. Shows, poses and bought
    things go through the script's own functions, so a block's parts are like any others."""

    def build(title: str, at: tuple[float, float, float] = (0.0, 0.0, 0.0), turn: float = 0, **options: Any) -> Any:
        plan = make(str(title), **options)
        origin = blocks.offset(plan, at, turn)
        angle = float(int(turn) % 360)

        def placed(shape: Any, *args: Any, **kwargs: Any) -> Any:
            shape = shape.copy()
            shape.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), angle)
            shape.translate(App.Vector(*origin))
            obj = scope["show"](shape, *args, **kwargs)
            own = made[-1]["name"].removeprefix(str(title)).strip()
            if made[-1]["bought"] and own:  # what is bought is listed by what it is, not by its module
                made[-1]["listed"] = own[:1].upper() + own[1:]
            return obj

        def posed(
            name: str, point: Any = (0, 0, 0), axis: Any = (0, 0, 1), degrees: float = 0.0, shift: Any = (0, 0, 0)
        ) -> None:
            moved, along, by = blocks.moved(point, origin, turn), blocks.turned(axis, turn), blocks.turned(shift, turn)
            scope["pose"](name, moved, along, degrees, by)

        inner = {**scope, "show": placed, "pose": posed}
        exec(compile("\n".join(plan.lines), f"{make.__name__}()", "exec"), inner)  # noqa: S102 - our own plan
        return blocks.info(plan, origin, turn)

    build.__name__ = make.__name__
    return build


def main() -> None:
    folder = os.environ["CAD_JOB_DIR"]
    doc = App.newDocument("model")
    made: list[dict[str, Any]] = []

    def show(
        shape: Any,
        name: str,
        color: tuple[float, float, float] = (0.8, 0.8, 0.8),
        material: str = "",
        note: str = "",
        bought: bool = False,
    ) -> Any:
        """Give one finished part of the model: any FreeCAD shape, its name, an RGB colour 0..1. A part
        that is bought ready (a handle, a leg) is said to be, so nobody is told to make it."""
        if shape is None or shape.isNull():
            raise ValueError(f"part {name!r} has no geometry")
        obj = doc.addObject("Part::Feature", f"P{len(made) + 1:03d}")
        obj.Shape = shape
        obj.Label = str(name)
        rgb = [min(1.0, max(0.0, float(c))) for c in tuple(color)[:3]]
        made.append(
            {
                "name": str(name),
                "color": rgb,
                "material": str(material),
                "note": str(note),
                "bought": bool(bought),
                "obj": obj,
            }
        )
        return obj

    started = time.time()
    out: dict[str, Any]
    drafting = fc_drawing.Drafting()
    try:
        with open(os.path.join(folder, "model.py"), encoding="utf-8") as fh:
            source = fh.read()
        scope = {
            "App": App, "FreeCAD": App, "Part": Part, "math": math, "doc": doc, "show": show,
            "sheet": drafting.sheet, "view": drafting.view, "dim": drafting.dim, "label": drafting.label,
            "detail": drafting.detail, "item": drafting.item, "require": drafting.require, "pose": drafting.pose,
            "__name__": "model",
        }  # fmt: skip
        scope["cabinet"] = _block(blocks.cabinet, scope, made)
        scope["table"] = _block(blocks.table, scope, made)
        exec(compile(source, "model.py", "exec"), scope)  # noqa: S102 - the model is a script by design
        doc.recompute()
        if not made:
            raise ValueError("the script showed nothing: call show(shape, name, ...) for every part")
        out = _measure(folder, made)
        out["poses"] = drafting.poses
        true_sizes = [
            part["features"].get("true_size_mm") or sorted(part["size_mm"], reverse=True) for part in out["parts"]
        ]
        try:
            drawing = fc_drawing.build(drafting, made, true_sizes)
            with open(os.path.join(folder, "drawing.json"), "w", encoding="utf-8") as fh:
                json.dump(drawing, fh, ensure_ascii=False)
        except ValueError:
            raise  # the script asked for a view of something that is not there: its author must hear it
        except Exception as exc:  # the model stands even when its drawings cannot be made
            out["drawing_error"] = f"{type(exc).__name__}: {exc}"[:300]
        App.ParamGet("User parameter:BaseApp/Preferences/Document").SetBool("CreateBackupFiles", False)
        doc.saveAs(os.path.join(folder, "model.FCStd"))
        import Import

        Import.export([m["obj"] for m in made], os.path.join(folder, "model.step"))
    except Exception as exc:  # the script is model-written: whatever it raises goes back to be fixed
        where = [line for line in traceback.format_exc().splitlines() if 'File "model.py"' in line]
        out = {"error": f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS], "where": where[-1].strip() if where else ""}
    out["seconds"] = round(time.time() - started, 2)
    with open(os.path.join(folder, "build.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)


main()
