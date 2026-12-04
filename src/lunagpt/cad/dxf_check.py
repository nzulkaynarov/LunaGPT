"""An independent check of an exported cutting outline: FreeCAD wrote the DXF, ezdxf reads it back.

A file passes when it holds a closed outline whose bounding box equals the part's length and width.
"""

from pathlib import Path

from ezdxf import bbox
from ezdxf.edgeminer import Deposit, find_all_loops
from ezdxf.edgesmith import edges_from_entities_2d
from ezdxf.filemanagement import readfile
from ezdxf.lldxf.const import DXFError

TOLERANCE_MM = 0.1


def outline_problem(path: Path, length_mm: float, width_mm: float) -> str:
    """Why this DXF is not a usable outline of a length x width part, or "" when it is."""
    try:
        entities = list(readfile(path).modelspace())
    except (OSError, DXFError) as exc:
        return f"cannot be read ({type(exc).__name__})"
    if not entities:
        return "is empty"
    box = bbox.extents(entities)
    size = sorted((box.size.x, box.size.y), reverse=True)
    if abs(size[0] - length_mm) > TOLERANCE_MM or abs(size[1] - width_mm) > TOLERANCE_MM:
        return f"is {size[0]:.1f} x {size[1]:.1f} mm, the part is {length_mm:.1f} x {width_mm:.1f} mm"
    if not find_all_loops(Deposit(list(edges_from_entities_2d(entities)))):
        return "has no closed outline"
    return ""
