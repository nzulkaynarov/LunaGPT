"""Who goes first when the server is loaded: the CAD job or everything else.

The owner's switch is in HomeSec («🖥 Сервер» → «⚡ Приоритет ПК»). Luna gets the choice in the answer
to its heartbeat and writes it to one small file on the projects volume, which the worker reads. Two
positions:

- "cad":    a build starts at once, whatever else is running;
- "others": a build waits until the server has room (free memory and an idle enough processor),
            and after MAX_WAIT_SECONDS starts anyway, so nothing waits forever.

A build needs about 2 GB and a minute of processor time (measured 2026-12-04), so "room" is modest.
"""

import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from lunagpt.cad.jobs import QUEUE

Mode = Literal["cad", "others"]
MODE_FILE = "priority"
DEFAULT_MODE: Mode = "others"
MIN_AVAILABLE_GB = 4.0
MAX_LOAD_PER_CPU = 1.0
MAX_WAIT_SECONDS = 15 * 60
POLL_SECONDS = 5.0


def mode(root: Path) -> Mode:
    try:
        text = (root / QUEUE / MODE_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_MODE
    return "cad" if text == "cad" else "others"


def set_mode(root: Path, value: Mode) -> None:
    (root / QUEUE).mkdir(parents=True, exist_ok=True)
    (root / QUEUE / MODE_FILE).write_text(value, encoding="utf-8")


def apply_choice(root: Path, value: object) -> bool:
    """Put the owner's choice from HomeSec in force here; True when it changed something. An absent or
    unknown value is ignored, and so is a host where the projects folder does not exist."""
    if value not in ("cad", "others") or not root.is_dir() or mode(root) == value:
        return False
    set_mode(root, "cad" if value == "cad" else "others")
    return True


def available_gb(meminfo: str) -> float:
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def has_room(meminfo: str, loadavg: str, cpus: int) -> bool:
    """Enough free memory and a processor that is not already queueing work."""
    load = float(loadavg.split()[0])
    return available_gb(meminfo) >= MIN_AVAILABLE_GB and load <= MAX_LOAD_PER_CPU * max(cpus, 1)


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def wait_for_turn(
    root: Path,
    cpus: int,
    read: Callable[[str], str] = _read,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> float:
    """Block until the job may start; returns the seconds waited. The mode is read on every round, so
    flipping the switch to "cad" releases a job that is already waiting."""
    started = clock()
    while True:
        waited = clock() - started
        if mode(root) == "cad" or waited >= MAX_WAIT_SECONDS:
            return waited
        try:
            if has_room(read("/proc/meminfo"), read("/proc/loadavg"), cpus):
                return waited
        except (OSError, ValueError, IndexError):
            return waited  # the load cannot be read here, so it cannot be a reason to wait
        sleep(POLL_SECONDS)
