"""Discourse tab, offscreen, with a fake model in a real worker process.

Guards: the window showing labels that differ from the journal, corrections lost on
restart, text sent without a recorded agreement, and a failed run looking like a
finished one.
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
from historia.skills import table, text_consent
from historia.skills.classify.labels import LabelReview
from historia.skills.classify.run import RunOptions, classify_session, list_runs
from historia.skills.classify.schema import LabelSet
from historia.skills.classify.windows import WindowParams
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
SMALL = RunOptions("fake-model", windows=WindowParams(2, 2, 1, 1), workers=1)
NONE = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def world(tmp_path: Path, services):
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    out = FakeOutput()
    services.audio_output = lambda: out
    with ReviewSession(vault, FakeClock()) as review:
        review.ensure_base("Ana")
    return chronicle, vault, out


def agree(vault) -> None:
    everyone = {p["id"]: True for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", everyone, "Op")


def classify(chronicle, vault, model=None, options=SMALL) -> str:
    agree(vault)
    return classify_session(
        chronicle, vault.id, model or FakeModel(), FakeClock(), options, author="Op"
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


def test_nothing_is_sent_before_agreement_key_and_start(qtbot, services, world, api_keys) -> None:
    chronicle, vault, _ = world
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    assert page.count_label.text() == "Not classified yet"
    dialog = page.open_classify()
    assert dialog is not None
    assert not any(b.isChecked() for b in dialog.agree)
    assert "No Anthropic API key" in dialog.status.text()
    assert not dialog.save() and "agreed" in dialog.status.text()
    dialog.agree[0].setChecked(True)
    dialog.role[0].setCurrentIndex(dialog.role[0].findData("gm"))
    dialog.characters[1].setText("Seryn, Tech Tina")
    dialog._changed()
    assert dialog.save()
    assert not dialog.start_button.isEnabled()  # no key yet
    api_keys.set("k")
    assert dialog.save() and dialog.start_button.isEnabled()
    assert "2 line(s) can be sent, 4 withheld" in dialog.status.text()
    assert "Nothing was sent" in dialog.status.text()
    dialog.agree[1].setChecked(True)  # any change needs saving again
    assert not dialog.start_button.isEnabled()
    dialog.reject()
    assert len(text_consent.agreed(vault, "anthropic")) == 1
    roles = table.load_roles(chronicle)
    assert {r.role for r in roles.values()} == {"gm", "unknown"}
    assert ("Seryn", "Tech Tina") in {r.characters for r in roles.values()}
    assert list_runs(vault) == []
    again = page.open_classify()  # prefilled
    assert again.agree[0].isChecked() and again.role[0].currentData() == "gm"
    assert again.characters[1].text() == "Seryn, Tech Tina"
    again.reject()
    w.close()


def test_classify_in_the_worker_then_labels_appear(qtbot, services, world, api_keys) -> None:
    chronicle, vault, _ = world
    api_keys.set("k")
    w = open_window(qtbot, services, chronicle)
    page = w.discourse_page
    dialog = page.open_classify()
    for b in dialog.agree:
        b.setChecked(True)
    assert dialog.save()
    evidence = evidence_hashes(vault)
    dialog.start()
    assert page.busy and not page.classify_button.isEnabled()
    qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
    assert "finished: completed: 6 line(s) in 1/1 window(s)" in page.status.text()
    assert "1 of 6 lines" in page.count_label.text()
    assert page.classify_button.isEnabled() and not page.progress.isVisible()
    assert_evidence_unchanged(vault, evidence)
    assert (vault.root / "transcript" / "labels.jsonl").exists()
    w.close()


def test_a_failed_run_is_shown_and_can_be_retried(
    qtbot, services, world, dialogs, monkeypatch
) -> None:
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
    page.retry()
    qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
    assert list_runs(vault)[0]["status"] == "completed"
    assert not page.retry_button.isVisible()
    assert "of 6 lines" in page.count_label.text()

    monkeypatch.setenv("FAKE_MODEL_MODE", "auth")
    before = page.labels.run_id
    page._start("Ana", ["--model", "fake-model"])
    qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
    assert "did not finish" in page.status.text() and "key" in page.status.text()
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


def test_api_key_menu(qtbot, services, world, api_keys, dialogs) -> None:
    chronicle, _, _ = world
    w = open_window(qtbot, services, chronicle)
    dialogs["text"] = " secret-key "
    w.set_api_key()
    assert api_keys.token == " secret-key "  # stripped by the store itself
    assert "secret-key" not in w.statusBar().currentMessage()
    w.forget_api_key()
    assert api_keys.token is None
    w.close()


def test_pilot_windows_are_spread() -> None:
    assert pilot_windows(52) == (9, 27, 44)
    assert pilot_windows(2) == (1, 2) and pilot_windows(0) == ()


def test_describe_is_short_and_says_what_is_unusual() -> None:
    plain = LabelSet(("fiction",), "in_character", "assert", "sincere", "claimed")
    assert describe(plain) == "in character · assert · claimed"
    odd = LabelSet(("rules", "fiction"), "unclear", "other", "joke", "none", "low", garbled=True)
    assert describe(odd) == "unclear · other · joke · rules+fiction · misheard · unsure"
