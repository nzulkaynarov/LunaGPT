"""Names on disk for CAD projects: one folder per project, one folder per version, readable file names.

    /data/cad-projects/P007-shkaf-prihozhaya/v03/P007-shkaf-prihozhaya_v03.step
    /data/cad-projects/P007-shkaf-prihozhaya/v03/dxf/P007_v03_D05-bokovina-levaya_LDSP16_x1.dxf

People see the Russian title in Luna; the disk gets a transliterated slug, so a cutting shop's software, a
USB stick and a zip archive all cope with it.
"""

import re

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya",
}  # fmt: skip
MAX_SLUG = 40
_PROJECT_DIR = re.compile(r"^P(\d{3,})-[a-z0-9-]+$")
_VERSION_DIR = re.compile(r"^v(\d{2,})$")


def slug(title: str) -> str:
    """«Шкаф в прихожую» -> shkaf-v-prihozhuyu; never empty, cut at a word where it can be."""
    latin = "".join(_TRANSLIT.get(ch, ch) for ch in title.lower())
    words = [w for w in re.split(r"[^a-z0-9]+", latin) if w]
    out = ""
    for word in words:
        candidate = f"{out}-{word}" if out else word
        if len(candidate) > MAX_SLUG:
            break
        out = candidate
    return out or (words[0][:MAX_SLUG] if words else "proekt")


def project_id(number: int, title: str) -> str:
    return f"P{number:03d}-{slug(title)}"


def project_number(folder: str) -> int | None:
    """The number in a project folder's name, or None for anything else in the root."""
    found = _PROJECT_DIR.match(folder)
    return int(found.group(1)) if found else None


def version_dir(version: int) -> str:
    return f"v{version:02d}"


def version_number(folder: str) -> int | None:
    found = _VERSION_DIR.match(folder)
    return int(found.group(1)) if found else None


def version_file(project: str, version: int, suffix: str) -> str:
    """P007-shkaf_v03.step, P007-shkaf_v03_vid-1.png: `suffix` starts with "." or "_"."""
    return f"{project}_{version_dir(version)}{suffix}"


def part_file(project: str, version: int, index: int, code: str, material: str, quantity: int, ext: str) -> str:
    """P007_v03_D05-bokovina-levaya_LDSP16_x1.dxf: what a cutting shop needs is in the name itself."""
    number = project.split("-", 1)[0]
    return f"{number}_{version_dir(version)}_D{index:02d}-{slug(code)}_{material}_x{quantity}.{ext}"
