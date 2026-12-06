"""Build jobs and their results, and the file queue between Luna and the CAD worker.

The worker container has no network, so the two sides meet in one folder of the projects volume:

    .queue/pending/<id>.json   Luna wrote it; the oldest goes first
    .queue/running/<id>.json   the worker took it
    .queue/done/<id>.json      the result; Luna reads it and removes it

A file moves between the folders by rename, which is atomic on one filesystem: a job is never seen half
written and never taken twice.
"""

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

QUEUE = ".queue"
STATES = ("pending", "running", "done")


class Requirements(BaseModel):
    """The overall size the person asked for; a missing side is not checked."""

    width_mm: float | None = None
    height_mm: float | None = None
    depth_mm: float | None = None
    tolerance_mm: float = 1.0


class BuildJob(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    project: str  # the project's folder name
    version: int
    script: str  # the model, written against the helpers in in_freecad.py
    requirements: Requirements = Field(default_factory=Requirements)
    decor: str = "white"
    # "sketch": the A4 sketch with the views drawn as lines, seconds; "final": the album with realistic
    # pictures and the 3D files, minutes. The expensive one runs after the person agreed to the sketch.
    quality: Literal["sketch", "final"] = "sketch"
    title: str = ""  # the project's name as the person sees it, for the printed pages
    copies: int = 1  # identical pieces to make: the cut list and the shopping list count every one
    author: str = ""  # whose project it is, as Luna calls the person; printed on every page
    summary: str = ""  # one or two plain sentences about the piece
    assembly: list[str] = Field(default_factory=list)  # the assembly steps, for the album
    created: float = Field(default_factory=time.time)


class Check(BaseModel):
    name: str
    ok: bool
    level: Literal["error", "warn"] = "error"
    detail: str = ""


class Part(BaseModel):
    code: str
    title: str
    material: str
    kind: str  # panel, shelf (removable), back, door
    length_mm: float
    width_mm: float
    thickness_mm: float
    edges_long: int = 0  # how many of the two long edges get edge banding
    edges_short: int = 0
    quantity: int = 1


class Contact(BaseModel):
    """Two parts that touch, and for how long: a joint to fasten."""

    a: str
    b: str
    length_mm: float


class BuildResult(BaseModel):
    job: str
    project: str
    version: int
    ok: bool  # built and every error-level check passed
    error: str = ""  # why nothing was built: the script failed, a timeout
    measured: dict[str, float] = Field(default_factory=dict)  # width_mm, height_mm, depth_mm
    checks: list[Check] = Field(default_factory=list)
    parts: list[Part] = Field(default_factory=list)
    contacts: list[Contact] = Field(default_factory=list)
    files: dict[str, str] = Field(default_factory=dict)  # role -> path inside the version folder
    renderer: str = ""
    seconds: float = 0.0

    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and c.level == "error"]


WORK = ".work"  # scratch folders of run jobs: a model being worked on, before it is anyone's version


class RunJob(BaseModel):
    """One round of an engineer's work: run this script, measure what it made, picture it from three
    sides. It belongs to no project yet; its files live in a scratch folder named after the job."""

    kind: Literal["run"] = "run"
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    script: str
    # What the title blocks of the drawings say.
    title: str = ""
    author: str = ""
    code: str = ""
    date: str = ""  # ДД.ММ.ГГ where the person is; the worker's own clock runs on UTC
    # What the passport for people says beside the pictures: the piece in a few lines, and warnings.
    facts: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)  # how to assemble it, for the passport's last sheet
    created: float = Field(default_factory=time.time)


class Shown(BaseModel):
    """One part of whatever was built, as the kernel measured it."""

    name: str
    color: list[float] = Field(default_factory=lambda: [0.8, 0.8, 0.8])
    material: str = ""
    note: str = ""
    size_mm: list[float]
    at_mm: list[float]
    volume_cm3: float = 0.0
    valid: bool = True
    solids: int = 1
    # What a bounding box hides: true size when turned, holes and rods, outlines at three heights, slopes.
    features: dict[str, Any] = Field(default_factory=dict)


class ProbeJob(BaseModel):
    """A measurement someone wants taken on a model that was already run: a short script with the parts
    at hand. It is how a checker measures for itself what the standard report does not give."""

    kind: Literal["probe"] = "probe"
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    folder: str  # the scratch folder of the run, inside the projects folder
    script: str
    created: float = Field(default_factory=time.time)


class ProbeResult(BaseModel):
    job: str
    ok: bool
    output: str = ""  # what the script printed
    error: str = ""


class Paper(BaseModel):
    """The drawings a run produced from its model, and what they leave unsaid."""

    file: str = ""  # the PDF, as a path inside the projects folder
    pages: list[str] = Field(default_factory=list)  # its pages as pictures
    sheets: list[dict[str, str]] = Field(default_factory=list)  # what each page is: document, title, scale
    positions: int = 0  # lines of the specification
    not_shown: list[str] = Field(default_factory=list)  # positions no view lets a maker find
    drawn: list[str] = Field(default_factory=list)  # parts that have a drawing of their own
    plain: int = 0  # positions that need none: plain rectangles and discs
    error: str = ""  # the model is fine but its drawings could not be made
    passport: str = ""  # the sheets for people, as a path inside the projects folder
    passport_sheets: list[dict[str, str]] = Field(default_factory=list)
    passport_error: str = ""  # the strict set stands even when the passport could not be made
    pictures: list[str] = Field(default_factory=list)  # the piece in a room: as it stands, and in use


class RunResult(BaseModel):
    job: str
    ok: bool  # the script ran and showed something; whether it is what was asked is for the checker
    error: str = ""
    overall_mm: dict[str, float] = Field(default_factory=dict)  # x, y, z
    parts: list[Shown] = Field(default_factory=list)
    intersections: list[str] = Field(default_factory=list)
    pairs_checked: bool = True
    floating: list[str] = Field(default_factory=list)  # parts held by nothing: no part, floor or wall
    looks: list[str] = Field(default_factory=list)  # pictures, as paths inside the projects folder
    paper: Paper = Field(default_factory=Paper)
    folder: str = ""  # the scratch folder, inside the projects folder
    seconds: float = 0.0


def work_dir(root: Path, job_id: str) -> Path:
    return root / WORK / job_id


def _dir(root: Path, state: str) -> Path:
    return root / QUEUE / state


def prepare(root: Path) -> None:
    for state in STATES:
        _dir(root, state).mkdir(parents=True, exist_ok=True)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def submit(root: Path, job: "BuildJob | RunJob | ProbeJob") -> None:
    prepare(root)
    _write_atomic(_dir(root, "pending") / f"{job.id}.json", job.model_dump_json())


def _parse(text: str) -> "BuildJob | RunJob | ProbeJob":
    """A job file says what kind it is; one that does not is a build, as before the other kinds existed."""
    kind = json.loads(text).get("kind")
    if kind == "run":
        return RunJob.model_validate_json(text)
    if kind == "probe":
        return ProbeJob.model_validate_json(text)
    return BuildJob.model_validate_json(text)


def claim(root: Path) -> "BuildJob | RunJob | ProbeJob | None":
    """Take the oldest pending job, or None. Safe against a second worker: the rename decides."""
    pending = sorted(_dir(root, "pending").glob("*.json"), key=lambda p: (p.stat().st_mtime, p.name))
    for path in pending:
        target = _dir(root, "running") / path.name
        try:
            os.rename(path, target)
        except FileNotFoundError:
            continue
        try:
            return _parse(target.read_text(encoding="utf-8"))
        except (ValueError, AttributeError):
            target.unlink(missing_ok=True)  # not a job; nothing can be reported for it
    return None


def finish(root: Path, result: "BuildResult | RunResult | ProbeResult") -> None:
    _write_atomic(_dir(root, "done") / f"{result.job}.json", result.model_dump_json())
    (_dir(root, "running") / f"{result.job}.json").unlink(missing_ok=True)


def take_result(root: Path, job_id: str) -> BuildResult | None:
    """The result of a job once it is there; reading it removes it from the queue."""
    path = _dir(root, "done") / f"{job_id}.json"
    try:
        result = BuildResult.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    path.unlink(missing_ok=True)
    return result


def take_probe(root: Path, job_id: str) -> ProbeResult | None:
    path = _dir(root, "done") / f"{job_id}.json"
    try:
        result = ProbeResult.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    path.unlink(missing_ok=True)
    return result


def take_run(root: Path, job_id: str) -> RunResult | None:
    """The result of a run job once it is there; reading it removes it from the queue."""
    path = _dir(root, "done") / f"{job_id}.json"
    try:
        result = RunResult.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    path.unlink(missing_ok=True)
    return result


def position(root: Path, job_id: str) -> int | None:
    """How many jobs are ahead in the queue; 0 while it runs; None when it is neither pending nor running."""
    if (_dir(root, "running") / f"{job_id}.json").exists():
        return 0
    pending = sorted(_dir(root, "pending").glob("*.json"), key=lambda p: (p.stat().st_mtime, p.name))
    names = [p.stem for p in pending]
    if job_id not in names:
        return None
    return names.index(job_id) + len(list(_dir(root, "running").glob("*.json")))


def recover(root: Path) -> list[BuildResult]:
    """After a worker restart: a job found running was cut off mid-way, so it is reported as failed."""
    prepare(root)
    lost = []
    for path in _dir(root, "running").glob("*.json"):
        try:
            job = _parse(path.read_text(encoding="utf-8"))
        except (ValueError, AttributeError):
            path.unlink(missing_ok=True)
            continue
        if isinstance(job, RunJob):
            finish(root, RunResult(job=job.id, ok=False, error="worker restarted during the run"))
            continue
        if isinstance(job, ProbeJob):
            finish(root, ProbeResult(job=job.id, ok=False, error="worker restarted during the measurement"))
            continue
        result = BuildResult(
            job=job.id, project=job.project, version=job.version, ok=False, error="worker restarted during the build"
        )
        finish(root, result)
        lost.append(result)
    return lost


HEARTBEAT = "worker.json"
HEARTBEAT_STALE_SECONDS = 30.0


def beat(root: Path, busy: str = "") -> None:
    _write_atomic(root / QUEUE / HEARTBEAT, json.dumps({"at": time.time(), "busy": busy}))


def worker_alive(root: Path, now: float | None = None) -> bool:
    try:
        at = float(json.loads((root / QUEUE / HEARTBEAT).read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return (now if now is not None else time.time()) - at < HEARTBEAT_STALE_SECONDS
