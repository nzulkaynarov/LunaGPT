"""What scripts/deploy.sh waits for before it restarts Luna: builds under way in «🏗 Проекты»."""

import importlib.util
from pathlib import Path

from lunagpt.cad import jobs, store

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "builds_under_way.py"


def under_way(root: Path) -> list[str]:
    spec = importlib.util.spec_from_file_location("builds_under_way", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.under_way(root))


def test_quiet_projects_let_the_deploy_go_on(tmp_path: Path) -> None:
    store.create(tmp_path, "Комод", 7)
    jobs.prepare(tmp_path)
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "project.json").write_text("{not json", encoding="utf-8")
    assert under_way(tmp_path) == []
    assert under_way(tmp_path / "missing") == []


def test_a_build_under_way_and_the_worker_queue_hold_the_deploy(tmp_path: Path) -> None:
    project = store.create(tmp_path, "Комод", 7)
    project.job = store.Job(id="engineer", stage="final", version=1)
    store.save(tmp_path, project)
    jobs.submit(tmp_path, jobs.RunJob(script="show()"))
    assert under_way(tmp_path) == [f"{project.id}: final", "CAD worker, pending: 1"]
    jobs.claim(tmp_path)
    assert under_way(tmp_path)[-1] == "CAD worker, running: 1"
