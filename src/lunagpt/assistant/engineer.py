"""The engineer and the checker: build whatever was agreed, then have someone else say whether it is.

The engineer is not told what kinds of thing may be built. It gets the agreement (the contract), writes any
FreeCAD model, and works in rounds: run the model, read the kernel's measurements, look at pictures of it,
compare with the contract, fix. Knowledge of a craft comes from skills it may read; none is required.

The checker is a separate call that never sees the engineer's reasoning. It gets the contract, the
measurements and the pictures, and answers each point with yes, no or unclear and its evidence. The
engineer's own "done" counts for nothing: in a trial it marked points as met that it had just described as
unfinished. What the person is shown is the checker's report, including what was not achieved.
"""

import base64
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from lunagpt.assistant import llm
from lunagpt.cad import skills as skill_library
from lunagpt.cad.jobs import RunResult
from lunagpt.cad.skills import Skill

logger = logging.getLogger("lunagpt.assistant.engineer")

# The checker's word is what a person is asked to trust, so it runs on the stronger model: on luna-smart it
# twice wrote "the sizes fit" and still answered "no" (benchmark of 2026-12-05). The engineer stays on
# luna-smart: it is corrected by the checker anyway, and it makes most of the calls.
ENGINEER_MODEL = "luna-smart"
CHECKER_MODEL = "luna-pro"
ENGINEER_TOKENS = 12000
# Thirteen points with their evidence, after reading six sheets, did not fit 4000: the checker came back
# with an empty verdict on a kitchen (benchmark of 2026-12-05).
CHECKER_TOKENS = 12000
EMPTY_VERDICTS = 1  # times an answer with no points is asked for again before the points stay "unclear"
MODEL_TIMEOUT_SECONDS = 300.0
MAX_ROUNDS = 8  # runs of the model the engineer may spend on one piece
MAX_REVIEWS = 3  # times the checker's refusal goes back to the engineer
MAX_MEASURES = 4  # measurements of its own the checker may take before it must answer
MAX_PARTS_SHOWN = 400  # parts listed to a model; the rest are counted

Met = Literal["yes", "no", "unclear"]
# One gateway call: model, messages, tools, metadata, max_tokens, timeout -> the assistant message.
CallFn = Callable[
    [str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], int, float], Awaitable[dict[str, Any]]
]
# Run a model script through the CAD worker: the measurements and the pictures.
RunFn = Callable[[str], Awaitable[tuple[RunResult, list[bytes]]]]
# The pages of a run's drawings as pictures.
PagesFn = Callable[[RunResult], list[bytes]]
# Take a measurement on the model a run left behind: (the run's folder, a measuring script) -> what it printed.
ProbeFn = Callable[[str, str], Awaitable[str]]


@dataclass(frozen=True)
class Contract:
    """What was agreed with the person: the only thing the result is judged against."""

    title: str
    task: str  # what is to be made, in plain words
    criteria: list[str]  # points that can be checked on the model
    # What it is for: real use, a mock-up, a decoration, a picture of an interior. It decides what
    # matters. A foam fireplace is absurd as a fireplace and exactly right as a prop for a photo corner.
    purpose: str = ""
    making: str = ""  # how the person will make it: a cutting shop, a 3D printer, a mould
    not_included: list[str] = field(default_factory=list)
    photo: bytes | None = None
    photo_type: str = "image/jpeg"

    def text(self) -> str:
        lines = [f"Изделие: {self.title}", "", self.task]
        if self.purpose:
            lines += ["", f"Для чего: {self.purpose}"]
        if self.making:
            lines += ["", f"Как будут изготавливать: {self.making}"]
        lines += ["", "Пункты, по которым примут работу:", *(f"{n}. {c}" for n, c in enumerate(self.criteria, start=1))]
        if self.not_included:
            lines += ["", "В работу не входит: " + "; ".join(self.not_included)]
        return "\n".join(lines)


@dataclass(frozen=True)
class Verdict:
    point: str
    met: Met
    evidence: str = ""


@dataclass
class Outcome:
    """What came of the work, as the person will be told."""

    script: str = ""
    result: RunResult | None = None
    looks: list[bytes] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)
    summary: str = ""
    how_to_make: str = ""
    bom: list[dict[str, Any]] = field(default_factory=list)
    fit_for: str = ""  # what the piece, made as modelled, is good for
    not_fit_for: str = ""  # and what it must not be used for
    skills_read: list[str] = field(default_factory=list)
    rounds: int = 0
    reviews: int = 0
    note: str = ""  # why it stopped, when it did not simply finish
    unmet: str = ""  # what the engineer itself says it could not do

    @property
    def accepted(self) -> bool:
        """Every point of the contract confirmed by the checker; anything less is not "done"."""
        return bool(self.verdicts) and all(verdict.met == "yes" for verdict in self.verdicts)

    @property
    def met(self) -> int:
        return sum(verdict.met == "yes" for verdict in self.verdicts)


ENGINEER_PROMPT = """Ты инженер-конструктор. Тебе дают договор: что нужно изготовить и по каким пунктам примут \
работу. Построй 3D-модель изделия скриптом на Python для FreeCAD и доведи её до договора. Что это за изделие, \
значения не имеет: мебель, кашпо, кронштейн, модель здания — строй то, о чём договорились.

Скрипт выполняется в FreeCAD без окна. Доступны App (он же FreeCAD), Part, math, doc и функция

    show(shape, name, color=(r, g, b), material="", note="")

Ею ты отдаёшь каждую готовую деталь: любая фигура FreeCAD, название по-русски, цвет от 0 до 1, из чего деталь. \
Можно импортировать любые модули FreeCAD и стандартной библиотеки. Единицы — миллиметры. Z вверх, изделие стоит \
на z=0. Перёд изделия смотрит в сторону −Y.

Назначение решает, что важно:
- В договоре сказано, для чего вещь: для настоящей службы, как макет, как декорация. Строй под это \
назначение из того материала, который назван. Не заменяй материал на «правильный» и не отказывайся: камин из \
пенопласта нелеп как камин и уместен как декорация.
- Требования настоящей вещи (прочность, огонь, вода, нагрузка) к макету и декорации не относятся. Зато \
относится то, что важно для их назначения: чтобы стояло, не разваливалось и делалось из названного материала.
- В finish скажи прямо, для чего вещь годится и для чего нет: человек не должен ошибиться.

Как строить:
- Так, как это будут изготавливать: то, что делается отдельной деталью, отдаётся отдельным show. То, что \
отливается или печатается целиком, — одна деталь: слей части через fuse. Сварное, склеенное, сбитое изделие \
собирают из отдельно нарезанных заготовок: каждая заготовка — своя деталь, не сливай их.
- Детали не должны проходить друг сквозь друга: в жизни так не бывает.
- Ни одна деталь не висит в воздухе: каждая касается другой детали, пола или стены за изделием (зазор до \
3 мм допустим). Ядро называет висящие в floating_parts_held_by_nothing. Ящик стоит на направляющих — \
построй их или рейки, на которых он едет.
- Размеры держи в переменных в начале скрипта.
- Цвет и материал задавай такими, как в договоре: по ним изделие узнают на картинке.

Заготовки. В скрипте есть готовые функции для частых узлов: они строят узел целиком, без пересечений и \
висящих деталей, и сами кладут в покупки его крепёж и фурнитуру. Прежде чем писать первый скрипт, прочитай \
навык blocks: там какие есть заготовки и их параметры. Если вещь или её часть складывается из них, строй ими, \
а остальное — сам, рядом с ними.

Документация. По модели система сама выпускает комплект по нормам ЕСКД на листах А4: сборочный чертёж, \
спецификацию и чертежи деталей. Рамку, основную надпись, масштаб, линии, стрелки, номера позиций, \
спецификацию и чертежи деталей с отверстиями и вырезами она делает сама; одинаковые детали сама сводит в одну \
позицию. Твоя часть — в том же скрипте сказать, что должен увидеть тот, кто будет изготавливать и собирать:

    sheet("Название листа")                        # новый лист сборочного чертежа
    view("front", parts=None, hide=[], title="")   # вид: front, back, left, right, top, iso
    dim((x1, y1, z1), (x2, y2, z2), side="below")  # размер между двумя точками модели
    label((x, y, z), "текст")                      # надпись на выноске
    detail("Название детали")                      # дальше dim и label идут на чертёж этой детали
    item("Петля накладная", 4)                     # покупное, чего нет в модели
    require("Кромки облицевать кромкой")           # строка технических требований
    show(shape, name, ..., bought=True)            # деталь модели, которую покупают готовой

- view: parts — точные названия деталей, которые показать (None — все); hide — куски названий, которые скрыть. \
front смотрит на перёд изделия (со стороны −Y), right — со стороны +X, left — со стороны −X, top — сверху.
- dim: side="below" и "above" дают размер по горизонтали листа, "left" и "right" — по вертикали, "along" — \
настоящую длину наклонного отрезка. Точки бери из тех же переменных, по которым строил модель.
- Каждая позиция должна быть видна хотя бы на одном виде. Деталь, закрытая другой, показанной не считается: \
дай ещё вид, где закрывающие детали скрыты, и подпиши его: title="Вид спереди. Фасады не показаны".
- На видах давай размеры для сборки: габариты, ширины и шаг секций цепочкой, высоты полок и ярусов, \
привязки того, что ставят по месту. Одних габаритов мало: по ним не собрать. Каждый размер — один раз, без \
повтора на другом виде.
- Названия листов и видов пиши словами того, кто собирает: «Левый ряд, вид спереди», не «Вид с +X».
- На одном виде система подписывает столько позиций, сколько читается; остальные ищет на следующих видах.
- Без sheet и view система даст три стандартных вида с габаритами. Для вещи сложнее одной детали этого мало.
- Нормы оформления и приёмы — в навыке drawing-norms.

Как работать:
- Вызывай run_model со скриптом. В ответ придут замеры ядра (габариты, размеры и положение деталей, \
пересечения), картинки модели с трёх сторон и раздел drawings: какие листы вышли, в каком масштабе и какие \
позиции не видны ни на одном виде. Сверь с договором по пунктам и исправляй. Сами листы покажет see_drawings: \
посмотри их перед finish.
- Если задача из области, по которой есть навык, прочитай его через read_skill: там знания ремесла. Навыки \
ничего не запрещают; если навыка нет, работай от общих принципов.
- Когда модель соответствует договору, вызови finish. После этого работу проверит независимый контролёр по \
тем же замерам и картинкам и посмотрит листы документации. Что он не примет, вернётся тебе на исправление.
- Пункт, который выполнить не удалось, не прячь: в finish скажи об этом прямо.
- Всё, что ты пишешь в finish, человек читает от имени Luna: о себе в женском роде («построила», \
«сделала»), на «ты», простыми словами. Координат и осей там нет: не «у стены y=0», а «у ближней стены», \
«левый ряд».

Навыки:
{skills}"""

ENGINEER_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_model",
            "description": "Выполнить скрипт модели. Вернёт замеры ядра и картинки с трёх сторон.",
            "parameters": {"type": "object", "properties": {"script": {"type": "string"}}, "required": ["script"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_skill",
            "description": "Прочитать навык по имени из списка: знания ремесла для этой задачи.",
            "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Модель готова к проверке контролёром.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Что построено, 2-3 простых предложения"},
                    "how_to_make": {"type": "string", "description": "Как это изготовить, по шагам, для новичка"},
                    "bom": {
                        "type": "array",
                        "description": "Что нужно, чтобы изготовить: детали и покупные вещи",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item": {"type": "string"},
                                "material": {"type": "string"},
                                "size": {"type": "string", "description": "Размеры словами: 2000 × 560 × 16 мм"},
                                "quantity": {"type": "number"},
                                "note": {"type": "string"},
                            },
                            "required": ["item", "quantity"],
                        },
                    },
                    "fit_for": {"type": "string", "description": "Для чего вещь годится, одной фразой"},
                    "not_fit_for": {"type": "string", "description": "Для чего её использовать нельзя, одной фразой"},
                    "unmet": {"type": "string", "description": "Что из договора выполнить не удалось и почему"},
                },
                "required": ["summary", "how_to_make", "bom", "fit_for", "not_fit_for"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "see_drawings",
            "description": "Показать листы документации последнего выполненного скрипта.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

CHECKER_PROMPT = """Ты независимый контролёр. Тебе дают договор с пунктами приёмки, отчёт геометрического ядра \
о построенной модели и её картинки с трёх сторон. Того, кто строил, ты не слышал и на слово ему не веришь.

По каждому пункту договора ответь: yes — подтверждается замерами или видно на картинках; no — не выполнено; \
unclear — подтвердить нечем. К каждому ответу дай доказательство в одной-двух фразах: какой замер или что \
именно на картинке.

Что есть в отчёте ядра по каждой детали: габарит по осям (size_mm) и положение (at_mm); настоящий размер \
детали, даже если она повёрнута (true_size_mm), и наклон её длинной стороны от вертикали; круглые отверстия \
и стержни с диаметрами и положением (round); контуры сечения на трёх высотах (sections: по ним видно \
сужение и толщину стенки — разность внешнего и внутреннего контура пополам); наклон скошенных граней.

Если в отчёте нет того, что нужно для пункта, измерь сам: вызови measure со скриптом для FreeCAD. В скрипте \
есть parts (название детали -> её фигура; список, если название повторяется), model (все детали вместе), \
App, Part, math. Напечатай результат через print. Например: print(parts["Кашпо"].slice(App.Vector(0,0,1), \
5)[0].BoundBox.XLength). Не больше {measures} измерений.

Как решать:
- Замеры ядра — факты. Сначала назови факт, потом сравни с договором. Если всё, что названо в пункте, в \
допуске — это yes, без «но». Допуск: 1 % или 2 мм, для слов «около» и «примерно» — 10 %.
- Не требуй того, чего в пункте нет, и не суди по одному габариту повёрнутую деталь: бери true_size_mm.
- Суди по назначению из договора. От макета и декорации не требуй того, что нужно настоящей вещи.
- То, чего не видно и нет в замерах после твоих измерений, — unclear. «Наверное, есть» — тоже unclear.
- Если есть фото-образец, сравни с ним то, о чём договорились: состав, пропорции, цвета.

Документация. Если тебе дали листы (сборочный чертёж, спецификация, чертежи деталей), последние пункты \
списка — о них. Суди их глазами того, кто будет по этим листам резать и собирать, и не знает ничего, кроме \
них. Прямоугольная деталь без чертежа — это норма: её размеры и материал стоят в спецификации (пометка БЧ). \
Размеры на сборочном чертеже справочные, повторять на нём размеры каждой детали не нужно. Отказывай, когда \
детали не найти на видах, когда не хватает размеров, чтобы поставить деталь на место или вырезать её, когда \
надписи налезают друг на друга так, что их не прочесть. Назови лист и что именно не так.

Закончи вызовом verdict: по одному ответу на каждый пункт, в том же порядке."""

MEASURE_TOOL = {
    "type": "function",
    "function": {
        "name": "measure",
        "description": "Измерить построенную модель своим скриптом FreeCAD; вернёт то, что скрипт напечатал.",
        "parameters": {"type": "object", "properties": {"script": {"type": "string"}}, "required": ["script"]},
    },
}
VERDICT_TOOL = {
    "type": "function",
    "function": {
        "name": "verdict",
        "description": "Ответ по каждому пункту договора.",
        "parameters": {
            "type": "object",
            "properties": {
                "points": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "number": {"type": "integer", "description": "Номер пункта договора, с 1"},
                            "met": {"type": "string", "enum": ["yes", "no", "unclear"]},
                            "evidence": {"type": "string"},
                        },
                        "required": ["number", "met", "evidence"],
                    },
                }
            },
            "required": ["points"],
        },
    },
}
NO_INTERSECTIONS = "Детали не проходят друг сквозь друга"
HELD = "Каждая деталь держится: касается другой детали, пола или стены"
SOUND = "Геометрия каждой детали цельная и без ошибок"
# Documentation is part of every piece that someone will make: the checker judges these on the sheets...
DOC_POINTS = [
    "По сборочному чертежу понятно, как собрать изделие: видно, где стоит каждая деталь, и есть размеры, "
    "по которым её ставят",
    "По документации можно изготовить каждую деталь: размеры простых деталей есть в спецификации, у остальных "
    "на чертеже хватает размеров",
    "Листы читаются: размеры, номера позиций и надписи не налезают друг на друга так, что их не разобрать",
]
# ...and these the worker answers itself.
DOC_MADE = "Комплект чертежей выпущен"
DOC_FOUND = "Каждая позиция спецификации отмечена номером на сборочном чертеже"
MAX_PAGES_SHOWN = 10
OUTDATED = "Замеры и картинки этого прогона убраны: после него модель менялась. Смотри последний прогон."
# A sketch is what the person looks at before agreeing: the model alone, quickly. The drawings and the
# checker come after the agreement, so a person who wants something else has not waited for them.
SKETCH_ROUNDS = 4
SKETCH_NOTE = (
    "Сейчас нужен эскиз: человек посмотрит на него и скажет, то ли это. Построй модель и сверь замеры с "
    "договором. Листы документации (sheet, view, dim, label, detail) пока не задавай: их сделаешь, когда "
    "эскиз одобрят. Как только модель сходится с договором, сразу вызывай finish. В unmet пиши только то, "
    "чего по договору не получится сделать вовсе (пункты противоречат друг другу, размер не сходится). "
    "То, что ты оставляешь до готового варианта (крепёж, листы, мелкие детали), — не «не вышло», "
    "в unmet этого не пиши."
)
FINAL_NOTE = (
    "Человек одобрил эскиз, вот его скрипт. Начни с него и не меняй того, что в нём уже верно: размеры, "
    "состав, цвета. Доведи до готового: проверь замеры по договору, задай листы документации, посмотри их "
    "через see_drawings и вызови finish. Всё покупное, чего нет в модели, — крепёж, шканты, петли, клей — "
    "задай через item(): это список «Что купить».\n\n```python\n{script}\n```"
)
CHANGE_NOTE = (
    "Вот скрипт прошлой версии. Начни с него и измени то, чего теперь требует договор; остальное оставь "
    "как есть.\n\n```python\n{script}\n```"
)


def _part_facts(part: Any) -> dict[str, Any]:
    """One part for a model to read: its sizes and whatever of its features says more than they do."""
    shown: dict[str, Any] = {"name": part.name, "size_mm": part.size_mm, "at_mm": part.at_mm}
    if part.material:
        shown["material"] = part.material
    shown["color"] = [round(c, 2) for c in part.color]
    features = dict(part.features)
    if sorted(features.get("true_size_mm", [])) == sorted(part.size_mm):
        features.pop("true_size_mm", None)  # it stands square to the axes: the box already is its true size
        features.pop("long_side_from_vertical_deg", None)
    features.pop("center_mm", None) if "round" not in features and "sections" not in features else None
    return {**shown, **features}


def facts(result: RunResult) -> str:
    """The kernel's report as a model reads it: the same text for the engineer and the checker."""
    shown: dict[str, Any] = {
        "overall_mm": result.overall_mm,
        "part_count": len(result.parts),
        "parts": [_part_facts(p) for p in result.parts[:MAX_PARTS_SHOWN]],
        "intersections": result.intersections,
        "floating_parts_held_by_nothing": result.floating,
        "invalid_parts": [p.name for p in result.parts if not p.valid],
        "count_by_name": dict(Counter(p.name for p in result.parts).most_common()),
    }
    if len(result.parts) > MAX_PARTS_SHOWN:
        shown["parts_not_listed"] = len(result.parts) - MAX_PARTS_SHOWN
    if not result.pairs_checked:
        shown["intersections"] = "not checked: too many parts"
    paper = result.paper
    if paper.error:
        shown["drawings"] = {"error": paper.error}
    elif paper.file:
        shown["drawings"] = {
            "sheets": [" — ".join(part for part in sheet.values() if part) for sheet in paper.sheets],
            "positions": paper.positions,
            "positions_not_visible_on_any_view": paper.not_shown,
            "parts_with_own_drawing": paper.drawn,
            "plain_parts_listed_in_specification_only": paper.plain,
        }
    return json.dumps(shown, ensure_ascii=False)


def _images(pictures: list[bytes], kind: str = "image/png") -> list[dict[str, Any]]:
    return [
        {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{base64.b64encode(p).decode()}"}}
        for p in pictures
    ]


def measured_verdicts(result: RunResult) -> list[Verdict]:
    """What needs no judgement: the kernel says whether parts collide, whether each is held by something
    and whether each is a sound solid. These hold for anything that is to exist physically."""
    verdicts = []
    if result.pairs_checked:
        crossing = result.intersections
        verdicts.append(
            Verdict(NO_INTERSECTIONS, "no" if crossing else "yes", "; ".join(crossing[:5]) or "ядро: пересечений нет")
        )
        held = result.floating
        verdicts.append(
            Verdict(HELD, "no" if held else "yes", "висят: " + ", ".join(held[:8]) if held else "ядро: всё держится")
        )
    broken = [p.name for p in result.parts if not p.valid]
    verdicts.append(Verdict(SOUND, "no" if broken else "yes", ", ".join(broken[:8]) or "ядро: все детали корректны"))
    paper = result.paper
    if paper.error:
        verdicts.append(Verdict(DOC_MADE, "no", paper.error))
    elif paper.file:
        lost = paper.not_shown
        found = f"все {paper.positions} позиций отмечены"
        verdicts.append(
            Verdict(DOC_FOUND, "no" if lost else "yes", "не видны: " + "; ".join(lost[:12]) if lost else found)
        )
    return verdicts


async def check(
    call: CallFn,
    contract: Contract,
    result: RunResult,
    looks: list[bytes],
    meta: dict[str, Any],
    probe: ProbeFn | None = None,
    pages: list[bytes] | None = None,
) -> list[Verdict]:
    """The checker's answer to every point of the contract, to the points about the drawings when it is
    given their pages, plus what the kernel and the worker answer themselves. It may measure the model
    for itself first. A point it skipped, or could not be asked about, is "unclear": never silently
    passed."""
    criteria = [*contract.criteria, *(DOC_POINTS if pages else [])]
    numbered = "\n".join(f"{n}. {point}" for n, point in enumerate(criteria, start=1))
    agreed = contract.text() + ("\n\nВсе пункты приёмки по порядку:\n" + numbered if pages else "")
    content: list[dict[str, Any]] = [{"type": "text", "text": "Договор:\n" + agreed}]
    if contract.photo is not None:
        content += [
            {"type": "text", "text": "Фото-образец от человека:"},
            *_images([contract.photo], contract.photo_type),
        ]
    content += [{"type": "text", "text": "Отчёт ядра:\n" + facts(result)}]
    content += [{"type": "text", "text": "Модель спереди слева, спереди справа и сверху:"}, *_images(looks)]
    if pages:
        shown = pages[:MAX_PAGES_SHOWN]
        note = f"Листы документации, {len(shown)} из {len(pages)}:"
        content += [{"type": "text", "text": note}, *_images(shown)]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": CHECKER_PROMPT.format(measures=MAX_MEASURES)},
        {"role": "user", "content": content},
    ]
    answers: dict[int, tuple[Met, str]] = {}
    measured = 0
    empty = 0
    try:
        while not answers:
            can_measure = probe is not None and measured < MAX_MEASURES
            tools = [MEASURE_TOOL, VERDICT_TOOL] if can_measure else [VERDICT_TOOL]
            message = await call(CHECKER_MODEL, messages, tools, meta, CHECKER_TOKENS, MODEL_TIMEOUT_SECONDS)
            calls = message.get("tool_calls") or []
            if not calls:
                break
            messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
            for tool_call in calls:
                raw = tool_call["function"].get("arguments")
                args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
                reply = "принято"
                if tool_call["function"]["name"] == "measure" and probe is not None and can_measure:
                    measured += 1
                    reply = await probe(result.folder, str(args.get("script") or "")) or "скрипт ничего не напечатал"
                elif tool_call["function"]["name"] == "measure":
                    reply = "Измерения закончились. Отвечай verdict по тому, что есть."
                else:
                    for point in args.get("points") or []:
                        number, met = point.get("number"), point.get("met")
                        if isinstance(number, int) and met in ("yes", "no", "unclear"):
                            answers[number] = (met, str(point.get("evidence") or "").strip())
                if tool_call["function"]["name"] == "verdict" and not answers:
                    reply = f"В ответе нет ни одного пункта. Ответь по всем {len(criteria)} пунктам, коротко."
                messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": reply})
            if any(c["function"]["name"] == "measure" for c in calls):
                continue
            if answers or empty >= EMPTY_VERDICTS:
                break  # it answered, or was asked again and still did not: there is no more to wait for
            empty += 1
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("the checker failed: %s", type(exc).__name__)
    verdicts = []
    for number, criterion in enumerate(criteria, start=1):
        met, evidence = answers.get(number, ("unclear", "контролёр не ответил по этому пункту"))
        verdicts.append(Verdict(criterion, met, evidence))
    return [*verdicts, *measured_verdicts(result)]


def _refusal(verdicts: list[Verdict]) -> str:
    lines = ["Контролёр не принял работу. Не подтверждено:"]
    lines += [
        f"- {v.point} — {'не выполнено' if v.met == 'no' else 'не видно'}: {v.evidence}"
        for v in verdicts
        if v.met != "yes"
    ]
    lines.append("Исправь модель через run_model и снова вызови finish. Чего сделать нельзя, назови в unmet.")
    return "\n".join(lines)


async def design(
    call: CallFn,
    contract: Contract,
    run: RunFn,
    meta: dict[str, Any],
    skills: tuple[Skill, ...] | None = None,
    max_rounds: int = MAX_ROUNDS,
    max_reviews: int = MAX_REVIEWS,
    on_round: Callable[[str, RunResult], None] | None = None,
    probe: ProbeFn | None = None,
    pages: PagesFn | None = None,
    review: bool = True,
    start: str = "",
    approved: bool = False,
) -> Outcome:
    """Build what the contract describes and have it checked. Always returns an outcome with the checker's
    report when anything was built, so a result that falls short is shown as such, not hidden or passed.

    `review=False` makes a sketch: the engineer's finish ends the work and nobody checks it yet. `start` is
    a script to begin from: the sketch the person approved (`approved`), or the version being changed."""
    known = skill_library.all_skills() if skills is None else skills
    system = ENGINEER_PROMPT.format(skills=skill_library.index(known) or "навыков пока нет")
    user: list[dict[str, Any]] = [{"type": "text", "text": "Договор:\n" + contract.text()}]
    if start:
        note = FINAL_NOTE if approved else CHANGE_NOTE
        user.append({"type": "text", "text": note.format(script=start)})
    if not review:
        user.append({"type": "text", "text": SKETCH_NOTE})
    if contract.photo is not None:
        user = [
            *_images([contract.photo], contract.photo_type),
            {"type": "text", "text": "Фото-образец от человека."},
            *user,
        ]
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    outcome = Outcome()
    finished = False
    stale: list[int] = []  # messages holding the measurements and pictures of the run before the latest
    while outcome.rounds < max_rounds and not finished:
        try:
            message = await call(ENGINEER_MODEL, messages, ENGINEER_TOOLS, meta, ENGINEER_TOKENS, MODEL_TIMEOUT_SECONDS)
            calls = message.get("tool_calls") or []
            if not calls:
                raise ValueError("the engineer called no tool")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.warning("the engineer failed: %s", type(exc).__name__)
            outcome.note = "модель инженера не ответила"
            break
        messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
        pictures: list[bytes] = []
        sheets: list[bytes] = []
        for tool_call in calls:
            name = tool_call["function"]["name"]
            raw = tool_call["function"].get("arguments")
            args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            reply = "неизвестный инструмент"
            if name == "read_skill":
                body = skill_library.body_of(known, str(args.get("name") or ""))
                reply = body or "Такого навыка нет. Работай от общих принципов."
                if body:
                    outcome.skills_read.append(str(args.get("name")).strip())
            elif name == "see_drawings":
                sheets = pages(outcome.result)[:MAX_PAGES_SHOWN] if pages and outcome.result else []
                reply = f"Листов: {len(sheets)}. Они в следующем сообщении." if sheets else "Листов нет."
            elif name == "run_model":
                outcome.rounds += 1
                script = str(args.get("script") or "")
                result, looks = await run(script)
                if on_round is not None:
                    on_round(script, result)
                if result.ok:
                    outcome.script, outcome.result, outcome.looks = script, result, looks
                    reply, pictures = facts(result), looks
                    # A kitchen's measurements are 15 thousand tokens; five runs of them, resent on every
                    # call, were most of what it cost. Only the latest run describes the model as it is.
                    for index in stale:
                        messages[index] = {**messages[index], "content": OUTDATED}
                    stale = [len(messages)]
                else:
                    reply = f"Скрипт не выполнился: {result.error}"
            elif name == "finish":
                outcome.summary = str(args.get("summary") or "").strip()
                outcome.how_to_make = str(args.get("how_to_make") or "").strip()
                outcome.bom = [row for row in args.get("bom") or [] if isinstance(row, dict) and row.get("item")]
                outcome.fit_for = str(args.get("fit_for") or "").strip()
                outcome.not_fit_for = str(args.get("not_fit_for") or "").strip()
                if outcome.result is None:
                    reply = "Проверять нечего: ни один скрипт не выполнился. Вызови run_model."
                elif not review:
                    outcome.unmet = str(args.get("unmet") or "").strip()
                    finished = True
                    reply = "Эскиз принят к показу."
                else:
                    outcome.unmet = str(args.get("unmet") or "").strip()
                    paper = pages(outcome.result) if pages else None
                    outcome.verdicts = await check(call, contract, outcome.result, outcome.looks, meta, probe, paper)
                    if outcome.accepted or outcome.reviews >= max_reviews:
                        finished = True
                        reply = "Принято." if outcome.accepted else "Проверка закончена."
                    else:
                        outcome.reviews += 1
                        reply = _refusal(outcome.verdicts)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": reply})
        if pictures:
            look = [{"type": "text", "text": "Модель спереди слева, спереди справа и сверху. Сверь с договором."}]
            stale.append(len(messages))
            messages.append({"role": "user", "content": [*look, *_images(pictures)]})
        if sheets:
            seen = [{"type": "text", "text": "Листы документации. Смотри глазами того, кто будет по ним делать."}]
            stale.append(len(messages))
            messages.append({"role": "user", "content": [*seen, *_images(sheets)]})
    if not finished and outcome.result is not None and review:
        # Out of rounds, or the engineer's model fell silent: what exists is still judged, never assumed.
        paper = pages(outcome.result) if pages else None
        outcome.verdicts = await check(call, contract, outcome.result, outcome.looks, meta, probe, paper)
        outcome.note = outcome.note or "инженер не закончил за отведённое число попыток"
    return outcome


async def gateway(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    metadata: dict[str, Any],
    max_tokens: int,
    timeout: float,
    on_cost: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "required",
        "metadata": metadata,
        "max_tokens": max_tokens,
    }
    async with httpx.AsyncClient() as client:
        message: dict[str, Any] = await llm._chat(client, payload, on_cost, timeout)
    return message
