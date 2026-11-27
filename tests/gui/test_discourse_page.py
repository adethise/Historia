"""Discourse tab, offscreen, with a fake local model server and a real worker process.

Guards: the window showing labels that differ from the journal, corrections lost on
restart, and a failed run looking like a finished one.
"""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from historia.core.clock import FakeClock
from historia.gui.classify_dialog import pilot_windows
from historia.gui.discourse_page import describe
from historia.gui.main_window import MainWindow
from historia.playback.port import FakeOutput
from historia.review.session import ReviewSession
from historia.skills import table
from historia.skills.classify.labels import LabelReview
from historia.skills.classify.run import RunOptions, classify_session, list_runs
from historia.skills.classify.schema import LabelSet
from historia.skills.classify.windows import WindowParams
from tests.support.fake_local_server import FakeLocalServer
from tests.support.fake_model import FakeModel, good_answer
from tests.support.review import assert_evidence_unchanged, evidence_hashes, scripted_session

SCRIPT = [
    ("Alice", "la porte est verrouillée"),
    ("Bob", "je frappe à la serrure"),
    ("Cat", "une blague sur le baron"),
    ("Alice", "peut-être demain"),
    ("Bob", "on continue"),
    ("Cat", "oui"),
]
SMALL = RunOptions("fake-local", windows=WindowParams(2, 2, 1, 1), workers=1)
NONE = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def world(tmp_path: Path, services, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # the worker's settings
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    out = FakeOutput()
    services.audio_output = lambda: out
    with ReviewSession(vault, FakeClock()) as review:
        review.ensure_base("Ana")
    return chronicle, vault, out


def local(model: FakeModel | None = None) -> FakeModel:
    model = model or FakeModel()
    model.name, model.off_machine = "local", False
    return model


def classify(chronicle, vault, model=None, options=SMALL) -> str:
    return classify_session(
        chronicle, vault.id, local(model), FakeClock(), options, author="Op"
    ).run_id


def open_window(qtbot, services, chronicle) -> MainWindow:
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    w.tabs.setCurrentWidget(w.discourse_page)
    return w


def line_id(page, fragment: str) -> str:
    return next(x.id for x in page.labels.lines() if fragment in x.text)


def press(qtbot, page, key, modifier=NONE) -> None:
    page.tree.setFocus()
    qtbot.keyClick(page.tree, key, modifier)


def on_disk(vault) -> LabelReview:
    return LabelReview(ReviewSession(vault, FakeClock(), write=False), FakeClock())


def test_opens_on_what_deserves_a_look_with_its_exchange_around_it(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault)
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    assert page.filter_combo.currentText() == "Needs a look"
    flagged = line_id(page, "peut-être")
    assert flagged in page._items and "⚑" in page._items[flagged].text(4)
    assert line_id(page, "blague") in page._items  # same exchange, shown for context
    assert line_id(page, "porte") not in page._items
    assert "1 of 6 lines deserve a look" in page.count_label.text()
    page.select_line(flagged)
    assert page.exchange_label.text() == "Exchange: Ils parlent."
    assert page.text_label.text() == "peut-être demain"
    assert page.why_label.text() == "⚑ the model is unsure"
    assert "ou bien une question" in page.because_label.text()
    page.filter_combo.setCurrentText("All")
    assert len(page._items) == 6
    for name, expected in (("Events", 2), ("Jokes and sarcasm", 1), ("Corrected", 0)):
        page.filter_combo.setCurrentText(name)
        assert len(page._items) == expected, name
    page.filter_combo.setCurrentText("All")
    page.search.setText("PEUT-ETRE")
    assert list(page._items) == [flagged]
    w.close()


def test_correct_accept_undo_and_restart(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault)
    evidence = evidence_hashes(vault)
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    page.filter_combo.setCurrentText("All")
    strike, door = line_id(page, "frappe"), line_id(page, "porte")
    page.select_line(strike)
    combo = page.combos["fiction"]
    assert combo.currentData() == "declared"
    combo.setCurrentIndex(combo.findData("hypothetical"))
    combo.activated.emit(combo.currentIndex())
    assert "hypothetical" in page._items[strike].text(3) and "✎" in page._items[strike].text(4)
    assert page.model_label.text().startswith("The model says") and page.history.count() == 1

    press(qtbot, page, Qt.Key.Key_A)  # accepts the exchange, moves to the next
    assert "✓" in page._items[door].text(4)
    assert "✎" in page._items[strike].text(4)  # a correction is not overwritten
    assert page.selected_lines() == [line_id(page, "peut-être")]  # the next one flagged
    disk = on_disk(vault).labels()
    assert disk[door].origin == "accepted" and disk[strike].origin == "corrected"

    press(qtbot, page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert on_disk(vault).labels()[door].origin == "model"
    assert page.selected_lines() == [door]
    w.close()

    w2 = open_window(qtbot, services, chronicle)
    page2 = w2.discourse_page
    page2.filter_combo.setCurrentText("Corrected")
    assert list(page2._items) == [strike]
    assert page2.combos["fiction"].currentData() == "hypothetical"
    assert_evidence_unchanged(vault, evidence)
    w2.close()


def test_a_change_applies_to_every_selected_line(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault)
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    page.filter_combo.setCurrentText("All")
    ids = [line_id(page, "blague"), line_id(page, "continue")]
    page.tree.clearSelection()
    for i in ids:
        page._items[i].setSelected(True)
    assert page.combos["sincerity"].currentText() == "(several)"
    page.topics["off_topic"].click()
    disk = on_disk(vault).labels()
    for i in ids:
        assert "off_topic" in disk[i].sets[0].topic
    page.topics["off_topic"].click()
    page.topics["fiction"].click()  # no topic left: refused, shown again as it was
    assert "Not saved" in page.status.text()
    w.close()


def test_play_uses_the_selected_lines(qtbot, services, world) -> None:
    chronicle, vault, out = world
    classify(chronicle, vault)
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    page.filter_combo.setCurrentText("All")
    page.select_line(line_id(page, "frappe"))
    press(qtbot, page, Qt.Key.Key_Space)
    track = page.labels.review.line(line_id(page, "frappe")).track_id
    assert out.played and w.review_page.player.current.track_ids == (track,)
    press(qtbot, page, Qt.Key.Key_Space)
    assert w.review_page.player.current is None
    w.close()


def test_a_text_correction_in_the_review_tab_shows_the_label_as_stale(
    qtbot, services, world
) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault)
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    door = line_id(page, "porte")
    w.tabs.setCurrentWidget(w.review_page)
    w.review_page.review.correct_text(door, "la grande porte est ouverte", "Ana")
    w.tabs.setCurrentWidget(page)
    assert "≠" in page._items[door].text(4)
    assert page._items[door].text(2) == "la grande porte est ouverte"
    w.close()


def test_the_dialog_checks_the_model_and_saves_roles(qtbot, services, world, tmp_path) -> None:
    chronicle, vault, _ = world
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    assert page.count_label.text() == "Not classified yet"
    dialog = page.open_classify()
    assert dialog is not None and dialog.how.currentData() == "start"
    dialog.role[0].setCurrentIndex(dialog.role[0].findData("gm"))
    dialog.characters[1].setText("Seryn, Tech Tina")
    assert dialog.save()
    assert "6 line(s); 1 of 1 part(s)" in dialog.status.text()
    assert "Nothing is sent" in dialog.status.text()
    assert "Choose a model file" in dialog.status.text()
    assert not dialog.start_button.isEnabled()
    model = tmp_path / "models" / "a-model-Q4_K_M.gguf"
    model.parent.mkdir()
    model.write_bytes(b"GGUF")
    (model.parent / "b-model-00002-of-00002.gguf").write_bytes(b"GGUF")
    (model.parent / "b-model-00001-of-00002.gguf").write_bytes(b"GGUF")
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    services.ask_open_file = lambda parent, title: str(model if "model" in title else exe)
    dialog.browse_model()
    dialog.browse_exe()
    assert [dialog.model_file.itemText(i) for i in range(dialog.model_file.count())] == [
        str(model),
        str(model.parent / "b-model-00001-of-00002.gguf"),
    ]
    assert dialog.save() and dialog.start_button.isEnabled()
    dialog.how.setCurrentIndex(1)  # any change needs saving again
    assert not dialog.start_button.isEnabled()
    dialog.server_url.setText("http://example.com:8080")
    assert dialog.save() and not dialog.start_button.isEnabled()
    assert "only a model server on this computer" in dialog.status.text()
    dialog.how.setCurrentIndex(0)
    assert dialog.save()
    dialog.start()
    assert dialog.choice.args == ("--model-file", str(model), "--server-exe", str(exe))
    page.stop_classification()  # the fake files are no model: stop the worker it started
    qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
    roles = table.load_roles(chronicle)
    assert {r.role for r in roles.values()} == {"gm", "unknown"}
    assert ("Seryn", "Tech Tina") in {r.characters for r in roles.values()}
    prefs = services.settings.load()
    assert (prefs.llm_model_file, prefs.llm_server_exe) == (str(model), str(exe))
    again = page.open_classify()  # prefilled
    assert again.role[0].currentData() == "gm" and again.model_file.currentText() == str(model)
    again.reject()
    w.close()


def use_server(services, url: str) -> None:
    prefs = services.settings.load()
    prefs.llm_server_url, prefs.llm_model_file = url, ""
    services.settings.save(prefs)


def test_classify_in_the_worker_then_labels_appear(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    with FakeLocalServer() as server:
        use_server(services, server.url)
        w = open_window(qtbot, services, chronicle)
        page = w.discourse_page
        dialog = page.open_classify()
        assert dialog.how.currentData() == "running"
        assert dialog.save() and dialog.start_button.isEnabled()
        evidence = evidence_hashes(vault)
        dialog.start()
        assert page.busy and not page.classify_button.isEnabled()
        qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
        assert len(server.requests) == 1
    assert "finished: completed: 6 line(s) in 1/1 part(s)" in page.status.text()
    assert "1 of 6 lines" in page.count_label.text()
    assert page.classify_button.isEnabled() and not page.progress.isVisible()
    assert_evidence_unchanged(vault, evidence)
    assert (vault.root / "transcript" / "labels.jsonl").exists()
    w.close()


def test_a_failed_run_is_shown_and_can_be_retried(qtbot, services, world, dialogs) -> None:
    chronicle, vault, _ = world

    def fails_on_the_joke(request, n):
        target = request.user.split("\n> ")[1]
        return "{}" if "blague" in target else good_answer(request)

    classify(chronicle, vault, FakeModel(fails_on_the_joke))
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    assert page.count_label.text() == "Not classified yet"  # incomplete: no effect
    assert page.retry_button.isVisible()
    page.run_combo.setCurrentIndex(1)  # a person may choose it
    page._run_chosen()
    page.filter_combo.setCurrentText("Not labelled")
    assert len(page._items) == 2
    page.undo()
    assert page.count_label.text() == "Not classified yet"
    with FakeLocalServer("fake-local") as server:
        use_server(services, server.url)
        page.retry()
        qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
        assert len(server.requests) == 1  # only the part that failed
    assert list_runs(vault)[0]["status"] == "completed"
    assert not page.retry_button.isVisible()
    assert "of 6 lines" in page.count_label.text()

    before = page.labels.run_id
    page._start("Ana", ["--server-url", server.url])  # nothing listens any more
    qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
    assert "did not finish" in page.status.text() and "no model" in page.status.text()
    assert dialogs["notes"] and page.labels.run_id == before
    w.close()


def test_a_pilot_is_a_preview_that_cannot_be_edited(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault, options=RunOptions("m", windows=SMALL.windows, pilot=(1,)))
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    assert page.count_label.text() == "Not classified yet"
    page.run_combo.setCurrentIndex(1)
    page._run_chosen()
    page.filter_combo.setCurrentText("Events")
    assert len(page._items) == 2
    assert not page.combos["fiction"].isEnabled() and not page.accept_button.isEnabled()
    press(qtbot, page, Qt.Key.Key_A)
    assert "preview" in page.status.text()
    assert not (vault.root / "corrections" / "labels.jsonl").exists()
    page.export()
    assert "preview cannot be exported" in page.status.text()
    page.run_combo.setCurrentIndex(0)
    page._run_chosen()
    assert page.count_label.text() == "Not classified yet"
    w.close()


def test_check_sample_flow(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault)
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    page.open_check_sample()
    assert page.filter_combo.currentText() == "Check sample"
    sample = set(page._items)
    assert sample == set(page.labels.check_sample())
    page.tree.selectAll()
    page.accept_selected()
    assert f"check: {len(sample)}/{len(sample)} judged, 0 wrong" in page.count_label.text()
    w.close()


def test_read_only_and_closed_reviews_cannot_be_edited(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    classify(chronicle, vault)
    holder = ReviewSession(vault, FakeClock())  # another window reviews this session
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    page.filter_combo.setCurrentText("All")
    page.select_line(line_id(page, "frappe"))
    assert not page.combos["fiction"].isEnabled() and not page.classify_button.isEnabled()
    press(qtbot, page, Qt.Key.Key_A)
    assert "read-only" in page.status.text()
    holder.close()
    w.close()

    w2 = open_window(qtbot, services, chronicle)
    page2 = w2.discourse_page
    page2.filter_combo.setCurrentText("All")
    page2.select_line(line_id(page2, "frappe"))
    w2.review_page.close_review()  # as the Manage dialog does
    press(qtbot, page2, Qt.Key.Key_A)
    assert not (vault.root / "corrections" / "labels.jsonl").exists()
    w2.close()


def test_pilot_windows_are_spread() -> None:
    assert pilot_windows(52) == (9, 27, 44)
    assert pilot_windows(2) == (1, 2) and pilot_windows(0) == ()


def test_describe_is_short_and_says_what_is_unusual() -> None:
    plain = LabelSet(("fiction",), "in_character", "assert", "sincere", "claimed")
    assert describe(plain) == "in character · assert · claimed"
    odd = LabelSet(("rules", "fiction"), "unclear", "other", "joke", "none", "low", garbled=True)
    assert describe(odd) == "unclear · other · joke · rules+fiction · misheard · unsure"
