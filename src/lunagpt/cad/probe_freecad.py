"""Runs inside FreeCAD (`freecadcmd probe_freecad.py`): takes a measurement on a model that was already
built, with a short script written by whoever wants to know.

The script gets `parts` (name -> shape, and a list under a name that repeats), `model` (all of them as one
compound), App, Part and math, and prints what it measured. It cannot change the model: the file is opened,
measured and never saved. Reads `probe.py` from CAD_JOB_DIR beside `model.FCStd`, writes `probe.json`.
"""

import contextlib
import io
import json
import math
import os
import traceback
from typing import Any

import FreeCAD as App
import Part

MAX_OUTPUT_CHARS = 4000


def main() -> None:
    folder = os.environ["CAD_JOB_DIR"]
    out: dict[str, Any] = {"output": "", "error": ""}
    printed = io.StringIO()
    try:
        doc = App.openDocument(os.path.join(folder, "model.FCStd"))
        parts: dict[str, Any] = {}
        shapes = []
        for obj in doc.Objects:
            if not hasattr(obj, "Shape") or obj.Shape.isNull():
                continue
            shapes.append(obj.Shape)
            known = parts.get(obj.Label)
            parts[obj.Label] = (
                obj.Shape if known is None else [*(known if isinstance(known, list) else [known]), obj.Shape]
            )
        with open(os.path.join(folder, "probe.py"), encoding="utf-8") as fh:
            source = fh.read()
        scope = {"App": App, "FreeCAD": App, "Part": Part, "math": math, "parts": parts,
                 "model": Part.makeCompound(shapes), "__name__": "probe"}  # fmt: skip
        with contextlib.redirect_stdout(printed):
            exec(compile(source, "probe.py", "exec"), scope)  # noqa: S102 - a measuring script by design
    except Exception as exc:
        where = [line for line in traceback.format_exc().splitlines() if 'File "probe.py"' in line]
        out["error"] = f"{type(exc).__name__}: {exc} {where[-1].strip() if where else ''}"[:800]
    out["output"] = printed.getvalue()[:MAX_OUTPUT_CHARS]
    with open(os.path.join(folder, "probe.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)


main()
