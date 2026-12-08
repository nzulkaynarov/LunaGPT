"""«🏗 Проекты»: anything a person wants to make that the ready schemes do not cover: a desk, a bed, a
bench, a planter. Nothing is refused for being outside a list.

The way is the same every time: Luna reads the photo and the words, asks what she cannot see (sizes most
of all), and says back the engineer's plan; on «✅ Делаем» the engineer builds a quick sketch, the model
measured by the CAD kernel and pictured; on «✅ Делаем» under the sketch it is brought to the final: an
independent checker goes through the plan point by point, and the drawings, the passport and the cut list
are made. A change at any step goes back through the plan, so what is checked is always what was agreed.

What is not drawn and cut (upholstery, electrics, appliances) is answered as advice, never as "no".
The engineer and the checker are in lunagpt.assistant.engineer; this module is the conversation.
"""

import contextlib
import json
import logging
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender

from lunagpt.assistant import engineer, llm, model_files, project_llm
from lunagpt.assistant.engineer import Contract, Outcome
from lunagpt.assistant.project_card import Card, fit, sizes_line
from lunagpt.assistant.project_llm import CallFn
from lunagpt.assistant.telegram import edit_screen, remove_menu, send_long, send_prompt
from lunagpt.cad import jobs, naming, runner, sizes, store
from lunagpt.cad.jobs import RunResult
from lunagpt.cad.materials import DECORS, SHEETS
from lunagpt.cad.store import BasedOn, Job, Project, Question
from lunagpt.models import AssistantMember

logger = logging.getLogger("lunagpt.assistant.maker")

PREFIX = "mk"  # "pm" belongs to the people money buttons
LIST = "pj:l:a:0"  # back to the projects list, which project_desk draws
REMOVE = "pj:del:{number}"  # delete a draft, which project_desk asks about and does
NEW = "pz:new"  # the first screen of a new piece, which piece_desk draws
PLANNER_MODEL = "luna-smart"
PLANNER_TOKENS = 3000
PLANNER_TIMEOUT_SECONDS = 120.0
WAIT_IDLE_SECONDS = 30 * 60  # a question left unanswered this long: the next message is an ordinary one
TAP_REPEAT_SECONDS = 3.0
MAX_OPTIONS = 4
CAPTION_LIMIT = 1024
UNMET_CHARS = 240
SIZE_LIMITS = (20.0, 12000.0)  # mm: a planter's wall to a wall of furniture
VERSION_FILES = (
    "passport.pdf", "cut.csv", "show.png", "show_open.png", "drawings.pdf", "drawing.json", "look_1.png",
    "look_2.png", "look_3.png", *model_files.NAMES,
)  # fmt: skip
CARD_CODES = {"pdf", "dwg", "cut", "3d", "f3"}  # buttons of cards sent before the shared card: it answers them
CountFn = Callable[[int, str, float], Awaitable[None]]
CallerFn = Callable[[list[float]], CallFn]
MayAskFn = Callable[[AssistantMember], Awaitable[bool]]
MemberFn = Callable[[int], Awaitable[AssistantMember | None]]  # who a Telegram id is, after a restart
RunFn = Callable[..., Awaitable[tuple[RunResult, list[bytes]]]]

THINKING = "🤔 Думаю…"
PLAN_HEAD = "📋 План: {title}"
TO_SKETCH = "Если так, сделаю эскиз: модель с размерами, 1–2 минуты."
SKETCHING = "🛠 Строю эскиз «{title}». Обычно 1–2 минуты, пришлю сюда."
FINISHING = "🔧 Довожу «{title}»: проверка по пунктам плана, чертежи, паспорт и распил. Обычно 3–8 минут, пришлю сюда."
SKETCH_HEAD = "📐 Эскиз «{title}», версия {version}"
TO_FINAL = "Если так, доведу до готового: проверка по пунктам, чертежи, паспорт, распил. Обычно 3–8 минут."
FINAL_HEAD = "✅ «{title}» готов"
PARTIAL_HEAD = "⚠️ «{title}»: документы готовы, но проверка подтвердила не всё"
NO_PASSPORT = "⚠️ Паспорт для людей в этот раз не собрался. Чертежи, распил и 3D-модель есть."
COPIED = "🧬 «{title}» — новый проект на основе «{source}», оригинал не трону. Вот его план: поправь, что нужно."
CHANGE_PROMPT = "✏️ Напиши, что поменять, ответом на это сообщение: «шире, 140 см», «без ящиков», «белый»."
ANSWER_HINT = "Выбери вариант или ответь своими словами."
MODELS_DOWN = "😿 Модели сейчас недоступны. Попробуй ещё раз чуть позже: всё сказанное сохранено."
NOT_STARTED = "😿 Модели сейчас недоступны, и вещь я начать не смогла. Попробуй ещё раз чуть позже."
AS_IT_WAS = "↩️ Оставила «{title}» как было."
TELL = "Расскажи, что сделать."
AWAY = "⚠️ Служба, которая строит модели, сейчас не отвечает. Всё сохранено: нажми «🔁 Ещё раз», когда она вернётся."
FAILED = "😿 Не получилось: {why}. Всё сохранено, можно попробовать ещё раз или поменять план."
INTERRUPTED = "⚠️ Работа над «{title}» прервалась: Luna перезапускалась. Всё сохранено, нажми «🔁 Ещё раз»."
RESUMED = "🔄 Luna перезапускалась, продолжаю с того места, где остановилась.\n\n"
MAX_RESUMES = 1  # times a build cut off by a restart goes on by itself; cut off again, it is given back
BUSY = "⏳ «{title}» ещё строится. Пришлю, как будет готово."
STALE = "Эта кнопка уже не действует. Вот проект сейчас."
NOT_YOURS = "Этот проект не найден среди твоих."

PLANNER_TOOLS = [
    project_llm._tool(
        "ask",
        "Задать человеку один вопрос с готовыми вариантами ответа.",
        {
            "title": {"type": "string", "description": "Что делаем, 2-4 слова: «Письменный стол»"},
            "lead": {"type": "string", "description": "Что поняла по фото и словам, 1-2 коротких предложения"},
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}, "description": "2-4 коротких варианта"},
            "recommended": {"type": "integer", "description": "Номер варианта, который советуешь, с 1; 0 — нет"},
        },
        ["title", "question", "options"],
    ),
    project_llm._tool(
        "plan",
        "План инженера: что будет построено. Вызывай, когда известно всё нужное.",
        {
            "title": {"type": "string", "description": "Что делаем, 2-4 слова"},
            "what": {"type": "string", "description": "Что это и как устроено, 1-3 простых предложения"},
            "width_mm": {"type": "number", "description": "Габарит слева направо"},
            "depth_mm": {"type": "number", "description": "Габарит спереди назад"},
            "height_mm": {"type": "number", "description": "Габарит от пола вверх"},
            "materials": {"type": "string", "description": "Из чего, словами продавца: «мебельный щит дуб 18 мм»"},
            "making": {"type": "string", "description": "Как будут делать: «распил в цеху, сборка дома»"},
            "purpose": {"type": "string", "description": "Для чего вещь, как ею будут пользоваться"},
            "points": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Что проверить на модели, кроме габаритов: число и место деталей, высоты, "
                "зазоры, форма, цвет. Каждый пункт можно подтвердить замером или на картинке",
            },
            "not_included": {"type": "array", "items": {"type": "string"}, "description": "Что не входит"},
            "warnings": {"type": "array", "items": {"type": "string"}, "description": "Что важно знать, коротко"},
        },
        ["title", "what", "width_mm", "depth_mm", "height_mm", "materials", "making", "purpose", "points"],
    ),
    project_llm._tool(
        "advise",
        "Ответить советом, когда чертить и пилить тут нечего: ткань и поролон, электрика, техника, ремонт.",
        {"title": {"type": "string"}, "text": {"type": "string", "description": "Совет, 2-6 коротких строк"}},
        ["title", "text"],
    ),
    project_llm._tool("aside", "Сообщение не про эту вещь: другой вопрос, погода, список покупок.", {}, []),
]
PLANNER_PROMPT = """Ты Luna, домашний помощник, сейчас — инженер-конструктор. Человек хочет сделать вещь своими \
руками или заказать мастеру и прислал фото или описание. Твоя работа — понять, что нужно, и составить план, \
по которому инженер построит 3D-модель, а потом выпустит чертежи, паспорт и список деталей.

Что можно сделать: всё, что делают из плиты, фанеры, мебельного щита, доски и бруса, металла и профильной \
трубы, бетона, пластика на 3D-принтере: столы, кровати, скамьи, полки, стеллажи, шкафы, кашпо, кронштейны, \
домики, подставки. Не отказывай из-за того, что вещь необычная. Если в вещи есть то, что не чертят и не \
пилят (обивка, матрас, электрика, стекло на заказ), строй остальное, а это назови в not_included. Только \
когда строить нечего совсем — ремонт, техника, ткань, — ответь советом через advise.

Как говорить:
- О себе в женском роде: «поняла», «советую». На «ты», коротко, простыми словами, без терминов.
- Отвечай только вызовом одного инструмента.

Как вести разговор:
- По фото скажи в lead, что видишь, одной фразой. Размеров на фото нет: их спрашивай, если человек не назвал.
- Один вопрос за раз, 2-4 варианта ответа, отметь тот, что советуешь. Для размеров давай обычные \
размеры такой вещи по нормам: «120 × 60 × 75 см — обычный письменный». Человек может ответить своими словами.
- Всего не больше трёх вопросов. Не спрашивай то, что уже сказано или видно на фото. Чего не знаешь и \
человек не сказал, реши сама по нормам и здравому смыслу и скажи это в плане.
- «На твоё усмотрение», «как советуешь» — реши сама.
- Размеры переводи в миллиметры. Ширина — слева направо, глубина — спереди назад, высота — от пола.

План:
- Строй то, что просят, целиком: обе стороны проходной кухни, все стены, весь гарнитур, все вещи комплекта. \
Не урезай задачу, не предлагай «начать с части» и не откладывай остальное «на потом»: инженер строит и \
большие вещи. В not_included — только то, что не чертят и не пилят (техника, мойка, электрика, обивка).
- Габариты плана — общие, всего, что строишь: у проходной кухни ширина — длина рядов, глубина — от стены \
до стены.
- what — что будет построено, а не что на фото; если отличается от фото, скажи чем.
- points — то, по чему примут модель, кроме габаритов: сколько ящиков и где, высота сиденья, место для \
коленей, шаг реек, форма ножек, цвет. Каждый пункт должен проверяться замером на модели или на картинке. \
Не пиши в points общих слов вроде «удобно» и «красиво». Текстуру, фактуру и блеск на модели не проверить: \
о внешнем виде пиши только цвет.
- Инженер строит и контролёр принимает только по points. Всё, что ты решила о составе вещи, — где ящики, \
где двери и полки, модуль под мойку и под плиту, сколько секций, — пиши в points по каждой части: «в правом \
ряду модуль 600 мм с тремя ящиками», а не «ящики и двери вперемешку». Чего нет в points, того в модели не будет.
- warnings — только предупреждения человеку: прочность, крепление к стене, что сверить на месте. Не обещай \
в warnings и в what того, чего нет в points.
- Части плана не занимают одно место: сумма модулей равна длине ряда, а то, что стоит одно над другим, не \
перекрывается по высоте — антресоль над высоким шкафом начинается выше его верха.
- Нормы бери настоящие: высота письменного стола 720-760 мм, сиденья 420-460 мм, место для коленей \
не меньше 600 мм по высоте. Если вещь несёт людей (кровать, скамья, стеллаж до потолка), в warnings \
скажи, что расчёта прочности нет и что крепить к стене.
- Если человек просит поменять готовый план, верни весь план заново с изменением.

Если сообщение не про эту вещь, вызови aside."""


@dataclass
class Waiting:
    """A typed answer Luna waits for: to her question, or what to change; and the prompt to take away."""

    project: int
    what: str  # "answer" or "change"
    at: float
    prompt: int | None = None


def _button(text: str, *parts: object) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=":".join([PREFIX, *map(str, parts)]))


def _keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _list() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="← Проекты", callback_data=LIST)


def _strings(value: Any) -> list[str]:
    return [str(item).strip() for item in value if str(item).strip()] if isinstance(value, list) else []


def plan_of(args: dict[str, Any]) -> dict[str, Any]:
    """A planner's plan, checked: believable sizes and the rest as plain strings. ValueError otherwise."""
    sizes = [args.get(key) for key in ("width_mm", "depth_mm", "height_mm")]
    low, high = SIZE_LIMITS
    if not all(isinstance(v, int | float) and low <= v <= high for v in sizes):
        raise ValueError("a plan without believable sizes")
    return {
        "title": str(args.get("title") or "").strip()[:60] or "Новая вещь",
        "what": str(args.get("what") or "").strip(),
        "width_mm": float(sizes[0]),  # type: ignore[arg-type]
        "depth_mm": float(sizes[1]),  # type: ignore[arg-type]
        "height_mm": float(sizes[2]),  # type: ignore[arg-type]
        "materials": str(args.get("materials") or "").strip(),
        "making": str(args.get("making") or "").strip(),
        "purpose": str(args.get("purpose") or "").strip(),
        "points": _strings(args.get("points"))[:12],
        "not_included": _strings(args.get("not_included"))[:8],
        "warnings": _strings(args.get("warnings"))[:6],
    }


def contract_of(plan: dict[str, Any], picture: bytes | None = None, picture_type: str = "image/jpeg") -> Contract:
    """The plan as the engineer and the checker read it: the sizes are the first point."""
    size = (
        f"Габариты {plan['width_mm']:g} × {plan['depth_mm']:g} × {plan['height_mm']:g} мм "
        "(ширина по X × глубина по Y × высота по Z)"
    )
    task = plan["what"] + (f"\n\nИз чего: {plan['materials']}" if plan["materials"] else "")
    return Contract(
        title=plan["title"],
        task=task,
        criteria=[size, *plan["points"]],
        purpose=plan["purpose"],
        making=plan["making"],
        not_included=plan["not_included"],
        photo=picture,
        photo_type=picture_type,
    )


def plan_card(plan: dict[str, Any]) -> str:
    lines = [PLAN_HEAD.format(title=plan["title"]), "", plan["what"], "", f"Размер: {sizes_line(plan)}"]
    if plan["materials"]:
        lines.append(f"Из чего: {plan['materials']}")
    if plan["not_included"]:
        lines.append("Не входит: " + "; ".join(plan["not_included"]))
    if plan["warnings"]:
        lines += ["", *(f"⚠️ {line}" for line in plan["warnings"])]
    lines += ["", TO_SKETCH]
    return "\n".join(lines)


def steps_of(text: str) -> list[str]:
    """The engineer's «how to make» as steps: one a line, or numbered in a row within a line. A kitchen's
    six steps written as «1. … 2. … 3. …» came out in the passport as one step (2026-12-08)."""
    out: list[str] = []
    for line in (raw.strip() for raw in text.splitlines()):
        cuts: list[int] = []
        at = 0
        while (found := re.compile(rf"(?:^|\s){len(cuts) + 1}[.)]\s").search(line, at)) is not None:
            cuts.append(found.start())
            at = found.end()
        if len(cuts) < 2:
            out += [line] if line else []
            continue
        pieces = [line[: cuts[0]], *(line[a:b] for a, b in zip(cuts, [*cuts[1:], len(line)], strict=True))]
        out += [piece.strip() for piece in pieces if piece.strip()]
    return out


def measured(result: RunResult) -> str:
    size = result.overall_mm
    if not all(axis in size for axis in ("x", "y", "z")):
        return ""
    return sizes.overall(*(float(round(size[axis])) for axis in ("x", "y", "z")))  # x across, y back, z up


def report_of(outcome: Outcome) -> dict[str, Any]:
    """What the checker said, kept with the project so the card can say it again."""
    missed = [
        {"point": v.point, "met": v.met, "evidence": v.evidence} for v in outcome.verdicts if v.met != "yes"
    ]  # fmt: skip
    return {
        "met": outcome.met,
        "total": len(outcome.verdicts),
        "missed": missed,
        "fit_for": outcome.fit_for,
        "not_fit_for": outcome.not_fit_for,
        "unmet": outcome.unmet,
    }


def adopt(root: Path, project: Project) -> None:
    """A project of the first way of «🏗 Проекты» goes on with the engineer: what was agreed with the
    consultant becomes the plan, and a finished piece keeps it as what it was built from. Nothing on disk
    is moved or renamed; only a build that was under way is gone with that way."""
    if project.piece is not None or project.contract is not None:
        return
    asked, brief = project.requirements, project.brief
    if asked.width_mm and asked.height_mm and asked.depth_mm:
        decor = DECORS[project.decor].title.lower() if project.decor in DECORS else project.decor
        material = SHEETS[brief.material].title if brief.material in SHEETS else brief.material
        what = brief.description or project.summary
        if brief.copies > 1:
            what += f" Нужно {brief.copies} одинаковых."
        project.contract = {
            "title": project.title, "what": what, "width_mm": float(asked.width_mm),
            "depth_mm": float(asked.depth_mm), "height_mm": float(asked.height_mm),
            "materials": f"{material}, {decor}", "making": "распил и кромка в цеху, сборка дома",
            "purpose": " ".join(part for part in (brief.kind, brief.room) if part), "points": [],
            "not_included": list(brief.not_included), "warnings": list(brief.warnings),
        }  # fmt: skip
        if any(v.stage == "final" for v in store.built_versions(project)):
            project.made = dict(project.contract)
        if project.status not in ("done", "built"):
            project.status = "brief"
    else:
        project.contract = {}
        project.status = "talk"
    if project.job is not None:
        project.job, project.failure = None, "работа прервалась"
    store.save(root, project, touch=False)


class MakerDesk:
    def __init__(
        self,
        bot: Bot,
        root: Path,
        spawn: Callable[[Awaitable[None]], None],
        caller: CallerFn,
        count: CountFn | None = None,
        may_ask: MayAskFn | None = None,
        run: RunFn | None = None,
        probe: Callable[[Path, str, str], Awaitable[Any]] | None = None,
        card: Card | None = None,
    ) -> None:
        self._bot = bot
        self._card = card or Card(bot, root)
        self._root = root
        self._spawn = spawn
        self._caller = caller
        self._count = count
        self._may_ask = may_ask
        self._run = run or runner.run_script
        self._probe = probe or runner.probe_script
        self._waiting: dict[int, Waiting] = {}
        self._thinking: set[int] = set()  # people whose message the planner is answering now
        self._building: set[str] = set()  # projects the engineer is working on now
        self._taps: dict[int, tuple[int | None, str, float]] = {}

    # ------------------------------------------------------------------ where a message goes

    def waiting(self, user_id: int) -> bool:
        wait = self._waiting.get(user_id)
        if wait is not None and time.monotonic() - wait.at > WAIT_IDLE_SECONDS:
            self.drop(user_id)
            return False
        return wait is not None

    def drop(self, user_id: int) -> None:
        wait = self._waiting.pop(user_id, None)
        if wait is not None and wait.prompt is not None:
            self._spawn(self._forget(user_id, wait.prompt))

    async def _forget(self, chat_id: int, message_id: int) -> None:
        with contextlib.suppress(TelegramAPIError):
            await self._bot.delete_message(chat_id, message_id)

    def _mine(self, member: AssistantMember, number: int) -> Project | None:
        return next((p for p in store.projects(self._root, member.telegram_id) if p.number == number), None)

    def _repeated(self, user_id: int, message: Message | None, data: str) -> bool:
        now = time.monotonic()
        key = getattr(message, "message_id", None)
        last = self._taps.get(user_id)
        self._taps[user_id] = (key, data, now)
        return last is not None and last[0] == key and last[1] == data and now - last[2] < TAP_REPEAT_SECONDS

    async def on_input(self, member: AssistantMember, text: str, image: bytes | None, image_type: str) -> bool:
        """A typed answer or a change while one is awaited. False when it is not about the piece: the bot
        answers it as usual and the project keeps its place."""
        user_id = member.telegram_id
        if not self.waiting(user_id):
            return False
        wait = self._waiting.pop(user_id)
        if wait.prompt is not None:
            await self._forget(user_id, wait.prompt)
        project = self._mine(member, wait.project)
        if project is None:
            return False
        if image is not None:
            store.add_photo(self._root, project, image, "png" if image_type.endswith("png") else "jpg")
        said = text.strip() or ("[ещё фото]" if image is not None else "")
        if not said:
            return True
        return await self._turn(member, project, said)

    # ------------------------------------------------------------------ the conversation

    async def start(
        self, member: AssistantMember, text: str, image: bytes | None = None, image_type: str = "image/jpeg",
        seen: str = "",
    ) -> None:  # fmt: skip
        """A new piece from a photo, words or both. No project exists until Luna has something to ask or
        to propose: advice alone leaves nothing behind."""
        said = text.strip() or "Хочу сделать такое же."
        opening = f"{said}\n\n(По фото: {seen})" if seen else said
        await self._turn(member, None, opening, image, image_type)

    def _messages(self, project: Project | None, text: str, image: bytes | None, image_type: str) -> list[Any]:
        system = PLANNER_PROMPT
        if project is not None and project.contract:
            system += "\n\nУже показанный план:\n" + json.dumps(project.contract, ensure_ascii=False)
        turns: list[dict[str, Any]] = [{"role": t.role, "content": t.text} for t in project.chat] if project else []
        turns.append({"role": "user", "content": text})
        picture = (image, image_type) if image is not None else self._picture(project) if project else None
        if picture is not None:  # the photo goes with the first words, every time: the planner sees it
            first = next(i for i, turn in enumerate(turns) if turn["role"] == "user")
            turns[first] = {
                "role": "user",
                "content": llm.image_content(picture[0], picture[1], turns[first]["content"]),
            }
        return [{"role": "system", "content": system}, *turns]

    def _picture(self, project: Project) -> tuple[bytes, str] | None:
        if not project.photos:
            return None
        path = store.project_dir(self._root, project.id) / project.photos[0]
        try:
            return path.read_bytes(), "image/png" if path.suffix == ".png" else "image/jpeg"
        except OSError:
            return None

    async def _turn(
        self, member: AssistantMember, project: Project | None, text: str, image: bytes | None = None,
        image_type: str = "image/jpeg",
    ) -> bool:  # fmt: skip
        """One step: what the person said goes to the planner, and what it decided is shown."""
        user_id = member.telegram_id
        if user_id in self._thinking:
            return True  # an answer is being thought over; a second message waits for it
        if self._may_ask is not None and not await self._may_ask(member):
            return True
        self._thinking.add(user_id)
        status = await self._bot.send_message(user_id, THINKING)
        costs: list[float] = []
        meta = project_llm.metadata(user_id, member.role, project, "maker-plan")
        try:
            async with ChatActionSender.typing(chat_id=user_id, bot=self._bot):
                message = await self._caller(costs)(
                    PLANNER_MODEL, self._messages(project, text, image, image_type), PLANNER_TOOLS, meta,
                    PLANNER_TOKENS, PLANNER_TIMEOUT_SECONDS,
                )  # fmt: skip
            name, args = project_llm._first_call(message, {"ask", "plan", "advise", "aside"})
            if name == "plan":
                args = plan_of(args)
            if name == "ask" and not str(args.get("question") or "").strip():
                raise ValueError("a question without words")
        except (httpx.HTTPError, ValueError, KeyError, TypeError, project_llm.ModelsDown) as exc:
            logger.warning("the planner failed: %s", type(exc).__name__)
            if project is None:  # nothing was kept: say so, with the way to start again
                start = InlineKeyboardButton(text="➕ Новая вещь", callback_data=NEW)
                await send_long(self._bot, user_id, NOT_STARTED, _keyboard([[start], [_list()]]))
                return True
            await send_long(self._bot, user_id, MODELS_DOWN, _keyboard(self._ways_out(project)))
            self._waiting[user_id] = Waiting(project.number, "answer", time.monotonic())
            return True
        finally:
            self._thinking.discard(user_id)
            await self._forget(user_id, status.message_id)
            if self._count is not None and costs:
                await self._count(user_id, "projects", sum(costs))
        if name == "aside":
            return False
        if name == "advise":
            rows = self._ways_out(project) if project is not None else [[_list()]]
            await send_long(self._bot, user_id, str(args.get("text") or "").strip() or MODELS_DOWN, _keyboard(rows))
            if project is not None:  # advice inside a project: what is said next is still about it
                self._waiting[user_id] = Waiting(project.number, "answer", time.monotonic())
            return True
        if project is None:
            project = store.create(self._root, str(args.get("title") or "Новая вещь").strip()[:60], user_id)
            project.contract = {}
            if image is not None:
                store.add_photo(self._root, project, image, "png" if image_type.endswith("png") else "jpg")
        project.say("user", text)
        if name == "ask":
            await self._ask(member, project, args)
        else:
            await self._plan(member, project, args)
        return True

    async def _ask(self, member: AssistantMember, project: Project, args: dict[str, Any]) -> None:
        options = _strings(args.get("options"))[:MAX_OPTIONS]
        chosen = args.get("recommended")
        recommended = chosen - 1 if isinstance(chosen, int) and 1 <= chosen <= len(options) else None
        project.question = Question(text=str(args["question"]).strip(), options=options, recommended=recommended)
        lead = str(args.get("lead") or "").strip()
        project.say("assistant", "\n".join(part for part in (lead, project.question.text) if part))
        if project.status not in ("sketch", "done", "built"):
            project.status = "talk"
        store.save(self._root, project)
        self._waiting[member.telegram_id] = Waiting(project.number, "answer", time.monotonic())
        await send_long(self._bot, member.telegram_id, *self._question_screen(project, lead))

    def _question_screen(self, project: Project, lead: str = "") -> tuple[str, InlineKeyboardMarkup]:
        question = project.question
        assert question is not None
        turn = len(project.chat)
        buttons = [
            [_button(("⭐ " if i == question.recommended else "") + option, "a", project.number, turn, i)]
            for i, option in enumerate(question.options)
        ]
        text = "\n\n".join(part for part in (lead, question.text, ANSWER_HINT) if part)
        return text, _keyboard([*buttons, *self._ways_out(project)])

    async def _plan(self, member: AssistantMember, project: Project, plan: dict[str, Any], note: str = "") -> None:
        project.contract = plan
        project.title = plan["title"]
        project.question = None
        project.failure = ""
        project.say("assistant", f"План: {plan['what']} {sizes_line(plan)}")
        project.status = "brief"  # a changed plan waits for its own sketch, whatever was built before
        store.save(self._root, project)
        text = f"{note}\n\n{plan_card(plan)}" if note else plan_card(plan)
        await send_long(self._bot, member.telegram_id, text, self._plan_buttons(project))

    def _plan_buttons(self, project: Project) -> InlineKeyboardMarkup:
        rows = [[_button("✅ Делаем", "ok", project.number, 0), _button("✏️ Поправить", "ch", project.number)]]
        return _keyboard([*rows, *self._ways_out(project)])

    @staticmethod
    def _finished(project: Project) -> bool:
        return any(v.stage == "final" for v in store.built_versions(project))

    @staticmethod
    def _shelf(project: Project) -> InlineKeyboardButton:
        """Put the project away, bring it back, or, while nothing is built in it, delete the draft."""
        if project.archived:
            return _button("↩️ Вернуть", "arc", project.number, 0)
        if store.removable(project):
            return InlineKeyboardButton(text="🗑 Удалить", callback_data=REMOVE.format(number=project.number))
        return _button("📥 В архив", "arc", project.number, 1)

    def _ways_out(self, project: Project) -> list[list[InlineKeyboardButton]]:
        """Under every card: back to the finished piece when a change to it was not liked, then the way out."""
        back = project.status != "done" and project.made and self._finished(project)
        rows = [[_button("↩️ Оставить как было", "kb", project.number)]] if back else []
        return [*rows, [_list(), self._shelf(project)]]

    def building(self, project_id: str) -> bool:
        return project_id in self._building

    # ------------------------------------------------------------------ buttons

    async def handle(self, callback: CallbackQuery, member: AssistantMember, args: list[str]) -> None:
        user_id = member.telegram_id
        message = callback.message if isinstance(callback.message, Message) else None
        if self._repeated(user_id, message, ":".join(args)):
            return
        code = args[0] if args else ""
        number = int(args[1]) if len(args) > 1 and args[1].isdigit() else -1
        project = self._mine(member, number)
        if project is None or project.contract is None:
            await send_long(self._bot, user_id, NOT_YOURS, _keyboard([[_list()]]))
            return
        if code != "a":
            self.drop(user_id)
        if code in CARD_CODES:
            await self._card.handle(callback, member, project, code, ["", "", *args[2:]])
        elif code == "a":
            await self._answer(callback, member, project, args)
        elif code == "ok":
            version = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
            await self._go(callback, member, project, version)
        elif code == "ch":
            await _drop_buttons(callback)
            prompt = await send_prompt(self._bot, user_id, CHANGE_PROMPT, f"{PREFIX}:x:{project.number}")
            self._waiting[user_id] = Waiting(project.number, "change", time.monotonic(), prompt.message_id)
        elif code == "x":
            await remove_menu(callback)
            await self.open(user_id, project, None)
        elif code == "r":
            await remove_menu(callback)
            self._retry(member, project)
        elif code == "sim":
            await self._copy(member, project)
        elif code == "arc":
            wanted = args[2] == "1" if len(args) > 2 else not project.archived
            project.archived = wanted
            store.save(self._root, project)
            await _drop_buttons(callback)
            await self.open(user_id, project, None, "📥 В архиве." if wanted else "↩️ Вернула из архива.")
        elif code == "kb" and project.made and self._finished(project) and project.id not in self._building:
            project.contract, project.status = dict(project.made), "done"
            project.question, project.failure = None, ""
            store.save(self._root, project)
            await _drop_buttons(callback)
            await self.open(user_id, project, None, AS_IT_WAS.format(title=project.title))
        else:
            await self.open(user_id, project, message, STALE)

    async def _answer(
        self, callback: CallbackQuery, member: AssistantMember, project: Project, args: list[str]
    ) -> None:
        question = project.question
        turn = int(args[2]) if len(args) > 2 and args[2].isdigit() else -1
        index = int(args[3]) if len(args) > 3 and args[3].isdigit() else -1
        if question is None or turn != len(project.chat) or not 0 <= index < len(question.options):
            await self.open(member.telegram_id, project, None, STALE)
            return
        message = callback.message if isinstance(callback.message, Message) else None
        if message is not None and message.text is not None:
            with contextlib.suppress(TelegramAPIError):
                await message.edit_text(f"{message.text}\n\n→ {question.options[index]}", reply_markup=None)
        self.drop(member.telegram_id)
        await self._turn(member, project, question.options[index])

    async def _go(self, callback: CallbackQuery, member: AssistantMember, project: Project, version: int) -> None:
        """«✅ Делаем»: under the plan it starts the sketch; under a sketch, the final of that version."""
        if project.id in self._building:
            await send_long(self._bot, member.telegram_id, BUSY.format(title=project.title))
            return
        if version == 0 and project.status == "brief" and project.contract:
            await _drop_buttons(callback, "\n\n✅ Делаем")
            self._begin(member, project, "sketch", 0)
            return
        chosen = project.version(version)
        if version and chosen is not None and chosen.ok and chosen.stage == "sketch" and project.status == "sketch":
            await _drop_buttons(callback, "\n\n✅ Делаем")
            self._begin(member, project, "final", version)
            return
        await self.open(member.telegram_id, project, None, STALE)

    async def _copy(self, member: AssistantMember, source: Project) -> None:
        """«🧬 Похожую»: a new project with the source's plan, photo and model to start from; the source is
        not touched. Nothing is built until the plan is agreed to."""
        plan = dict(source.made or source.contract or {})
        project = store.create(self._root, f"{source.title} — вариант", member.telegram_id)
        latest = self._latest(source)
        if latest is not None and not store.legacy(self._root, source.id, latest):
            script = store.script_of(self._root, source.id, latest)
            if script is not None:
                (store.project_dir(self._root, project.id) / store.SEED_FILE).write_text(script, encoding="utf-8")
        for name in source.photos[:1]:
            with contextlib.suppress(OSError):
                store.add_photo(
                    self._root, project, (store.project_dir(self._root, source.id) / name).read_bytes(),
                    name.rsplit(".", 1)[-1],
                )  # fmt: skip
        project.based_on = BasedOn(project=source.id, version=latest or 0, title=source.title)
        if not plan.get("width_mm"):
            project.contract, project.status = {}, "talk"
            store.save(self._root, project)
            await self.open(member.telegram_id, project, None, COPIED.format(title=project.title, source=source.title))
            return
        plan["title"] = project.title
        project.chat = list(source.chat)
        await self._plan(member, project, plan, COPIED.format(title=project.title, source=source.title))

    @staticmethod
    def _latest(project: Project) -> int | None:
        built = store.built_versions(project)
        return built[-1].number if built else None

    def _start(self, project: Project) -> str:
        """The model the engineer goes on from: the last one built, or a copied project's; never one of
        the first way, whose scripts it cannot run."""
        latest = self._latest(project)
        if latest is not None:
            legacy = store.legacy(self._root, project.id, latest)
            return "" if legacy else store.script_of(self._root, project.id, latest) or ""
        return store.seed_of(self._root, project.id) or ""

    def _retry(self, member: AssistantMember, project: Project) -> None:
        latest = project.latest()
        if project.status == "sketch" and latest is not None and latest.stage == "sketch" and latest.ok:
            self._begin(member, project, "final", latest.number)
        else:
            self._begin(member, project, "sketch", 0)

    # ------------------------------------------------------------------ building

    def _begin(
        self, member: AssistantMember, project: Project, stage: str, version: int, resumed: bool = False
    ) -> None:
        """Start the engineer's work; `resumed` goes on with work a restart cut off, from its last model."""
        if project.id in self._building:
            return
        self._building.add(project.id)
        if resumed and project.job is not None:
            project.job.attempt += 1
            project.job.message = None
        else:
            store.drop_progress(self._root, project.id)  # a new build starts from what was agreed
            project.job = Job(id="engineer", stage="final" if stage == "final" else "sketch", version=version)
        project.failure = ""
        store.save(self._root, project)
        self._spawn(self._work(member, project.id, stage, version, resumed))

    async def _work(
        self, member: AssistantMember, project_id: str, stage: str, version: int, resumed: bool = False
    ) -> None:
        user_id = member.telegram_id
        again = _keyboard([[_button("🔁 Ещё раз", "r", 0)], [_list()]])
        try:
            project = store.load(self._root, project_id)
            if project is None:
                return
            again = _keyboard([[_button("🔁 Ещё раз", "r", project.number)], [_list()]])
            if not jobs.worker_alive(self._root):
                await self._failed(project_id, "служба не отвечает")
                await send_long(self._bot, user_id, AWAY, again)
                return
            if stage == "final":
                await self._final(member, project, version, again, resumed)
            else:
                await self._sketch(member, project, again, resumed)
        except Exception:  # whatever went wrong, the person hears of it and may try again
            logger.exception("the engineer's work on %s failed", project_id)
            await self._failed(project_id, "что-то пошло не так")
            with contextlib.suppress(TelegramAPIError):
                await send_long(self._bot, user_id, FAILED.format(why="что-то пошло не так"), again)
        finally:
            self._building.discard(project_id)

    async def _failed(self, project_id: str, why: str) -> None:
        store.drop_progress(self._root, project_id)
        project = store.load(self._root, project_id)
        if project is not None:
            project.job = None
            project.failure = why
            store.save(self._root, project)

    def _tools(self, member: AssistantMember, project: Project, costs: list[float]) -> dict[str, Any]:
        code = project.id.split("-", 1)[0]

        async def run(
            script: str, facts: list[str] | None = None, notes: list[str] | None = None, steps: list[str] | None = None
        ) -> Any:
            return await self._run(
                self._root, script, title=project.title, author=member.name, code=code, facts=facts, notes=notes,
                steps=steps,
            )  # fmt: skip

        async def probe(folder: str, script: str) -> str:
            done = await self._probe(self._root, folder, script)
            return str(done.output) if done.ok else f"{done.output}\nОшибка измерения: {done.error}".strip()

        def pages(result: RunResult) -> list[bytes]:
            return runner.pages_of(self._root, result)

        return {"call": self._caller(costs), "run": run, "probe": probe, "pages": pages}

    def _progress(self, project_id: str) -> Callable[[str, RunResult], None]:
        """Each model of the build that ran is kept, so a restart goes on from the latest of them."""

        def keep(script: str, result: RunResult) -> None:
            if result.ok:
                store.keep_progress(self._root, project_id, script)

        return keep

    async def _status(self, user_id: int, project_id: str, text: str, resumed: bool) -> Message:
        status = await self._bot.send_message(user_id, (RESUMED if resumed else "") + text)
        store.note_job_message(self._root, project_id, status.message_id)
        return status

    async def _sketch(
        self, member: AssistantMember, project: Project, again: InlineKeyboardMarkup, resumed: bool = False
    ) -> None:
        user_id = member.telegram_id
        plan = project.contract or {}
        picture = self._picture(project)
        contract = contract_of(plan, *(picture or (None, "image/jpeg")))
        start = store.progress_of(self._root, project.id) or self._start(project)
        costs: list[float] = []
        tools = self._tools(member, project, costs)
        meta = project_llm.metadata(user_id, member.role, project, "maker-sketch")
        status = await self._status(user_id, project.id, SKETCHING.format(title=project.title), resumed)
        try:
            async with ChatActionSender.upload_photo(chat_id=user_id, bot=self._bot):
                outcome = await engineer.design(
                    tools["call"], contract, tools["run"], meta, max_rounds=engineer.SKETCH_ROUNDS, review=False,
                    start=start, on_round=self._progress(project.id),
                )  # fmt: skip
        finally:
            await self._forget(user_id, status.message_id)
            if self._count is not None and costs:
                await self._count(user_id, "projects", sum(costs))
        if outcome.result is None or not outcome.result.ok:
            why = "модель инженера не ответила" if "модель" in outcome.note else "модель не построилась"
            await self._failed(project.id, why)
            await send_long(self._bot, user_id, FAILED.format(why=why), again)
            return
        store.drop_progress(self._root, project.id)
        project = store.load(self._root, project.id) or project
        version = self._keep(project, outcome.script, outcome.result, measured(outcome.result), "sketch")
        project.summary = outcome.summary or plan.get("what", "")
        project.status, project.job, project.failure = "sketch", None, ""
        store.save(self._root, project)
        lines = [SKETCH_HEAD.format(title=project.title, version=version), project.summary]
        size = measured(outcome.result)
        if size:
            lines.append(f"Получилось: {size}, деталей {len(outcome.result.parts)}.")
        if outcome.unmet:
            lines.append(f"⚠️ Не вышло: {outcome.unmet}")
        lines += ["", TO_FINAL]
        markup = _keyboard(
            [
                [_button("✅ Делаем", "ok", project.number, version), _button("✏️ Поправить", "ch", project.number)],
                *self._ways_out(project),
            ]
        )
        await self._show(user_id, project, version, "\n".join(line for line in lines if line is not None), markup)

    async def _final(
        self,
        member: AssistantMember,
        project: Project,
        version: int,
        again: InlineKeyboardMarkup,
        resumed: bool = False,
    ) -> None:
        user_id = member.telegram_id
        plan = project.contract or {}
        picture = self._picture(project)
        contract = contract_of(plan, *(picture or (None, "image/jpeg")))
        script = store.progress_of(self._root, project.id) or store.script_of(self._root, project.id, version) or ""
        costs: list[float] = []
        tools = self._tools(member, project, costs)
        meta = project_llm.metadata(user_id, member.role, project, "maker-final")
        status = await self._status(user_id, project.id, FINISHING.format(title=project.title), resumed)
        try:
            async with ChatActionSender.upload_document(chat_id=user_id, bot=self._bot):
                outcome = await engineer.design(
                    tools["call"], contract, tools["run"], meta, probe=tools["probe"], pages=tools["pages"],
                    start=script, approved=True, on_round=self._progress(project.id),
                )  # fmt: skip
                result = None
                if outcome.result is not None and outcome.result.ok:
                    # Built once more with the words for the passport: what it is, what it is fit for.
                    facts = [line for line in (outcome.summary, plan.get("materials", "")) if line]
                    notes = [*plan.get("warnings", []), *([outcome.not_fit_for] if outcome.not_fit_for else [])]
                    steps = steps_of(outcome.how_to_make)
                    result, _ = await tools["run"](outcome.script, facts, notes, steps)
        finally:
            await self._forget(user_id, status.message_id)
            if self._count is not None and costs:
                await self._count(user_id, "projects", sum(costs))
        if result is None or not result.ok:
            why = "модель инженера не ответила" if "модель" in outcome.note else "модель не построилась"
            await self._failed(project.id, why)
            await send_long(self._bot, user_id, FAILED.format(why=why), again)
            return
        store.drop_progress(self._root, project.id)
        project = store.load(self._root, project.id) or project
        number = self._keep(project, outcome.script, result, measured(result), "final")
        chosen = project.version(number)
        if chosen is not None:
            chosen.approved = True
        project.summary = outcome.summary or project.summary
        project.assembly = steps_of(outcome.how_to_make)[:20]
        project.report = report_of(outcome)
        project.made = dict(plan)
        project.status, project.job, project.failure = "done", None, ""
        store.save(self._root, project)
        head = (FINAL_HEAD if outcome.accepted else PARTIAL_HEAD).format(title=project.title)
        if not (self._root / result.folder / "passport.pdf").is_file():  # the drawings stand; the passport is missing
            logger.warning("the passport of %s v%s failed: %s", project.id, number, result.paper.passport_error)
            head += f"\n{NO_PASSPORT}"
        await self._card.show(user_id, project, head)

    def _keep(self, project: Project, script: str, result: RunResult, note: str, stage: str) -> int:
        """A built model becomes a version of the project, with its files copied out of the scratch folder."""
        version = store.add_version(self._root, project, script, note=note)
        folder = store.version_path(self._root, project.id, version.number)
        made = self._root / result.folder
        for name in VERSION_FILES:
            if (made / name).is_file():
                shutil.copyfile(made / name, folder / naming.version_file(project.id, version.number, f"_{name}"))
        plan = json.dumps(project.contract or {}, ensure_ascii=False)
        (folder / store.PLAN_FILE).write_text(plan, encoding="utf-8")
        version.ok, version.stage = True, "final" if stage == "final" else "sketch"
        return version.number

    def _path(self, project: Project, version: int, name: str) -> Path | None:
        path = store.version_path(self._root, project.id, version) / naming.version_file(
            project.id, version, f"_{name}"
        )
        return path if path.is_file() else None

    async def _show(
        self, chat_id: int, project: Project, version: int, text: str, markup: InlineKeyboardMarkup
    ) -> None:
        picture = self._path(project, version, "show.png") or self._path(project, version, "look_1.png")
        if picture is not None:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.send_photo(chat_id, FSInputFile(picture), caption=fit(text), reply_markup=markup)
                return
        await send_long(self._bot, chat_id, text, markup)

    # ------------------------------------------------------------------ the card

    async def open(self, chat_id: int, project: Project, message: Message | None, note: str = "") -> None:
        """Where the piece stands now, with the way on from there."""
        if project.contract is None:
            return
        head = [note] if note else []
        if project.id in self._building or project.job is not None:
            wait = _keyboard([[_list()]])
            await send_long(self._bot, chat_id, "\n\n".join([*head, BUSY.format(title=project.title)]), wait)
            return
        if project.failure:
            text = "\n\n".join([*head, FAILED.format(why=project.failure)])
            rows = [[_button("🔁 Ещё раз", "r", project.number), _button("✏️ Поправить", "ch", project.number)]]
            await send_long(self._bot, chat_id, text, _keyboard([*rows, *self._ways_out(project)]))
            return
        if project.status == "talk" and project.question is not None:
            self._waiting[chat_id] = Waiting(project.number, "answer", time.monotonic())
            text, markup = self._question_screen(project, "\n\n".join([*head, f"🏗 {project.title}"]))
            await self._say(chat_id, message, text, markup)
            return
        if project.status == "brief" and project.contract:
            text = "\n\n".join([*head, plan_card(project.contract)])
            await self._say(chat_id, message, text, self._plan_buttons(project))
            return
        latest = store.built_versions(project)
        if project.status == "sketch" and latest:
            lines = [
                *head,
                SKETCH_HEAD.format(title=project.title, version=latest[-1].number),
                project.summary,
                "",
                TO_FINAL,
            ]
            markup = _keyboard(
                [
                    [
                        _button("✅ Делаем", "ok", project.number, latest[-1].number),
                        _button("✏️ Поправить", "ch", project.number),
                    ],
                    *self._ways_out(project),
                ]
            )
            await self._show(chat_id, project, latest[-1].number, "\n".join(lines), markup)
            return
        if latest:
            await self._card.show(chat_id, project, note, message)
            return
        # Nothing built and nothing asked: the conversation goes on from what was said.
        self._waiting[chat_id] = Waiting(project.number, "answer", time.monotonic())
        text = "\n\n".join([*head, f"🏗 {project.title}", TELL])
        await send_long(self._bot, chat_id, text, _keyboard(self._ways_out(project)))

    async def _say(self, chat_id: int, message: Message | None, text: str, markup: InlineKeyboardMarkup) -> None:
        if message is not None and message.text is not None:
            await edit_screen(message, text, markup)
        else:
            await send_long(self._bot, chat_id, text, markup)

    async def resume(self, member_of: MemberFn | None = None) -> int:
        """After a restart: the engineer's work that was under way goes on by itself from the last model it
        ran. Cut off once more, or with nobody to go on for, it is given back to its person to start again.
        Returns how many builds there were."""
        found = 0
        for project in store.projects(self._root):
            job = project.job
            if project.contract is None or job is None:
                continue
            found += 1
            if job.message is not None:
                await self._forget(project.owner, job.message)
            member = await _member(member_of, project.owner) if job.id == "engineer" else None
            if member is not None and job.attempt <= MAX_RESUMES:
                logger.info("going on with the %s of %s after a restart", job.stage, project.id)
                self._begin(member, project, job.stage, job.version, resumed=True)
                continue
            store.drop_progress(self._root, project.id)
            project.job = None
            project.failure = "работа прервалась"
            store.save(self._root, project)
            again = _keyboard([[_button("🔁 Ещё раз", "r", project.number)], [_list()]])
            with contextlib.suppress(TelegramAPIError):
                await send_long(self._bot, project.owner, INTERRUPTED.format(title=project.title), again)
        return found


async def _member(member_of: MemberFn | None, telegram_id: int) -> AssistantMember | None:
    """Who a build goes on for after a restart; None when that cannot be told, and the build is given back."""
    if member_of is None:
        return None
    try:
        return await member_of(telegram_id)
    except Exception:  # the database may not be up yet; the person can start it again
        logger.warning("could not find who %s is after a restart", telegram_id, exc_info=True)
        return None


async def _drop_buttons(callback: CallbackQuery, added: str = "") -> None:
    """The buttons under a message go once one is pressed; the message stays as the record of the choice."""
    message = callback.message
    if not isinstance(message, Message):
        return
    with contextlib.suppress(TelegramAPIError):
        if added and message.caption is not None:
            await message.edit_caption(caption=fit(message.caption + added), reply_markup=None)
        elif added and message.text is not None:
            await message.edit_text(message.text + added, reply_markup=None)
        else:
            await message.edit_reply_markup(reply_markup=None)
