"""Runs inside FreeCAD (`freecadcmd run_freecad.py`): executes ANY model script and measures what it made.

Nothing here knows what is being built: a cabinet, a planter and a model of a tower go the same way. The
script gives each finished part to `show`; this file then asks the geometry kernel for the facts an
engineer and a checker need: the overall size, every part's size, place, volume and validity, and which
parts run through each other. Only the standard library and FreeCAD: this is FreeCAD's own Python.

    show(shape, name, color=(r, g, b), material="", note="")

Reads `model.py` from the folder in CAD_JOB_DIR, writes `build.json`, `model.FCStd`, `model.step` and
one STL per part there.
"""

import json
import math
import os
import time
import traceback
from typing import Any

import FreeCAD as App
import Part

MAX_PARTS_FOR_PAIRS = 150  # every pair is checked by the kernel; beyond this only the count is reported
INTERSECTION_MM3 = 1.0
MAX_ERROR_CHARS = 1500


def _measure(folder: str, made: list[dict[str, Any]]) -> dict[str, Any]:
    whole = Part.makeCompound([m["obj"].Shape for m in made]).BoundBox
    os.makedirs(os.path.join(folder, "parts"), exist_ok=True)
    parts = []
    for index, m in enumerate(made, start=1):
        shape = m["obj"].Shape
        box = shape.BoundBox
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
    return {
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


def main() -> None:
    folder = os.environ["CAD_JOB_DIR"]
    doc = App.newDocument("model")
    made: list[dict[str, Any]] = []

    def show(
        shape: Any, name: str, color: tuple[float, float, float] = (0.8, 0.8, 0.8), material: str = "", note: str = ""
    ) -> Any:
        """Give one finished part of the model: any FreeCAD shape, its name, an RGB colour 0..1."""
        if shape is None or shape.isNull():
            raise ValueError(f"part {name!r} has no geometry")
        obj = doc.addObject("Part::Feature", f"P{len(made) + 1:03d}")
        obj.Shape = shape
        obj.Label = str(name)
        rgb = [min(1.0, max(0.0, float(c))) for c in tuple(color)[:3]]
        made.append({"name": str(name), "color": rgb, "material": str(material), "note": str(note), "obj": obj})
        return obj

    started = time.time()
    out: dict[str, Any]
    try:
        with open(os.path.join(folder, "model.py"), encoding="utf-8") as fh:
            source = fh.read()
        scope = {"App": App, "FreeCAD": App, "Part": Part, "math": math, "doc": doc, "show": show, "__name__": "model"}
        exec(compile(source, "model.py", "exec"), scope)  # noqa: S102 - the model is a script by design
        doc.recompute()
        if not made:
            raise ValueError("the script showed nothing: call show(shape, name, ...) for every part")
        out = _measure(folder, made)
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
