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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from lunagpt.assistant import llm
from lunagpt.cad import skills as skill_library
from lunagpt.cad.jobs import RunResult
from lunagpt.cad.skills import Skill

logger = logging.getLogger("lunagpt.assistant.engineer")

# luna-pro (Claude Opus) would suit the checker better, whose word a person must trust; Luna's gateway
# key has no access to it, and the trial of 2026-12-05 ran on luna-smart.
ENGINEER_MODEL = "luna-smart"
CHECKER_MODEL = "luna-smart"
ENGINEER_TOKENS = 12000
CHECKER_TOKENS = 3000
MODEL_TIMEOUT_SECONDS = 300.0
MAX_ROUNDS = 8  # runs of the model the engineer may spend on one piece
MAX_REVIEWS = 2  # times the checker's refusal goes back to the engineer
MAX_PARTS_SHOWN = 80  # parts listed to a model; the rest are counted

Met = Literal["yes", "no", "unclear"]
# One gateway call: model, messages, tools, metadata, max_tokens, timeout -> the assistant message.
CallFn = Callable[
    [str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], int, float], Awaitable[dict[str, Any]]
]
# Run a model script through the CAD worker: the measurements and the pictures.
RunFn = Callable[[str], Awaitable[tuple[RunResult, list[bytes]]]]


@dataclass(frozen=True)
class Contract:
    """What was agreed with the person: the only thing the result is judged against."""

    title: str
    task: str  # what is to be made, in plain words
    criteria: list[str]  # points that can be checked on the model
    making: str = ""  # how the person will make it: a cutting shop, a 3D printer, a mould
    not_included: list[str] = field(default_factory=list)
    photo: bytes | None = None
    photo_type: str = "image/jpeg"

    def text(self) -> str:
        lines = [f"Изделие: {self.title}", "", self.task]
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
    skills_read: list[str] = field(default_factory=list)
    rounds: int = 0
    reviews: int = 0
    note: str = ""  # why it stopped, when it did not simply finish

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

Как строить:
- Так, как это будут изготавливать: то, что делается отдельной деталью, отдаётся отдельным show. То, что \
отливается или печатается целиком, — одна деталь: слей части через fuse.
- Детали не должны проходить друг сквозь друга: в жизни так не бывает.
- Размеры держи в переменных в начале скрипта.
- Цвет и материал задавай такими, как в договоре: по ним изделие узнают на картинке.

Как работать:
- Вызывай run_model со скриптом. В ответ придут замеры ядра (габариты, размеры и положение деталей, \
пересечения) и картинки модели с трёх сторон. Сверь их с договором по пунктам и исправляй.
- Если задача из области, по которой есть навык, прочитай его через read_skill: там знания ремесла. Навыки \
ничего не запрещают; если навыка нет, работай от общих принципов.
- Когда модель соответствует договору, вызови finish. После этого работу проверит независимый контролёр по \
тем же замерам и картинкам. Что он не примет, вернётся тебе на исправление.
- Пункт, который выполнить не удалось, не прячь: в finish скажи об этом прямо.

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
                    "unmet": {"type": "string", "description": "Что из договора выполнить не удалось и почему"},
                },
                "required": ["summary", "how_to_make", "bom"],
            },
        },
    },
]

CHECKER_PROMPT = """Ты независимый контролёр. Тебе дают договор с пунктами приёмки, замеры геометрического ядра \
и картинки построенной модели с трёх сторон. Того, кто строил, ты не слышал и на слово ему не веришь.

По каждому пункту договора ответь: yes — подтверждается замерами или видно на картинках; no — не выполнено; \
unclear — по тому, что тебе дали, подтвердить нельзя. К каждому ответу дай доказательство: какой замер или что \
именно на картинке.

Правила:
- Замеры ядра — факты. Если число в договоре расходится с замером больше чем на 1 %, или на 2 мм для малых \
размеров, это no.
- Будь строг. «Наверное, есть» — это unclear. То, чего не видно и нет в замерах, не выполнено.
- Если есть фото-образец, сравни с ним то, о чём договорились: состав, пропорции, цвета.
- Судишь только по пунктам договора. Того, что в договор не входит, не требуй.

Ответь вызовом verdict: по одному ответу на каждый пункт, в том же порядке."""

CHECKER_TOOLS = [
    {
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
]
NO_INTERSECTIONS = "Детали не проходят друг сквозь друга"
SOUND = "Геометрия каждой детали цельная и без ошибок"


def facts(result: RunResult) -> str:
    """The kernel's measurements as a model reads them: the same text for the engineer and the checker."""
    parts = [
        {"name": p.name, "size_mm": p.size_mm, "at_mm": p.at_mm, "material": p.material, "color": p.color}
        for p in result.parts[:MAX_PARTS_SHOWN]
    ]
    shown: dict[str, Any] = {
        "overall_mm": result.overall_mm,
        "part_count": len(result.parts),
        "parts": parts,
        "intersections": result.intersections,
        "invalid_parts": [p.name for p in result.parts if not p.valid],
    }
    if len(result.parts) > MAX_PARTS_SHOWN:
        shown["parts_not_listed"] = len(result.parts) - MAX_PARTS_SHOWN
    if not result.pairs_checked:
        shown["intersections"] = "not checked: too many parts"
    return json.dumps(shown, ensure_ascii=False)


def _images(pictures: list[bytes], kind: str = "image/png") -> list[dict[str, Any]]:
    return [
        {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{base64.b64encode(p).decode()}"}}
        for p in pictures
    ]


def measured_verdicts(result: RunResult) -> list[Verdict]:
    """What needs no judgement: the kernel says whether parts collide and whether each is a sound solid.
    These two hold for anything that is to exist physically, whatever it is."""
    verdicts = []
    if result.pairs_checked:
        crossing = result.intersections
        verdicts.append(
            Verdict(NO_INTERSECTIONS, "no" if crossing else "yes", "; ".join(crossing[:5]) or "ядро: пересечений нет")
        )
    broken = [p.name for p in result.parts if not p.valid]
    verdicts.append(Verdict(SOUND, "no" if broken else "yes", ", ".join(broken[:8]) or "ядро: все детали корректны"))
    return verdicts


async def check(
    call: CallFn, contract: Contract, result: RunResult, looks: list[bytes], meta: dict[str, Any]
) -> list[Verdict]:
    """The checker's answer to every point of the contract, plus the two the kernel answers itself. A point
    the checker skipped, or could not be asked about, is "unclear": never silently passed."""
    content: list[dict[str, Any]] = [{"type": "text", "text": "Договор:\n" + contract.text()}]
    if contract.photo is not None:
        content += [
            {"type": "text", "text": "Фото-образец от человека:"},
            *_images([contract.photo], contract.photo_type),
        ]
    content += [{"type": "text", "text": "Замеры ядра:\n" + facts(result)}]
    content += [{"type": "text", "text": "Модель спереди слева, спереди справа и сверху:"}, *_images(looks)]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": CHECKER_PROMPT},
        {"role": "user", "content": content},
    ]
    answers: dict[int, tuple[Met, str]] = {}
    try:
        message = await call(CHECKER_MODEL, messages, CHECKER_TOOLS, meta, CHECKER_TOKENS, MODEL_TIMEOUT_SECONDS)
        for tool_call in message.get("tool_calls") or []:
            raw = tool_call["function"].get("arguments")
            args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            for point in args.get("points") or []:
                number, met = point.get("number"), point.get("met")
                if isinstance(number, int) and met in ("yes", "no", "unclear"):
                    answers[number] = (met, str(point.get("evidence") or "").strip())
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("the checker failed: %s", type(exc).__name__)
    verdicts = []
    for number, criterion in enumerate(contract.criteria, start=1):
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
    on_round: Callable[[int, RunResult], None] | None = None,
) -> Outcome:
    """Build what the contract describes and have it checked. Always returns an outcome with the checker's
    report when anything was built, so a result that falls short is shown as such, not hidden or passed."""
    known = skill_library.all_skills() if skills is None else skills
    system = ENGINEER_PROMPT.format(skills=skill_library.index(known) or "навыков пока нет")
    user: list[dict[str, Any]] = [{"type": "text", "text": "Договор:\n" + contract.text()}]
    if contract.photo is not None:
        user = [
            *_images([contract.photo], contract.photo_type),
            {"type": "text", "text": "Фото-образец от человека."},
            *user,
        ]
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    outcome = Outcome()
    finished = False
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
            elif name == "run_model":
                outcome.rounds += 1
                script = str(args.get("script") or "")
                result, looks = await run(script)
                if on_round is not None:
                    on_round(outcome.rounds, result)
                if result.ok:
                    outcome.script, outcome.result, outcome.looks = script, result, looks
                    reply, pictures = facts(result), looks
                else:
                    reply = f"Скрипт не выполнился: {result.error}"
            elif name == "finish":
                outcome.summary = str(args.get("summary") or "").strip()
                outcome.how_to_make = str(args.get("how_to_make") or "").strip()
                outcome.bom = [row for row in args.get("bom") or [] if isinstance(row, dict) and row.get("item")]
                if outcome.result is None:
                    reply = "Проверять нечего: ни один скрипт не выполнился. Вызови run_model."
                else:
                    outcome.verdicts = await check(call, contract, outcome.result, outcome.looks, meta)
                    if outcome.accepted or outcome.reviews >= max_reviews:
                        finished = True
                        reply = "Принято." if outcome.accepted else "Проверка закончена."
                    else:
                        outcome.reviews += 1
                        reply = _refusal(outcome.verdicts)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": reply})
        if pictures:
            look = [{"type": "text", "text": "Модель спереди слева, спереди справа и сверху. Сверь с договором."}]
            messages.append({"role": "user", "content": [*look, *_images(pictures)]})
    if not finished and outcome.result is not None:
        # Out of rounds, or the engineer's model fell silent: what exists is still judged, never assumed.
        outcome.verdicts = await check(call, contract, outcome.result, outcome.looks, meta)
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
