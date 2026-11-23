"""Review tab, offscreen, with a fake audio output.

Guards: the window showing an effective state that differs from the journal,
corrections lost on restart, Space playing a different span than the selected
line, a second window interleaving writes, and a missing audio device breaking
review.
"""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from historia.core.models import ns_to_samples
from historia.gui.main_window import MainWindow
from historia.playback.decode import DEFAULT_PAD_NS
from historia.playback.port import FakeOutput, PlaybackUnavailable
from historia.review.session import ReviewSession
from tests.support.review import assert_evidence_unchanged, evidence_hashes, reviewable_session


@pytest.fixture
def reviewing(tmp_path: Path, services, dialogs):
    chronicle, vault = reviewable_session(tmp_path)
    out = FakeOutput()
    services.audio_output = lambda: out
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    return chronicle, vault, out


def _open(qtbot, services, chronicle) -> MainWindow:
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    w.tabs.setCurrentWidget(w.review_page)
    qtbot.waitUntil(lambda: w.review_page.model.rowCount() == 3)
    return w


def _press(qtbot, widget, key, modifier=Qt.KeyboardModifier.NoModifier) -> None:
    widget.setFocus()
    qtbot.keyClick(widget, key, modifier)


def test_play_edit_save_and_restart(qtbot, services, reviewing) -> None:
    chronicle, vault, out = reviewing
    evidence = evidence_hashes(vault)
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    line = page.selected_line()
    assert line is not None and line.text == "Sérine ouvre la porte du vaisseau"

    _press(qtbot, page.table, Qt.Key.Key_Space)
    samples, _ = out.played[-1]
    expected = ns_to_samples(line.end_offset_ns + DEFAULT_PAD_NS) - max(
        0, ns_to_samples(line.start_offset_ns - DEFAULT_PAD_NS)
    )
    assert len(samples) == expected
    assert page.player.current.track_ids == (line.track_id,)  # this speaker only

    page.editor.setPlainText("Seryn ouvre la porte du vaisseau")
    page.reason_combo.setCurrentText("misheard name")
    _press(qtbot, page.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert page.model.rows[0].text == "Seryn ouvre la porte du vaisseau"
    assert page.raw_label.text() == "Sérine ouvre la porte du vaisseau"
    assert page.history_list.count() == 1 and "misheard name" in page.history_list.item(0).text()
    assert "Revision 1" in page.revision_label.text()
    w.close()

    w2 = _open(qtbot, services, chronicle)
    page2 = w2.review_page
    assert page2.model.rows[0].text == "Seryn ouvre la porte du vaisseau"
    assert page2.history_list.count() == 1
    assert_evidence_unchanged(vault, evidence)
    w2.close()


def test_reviewed_advances_and_undo_is_a_new_revision(qtbot, services, reviewing) -> None:
    chronicle, vault, _ = reviewing
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    first = page.selected_line().id
    _press(qtbot, page.table, Qt.Key.Key_R)
    assert page.review.line(first).reviewed
    assert page.selected_line().id != first  # moved on to the next line
    page.select_line(first)
    _press(qtbot, page.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert not page.review.line(first).reviewed and page.review.revision == 2
    w.close()


def test_names_lead_the_review_and_search_ignores_accents(qtbot, services, tmp_path) -> None:
    """User review (2026-11-22): every line listed as "not reviewed" was infeasible;
    the review starts from the names the STT did not know."""
    texts = [
        "Sérine ouvre la porte du vaisseau",
        "on passe en hyperespace avec Marata",
        "demain on court un marathon",
    ]
    chronicle, _ = reviewable_session(tmp_path, texts)
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    assert "lines reviewed" not in page.revision_label.text()
    assert page.names_button.text().startswith("Check names (")
    page.search_edit.setText("serine")
    assert [x.text for x in page.model.rows] == ["Sérine ouvre la porte du vaisseau"]
    page.search_edit.setText("")
    page.filter_combo.setCurrentText("Names to check")
    texts = [x.text for x in page.model.rows]
    assert texts == ["on passe en hyperespace avec Marata"]  # "Marata" is no French word
    assert "◆" in page.model.data(page.model.index(0, 3))
    page.select_line(page.model.rows[0].id)
    assert "#c05800" in page.words_label.text()  # the unknown name is highlighted
    w.close()


def test_original_shown_as_plain_text_only_once_corrected(qtbot, services, tmp_path) -> None:
    """User review: "qu'on" was displayed as "qu&#x27;on", and an uncorrected line
    showed the same sentence twice, as if a correction were suggested."""
    chronicle, _ = reviewable_session(tmp_path, ["les trucs qu'on vous a vus", "oui", "non"])
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.select_line(next(x.id for x in page.model.rows if x.text.startswith("les trucs")))
    assert page.raw_label.isHidden() and page.raw_caption.isHidden()
    assert "&#x27;" not in page.words_label.text().replace("&#x27;on", "")  # html only
    page.editor.setPlainText("les trucs qu'on vous a vus hier")
    page.save_text()
    assert not page.raw_label.isHidden()
    assert page.raw_label.text() == "les trucs qu'on vous a vus"
    assert page.raw_label.textFormat() == Qt.TextFormat.PlainText
    w.close()


def test_reviewer_name_is_asked_once(qtbot, services, reviewing, dialogs) -> None:
    chronicle, _, _ = reviewing
    prefs = services.settings.load()
    prefs.reviewer_name = ""
    services.settings.save(prefs)
    dialogs["text"] = "Bea"
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.toggle_reviewed(advance=False)
    assert dialogs["prompts"] and services.settings.load().reviewer_name == "Bea"
    assert page.review.state.applied[-1]["author"] == "Bea"
    w.close()


def test_second_window_is_read_only(qtbot, services, reviewing) -> None:
    chronicle, vault, _ = reviewing
    holder = ReviewSession(vault, services.clock)
    try:
        w = _open(qtbot, services, chronicle)
        page = w.review_page
        assert page.review.read_only and "Read-only" in page.banner.text()
        assert not page.save_button.isEnabled()
        w.close()
    finally:
        holder.close()


def test_speaker_exclude_and_split(qtbot, services, reviewing) -> None:
    chronicle, _, _ = reviewing
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    third = page.model.rows[2]
    page.select_line(third.id)
    page.speaker_combo.setCurrentIndex(page.speaker_combo.findText("Alice"))
    page.apply_speaker()
    assert page.model.rows[2].participant_id != third.base["speaker"]["participant_id"]
    assert "heard on Bob" in page.line_header.text()

    page.exclude("bleed")
    assert page.model.rowCount() == 2
    page.filter_combo.setCurrentText("Excluded")
    assert [x.id for x in page.model.rows] == [third.id]
    page.filter_combo.setCurrentText("All")

    second = page.model.rows[1]  # "on passe en hyperespace avec Maratha"
    page.select_line(second.id)
    page._word_clicked("4")  # "avec": plays the word and selects it
    page.split_here()
    texts = [x.text for x in page.model.rows]
    assert "on passe en hyperespace" in texts and "avec Maratha" in texts
    w.close()


def test_missing_audio_device_is_reported(qtbot, services, reviewing) -> None:
    chronicle, _, _ = reviewing

    def broken():
        raise PlaybackUnavailable("no output device")

    services.audio_output = broken
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    _press(qtbot, page.table, Qt.Key.Key_Space)
    assert "no output device" in page.status.text()
    page.editor.setPlainText("still works")
    page.save_text()
    assert page.model.rows[0].text == "still works"
    w.close()


def test_sessions_tab_opens_review(qtbot, services, reviewing) -> None:
    chronicle, vault, _ = reviewing
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    sp = w.sessions_page
    sp.table.selectRow(0)
    sp.review_selected()
    assert w.tabs.currentWidget() is w.review_page
    assert w.review_page.review is not None and w.review_page.review.vault.id == vault.id
    w.close()


def test_export_writes_effective_files(qtbot, services, reviewing) -> None:
    chronicle, vault, _ = reviewing
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.editor.setPlainText("Seryn ouvre la porte du vaisseau")
    page.save_text()
    page.export()
    md = (vault.root / "transcript" / "effective.md").read_text("utf-8")
    assert "Seryn ouvre la porte du vaisseau" in md and "revision 1" in page.status.text()
    w.close()


def test_audit_sample_and_flagged_filters(qtbot, services, reviewing) -> None:
    chronicle, _, _ = reviewing
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.make_audit_sample()
    assert page.filter_combo.currentText() == "Audit sample"
    assert page.model.rowCount() == 3 and "◎" in page.model.data(page.model.index(0, 3))
    assert not page.audit_button.isEnabled()
    page.filter_combo.setCurrentText("Bleed")
    assert page.model.rowCount() == 0  # nothing suspicious in the synthetic session
    w.close()


def test_manage_dialog_previews_then_deletes(qtbot, services, reviewing, dialogs, tmp_path) -> None:
    chronicle, vault, _ = reviewing
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.open_chronicle(chronicle)
    sp = w.sessions_page
    sp.table.selectRow(0)
    dialog = sp.manage_selected()
    # Export: preview first, then a zip in the chosen folder.
    plan = dialog.preview()
    assert plan and dialog.table.rowCount() == len(plan.items)
    dialogs["folder"] = str(tmp_path)
    assert dialog.execute() and list(tmp_path.glob("*.zip"))
    # Deleting the session needs the typed title.
    dialog.action.setCurrentIndex(dialog.action.findData("session"))
    dialog.preview()
    dialogs["text"] = "wrong"
    assert not dialog.execute() and vault.root.exists()
    assert "type the session title" in dialog.status.text()
    dialog.preview()
    dialogs["text"] = "Night"
    assert dialog.execute(), dialog.status.text()
    assert not vault.root.exists()
    w.close()


def test_legend_button_explains_every_mark(qtbot, services, reviewing) -> None:
    """User request (2026-11-23): a legend for the marks, shown on click only."""
    from types import SimpleNamespace

    from historia.gui.review_model import MARK_LEGEND, marks

    every = SimpleNamespace(
        corrected=True,
        reviewed=True,
        unclear="",
        excluded="noise",
        base={"overlaps_with": ["x"]},
    )
    drawn = marks(every, flagged=True, audit=True, alt=True, names=True, verify=True).split()
    assert drawn == [m for m, _ in MARK_LEGEND]  # same marks, same order

    chronicle, _, _ = reviewing
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    assert not page.legend_label.isVisible()  # not always on screen
    menu = page.legend_button.menu()
    assert menu is not None
    for mark, meaning in MARK_LEGEND:
        assert mark in page.legend_label.text()
        assert meaning.replace("'", "&#x27;") in page.legend_label.text()
    menu.popup(page.legend_button.mapToGlobal(page.legend_button.rect().bottomLeft()))
    qtbot.waitUntil(page.legend_label.isVisible)
    menu.close()
    w.close()


def test_verification_sample_filter_and_progress(qtbot, services, reviewing, dialogs) -> None:
    """Evaluation (2026-11-23): lines drawn by a script, checked by listening."""
    from historia.core.clock import FakeClock
    from historia.review.flags import write_verification_sample
    from historia.review.session import ReviewSession as Rs

    chronicle, vault, _ = reviewing
    with Rs(vault, FakeClock()) as r:
        r.ensure_base("Ana")
        ids = [r.lines()[0].id, r.lines()[2].id]
        write_verification_sample(r, ids, "Ana", {"strata": {"test": 2}, "seed": 1})
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    assert "verification sample 0/2 checked" in page.revision_label.text()
    page.filter_combo.setCurrentText("Verification sample")
    assert [x.id for x in page.model.rows] == ids
    assert "◇" in page.model.data(page.model.index(0, 3))
    page.select_line(ids[0])
    assert "in the verification sample" in page.line_header.text()
    _press(qtbot, page.table, Qt.Key.Key_R)
    assert "verification sample 1/2 checked" in page.revision_label.text()
    page.select_line(ids[1])
    dialogs["text"] = ""  # "What is unclear?" answered with no note: can't tell
    _press(qtbot, page.table, Qt.Key.Key_U)
    assert "verification sample 2/2 checked" in page.revision_label.text()
    w.close()
