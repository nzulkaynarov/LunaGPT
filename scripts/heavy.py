#!/usr/bin/env python3
"""Run a heavy command when this PC has room for it: `heavy -- uv run pytest`.

Several Claude sessions work on this machine at once, each for its own project. Full test suites,
builds, end-to-end runs and renders used to start whenever a session wanted, and on 2026-12-22
they ran the whole machine out of memory six times in an hour. This is the queue they share.

A run waits until enough memory is free and the processors are not already queueing work. The
runs that are already going keep the room they asked for and have not taken yet: on 2026-12-24
three runs entered within an hour while 17 GB was free, grew later and ran the machine dry.
RailTech goes ahead of the other projects, then first come, first served. Nobody waits forever:
after `--wait` minutes the run starts anyway, three times later while another run is going.

The command replaces this process, so its output, exit code and signals are its own.
`heavy --status` shows who runs and who waits. HEAVY_OFF=1 skips the queue. Stdlib only.
"""

import argparse
import fcntl
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

NEED_GB = 8.0  # what a run is assumed to take unless it says otherwise; real suites took 6 and more
RESERVE_GB = 2.0  # kept free for the home: Luna, Home Assistant, databases
MAX_LOAD_PER_CPU = 2.0
SETTLE_S = 20.0
WAIT_MIN = 20.0
BUSY_WAIT_FACTOR = 3.0  # how much longer to wait while another run is going and room is short
POLL_S = 3.0
FIRST = ("RailTech_Platform",)  # projects that go ahead of the rest
PROJECTS = Path.home() / "projects"


@dataclass(frozen=True)
class Ticket:
    pid: int
    project: str
    command: str
    priority: int
    since: float  # wall clock, so tickets of different processes compare
    need_gb: float
    running: bool = False


def queue_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(os.environ.get("HEAVY_QUEUE_DIR") or f"{base}/heavy-queue")


def project_of(cwd: Path) -> str:
    """The folder under ~/projects the command runs in; a worktree counts as its project."""
    try:
        return cwd.resolve().relative_to(PROJECTS).parts[0]
    except (ValueError, IndexError):
        return cwd.name or "?"


def priority_of(project: str) -> int:
    return 0 if project in FIRST else 1


def available_gb(meminfo: str) -> float:
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def has_room(meminfo: str, loadavg: str, cpus: int, need_gb: float, held_gb: float = 0.0) -> bool:
    """Memory for the run on top of the home's reserve and of what going runs still hold; processors not swamped."""
    load = float(loadavg.split()[0])
    return available_gb(meminfo) - held_gb >= need_gb + RESERVE_GB and load <= MAX_LOAD_PER_CPU * max(cpus, 1)


def tree_rss_gb(root: int, proc: Path = Path("/proc")) -> float:
    """Memory held by a process and everything it started, as far as the process tree shows it.

    Containers a run starts through Docker are not its children, so they count as not taken yet
    and the run keeps its whole room: the queue then errs towards waiting.
    """
    children: dict[int, list[int]] = {}
    rss: dict[int, int] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
            pid, parent, pages = int(entry.name), int(fields[1]), int(fields[21])
        except (OSError, ValueError, IndexError):
            continue  # gone while we looked
        children.setdefault(parent, []).append(pid)
        rss[pid] = pages
    total, todo = 0, [root]
    while todo:
        pid = todo.pop()
        total += rss.get(pid, 0)
        todo.extend(children.get(pid, ()))
    return total * os.sysconf("SC_PAGE_SIZE") / 1024**3


def held_gb(tickets: Sequence[Ticket], taken: Callable[[int], float]) -> float:
    """Room the going runs asked for and have not taken yet."""
    return sum(max(0.0, t.need_gb - taken(t.pid)) for t in tickets if t.running)


def next_up(tickets: Sequence[Ticket]) -> Ticket | None:
    """Who is let in next: the first project's runs, then the longest waiting."""
    waiting = [t for t in tickets if not t.running]
    return min(waiting, key=lambda t: (t.priority, t.since, t.pid), default=None)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_tickets(folder: Path, alive: Callable[[int], bool] = _alive) -> list[Ticket]:
    """Tickets of processes that still exist; the rest are swept away."""
    out = []
    for path in sorted(folder.glob("*.json")):
        try:
            ticket = Ticket(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue  # being written, or not ours
        if alive(ticket.pid):
            out.append(ticket)
        else:
            path.unlink(missing_ok=True)
    return out


def write_ticket(folder: Path, ticket: Ticket) -> None:
    partial = folder / f".{ticket.pid}.partial"
    partial.write_text(json.dumps(asdict(ticket), ensure_ascii=False), encoding="utf-8")
    partial.replace(folder / f"{ticket.pid}.json")


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def try_enter(
    folder: Path,
    me: Ticket,
    now: float,
    cpus: int,
    read: Callable[[str], str] = _read,
    alive: Callable[[int], bool] = _alive,
    taken: Callable[[int], float] = tree_rss_gb,
) -> tuple[bool, str]:
    """One look at the queue under its lock. Returns (let in, why not); a reason ending in "held" means going runs."""
    stamp = folder / "admitted"
    with (folder / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tickets = read_tickets(folder, alive)
        first = next_up(tickets)
        if first is not None and first.pid != me.pid:
            return False, f"behind {first.project}"
        try:
            since_last = now - stamp.stat().st_mtime
        except OSError:
            since_last = SETTLE_S
        # a run that is still going has not shown its full size yet; one that is over has given it back
        if any(t.running for t in tickets) and 0 <= since_last < SETTLE_S:
            return False, "another run has just started"
        try:
            meminfo, loadavg = read("/proc/meminfo"), read("/proc/loadavg")
            held = held_gb(tickets, taken)
            if not has_room(meminfo, loadavg, cpus, me.need_gb, held):
                free, load = available_gb(meminfo), loadavg.split()[0]
                why = f"{free:.1f} GB free of the {me.need_gb + RESERVE_GB:.0f} needed, load {load}"
                return False, f"{why}, {held:.1f} GB held" if held > 0 else why
        except (OSError, ValueError, IndexError):
            pass  # the load cannot be read here, so it cannot be a reason to wait
        write_ticket(folder, Ticket(**{**asdict(me), "running": True}))
        stamp.touch()
        return True, ""


def wait_for_turn(
    folder: Path,
    me: Ticket,
    wait_s: float,
    cpus: int,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    say: Callable[[str], None] = lambda text: print(text, file=sys.stderr, flush=True),
    read: Callable[[str], str] = _read,
    alive: Callable[[int], bool] = _alive,
    taken: Callable[[int], float] = tree_rss_gb,
) -> float:
    """Blocks until the run may start; returns the seconds waited."""
    folder.mkdir(parents=True, exist_ok=True)
    write_ticket(folder, me)
    told = ""
    while True:
        waited = clock() - me.since
        entered, why = try_enter(folder, me, clock(), cpus, read, alive, taken)
        if entered:
            if told:
                say(f"heavy: starting after {waited / 60:.1f} min")
            return waited
        # room held by a going run comes back when it ends, so that is worth a longer wait
        if waited >= (wait_s * BUSY_WAIT_FACTOR if why.endswith("held") else wait_s):
            write_ticket(folder, Ticket(**{**asdict(me), "running": True}))
            say(f"heavy: waited {waited / 60:.0f} min ({why}), starting anyway")
            return waited
        kind = "room" if " GB free" in why else why  # the free memory moves all the time; tell it once
        if kind != told:
            say(f"heavy: waiting, {why}")
            told = kind
        sleep(POLL_S)


def status(folder: Path) -> str:
    tickets = read_tickets(folder) if folder.is_dir() else []
    if not tickets:
        return "heavy: nothing runs, nothing waits"
    now = time.time()
    lines = []
    for ticket in sorted(tickets, key=lambda t: (not t.running, t.priority, t.since)):
        state = "runs " if ticket.running else "waits"
        lines.append(f"{state} {(now - ticket.since) / 60:5.1f} min  {ticket.project:20} {ticket.command[:70]}")
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="heavy", description=__doc__.split("\n\n")[0])
    parser.add_argument("--mem", type=float, default=NEED_GB, help="memory the run needs, GB (default 8)")
    parser.add_argument(
        "--wait", type=float, default=WAIT_MIN, help="minutes to wait at most (default 20; tripled behind a going run)"
    )
    parser.add_argument("--status", action="store_true", help="show who runs and who waits")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- command to run")
    args = parser.parse_args(argv)
    folder = queue_dir()
    if args.status:
        print(status(folder))
        return 0
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command to run: heavy -- uv run pytest")
    if not os.environ.get("HEAVY_OFF"):
        project = project_of(Path.cwd())
        me = Ticket(
            pid=os.getpid(),
            project=project,
            command=" ".join(command),
            priority=priority_of(project),
            since=time.time(),
            need_gb=args.mem,
        )
        try:
            wait_for_turn(folder, me, args.wait * 60, os.cpu_count() or 1)
        except OSError as exc:  # the queue is a courtesy; a broken one must not stop the work
            print(f"heavy: queue unavailable ({exc}), starting", file=sys.stderr)
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"heavy: cannot run {command[0]}: {exc}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
