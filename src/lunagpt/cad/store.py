"""CAD projects on disk: what was asked, every version built, and which one was approved.

A project is a folder with `project.json` and one folder per version. A version is never rewritten:
a change is a new version, so "the cabinet as it was on Tuesday" can always be opened again.
"""

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from lunagpt.cad import naming
from lunagpt.cad.jobs import Requirements

PROJECT_FILE = "project.json"
SCRIPT_FILE = "model.py"
SEED_FILE = "seed.py"  # in a project made from another: the model it starts from
LEGACY_RESULT = "result.json"
DRAFT_FILE = "draft.json"  # in a version of a piece built from sizes: the answers it was built from
PLAN_FILE = "plan.json"  # in a version the engineer built: the plan it was built from
PROGRESS_FILE = "progress.py"  # in a project being built: the last model of the build that ran, to go on from


Status = Literal["talk", "brief", "sketch", "done", "built"]
STATUS_ORDER: tuple[Status, ...] = ("talk", "brief", "sketch", "done", "built")
MAX_CHAT_TURNS = 60  # what the planner sees of an old conversation; what was agreed is in the plan


class Version(BaseModel):
    number: int
    created: float = Field(default_factory=time.time)
    note: str = ""  # what changed, in the person's words
    ok: bool = False
    approved: bool = False
    stage: Literal["", "sketch", "final"] = ""  # what has been made of it: nothing yet, the sketch, the album
    base: int | None = None  # the version it grew from, when not simply the one before


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class Question(BaseModel):
    """What Luna last asked and is waiting for; kept so the conversation resumes on the same question."""

    text: str
    options: list[str] = Field(default_factory=list)
    recommended: int | None = None  # index into options
    why: str = ""


class Brief(BaseModel):
    """The proposal the person agrees to before anything is built."""

    kind: str = ""  # шкаф, тумба, полка
    room: str = ""
    material: str = "LDSP16"
    description: str = ""
    simplifications: list[str] = Field(default_factory=list)  # where it differs from the photo, and why
    warnings: list[str] = Field(default_factory=list)  # fix it to the wall, a long shelf sags
    not_included: list[str] = Field(default_factory=list)  # asked for, but not part of this project
    copies: int = 1  # how many identical pieces are needed: two equal rows are one model, counted twice


class BasedOn(BaseModel):
    project: str
    version: int
    title: str


class Job(BaseModel):
    """A build that is under way: Luna watches for its result, also after a restart."""

    id: str  # "engineer" for the engineer's work, "piece" for a piece built from sizes
    stage: Literal["sketch", "final"]
    version: int
    attempt: int = 1  # how many times it was started: once more after a restart cut it off
    message: int | None = None  # the "building" message in the person's chat, gone once the build ends
    submitted: float = Field(default_factory=time.time)
    change: str = ""  # what the person asked to change, when this build is an edit
    restore: bool = False  # an earlier version built again as the newest: its own sizes become the project's


class Project(BaseModel):
    id: str  # the folder name, P007-shkaf-prihozhaya
    number: int
    title: str
    owner: int  # the Telegram id of whose project it is; nobody else sees it
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)
    status: Status = "talk"  # the last milestone reached; a build under way is `job`
    archived: bool = False
    requirements: Requirements = Field(default_factory=Requirements)
    decor: str = "white"
    brief: Brief = Field(default_factory=Brief)
    question: Question | None = None
    chat: list[Turn] = Field(default_factory=list)
    photos: list[str] = Field(default_factory=list)  # reference pictures the person sent, inside the folder
    based_on: BasedOn | None = None
    job: Job | None = None
    failure: str = ""  # why the last build did not work, in plain words; empty once one works
    summary: str = ""  # the engineer's one or two sentences about the piece
    assembly: list[str] = Field(default_factory=list)
    versions: list[Version] = Field(default_factory=list)
    # A piece built from sizes (kinds.Draft, dumped): its kind, the answers so far and the next question.
    # Such a project has no consultant and no engineer; nothing in it asks a model.
    piece: dict[str, Any] | None = None
    # A piece the engineer builds from an agreed plan (what assistant/maker_desk.py keeps of it: the
    # contract's fields and the sizes), and what the checker said of the last final build.
    contract: dict[str, Any] | None = None
    made: dict[str, Any] | None = None  # the plan the last finished version was built from
    report: dict[str, Any] = Field(default_factory=dict)

    def latest(self) -> Version | None:
        return self.versions[-1] if self.versions else None

    def next_version(self) -> int:
        return (self.versions[-1].number + 1) if self.versions else 1

    def version(self, number: int) -> Version | None:
        return next((v for v in self.versions if v.number == number), None)

    def say(self, role: Literal["user", "assistant"], text: str) -> None:
        self.chat.append(Turn(role=role, text=text))
        del self.chat[:-MAX_CHAT_TURNS]


def project_dir(root: Path, project_id: str) -> Path:
    return root / project_id


def version_path(root: Path, project_id: str, version: int) -> Path:
    return root / project_id / naming.version_dir(version)


def save(root: Path, project: Project, touch: bool = True) -> None:
    """Write the project; `touch=False` keeps when it was last changed, for a change the person did not make."""
    if touch:
        project.updated = time.time()
    folder = project_dir(root, project.id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{PROJECT_FILE}.{os.getpid()}.tmp"
    tmp.write_text(project.model_dump_json(indent=1), encoding="utf-8")
    os.replace(tmp, folder / PROJECT_FILE)


def load(root: Path, project_id: str) -> Project | None:
    try:
        return Project.model_validate_json((project_dir(root, project_id) / PROJECT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def projects(root: Path, owner: int | None = None) -> list[Project]:
    """Every project by number, newest first; `owner` keeps only one person's."""
    found: list[Project] = []
    if not root.is_dir():
        return found
    for entry in root.iterdir():
        if entry.is_dir() and naming.project_number(entry.name) is not None:
            project = load(root, entry.name)
            if project is not None and (owner is None or project.owner == owner):
                found.append(project)
    return sorted(found, key=lambda p: p.number, reverse=True)


def create(root: Path, title: str, owner: int) -> Project:
    """A new project with the next free number. The folder is made with mkdir, which fails if it is
    taken, so two people starting at once never get one number."""
    root.mkdir(parents=True, exist_ok=True)
    while True:
        taken = [n for n in (naming.project_number(e.name) for e in root.iterdir() if e.is_dir()) if n is not None]
        number = max(taken, default=0) + 1
        project_id = naming.project_id(number, title)
        try:
            project_dir(root, project_id).mkdir()
        except FileExistsError:
            continue
        project = Project(id=project_id, number=number, title=title.strip(), owner=owner)
        save(root, project)
        return project


def add_version(root: Path, project: Project, script: str, note: str = "", base: int | None = None) -> Version:
    """Reserve the next version and keep its model script; the build fills the folder."""
    version = Version(number=project.next_version(), note=note, base=base)
    folder = version_path(root, project.id, version.number)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / SCRIPT_FILE).write_text(script, encoding="utf-8")
    project.versions.append(version)
    save(root, project)
    return version


def script_of(root: Path, project_id: str, version: int) -> str | None:
    try:
        return (version_path(root, project_id, version) / SCRIPT_FILE).read_text(encoding="utf-8")
    except OSError:
        return None


def legacy(root: Path, project_id: str, version: int) -> bool:
    """Whether a version was built by the first way of «🏗 Проекты», whose model scripts today's engineer
    cannot run: only that way left a result.json in a version's folder."""
    return (version_path(root, project_id, version) / LEGACY_RESULT).is_file()


def restore(root: Path, project: Project, number: int) -> Version | None:
    """An earlier version made the newest again, as a copy with its own number: nothing built since is
    lost, and the files carry the new number like any other version's."""
    source = project.version(number)
    if source is None or not source.ok:
        return None
    version = Version(
        number=project.next_version(), note=f"как версия {number}", ok=True, stage=source.stage,
        approved=source.approved, base=number,
    )  # fmt: skip
    folder = version_path(root, project.id, version.number)
    folder.mkdir(parents=True, exist_ok=False)
    old, new = naming.version_file(project.id, number, ""), naming.version_file(project.id, version.number, "")
    for path in version_path(root, project.id, number).iterdir():
        target = folder / (new + path.name[len(old) :] if path.name.startswith(old) else path.name)
        if path.is_dir():
            shutil.copytree(path, target)
        else:
            shutil.copyfile(path, target)
    project.versions.append(version)
    save(root, project)
    return version


def removable(project: Project) -> bool:
    """Whether a project is only a draft: nothing was ever built in it and nothing is being built."""
    return not built_versions(project) and project.job is None


def remove(root: Path, project: Project) -> bool:
    """Delete a draft for good. A project with a built version is never deleted, only put away."""
    if not removable(project):
        return False
    shutil.rmtree(project_dir(root, project.id), ignore_errors=True)
    return True


Shelf = Literal["active", "done", "archive"]


def shelf_of(project: Project) -> Shelf:
    """Where a project is listed: in work, finished, or put away."""
    if project.archived:
        return "archive"
    return "done" if project.status in ("done", "built") else "active"


def listing(root: Path, owner: int, shelf: Shelf) -> list[Project]:
    """One person's projects on one shelf, the most recently touched first."""
    mine = [p for p in projects(root, owner) if shelf_of(p) == shelf]
    return sorted(mine, key=lambda p: p.updated, reverse=True)


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^0-9a-zа-яё]+", text.lower()) if len(w) > 1]


def find(root: Path, owner: int, query: str) -> list[Project]:
    """One person's projects that match every word of the query, archive included, best match first.
    A word matches by its first letters, so «тумбы» finds «Тумба» and «прихож» finds «прихожую»."""
    wanted = [w if any(ch.isdigit() for ch in w) else w[: max(3, len(w) - 2)] for w in _words(query)]
    if not wanted:
        return []
    found = []
    for project in projects(root, owner):
        title = _words(project.title)
        rest = _words(" ".join((project.brief.kind, project.brief.room, project.brief.description, project.id)))
        if all(any(word.startswith(stem) for word in title + rest) for stem in wanted):
            in_title = sum(any(word.startswith(stem) for word in title) for stem in wanted)
            found.append((-in_title, project.archived, -project.updated, project))
    return [item[3] for item in sorted(found, key=lambda item: item[:3])]


def add_photo(root: Path, project: Project, data: bytes, extension: str = "jpg") -> str:
    """Keep a reference picture inside the project; returns its path relative to the project folder."""
    folder = project_dir(root, project.id) / "refs"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"refs/{len(project.photos) + 1:02d}.{extension}"
    (project_dir(root, project.id) / name).write_bytes(data)
    project.photos.append(name)
    save(root, project)
    return name


def seed_of(root: Path, project_id: str) -> str | None:
    """The model a project made from another starts from; None for a project made from nothing."""
    try:
        return (project_dir(root, project_id) / SEED_FILE).read_text(encoding="utf-8")
    except OSError:
        return None


def keep_progress(root: Path, project_id: str, script: str) -> None:
    """The last model of a build under way that ran: a build cut off by a restart goes on from it."""
    path = project_dir(root, project_id) / PROGRESS_FILE
    tmp = path.with_name(f".{PROGRESS_FILE}.tmp")
    tmp.write_text(script, encoding="utf-8")
    tmp.replace(path)


def progress_of(root: Path, project_id: str) -> str | None:
    try:
        return (project_dir(root, project_id) / PROGRESS_FILE).read_text(encoding="utf-8") or None
    except OSError:
        return None


def drop_progress(root: Path, project_id: str) -> None:
    (project_dir(root, project_id) / PROGRESS_FILE).unlink(missing_ok=True)


def note_job_message(root: Path, project_id: str, message_id: int) -> None:
    """The "building" message of the build under way, so a restart can take it from the chat."""
    project = load(root, project_id)
    if project is not None and project.job is not None:
        project.job.message = message_id
        save(root, project, touch=False)


def built_versions(project: Project) -> list[Version]:
    """The versions a person can look at; one the checks refused is not shown as a version."""
    return [version for version in project.versions if version.ok]
