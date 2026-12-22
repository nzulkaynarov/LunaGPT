#!/usr/bin/env python3
"""Make the work Claude sessions start the first thing the kernel stops when memory runs out.

Claude sessions run in memory-limited cgroups (dev.slice, or a tmux pane's scope). When a test
run fills such a limit, the kernel kills the process with the highest badness: its memory plus a
bonus from oom_score_adj. Everything a session starts inherits the session's own value, so on
2026-11-26 the kernel killed the RT_Platform Claude itself after a node process. This raises
oom_score_adj to the maximum for everything in those cgroups except Claude, the shells that hold
it (the tmux pane dies with them) and its MCP servers; among the rest the largest still goes
first. Raising one's own processes needs no privileges. Stdlib only, one pass every 5 s.

The mark is inherited: a Claude typed into a pane whose idle shell was already marked starts as a
first victim, and on 2026-12-22 a machine-wide shortage killed such a Claude instead of a test
run. So every pass also takes the mark back off Claude, the shells that hold it and its MCP
servers. Going back down to the value this service runs with needs no privileges either.
"""

import os
import signal
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

PROC = Path("/proc")
EVERY_S = 5
TARGET = 1000
SESSION_CGROUPS = ("/dev.slice/", "/app.slice/tmux-spawn-")
# Chromium moves itself into its own app-org.chromium.Chromium-*.scope, out of the session's
# limit; the test browsers are told by their path, the owner's own Chromium is left alone
TEST_BROWSER = "/ms-playwright/"
MCP_MARKS = ("mcp", "modelcontextprotocol")  # npm starts MCP servers as `npm exec @modelcontextprotocol/…`


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    comm: str
    cmdline: str
    cgroup: str
    adj: int


def _is_mcp(p: Proc) -> bool:
    return any(m in p.cmdline for m in MCP_MARKS)


def _lineage(procs: list[Proc]) -> set[int]:
    """Claude and everything above it: the pane shell, tmux and so on."""
    by_pid = {p.pid: p for p in procs}
    out: set[int] = set()
    for p in procs:
        if p.comm == "claude":
            pid = p.pid
            while pid in by_pid and pid not in out:
                out.add(pid)
                pid = by_pid[pid].ppid
    return out


def to_raise(procs: Iterable[Proc]) -> list[int]:
    """Pids in a session cgroup (or test browsers anywhere) that are not Claude, its ancestors
    or MCP, below TARGET."""
    procs = list(procs)
    keep = _lineage(procs)
    out = []
    for p in procs:
        if p.pid in keep or p.adj >= TARGET or _is_mcp(p):
            continue
        if TEST_BROWSER in p.cmdline or any(part in p.cgroup for part in SESSION_CGROUPS):
            out.append(p.pid)
    return out


def to_restore(procs: Iterable[Proc]) -> list[int]:
    """Claude, its ancestors and its MCP servers that carry the mark: inherited from a marked
    shell, or put on a shell while it sat idle."""
    procs = list(procs)
    by_pid = {p.pid: p for p in procs}
    lineage = _lineage(procs)

    def served_by_claude(p: Proc) -> bool:
        # an MCP server hangs off Claude directly or through its own launcher (npm exec → node);
        # a test run with "mcp" in its command line hangs off a shell and keeps the mark
        while _is_mcp(p) and p.ppid in by_pid:
            p = by_pid[p.ppid]
            if p.comm == "claude":
                return True
        return False

    return [p.pid for p in procs if p.adj >= TARGET and (p.pid in lineage or served_by_claude(p))]


def _read(pid: int, uid: int) -> Proc | None:
    base = PROC / str(pid)
    try:
        if base.stat().st_uid != uid:
            return None
        stat = (base / "stat").read_text()
        ppid = int(stat[stat.rindex(")") + 2 :].split()[1])
        return Proc(
            pid=pid,
            ppid=ppid,
            comm=(base / "comm").read_text().strip(),
            cmdline=(base / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"),
            cgroup=(base / "cgroup").read_text(),
            adj=int((base / "oom_score_adj").read_text()),
        )
    except (OSError, ValueError, IndexError):
        return None  # gone, or not ours to read


def _set(pid: int, value: int) -> bool:
    try:
        (PROC / str(pid) / "oom_score_adj").write_text(str(value))
    except OSError:
        return False  # exited between the scan and the write
    return True


def one_pass(uid: int, base: int) -> int:
    """Marks the work and unmarks Claude; returns how many processes changed."""
    procs = [p for d in PROC.iterdir() if d.name.isdigit() and (p := _read(int(d.name), uid))]
    changed = sum(_set(pid, base) for pid in to_restore(procs))
    return changed + sum(_set(pid, TARGET) for pid in to_raise(procs))


def main() -> None:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    uid = os.getuid()
    # what an unmarked process of this user runs with: the service itself is one
    base = int((PROC / "self" / "oom_score_adj").read_text())
    while not stop.is_set():
        one_pass(uid, base)
        stop.wait(EVERY_S)


if __name__ == "__main__":
    main()
