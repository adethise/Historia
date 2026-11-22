"""Glossary and name review in the window (ADR 0010), offscreen.

Guards: the glossary changing text by itself, characters becoming speakers, bulk
fixes touching unticked speech, and glossary work lost after restoring a backup.
"""

import shutil
from pathlib import Path

import pytest

from historia.gui.main_window import MainWindow
from historia.playback.port import FakeOutput
from historia.review.glossary import Glossary
from tests.support.review import FIXTURE_SCRIPT, scripted_session


@pytest.fixture
def world(tmp_path: Path, services):
    chronicle, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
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
    qtbot.waitUntil(lambda: w.review_page.model.rowCount() == len(FIXTURE_SCRIPT))
    return w


def _texts(page) -> list[str]:
    return [x.text for x in page.review.lines()]


def test_correcting_a_name_teaches_the_glossary_and_finds_the_others(
    qtbot, services, world
) -> None:
    chronicle, vault, out = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    first = page.model.rows[0]
    page.select_line(first.id)
    page.editor.setPlainText("Seryn ouvre la porte du vaisseau")
    page.save_text()
    assert page.glossary_strip.isVisible() and "Seryn" in page.offer_label.text()
    page.accept_offer(find=True)

    g = page.glossary
    entry = g.find_canonical("Seryn")
    assert entry is not None and "serine" in entry.variants
    origin = entry.variants["serine"].origin
    assert origin["correction_id"] == page.review.state.applied[0]["id"]
    assert origin["session_id"] == vault.id

    dialog = page._dialog
    rows = {
        (dialog.table.items[r].found, r in dialog.table.checked_rows())
        for r in range(dialog.table.rowCount())
    }
    assert rows == {("Sérine", True), ("sérine", False)}  # the amino acid stays unticked
    dialog.table.play_row(0)
    assert out.played  # each row can be heard
    dialog.apply()
    texts = _texts(page)
    assert "Seryn et Tech Tina arrivent" in texts
    assert "direction marathon avec Seryn" in texts
    assert "la sérine est un acide aminé" in texts
    w.close()

    w2 = _open(qtbot, services, chronicle)  # restart: glossary and corrections persist
    assert w2.review_page.glossary.find_canonical("Seryn") is not None
    assert "Seryn et Tech Tina arrivent" in _texts(w2.review_page)
    w2.close()


def test_not_a_name_writes_nothing(qtbot, services, world) -> None:
    chronicle, _, _ = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    line = next(x for x in page.model.rows if x.text.startswith("Tech nous"))
    page.select_line(line.id)
    page.editor.setPlainText("Tech Tina nous attend au hangar")
    page.save_text()
    assert page.glossary_strip.isVisible()
    page.decline_offer()
    assert not page.glossary_strip.isVisible() and page.glossary.revision == 0
    w.close()


def test_name_card_fixes_every_spelling_in_one_decision(qtbot, services, world) -> None:
    chronicle, _, _ = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    dialog = page.open_names()
    row = next(i for i, c in enumerate(dialog.clusters) if "Wugim" in c.spellings)
    dialog.card_list.setCurrentRow(row)
    dialog.canonical.setCurrentText("Vugim")
    dialog.set_spelling("Vouguim", False)  # the reviewer hears something else there
    dialog.apply()
    texts = _texts(page)
    assert "Vugim recule" in texts and "Vouguim tombe" in texts
    entry = page.glossary.find_canonical("Vugim")
    assert set(entry.variants) == {"wugim"}
    assert page.glossary.is_rejected("Vouguim", entry.id)
    w.close()


def test_speaker_list_never_contains_glossary_names(qtbot, services, world) -> None:
    chronicle, _, _ = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.glossary.add_entry("Seryn", "Ana")
    speakers = {page.speaker_combo.itemText(i) for i in range(page.speaker_combo.count())}
    assert speakers == {"Alice", "Bob", "Cat"}
    w.close()


def test_glossary_dialog_rename_ambiguous_export_import(
    qtbot, services, world, dialogs, tmp_path
) -> None:
    chronicle, _, _ = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.glossary.add_entry("Marata", "Ana", variants=["marathon"])
    dialog = page.open_glossary()
    dialog.variants.setCurrentRow(0)
    dialog.toggle_ambiguous()
    assert page.glossary.find_canonical("Marata").variants["marathon"].ambiguous
    dialogs["text"] = "Maràta"
    dialog.rename()
    assert page.glossary.find_canonical("Maràta") is not None
    dialogs["folder"] = str(tmp_path)
    dialog.export()
    exported = next(tmp_path.glob("glossary-*.jsonl"))
    dialogs["file"] = str(exported)
    dialog.import_file()
    assert "Nothing new" in dialog.status.text()
    w.close()


def test_restored_backup_reports_and_keeps_the_glossary(
    qtbot, services, world, dialogs, tmp_path
) -> None:
    chronicle, _, _ = world
    backup = tmp_path / "backup"
    shutil.copytree(chronicle.root, backup)
    w = _open(qtbot, services, chronicle)
    w.review_page.glossary.add_entry("Seryn", "Ana", variants=["Sérine"])
    w.close()
    shutil.rmtree(chronicle.root)
    shutil.copytree(backup, chronicle.root)
    w2 = _open(qtbot, services, chronicle)
    assert any("restored" in text for _, text in dialogs["notes"])
    assert w2.review_page.glossary.find_canonical("Seryn") is not None
    assert "Suggestions (3)" in w2.review_page.suggestions_button.text()
    w2.close()
    assert Glossary(chronicle, services.clock, services.glossary_mirror_root).revision == 2


def test_alternative_reading_is_used_only_on_click(qtbot, services, world) -> None:
    from historia.core.clock import FakeClock
    from historia.transcription.run import transcribe_session
    from tests.support.review import ScriptedStt

    chronicle, vault, _ = world
    heard = [("Alice", "Seryn ouvre la porte du vaisseau"), *FIXTURE_SCRIPT[1:]]
    texts = [t for name in ("Alice", "Bob", "Cat") for who, t in heard if who == name]
    report = transcribe_session(
        chronicle, vault.id, ScriptedStt(texts), FakeClock(), purpose="comparison"
    )
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    first = page.model.rows[0]
    assert first.text == "Sérine ouvre la porte du vaisseau"  # not applied by itself
    page.filter_combo.setCurrentText("Alt readings")
    assert [x.id for x in page.model.rows] == [first.id]
    assert page.alt_box.isVisible() and "Seryn ouvre" in page.alt_label.text()
    page.use_alt_reading()
    assert page.review.line(first.id).text == "Seryn ouvre la porte du vaisseau"
    origin = page.review.state.applied[-1]["origin"]
    assert origin == {
        "type": "suggestion",
        "generator": "alt-reading@1",
        "stt_run_id": report.run_id,
    }
    w.close()


def test_comparison_checkbox_adds_the_flag(qtbot, services, world) -> None:
    chronicle, vault, _ = world
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.open_chronicle(chronicle)
    sp = w.sessions_page
    assert "--glossary-hotwords" not in sp.transcribe_command(vault.id)
    sp.compare_check.setChecked(True)
    assert "--glossary-hotwords" in sp.transcribe_command(vault.id)
    w.close()


def test_lowercase_creature_name_is_offered_to_the_glossary(qtbot, services, tmp_path) -> None:
    """User example: "tetsuwirm" -> "tatzlwyrm" is a name though not capitalized."""
    chronicle, _ = scripted_session(tmp_path, [("Alice", "un tetsuwirm qui apparaît")])
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    page = w.review_page
    w.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: page.model.rowCount() == 1)
    page.editor.setPlainText("un tatzlwyrm qui apparaît")
    page.save_text()
    assert page.glossary_strip.isVisible() and "tatzlwyrm" in page.offer_label.text()
    assert not page.offer_ambiguous.isChecked()  # "tetsuwirm" is no ordinary word
    w.close()


def test_name_card_shows_and_fixes_a_name_heard_as_two_words(qtbot, services, tmp_path) -> None:
    """User example: "vous guip" -> "Vugim"."""
    chronicle, _ = scripted_session(
        tmp_path, [("Alice", "on retourne voir vous guip demain"), ("Bob", "allons à Vugim")]
    )
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.open_chronicle(chronicle)
    page = w.review_page
    qtbot.waitUntil(lambda: page.model.rowCount() == 2)
    page.glossary.add_entry("Vugim", "Ana")
    dialog = page.open_names()
    row = next(i for i, c in enumerate(dialog.clusters) if "guip" in c.spellings)
    dialog.card_list.setCurrentRow(row)
    assert dialog.canonical.currentText() == "Vugim"
    assert "«vous guip»" in dialog.table.item(0, 3).text()
    result = dialog.apply()
    assert result, dialog.status.text()
    assert "on retourne voir Vugim demain" in _texts(page)
    w.close()


def test_applying_a_name_card_rebuilds_the_cards_once(qtbot, services, world, monkeypatch) -> None:
    """The dialog and the page used to rebuild every card separately after each
    click (seconds on a 4-hour session); the page now reuses the dialog's cards."""
    import historia.gui.occurrences as occ_mod
    import historia.gui.review_page as page_mod

    chronicle, _, _ = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    dialog = page.open_names()
    calls = []
    real = occ_mod.name_clusters

    def counting(review, glossary):
        calls.append(1)
        return real(review, glossary)

    monkeypatch.setattr(occ_mod, "name_clusters", counting)
    monkeypatch.setattr(page_mod, "name_clusters", counting)
    row = next(i for i, c in enumerate(dialog.clusters) if "Wugim" in c.spellings)
    dialog.card_list.setCurrentRow(row)
    dialog.canonical.setCurrentText("Vugim")
    dialog.apply()
    assert len(calls) == 1
    assert page.names_button.text() == f"Check names ({len(dialog.clusters)})…"
    assert not any("Wugim" in c.spellings for c in dialog.clusters)
    w.close()


def test_odd_words_are_cleared_together_and_fix_line_opens_the_editor(
    qtbot, services, tmp_path
) -> None:
    """Odd words (heard once, lowercase) do not count as names to check; one click
    clears the ticked ones. "Fix line" opens a card's line for a free-form edit,
    after which the cards are rebuilt."""
    chronicle, _ = scripted_session(
        tmp_path,
        [
            ("Alice", "il y a les Nasashi en dex"),
            ("Bob", "tu es attirément tenu par un gros pignon"),
            ("Alice", "une couleuration elle est consommable"),
            ("Bob", "ok fionnes alors"),
        ],
    )
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    w.tabs.setCurrentWidget(w.review_page)
    page = w.review_page
    qtbot.waitUntil(lambda: page.model.rowCount() == 4)
    assert page.names_button.text() == "Check names (1)…"  # Nasashi; odd words wait
    dialog = page.open_names()
    assert [c.suggested_canonical(page.glossary) for c in dialog.likely] == ["Nasashi"]

    dialog.show_odd_words()
    assert dialog.pages.currentIndex() == 1
    found = [o.found for o in dialog.odd_table.items]
    assert {"attirément", "couleuration", "fionnes"} <= set(found)
    dialog.odd_table.set_checked(found.index("fionnes"), False)  # the reviewer hears a name
    dialog.odd_not_names()
    assert page.glossary.is_rejected("attirément", None)
    assert not page.glossary.is_rejected("fionnes", None)
    assert [o.found for o in dialog.odd_table.items] == ["fionnes"]
    assert page.review.lines()[1].text == "tu es attirément tenu par un gros pignon"

    dialog.card_list.setCurrentRow(0)  # Nasashi: not a name swap, fix the line itself
    dialog.fix_button.click()
    line = page.selected_line()
    assert line is not None and "Nasashi" in line.text
    page.editor.setPlainText("il y a Valérie elle est naze à chier en dex")
    page.save_text()
    assert not any("Nasashi" in c.spellings for c in dialog.clusters)  # cards rebuilt
    assert page.names_button.text() == "Check names…"
    w.close()


def test_fixing_a_line_from_odd_words_keeps_the_list_where_it_was(
    qtbot, services, tmp_path
) -> None:
    """User report: fixing a line from the odd-words list reset its selection.
    Ticks, the screen and the position survive; the fixed word leaves the list and
    the next one is selected."""
    chronicle, _ = scripted_session(
        tmp_path,
        [
            ("Alice", "tu es attirément tenu par un gros pignon"),
            ("Bob", "une couleuration elle est consommable"),
            ("Alice", "on enlevoit le trait de compétence"),
            ("Bob", "ok fionnes alors"),
        ],
    )
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    w.tabs.setCurrentWidget(w.review_page)
    page = w.review_page
    qtbot.waitUntil(lambda: page.model.rowCount() == 4)
    dialog = page.open_names()
    dialog.show_odd_words()
    table = dialog.odd_table
    found = [o.found for o in table.items]
    table.set_checked(found.index("fionnes"), False)
    row = found.index("couleuration")
    table.setCurrentCell(row, 0)
    dialog.odd_fix_button.click()
    assert "couleuration" in page.selected_line().text
    page.editor.setPlainText("une coloration elle est consommable")
    page.save_text()

    assert dialog.on_odd_words() and dialog.pages.currentIndex() == 1
    after = [o.found for o in table.items]
    assert "couleuration" not in after and len(after) == len(found) - 1
    assert table.currentRow() == min(row, len(after) - 1)  # the next word
    unticked = {after[r] for r in range(len(after)) if r not in table.checked_rows()}
    assert unticked == {"fionnes"}
    w.close()


def test_glossary_remove_asks_first_and_updates_the_name_cards(
    qtbot, services, world, dialogs
) -> None:
    chronicle, _, _ = world
    w = _open(qtbot, services, chronicle)
    page = w.review_page
    page.glossary.add_entry("Vugim", "Ana", variants=["Wugim", "Vouguim"])
    page._refresh_names()
    card = next(c for c in page.open_names().clusters if "Wugim" in c.spellings)
    assert card.entry_id  # a known name with spellings still to fix
    dialog = page.open_glossary()
    rows = [dialog.entries.item(i).text() for i in range(dialog.entries.count())]
    dialog.entries.setCurrentRow(next(i for i, t in enumerate(rows) if t.startswith("Vugim")))
    dialogs["confirm"] = False
    dialog.remove_entry()
    assert page.glossary.find_canonical("Vugim") is not None  # declined: nothing written
    dialogs["confirm"] = True
    dialog.remove_entry()
    assert page.glossary.find_canonical("Vugim") is None
    assert all(
        not dialog.entries.item(i).text().startswith("Vugim") for i in range(dialog.entries.count())
    )
    assert "removed" in dialog.status.text()
    card = next(c for c in page.open_names().clusters if "Wugim" in c.spellings)
    assert card.entry_id is None  # offered again as an unknown name
    w.close()


def test_deleting_words_offers_nothing_to_the_glossary(qtbot, services, tmp_path) -> None:
    """User report (2026-11-23): "allez tout" -> "allez" offered “” as a name."""
    chronicle, _ = scripted_session(
        tmp_path,
        [
            ("Alice", "allez tout"),
            ("Alice", "un tetsuwirm qui apparaît"),
            ("Alice", "le tetsuwirm revient"),
        ],
    )
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    page = w.review_page
    w.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: page.model.rowCount() == 3)
    rows = {x.text: x.id for x in page.model.rows}
    for text, fixed in (("allez tout", "allez"), ("un tetsuwirm qui apparaît", "qui apparaît")):
        page.select_line(rows[text])
        page.editor.setPlainText(fixed)
        page.save_text()
        assert not page.glossary_strip.isVisible(), text
    # A real name in the same session is still offered.
    page.select_line(rows["le tetsuwirm revient"])
    page.editor.setPlainText("le tatzlwyrm revient")
    page.save_text()
    assert page.glossary_strip.isVisible() and "tatzlwyrm" in page.offer_label.text()
    w.close()


def test_ordinary_words_replacing_an_unknown_one_are_no_name(qtbot, services, tmp_path) -> None:
    """User report (2026-11-23): "à la garnière" -> "Le gardien" was offered as a name."""
    chronicle, _ = scripted_session(
        tmp_path,
        [
            ("Alice", "à la garnière est vraiment très bon"),
            ("Alice", "une couleuration elle est consommable"),
        ],
    )
    prefs = services.settings.load()
    prefs.reviewer_name = "Ana"
    services.settings.save(prefs)
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    w.open_chronicle(chronicle)
    page = w.review_page
    w.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: page.model.rowCount() == 2)
    rows = [x.id for x in page.model.rows]
    fixes = ("Le gardien est vraiment très bon", "une coloration elle est consommable")
    for line_id, fixed in zip(rows, fixes, strict=True):
        page.select_line(line_id)
        page.editor.setPlainText(fixed)
        page.save_text()
        assert not page.glossary_strip.isVisible(), fixed
    w.close()
