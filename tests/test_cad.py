"""The CAD side of Luna without FreeCAD or Blender: names on disk, the job queue, the project store,
the priority gate, the self-assembly kit and the check of exported cutting outlines."""

import csv
import io
import os
from pathlib import Path

import pytest
from ezdxf.filemanagement import new as new_dxf
from pypdf import PdfReader
from reportlab.lib.units import mm

from lunagpt.assistant import monitor
from lunagpt.cad import gate, jobs, naming, sheets, store
from lunagpt.cad.dxf_check import outline_problem
from lunagpt.cad.jobs import BuildJob, BuildResult, Check, Contact, Part, Requirements
from lunagpt.cad.kit import cut_list_csv, kit, shopping_lines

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
    assert naming.version_file("P007-shkaf", 3, "_vid-1.png") == "P007-shkaf_v03_vid-1.png"
    assert (
        naming.part_file("P007-shkaf", 3, 5, "bokovina_levaya", "LDSP16", 1, "dxf")
        == "P007_v03_D05-bokovina-levaya_LDSP16_x1.dxf"
    )
    assert naming.version_number("v12") == 12
    assert naming.version_number("dxf") is None


# --- the queue -----------------------------------------------------------------------------------


def _job(job_id: str, project: str = "P001-x") -> BuildJob:
    return BuildJob(id=job_id, project=project, version=1, script="panel('a', 'A', (16, 100, 100))")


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
    assert isinstance(job, BuildJob)
    assert jobs.take_result(tmp_path, "one") is None  # not ready yet
    jobs.finish(tmp_path, BuildResult(job="one", project=job.project, version=1, ok=True))
    result = jobs.take_result(tmp_path, "one")
    assert result is not None and result.ok
    assert jobs.take_result(tmp_path, "one") is None
    assert jobs.position(tmp_path, "one") is None
    assert not list((tmp_path / ".queue" / "running").iterdir())


def test_a_job_cut_off_by_a_restart_is_reported_as_failed(tmp_path: Path) -> None:
    jobs.submit(tmp_path, _job("lost"))
    assert jobs.claim(tmp_path) is not None
    lost = jobs.recover(tmp_path)
    assert [r.job for r in lost] == ["lost"]
    result = jobs.take_result(tmp_path, "lost")
    assert result is not None and not result.ok and "restart" in result.error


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


def test_failed_checks_ignores_warnings() -> None:
    result = BuildResult(
        job="j", project="p", version=1, ok=False,
        checks=[Check(name="a", ok=True), Check(name="b", ok=False, level="warn"), Check(name="c", ok=False)],
    )  # fmt: skip
    assert [c.name for c in result.failed_checks()] == ["c"]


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


def _part(code: str, kind: str, length: float, width: float, material: str = "LDSP16", edges: int = 1) -> Part:
    thickness = 4.0 if material == "HDF4" else 16.0
    return Part(code=code, title=code.title(), material=material, kind=kind, length_mm=length, width_mm=width,
                thickness_mm=thickness, edges_long=edges)  # fmt: skip


CABINET = [
    _part("left", "panel", 2000, 556),
    _part("right", "panel", 2000, 556),
    _part("bottom", "panel", 768, 556),
    _part("top", "panel", 768, 556),
    _part("shelf", "shelf", 768, 536),
    _part("back", "back", 2000, 800, "HDF4", edges=0),
    _part("door", "door", 1990, 396),
]
JOINTS = [
    Contact(a="left", b="bottom", length_mm=556),
    Contact(a="left", b="top", length_mm=556),
    Contact(a="right", b="bottom", length_mm=556),
    Contact(a="right", b="top", length_mm=556),
    Contact(a="left", b="shelf", length_mm=536),  # lies on supports: no screws
    Contact(a="right", b="shelf", length_mm=536),
    Contact(a="left", b="back", length_mm=2000),
    Contact(a="right", b="back", length_mm=2000),
    Contact(a="bottom", b="back", length_mm=768),
    Contact(a="left", b="door", length_mm=1990),  # hangs on hinges: no screws
]


def test_kit_counts_fasteners_from_the_joints_of_the_measured_model() -> None:
    found = kit(CABINET, JOINTS)
    assert found.confirmats == 4 * 3  # four corner joints of 556 mm, three screws each
    assert found.shelf_supports == 4
    assert found.back_nails == 14 + 14 + 6  # every 150 mm along each joint with the back
    assert found.hinges == 4  # a door of 1990 mm
    assert found.handles == 1
    # 4.28 m2 of board parts: with a fifth for offcuts that is more than one 5.03 m2 sheet
    assert found.sheets == {"LDSP16": 2, "HDF4": 1}
    # one long edge of every board part, with a tenth in reserve
    assert found.edge_m == round((2000 * 2 + 768 * 3 + 1990) * 1.1 / 1000, 1)


def test_identical_pieces_multiply_the_boards_and_the_fasteners() -> None:
    one = kit(CABINET, JOINTS)
    pair = [part.model_copy(update={"quantity": 2}) for part in CABINET]
    two = kit(pair, JOINTS, copies=2)
    assert (two.confirmats, two.back_nails) == (one.confirmats * 2, one.back_nails * 2)
    assert (two.shelf_supports, two.hinges, two.handles) == (8, 8, 2)
    assert two.edge_m == pytest.approx(one.edge_m * 2, abs=0.1) and two.sheets["LDSP16"] == 3


def test_sheets_are_counted_with_the_waste_of_laying_parts_out() -> None:
    small = [_part(f"p{i}", "panel", 2000, 600) for i in range(3)]  # 3.6 m2: one 5.03 m2 sheet is enough
    assert kit(small, []).sheets == {"LDSP16": 1}
    large = [_part(f"p{i}", "panel", 2700, 600) for i in range(3)]  # 4.86 m2 fits on paper, not on a saw
    assert kit(large, []).sheets == {"LDSP16": 2}


def test_cut_list_opens_as_a_table_with_one_row_per_part() -> None:
    text = cut_list_csv(CABINET)
    assert text.startswith("﻿")
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=";"))
    assert rows[0][1] == "Деталь" and len(rows) == len(CABINET) + 1
    assert rows[1] == ["1", "Left", "ЛДСП 16 мм", "2000", "556", "1", "0", "1"]
    assert rows[6][2] == "ХДФ 4 мм (задняя стенка)"


# --- cutting outlines ----------------------------------------------------------------------------


def _dxf(path: Path, points: list[tuple[float, float]], close: bool = True) -> Path:
    doc = new_dxf()
    msp = doc.modelspace()
    ring = points + [points[0]] if close else points
    for start, end in zip(ring, ring[1:], strict=False):
        msp.add_line(start, end)
    doc.saveas(path)
    return path


def test_outline_check_accepts_a_closed_rectangle_of_the_right_size(tmp_path: Path) -> None:
    good = _dxf(tmp_path / "good.dxf", [(0, 0), (768, 0), (768, 556), (0, 556)])
    assert outline_problem(good, 768, 556) == ""


def test_outline_check_names_what_is_wrong(tmp_path: Path) -> None:
    rectangle = [(0.0, 0.0), (768.0, 0.0), (768.0, 556.0), (0.0, 556.0)]
    assert "768.0 x 556.0" in outline_problem(_dxf(tmp_path / "size.dxf", rectangle), 768, 540)
    assert "closed" in outline_problem(_dxf(tmp_path / "open.dxf", rectangle, close=False), 768, 556)
    empty = tmp_path / "empty.dxf"
    new_dxf().saveas(empty)
    assert "empty" in outline_problem(empty, 768, 556)
    assert "cannot be read" in outline_problem(tmp_path / "missing.dxf", 768, 556)


# --- printed sheets ------------------------------------------------------------------------------


def _box_view(width: float, height: float, hidden: list[list[list[float]]] | None = None) -> dict[str, object]:
    outline = [[0, 0], [width, 0], [width, height], [0, height], [0, 0]]
    return {"size": [width, height], "visible": [outline], "hidden": hidden or []}


DRAWING = {
    "front": _box_view(600, 900),
    "side": _box_view(400, 900, hidden=[[[0, 300], [400, 300]]]),
    "top": _box_view(600, 400),
    "iso": {"size": [720.0, 1100.0], "visible": [[[0, 0], [720, 1100]]], "hidden": []},
}
INFO = sheets.Info(
    title="Тумба в прихожую", project="P001-tumba", version=2, date="04.12.2026", width_mm=600, height_mm=900,
    depth_mm=400, decor="ЛДСП 16 мм, дуб светлый", summary="Открытая тумба с полкой.", author="Мария",
)  # fmt: skip


def _pages(path: Path) -> list[str]:
    return [" ".join((page.extract_text() or "").split()) for page in PdfReader(path).pages]


def test_scale_is_the_largest_usual_one_that_fits() -> None:
    room = (180 * mm, 150 * mm)
    assert sheets.pick_scale((600, 900), room) == 10  # 900 mm needs 1:10 to fit 150 mm
    assert sheets.pick_scale((1700, 1400), room) == 10
    assert sheets.pick_scale((1800, 2400), room) == 20
    assert sheets.pick_scale((90, 120), room) == 1
    assert sheets.pick_scale((90_000, 90_000), room) == 100  # nothing fits: the smallest scale, not an error


def test_sketch_is_four_a4_pages_signed_and_numbered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAD_LOGO", str(tmp_path / "no-logo.png"))  # the drawn crescent stands in
    path = tmp_path / "eskiz.pdf"
    assert sheets.sketch_pdf(path, INFO, DRAWING) == 4
    reader = PdfReader(path)
    pages = _pages(path)
    assert [next(t for t in ("Общий лист", "Вид спереди", "Вид сбоку", "Вид сверху") if t in p) for p in pages] == [
        "Общий лист", "Вид спереди", "Вид сбоку", "Вид сверху",
    ]  # fmt: skip
    for number, text in enumerate(pages, start=1):
        assert f"Лист {number} из 4" in text
        assert "Тумба в прихожую" in text and "Luna" in text
        assert "Автор: Мария · Эскиз · P001-tumba · версия 2 · 04.12.2026" in text
    assert "600 × 900 × 400 мм" in pages[0] and "масштаб 1:15" in pages[0]
    assert "масштаб 1:5" in pages[1] and "900" in pages[1] and "600" in pages[1]  # the sizes are text, not pixels
    sizes = [(round(float(p.mediabox.width)), round(float(p.mediabox.height))) for p in reader.pages]
    assert sizes == [(842, 595), (595, 842), (595, 842), (842, 595)]  # A4 each, turned to suit the view
    assert reader.metadata is not None and reader.metadata.author == "Мария" and reader.metadata.creator == "Luna"


def test_album_adds_the_cut_list_the_shopping_list_the_steps_and_the_caveat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAD_LOGO", str(tmp_path / "no-logo.png"))
    path = tmp_path / "albom.pdf"
    steps = ["Соедините дно с боковинами.", "Прибейте заднюю стенку."]
    count = sheets.album_pdf(path, INFO, DRAWING, [], CABINET, kit(CABINET, JOINTS), steps)
    pages = _pages(path)
    assert count == len(pages) == 9
    titles = ["Проект", "Общий лист", "Объёмный вид", "Вид спереди", "Вид сбоку", "Вид сверху",
              "Список деталей для цеха", "Что купить", "Порядок сборки"]  # fmt: skip
    for title, text in zip(titles, pages, strict=True):
        assert title in text
    assert "Автор: Мария" in pages[0] and "Деталей: 7" in pages[0] and "одинаковых" not in pages[0]
    twice = sheets.Info(**{**INFO.__dict__, "copies": 2})
    sheets.album_pdf(path, twice, DRAWING, [], CABINET, kit(CABINET, JOINTS, 2), steps)
    again = _pages(path)
    assert "Нужно 2 одинаковых изделия: на картинках одно, списки посчитаны на все." in again[0]
    assert "Количество" in again[1]  # and on the overview sheet a person prints
    assert "масштаб" not in pages[2]  # a turned view has no true sizes, so it claims no scale
    assert "ХДФ 4 мм (задняя стенка)" in pages[6] and "2000" in pages[6]
    assert "Конфирмат (евровинт) 7×50 мм и столько же заглушек в цвет: 12 шт." in pages[7]
    assert "ЛДСП 16 мм: 2 лист(а)" in pages[7] and "примерное" in pages[7]
    assert "1. Соедините дно с боковинами." in pages[8] and "2. Прибейте заднюю стенку." in pages[8]
    assert "покажите проект мебельщику или инженеру" in pages[7]  # the caveat is one line, where the money is spent
    assert not [p for p in pages if ".usdz" in p or ".step" in p]  # no list of files: it only puzzles a beginner


def test_a_long_cut_list_and_long_steps_flow_onto_more_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAD_LOGO", str(tmp_path / "no-logo.png"))
    many = [_part(f"p{i}", "panel", 500 + i, 300) for i in range(sheets.ROWS_PER_PAGE + 3)]
    steps = ["Очень длинный шаг сборки, который занимает несколько строк на листе. " * 6] * 12
    path = tmp_path / "albom.pdf"
    sheets.album_pdf(path, INFO, DRAWING, [], many, kit(many, []), steps)
    pages = _pages(path)
    lists = [p for p in pages if "Список деталей для цеха" in p]
    assert len(lists) == 2 and "продолжение, строки 27–29" in lists[1]
    assert len([p for p in pages if "Порядок сборки" in p]) >= 2
    assert f"Лист {len(pages)} из {len(pages)}" in pages[-1]
    assert "12. Очень длинный шаг" in pages[-1]  # nothing was cut off at a page end


def test_shopping_list_leaves_out_what_the_piece_does_not_need() -> None:
    shelf_only = [_part("a", "panel", 800, 300), _part("b", "panel", 800, 300)]
    lines = shopping_lines(kit(shelf_only, [Contact(a="a", b="b", length_mm=300)]))
    assert lines == [
        "ЛДСП 16 мм: 1 лист(а) размером 2750×1830 мм",
        "Кромка в цвет плиты: 1,8 м (с запасом 10%)",
        "Конфирмат (евровинт) 7×50 мм и столько же заглушек в цвет: 2 шт.",
    ]
