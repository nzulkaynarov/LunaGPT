"""The piece as a 3D file a person can open: in AR on an iPhone, on Android or in a browser, or in an
engineer's program. Both ways of «🏗 Проекты» offer the same three, under the same words."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Format:
    code: str  # the last part of the button's data
    button: str
    name: str  # the file in a version's folder, after the version's own prefix
    suffix: str  # the end of the file name sent to the person
    hint: str


AR_HINT = (
    "📱 Чтобы примерить на месте: сохрани файл в «Файлы», открой его там и нажми «AR» — вещь встанет в комнате "
    "в настоящем размере."
)
GLB_HINT = "Файл .glb открывается на Android и в любом 3D-просмотрщике в браузере."
STEP_HINT = "Файл .step открывается в программах для конструктора: FreeCAD, Fusion, КОМПАС."
FORMATS = (
    Format("u", "iPhone и iPad (.usdz)", "model.usdz", ".usdz", AR_HINT),
    Format("g", "Android и браузер (.glb)", "model.glb", ".glb", GLB_HINT),
    Format("s", "Для инженера (.step)", "model.step", ".step", STEP_HINT),
)
NAMES = tuple(f.name for f in FORMATS)
BUTTON = "📱 3D-модель"
CHOOSE = "📱 В каком виде прислать 3D-модель «{title}»?"
MISSING = (
    "У этой версии «{title}» нет такого 3D-файла: она собрана раньше, чем Luna стала их делать. "
    "Нажми «✏️ Изменить» и собери заново — файл появится."
)


def format_of(code: str) -> Format | None:
    return next((f for f in FORMATS if f.code == code), None)
