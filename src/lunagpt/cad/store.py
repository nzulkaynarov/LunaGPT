"""CAD projects on disk: what was asked, every version built, and which one was approved.

A project is a folder with `project.json` and one folder per version. A version is never rewritten:
a change is a new version, so "the cabinet as it was on Tuesday" can always be opened again.
"""

import os
import time
from pathlib import Path

from pydantic import BaseModel, Field

from lunagpt.cad import naming
from lunagpt.cad.jobs import Requirements

PROJECT_FILE = "project.json"
SCRIPT_FILE = "model.py"


class Version(BaseModel):
    number: int
    created: float = Field(default_factory=time.time)
    note: str = ""  # what changed, in the person's words
    ok: bool = False
    approved: bool = False


class Project(BaseModel):
    id: str  # the folder name, P007-shkaf-prihozhaya
    number: int
    title: str
    owner: int  # the Telegram id of who started it
    created: float = Field(default_factory=time.time)
    requirements: Requirements = Field(default_factory=Requirements)
    decor: str = "white"
    brief: str = ""  # the proposal the person approved, as shown to them
    answers: dict[str, str] = Field(default_factory=dict)  # what the person said while it was discussed
    versions: list[Version] = Field(default_factory=list)

    def latest(self) -> Version | None:
        return self.versions[-1] if self.versions else None

    def next_version(self) -> int:
        return (self.versions[-1].number + 1) if self.versions else 1


def project_dir(root: Path, project_id: str) -> Path:
    return root / project_id


def version_path(root: Path, project_id: str, version: int) -> Path:
    return root / project_id / naming.version_dir(version)


def save(root: Path, project: Project) -> None:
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
    """Every project, newest first; `owner` keeps only one person's."""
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


def add_version(root: Path, project: Project, script: str, note: str = "") -> Version:
    """Reserve the next version and keep its model script; the build fills the folder."""
    version = Version(number=project.next_version(), note=note)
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
