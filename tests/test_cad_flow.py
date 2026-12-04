"""No dead ends: in every situation a project can be in, the person has a way forward and a way out.

The owner's rule, checked over every combination the store can hold, not over a few examples."""

import itertools
from pathlib import Path

import pytest

from lunagpt.cad import flow, store
from lunagpt.cad.store import STATUS_ORDER, Job, Project, Question, Version


def _projects() -> list[Project]:
    """Every shape of project: each milestone, with and without a build under way, a failure, a question
    with or without a recommended answer, one or several versions, archived or not."""
    out = []
    for status, building, failed, archived, question, versions in itertools.product(
        STATUS_ORDER, (False, True), (False, True), (False, True), ("none", "plain", "recommended"), (0, 1, 3)
    ):
        project = Project(id="P001-x", number=1, title="Шкаф", owner=1, status=status, archived=archived)
        project.job = Job(id="j", stage="sketch", version=1) if building else None
        project.failure = "не сошлись размеры" if failed else ""
        if question != "none":
            project.question = Question(text="Какой цвет?", options=["Белый", "Дуб"],
                                        recommended=0 if question == "recommended" else None)  # fmt: skip
        project.versions = [Version(number=n, stage="sketch", ok=True) for n in range(1, versions + 1)]
        project.versions.append(Version(number=versions + 1))  # one the checks refused: not a version to show
        out.append(project)
    return out


@pytest.mark.parametrize("in_conversation", [False, True])
def test_every_situation_has_a_way_forward_and_a_way_to_leave(in_conversation: bool) -> None:
    seen = set()
    for project in _projects():
        where = flow.situation(project)
        seen.add(where)
        kinds = {move.kind for move in flow.moves(project, in_conversation)}
        codes = [move.code for move in flow.moves(project, in_conversation)]
        assert "leave" in kinds, f"{where}: nowhere to go from here"
        assert len(codes) == len(set(codes)), f"{where}: a button twice"
        if where == "building":
            continue  # the way forward is the result itself, which arrives without a press
        if where == "talk" and in_conversation:
            continue  # the way forward is to answer the question by typing or by its option buttons
        assert "forward" in kinds, f"{where}: no next step"
    assert seen == set(flow.SITUATIONS)  # the walk reached every situation there is
    assert set(flow.STATUS_LABELS) == set(flow.SITUATIONS)


def test_buttons_fit_a_phone_and_the_main_choices_stay_few() -> None:
    """Two buttons share a row; a longer title is cut off with «…» (seen on the owner's phone, 2026-12-05)."""
    for project in _projects():
        for in_conversation in (False, True):
            listed = flow.moves(project, in_conversation)
            for move in listed:
                words = move.title.split(" ", 1)[1]  # after the emoji or the arrow
                assert move.wide or len(words) <= flow.MAX_TITLE, f"{move.title!r} will be cut off"
            main = [move for move in listed if not move.more]
            assert len(main) <= 5, f"{flow.situation(project)}: {len(main)} choices at once"
            assert any(move.kind == "leave" for move in main)  # the way out is never hidden behind «Ещё»


def test_anything_decided_can_be_changed_and_a_failure_offers_another_try() -> None:
    for project in _projects():
        where = flow.situation(project)
        codes = {move.code for move in flow.moves(project)}
        if where in ("brief", "sketch", "done", "built", "failed"):
            assert flow.CHANGE.code in codes, where
        if where == "failed":
            assert flow.RETRY.code in codes
        if where == "archived":
            assert codes >= {flow.RESTORE.code, flow.LIST.code}  # put away is not lost
        if len(store.built_versions(project)) > 1 and where not in ("archived", "building", "talk"):
            assert flow.VERSIONS.code in codes, where  # an earlier version is always reachable


def test_a_finished_project_leads_on_into_real_life_and_into_the_next_project() -> None:
    done = Project(id="P001-x", number=1, title="Шкаф", owner=1, status="done", versions=[Version(number=1, ok=True)])
    assert [move.title for move in flow.moves(done) if not move.more] == [
        "🖨 Альбом PDF", "📱 3D-модель", "✏️ Изменить", "🔨 Собрано", "← Проекты",
    ]  # fmt: skip
    codes = [move.code for move in flow.moves(done)]
    for move in (flow.BUILT, flow.SHOPPING, flow.REMIND, flow.PRICE, flow.FORK, flow.MODEL_3D, flow.ALBUM_FILE):
        assert move.code in codes
    built = done.model_copy(update={"status": "built"})
    assert {flow.CHANGE.code, flow.FORK.code} <= {move.code for move in flow.moves(built)}


def test_a_button_from_an_old_message_is_refused_once_it_no_longer_applies() -> None:
    project = Project(id="P001-x", number=1, title="Шкаф", owner=1, status="brief")
    assert flow.allowed(project, flow.SKETCH.code) and flow.allowed(project, flow.PAUSE.code)
    assert not flow.allowed(project, flow.ALBUM.code)  # there is no sketch to make an album from yet
    project.job = Job(id="j", stage="sketch", version=1)
    assert not flow.allowed(project, flow.SKETCH.code)  # pressed twice: the second press starts nothing
    project.job, project.archived = None, True
    assert not flow.allowed(project, flow.CHANGE.code) and flow.allowed(project, flow.RESTORE.code)


def test_projects_are_private_shelved_and_found_by_the_start_of_a_word(tmp_path: Path) -> None:
    hall = store.create(tmp_path, "Шкаф в прихожую", owner=1)
    hall.brief.kind, hall.brief.room, hall.status = "шкаф", "прихожая", "done"
    store.save(tmp_path, hall)
    stand = store.create(tmp_path, "Тумба под телевизор", owner=1)
    other = store.create(tmp_path, "Тумба в спальню", owner=2)
    old = store.create(tmp_path, "Полка для обуви", owner=1)
    old.archived = True
    store.save(tmp_path, old)

    assert [p.title for p in store.listing(tmp_path, 1, "active")] == ["Тумба под телевизор"]
    assert [p.title for p in store.listing(tmp_path, 1, "done")] == ["Шкаф в прихожую"]
    assert [p.title for p in store.listing(tmp_path, 1, "archive")] == ["Полка для обуви"]
    assert [p.title for p in store.listing(tmp_path, 2, "active")] == [other.title]

    assert [p.title for p in store.find(tmp_path, 1, "тумбы")] == [stand.title]  # not the other person's
    assert [p.title for p in store.find(tmp_path, 1, "шкаф прихожей")] == ["Шкаф в прихожую"]
    assert [p.title for p in store.find(tmp_path, 1, "обувь")] == ["Полка для обуви"]  # the archive is searched
    assert store.find(tmp_path, 1, "кровать") == [] and store.find(tmp_path, 1, " ") == []
    assert [p.number for p in store.find(tmp_path, 1, "P001")] == [1]  # by its number too


def test_a_project_made_from_another_keeps_what_was_decided_and_where_it_came_from(tmp_path: Path) -> None:
    source = store.create(tmp_path, "Шкаф в прихожую", owner=1)
    source.requirements.width_mm, source.decor, source.brief.kind = 800, "oak", "шкаф"
    source.summary, source.assembly = "Открытый шкаф.", ["Соберите корпус."]
    store.add_photo(tmp_path, source, b"jpeg-bytes")
    store.add_version(tmp_path, source, "panel('a', 'A', (16, 100, 100))", "первая")
    store.save(tmp_path, source)

    copy = store.fork(tmp_path, source, 1, "Шкаф в детскую")
    assert copy.id == "P002-shkaf-v-detskuyu" and copy.owner == 1 and copy.status == "brief"
    assert (copy.requirements.width_mm, copy.decor, copy.brief.kind) == (800, "oak", "шкаф")
    assert copy.based_on is not None and (copy.based_on.project, copy.based_on.version) == (source.id, 1)
    assert copy.based_on.title == "Шкаф в прихожую" and copy.versions == []
    assert (tmp_path / copy.id / "refs" / "01.jpg").read_bytes() == b"jpeg-bytes"
    assert store.seed_of(tmp_path, copy.id) == "panel('a', 'A', (16, 100, 100))"  # it starts from the source's model
    assert store.seed_of(tmp_path, source.id) is None
    copy.brief.kind = "стеллаж"
    store.save(tmp_path, copy)
    again = store.load(tmp_path, source.id)
    assert again is not None and again.brief.kind == "шкаф" and len(again.versions) == 1  # the source is untouched


def test_an_old_conversation_is_kept_short_and_a_save_marks_the_project_as_touched(tmp_path: Path) -> None:
    project = store.create(tmp_path, "Шкаф", owner=1)
    before = project.updated
    for index in range(store.MAX_CHAT_TURNS + 5):
        project.say("user", f"ответ {index}")
    assert len(project.chat) == store.MAX_CHAT_TURNS and project.chat[-1].text == f"ответ {store.MAX_CHAT_TURNS + 4}"
    store.save(tmp_path, project)
    assert project.updated >= before
