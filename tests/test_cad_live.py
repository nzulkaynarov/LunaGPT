"""The CAD worker against the real FreeCAD and Blender, in its container without a network.

Skipped where they are not installed (CI, a laptop): it needs Docker, the image `lunagpt-cad:local`
and the runtime from scripts/cad-runtime.sh. The image gives the system libraries; the code under test
is this checkout, mounted over the copy in the image, so a stale image cannot hide a change.

    uv run pytest tests/test_cad_live.py        # rebuild the image only after editing deploy/cad/Dockerfile
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ezdxf.filemanagement import readfile
from pypdf import PdfReader

from lunagpt.cad import carcass, jobs, store, wall
from lunagpt.cad.carcass import Carcass
from lunagpt.cad.jobs import BuildJob, BuildResult, Requirements, RunJob, RunResult
from lunagpt.cad.wall import Column, Tier, Wall

RUNTIME = Path(os.environ.get("CAD_RUNTIME_DIR", "/data/luna-cad/runtime"))
IMAGE = "lunagpt-cad:local"
SOURCE = Path(__file__).resolve().parents[1] / "src" / "lunagpt" / "cad"


def _ready() -> bool:
    if shutil.which("docker") is None or not (RUNTIME / "freecad").is_dir() or not (RUNTIME / "blender").is_dir():
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode == 0


pytestmark = pytest.mark.skipif(not _ready(), reason="needs Docker, lunagpt-cad:local and the CAD runtime")

CABINET = """
W, H, D, T, BACK = 600, 900, 400, 16, 4
panel("bok_lev", "Боковина левая", (T, D - BACK, H), (0, 0, 0), kromka=(1, 0))
panel("bok_prav", "Боковина правая", (T, D - BACK, H), (W - T, 0, 0), kromka=(1, 0))
panel("dno", "Дно", (W - 2 * T, D - BACK, T), (T, 0, 0), kromka=(1, 0))
panel("kryshka", "Крышка", (W - 2 * T, D - BACK, T), (T, 0, H - T), kromka=(1, 0))
panel("polka", "Полка", (W - 2 * T, D - BACK - 20, T), (T, 20, H / 2), kind="shelf", kromka=(1, 0))
panel("zadnyaya", "Задняя стенка", (W, BACK, H), (0, D - BACK, 0), material="HDF4", kind="back")
"""
ASKED = Requirements(width_mm=600, height_mm=900, depth_mm=400)
# The same cabinet with one thing wrong each.
CASES = {
    "good": (CABINET, ASKED),
    "too_wide": (CABINET.replace("W, H, D, T, BACK = 600", "W, H, D, T, BACK = 650"), ASKED),
    "crossing": (CABINET + 'panel("lishnyaya", "Лишняя", (T, 300, 300), (8, 0, 100))\n', ASKED),
    "thin": (CABINET + 'panel("tonkaya", "Тонкая", (10, 300, 300), (300, 0, 16))\n', ASKED),
    "broken": (CABINET + "panel('x', 'X', (T, D, H), material='STEEL')\n", ASKED),
    "empty": ("x = 1\n", ASKED),
}


@pytest.fixture(scope="module")
def results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[BuildResult, Path]]:
    """Every case built in one run of the worker's container, as the service itself would."""
    root = tmp_path_factory.mktemp("cad")
    root.chmod(0o2775)
    project = store.create(root, "Тумба", owner=1)
    versions = {}
    for case, (script, asked) in CASES.items():
        version = store.add_version(root, project, script, case)
        versions[case] = version.number
        jobs.submit(root, BuildJob(id=case, project=project.id, version=version.number, script=script,
                                   requirements=asked, decor="oak", title="Тумба", author="Мария"))  # fmt: skip
    render_gid = str(os.stat("/dev/dri/renderD128").st_gid) if os.path.exists("/dev/dri/renderD128") else "0"
    gpu = ["--device", "/dev/dri", "--group-add", render_gid] if render_gid != "0" else []
    done = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges", "--memory", "4g", *gpu,
         "-v", f"{RUNTIME}/freecad:/opt/freecad:ro", "-v", f"{RUNTIME}/blender:/opt/blender:ro",
         "-v", f"{SOURCE}:/app/src/lunagpt/cad:ro",
         "-v", f"{root}:/data/cad-projects", IMAGE, "python3", "-c",
         "from pathlib import Path\n"
         "from lunagpt.cad import jobs, worker\n"
         "root = Path('/data/cad-projects')\n"
         "while (job := jobs.claim(root)) is not None:\n"
         "    jobs.finish(root, worker.build(root, job))\n"],
        capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-2000:]
    out = {}
    for case, number in versions.items():
        result = jobs.take_result(root, case)
        assert result is not None, case
        out[case] = (result, store.version_path(root, project.id, number))
    return out


def test_a_good_model_passes_every_check_and_leaves_shop_ready_files(
    results: dict[str, tuple[BuildResult, Path]],
) -> None:
    result, folder = results["good"]
    assert result.ok and not result.error
    assert result.measured == {"width_mm": 600.0, "depth_mm": 400.0, "height_mm": 900.0}
    assert {c.name: c.ok for c in result.checks} == {
        "thickness": True, "requested_size": True, "no_intersections": True, "attached": True, "dxf_outlines": True,
    }  # fmt: skip
    assert [p.code for p in result.parts] == ["bok_lev", "bok_prav", "dno", "kryshka", "polka", "zadnyaya"]
    shelf = next(p for p in result.parts if p.code == "polka")
    assert (shelf.length_mm, shelf.width_mm, shelf.thickness_mm, shelf.kind) == (568.0, 376.0, 16.0, "shelf")
    for role in ("fcstd", "step", "spec", "sketch", "sketch_pdf"):
        assert (folder / result.files[role]).stat().st_size > 0, role
    assert result.files["sketch"] == "P001-tumba_v01_eskiz.png"  # the first page, for the chat
    assert not [c for c in result.checks if not c.ok]  # no warnings either: the picture and the preview were made
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(folder / result.files["sketch_pdf"]).pages]
    assert len(pages) == 4 and "Лист 4 из 4" in pages[3]
    assert "Тумба" in pages[0] and "Автор: Мария" in pages[0] and "600 × 900 × 400 мм" in pages[0]
    assert "ЛДСП 16 мм, дуб светлый" in pages[0]
    assert len(PdfReader(folder / result.files["sketch_pdf"]).pages[0].images) == 1  # the colour picture
    outlines = sorted(p.name for p in (folder / "dxf").iterdir())
    assert outlines[0] == "P001_v01_D01-bok-lev_LDSP16_x1.dxf" and len(outlines) == 6
    assert len(list(readfile(folder / "dxf" / outlines[0]).modelspace())) == 4  # a rectangle: four lines
    # the two sides meet the bottom, the top and the back; the shelf lies between the sides
    pairs = {frozenset((c.a, c.b)) for c in result.contacts}
    assert frozenset(("bok_lev", "dno")) in pairs and frozenset(("polka", "bok_prav")) in pairs
    scratch = ("parts", "job.json", "drawing.json", "thumbnail.png")
    assert not [name for name in scratch if (folder / name).exists()]  # what only the build needed is gone


def test_a_model_wider_than_asked_is_reported_with_both_numbers(results: dict[str, tuple[BuildResult, Path]]) -> None:
    result, folder = results["too_wide"]
    assert not result.ok and not result.error
    failed = {c.name: c.detail for c in result.failed_checks()}
    assert failed == {"requested_size": "width_mm: asked 600, built 650"}
    assert "sketch" not in result.files and not list(folder.glob("*_eskiz.*"))  # nothing to show yet


def test_parts_that_run_through_each_other_are_named(results: dict[str, tuple[BuildResult, Path]]) -> None:
    result, _ = results["crossing"]
    failed = {c.name: c.detail for c in result.failed_checks()}
    assert list(failed) == ["no_intersections"]
    assert "bok_lev x lishnyaya" in failed["no_intersections"]


def test_a_part_thinner_than_its_board_is_named(results: dict[str, tuple[BuildResult, Path]]) -> None:
    result, _ = results["thin"]
    failed = {c.name: c.detail for c in result.failed_checks()}
    assert failed["thickness"] == "tonkaya: 10 mm, LDSP16 is 16 mm"


def test_a_script_error_comes_back_with_its_reason_and_line(results: dict[str, tuple[BuildResult, Path]]) -> None:
    result, _ = results["broken"]
    assert not result.ok
    assert "material 'STEEL' is unknown" in result.error and "line 9" in result.error
    empty, _ = results["empty"]
    assert "made no parts" in empty.error


# ----------------------------------------------------------------- run jobs: any model, no domain


RUNS = {
    "planter": """
outer = Part.makeBox(400, 400, 450)
inner = Part.makeBox(340, 340, 420, App.Vector(30, 30, 30))
hole = Part.makeCylinder(10, 30, App.Vector(200, 200, 0))
show(outer.cut(inner).cut(hole), "Кашпо", color=(0.5, 0.5, 0.5), material="бетон")
""",
    "crossing": """
show(Part.makeBox(100, 100, 100), "Куб", color=(0.9, 0.2, 0.2))
show(Part.makeSphere(40, App.Vector(100, 50, 50)), "Шар", color=(0.2, 0.2, 0.9))
""",
    "tilted": """
bar = Part.makeBox(1500, 40, 90)
bar.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 20)
show(bar, "Брусок спинки", color=(0.6, 0.4, 0.2), material="брус 40 × 90")
leg = Part.makeCylinder(20, 450, App.Vector(300, 300, 0))
show(leg, "Ножка", color=(0.2, 0.2, 0.2))
""",
    "lifted": """
for x, y in ((30, 30), (530, 30), (30, 330), (530, 330)):  # set in under the top, as on a desk
    show(Part.makeBox(40, 40, 700, App.Vector(x, y, 0)), "Ножка", color=(0.6, 0.4, 0.2))
show(Part.makeBox(600, 400, 20, App.Vector(0, 0, 720)), "Столешница", color=(0.6, 0.4, 0.2))
show(Part.makeBox(300, 200, 10, App.Vector(150, 100, 300)), "Полка", color=(0.6, 0.4, 0.2))
""",
    "broken": "import nothing_like_this\n",
    "nothing": "x = Part.makeBox(1, 1, 1)\n",
    "closed": "CABINET",
    "opened": "CABINET"
    + """
sheet("Тумба")
view("front", title="Вид спереди")
dim((0, 0, 0), (W, 0, 0))
dim((0, 0, 0), (0, 0, H), side="left")
sheet("Тумба внутри")
view("front", hide=["Дверь", "Ручка"], title="Вид спереди. Дверь не показана")
dim((0, 0, 0), (0, 0, 300), side="left")
detail("Полка")
label((T + 84, 100, 300), "под провод")
item("Петля накладная", 2, "с доводчиком")
require("Кромки облицевать кромкой.")
""",
}
RUNS["chest"] = carcass.script(
    Carcass(title="Комод", width=900, height=850, depth=450, partitions=1, drawers=3, plinth=60, worktop=20)
)
RUNS["wardrobe"] = carcass.script(
    Carcass(title="Шкаф", width=1000, height=2100, depth=600, shelves=1, rail=True, doors=2, holds="clothes")
)
RUNS["hall"] = wall.script(
    Wall(
        title="Прихожая", width=2400, height=2600, depth=420, bench=True, fronts="frame", handle="knob",
        columns=[
            Column(share=0.4, tiers=[Tier(part="open"), Tier(part="niche", back="slats", hooks=3),
                                     Tier(part="wall_cabinet", doors=2)]),
            Column(share=0.6, tiers=[Tier(part="drawers", drawers=2), Tier(part="niche"),
                                     Tier(part="wall_cabinet", doors=2)]),
        ],
    )
)  # fmt: skip
RUNS["from_sizes"] = carcass.script(
    Carcass(title="Тумба", width=800, height=850, depth=500, shelves=1, doors=2, plinth=100, holds="dishes")
)
# A cabinet whose door hides what is inside: two sides named apart, two shelves, one of them drilled.
RUNS = {
    case: script.replace(
        "CABINET",
        """
W, D, H, T = 600, 400, 900, 16
show(Part.makeBox(T, D, H), "Тумба 1 боковина левая", material="ЛДСП 16 мм")
show(Part.makeBox(T, D, H, App.Vector(W - T, 0, 0)), "Тумба 1 боковина правая", material="ЛДСП 16 мм")
show(Part.makeBox(W - 2 * T, D, T, App.Vector(T, 0, 0)), "Дно", material="ЛДСП 16 мм")
show(Part.makeBox(W - 2 * T, D, T, App.Vector(T, 0, H - T)), "Крышка", material="ЛДСП 16 мм")
shelf = Part.makeBox(W - 2 * T, D - 20, T, App.Vector(T, 20, 300))
show(shelf.cut(Part.makeCylinder(4, T, App.Vector(100, 100, 300))), "Полка", material="ЛДСП 16 мм")
show(Part.makeBox(W, 18, H, App.Vector(0, -18, 0)), "Дверь", material="МДФ 18 мм")
show(Part.makeBox(12, 10, 120, App.Vector(W - 50, -28, 400)), "Ручка", material="металл", bought=True)
""",
    )
    for case, script in RUNS.items()
}


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[RunResult, Path]]:
    root = tmp_path_factory.mktemp("runs")
    root.chmod(0o2775)
    for case, script in RUNS.items():
        jobs.submit(root, RunJob(id=case, script=script))
    render_gid = str(os.stat("/dev/dri/renderD128").st_gid) if os.path.exists("/dev/dri/renderD128") else "0"
    gpu = ["--device", "/dev/dri", "--group-add", render_gid] if render_gid != "0" else []
    done = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges", "--memory", "4g", *gpu,
         "-v", f"{RUNTIME}/freecad:/opt/freecad:ro", "-v", f"{RUNTIME}/blender:/opt/blender:ro",
         "-v", f"{SOURCE}:/app/src/lunagpt/cad:ro",
         "-v", f"{root}:/data/cad-projects", IMAGE, "python3", "-c",
         "from pathlib import Path\n"
         "from lunagpt.cad import jobs, worker\n"
         "root = Path('/data/cad-projects')\n"
         "while (job := jobs.claim(root)) is not None:\n"
         "    jobs.finish(root, worker.run(root, job))\n"
         "jobs.submit(root, jobs.ProbeJob(id='probe', folder='.work/planter', script="
         "'print(round(parts[\"Кашпо\"].Volume / 1000, 1)); parts[\"Кашпо\"].translate(App.Vector(9, 9, 9))'))\n"
         "jobs.submit(root, jobs.ProbeJob(id='outside', folder='../etc', script='print(1)'))\n"
         "jobs.submit(root, jobs.ProbeJob(id='wrong', folder='.work/planter', script='print(parts[\"нет\"])'))\n"
         "while (job := jobs.claim(root)) is not None:\n"
         "    jobs.finish(root, worker.probe(root, job))\n"],
        capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-2000:]
    out = {}
    for case in RUNS:
        result = jobs.take_run(root, case)
        assert result is not None, case
        out[case] = (result, root)
    return out


def test_any_shape_is_measured_and_pictured_with_its_own_colour(runs: dict[str, tuple[RunResult, Path]]) -> None:
    result, root = runs["planter"]
    assert result.ok and result.overall_mm == {"x": 400.0, "y": 400.0, "z": 450.0}
    [part] = result.parts
    assert (part.name, part.material, part.color, part.valid, part.solids) == (
        "Кашпо",
        "бетон",
        [0.5, 0.5, 0.5],
        True,
        1,
    )
    # the kernel's volume: the block less the cavity and the drain hole
    assert part.volume_cm3 == pytest.approx((400 * 400 * 450 - 340 * 340 * 420 - 3.14159 * 100 * 30) / 1000, rel=0.001)
    assert result.intersections == [] and len(result.looks) == 3
    for look in result.looks:
        assert (root / look).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    folder = root / result.folder
    assert (folder / "model.step").stat().st_size > 0 and not (folder / "parts").exists()
    # The files a phone opens: glTF for Android and a browser, USDZ (a zip) for AR on an iPhone.
    assert not (folder / "export_error.txt").exists(), (folder / "export_error.txt").read_text()
    assert (folder / "model.glb").read_bytes()[:4] == b"glTF" and (folder / "model.usdz").read_bytes()[:2] == b"PK"


def test_parts_that_run_through_each_other_are_found_by_the_kernel_whatever_they_are(
    runs: dict[str, tuple[RunResult, Path]],
) -> None:
    result, _ = runs["crossing"]
    assert result.ok and len(result.intersections) == 1 and result.intersections[0].startswith("Куб x Шар:")


def test_a_part_held_by_nothing_is_named_and_what_stands_or_hangs_on_a_wall_is_not(
    runs: dict[str, tuple[RunResult, Path]],
) -> None:
    lifted, _ = runs["lifted"]
    assert lifted.ok and lifted.floating == ["Столешница", "Полка"]  # 20 mm over its legs, and in mid-air
    for name in ("planter", "chest", "wardrobe", "hall"):
        assert runs[name][0].floating == [], name


def test_a_script_that_fails_or_shows_nothing_says_why(runs: dict[str, tuple[RunResult, Path]]) -> None:
    broken, _ = runs["broken"]
    assert not broken.ok and "ModuleNotFoundError" in broken.error and "line 1" in broken.error and broken.looks == []
    nothing, _ = runs["nothing"]
    assert not nothing.ok and "showed nothing" in nothing.error


def test_the_report_gives_what_a_bounding_box_hides(runs: dict[str, tuple[RunResult, Path]]) -> None:
    """Half of the first benchmark's unconfirmed points were a checker with nothing but boxes to go on."""
    planter = runs["planter"][0].parts[0].features
    [hole] = [r for r in planter["round"] if r["kind"] == "hole"]
    assert (hole["diameter_mm"], hole["axis"], hole["length_mm"]) == (20.0, [0.0, 0.0, 1.0], 30.0)
    low, middle, _ = planter["sections"]
    assert low["outlines_xy_mm"] == [[400.0, 400.0], [20.0, 20.0]]  # through the bottom: the block and the drain
    assert middle["outlines_xy_mm"] == [[400.0, 400.0], [340.0, 340.0]]  # the wall is (400 - 340) / 2 = 30

    bar, leg = runs["tilted"][0].parts
    assert bar.size_mm != [1500.0, 40.0, 90.0]  # turned: its box says nothing true about its section
    assert bar.features["true_size_mm"] == [1500.0, 90.0, 40.0] and bar.features["long_side_from_vertical_deg"] == 90.0
    assert bar.features["slanted_faces_deg_from_horizontal"] == [20.0, 70.0]
    [rod] = leg.features["round"]
    assert (rod["kind"], rod["diameter_mm"], rod["length_mm"]) == ("rod", 40.0, 450.0)
    assert leg.features["long_side_from_vertical_deg"] == 0.0 and leg.features["center_mm"] == [300.0, 300.0, 225.0]


def test_a_measurement_of_ones_own_reads_the_model_and_cannot_change_it(
    runs: dict[str, tuple[RunResult, Path]],
) -> None:
    _, root = runs["planter"]
    measured = jobs.take_probe(root, "probe")
    assert measured is not None and measured.output.strip() == str(runs["planter"][0].parts[0].volume_cm3)
    assert "immutable" in measured.error  # the script then tried to move the part: FreeCAD refused
    saved = (root / ".work" / "planter" / "model.FCStd").stat().st_mtime
    assert saved < (root / ".work" / "planter" / "probe.json").stat().st_mtime  # the model was not saved again
    outside = jobs.take_probe(root, "outside")
    assert outside is not None and not outside.ok and "no model to measure" in outside.error
    wrong = jobs.take_probe(root, "wrong")
    assert wrong is not None and not wrong.ok and "KeyError" in wrong.error


def _drawing(runs: dict[str, tuple[RunResult, Path]], case: str) -> dict[str, Any]:
    result, root = runs[case]
    assert result.ok, result.error
    loaded: dict[str, Any] = json.loads((root / result.folder / "drawing.json").read_text(encoding="utf-8"))
    return loaded


def test_identical_parts_are_one_position_whatever_they_were_called(runs: dict[str, tuple[RunResult, Path]]) -> None:
    lines = {line["name"]: line for line in _drawing(runs, "closed")["specification"]}
    assert lines["Тумба боковина"]["quantity"] == 2 and lines["Тумба боковина"]["size_mm"] == [900.0, 400.0, 16.0]
    assert lines["Дно / Крышка"]["quantity"] == 2  # the same board, though nothing in the names says so
    assert not lines["Тумба боковина"]["drawn"] and lines["Дно / Крышка"]["outline"] == "rectangle"
    assert lines["Полка"]["drawn"]  # it has a hole: someone must be told where
    assert lines["Ручка"]["bought"] and not lines["Ручка"]["drawn"]


def test_a_part_behind_another_is_not_shown_until_a_view_uncovers_it(runs: dict[str, tuple[RunResult, Path]]) -> None:
    closed, _ = runs["closed"]
    assert closed.paper.not_shown == ["3 Полка"]  # the door, the sides and the top are all in the way
    opened, root = runs["opened"]
    assert opened.paper.not_shown == [] and opened.paper.error == ""
    kinds = [sheet["document"] for sheet in opened.paper.sheets]
    assert kinds == ["Сборочный чертёж", "Сборочный чертёж", "Спецификация", "Чертёж детали"]
    assert opened.paper.sheets[1]["title"] == "Тумба внутри" and opened.paper.drawn == ["3 Полка"]
    assert (root / opened.paper.file).read_bytes().startswith(b"%PDF")
    assert len(opened.paper.pages) == 4
    assert all((root / page).read_bytes().startswith(b"\x89PNG") for page in opened.paper.pages)


def test_a_drilled_plate_is_drawn_flat_with_its_hole_placed_from_two_edges(
    runs: dict[str, tuple[RunResult, Path]],
) -> None:
    drawing = _drawing(runs, "opened")
    (detail,) = drawing["details"]
    (flat,) = detail["views"]
    assert flat["size"] == [568.0, 380.0]
    sizes = {(d["side"], d["row"], d["value"]) for d in flat["dims"]}
    # The hole is 84 mm from the left end and 80 mm from the front edge; the overall sizes stand outside.
    assert sizes == {("below", 0, 84.0), ("left", 0, 80.0), ("below", 1, 568.0), ("left", 1, 380.0)}
    assert {label["text"] for label in flat["labels"]} == {"Ø8", "s16", "под провод"}
    assert drawing["items"] == [{"name": "Петля накладная", "quantity": 2, "note": "с доводчиком"}]
    assert drawing["requirements"] == ["Кромки облицевать кромкой."]
    inside = drawing["sheets"][1]["views"][0]
    assert inside["title"] == "Вид спереди. Дверь не показана" and not inside["whole"]
    assert {mark["position"] for mark in inside["marks"]} >= {1, 2, 3}


def test_a_piece_built_from_sizes_comes_out_whole_with_every_part_findable(
    runs: dict[str, tuple[RunResult, Path]],
) -> None:
    result, _ = runs["from_sizes"]
    assert result.ok and result.intersections == [] and all(part.valid for part in result.parts)
    assert result.overall_mm == {"x": 800.0, "y": 542.0, "z": 850.0}  # body and back 500, doors 16, handles 26
    paper = result.paper
    assert paper.error == "" and paper.not_shown == [] and paper.drawn == []  # plain boards: sizes are enough
    assert [sheet["title"] for sheet in paper.sheets] == ["Общий вид", "Внутри", "лист 1"]
    lines = {line["name"]: line["quantity"] for line in _drawing(runs, "from_sizes")["specification"]}
    assert lines == {
        "Боковина": 2, "Дно / Крышка": 2, "Цоколь": 1, "Полка": 1, "Задняя стенка": 1, "Дверь": 2, "Ручка": 2,
    }  # fmt: skip
    drawing = _drawing(runs, "from_sizes")
    assert [line["bought"] for line in drawing["specification"]] == [False] * 6 + [True]
    front = drawing["sheets"][0]["views"][0]
    assert front["fills"] and {tuple(fill["color"]) for fill in front["fills"]} >= {(0.82, 0.71, 0.55)}
    # The pictures for a person: the piece in a room, closed and with its doors swung open.
    folder = runs["from_sizes"][1] / result.folder
    assert not (folder / "show_error.txt").exists(), (folder / "show_error.txt").read_text()
    for name in ("show.png", "show_open.png"):
        assert (folder / name).read_bytes().startswith(b"\x89PNG"), name
    assert (folder / "show.png").read_bytes() != (folder / "show_open.png").read_bytes()
    # The passport for people stands beside the strict set, with both pictures on its first sheet.
    assert paper.passport_error == "" and (runs["from_sizes"][1] / paper.passport).read_bytes()[:4] == b"%PDF"
    titles = [sheet["title"] for sheet in paper.passport_sheets]
    assert titles == ["Как это выглядит", "Размеры и что внутри", "Детали для распила"]
    assert [Path(picture).name for picture in paper.pictures] == ["show.png", "show_open.png"]


def test_drawers_and_a_rail_come_out_whole_with_every_part_findable(runs: dict[str, tuple[RunResult, Path]]) -> None:
    for case in ("chest", "wardrobe"):
        result, root = runs[case]
        assert result.ok and result.intersections == [] and all(part.valid for part in result.parts), case
        assert result.paper.not_shown == [] and result.paper.passport_error == "", case
        assert not (root / result.folder / "show_error.txt").exists(), case
    chest = {line["name"]: line["quantity"] for line in _drawing(runs, "chest")["specification"]}
    assert chest["Бок ящика"] == 12 and chest["Стенка ящика"] == 12 and chest["Дно ящика"] == 6
    assert chest["Фасад ящика"] == 6 and chest["Столешница"] == 1
    wardrobe = _drawing(runs, "wardrobe")
    rods = [line for line in wardrobe["specification"] if line["name"].startswith("Штанга")]
    assert [(line["name"], line["bought"], line["quantity"]) for line in rods] == [("Штанга Ø25 × 966 мм", True, 1)]


def test_a_wall_of_furniture_comes_out_whole_with_every_part_findable(runs: dict[str, tuple[RunResult, Path]]) -> None:
    result, root = runs["hall"]
    assert result.ok and result.intersections == [] and all(part.valid for part in result.parts)
    assert result.paper.not_shown == [] and result.paper.passport_error == ""
    assert not (root / result.folder / "show_error.txt").exists()
    names = {line["name"] for line in _drawing(runs, "hall")["specification"]}
    assert {"Сиденье", "Рейка", "Крючок", "Стойка"} <= names
