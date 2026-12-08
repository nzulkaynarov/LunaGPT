"""What a person buys for a piece, read from the drawing its build measured. Plain Python, so Luna can
read it as well as the CAD worker: her image has no drawing libraries."""

import math
from typing import Any

from lunagpt.cad.materials import SHEETS


def number(value: float) -> str:
    """A size as a drawing writes it: millimetres, no unit (ГОСТ 2.307-2011, п. 4.7), a comma for tenths."""
    rounded = round(value, 1)
    return str(int(rounded)) if abs(rounded - round(rounded)) < 0.05 else f"{rounded:.1f}".replace(".", ",")


def bought(drawing: dict[str, Any]) -> list[str]:
    """What is bought ready, each with how many; a count that is only an estimate says so."""
    lines = []
    for line in drawing["specification"]:
        if line.get("bought"):
            lines.append(f"{line['name']} — {line['quantity']} шт.")
    for item in drawing.get("items", []):
        note = f" ({item['note']})" if item.get("note") else ""
        lines.append(f"{item['name']} — {number(float(item['quantity']))} шт.{note}")
    return lines


def boards(drawing: dict[str, Any]) -> list[str]:
    """The board to ask for at the saw shop, by material, in square metres of the parts made of it."""
    total: dict[str, float] = {}
    for line in drawing["specification"]:
        if line.get("bought") or not line.get("material"):
            continue
        long, mid = line["size_mm"][0], line["size_mm"][1]
        total[line["material"]] = total.get(line["material"], 0.0) + long * mid * line["quantity"] / 1e6
    return [area_line(material, area) for material, area in total.items() if area > 0]


YIELD = 0.8  # how much of a full sheet the parts take on a saw shop's cutting plan, as a rule of thumb
OFFCUT = 0.25  # parts under this share of a sheet are not a reason to buy a whole one


def area_line(material: str, area: float) -> str:
    """The board for the saw shop: square metres of parts and, for a sheet sold in a standard size, how
    many sheets. Counted here: a model asked to count said 4,1 m² was «1,5 листа» of 5,8 m² (2026-12-07)."""
    line = f"{material} — около {area:.1f} м² по таблице распила".replace(".", ",")
    sheet = next((s for s in SHEETS.values() if material.startswith(s.title.split(" (")[0])), None)
    if sheet is None:
        return line
    long, short = sheet.sheet_mm
    whole = long * short / 1e6
    if area < whole * OFFCUT:  # 0,2 m² of drawer fronts came out as «1 лист 2800 × 2070 мм» (2026-12-08)
        return f"{line}: меньше четверти листа {long} × {short} мм, спроси в цеху обрезок или распил из их листа"
    count = max(1, math.ceil(area / (whole * YIELD)))
    if count % 100 // 10 == 1 or count % 10 not in (1, 2, 3, 4):
        word = "листов"
    else:
        word = "лист" if count % 10 == 1 else "листа"
    return f"{line}: {count} {word} {long} × {short} мм с запасом на распил"
