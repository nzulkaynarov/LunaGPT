#!/usr/bin/env python3
"""Keep the development sessions' memory limit at what the machine can really give them.

Claude sessions run in dev.slice with per-project limits (deploy/pc/*.slice). Those limits were
fixed numbers, while about 12 GB lives outside them and comes and goes: RailTech's acceptance
stack in Docker, the Home Assistant virtual machine, Luna's own containers. On 2026-12-22 the
limits added up to more than the machine had left, so it ran out as a whole: minutes of
thrashing with everything frozen, then the kernel killing across the machine.

This service moves dev.slice's limit every few seconds to "what the sessions hold now plus what
is still free, minus a reserve for the home". When the rest of the machine grows, the sessions
stop growing first: a run that asks for more than is left hits the limit and the kernel stops one
process inside dev.slice, a test run marked by oom-priority, early and without freezing Home
Assistant or Luna.

The limit never goes below what the sessions already hold. A limit written under the usage makes
the kernel kill one process after another without waiting for the memory to come back; in a
sandbox it took the unmarked process along with the marked one.

The user manager owns its cgroup subtree, so no privileges are needed. Stdlib only.
"""

import contextlib
import os
import signal
import sys
import threading
from pathlib import Path

GB = 1024**3
RESERVE_GB = 2.5  # stays free for the home whatever the sessions do
FLOOR_GB = 8.0  # the sessions are never squeezed below this
CEILING_GB = 26.0  # the limit when nothing else needs memory; matches deploy/pc/dev.slice
STEP_GB = 0.5  # smaller moves are not worth a write
SLACK_GB = 0.75  # kept above the usage, for what is allocated between the reading and the write
EVERY_S = 5


def available_bytes(meminfo: str) -> int:
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise ValueError("no MemAvailable")


def file_bytes(stat: str) -> int:
    """Page cache the group holds: the kernel gives it back on demand, and counts it as available."""
    return sum(
        int(line.split()[1]) for line in stat.splitlines() if line.split()[0] in ("active_file", "inactive_file")
    )


def budget(current: int, cached: int, available: int) -> int:
    """The limit for dev.slice: what it cannot give back, plus everything still available, minus
    the reserve. Its own page cache is inside "available" already, so it is not counted twice.
    Never under what it holds now: the sessions stop growing, nothing is taken from them."""
    room = (current - cached) + available - int(RESERVE_GB * GB)
    wanted = int(min(max(room, FLOOR_GB * GB), CEILING_GB * GB))
    return max(wanted, current + int(SLACK_GB * GB))


def worth_writing(limit: int | None, wanted: int) -> bool:
    return limit is None or abs(limit - wanted) >= STEP_GB * GB


def _limit(text: str) -> int | None:
    text = text.strip()
    return None if text == "max" else int(text)


def one_pass(group: Path, meminfo: Path = Path("/proc/meminfo")) -> int | None:
    """Moves the limit when it is off by a step; returns the new limit, or None when left alone."""
    current = int((group / "memory.current").read_text())
    wanted = budget(current, file_bytes((group / "memory.stat").read_text()), available_bytes(meminfo.read_text()))
    if not worth_writing(_limit((group / "memory.max").read_text()), wanted):
        return None
    (group / "memory.max").write_text(str(wanted))
    return wanted


def main() -> None:
    uid = os.getuid()
    group = Path(
        os.environ.get("DEV_BUDGET_CGROUP")
        or f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/dev.slice"
    )
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    squeezed = False
    while not stop.is_set():
        try:
            new = one_pass(group)
            if new is not None:
                held = int((group / "memory.current").read_text())
                now_squeezed = new <= held + (SLACK_GB + STEP_GB) * GB
                if now_squeezed != squeezed:  # one line per episode, not one per write
                    state = "short of memory, sessions may not grow past" if now_squeezed else "room again, limit"
                    print(f"dev-budget: {state} {new / GB:.1f} GB", file=sys.stderr, flush=True)
                    squeezed = now_squeezed
        except (OSError, ValueError) as exc:  # no session is open yet, or the group is gone
            if not isinstance(exc, FileNotFoundError):
                print(f"dev-budget: {exc}", file=sys.stderr, flush=True)
        stop.wait(EVERY_S)
    with contextlib.suppress(OSError):
        (group / "memory.max").write_text(str(int(CEILING_GB * GB)))  # leave the static limit behind


if __name__ == "__main__":
    main()
