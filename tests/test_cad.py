"""The CAD side of Luna without FreeCAD or Blender: names on disk, the job queue, the project store,
the priority gate, the self-assembly kit and the check of exported cutting outlines."""

import os
from pathlib import Path

import pytest

from lunagpt.assistant import monitor
from lunagpt.cad import gate, jobs, naming, store
from lunagpt.cad.jobs import ProbeJob, ProbeResult, Requirements, RunJob, RunResult

# --- names ---------------------------------------------------------------------------------------


def test_project_folder_is_numbered_and_transliterated() -> None:
    assert naming.project_id(7, "Шкаф в прихожую") == "P007-shkaf-v-prihozhuyu"
    assert naming.project_number("P007-shkaf-v-prihozhuyu") == 7
    assert naming.project_number(".queue") is None
    assert naming.project_number("P7-x") is None


def test_slug_is_never_empty_and_cuts_at_a_word() -> None:
    assert naming.slug("!!!") == "proekt"
    long = naming.slug("Очень длинное название встроенного шкафа для детской комнаты на втором этаже")
    assert len(long) <= naming.MAX_SLUG
    assert not long.endswith("-")
    assert long == "ochen-dlinnoe-nazvanie-vstroennogo"


def test_file_names_carry_project_version_and_what_a_shop_needs() -> None:
    assert naming.version_file("P007-shkaf", 3, ".step") == "P007-shkaf_v03.step"
    assert naming.version_file("P007-shkaf", 3, "_passport.pdf") == "P007-shkaf_v03_passport.pdf"


# --- the queue -----------------------------------------------------------------------------------


def _job(job_id: str) -> RunJob:
    return RunJob(id=job_id, script="show(Part.makeBox(100, 100, 16))")


def test_jobs_are_taken_oldest_first_and_only_once(tmp_path: Path) -> None:
    jobs.submit(tmp_path, _job("first"))
    jobs.submit(tmp_path, _job("second"))
    old = tmp_path / ".queue" / "pending" / "first.json"
    os.utime(old, (old.stat().st_atime, old.stat().st_mtime - 10))
    assert jobs.position(tmp_path, "second") == 1
    taken = jobs.claim(tmp_path)
    assert taken is not None and taken.id == "first"
    assert jobs.position(tmp_path, "first") == 0  # running
    assert jobs.position(tmp_path, "second") == 1  # one job is ahead: the running one
    second = jobs.claim(tmp_path)
    assert second is not None and second.id == "second"
    assert jobs.claim(tmp_path) is None


def test_a_result_is_read_once_and_leaves_the_queue(tmp_path: Path) -> None:
    jobs.submit(tmp_path, _job("one"))
    job = jobs.claim(tmp_path)
    assert isinstance(job, RunJob)
    assert jobs.take_run(tmp_path, "one") is None  # not ready yet
    jobs.finish(tmp_path, RunResult(job="one", ok=True))
    result = jobs.take_run(tmp_path, "one")
    assert result is not None and result.ok
    assert jobs.take_run(tmp_path, "one") is None
    assert jobs.position(tmp_path, "one") is None
    assert not list((tmp_path / ".queue" / "running").iterdir())


def test_a_job_cut_off_by_a_restart_is_reported_as_failed(tmp_path: Path) -> None:
    jobs.submit(tmp_path, _job("lost"))
    jobs.submit(tmp_path, ProbeJob(id="measured", folder=".work/x", script="print(1)"))
    assert jobs.claim(tmp_path) is not None and jobs.claim(tmp_path) is not None
    assert jobs.recover(tmp_path) == 2
    result = jobs.take_run(tmp_path, "lost")
    assert result is not None and not result.ok and "restart" in result.error
    probe = jobs.take_probe(tmp_path, "measured")
    assert isinstance(probe, ProbeResult) and not probe.ok


def test_a_job_of_a_kind_no_longer_made_is_dropped_not_run(tmp_path: Path) -> None:
    jobs.prepare(tmp_path)
    old = '{"id": "b1", "project": "P001-x", "version": 1, "script": "panel()"}'
    (tmp_path / ".queue" / "pending" / "b1.json").write_text(old, encoding="utf-8")
    jobs.submit(tmp_path, _job("good"))
    taken = jobs.claim(tmp_path)
    assert taken is not None and taken.id == "good"
    assert not list((tmp_path / ".queue" / "pending").iterdir())


def test_a_broken_file_in_the_queue_does_not_block_the_next_job(tmp_path: Path) -> None:
    jobs.prepare(tmp_path)
    (tmp_path / ".queue" / "pending" / "junk.json").write_text("not json", encoding="utf-8")
    jobs.submit(tmp_path, _job("good"))
    taken = jobs.claim(tmp_path)
    assert taken is not None and taken.id == "good"


def test_heartbeat_tells_a_live_worker_from_a_gone_one(tmp_path: Path) -> None:
    assert not jobs.worker_alive(tmp_path)
    jobs.prepare(tmp_path)
    jobs.beat(tmp_path)
    assert jobs.worker_alive(tmp_path)
    assert not jobs.worker_alive(tmp_path, now=__import__("time").time() + jobs.HEARTBEAT_STALE_SECONDS + 1)


# --- the store -----------------------------------------------------------------------------------


def test_projects_get_the_next_number_and_versions_are_never_rewritten(tmp_path: Path) -> None:
    first = store.create(tmp_path, "Шкаф в прихожую", owner=11)
    second = store.create(tmp_path, "Полка", owner=22)
    assert (first.id, second.id) == ("P001-shkaf-v-prihozhuyu", "P002-polka")
    first.requirements = Requirements(width_mm=800, height_mm=2000, depth_mm=560)
    store.save(tmp_path, first)
    v1 = store.add_version(tmp_path, first, "script one", "первая")
    v2 = store.add_version(tmp_path, first, "script two", "глубже на 5 см")
    assert (v1.number, v2.number) == (1, 2)
    assert store.script_of(tmp_path, first.id, 1) == "script one"
    assert store.script_of(tmp_path, first.id, 2) == "script two"
    loaded = store.load(tmp_path, first.id)
    assert loaded is not None
    assert loaded.requirements.width_mm == 800
    assert [v.note for v in loaded.versions] == ["первая", "глубже на 5 см"]
    with pytest.raises(FileExistsError):  # a version folder that exists is never reused
        (tmp_path / first.id / "v03").mkdir()
        store.add_version(tmp_path, loaded, "script three")


def test_projects_are_listed_newest_first_and_by_owner(tmp_path: Path) -> None:
    store.create(tmp_path, "Шкаф", owner=11)
    store.create(tmp_path, "Полка", owner=22)
    store.create(tmp_path, "Стол", owner=11)
    jobs.prepare(tmp_path)  # the queue folder is not a project
    assert [p.title for p in store.projects(tmp_path)] == ["Стол", "Полка", "Шкаф"]
    assert [p.title for p in store.projects(tmp_path, owner=11)] == ["Стол", "Шкаф"]
    assert store.projects(tmp_path / "missing") == []
    assert store.load(tmp_path, "P009-net") is None


def test_an_earlier_version_comes_back_as_the_newest_with_its_files_renamed(tmp_path: Path) -> None:
    project = store.create(tmp_path, "Тумба", owner=11)
    first = store.add_version(tmp_path, project, "show(one)", "первая")
    folder = store.version_path(tmp_path, project.id, 1)
    (folder / naming.version_file(project.id, 1, "_passport.pdf")).write_bytes(b"pdf")
    (folder / "dxf").mkdir()
    (folder / "dxf" / "part.dxf").write_bytes(b"dxf")
    first.ok, first.stage, first.approved = True, "final", True
    store.add_version(tmp_path, project, "show(two)", "вторая")
    assert store.restore(tmp_path, project, 2) is None  # never built: nothing to bring back
    made = store.restore(tmp_path, project, 1)
    assert made is not None and (made.number, made.base, made.stage, made.approved) == (3, 1, "final", True)
    again = store.version_path(tmp_path, project.id, 3)
    assert (again / naming.version_file(project.id, 3, "_passport.pdf")).read_bytes() == b"pdf"
    assert (again / "dxf" / "part.dxf").is_file() and store.script_of(tmp_path, project.id, 3) == "show(one)"
    assert [v.number for v in project.versions] == [1, 2, 3]  # nothing built since is lost
    assert not store.legacy(tmp_path, project.id, 3)
    (folder / store.LEGACY_RESULT).write_text("{}", encoding="utf-8")
    assert store.legacy(tmp_path, project.id, 1)


# --- who goes first ------------------------------------------------------------------------------

ROOMY = "MemTotal: 32000000 kB\nMemAvailable: 12000000 kB\n"
FULL = "MemTotal: 32000000 kB\nMemAvailable: 1000000 kB\n"


def test_room_needs_free_memory_and_an_idle_processor() -> None:
    assert gate.has_room(ROOMY, "3.0 2.0 1.0 1/100 1", cpus=12)
    assert not gate.has_room(FULL, "3.0 2.0 1.0 1/100 1", cpus=12)
    assert not gate.has_room(ROOMY, "20.0 2.0 1.0 1/100 1", cpus=12)


class _Server:
    """A loaded server that frees up after a few polls, with a clock the test moves."""

    def __init__(self, busy_polls: int) -> None:
        self.busy_polls = busy_polls
        self.now = 0.0
        self.sleeps = 0

    def read(self, path: str) -> str:
        if path.endswith("loadavg"):
            return "1.0 1.0 1.0 1/100 1"
        return FULL if self.sleeps < self.busy_polls else ROOMY

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += seconds

    def clock(self) -> float:
        return self.now


def test_others_first_waits_for_room_and_cad_first_does_not(tmp_path: Path) -> None:
    assert gate.mode(tmp_path) == "others"
    server = _Server(busy_polls=3)
    waited = gate.wait_for_turn(tmp_path, 12, server.read, server.sleep, server.clock)
    assert server.sleeps == 3 and waited == 3 * gate.POLL_SECONDS

    gate.set_mode(tmp_path, "cad")
    assert gate.mode(tmp_path) == "cad"
    server = _Server(busy_polls=10_000)
    assert gate.wait_for_turn(tmp_path, 12, server.read, server.sleep, server.clock) == 0
    assert server.sleeps == 0


def test_flipping_the_switch_releases_a_job_that_is_already_waiting(tmp_path: Path) -> None:
    server = _Server(busy_polls=10_000)

    def sleep(seconds: float) -> None:
        server.sleep(seconds)
        if server.sleeps == 2:
            gate.set_mode(tmp_path, "cad")

    gate.wait_for_turn(tmp_path, 12, server.read, sleep, server.clock)
    assert server.sleeps == 2


def test_nothing_waits_forever_and_an_unreadable_load_is_no_reason_to_wait(tmp_path: Path) -> None:
    server = _Server(busy_polls=10_000_000)
    waited = gate.wait_for_turn(tmp_path, 12, server.read, server.sleep, server.clock)
    assert waited >= gate.MAX_WAIT_SECONDS
    assert waited < gate.MAX_WAIT_SECONDS + gate.POLL_SECONDS + 1

    def broken(path: str) -> str:
        raise OSError(path)

    assert gate.wait_for_turn(tmp_path, 12, broken, server.sleep, lambda: 0.0) == 0


def test_the_owners_choice_from_homesec_is_put_in_force(tmp_path: Path) -> None:
    jobs.prepare(tmp_path)
    assert gate.apply_choice(tmp_path, "cad") and gate.mode(tmp_path) == "cad"
    assert not gate.apply_choice(tmp_path, "cad")  # already so: nothing is rewritten
    for nothing in (None, "", "turbo", 1):  # an older HomeSec sends no choice; an unknown one is ignored
        assert not gate.apply_choice(tmp_path, nothing) and gate.mode(tmp_path) == "cad"
    assert gate.apply_choice(tmp_path, "others") and gate.mode(tmp_path) == "others"
    assert not gate.apply_choice(tmp_path / "no-cad-here", "cad")  # a host without the CAD part
    assert not (tmp_path / "no-cad-here").exists()


def test_heartbeat_answer_sets_the_priority_and_a_write_failure_is_survived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs.prepare(tmp_path)
    monitor.apply_owner_settings({"status": "ok", "cad_priority": "cad"}, tmp_path)
    assert gate.mode(tmp_path) == "cad"
    monitor.apply_owner_settings({"status": "ok"}, tmp_path)  # an older HomeSec
    assert gate.mode(tmp_path) == "cad"

    def refuse(root: Path, value: str) -> None:
        raise PermissionError(root)

    monkeypatch.setattr(gate, "set_mode", refuse)
    monitor.apply_owner_settings({"cad_priority": "others"}, tmp_path)  # logged, not raised


# --- the kit -------------------------------------------------------------------------------------
