#!/usr/bin/env python3
"""What scripts/deploy.sh waits for before it restarts Luna: builds under way in «🏗 Проекты».

Prints one line per build (the project's folder and what is being made) and per state of the CAD worker's
queue that holds jobs; prints nothing when all is quiet. Standard library only: it runs on the host.

    python3 scripts/builds_under_way.py /data/cad-projects
"""

import json
import sys
from pathlib import Path


def under_way(root: Path) -> list[str]:
    lines: list[str] = []
    for path in sorted(root.glob("*/project.json")):
        try:
            job = json.loads(path.read_text(encoding="utf-8")).get("job")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(job, dict):
            lines.append(f"{path.parent.name}: {job.get('stage', '?')}")
    for state in ("pending", "running"):
        count = len(list((root / ".queue" / state).glob("*.json")))
        if count:
            lines.append(f"CAD worker, {state}: {count}")
    return lines


if __name__ == "__main__":
    for line in under_way(Path(sys.argv[1] if len(sys.argv) > 1 else "/data/cad-projects")):
        print(line)
