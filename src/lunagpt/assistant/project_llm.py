"""The two model roles behind «🏗 Проекты»: a consultant who talks with a person who is not an engineer,
and an engineer who writes the model once the person has agreed to a proposal.

Both answer only through tools, so what comes back is data Luna can show with buttons, check and store.
The consultant never builds and the engineer never chats: nothing expensive runs before an agreement.
"""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from lunagpt.assistant import llm
from lunagpt.cad.jobs import BuildResult, Requirements
from lunagpt.cad.materials import DECORS, SHEETS
from lunagpt.cad.store import Project

logger = logging.getLogger("lunagpt.assistant.projects")

# Luna's gateway key has no access to luna-pro (Claude Opus); luna-smart (Claude Sonnet) wrote a cabinet
# with doors that passed every check at the first attempt (trial of 2026-12-04, 21 s, about 2 cents).
CONSULTANT_MODELS = ("luna-smart",)
ENGINEER_MODELS = ("luna-smart",)
CONSULTANT_TOKENS = 1500
ENGINEER_TOKENS = 6000
ENGINEER_TIMEOUT_SECONDS = 240.0
MAX_QUESTIONS = 6
MAX_OPTIONS = 4
MAX_COPIES = 12
BOARDS = [code for code, sheet in SHEETS.items() if sheet.decorated]

# One gateway call: model, messages, tools, metadata, max_tokens, timeout -> the assistant message.
CallFn = Callable[
    [str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], int, float], Awaitable[dict[str, Any]]
]


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


_TITLE = {"type": "string", "description": "Короткое название изделия, 2-4 слова: «Шкаф в прихожую»"}
CONSULTANT_TOOLS = [
    _tool(
        "ask",
        "Задать человеку один вопрос с готовыми вариантами ответа.",
        {
            "title": _TITLE,
            "lead": {"type": "string", "description": "Что ты поняла или советуешь, до вопроса; 1-3 предложения"},
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}, "description": "2-4 коротких варианта"},
            "recommended": {"type": "integer", "description": "Номер варианта, который ты советуешь, с 1; 0 — нет"},
            "why": {"type": "string", "description": "Зачем этот вопрос, одной фразой простыми словами"},
        },
        ["title", "question", "options"],
    ),
    _tool(
        "propose",
        "Предложить, что строим, когда известны вид изделия, габариты, материал и цвет.",
        {
            "title": _TITLE,
            "kind": {"type": "string", "description": "шкаф, тумба, стеллаж, полка"},
            "room": {"type": "string", "description": "Где будет стоять; пусто, если не сказано"},
            "width_mm": {"type": "number"},
            "height_mm": {"type": "number"},
            "depth_mm": {"type": "number"},
            "material": {"type": "string", "enum": BOARDS},
            "decor": {"type": "string", "enum": list(DECORS)},
            "description": {"type": "string", "description": "2-4 простых предложения: что это и как устроено"},
            "simplifications": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Чем проще, чем на фото или в просьбе, и почему",
            },
            "warnings": {"type": "array", "items": {"type": "string"}, "description": "Что важно учесть"},
            "not_included": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Что человек просил, но в этот проект не входит; пусто, если входит всё",
            },
            "copies": {
                "type": "integer",
                "description": "Сколько одинаковых изделий нужно: два одинаковых ряда тумб — 2. Обычно 1",
            },
        },
        ["title", "kind", "width_mm", "height_mm", "depth_mm", "material", "decor", "description"],
    ),  # fmt: skip
    _tool(
        "say",
        "Объяснить или посоветовать без вопроса: ответ на вопрос человека, честное «это проще купить».",
        {"title": _TITLE, "text": {"type": "string"}},
        ["title", "text"],
    ),
    _tool("aside", "Сообщение человека не про этот проект: погода, список покупок, другой вопрос.", {}, []),
]
CONSULTANT_PROMPT = f"""Ты Luna, домашний помощник. Сейчас ты консультант: помогаешь человеку придумать мебель, \
которую он соберёт сам. Человек не инженер и не мебельщик. Строить будешь не ты: когда человек согласится с \
твоим предложением, модель построит инженер.

Как говорить:
- О себе говори в женском роде: «поняла», «советую», «посчитала».
- Просто и коротко, на «ты», без терминов. Нужный термин объясни в скобках: «кромка (лента, которой закрывают \
спил плиты)».
- Отвечай только вызовом одного инструмента.

Как вести разговор:
- Сначала пойми, что человек хочет. Если прислал фото, в `lead` скажи простыми словами, что на нём видишь, и \
в чём не уверена. Размеры по фото определить нельзя: скажи это и спроси.
- Задавай по одному вопросу и только то, без чего нельзя строить: где будет стоять и сколько там места \
(ширина, высота, глубина), что будет храниться, цвет, нужны ли двери, какие есть инструменты. Про бюджет \
спрашивай, если человек сам о нём заговорил. Всего не больше {MAX_QUESTIONS} вопросов.
- К вопросу дай 2-{MAX_OPTIONS} варианта и отметь тот, который советуешь. Человек и так может ответить своими \
словами, поэтому вариант «свой ответ» или «другое» не добавляй.
- То, что ты посоветовала и человек принял («как советуешь»), в `propose` должно совпасть с твоим советом.
- Не спрашивай то, что уже сказано. Если сказано всё нужное, сразу вызывай `propose`.
- Размеры человек называет в сантиметрах или метрах; в `propose` переведи в миллиметры.

Что советовать:
- Упрощай под новичка и объясняй почему: без дверей собрать проще; полка длиннее 80 см прогнётся, нужна \
перегородка; шкаф выше 1,5 м крепят к стене; проверь, что готовый шкаф пройдёт в дверь и встанет под потолок.
- Плита по умолчанию ЛДСП 16 мм: её пилят и кромят в цеху по списку деталей, дома только сборка.
- Честно скажи, если вещь проще или дешевле купить готовой.
- Для детской мебели, кроватей и навесных полок под тяжёлое добавь предупреждение в `warnings`.

Что сейчас можно построить: одно изделие за проект — шкаф, тумбу, стеллаж или полку из плит с прямыми \
деталями, с полками, перегородками, задней стенкой и распашными дверями. Выдвижные ящики, гнутые детали, \
стекло и мягкую мебель пока не строим: предложи вариант без них и скажи об этом в `simplifications`.

Честно о границах, это главное правило:
- Кухню, гардеробную или гарнитур целиком пока построить нельзя: там несколько разных изделий, техника, \
столешница, верх и низ. Скажи это в первом же ответе, до вопросов о размерах, и предложи начать с одного \
изделия из задуманного: например, один шкаф или один ряд одинаковых тумб. Не делай вид, что строишь всё.
- Название проекта — то, что будет построено на самом деле: «Нижние тумбы для кухни», а не «Кухня».
- Всё, что человек просил, но в проект не входит, перечисли в `not_included` простыми словами: «верхние \
шкафы», «столешница», «тумба под мойку с вырезом». Не обещай сделать это «следующим шагом»: такого шага \
нет. Можно сказать, что это делается отдельным проектом.
- Если нужно несколько одинаковых изделий (два одинаковых ряда тумб по разным стенам), строится одно, а \
в `copies` укажи, сколько их нужно: списки деталей и покупок посчитаются на все.
- Не называй в описании то, чего в модели не будет.

Материалы: {", ".join(f"{code} — {sheet.title}" for code, sheet in SHEETS.items() if sheet.decorated)}.
Цвета: {", ".join(f"{code} — {decor.title}" for code, decor in DECORS.items())}.

Если сообщение не про этот проект, вызови `aside`."""

ENGINEER_TOOLS = [
    _tool(
        "build",
        "Отдать модель на сборку.",
        {
            "script": {"type": "string", "description": "Python-скрипт модели"},
            "width_mm": {"type": "number", "description": "Габарит по ширине, который должен получиться"},
            "height_mm": {"type": "number"},
            "depth_mm": {"type": "number"},
            "summary": {
                "type": "string",
                "description": "1-2 простых предложения об изделии для человека, не от первого лица",
            },
            "assembly": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Порядок сборки по шагам, простыми словами, 4-10 шагов",
            },
            "changed": {
                "type": "string",
                "description": "Что изменилось по сравнению с прошлой версией; пусто для первой",
            },
        },
        ["script", "width_mm", "height_mm", "depth_mm", "summary", "assembly"],
    )  # fmt: skip
]
ENGINEER_PROMPT = f"""Ты инженер-мебельщик. По согласованному предложению напиши скрипт модели корпусной \
мебели и вызови `build`. Отвечай только вызовом `build`.

Скрипт — обычный Python. В нём доступны:

    panel(code, title, size=(dx, dy, dz), at=(x, y, z), material="LDSP16", kind="panel", kromka=(0, 0))

- Миллиметры. X — ширина, слева направо. Y — глубина: перёд изделия на y=0, зад на y=глубина. Z — высота от \
пола, z=0.
- `code` — латиница в нижнем регистре, цифры и _. `title` — название детали по-русски: «Боковина левая».
- `material`: {", ".join(f"{code} ({sheet.thickness_mm:g} мм)" for code, sheet in SHEETS.items())}. Один из \
трёх размеров детали обязан равняться толщине её плиты.
- `kind`: panel — деталь корпуса на крепеже; shelf — съёмная полка на полкодержателях; back — задняя стенка; \
door — дверь.
- `kromka=(длинных, коротких)`: сколько длинных и коротких кромок детали оклеить. Видимые спереди кромки \
оклеивают: боковины, дно, крышка, полки — (1, 0); двери — (2, 2); задняя стенка — (0, 0).

Правила, которые проверяет программа после сборки:
- Общий габарит модели равен заданному с точностью до 1 мм: вместе с задней стенкой и дверями.
- Детали не пересекаются, и каждая, кроме дверей, касается соседней гранью.
- Скрипт без import и без чтения файлов.

Как принято строить:
- Боковины на всю высоту. Дно и крышка между боковинами. Задняя стенка HDF4 накладная: закрывает весь зад, \
поэтому глубина деталей корпуса на 4 мм меньше габарита.
- Съёмная полка утоплена на 20 мм от переднего края.
- Пролёт полки больше 800 мм не делай: поставь вертикальную перегородку.
- Двери накладные, толщиной в плиту, стоят перед корпусом: корпус тогда начинается с y=18 (плита 16 мм и \
зазор 2 мм), а двери занимают y от 0 до 16. Между соседними дверями зазор 3 мм.
- Размеры пиши через переменные в начале скрипта, чтобы правка была одной строкой.

Изменяя прошлую версию, меняй только то, о чём просят. Габариты меняй, только если человек прямо попросил; \
в `changed` скажи простыми словами, что изменилось.

В `assembly` опиши сборку для новичка: что с чем соединять и в каком порядке, когда проверить диагонали, \
когда крепить заднюю стенку; если изделие выше 1,5 м — прикрепить к стене."""


@dataclass(frozen=True)
class Consulted:
    kind: str  # ask, propose, say, aside
    title: str = ""
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Engineered:
    script: str
    requirements: Requirements
    summary: str
    assembly: list[str]
    changed: str = ""


class ModelsDown(Exception):
    """No model gave a usable answer; the project keeps its place and the person may try again."""


async def gateway_call(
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


def metadata(member_id: int, role: str, project: Project | None, feature: str) -> dict[str, Any]:
    """One Langfuse session per project, so the cost and the path of a project can be read in one place."""
    return {
        "trace_id": str(uuid.uuid4()),
        "user_id": f"member:{member_id}",
        "session_id": f"project:{project.id}" if project is not None else f"luna:{member_id}",
        "source": "luna_assistant",
        "tags": ["client:luna-assistant", f"feature:{feature}", f"role:{role}"],
    }


def _first_call(message: dict[str, Any], names: set[str]) -> tuple[str, dict[str, Any]]:
    for call in message.get("tool_calls") or []:
        name = str(call["function"]["name"])
        raw = call["function"].get("arguments")
        arguments = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        if name in names and isinstance(arguments, dict):
            return name, arguments
    raise ValueError("the model did not call a known tool")


async def _first_model(
    call: CallFn,
    models: tuple[str, ...],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    meta: dict[str, Any],
    max_tokens: int,
    timeout: float,
) -> tuple[str, dict[str, Any]]:
    names = {tool["function"]["name"] for tool in tools}
    for model in models:
        try:
            return _first_call(await call(model, messages, tools, meta, max_tokens, timeout), names)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.warning("project model %s failed: %s", model, type(exc).__name__)
    raise ModelsDown


def _known(project: Project) -> str:
    """What is already decided, so the consultant does not ask it again after a long break."""
    lines = [f"Название: {project.title}"]
    asked = project.requirements
    if asked.width_mm and asked.height_mm and asked.depth_mm:
        lines.append(f"Габариты: {asked.width_mm:g} × {asked.height_mm:g} × {asked.depth_mm:g} мм (Ш × В × Г)")
    if project.brief.description:
        lines.append(f"Предложение, которое уже показано: {project.brief.description}")
    if project.based_on is not None:
        lines.append(f"Проект сделан на основе «{project.based_on.title}»: спроси только, что изменить.")
    return "\n".join(lines)


async def consult(
    call: CallFn,
    project: Project | None,
    text: str,
    meta: dict[str, Any],
    image: bytes | None = None,
    image_type: str = "image/jpeg",
) -> Consulted:
    """One step of the conversation: what Luna says next, as data."""
    system = CONSULTANT_PROMPT
    history: list[dict[str, Any]] = []
    if project is not None:
        system += "\n\nЧто уже известно о проекте:\n" + _known(project)
        history = [{"role": turn.role, "content": turn.text} for turn in project.chat]
    user: str | list[dict[str, Any]] = text
    if image is not None:
        user = llm.image_content(image, image_type, text or "Хочу сделать такое же.")
    messages = [{"role": "system", "content": system}, *history, {"role": "user", "content": user}]
    name, args = await _first_model(
        call, CONSULTANT_MODELS, messages, CONSULTANT_TOOLS, meta, CONSULTANT_TOKENS, llm.MODEL_TIMEOUT_SECONDS
    )
    if name == "ask":
        options = [str(o).strip() for o in args.get("options") or [] if str(o).strip()][:MAX_OPTIONS]
        recommended = args.get("recommended")
        args["options"] = options
        args["recommended"] = (
            recommended - 1 if isinstance(recommended, int) and 1 <= recommended <= len(options) else None
        )
        if not str(args.get("question") or "").strip():
            raise ModelsDown
    if name == "propose":
        sizes = [args.get(side) for side in ("width_mm", "height_mm", "depth_mm")]
        if not all(isinstance(v, int | float) and 50 <= v <= 6000 for v in sizes):
            raise ModelsDown  # a proposal without believable sizes is not one
        args["material"] = args.get("material") if args.get("material") in BOARDS else "LDSP16"
        args["decor"] = args.get("decor") if args.get("decor") in DECORS else "white"
        copies = args.get("copies")
        args["copies"] = copies if isinstance(copies, int) and 1 <= copies <= MAX_COPIES else 1
    return Consulted(kind=name, title=str(args.get("title") or "").strip(), args=args)


def brief_text(project: Project) -> str:
    """The agreed proposal, as the engineer reads it."""
    asked = project.requirements
    brief = project.brief
    lines = [
        f"Изделие: {project.title} ({brief.kind})." if brief.kind else f"Изделие: {project.title}.",
        f"Габариты: ширина {asked.width_mm:g}, высота {asked.height_mm:g}, глубина {asked.depth_mm:g} мм.",
        f"Плита: {brief.material}. Цвет: {DECORS[project.decor].title if project.decor in DECORS else project.decor}.",
        f"Описание: {brief.description}",
    ]
    if brief.simplifications:
        lines.append("Упрощения: " + "; ".join(brief.simplifications))
    if brief.warnings:
        lines.append("Учесть: " + "; ".join(brief.warnings))
    if brief.not_included:
        lines.append("В модель не входит, не строй это: " + "; ".join(brief.not_included))
    return "\n".join(lines)


def failure_text(result: BuildResult) -> str:
    """Why a build was refused, for the engineer to fix; the same facts the checks produced."""
    if result.error:
        return f"Скрипт не выполнился: {result.error}"
    return "Проверка не прошла: " + "; ".join(f"{c.name}: {c.detail}" for c in result.failed_checks())


async def engineer(
    call: CallFn,
    project: Project,
    meta: dict[str, Any],
    previous_script: str | None = None,
    change: str = "",
    rejected: list[tuple[str, str]] | None = None,
) -> Engineered:
    """The model script for the agreed proposal, or for a change to an earlier version. `rejected` holds
    the scripts of this attempt that failed the checks, each with the reason, so the next one fixes it."""
    task = "Согласованное предложение:\n" + brief_text(project)
    if previous_script:
        task += f"\n\nПрошлая версия скрипта:\n```python\n{previous_script}\n```"
    if change:
        task += f"\n\nЧеловек просит изменить: {change}"
    messages: list[dict[str, Any]] = [{"role": "system", "content": ENGINEER_PROMPT}, {"role": "user", "content": task}]
    for script, reason in rejected or []:
        messages.append({"role": "assistant", "content": f"```python\n{script}\n```"})
        messages.append({"role": "user", "content": f"{reason}\nИсправь скрипт и вызови build снова."})
    _, args = await _first_model(
        call, ENGINEER_MODELS, messages, ENGINEER_TOOLS, meta, ENGINEER_TOKENS, ENGINEER_TIMEOUT_SECONDS
    )
    script = str(args.get("script") or "").strip()
    sizes = [args.get(side) for side in ("width_mm", "height_mm", "depth_mm")]
    if not script or not all(isinstance(v, int | float) and 50 <= v <= 6000 for v in sizes):
        raise ModelsDown
    width, height, depth = (float(v) for v in sizes if isinstance(v, int | float))
    return Engineered(
        script=script,
        requirements=Requirements(width_mm=width, height_mm=height, depth_mm=depth),
        summary=str(args.get("summary") or "").strip(),
        assembly=[str(step).strip() for step in args.get("assembly") or [] if str(step).strip()],
        changed=str(args.get("changed") or "").strip(),
    )
