"""The CAD worker: takes build jobs from the queue, runs FreeCAD and Blender on them, writes the result.

It runs in its own container without a network; the model script it executes was written by a language
model, so everything it can reach is the projects folder. One job at a time.

    python -m lunagpt.cad.worker
"""

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from lunagpt.cad import eskd, gate, jobs, naming, passport, sheets, store
from lunagpt.cad.dxf_check import outline_problem
from lunagpt.cad.jobs import (
    BuildJob,
    BuildResult,
    Check,
    Contact,
    Paper,
    Part,
    ProbeJob,
    ProbeResult,
    RunJob,
    RunResult,
    Shown,
)
from lunagpt.cad.kit import cut_list_csv, kit
from lunagpt.cad.materials import DECORS, DEFAULT_DECOR, SHEETS

logger = logging.getLogger("lunagpt.cad.worker")

ROOT = Path(os.environ.get("CAD_PROJECTS", "/data/cad-projects"))
FREECAD = os.environ.get("CAD_FREECAD", "/opt/freecad/usr/bin/freecadcmd")
BLENDER = os.environ.get("CAD_BLENDER", "/opt/blender/blender")
HERE = Path(__file__).parent
FREECAD_TIMEOUT_SECONDS = 180
BLENDER_TIMEOUT_SECONDS = 900
PDFTOPPM = os.environ.get("CAD_PDFTOPPM", "pdftoppm")
PREVIEW_DPI = 110  # the first page of a document as a picture for the chat
UTC_OFFSET_HOURS = int(os.environ.get("CAD_UTC_OFFSET_HOURS", "5"))  # the family's clock, for the date on a page
IDLE_SECONDS = 1.0
PHOTO_VIEWS = 3


def _run(command: list[str], env: dict[str, str], timeout: int) -> str:
    """Run a tool to the end; returns "" on success, else a short reason."""
    try:
        done = subprocess.run(command, env={**os.environ, **env}, capture_output=True, text=True, timeout=timeout)  # noqa: S603
    except subprocess.TimeoutExpired:
        return f"stopped after {timeout} s"
    except OSError as exc:
        return f"could not start ({type(exc).__name__})"
    if done.returncode != 0:
        return f"exit code {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}"
    return ""


def build(root: Path, job: BuildJob) -> BuildResult:
    """One job from the model script to the files in its version folder."""
    started = time.monotonic()
    folder = store.version_path(root, job.project, job.version)
    folder.mkdir(parents=True, exist_ok=True)
    result = BuildResult(job=job.id, project=job.project, version=job.version, ok=False)

    def name(suffix: str) -> str:
        return naming.version_file(job.project, job.version, suffix)

    files = {"fcstd": name(".FCStd"), "step": name(".step")}
    (folder / "job.json").write_text(
        json.dumps(
            {
                "script": job.script,
                "requirements": job.requirements.model_dump(),
                "sheets": {code: sheet.thickness_mm for code, sheet in SHEETS.items()},
                "files": files,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (folder / "build.json").unlink(missing_ok=True)
    problem = _run([FREECAD, str(HERE / "in_freecad.py")], {"CAD_JOB_DIR": str(folder)}, FREECAD_TIMEOUT_SECONDS)
    try:
        built = json.loads((folder / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result.error = f"FreeCAD: {problem or 'no result was written'}"
        return _closed(folder, result, started)
    if built.get("error"):
        result.error = " ".join(part for part in (built["error"], built.get("where", "")) if part)
        return _closed(folder, result, started)

    result.measured = built["measured"]
    result.checks = [Check(**c) for c in built["checks"]]
    copies = max(1, job.copies)
    result.parts = [Part(**{**p, "quantity": copies}) for p in built["parts"]]
    result.contacts = [Contact(**c) for c in built["contacts"]]
    result.files = dict(files)

    # The cutting outlines get their shop-ready names, and an independent reader confirms each of them.
    bad_outlines = []
    for index, part in enumerate(result.parts, start=1):
        source = folder / "dxf" / f"{index:02d}.dxf"
        target = (
            folder
            / "dxf"
            / naming.part_file(job.project, job.version, index, part.code, part.material, part.quantity, "dxf")
        )
        source.replace(target)
        why = outline_problem(target, part.length_mm, part.width_mm)
        if why:
            bad_outlines.append(f"{part.code} {why}")
    result.checks.append(Check(name="dxf_outlines", ok=not bad_outlines, detail="; ".join(bad_outlines)))
    result.files["dxf_dir"] = "dxf"
    (folder / name("_spec.csv")).write_text(cut_list_csv(result.parts), encoding="utf-8")
    result.files["spec"] = name("_spec.csv")

    result.ok = not result.failed_checks()
    if result.ok:  # a model that failed a check goes back to be fixed; there is nothing to show yet
        _picture(folder, job, result, name)
    return _closed(folder, result, started)


RUN_KEPT_SECONDS = 6 * 3600  # scratch folders of run jobs older than this are swept away
LOOKS = 3


def run(root: Path, job: RunJob) -> RunResult:
    """One round of an engineer's work on any model: run the script, measure, picture. Knows no domain."""
    started = time.monotonic()
    folder = jobs.work_dir(root, job.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.py").write_text(job.script, encoding="utf-8")
    result = RunResult(job=job.id, ok=False, folder=str(folder.relative_to(root)))
    problem = _run([FREECAD, str(HERE / "run_freecad.py")], {"CAD_JOB_DIR": str(folder)}, FREECAD_TIMEOUT_SECONDS)
    try:
        built = json.loads((folder / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result.error = f"FreeCAD: {problem or 'no result was written'}"
        result.seconds = round(time.monotonic() - started, 1)
        return result
    if built.get("error"):
        result.error = " ".join(part for part in (built["error"], built.get("where", "")) if part)
        result.seconds = round(time.monotonic() - started, 1)
        return result
    result.ok = True
    result.overall_mm = {axis: built["overall_mm"][axis] for axis in ("x", "y", "z")}
    result.parts = [Shown(**{k: v for k, v in part.items() if k != "stl"}) for part in built["parts"]]
    result.intersections = built["intersections"]
    result.pairs_checked = built.get("pairs_checked", True)
    result.floating = built.get("floating", [])
    _run([BLENDER, "-b", "--python", str(HERE / "run_blender.py"), "--", str(folder)], {}, BLENDER_TIMEOUT_SECONDS)
    result.looks = [
        str((folder / f"look_{n}.png").relative_to(root))
        for n in range(1, LOOKS + 1)
        if (folder / f"look_{n}.png").exists()
    ]
    shutil.rmtree(folder / "parts", ignore_errors=True)
    result.paper = Paper(error=built["drawing_error"]) if built.get("drawing_error") else _paper(root, folder, job)
    result.seconds = round(time.monotonic() - started, 1)
    return result


def _paper(root: Path, folder: Path, job: RunJob) -> Paper:
    """The drawings of what was just built. A failure here is reported, not raised: the model stands."""
    try:
        drawing = json.loads((folder / "drawing.json").read_text(encoding="utf-8"))
        info = eskd.Info(
            title=job.title or "Изделие",
            code=job.code or "ПР",
            author=job.author,
            date=job.date or time.strftime("%d.%m.%y"),
        )
        sheets_made, shown = eskd.album(folder / "drawings.pdf", drawing, info)
        pictures = eskd.rasterize(folder / "drawings.pdf", folder)
    except Exception as exc:
        logger.exception("drawings of run %s failed", job.id)
        return Paper(error=f"{type(exc).__name__}: {exc}"[:300])
    lines = drawing["specification"]
    names = {line["position"]: line["name"] for line in lines}
    own = {s["detail_of"] for s in drawing["sheets"] if "detail_of" in s} | {d["position"] for d in drawing["details"]}
    paper = Paper(
        file=str((folder / "drawings.pdf").relative_to(root)),
        pages=[str(picture.relative_to(root)) for picture in pictures],
        sheets=sheets_made,
        positions=len(lines),
        not_shown=[f"{position} {name}" for position, name in names.items() if position not in shown],
        drawn=[f"{position} {names[position]}" for position in sorted(own)],
        plain=sum(not line["drawn"] for line in lines),
    )
    shots = [folder / name for name in PICTURES if (folder / name).is_file()]
    paper.pictures = [str(shot.relative_to(root)) for shot in shots]
    try:
        card = passport.Info(
            title=job.title or "Изделие",
            facts=job.facts,
            notes=job.notes,
            steps=job.steps,
            author=job.author,
            date=job.date or time.strftime("%d.%m.%y"),
        )
        paper.passport_sheets = passport.album(folder / "passport.pdf", drawing, card, shots)
        paper.passport = str((folder / "passport.pdf").relative_to(root))
        (folder / CUT_LIST).write_text(passport.cut_csv(drawing), encoding="utf-8")
    except Exception as exc:
        logger.exception("the passport of run %s failed", job.id)
        paper.passport_error = f"{type(exc).__name__}: {exc}"[:300]
    return paper


PICTURES = ("show.png", "show_open.png")
CUT_LIST = "cut.csv"  # the cut list for the saw shop, made here where the passport's letters are known


PROBE_TIMEOUT_SECONDS = 60


def probe(root: Path, job: ProbeJob) -> ProbeResult:
    """A measurement on a model that a run left in its scratch folder; the model itself is not touched."""
    folder = (root / job.folder).resolve()
    work = (root / jobs.WORK).resolve()
    if work not in folder.parents or not (folder / "model.FCStd").is_file():
        return ProbeResult(job=job.id, ok=False, error="there is no model to measure in this folder")
    (folder / "probe.py").write_text(job.script, encoding="utf-8")
    (folder / "probe.json").unlink(missing_ok=True)
    problem = _run([FREECAD, str(HERE / "probe_freecad.py")], {"CAD_JOB_DIR": str(folder)}, PROBE_TIMEOUT_SECONDS)
    try:
        measured = json.loads((folder / "probe.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ProbeResult(job=job.id, ok=False, error=f"FreeCAD: {problem or 'no result was written'}")
    return ProbeResult(job=job.id, ok=not measured["error"], output=measured["output"], error=measured["error"])


def sweep(root: Path, now: float | None = None) -> int:
    """Remove scratch folders nobody will look at again; returns how many went."""
    gone = 0
    work = root / jobs.WORK
    if not work.is_dir():
        return 0
    for folder in work.iterdir():
        if folder.is_dir() and (now or time.time()) - folder.stat().st_mtime > RUN_KEPT_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)
            gone += 1
    return gone


def _info(job: BuildJob, result: BuildResult) -> sheets.Info:
    decor = DECORS.get(job.decor, DECORS[DEFAULT_DECOR])
    boards = [p.material for p in result.parts if SHEETS[p.material].decorated]
    board = SHEETS[max(set(boards), key=boards.count)].title if boards else ""
    return sheets.Info(
        title=job.title or job.project,
        project=job.project,
        version=job.version,
        date=time.strftime("%d.%m.%Y", time.gmtime(job.created + UTC_OFFSET_HOURS * 3600)),
        width_mm=result.measured["width_mm"],
        height_mm=result.measured["height_mm"],
        depth_mm=result.measured["depth_mm"],
        decor=", ".join(part for part in (board, decor.title.lower()) if part),
        summary=job.summary,
        author=job.author,
        copies=max(1, job.copies),
    )


def _picture(folder: Path, job: BuildJob, result: BuildResult, name: Callable[[str], str]) -> None:
    """The documents of this stage: the A4 sketch, or the album with realistic pictures and 3D files."""
    decor = DECORS.get(job.decor, DECORS[DEFAULT_DECOR])
    sketch = job.quality == "sketch"
    views = [] if sketch else [name(f"_vid-{n}.png") for n in range(1, PHOTO_VIEWS + 1)]
    scene = {
        "parts": [
            {"stl": f"parts/{index:02d}.stl", "code": part.code, "decorated": SHEETS[part.material].decorated}
            for index, part in enumerate(result.parts, start=1)
        ],
        "decor": {"rgb": decor.rgb, "grain": decor.grain},
        "quality": job.quality,
        "files": {"views": views, "thumbnail": "thumbnail.png", "glb": name(".glb"), "usdz": name(".usdz")},
    }
    (folder / "scene.json").write_text(json.dumps(scene), encoding="utf-8")
    (folder / "render.json").unlink(missing_ok=True)
    problem = _run(
        [BLENDER, "-b", "--python", str(HERE / "in_blender.py"), "--", str(folder)], {}, BLENDER_TIMEOUT_SECONDS
    )
    try:
        rendered = json.loads((folder / "render.json").read_text(encoding="utf-8"))
        result.renderer = rendered["renderer"]
    except (OSError, ValueError, KeyError):
        # The line drawings do not need Blender, so the document is still made, without the colour picture.
        result.checks.append(
            Check(name="picture", ok=False, level="warn", detail=f"Blender: {problem or 'no result was written'}")
        )
    drawing = json.loads((folder / "drawing.json").read_text(encoding="utf-8"))
    info = _info(job, result)
    if sketch:
        document = name("_eskiz.pdf")
        sheets.sketch_pdf(folder / document, info, drawing, folder / "thumbnail.png")
        result.files["sketch_pdf"] = document
        role = "sketch"
    else:
        if (folder / name(".glb")).exists():
            result.files.update({"glb": name(".glb"), "usdz": name(".usdz")})
        photos = [folder / view for view in views]
        for index, view in enumerate(views, start=1):
            if (folder / view).exists():
                result.files[f"view_{index}"] = view
        document = name("_albom.pdf")
        sheets.album_pdf(
            folder / document,
            info,
            drawing,
            photos,
            result.parts,
            kit(result.parts, result.contacts, max(1, job.copies)),
            job.assembly,
        )
        result.files["album_pdf"] = document
        role = "album"
    # The first page as a picture, so the chat shows the document without opening it.
    preview = folder / name(f"_{'eskiz' if sketch else 'albom'}")
    problem = _run(
        [PDFTOPPM, "-png", "-r", str(PREVIEW_DPI), "-f", "1", "-l", "1", "-singlefile", str(folder / document),
         str(preview)], {}, 60,
    )  # fmt: skip
    if not problem and preview.with_suffix(".png").exists():
        result.files[role] = preview.with_suffix(".png").name
    else:
        result.checks.append(Check(name="preview", ok=False, level="warn", detail=f"pdftoppm: {problem}"))


def _closed(folder: Path, result: BuildResult, started: float) -> BuildResult:
    """Remove what only the build needed and keep the result next to the files it describes."""
    shutil.rmtree(folder / "parts", ignore_errors=True)
    for backup in folder.glob("*.FCBak"):  # FreeCAD's own copy of a file it saved twice
        backup.unlink(missing_ok=True)
    for scratch in ("job.json", "build.json", "scene.json", "render.json", "drawing.json", "thumbnail.png"):
        (folder / scratch).unlink(missing_ok=True)
    result.seconds = round(time.monotonic() - started, 1)
    (folder / "result.json").write_text(result.model_dump_json(indent=1), encoding="utf-8")
    return result


HEARTBEAT_SECONDS = 5.0


def _keep_beating(root: Path, busy: list[str]) -> None:
    """Luna reads the heartbeat to tell "the worker is busy" from "the worker is gone", so it keeps
    ticking from its own thread while a build blocks the main one."""
    while True:
        try:
            jobs.beat(root, busy=busy[0])
        except OSError:
            logger.warning("could not write the heartbeat")
        time.sleep(HEARTBEAT_SECONDS)


def serve(root: Path = ROOT) -> None:
    os.umask(0o002)  # Luna and the owner's desktop share the projects folder as one group
    for lost in jobs.recover(root):
        logger.warning("job %s was cut off by a restart", lost.job)
    cpus = os.cpu_count() or 1
    busy = [""]
    threading.Thread(target=_keep_beating, args=(root, busy), daemon=True).start()
    logger.info("CAD worker ready, projects in %s", root)
    while True:
        job = jobs.claim(root)
        if job is None:
            time.sleep(IDLE_SECONDS)
            continue
        busy[0] = job.id
        waited = gate.wait_for_turn(root, cpus)
        if isinstance(job, ProbeJob):
            try:
                measured = probe(root, job)
            except Exception as exc:  # one broken job must not stop the queue
                logger.exception("probe %s failed", job.id)
                measured = ProbeResult(job=job.id, ok=False, error=f"worker: {type(exc).__name__}")
            jobs.finish(root, measured)
            busy[0] = ""
            continue
        if isinstance(job, RunJob):
            try:
                ran = run(root, job)
            except Exception as exc:  # one broken job must not stop the queue
                logger.exception("run %s failed", job.id)
                ran = RunResult(job=job.id, ok=False, error=f"worker: {type(exc).__name__}")
            jobs.finish(root, ran)
            busy[0] = ""
            logger.info(
                "run %s: ok=%s, %d parts in %.1f s (waited %.0f s)", job.id, ran.ok, len(ran.parts), ran.seconds, waited
            )
            sweep(root)
            continue
        try:
            result = build(root, job)
        except Exception as exc:  # one broken job must not stop the queue
            logger.exception("job %s failed", job.id)
            result = BuildResult(
                job=job.id, project=job.project, version=job.version, ok=False, error=f"worker: {type(exc).__name__}"
            )
        jobs.finish(root, result)
        busy[0] = ""
        logger.info(
            "job %s %s v%02d: ok=%s in %.1f s (waited %.0f s)",
            job.id, job.project, job.version, result.ok, result.seconds, waited,
        )  # fmt: skip


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    serve()
