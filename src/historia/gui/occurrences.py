"""Reviewed bulk correction: occurrence lists and name cluster cards (ADR 0010).

Every occurrence is a row with its own checkbox, its line in context, and Play.
Defaults come from the suggestion engine: exact, unambiguous variants ticked;
ambiguous variants (also ordinary words) and similar spellings unticked. Applying
writes one correction per changed line, as one batch that can be undone.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.review.glossary import Glossary, GlossaryError
from historia.review.session import ReviewError, ReviewSession
from historia.review.suggestions import (
    SIMILAR,
    Cluster,
    Occurrence,
    apply_cluster,
    apply_occurrences,
    dismiss_cluster,
    dismiss_clusters,
    fitted,
    misheard_form_is_ambiguous,
    name_clusters,
)

Play = Callable[[str], None]  # play a line by id
FixLine = Callable[[str], None]  # open a line in the review editor, by id


def _context(text: str, start: int, end: int, width: int = 40) -> str:
    left = text[max(0, start - width) : start]
    right = text[end : end + width]
    before = "…" if start > width else ""
    after = "…" if end + width < len(text) else ""
    return f"{before}{left}«{text[start:end]}»{right}{after}"


class OccurrenceTable(QTableWidget):
    """Checkable rows of occurrences. Double-click (or Space) plays the line."""

    changed = Signal()

    def __init__(self, review: ReviewSession, play: Play, parent: QWidget | None = None):
        super().__init__(0, 5, parent)
        self.review = review
        self.play = play
        self.items: list[Occurrence] = []
        self.setHorizontalHeaderLabels(["Fix", "Time", "Speaker", "Line", "Note"])
        self.verticalHeader().setVisible(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        h = self.horizontalHeader()
        for col in (0, 1, 2, 4):
            h.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.cellDoubleClicked.connect(lambda row, _c: self.play_row(row))
        self.itemChanged.connect(lambda _i: self.changed.emit())

    def set_occurrences(self, items: list[Occurrence]) -> None:
        self.blockSignals(True)
        self.items = list(items)
        self.setRowCount(len(items))
        rec = self.review.manifest.get("recording_started_offset_ns") or 0
        for row, o in enumerate(items):
            line = self.review.line(o.line_id)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Checked if o.preselected else Qt.CheckState.Unchecked)
            self.setItem(row, 0, check)
            s = max(0, line.start_offset_ns - rec) // 1_000_000_000
            self.setItem(
                row, 1, QTableWidgetItem(f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}")
            )
            self.setItem(
                row, 2, QTableWidgetItem(self.review.participant_name(line.participant_id))
            )
            self.setItem(row, 3, QTableWidgetItem(_context(line.text, o.start, o.end)))
            note = []
            if o.generator == SIMILAR:
                note.append("similar spelling")
            if o.ambiguous:
                note.append("ambiguous: listen first")
            self.setItem(row, 4, QTableWidgetItem(", ".join(note)))
        self.blockSignals(False)
        self.changed.emit()

    def replace_items(self, items: list[Occurrence]) -> None:
        """Same rows with new spans (the name being typed changed): ticks are kept."""
        checked = set(self.checked_rows())
        self.set_occurrences(items)
        self.blockSignals(True)
        for r in range(self.rowCount()):
            self.set_checked(r, r in checked)
        self.blockSignals(False)
        self.changed.emit()

    def checked_rows(self) -> list[int]:
        return [
            r
            for r in range(self.rowCount())
            if self.item(r, 0).checkState() == Qt.CheckState.Checked
        ]

    def chosen(self) -> list[Occurrence]:
        return [self.items[r] for r in self.checked_rows()]

    def set_checked(self, row: int, checked: bool) -> None:
        self.item(row, 0).setCheckState(
            Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        )

    def set_rows_checked(self, rows: list[int], checked: bool) -> None:
        self.blockSignals(True)
        for r in rows:
            self.set_checked(r, checked)
        self.blockSignals(False)
        self.changed.emit()

    def play_row(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self.play(self.items[row].line_id)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Space:
            self.play_row(self.currentRow())
            return
        super().keyPressEvent(event)


def skipped_message(n: int) -> str:
    return (
        f"{n} line(s) were edited since this list was made, so they were left as they "
        "are; every other ticked row was corrected. Check those lines in the review window."
    )


class OccurrencesDialog(QDialog):
    """Occurrences of one glossary entry (or the whole Suggestions queue)."""

    applied = Signal()

    def __init__(
        self,
        review: ReviewSession,
        items: list[Occurrence],
        title: str,
        author: Callable[[], str | None],
        play: Play,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(900, 480)
        self.review = review
        self.author = author
        v = QVBoxLayout(self)
        v.addWidget(
            QLabel(
                "Each row is one place in the transcript. Ticked rows are changed; nothing "
                "else in those lines is touched. Double-click or Space plays the line."
            )
        )
        self.table = OccurrenceTable(review, play)
        self.table.set_occurrences(items)
        v.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.summary = QLabel("")
        row.addWidget(self.summary, 1)
        self.dismiss_button = QPushButton("Dismiss selected row")
        self.dismiss_button.setToolTip("Never suggest this occurrence again in this session")
        self.dismiss_button.clicked.connect(self.dismiss_selected)
        self.apply_button = QPushButton("Apply")
        self.apply_button.clicked.connect(self.apply)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (self.dismiss_button, self.apply_button, close):
            row.addWidget(b)
        v.addLayout(row)
        self.status = QLabel("")
        v.addWidget(self.status)
        self.table.changed.connect(self._update)
        self._update()

    def _update(self) -> None:
        chosen = [o for o in self.table.chosen() if o.found != o.proposed]
        targets = sorted({o.proposed for o in chosen})
        self.summary.setText(
            f"Apply {len(chosen)} correction(s)" + (f" → {', '.join(targets)}" if targets else "")
        )
        self.apply_button.setEnabled(bool(chosen) and not self.review.read_only)

    def apply(self) -> str | None:
        author = self.author()
        if not author:
            return None
        try:
            applied = apply_occurrences(self.review, self.table.chosen(), author)
        except ReviewError as e:
            self.status.setText(f"Not applied: {e}")
            return None
        self.applied.emit()
        if applied.skipped:
            # Keep the dialog open on what is left, so the reviewer sees it.
            left = set(applied.skipped)
            self.table.set_occurrences([o for o in self.table.items if o.line_id in left])
            self.status.setText(skipped_message(len(applied.skipped)))
            return applied.batch_id
        self.accept()
        return applied.batch_id

    def dismiss_selected(self) -> None:
        row = self.table.currentRow()
        author = self.author()
        if row < 0 or not author:
            return
        try:
            self.review.dismiss(self.table.items[row].key, author)
        except ReviewError as e:
            self.status.setText(str(e))
            return
        items = [o for i, o in enumerate(self.table.items) if i != row]
        self.table.set_occurrences(items)
        self.applied.emit()


class NamesDialog(QDialog):
    """Name cluster cards: one decision per name (ADR 0010, design study N1)."""

    applied = Signal()

    def __init__(
        self,
        review: ReviewSession,
        glossary: Glossary,
        author: Callable[[], str | None],
        play: Play,
        parent: QWidget | None = None,
        fix_line: FixLine | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Check names")
        self.resize(1100, 600)
        self.review = review
        self.glossary = glossary
        self.author = author
        self.fix_line = fix_line
        self.clusters: list[Cluster] = []  # every card: likely names, then odd words
        self.likely: list[Cluster] = []
        self.odd: list[Cluster] = []
        v = QVBoxLayout(self)
        intro = QLabel(
            "Words the speech-to-text did not know, or wrote like names, grouped when they "
            "sound alike. For each card: listen (double-click a row), type the right "
            "spelling, untick rows that are something else, and apply. The glossary "
            "learns the name and its misheard forms, so later sessions get it right. "
            "A name heard as two words (“vous guip” for “Vugim”) is fixed as a whole."
        )
        intro.setWordWrap(True)
        v.addWidget(intro)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.card_list = QListWidget()
        self.card_list.currentRowChanged.connect(self._show_card)
        split.addWidget(self.card_list)
        self.pages = QStackedWidget()
        card = QWidget()
        cv = QVBoxLayout(card)
        row = QHBoxLayout()
        row.addWidget(QLabel("Correct spelling"))
        self.canonical = QComboBox()
        self.canonical.setEditable(True)
        self.canonical.currentTextChanged.connect(self._retarget)
        row.addWidget(self.canonical, 1)
        cv.addLayout(row)
        cv.addWidget(QLabel("Spellings (untick one that is not this name):"))
        self.spelling_list = QListWidget()
        self.spelling_list.setMaximumHeight(140)
        self.spelling_list.itemChanged.connect(self._spelling_toggled)
        cv.addWidget(self.spelling_list)
        self.table = OccurrenceTable(review, play)
        cv.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.summary = QLabel("")
        row.addWidget(self.summary, 1)
        self.not_name_button = QPushButton("Not a name")
        self.not_name_button.setToolTip(
            "Ordinary words, correctly heard: remember it in every session, ask no more"
        )
        self.not_name_button.clicked.connect(self.not_a_name)
        self.fix_button = self._fix_button()
        self.fix_button.clicked.connect(lambda: self._fix(self.table))
        self.skip_button = QPushButton("Skip")
        self.skip_button.setToolTip("Decide later")
        self.skip_button.clicked.connect(self.skip)
        self.apply_button = QPushButton("Apply this spelling")
        self.apply_button.setToolTip(
            "The glossary learns the name; ticked rows are corrected. If the spelling "
            "heard is already right, this just confirms the name."
        )
        self.apply_button.clicked.connect(self.apply)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setToolTip(
            "Rebuild the cards from the transcript as it is now (after edits made in the "
            "review window)"
        )
        self.refresh_button.clicked.connect(self._refresh_clicked)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (
            self.fix_button,
            self.not_name_button,
            self.skip_button,
            self.refresh_button,
            self.apply_button,
            close,
        ):
            row.addWidget(b)
        cv.addLayout(row)
        self.pages.addWidget(card)
        self.pages.addWidget(self._odd_page(review, play))
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.pages, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        rv.addWidget(self.status)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        v.addWidget(split, 1)
        self.table.changed.connect(self._update)
        self.refresh()

    def _fix_button(self) -> QPushButton:
        b = QPushButton("Fix line…")
        b.setToolTip(
            "Edit the selected row's line in the review window, for a fix that is not a "
            "name swap (“les Nasashi” → “Valérie elle est naze”). It is an ordinary text "
            "correction: the glossary changes only if you accept its offer."
        )
        b.setEnabled(self.fix_line is not None)
        return b

    def _odd_page(self, review: ReviewSession, play: Play) -> QWidget:
        page = QWidget()
        ov = QVBoxLayout(page)
        intro = QLabel(
            "Words heard once, in lowercase, that no dictionary knows and that sound like "
            "no glossary name. Nearly all are ordinary words misheard, which later "
            "processing reads past. Scan them, untick any that is a name (then use "
            "“Fix line…” on it), and mark the rest: they are remembered as not names in "
            "every session. The transcript is not changed."
        )
        intro.setWordWrap(True)
        ov.addWidget(intro)
        self.odd_table = OccurrenceTable(review, play)
        self.odd_table.setHorizontalHeaderItem(0, QTableWidgetItem("Not a name"))
        self.odd_table.changed.connect(self._update_odd)
        ov.addWidget(self.odd_table, 1)
        row = QHBoxLayout()
        self.odd_summary = QLabel("")
        row.addWidget(self.odd_summary, 1)
        self.odd_fix_button = self._fix_button()
        self.odd_fix_button.clicked.connect(lambda: self._fix(self.odd_table))
        self.odd_button = QPushButton("Mark ticked as not names")
        self.odd_button.clicked.connect(self.odd_not_names)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (self.odd_fix_button, self.odd_button, close):
            row.addWidget(b)
        ov.addLayout(row)
        return page

    def refresh(self) -> None:
        """Rebuild the cards; stay on the same card if it is still there, else on the
        one that took its place."""
        keep_row = self.card_list.currentRow()
        keep = self.current()
        keep_key = keep.key if keep else ("odd" if self.on_odd_words() else None)
        odd_state = self._odd_state()
        typed = self.canonical.currentText()
        self.clusters = name_clusters(self.review, self.glossary)
        self.likely = [c for c in self.clusters if c.likely]
        self.odd = [c for c in self.clusters if not c.likely]
        self.card_list.blockSignals(True)
        self.card_list.clear()
        for c in self.likely:
            name = c.suggested_canonical(self.glossary)
            known = " (in glossary)" if c.entry_id else ""
            self.card_list.addItem(f"{name}{known} — {c.total} × {len(c.spellings)} spellings")
        if self.odd:
            item = QListWidgetItem(f"Odd words, heard once ({len(self.odd)})")
            font = QFont(item.font())
            font.setItalic(True)
            item.setFont(font)
            item.setToolTip("Lowercase words heard once: scan and clear them in one pass")
            self.card_list.addItem(item)
        self.card_list.blockSignals(False)
        self._set_odd(odd_state)
        rows = [c.key for c in self.likely] + (["odd"] if self.odd else [])
        if not rows:
            self.pages.setCurrentIndex(0)
            self.table.set_occurrences([])
            self.spelling_list.clear()
            self.status.setText("No name candidates left in this session.")
            return
        row = rows.index(keep_key) if keep_key in rows else min(max(keep_row, 0), len(rows) - 1)
        self.card_list.setCurrentRow(row)
        self._show_card(row)
        if keep is not None and rows[row] == keep.key and typed.strip():
            self.canonical.setCurrentText(typed)  # same card: keep the spelling typed

    def _refresh_clicked(self) -> None:
        self.refresh()
        self.status.setText("Cards rebuilt from the current transcript.")

    def _odd_state(self) -> tuple[set[str], str | None, int, int]:
        """What the reviewer did on the odd-words list: unticked words, the selected
        row (by card key and position), and the scroll position."""
        table = self.odd_table
        unticked = {
            self.odd[r].key
            for r in range(min(table.rowCount(), len(self.odd)))
            if r not in set(table.checked_rows())
        }
        row = table.currentRow()
        key = self.odd[row].key if 0 <= row < len(self.odd) else None
        return unticked, key, row, table.verticalScrollBar().value()

    def _set_odd(self, state: tuple[set[str], str | None, int, int]) -> None:
        """Rebuild the odd-words list, keeping ticks, selection and scroll: a word
        fixed with "Fix line" leaves the list and the next one is selected."""
        unticked, key, row, scroll = state
        table = self.odd_table
        table.set_occurrences(
            [replace(c.occurrences[0], preselected=c.key not in unticked) for c in self.odd]
        )
        keys = [c.key for c in self.odd]
        if keys and row >= 0:
            table.setCurrentCell(keys.index(key) if key in keys else min(row, len(keys) - 1), 0)
        table.verticalScrollBar().setValue(scroll)

    def current(self) -> Cluster | None:
        """The selected likely-name card (None on the odd-words entry)."""
        row = self.card_list.currentRow()
        return self.likely[row] if 0 <= row < len(self.likely) else None

    def on_odd_words(self) -> bool:
        return bool(self.odd) and self.card_list.currentRow() == len(self.likely)

    def show_odd_words(self) -> None:
        if self.odd:
            self.card_list.setCurrentRow(len(self.likely))

    def _show_card(self, row: int) -> None:
        if self.on_odd_words():
            self.pages.setCurrentIndex(1)
            self.status.setText("")
            return
        self.pages.setCurrentIndex(0)
        c = self.current()
        if c is None:
            return
        self.canonical.clear()
        suggested = c.suggested_canonical(self.glossary)
        self.canonical.addItems(
            list(
                dict.fromkeys(
                    [suggested, *[s for s, _ in c.spellings.most_common() if s[:1].isupper()]]
                )
            )
        )
        self.canonical.setCurrentText(suggested)
        self.spelling_list.blockSignals(True)
        self.spelling_list.clear()
        for spelling, n in c.spellings.most_common():
            item = QListWidgetItem(f"{spelling}  ({n})")
            item.setData(Qt.ItemDataRole.UserRole, spelling)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            any_ticked = any(o.preselected for o in c.occurrences if o.found == spelling)
            item.setCheckState(Qt.CheckState.Checked if any_ticked else Qt.CheckState.Unchecked)
            self.spelling_list.addItem(item)
        self.spelling_list.blockSignals(False)
        self.table.set_occurrences(c.occurrences)
        self._retarget()
        self.status.setText("")

    def _retarget(self, *_args: object) -> None:
        """Show which words each row would replace with the spelling being typed."""
        c = self.current()
        name = self.canonical.currentText().strip()
        if c is None or not name or len(self.table.items) != len(c.occurrences):
            return
        self.table.replace_items([fitted(self.review, o, name) for o in c.occurrences])

    def skip(self) -> None:
        row = self.card_list.currentRow()
        if row + 1 < self.card_list.count():
            self.card_list.setCurrentRow(row + 1)

    def _spelling_toggled(self, item: QListWidgetItem) -> None:
        c = self.current()
        if c is None:
            return
        spelling = item.data(Qt.ItemDataRole.UserRole)
        rows = [r for r, o in enumerate(c.occurrences) if o.found == spelling]
        self.table.set_rows_checked(rows, item.checkState() == Qt.CheckState.Checked)

    def set_spelling(self, spelling: str, checked: bool) -> None:
        for i in range(self.spelling_list.count()):
            item = self.spelling_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == spelling:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _update(self) -> None:
        canonical = self.canonical.currentText().strip()
        n = sum(1 for o in self.table.chosen() if o.found != canonical)
        self.summary.setText(f"Apply: glossary entry “{canonical}”, {n} correction(s)")
        writable = not self.review.read_only
        self.apply_button.setEnabled(writable and bool(canonical))
        self.not_name_button.setEnabled(writable)

    def apply(self) -> tuple[str, str | None] | None:
        c = self.current()
        author = self.author()
        canonical = self.canonical.currentText().strip()
        if c is None or not author or not canonical:
            return None
        chosen = [c.occurrences[r] for r in self.table.checked_rows()]
        ambiguous = {
            fitted(self.review, o, canonical).found
            for o in chosen
            if misheard_form_is_ambiguous(fitted(self.review, o, canonical).found)
        }
        try:
            entry_id, applied = apply_cluster(
                self.review,
                self.glossary,
                c,
                canonical,
                chosen,
                author,
                ambiguous=ambiguous,
            )
        except (ReviewError, GlossaryError) as e:
            self.status.setText(f"Not applied: {e}")
            return None
        self.refresh()  # before emitting: the page reuses these cards
        self.applied.emit()
        done = f"“{canonical}” is in the glossary; corrections saved."
        if applied.skipped:
            done += " " + skipped_message(len(applied.skipped))
        self.status.setText(done)
        return entry_id, applied.batch_id

    def _fix(self, table: OccurrenceTable) -> None:
        if self.fix_line is None or not table.items:
            return
        row = table.currentRow()
        self.fix_line(table.items[row if 0 <= row < len(table.items) else 0].line_id)

    def _update_odd(self) -> None:
        n = len(self.odd_table.checked_rows())
        self.odd_summary.setText(f"{n} of {len(self.odd)} ticked")
        self.odd_button.setEnabled(bool(n) and not self.review.read_only)

    def odd_not_names(self) -> None:
        author = self.author()
        if not author:
            return
        chosen = [self.odd[r] for r in self.odd_table.checked_rows()]
        if not chosen:
            return
        try:
            dismiss_clusters(self.review, self.glossary, chosen, author)
        except (ReviewError, GlossaryError) as e:
            self.status.setText(str(e))
            return
        self.refresh()  # before emitting: the page reuses these cards
        self.applied.emit()
        self.status.setText(f"{len(chosen)} word(s) remembered as not names.")

    def not_a_name(self) -> None:
        c = self.current()
        author = self.author()
        if c is None or not author:
            return
        try:
            dismiss_cluster(self.review, self.glossary, c, author)
        except (ReviewError, GlossaryError) as e:
            self.status.setText(str(e))
            return
        self.refresh()  # before emitting: the page reuses these cards
        self.applied.emit()


__all__ = ["NamesDialog", "OccurrenceTable", "OccurrencesDialog"]
