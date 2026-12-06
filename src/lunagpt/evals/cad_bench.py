"""python -m lunagpt.evals.cad_bench [task ...]: run the CAD benchmark through the real worker and models.

For every task: the engineer builds, the checker judges, and what both produced is kept in a folder with
the pictures. The table at the end is what decides whether the engine may be shown to a person.

    make cad-bench                      # every task
    make cad-bench TASKS="eiffel-mini"  # some
"""

import asyncio
import json
import logging
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from lunagpt.assistant import engineer
from lunagpt.assistant.engineer import Contract, Outcome
from lunagpt.cad import jobs, runner
from lunagpt.config import settings
from lunagpt.evals.cad_tasks import TASKS

PARALLEL = 3  # tasks at once: the worker runs one script at a time, the models take most of the minutes
PHOTOS = {"kitchen-galley": "kitchen-galley.jpg"}  # a reference photo, when one is put in the photos folder


@dataclass
class Row:
    name: str
    outcome: Outcome
    seconds: float
    cost: float

    @property
    def cells(self) -> list[str]:
        o = self.outcome
        verdict = "✅ принято" if o.accepted else ("⚠️ не всё" if o.verdicts else "❌ не построено")
        return [
            self.name,
            verdict,
            f"{o.met}/{len(o.verdicts)}" if o.verdicts else "—",
            str(o.rounds),
            str(o.reviews),
            str(len(o.result.parts)) if o.result else "—",
            f"{self.seconds:.0f} с",
            f"{self.cost * 100:.0f} ц",
            ", ".join(o.skills_read) or "—",
        ]


HEADER = ["Задание", "Итог", "Пункты", "Прогонов", "Возвратов", "Деталей", "Время", "Цена", "Навыки"]


async def one(name: str, contract: Contract, root: Path, out: Path) -> Row:
    costs: list[float] = []

    async def call(model, messages, tools, meta, max_tokens, timeout):  # type: ignore[no-untyped-def]
        return await engineer.gateway(model, messages, tools, meta, max_tokens, timeout, costs.append)

    async def run(script: str):  # type: ignore[no-untyped-def]
        return await runner.run_script(root, script, title=contract.title, author="Набор заданий", code="Т")

    def pages(result):  # type: ignore[no-untyped-def]
        return runner.pages_of(root, result)

    async def probe(folder: str, script: str) -> str:
        measured = await runner.probe_script(root, folder, script)
        return measured.output if measured.ok else f"{measured.output}\nОшибка измерения: {measured.error}".strip()

    meta = {
        "source": "luna_assistant",
        "session_id": f"cad-bench:{name}",
        "tags": ["client:luna-assistant", "feature:cad-bench"],
    }
    started = time.monotonic()
    outcome = await engineer.design(call, contract, run, meta, probe=probe, pages=pages)
    row = Row(name, outcome, time.monotonic() - started, sum(costs))
    folder = out / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.py").write_text(outcome.script, encoding="utf-8")
    for index, look in enumerate(outcome.looks, start=1):
        (folder / f"look_{index}.png").write_bytes(look)
    paper = outcome.result.paper if outcome.result else None
    if paper is not None and paper.file:
        (folder / "drawings.pdf").write_bytes((root / paper.file).read_bytes())
    report = {
        "title": contract.title,
        "accepted": outcome.accepted,
        "note": outcome.note,
        "summary": outcome.summary,
        "how_to_make": outcome.how_to_make,
        "bom": outcome.bom,
        "fit_for": outcome.fit_for,
        "not_fit_for": outcome.not_fit_for,
        "verdicts": [{"point": v.point, "met": v.met, "evidence": v.evidence} for v in outcome.verdicts],
        "rounds": outcome.rounds,
        "reviews": outcome.reviews,
        "skills_read": outcome.skills_read,
        "seconds": round(row.seconds, 1),
        "cost_usd": round(row.cost, 4),
        "overall_mm": outcome.result.overall_mm if outcome.result else {},
        "parts": len(outcome.result.parts) if outcome.result else 0,
        "drawings": paper.model_dump(exclude={"file", "pages"}) if paper is not None else {},
    }
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(" | ".join(row.cells), flush=True)
    return row


async def main(names: list[str]) -> int:
    root = Path(settings.cad_projects_dir)
    if not jobs.worker_alive(root):
        print("error: the CAD worker is not answering; start it with scripts/deploy.sh", file=sys.stderr)
        return 2
    chosen = {name: TASKS[name] for name in names} if names else TASKS
    out = root.parent / "cad-bench" / time.strftime("%Y%m%d-%H%M%S")
    photos = root.parent / "cad-bench" / "photos"
    out.mkdir(parents=True, exist_ok=True)
    gate = asyncio.Semaphore(PARALLEL)

    async def limited(name: str, contract: Contract) -> Row:
        photo = photos / PHOTOS.get(name, "")
        if name in PHOTOS and photo.is_file():
            contract = Contract(**{**contract.__dict__, "photo": photo.read_bytes()})
        async with gate:
            return await one(name, contract, root, out)

    print(" | ".join(HEADER))
    rows = await asyncio.gather(*(limited(name, contract) for name, contract in chosen.items()))
    accepted = sum(row.outcome.accepted for row in rows)
    points = sum(row.outcome.met for row in rows)
    total = sum(len(row.outcome.verdicts) for row in rows)
    summary = (
        f"\nПринято целиком: {accepted} из {len(rows)}. Пунктов подтверждено: {points} из {total}. "
        f"Стоимость: ${sum(row.cost for row in rows):.2f}. Папка: {out}"
    )
    print(summary)
    lines = ["| " + " | ".join(HEADER) + " |", "|" + "---|" * len(HEADER)]
    lines += ["| " + " | ".join(row.cells) + " |" for row in rows]
    (out / "table.md").write_text("\n".join(lines) + "\n" + summary + "\n", encoding="utf-8")
    return 0 if accepted == len(rows) else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    sys.exit(asyncio.run(main(sys.argv[1:])))
