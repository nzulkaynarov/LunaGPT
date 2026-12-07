"""The overall sizes of a piece, said one way everywhere: on its card, in the list and in the passport."""

import re


def overall(width: float, depth: float, height: float) -> str:
    """Centimetres when every size is whole centimetres, millimetres otherwise; width × depth × height."""
    if all(float(v) % 10 == 0 for v in (width, depth, height)):
        return f"{width / 10:g} × {depth / 10:g} × {height / 10:g} см (ширина × глубина × высота)"
    return f"{width:g} × {depth:g} × {height:g} мм (ширина × глубина × высота)"


_NUMBER = r"(\d+(?:\.\d+)?)"
_OLD = re.compile(rf"^{_NUMBER} × {_NUMBER} × {_NUMBER} мм(?! \(ширина)(?:, 1 зона по ширине)?(.*)$", re.S)


def restated(line: str) -> str:
    """A summary kept before 2026-12-08, «800 × 2000 × 400 мм, 1 зона по ширине» (width × height × depth),
    said the way of today; anything else as it is."""
    found = _OLD.match(line)
    if found is None:
        return line
    width, height, depth = (float(found.group(i)) for i in (1, 2, 3))
    return overall(width, depth, height) + found.group(4)
