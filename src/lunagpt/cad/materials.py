"""Sheet materials a model may be built from, and the decors a person picks by name."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Sheet:
    code: str
    title: str
    thickness_mm: float
    sheet_mm: tuple[int, int]  # a full sheet as sold, for the "how many sheets" estimate
    decorated: bool  # takes the project's decor; a back panel does not


SHEETS: dict[str, Sheet] = {
    s.code: s
    for s in (
        Sheet("LDSP16", "ЛДСП 16 мм", 16.0, (2750, 1830), True),
        Sheet("LDSP18", "ЛДСП 18 мм", 18.0, (2750, 1830), True),
        Sheet("MDF16", "МДФ 16 мм", 16.0, (2800, 2070), True),
        Sheet("FANERA18", "Фанера 18 мм", 18.0, (1525, 1525), True),
        Sheet("HDF4", "ХДФ 4 мм (задняя стенка)", 4.0, (2745, 1700), False),
    )
}


@dataclass(frozen=True)
class Decor:
    code: str
    title: str
    rgb: tuple[float, float, float]  # linear colour of the surface
    grain: float  # 0 for a plain colour; how strong the wood grain is otherwise


DECORS: dict[str, Decor] = {
    d.code: d
    for d in (
        Decor("white", "Белый", (0.86, 0.86, 0.84), 0.0),
        Decor("grey", "Серый", (0.42, 0.43, 0.44), 0.0),
        Decor("graphite", "Графит", (0.10, 0.11, 0.12), 0.0),
        Decor("oak", "Дуб светлый", (0.62, 0.45, 0.27), 0.55),
        Decor("sonoma", "Дуб сонома", (0.70, 0.56, 0.38), 0.45),
        Decor("walnut", "Орех", (0.28, 0.16, 0.08), 0.6),
        Decor("wenge", "Венге", (0.07, 0.045, 0.03), 0.5),
    )
}
DEFAULT_DECOR = "white"
