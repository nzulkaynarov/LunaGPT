"""What a person buys for a piece, read from the drawing its build measured. Plain Python, so Luna can
read it as well as the CAD worker: her image has no drawing libraries."""

from typing import Any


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


def area_line(material: str, area: float) -> str:
    return f"{material} — около {area:.1f} м² по таблице распила".replace(".", ",")
