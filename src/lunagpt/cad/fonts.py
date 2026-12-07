"""What every printed page of a project shares: a font with Cyrillic letters and Luna's picture."""

from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

FONT_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu", "/usr/share/fonts/TTF")
FONT, BOLD = "LunaSans", "LunaSans-Bold"
LOGO_FILE = "CAD_LOGO"  # the environment variable naming Luna's picture; scripts/cad-logo.py fetches it
LOGO_DEFAULT = "/opt/brand/logo.png"


def _fonts() -> None:
    if FONT in pdfmetrics.getRegisteredFontNames():
        return
    for folder in FONT_DIRS:
        regular, bold = Path(folder) / "DejaVuSans.ttf", Path(folder) / "DejaVuSans-Bold.ttf"
        if regular.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont(FONT, str(regular)))
            pdfmetrics.registerFont(TTFont(BOLD, str(bold)))
            return
    raise RuntimeError("DejaVu Sans is not installed: the sheets need a font with Cyrillic letters")
