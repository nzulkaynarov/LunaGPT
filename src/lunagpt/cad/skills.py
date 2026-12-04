"""Skills: what the engineer knows about a field, kept as text it reads when a task calls for it.

A skill is knowledge, not a gate. The engineer builds anything it is asked to; a skill only saves it from
working a known craft out from first principles. Each is a folder with SKILL.md: a name and a one-line
description in the front matter, the knowledge below. The engineer always sees the names and descriptions
and reads a body only when it decides the task needs it, so adding a skill costs nothing on other tasks.
"""

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

SKILLS_DIR = Path(__file__).with_name("skills")
_FRONT = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str


@cache
def all_skills(folder: Path = SKILLS_DIR) -> tuple[Skill, ...]:
    found = []
    for path in sorted(folder.glob("*/SKILL.md")):
        match = _FRONT.match(path.read_text(encoding="utf-8"))
        if match is None:
            continue
        fields = dict(line.split(":", 1) for line in match.group(1).splitlines() if ":" in line)
        name, description = fields.get("name", "").strip(), fields.get("description", "").strip()
        if name and description:
            found.append(Skill(name=name, description=description, body=match.group(2).strip()))
    return tuple(found)


def index(skills: tuple[Skill, ...]) -> str:
    """What the engineer always sees: one line per skill."""
    return "\n".join(f"- {skill.name}: {skill.description}" for skill in skills)


def body_of(skills: tuple[Skill, ...], name: str) -> str | None:
    return next((skill.body for skill in skills if skill.name == name.strip()), None)
