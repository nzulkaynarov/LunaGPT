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

from lunagpt.cad import gate, jobs, naming, store
from lunagpt.cad.dxf_check import outline_problem
from lunagpt.cad.jobs import BuildJob, BuildResult, Check, Contact, Part
from lunagpt.cad.kit import cut_list_csv
from lunagpt.cad.materials import DECORS, DEFAULT_DECOR, SHEETS

logger = logging.getLogger("lunagpt.cad.worker")

ROOT = Path(os.environ.get("CAD_PROJECTS", "/data/cad-projects"))
FREECAD = os.environ.get("CAD_FREECAD", "/opt/freecad/usr/bin/freecadcmd")
BLENDER = os.environ.get("CAD_BLENDER", "/opt/blender/blender")
HERE = Path(__file__).parent
FREECAD_TIMEOUT_SECONDS = 180
BLENDER_TIMEOUT_SECONDS = 900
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
    result.parts = [Part(**p) for p in built["parts"]]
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


def _picture(folder: Path, job: BuildJob, result: BuildResult, name: Callable[[str], str]) -> None:
    decor = DECORS.get(job.decor, DECORS[DEFAULT_DECOR])
    sketch = job.quality == "sketch"
    views = [] if sketch else [name(f"_vid-{n}.png") for n in range(1, PHOTO_VIEWS + 1)]
    sheet = name("_eskiz.png")
    scene = {
        "parts": [
            {"stl": f"parts/{index:02d}.stl", "code": part.code, "decorated": SHEETS[part.material].decorated}
            for index, part in enumerate(result.parts, start=1)
        ],
        "decor": {"rgb": decor.rgb, "grain": decor.grain},
        "quality": job.quality,
        "files": {"views": views, "sheet": sheet, "glb": name(".glb"), "usdz": name(".usdz")},
    }
    (folder / "scene.json").write_text(json.dumps(scene), encoding="utf-8")
    (folder / "render.json").unlink(missing_ok=True)
    problem = _run(
        [BLENDER, "-b", "--python", str(HERE / "in_blender.py"), "--", str(folder)], {}, BLENDER_TIMEOUT_SECONDS
    )
    try:
        rendered = json.loads((folder / "render.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result.checks.append(
            Check(name="picture", ok=False, level="warn", detail=f"Blender: {problem or 'no result was written'}")
        )
        return
    result.renderer = rendered["renderer"]
    if sketch:
        if (folder / sheet).exists():
            result.files["sketch"] = sheet
        return
    result.files.update({"glb": name(".glb"), "usdz": name(".usdz")})
    for index, view in enumerate(views, start=1):
        if (folder / view).exists():
            result.files[f"view_{index}"] = view


def _closed(folder: Path, result: BuildResult, started: float) -> BuildResult:
    """Remove what only the build needed and keep the result next to the files it describes."""
    shutil.rmtree(folder / "parts", ignore_errors=True)
    for scratch in ("job.json", "build.json", "scene.json", "render.json"):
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
