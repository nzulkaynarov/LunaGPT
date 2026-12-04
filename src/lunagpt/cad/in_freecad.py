"""Runs inside FreeCAD (`freecadcmd in_freecad.py`): builds the model from the job's script, measures it
with FreeCAD's own geometry kernel and exports what a person and a cutting shop need.

Only the standard library and FreeCAD are imported: this file is executed by FreeCAD's Python, which has
none of Luna's packages. It reads `job.json` from the folder in CAD_JOB_DIR and writes `build.json` there.

The model script is plain Python with two helpers:

    panel(code, title, size=(dx, dy, dz), at=(x, y, z), material="LDSP16", kind="panel", kromka=(0, 0))
    part(code, title, shape, material="LDSP16", kind="panel", kromka=(0, 0))   # any FreeCAD shape

Millimetres. X runs left to right, Y from the front to the back (the front of the furniture is at
the smallest Y), Z up from the floor. `kromka` is how many long and how many short edges get edge
banding. Kinds: panel, shelf (removable, on shelf supports), back, door.
"""

import json
import math
import os
import re
import time
import traceback
from typing import Any

import FreeCAD as App
import Import
import Part

TOUCH_MM = 0.01
THICKNESS_TOLERANCE_MM = 0.05
INTERSECTION_MM3 = 1.0
KINDS = ("panel", "shelf", "back", "door")
MAX_ERROR_CHARS = 1500


def _build(job: dict[str, Any], folder: str) -> dict[str, Any]:
    doc = App.newDocument("model")
    sheets: dict[str, float] = job["sheets"]
    made: list[dict[str, Any]] = []

    def _register(code: str, title: str, obj: Any, material: str, kind: str, kromka: tuple[int, int]) -> None:
        if not re.fullmatch(r"[a-z0-9_]{1,40}", code):
            raise ValueError(f"code {code!r}: use latin lower-case letters, digits and _ (up to 40)")
        if any(p["code"] == code for p in made):
            raise ValueError(f"code {code!r} is used twice")
        if material not in sheets:
            raise ValueError(f"material {material!r} is unknown; choose from {sorted(sheets)}")
        if kind not in KINDS:
            raise ValueError(f"kind {kind!r} is unknown; choose from {list(KINDS)}")
        long_edges, short_edges = (int(kromka[0]), int(kromka[1]))
        if not (0 <= long_edges <= 2 and 0 <= short_edges <= 2):
            raise ValueError(f"kromka of {code!r}: each of the two numbers is 0, 1 or 2")
        obj.Label = title
        made.append(
            {"code": code, "title": title, "material": material, "kind": kind, "obj": obj,
             "edges_long": long_edges, "edges_short": short_edges}
        )  # fmt: skip

    def panel(
        code: str,
        title: str,
        size: tuple[float, float, float],
        at: tuple[float, float, float] = (0, 0, 0),
        material: str = "LDSP16",
        kind: str = "panel",
        kromka: tuple[int, int] = (0, 0),
    ) -> Any:
        if len(size) != 3 or min(size) <= 0:
            raise ValueError(f"size of {code!r} must be three positive numbers, got {size!r}")
        obj = doc.addObject("Part::Box", f"D{len(made) + 1:02d}")
        obj.Length, obj.Width, obj.Height = (float(v) for v in size)
        obj.Placement.Base = App.Vector(*(float(v) for v in at))
        _register(code, title, obj, material, kind, kromka)
        return obj

    def part(
        code: str,
        title: str,
        shape: Any,
        material: str = "LDSP16",
        kind: str = "panel",
        kromka: tuple[int, int] = (0, 0),
    ) -> Any:
        obj = doc.addObject("Part::Feature", f"D{len(made) + 1:02d}")
        obj.Shape = shape
        _register(code, title, obj, material, kind, kromka)
        return obj

    scope: dict[str, Any] = {"panel": panel, "part": part, "math": math, "App": App, "Part": Part}
    exec(compile(job["script"], "model.py", "exec"), scope)  # noqa: S102 - the model is a script by design
    doc.recompute()
    if not made:
        raise ValueError("the script made no parts: call panel(...) at least once")

    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "", level: str = "error") -> None:
        checks.append({"name": name, "ok": bool(ok), "level": level, "detail": detail})

    boxes = {p["code"]: p["obj"].Shape.BoundBox for p in made}
    parts: list[dict[str, Any]] = []
    wrong_thickness = []
    for p in made:
        box = boxes[p["code"]]
        thickness, width, length = sorted([box.XLength, box.YLength, box.ZLength])
        want = sheets[p["material"]]
        if abs(thickness - want) > THICKNESS_TOLERANCE_MM:
            wrong_thickness.append(f"{p['code']}: {thickness:g} mm, {p['material']} is {want:g} mm")
        parts.append(
            {"code": p["code"], "title": p["title"], "material": p["material"], "kind": p["kind"],
             "length_mm": round(length, 2), "width_mm": round(width, 2), "thickness_mm": round(thickness, 2),
             "edges_long": p["edges_long"], "edges_short": p["edges_short"], "quantity": 1}
        )  # fmt: skip
    check("thickness", not wrong_thickness, "; ".join(wrong_thickness))

    whole = Part.makeCompound([p["obj"].Shape for p in made]).BoundBox
    measured = {
        "width_mm": round(whole.XLength, 2),
        "depth_mm": round(whole.YLength, 2),
        "height_mm": round(whole.ZLength, 2),
    }
    asked = job.get("requirements") or {}
    tolerance = float(asked.get("tolerance_mm") or 1.0)
    off = [
        f"{side}: asked {asked[side]:g}, built {measured[side]:g}"
        for side in ("width_mm", "height_mm", "depth_mm")
        if asked.get(side) is not None and abs(measured[side] - float(asked[side])) > tolerance
    ]
    check("requested_size", not off, "; ".join(off))

    crossing = []
    contacts: list[dict[str, Any]] = []
    touched: set[str] = set()
    for i, a in enumerate(made):
        for b in made[i + 1 :]:
            box_a, box_b = boxes[a["code"]], boxes[b["code"]]
            overlap = [
                min(box_a.XMax, box_b.XMax) - max(box_a.XMin, box_b.XMin),
                min(box_a.YMax, box_b.YMax) - max(box_a.YMin, box_b.YMin),
                min(box_a.ZMax, box_b.ZMax) - max(box_a.ZMin, box_b.ZMin),
            ]
            if min(overlap) < -TOUCH_MM:
                continue  # apart
            if min(overlap) > TOUCH_MM:  # the boxes overlap; ask the kernel whether the solids do
                volume = a["obj"].Shape.common(b["obj"].Shape).Volume
                if volume > INTERSECTION_MM3:
                    crossing.append(f"{a['code']} x {b['code']}: {volume:.0f} mm3")
                    continue
            touching = [v for v in overlap if abs(v) <= TOUCH_MM]
            along = [v for v in overlap if v > TOUCH_MM]
            if len(touching) == 1 and len(along) == 2:  # face to face, not just an edge or a corner
                contacts.append({"a": a["code"], "b": b["code"], "length_mm": round(max(along), 1)})
                touched.update((a["code"], b["code"]))
    check("no_intersections", not crossing, "; ".join(crossing[:8]))
    # A door hangs on hinges with a gap to the carcass, so it touches nothing and is not "loose".
    loose = [p["code"] for p in made if p["code"] not in touched and p["kind"] != "door"]
    check("attached", not loose or len(made) == 1, ", ".join(loose), level="warn")

    names = job["files"]
    # A version is built twice, for the sketch and for the album; no backup of the first save is wanted.
    App.ParamGet("User parameter:BaseApp/Preferences/Document").SetBool("CreateBackupFiles", False)
    doc.saveAs(os.path.join(folder, names["fcstd"]))
    Import.export([p["obj"] for p in made], os.path.join(folder, names["step"]))
    os.makedirs(os.path.join(folder, "parts"), exist_ok=True)
    os.makedirs(os.path.join(folder, "dxf"), exist_ok=True)
    for index, p in enumerate(made, start=1):
        shape = p["obj"].Shape
        shape.exportStl(os.path.join(folder, "parts", f"{index:02d}.stl"))
        # The cutting outline: the largest face laid flat on XY, its long side along X, a corner at 0,0.
        face = max(shape.Faces, key=lambda f: f.Area)
        flat = face.copy()
        flat.Placement = App.Placement(
            App.Vector(0, 0, 0), App.Rotation(face.normalAt(0, 0), App.Vector(0, 0, 1))
        ).multiply(flat.Placement)
        if flat.BoundBox.XLength < flat.BoundBox.YLength:
            flat.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 90)
        flat.translate(App.Vector(-flat.BoundBox.XMin, -flat.BoundBox.YMin, -flat.BoundBox.ZMin))
        Import.writeDXFShape([flat], os.path.join(folder, "dxf", f"{index:02d}.dxf"))

    with open(os.path.join(folder, "drawing.json"), "w", encoding="utf-8") as fh:
        json.dump(_drawing(Part.makeCompound([p["obj"].Shape for p in made])), fh)
    return {"measured": measured, "checks": checks, "parts": parts, "contacts": contacts}


# Where the viewer stands for each drawn view (a vector from the furniture towards the eye) and
# which way is up on the sheet.
VIEWS = {
    "front": ((0, -1, 0), (0, 0, 1)),
    "side": ((-1, 0, 0), (0, 0, 1)),
    "top": ((0, 0, 1), (0, 1, 0)),
    "iso": ((-0.55, -1.0, 0.5), (0, 0, 1)),
}
CURVE_STEP_MM = 0.2


def _drawing(whole: Any) -> dict[str, Any]:
    """Each view as line work with hidden lines found by the kernel: vector data for a printed sheet.
    The model is turned so the viewer looks down Z, then projected; the sheet's X is the viewer's
    right and Y is up, in millimetres from the view's bottom left corner."""
    import TechDraw

    out: dict[str, Any] = {}
    for name, (towards, up_hint) in VIEWS.items():
        eye = App.Vector(*towards).normalize()
        hint = App.Vector(*up_hint)
        up = (hint - eye * hint.dot(eye)).normalize()
        right = up.cross(eye)
        turn = App.Matrix(
            right.x, right.y, right.z, 0,
            up.x, up.y, up.z, 0,
            eye.x, eye.y, eye.z, 0,
            0, 0, 0, 1,
        )  # fmt: skip
        groups = TechDraw.projectEx(whole.transformGeometry(turn), App.Vector(0, 0, 1))
        visible = [edge for index in (0, 1, 3) for edge in groups[index].Edges]
        hidden = [edge for index in (5, 6, 8) for edge in groups[index].Edges]
        box = Part.makeCompound(visible).BoundBox

        def lines(edges: list[Any], box: Any = box) -> list[list[list[float]]]:
            found = []
            for edge in edges:
                if edge.Curve.__class__.__name__ == "Line":
                    points = [v.Point for v in edge.Vertexes]
                else:
                    points = edge.discretize(Deflection=CURVE_STEP_MM)
                found.append([[round(p.x - box.XMin, 2), round(p.y - box.YMin, 2)] for p in points])
            return found

        out[name] = {
            "size": [round(box.XLength, 2), round(box.YLength, 2)],
            "visible": lines(visible),
            "hidden": lines(hidden),
        }
    return out


def main() -> None:
    folder = os.environ["CAD_JOB_DIR"]
    with open(os.path.join(folder, "job.json"), encoding="utf-8") as fh:
        job = json.load(fh)
    started = time.time()
    try:
        out = _build(job, folder)
    except Exception as exc:  # the script is model-written: whatever it raises goes back to be fixed
        tail = traceback.format_exc()
        where = [line for line in tail.splitlines() if 'File "model.py"' in line]
        out = {"error": f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS], "where": where[-1].strip() if where else ""}
    out["seconds"] = round(time.time() - started, 2)
    out["freecad"] = ".".join(App.Version()[:3])
    with open(os.path.join(folder, "build.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)


main()
