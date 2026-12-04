"""What a person needs to build the piece themselves: the cut list for a cutting shop and a count of
fasteners, both derived from the measured model, not from what the model's author intended.

The fastener counts are rules of thumb for cabinet furniture made of 16-18 mm board; they are an
estimate to shop with, and the text shown to the person says so.
"""

import csv
import io
import math
from dataclasses import dataclass

from lunagpt.cad.jobs import Contact, Part
from lunagpt.cad.materials import SHEETS

SHEET_WASTE = 1.2  # offcuts and saw kerf when parts are laid out on full sheets
EDGE_RESERVE = 1.1
BACK_NAIL_STEP_MM = 150
CUT_LIST_HEADER = (
    "№", "Деталь", "Материал", "Длина, мм", "Ширина, мм", "Кромка по длине", "Кромка по ширине", "Кол-во",
)  # fmt: skip


def cut_list_csv(parts: list[Part]) -> str:
    """The cut list as a cutting shop takes it; ";" and a BOM so that Excel opens it as a table."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\n")
    writer.writerow(CUT_LIST_HEADER)
    for index, part in enumerate(parts, start=1):
        writer.writerow(
            [index, part.title, SHEETS[part.material].title, f"{part.length_mm:g}", f"{part.width_mm:g}",
             part.edges_long, part.edges_short, part.quantity]
        )  # fmt: skip
    return "﻿" + out.getvalue()


@dataclass(frozen=True)
class Kit:
    sheets: dict[str, int]  # material code -> full sheets to buy
    edge_m: float  # edge banding, metres, with a reserve
    confirmats: int
    shelf_supports: int
    back_nails: int
    hinges: int
    handles: int


def _joint_screws(length_mm: float) -> int:
    """Confirmats along one joint: two hold a narrow one, a third and a fourth keep a long one tight."""
    if length_mm <= 450:
        return 2
    return 3 if length_mm <= 800 else 4


def _door_hinges(height_mm: float) -> int:
    for limit, count in ((900, 2), (1600, 3), (2000, 4)):
        if height_mm <= limit:
            return count
    return 5


def kit(parts: list[Part], contacts: list[Contact], copies: int = 1) -> Kit:
    """`parts` carry their own quantity; `contacts` describe one piece, so its joints are counted
    once per copy."""
    by_code = {p.code: p for p in parts}
    area: dict[str, float] = {}
    edge_mm = 0.0
    for part in parts:
        area[part.material] = area.get(part.material, 0.0) + part.length_mm * part.width_mm * part.quantity
        edge_mm += (part.edges_long * part.length_mm + part.edges_short * part.width_mm) * part.quantity
    sheets = {}
    for material, used in area.items():
        full = SHEETS[material].sheet_mm[0] * SHEETS[material].sheet_mm[1]
        sheets[material] = max(1, math.ceil(used * SHEET_WASTE / full))

    confirmats = back_nails = 0
    for contact in contacts:
        kinds = {by_code[contact.a].kind, by_code[contact.b].kind}
        if "door" in kinds or "shelf" in kinds:
            continue  # a door hangs on hinges, a removable shelf lies on supports
        if "back" in kinds:
            back_nails += max(2, math.ceil(contact.length_mm / BACK_NAIL_STEP_MM))
        else:
            confirmats += _joint_screws(contact.length_mm)
    doors = [p for p in parts if p.kind == "door"]
    return Kit(
        sheets=sheets,
        edge_m=round(edge_mm * EDGE_RESERVE / 1000, 1),
        confirmats=confirmats * copies,
        shelf_supports=4 * sum(p.quantity for p in parts if p.kind == "shelf"),
        back_nails=back_nails * copies,
        hinges=sum(_door_hinges(p.length_mm) * p.quantity for p in doors),
        handles=sum(p.quantity for p in doors),
    )


def shopping_lines(kit: Kit) -> list[str]:
    """The shopping list in the words of a hardware shop."""
    lines = [f"{SHEETS[code].title}: {count} лист(а) размером {SHEETS[code].sheet_mm[0]}×{SHEETS[code].sheet_mm[1]} мм"
             for code, count in kit.sheets.items()]  # fmt: skip
    if kit.edge_m:
        lines.append(f"Кромка в цвет плиты: {kit.edge_m:g} м (с запасом 10%)".replace(".", ","))
    for count, name in (
        (kit.confirmats, "Конфирмат (евровинт) 7×50 мм и столько же заглушек в цвет"),
        (kit.shelf_supports, "Полкодержатель"),
        (kit.back_nails, "Гвоздь или саморез 3×16 мм для задней стенки"),
        (kit.hinges, "Петля мебельная накладная с доводчиком"),
        (kit.handles, "Ручка мебельная"),
    ):
        if count:
            lines.append(f"{name}: {count} шт.")
    return lines
