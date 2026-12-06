"""Luna's image carries only the project's runtime dependencies: the libraries that draw PDFs and pictures
are the CAD worker's. A module of Luna's that imports one of them stops her from starting, and the deploy
rolls back without a word in the chat, so it is caught here instead."""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER_ONLY = {"PIL", "reportlab", "ezdxf", "pypdf"}  # in the dev group and the worker's image, not Luna's

BLOCKED = f"""
import sys
class Missing:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {sorted(WORKER_ONLY)!r}:
            raise ModuleNotFoundError(f"No module named {{name!r}} in Luna's image")
        return None
sys.meta_path.insert(0, Missing())
import lunagpt.assistant.__main__
"""


def test_the_worker_only_libraries_are_not_luna_dependencies() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    named = {re.split(r"[\[<>=~ ]", dependency)[0].lower() for dependency in project["dependencies"]}
    assert not named & {"pillow", "reportlab", "ezdxf", "pypdf"}


def test_luna_starts_without_the_libraries_only_the_cad_worker_has() -> None:
    done = subprocess.run([sys.executable, "-c", BLOCKED], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
