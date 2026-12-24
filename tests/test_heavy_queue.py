"""The shared queue for heavy runs and the moving memory limit of the development sessions."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
GB = 1024**3


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def heavy() -> ModuleType:
    return _load("heavy")


@pytest.fixture(scope="module")
def dev_budget() -> ModuleType:
    return _load("dev-budget")


def _meminfo(available_gb: float) -> str:
    return f"MemTotal:       32202752 kB\nMemAvailable:   {int(available_gb * 1024 * 1024)} kB\n"


def _ticket(heavy: ModuleType, pid: int, project: str = "LunaGPT", since: float = 100.0, **kw: object) -> object:
    return heavy.Ticket(
        pid=pid,
        project=project,
        command="pytest",
        priority=heavy.priority_of(project),
        since=since,
        need_gb=float(str(kw.get("need_gb", 4.0))),
        running=bool(kw.get("running", False)),
    )


def test_room_means_memory_above_the_home_reserve_and_processors_not_swamped(heavy: ModuleType) -> None:
    assert heavy.has_room(_meminfo(6.0), "3.0 2.0 1.0", 12, 4.0)
    assert not heavy.has_room(_meminfo(5.9), "3.0 2.0 1.0", 12, 4.0)  # 4 for the run + 2 kept for the home
    assert not heavy.has_room(_meminfo(20.0), "25.0 2.0 1.0", 12, 4.0)
    assert heavy.has_room(_meminfo(10.0), "3.0 2.0 1.0", 12, 8.0)


def test_railtech_goes_first_then_the_longest_waiting(heavy: ModuleType) -> None:
    luna_early, luna_late = _ticket(heavy, 1, since=10.0), _ticket(heavy, 2, since=20.0)
    rt = _ticket(heavy, 3, "RailTech_Platform", since=30.0)
    running = _ticket(heavy, 4, "RailTech_Platform", since=1.0, running=True)
    assert heavy.next_up([luna_late, luna_early]).pid == 1
    assert heavy.next_up([luna_late, luna_early, rt, running]).pid == 3
    assert heavy.next_up([running]) is None


def test_a_worktree_counts_as_its_project(heavy: ModuleType) -> None:
    base = heavy.PROJECTS
    assert (
        heavy.project_of(base / "RailTech_Platform" / ".claude" / "worktrees" / "sig-2" / "apps") == "RailTech_Platform"
    )
    assert heavy.priority_of("RailTech_Platform") < heavy.priority_of("Karkas_AI")


def test_a_run_enters_when_first_and_there_is_room(heavy: ModuleType, tmp_path: Path) -> None:
    me = _ticket(heavy, 11)
    heavy.write_ticket(tmp_path, me)
    files = {"/proc/meminfo": _meminfo(12.0), "/proc/loadavg": "2.0 1 1"}
    entered, why = heavy.try_enter(tmp_path, me, 1000.0, 12, files.__getitem__, lambda pid: True, lambda pid: 0.0)
    assert entered and why == ""
    assert heavy.read_tickets(tmp_path, lambda pid: True)[0].running


def test_it_waits_behind_an_earlier_run_and_while_memory_is_short(heavy: ModuleType, tmp_path: Path) -> None:
    first, me = _ticket(heavy, 21, "RailTech_Platform", since=200.0), _ticket(heavy, 22, since=100.0)
    heavy.write_ticket(tmp_path, first)
    heavy.write_ticket(tmp_path, me)
    files = {"/proc/meminfo": _meminfo(3.0), "/proc/loadavg": "2.0 1 1"}
    assert heavy.try_enter(tmp_path, me, 1000.0, 12, files.__getitem__, lambda pid: True) == (
        False,
        "behind RailTech_Platform",
    )
    entered, why = heavy.try_enter(tmp_path, first, 1000.0, 12, files.__getitem__, lambda pid: True)
    assert not entered and why == "3.0 GB free of the 6 needed, load 2.0"


def test_runs_enter_one_at_a_time_a_pause_apart(heavy: ModuleType, tmp_path: Path) -> None:
    one, two = _ticket(heavy, 31, since=1.0), _ticket(heavy, 32, since=2.0)
    heavy.write_ticket(tmp_path, one)
    heavy.write_ticket(tmp_path, two)
    files = {"/proc/meminfo": _meminfo(20.0), "/proc/loadavg": "2.0 1 1"}
    none = lambda pid: 0.0  # noqa: E731
    now = (tmp_path / "lock").stat().st_mtime if (tmp_path / "lock").exists() else 0.0
    assert heavy.try_enter(tmp_path, one, now + 10_000.0, 12, files.__getitem__, lambda pid: True, none)[0]
    stamp = (tmp_path / "admitted").stat().st_mtime
    assert heavy.try_enter(tmp_path, two, stamp + 5.0, 12, files.__getitem__, lambda pid: True, none) == (
        False,
        "another run has just started",
    )
    # the first run is over already: nothing to wait for
    assert heavy.try_enter(tmp_path, two, stamp + 5.0, 12, files.__getitem__, lambda pid: pid == 32, none)[0]


def test_a_going_run_keeps_the_room_it_has_not_taken_yet(heavy: ModuleType, tmp_path: Path) -> None:
    # 2026-12-24: three runs entered while 17 GB was free, grew later and ran the machine dry
    going, me = _ticket(heavy, 61, need_gb=8.0, running=True), _ticket(heavy, 62, need_gb=8.0)
    heavy.write_ticket(tmp_path, going)
    heavy.write_ticket(tmp_path, me)
    files = {"/proc/meminfo": _meminfo(16.0), "/proc/loadavg": "2.0 1 1"}
    taken = {61: 1.0, 62: 0.0}
    entered, why = heavy.try_enter(tmp_path, me, 1e9, 12, files.__getitem__, lambda pid: True, taken.__getitem__)
    assert (entered, why) == (False, "16.0 GB free of the 10 needed, load 2.0, 7.0 GB held")
    taken[61] = 9.0  # it has grown to its size: what is free now is free
    assert heavy.try_enter(tmp_path, me, 1e9, 12, files.__getitem__, lambda pid: True, taken.__getitem__)[0]


def test_memory_of_a_run_is_its_whole_process_tree(heavy: ModuleType, tmp_path: Path) -> None:
    page = heavy.os.sysconf("SC_PAGE_SIZE")
    for pid, parent, gb in ((10, 1, 1.0), (11, 10, 2.0), (12, 11, 0.5), (20, 1, 4.0)):
        (tmp_path / str(pid)).mkdir()
        rest = ["S", str(parent)] + ["0"] * 19 + [str(int(gb * GB / page))]
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (node (x) y) {' '.join(rest)}\n")
    (tmp_path / "self").mkdir()
    assert heavy.tree_rss_gb(10, tmp_path) == pytest.approx(3.5)
    assert heavy.tree_rss_gb(99, tmp_path) == 0.0


def test_a_dead_run_leaves_the_queue(heavy: ModuleType, tmp_path: Path) -> None:
    heavy.write_ticket(tmp_path, _ticket(heavy, 41))
    heavy.write_ticket(tmp_path, _ticket(heavy, 42))
    assert [t.pid for t in heavy.read_tickets(tmp_path, lambda pid: pid == 42)] == [42]
    assert not (tmp_path / "41.json").exists()


def test_nobody_waits_forever(heavy: ModuleType, tmp_path: Path) -> None:
    me = _ticket(heavy, 51, since=0.0)
    files = {"/proc/meminfo": _meminfo(1.0), "/proc/loadavg": "2.0 1 1"}
    clock = iter([0.0, 0.0, 30.0, 30.0, 61.0, 61.0])
    said: list[str] = []
    waited = heavy.wait_for_turn(
        tmp_path, me, 60.0, 12, lambda s: None, lambda: next(clock), said.append, files.__getitem__, lambda pid: True
    )
    assert waited == 61.0
    assert said[0].startswith("heavy: waiting, 1.0 GB free") and said[-1].endswith("starting anyway")
    assert len(said) == 2  # the same reason is told once
    assert heavy.read_tickets(tmp_path, lambda pid: True)[0].running


def test_the_sessions_limit_follows_what_the_machine_has_left(dev_budget: ModuleType) -> None:
    # sessions hold 9 GB, 1 GB of it page cache; 10 GB is available machine-wide
    assert dev_budget.budget(9 * GB, 1 * GB, 10 * GB) == int(15.5 * GB)
    assert dev_budget.budget(4 * GB, 0, 28 * GB) == int(26 * GB)  # the ceiling when the machine is empty
    assert dev_budget.budget(2 * GB, 0, 3 * GB) == int(8 * GB)  # small sessions keep the floor


def test_the_limit_never_goes_under_what_the_sessions_hold(dev_budget: ModuleType) -> None:
    # the acceptance stack came up and took the free memory: the sessions may not grow, but a limit
    # under the usage would make the kernel kill one process after another (seen in a sandbox)
    held = 14 * GB
    assert dev_budget.budget(held, 0, GB // 2) == held + int(dev_budget.SLACK_GB * GB)
    assert dev_budget.budget(held, 2 * GB, 0) == held + int(dev_budget.SLACK_GB * GB)


def test_small_moves_are_not_written(dev_budget: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "memory.current").write_text(str(9 * GB))
    (tmp_path / "memory.stat").write_text(f"anon {8 * GB}\ninactive_file {GB // 2}\nactive_file {GB // 2}\n")
    (tmp_path / "memory.max").write_text("max\n")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(_meminfo(10.0))
    assert dev_budget.one_pass(tmp_path, meminfo) == int(15.5 * GB)
    assert int((tmp_path / "memory.max").read_text()) == int(15.5 * GB)
    meminfo.write_text(_meminfo(10.2))
    assert dev_budget.one_pass(tmp_path, meminfo) is None
    meminfo.write_text(_meminfo(7.0))
    assert dev_budget.one_pass(tmp_path, meminfo) == int(12.5 * GB)


def test_it_waits_three_times_longer_behind_a_going_run(heavy: ModuleType, tmp_path: Path) -> None:
    heavy.write_ticket(tmp_path, _ticket(heavy, 71, since=-500.0, need_gb=8.0, running=True))
    me = _ticket(heavy, 72, since=0.0, need_gb=8.0)
    files = {"/proc/meminfo": _meminfo(12.0), "/proc/loadavg": "2.0 1 1"}
    clock = iter([0.0, 0.0, 61.0, 61.0, 181.0, 181.0])
    said: list[str] = []
    waited = heavy.wait_for_turn(
        tmp_path,
        me,
        60.0,
        12,
        lambda s: None,
        lambda: next(clock),
        said.append,
        files.__getitem__,
        lambda pid: True,
        lambda pid: 0.0,
    )
    assert waited == 181.0  # not at 61 s: the going run will give its room back
    assert said[0].endswith("8.0 GB held") and said[-1].endswith("starting anyway")
