"""Review tab: hear any line, correct it, keep the original (ADR 0009, 0011).

Thin view over ``review.session.ReviewSession``: every change goes through it, so
the journal's validation applies to the GUI exactly as to the CLI and tests.

The review is a pass on proper nouns, not a line-by-line proofreading (user
review, 2026-11-22): later processing can read past a few wrong words, but not
reconstruct a name it never heard. "Check names" leads; reading lines is optional.

Keyboard (in the line table): Space play/stop this speaker, Shift+Space all
speakers, Enter edit, R reviewed and next, U unclear, Ctrl+Z undo this line's
last correction. In the editor: Ctrl+Enter save, Esc cancel.
"""

from __future__ import annotations

import html
import json
from typing import Any

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from historia.gui.glossary_panel import GlossaryDialog
from historia.gui.occurrences import NamesDialog, OccurrencesDialog
from historia.gui.review_model import FILTERS, MARK_LEGEND, LinesModel
from historia.gui.services import AppServices, ui_ask_text
from historia.playback.player import Player, player_for
from historia.playback.port import PlaybackUnavailable
from historia.review.base import BaseError
from historia.review.effective import export_effective, raw_words
from historia.review.flags import (
    create_audit_sample,
    effective_lines,
    flags,
    load_audit_sample,
    load_verification_sample,
)
from historia.review.fold import EXCLUDE_REASONS, EffectiveLine
from historia.review.glossary import Glossary, GlossaryError
from historia.review.matching import changed_phrases, fold, looks_like_name, tokens
from historia.review.session import ReviewError, ReviewSession, describe_event, open_review
from historia.review.suggestions import (
    Cluster,
    alt_readings,
    comparison_runs,
    known_variant_suggestions,
    misheard_form_is_ambiguous,
    name_clusters,
    occurrences,
    ordinary_phrase,
)
from historia.storage.chronicle import Chronicle
from historia.storage.vault import MANIFEST

QUICK_REASONS = ["", "misheard name", "misheard word", "wrong speaker", "bleed", "timing", "noise"]
NUDGE_NS = 100_000_000
WORD_PAD_NS = 150_000_000
EXCLUDE_LABELS = {
    "bleed": "Bleed (heard on another mic)",
    "non_participant": "Not a participant's voice",
    "noise": "Noise / not speech",
    "duplicate": "Duplicate",
    "other": "Other",
}


class ReviewPage(QWidget):
    #: Emitted after a correction is written (line id), for panels that follow along.
    corrected = Signal(str)

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.chronicle: Chronicle | None = None
        self.review: ReviewSession | None = None
        self.player: Player | None = None
        self._output: Any = None
        self._output_error: str | None = None
        self._line_id: str | None = None
        self._word_index: int | None = None
        self._pending_bounds: tuple[int, int] | None = None
        self.glossary: Glossary | None = None
        self._offer: dict[str, Any] | None = None  # pending "add to glossary" offer
        self.model = LinesModel()

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Session"))
        self.session_combo = QComboBox()
        self.session_combo.setMinimumWidth(240)
        self.session_combo.activated.connect(
            lambda _: self.open_session(self.session_combo.currentData())
        )
        top.addWidget(self.session_combo)
        top.addWidget(QLabel("Reviewer"))
        self.reviewer_edit = QLineEdit()
        self.reviewer_edit.setPlaceholderText("your name")
        self.reviewer_edit.setMaximumWidth(160)
        self.reviewer_edit.editingFinished.connect(self._save_reviewer)
        top.addWidget(self.reviewer_edit)
        self.revision_label = QLabel("")
        top.addWidget(self.revision_label)
        top.addStretch()
        self.names_button = QPushButton("Check names…")
        self.names_button.setToolTip(
            "Start here: words the speech-to-text did not know, grouped by name. "
            "Confirm or fix each name once; every place it was heard is corrected."
        )
        font = self.names_button.font()
        font.setBold(True)
        self.names_button.setFont(font)
        self.names_button.clicked.connect(self.open_names)
        self.suggestions_button = QPushButton("Suggestions…")
        self.suggestions_button.setToolTip("Known misheard names from the glossary")
        self.suggestions_button.clicked.connect(self.open_suggestions)
        self.glossary_button = QPushButton("Glossary…")
        self.glossary_button.clicked.connect(self.open_glossary)
        self.export_button = QPushButton("Export corrected transcript")
        self.export_button.clicked.connect(self.export)
        for b in (
            self.names_button,
            self.suggestions_button,
            self.glossary_button,
            self.export_button,
        ):
            top.addWidget(b)
        root.addLayout(top)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("Show"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(FILTERS)
        self.filter_combo.currentTextChanged.connect(self._filters_changed)
        filters.addWidget(self.filter_combo)
        self.speaker_filter = QComboBox()
        self.speaker_filter.currentIndexChanged.connect(self._filters_changed)
        filters.addWidget(self.speaker_filter)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("search text (accents and case ignored)")
        self.search_edit.textChanged.connect(self._filters_changed)
        filters.addWidget(self.search_edit, 1)
        self.raw_toggle = QCheckBox("Show raw STT text")
        self.raw_toggle.toggled.connect(self._filters_changed)
        filters.addWidget(self.raw_toggle)
        self.audit_button = QPushButton("Create audit sample")
        self.audit_button.setToolTip(
            "Pick 100 random lines, spread over speakers and the session, to review "
            "carefully: an honest measure of transcription quality"
        )
        self.audit_button.clicked.connect(self.make_audit_sample)
        filters.addWidget(self.audit_button)
        filters.addWidget(self._build_legend())
        root.addLayout(filters)

        self.banner = QLabel("")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        root.addWidget(self.banner)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.selectionModel().currentRowChanged.connect(lambda *_: self._selection_changed())
        splitter.addWidget(self.table)
        splitter.addWidget(self._build_detail())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self._shortcuts()
        self._show_line(None)

    # -- layout -------------------------------------------------------------------------

    def _build_legend(self) -> QToolButton:
        """A small "?" button: on click, a tooltip-like popup lists what the marks
        mean. It closes on the next click anywhere or on Esc."""
        rows = "".join(
            f"<tr><td align='center'><b>{html.escape(mark)}</b></td>"
            f"<td>&nbsp;{html.escape(meaning)}</td></tr>"
            for mark, meaning in MARK_LEGEND
        )
        text = (
            "<b>Marks column</b><table cellspacing='2'>" + rows + "</table>"
            "<br><b>Right panel</b><table cellspacing='2'>"
            "<tr><td><b style='color:#c05800'>orange</b></td>"
            "<td>&nbsp;Possible name not checked yet</td></tr>"
            "<tr><td><u>underlined</u></td><td>&nbsp;Selected word (for Split)</td></tr>"
            "</table>"
        )
        self.legend_label = QLabel(text)
        self.legend_label.setTextFormat(Qt.TextFormat.RichText)
        self.legend_label.setContentsMargins(8, 6, 8, 6)
        self.legend_label.setForegroundRole(QPalette.ColorRole.ToolTipText)
        self.legend_label.setBackgroundRole(QPalette.ColorRole.ToolTipBase)
        self.legend_label.setAutoFillBackground(True)
        menu = QMenu(self)
        action = QWidgetAction(menu)
        action.setDefaultWidget(self.legend_label)
        menu.addAction(action)
        button = QToolButton()
        button.setText("?")
        button.setToolTip("What the marks mean")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setMenu(menu)
        button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.legend_button = button
        return button

    def _build_detail(self) -> QWidget:
        panel = QWidget()
        v = QVBoxLayout(panel)
        self.line_header = QLabel("")
        self.line_header.setWordWrap(True)
        v.addWidget(self.line_header)

        self.raw_caption = QLabel("Heard by speech-to-text, before your corrections:")
        v.addWidget(self.raw_caption)
        self.raw_label = QLabel("")
        self.raw_label.setTextFormat(Qt.TextFormat.PlainText)
        self.raw_label.setWordWrap(True)
        self.raw_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.raw_label)
        self.words_caption = QLabel(
            "Click a word to hear it. <b style='color:#c05800'>Highlighted</b>: "
            "possible name not checked yet."
        )
        v.addWidget(self.words_caption)
        self.words_label = QLabel("")
        self.words_label.setWordWrap(True)
        self.words_label.setToolTip("Click a word to hear it and select it (for Split).")
        self.words_label.linkActivated.connect(self._word_clicked)
        v.addWidget(self.words_label)

        self.alt_box = QFrame()
        self.alt_box.setFrameShape(QFrame.Shape.StyledPanel)
        av = QHBoxLayout(self.alt_box)
        self.alt_label = QLabel("")
        self.alt_label.setWordWrap(True)
        av.addWidget(self.alt_label, 1)
        self.alt_use = QPushButton("Use this reading")
        self.alt_use.clicked.connect(self.use_alt_reading)
        self.alt_dismiss = QPushButton("Dismiss")
        self.alt_dismiss.clicked.connect(self.dismiss_alt_reading)
        av.addWidget(self.alt_use)
        av.addWidget(self.alt_dismiss)
        self.alt_box.setVisible(False)
        v.addWidget(self.alt_box)

        v.addWidget(
            QLabel("Text: fix names and words that change the meaning; small slips can stay.")
        )
        self.editor = QPlainTextEdit()
        self.editor.setMaximumHeight(80)
        v.addWidget(self.editor)
        row = QHBoxLayout()
        self.reason_combo = QComboBox()
        self.reason_combo.setEditable(True)
        self.reason_combo.addItems(QUICK_REASONS)
        self.reason_combo.setToolTip("Reason recorded with the correction (optional)")
        row.addWidget(QLabel("Reason"))
        row.addWidget(self.reason_combo, 1)
        self.save_button = QPushButton("Save text (Ctrl+Enter)")
        self.save_button.clicked.connect(self.save_text)
        row.addWidget(self.save_button)
        v.addLayout(row)

        self.glossary_strip = QFrame()
        self.glossary_strip.setFrameShape(QFrame.Shape.StyledPanel)
        gv = QVBoxLayout(self.glossary_strip)
        self.offer_label = QLabel("")
        self.offer_label.setWordWrap(True)
        gv.addWidget(self.offer_label)
        grow = QHBoxLayout()
        self.offer_ambiguous = QCheckBox("misheard form is also an ordinary word")
        grow.addWidget(self.offer_ambiguous)
        gv.addLayout(grow)
        grow = QHBoxLayout()
        self.offer_add = QPushButton("Add to glossary")
        self.offer_add.clicked.connect(lambda: self.accept_offer(find=False))
        self.offer_find = QPushButton("Add and find others")
        self.offer_find.clicked.connect(lambda: self.accept_offer(find=True))
        self.offer_no = QPushButton("Not a name")
        self.offer_no.clicked.connect(self.decline_offer)
        for b in (self.offer_add, self.offer_find, self.offer_no):
            grow.addWidget(b)
        gv.addLayout(grow)
        self.glossary_strip.setVisible(False)
        v.addWidget(self.glossary_strip)

        row = QHBoxLayout()
        row.addWidget(QLabel("Speaker"))
        self.speaker_combo = QComboBox()
        row.addWidget(self.speaker_combo, 1)
        self.speaker_button = QPushButton("Set speaker")
        self.speaker_button.clicked.connect(self.apply_speaker)
        row.addWidget(self.speaker_button)
        v.addLayout(row)

        row = QHBoxLayout()
        self.bounds_label = QLabel("")
        row.addWidget(self.bounds_label, 1)
        for text, which, delta in (
            ("◀ start", "start", -NUDGE_NS),
            ("start ▶", "start", NUDGE_NS),
            ("◀ end", "end", -NUDGE_NS),
            ("end ▶", "end", NUDGE_NS),
        ):
            b = QPushButton(text)
            b.setToolTip(f"Move the {which} by {abs(delta) // 1_000_000} ms (not saved yet)")
            b.clicked.connect(lambda _=False, w=which, d=delta: self.nudge(w, d))
            row.addWidget(b)
        v.addLayout(row)
        row = QHBoxLayout()
        self.snap_button = QPushButton("Snap to words")
        self.snap_button.clicked.connect(self.snap_to_words)
        self.bounds_button = QPushButton("Save time")
        self.bounds_button.clicked.connect(self.save_bounds)
        self.split_button = QPushButton("Split before selected word")
        self.split_button.clicked.connect(self.split_here)
        for b in (self.snap_button, self.bounds_button, self.split_button):
            row.addWidget(b)
        v.addLayout(row)

        row = QHBoxLayout()
        self.play_button = QPushButton("Play (Space)")
        self.play_button.clicked.connect(lambda: self.play(mixed=False))
        self.play_all_button = QPushButton("All speakers (Shift+Space)")
        self.play_all_button.clicked.connect(lambda: self.play(mixed=True))
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop)
        self.position_label = QLabel("")
        for w in (self.play_button, self.play_all_button, self.stop_button, self.position_label):
            row.addWidget(w)
        v.addLayout(row)

        row = QHBoxLayout()
        self.reviewed_button = QPushButton("Reviewed (R)")
        self.reviewed_button.setToolTip(
            "Optional: mark a line you checked word by word (the audit sample uses it)"
        )
        self.reviewed_button.clicked.connect(lambda: self.toggle_reviewed(advance=False))
        self.unclear_button = QPushButton("Unclear (U)")
        self.unclear_button.clicked.connect(self.toggle_unclear)
        self.exclude_button = QPushButton("Exclude ▾")
        menu = QMenu(self.exclude_button)
        for reason in EXCLUDE_REASONS:
            menu.addAction(EXCLUDE_LABELS[reason], lambda r=reason: self.exclude(r))
        menu.addSeparator()
        menu.addAction("Restore (not excluded)", lambda: self.exclude(None))
        self.exclude_button.setMenu(menu)
        for b in (self.reviewed_button, self.unclear_button, self.exclude_button):
            row.addWidget(b)
        v.addLayout(row)

        v.addWidget(QLabel("History of this line (newest last):"))
        self.history_list = QListWidget()
        v.addWidget(self.history_list, 1)
        self.revert_button = QPushButton("Revert selected change")
        self.revert_button.clicked.connect(self.revert_selected)
        v.addWidget(self.revert_button)
        return panel

    def _shortcuts(self) -> None:
        """Keys are handled by an event filter on the table and the editor, so they
        work whatever window manager focus says, and typing in other fields is
        never captured."""
        no, shift, ctrl = (
            Qt.KeyboardModifier.NoModifier,
            Qt.KeyboardModifier.ShiftModifier,
            Qt.KeyboardModifier.ControlModifier,
        )
        self._table_keys = {
            (Qt.Key.Key_Space, no): self.toggle_play,
            (Qt.Key.Key_Space, shift): lambda: self.play(mixed=True),
            (Qt.Key.Key_Return, no): self.editor.setFocus,
            (Qt.Key.Key_Enter, no): self.editor.setFocus,
            (Qt.Key.Key_R, no): lambda: self.toggle_reviewed(advance=True),
            (Qt.Key.Key_U, no): self.toggle_unclear,
            (Qt.Key.Key_Z, ctrl): self.revert_last,
        }
        self._editor_keys = {
            (Qt.Key.Key_Return, ctrl): self.save_text,
            (Qt.Key.Key_Enter, ctrl): self.save_text,
            (Qt.Key.Key_Escape, no): self.cancel_edit,
        }
        self.table.installEventFilter(self)
        self.editor.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            keys = (
                self._table_keys
                if watched is self.table
                else self._editor_keys
                if watched is self.editor
                else {}
            )
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            action = keys.get((Qt.Key(event.key()), mods))
            if action is not None:
                action()
                return True
        return super().eventFilter(watched, event)

    def toggle_play(self) -> None:
        if self.player is not None and self.player.current is not None:
            self.stop()
        else:
            self.play()

    # -- sessions ------------------------------------------------------------------------

    def set_chronicle(self, chronicle: Chronicle) -> None:
        self.close_review()
        self.chronicle = chronicle
        self.reviewer_edit.setText(self.services.settings.load().reviewer_name)
        self.refresh_sessions()

    def refresh_sessions(self) -> None:
        if self.chronicle is None:
            return
        current = self.review.vault.id if self.review else None
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for s in reversed(self.chronicle.list_sessions()):
            try:
                m = json.loads((s.path / MANIFEST).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if m.get("current_stt_run") or (s.path / "corrections" / "base.json").exists():
                label = f"{s.title or s.id}  ({s.created_utc[:10]})"
                self.session_combo.addItem(label, s.id)
        if current is not None:
            self.session_combo.setCurrentIndex(max(0, self.session_combo.findData(current)))
        self.session_combo.blockSignals(False)
        if self.review is None and self.session_combo.count():
            self.open_session(self.session_combo.currentData())
        if not self.session_combo.count():
            self._set_status("No transcribed sessions yet. Transcribe one in the Sessions tab.")

    def open_session(self, session_id: str | None) -> None:
        if self.chronicle is None or not session_id:
            return
        if self.review is not None and self.review.vault.id == session_id:
            return
        self.close_review()
        try:
            vault = self.chronicle.open_session_vault(session_id)
            self.review = open_review(vault, self.services.clock)
        except (BaseError, ReviewError, OSError) as e:
            self.review = None
            self._set_status(f"Cannot open this session for review: {e}", error=True)
            self.model.set_review(None)
            return
        index = self.session_combo.findData(session_id)
        if index >= 0:
            self.session_combo.setCurrentIndex(index)
        self.player = player_for(self.review, None)
        self._fill_speakers()
        self._refresh_flags()
        self.model.set_review(self.review)
        self._update_banner()
        self._update_revision()
        self._update_suggestion_count()
        cards = self._refresh_names()
        if self.model.rows:
            self.select_line(self.model.rows[0].id)
        self._set_status(
            f"{len(self.model.rows)} lines. Start with “Check names”: {cards} possible "
            "name(s) to confirm. Reading every line is not needed. Space plays a line."
        )

    def close_review(self) -> None:
        self.stop()
        if self.review is not None:
            self.review.close()
        self.review = None
        self.player = None
        self._line_id = None
        self.model.set_review(None)
        self._show_line(None)

    def _fill_speakers(self) -> None:
        assert self.review is not None
        people = self.review.participants()
        self.speaker_combo.clear()
        self.speaker_filter.blockSignals(True)
        self.speaker_filter.clear()
        self.speaker_filter.addItem("All speakers", None)
        for p in people:
            name = p.get("display_name") or p["id"]
            self.speaker_combo.addItem(name, p["id"])
            self.speaker_filter.addItem(name, p["id"])
        self.speaker_filter.blockSignals(False)

    def _update_banner(self) -> None:
        r = self.review
        notes = []
        if r is not None and r.read_only:
            notes.append("Read-only: this session is open for review in another Historia window.")
        if r is not None and r.conflicts:
            notes.append(
                f"{len(r.conflicts)} recorded correction(s) could not be applied and were "
                "skipped (see 'historia review status')."
            )
        if r is not None and (r.journal_report.torn_tail or r.journal_report.bad_lines):
            notes.append(
                "The correction journal had an unreadable line (a crash?); it was skipped."
            )
        self.banner.setText("\n".join(notes))
        self.banner.setStyleSheet("color: #a35200;")
        self.banner.setVisible(bool(notes))

    def _refresh_flags(self) -> None:
        if self.review is None:
            self.model.line_flags, self.model.audit, self.model.verify = {}, set(), set()
            return
        self.model.line_flags = flags(self.review)
        sample = load_audit_sample(self.review)
        self.model.audit = {x.id for x in effective_lines(self.review, sample or [])}
        verification = load_verification_sample(self.review)
        ids = verification["line_ids"] if verification else []
        self.model.verify = {x.id for x in effective_lines(self.review, ids)}
        self.audit_button.setEnabled(sample is None and not self.review.read_only)
        runs = comparison_runs(self.review)
        self.model.alts = alt_readings(self.review, runs[-1]["id"]) if runs else {}

    def use_alt_reading(self) -> None:
        line = self.selected_line()
        alt = self.model.alts.get(line.id) if line else None
        if alt is None:
            return
        origin = {"type": "suggestion", "generator": "alt-reading@1", "stt_run_id": alt.stt_run_id}
        self._write(
            lambda r, ln, a: r.correct_text(
                ln.id, alt.text, a, reason=self._reason() or "comparison run", origin=origin
            )
        )

    def dismiss_alt_reading(self) -> None:
        line = self.selected_line()
        alt = self.model.alts.get(line.id) if line else None
        if alt is None:
            return
        self._write(lambda r, ln, a: r.dismiss(alt.key, a))

    def make_audit_sample(self) -> None:
        if self.review is None:
            return
        author = self._author()
        if author is None:
            return
        try:
            ids = create_audit_sample(self.review, author)
        except ReviewError as e:
            self._set_status(f"Not created: {e}", error=True)
            return
        self._refresh_flags()
        self.filter_combo.setCurrentText("Audit sample")
        self._set_status(
            f"Audit sample: {len(ids)} lines. Review each one carefully (R when right)."
        )

    def _update_revision(self) -> None:
        r = self.review
        if r is None:
            self.revision_label.setText("")
            return
        corrected = sum(1 for x in r.lines() if x.corrected)
        text = f"Revision {r.revision} · {corrected} line(s) corrected"
        verification = load_verification_sample(r)
        if verification:
            lines = effective_lines(r, verification["line_ids"])
            done = sum(1 for x in lines if x.reviewed or x.unclear is not None)
            text += f" · verification sample {done}/{len(lines)} checked"
        self.revision_label.setText(text)

    # -- selection -----------------------------------------------------------------------

    def selected_line(self) -> EffectiveLine | None:
        if self.review is None or self._line_id is None:
            return None
        return self.review.state.lines.get(self._line_id)

    def select_line(self, line_id: str) -> None:
        row = self.model.row_of(line_id)
        if row is None:
            return
        index = self.model.index(row, 0)
        self.table.selectionModel().setCurrentIndex(
            index,
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        self.table.scrollTo(index)

    def _selection_changed(self) -> None:
        index = self.table.currentIndex()
        line_id = self.model.rows[index.row()].id if index.isValid() and self.model.rows else None
        if line_id != self._line_id and self._editor_dirty():
            self._set_status("Unsaved text edit discarded.")
        self._line_id = line_id
        self._show_line(self.selected_line())

    def _editor_dirty(self) -> bool:
        line = self.selected_line()
        return line is not None and " ".join(self.editor.toPlainText().split()) != line.text

    def _show_line(self, line: EffectiveLine | None) -> None:
        enabled = line is not None
        writable = enabled and self.review is not None and not self.review.read_only
        for w in (self.play_button, self.play_all_button, self.stop_button):
            w.setEnabled(enabled)
        for w in (
            self.editor,
            self.save_button,
            self.speaker_combo,
            self.speaker_button,
            self.snap_button,
            self.bounds_button,
            self.split_button,
            self.reviewed_button,
            self.unclear_button,
            self.exclude_button,
            self.revert_button,
        ):
            w.setEnabled(writable)
        if self._offer is None or line is None or self._offer["line_id"] != line.id:
            self._offer = None
            self.glossary_strip.setVisible(False)
        self._word_index = None
        if line is None:
            for label in (self.line_header, self.raw_label, self.words_label, self.bounds_label):
                label.setText("")
            self.raw_caption.setVisible(False)
            self.raw_label.setVisible(False)
            self.editor.setPlainText("")
            self.history_list.clear()
            self._pending_bounds = None
            return
        state = []
        if line.reviewed:
            state.append("reviewed")
        if line.unclear is not None:
            state.append("unclear" + (f": {line.unclear}" if line.unclear else ""))
        if line.excluded:
            state.append(f"excluded ({EXCLUDE_LABELS.get(line.excluded, line.excluded)})")
        state += [f.detail for f in self.model.line_flags.get(line.id, [])]
        if line.id in self.model.audit:
            state.append("in the audit sample")
        if line.id in self.model.verify:
            state.append("in the verification sample")
        heard_on = self._track_owner(line.track_id)
        if heard_on != line.participant_id:
            state.append(f"heard on {self.model.name(heard_on)}'s microphone")
        self.line_header.setText(
            f"<b>{html.escape(self.model.name(line.participant_id))}</b> · "
            f"{self.model.time_label(line.start_offset_ns)} – "
            f"{self.model.time_label(line.end_offset_ns)}"
            + (f" · {html.escape(', '.join(state))}" if state else "")
        )
        # The original is shown apart only once the line was corrected; before that
        # the clickable words below are the original.
        changed = line.text != line.raw_text
        self.raw_caption.setVisible(changed)
        self.raw_label.setVisible(changed)
        self.raw_label.setText(line.raw_text)
        alt = self.model.alts.get(line.id)
        self.alt_box.setVisible(alt is not None)
        self.alt_use.setEnabled(writable)
        self.alt_dismiss.setEnabled(writable)
        if alt is not None:
            self.alt_label.setText(
                "Glossary comparison run heard (a hypothesis, listen first): "
                f"<i>{html.escape(alt.text)}</i>"
            )
        self._render_words(line)
        self.editor.setPlainText(line.text)
        index = self.speaker_combo.findData(line.participant_id)
        self.speaker_combo.setCurrentIndex(max(0, index))
        self._pending_bounds = (line.start_offset_ns, line.end_offset_ns)
        self._show_bounds()
        self.reviewed_button.setText("Not reviewed (R)" if line.reviewed else "Reviewed (R)")
        self.unclear_button.setText(
            "Clear unclear (U)" if line.unclear is not None else "Unclear (U)"
        )
        self._fill_history(line)

    def _track_owner(self, track_id: str) -> str:
        assert self.review is not None
        for t in self.review.manifest.get("tracks", []):
            if t["id"] == track_id:
                return t["participant_id"]
        return ""

    def _render_words(self, line: EffectiveLine) -> None:
        parts = []
        spellings = self.model.name_spellings
        plain = self.words_label.palette().color(QPalette.ColorRole.WindowText).name()
        for i, w in enumerate(raw_words(line)):
            word = w["text"].strip()
            name = any(t.folded in spellings for t in tokens(word))
            color = "#c05800" if name else plain
            weight = "bold" if name or i == self._word_index else "normal"
            underline = "underline" if i == self._word_index else "none"
            title = "possible name: use Check names" if name else ""
            # A word piece ("'on" after "qu") is shown attached to the word before.
            gap = "" if not parts or (w["text"][:1] and not w["text"][:1].isspace()) else " "
            parts.append(
                f'{gap}<a href="{i}" title="{title}" style="color:{color}; '
                f'font-weight:{weight}; text-decoration:{underline}">{html.escape(word)}</a>'
            )
        self.words_label.setText("".join(parts) if parts else "<i>(no word timings)</i>")

    def _show_bounds(self) -> None:
        line = self.selected_line()
        if line is None or self._pending_bounds is None:
            return
        start, end = self._pending_bounds
        changed = (start, end) != (line.start_offset_ns, line.end_offset_ns)
        self.bounds_label.setText(
            f"Time {self.model.time_label(start)} – {self.model.time_label(end)}"
            + ("  (not saved)" if changed else "")
        )

    def _fill_history(self, line: EffectiveLine) -> None:
        assert self.review is not None
        names = [(p["id"], p.get("display_name", p["id"])) for p in self.review.participants()]
        self.history_list.clear()
        for h in self.review.history(line.id):
            e = h.event
            text = f"#{e['seq']} {e['utc'][:16].replace('T', ' ')} {e['author']}: "
            text += describe_event(e, names)
            if e.get("reason"):
                text += f" — {e['reason']}"
            if e.get("batch_id"):
                text += " [batch]"
            if h.reverted_by:
                text += " (reverted)"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, e["id"])
            self.history_list.addItem(item)

    def _filters_changed(self) -> None:
        self.model.filter = self.filter_combo.currentText()
        self.model.speaker = self.speaker_filter.currentData()
        self.model.search = self.search_edit.text()
        self.model.show_raw = self.raw_toggle.isChecked()
        keep = self._line_id
        self.model.refresh()
        if keep and self.model.row_of(keep) is not None:
            self.select_line(keep)
        elif self.model.rows:
            self.select_line(self.model.rows[0].id)
        else:
            self._line_id = None
            self._show_line(None)

    # -- writing -------------------------------------------------------------------------

    def _author(self) -> str | None:
        name = self.reviewer_edit.text().strip()
        if not name:
            name = (
                ui_ask_text(
                    self.services,
                    self,
                    "Reviewer name",
                    "Your name (recorded with each correction):",
                )
                or ""
            ).strip()
            if name:
                self.reviewer_edit.setText(name)
                self._save_reviewer()
        if not name:
            self._set_status("Corrections need a reviewer name.", error=True)
            return None
        return name

    def _save_reviewer(self) -> None:
        prefs = self.services.settings.load()
        prefs.reviewer_name = self.reviewer_edit.text().strip()
        self.services.settings.save(prefs)

    def _reason(self) -> str | None:
        return self.reason_combo.currentText().strip() or None

    def _write(self, action: Any, *, select: str | None = None) -> Any:
        """Run one review write; on refusal show why. Refresh views afterwards."""
        line = self.selected_line()
        if self.review is None or line is None:
            return None
        author = self._author()
        if author is None:
            return None
        try:
            result = action(self.review, line, author)
        except ReviewError as e:
            self._set_status(f"Not saved: {e}", error=True)
            return None
        target = select or line.id
        self._refresh_flags()
        self.model.refresh()
        if self.model.row_of(target) is None and self.model.rows:
            # The line left the current filter (e.g. reviewed under "Not reviewed").
            row = min(self.table.currentIndex().row(), len(self.model.rows) - 1)
            target = self.model.rows[max(0, row)].id
        self._line_id = None
        self.select_line(target)
        if self._line_id != target:
            self._line_id = target
            self._show_line(self.selected_line())
        self._update_revision()
        self._set_status(f"Saved (revision {self.review.revision})." if result else "No change.")
        if result:
            self.corrected.emit(line.id)
        return result

    def save_text(self) -> None:
        text = self.editor.toPlainText()
        line = self.selected_line()
        before = line.text if line else ""
        event = self._write(lambda r, ln, a: r.correct_text(ln.id, text, a, reason=self._reason()))
        if event and line is not None:
            self._make_offer(line.id, before, event)
            self._names_changed()

    # -- glossary ------------------------------------------------------------------------

    def set_glossary(self, glossary: Glossary | None) -> None:
        self.glossary = glossary
        self._update_suggestion_count()
        if self.review is not None:
            self._refresh_names()

    def _make_offer(self, line_id: str, before: str, event: dict[str, Any]) -> None:
        """After a text correction, offer to teach the glossary the name (ADR 0010)."""
        if self.glossary is None or self.review is None:
            return
        g = self.glossary
        for old, new in changed_phrases(before, event["after"]["text"]):
            if not tokens(new) or not tokens(old):
                continue  # a word removed (or added) alone teaches no name
            entry = g.find_canonical(new)
            # The corrected text decides: a name is capitalized ("Bielna") or a word
            # no dictionary knows ("tatzlwyrm"). An unknown misheard form alone says
            # nothing: "à la garnière" -> "le gardien" is an ordinary fix.
            name_like = looks_like_name(new) or not ordinary_phrase(new)
            if entry is None and not name_like:
                continue
            if entry is not None and fold(old) in entry.variants:
                continue  # already known: nothing to learn
            # A lowercase misheard form made of ordinary words ("marathon") is probably
            # also meant literally elsewhere; "vous guip" is not.
            lower_elsewhere = misheard_form_is_ambiguous(old)
            self._offer = {
                "line_id": line_id,
                "old": old,
                "new": new,
                "event": event,
                "entry_id": entry.id if entry else None,
            }
            if entry is not None:
                self.offer_label.setText(
                    f"Add “{html.escape(old)}” to the glossary as a misheard form of "
                    f"<b>{html.escape(entry.canonical)}</b>?"
                )
            else:
                self.offer_label.setText(
                    f"“<b>{html.escape(new)}</b>” looks like a name. Add it to the glossary, "
                    f"with “{html.escape(old)}” as a misheard form?"
                )
            self.offer_ambiguous.setChecked(lower_elsewhere)
            self.glossary_strip.setVisible(True)
            return

    def accept_offer(self, *, find: bool) -> None:
        offer, g = self._offer, self.glossary
        if offer is None or g is None or self.review is None:
            return
        author = self._author()
        if author is None:
            return
        origin = {
            "type": "correction",
            "session_id": self.review.vault.id,
            "correction_id": offer["event"]["id"],
            "stt_run_id": self.review.stt_run_id,
        }
        ambiguous = self.offer_ambiguous.isChecked()
        try:
            if offer["entry_id"]:
                entry_id = offer["entry_id"]
                g.add_variant(entry_id, offer["old"], author, ambiguous=ambiguous, origin=origin)
            else:
                entry_id = g.add_entry(
                    offer["new"],
                    author,
                    variants=[offer["old"]],
                    ambiguous={offer["old"]} if ambiguous else set(),
                    origin=origin,
                )
        except GlossaryError as e:
            self._set_status(f"Glossary not changed: {e}", error=True)
            return
        self._offer = None
        self.glossary_strip.setVisible(False)
        self._set_status(f"Glossary: {offer['new']} ← {offer['old']}.")
        self._update_suggestion_count()
        self._names_changed()
        if find:
            self.find_entry(entry_id, spellings=[offer["old"]])

    def decline_offer(self) -> None:
        self._offer = None
        self.glossary_strip.setVisible(False)

    def _update_suggestion_count(self) -> None:
        n = 0
        if self.glossary is not None and self.review is not None:
            n = len(known_variant_suggestions(self.review, self.glossary))
        self.suggestions_button.setText(f"Suggestions ({n})…" if n else "Suggestions…")
        enabled = self.review is not None and self.glossary is not None
        for b in (self.names_button, self.suggestions_button, self.glossary_button):
            b.setEnabled(enabled if b is not self.glossary_button else self.glossary is not None)

    def _refresh_names(self, clusters: list[Cluster] | None = None) -> int:
        """Recompute the name cards (under a second on a 4-hour session; much less
        once its words are cached) unless ``clusters`` were just computed: the count
        on "Check names" and which words to highlight. Only likely names count and
        are highlighted; odd words (heard once, lowercase) wait in the dialog.
        Returns the number of likely-name cards."""
        if self.review is None or self.glossary is None:
            self.model.name_spellings = set()
            self.names_button.setText("Check names…")
            return 0
        if clusters is None:
            clusters = name_clusters(self.review, self.glossary)
        likely = [c for c in clusters if c.likely]
        odd = len(clusters) - len(likely)
        self.model.name_spellings = {fold(s) for c in likely for s in c.spellings}
        self.model.refresh()
        self.names_button.setText(f"Check names ({len(likely)})…" if likely else "Check names…")
        self.names_button.setToolTip(
            "Start here: words the speech-to-text did not know, grouped by name. "
            "Confirm or fix each name once; every place it was heard is corrected."
            + (f" Also {odd} odd word(s) heard once, to clear in one pass." if odd else "")
        )
        line = self.selected_line()
        if line is not None:
            self._render_words(line)
        return len(likely)

    def _names_changed(self) -> None:
        """A text edit or a glossary change can add or settle a name: rebuild the
        cards once, for the open "Check names" window and this page alike."""
        dialog = getattr(self, "_dialog", None)
        if isinstance(dialog, NamesDialog) and dialog.isVisible():
            dialog.refresh()
            self._refresh_names(dialog.clusters)
        else:
            self._refresh_names()

    def _glossary_changed(self) -> None:
        self._update_suggestion_count()
        self._refresh_names()

    def fix_line(self, line_id: str) -> None:
        """Open a line in the editor (from "Check names"), showing every line if a
        filter or search hides it."""
        if self.review is None:
            return
        if self.model.row_of(line_id) is None:
            self.filter_combo.setCurrentText("All")
            self.speaker_filter.setCurrentIndex(0)
            self.search_edit.clear()
        self.select_line(line_id)
        if self._line_id != line_id:
            return
        top = self.window()
        top.raise_()
        top.activateWindow()
        self.editor.setFocus()
        self._set_status("Edit the text and save (Ctrl+Enter); the name cards update.")

    def _after_bulk(self, clusters: list[Cluster] | None = None) -> None:
        keep = self._line_id
        self._refresh_flags()
        self._refresh_names(clusters)  # also refreshes the line model
        self._line_id = None
        if keep and self.model.row_of(keep) is not None:
            self.select_line(keep)
        elif self.model.rows:
            self.select_line(self.model.rows[0].id)
        self._update_revision()
        self._update_suggestion_count()

    def play_line_id(self, line_id: str) -> None:
        if self.review is None or not self._ensure_output():
            return
        line = self.review.state.lines.get(line_id)
        if line is not None:
            self._play_span(line.start_offset_ns, line.end_offset_ns, line.track_id)

    def find_entry(self, entry_id: str, spellings: list[str] | None = None) -> QDialog | None:
        if self.review is None or self.glossary is None:
            return None
        entry = self.glossary.entries.get(entry_id)
        if entry is None:
            return None
        items = occurrences(self.review, self.glossary, entry, spellings=spellings)
        dialog = OccurrencesDialog(
            self.review,
            items,
            f"Occurrences: {entry.canonical}",
            self._author,
            self.play_line_id,
            self,
        )
        dialog.applied.connect(self._after_bulk)
        dialog.show()
        self._dialog = dialog
        return dialog

    def open_suggestions(self) -> QDialog | None:
        if self.review is None or self.glossary is None:
            return None
        items = known_variant_suggestions(self.review, self.glossary)
        dialog = OccurrencesDialog(
            self.review,
            items,
            "Suggestions from the glossary",
            self._author,
            self.play_line_id,
            self,
        )
        dialog.applied.connect(self._after_bulk)
        dialog.show()
        self._dialog = dialog
        return dialog

    def open_names(self) -> QDialog | None:
        if self.review is None or self.glossary is None:
            return None
        dialog = NamesDialog(
            self.review,
            self.glossary,
            self._author,
            self.play_line_id,
            self,
            fix_line=self.fix_line,
        )
        # The dialog has just rebuilt the cards; reuse them instead of a second pass.
        dialog.applied.connect(lambda: self._after_bulk(dialog.clusters))
        dialog.show()
        self._dialog = dialog
        return dialog

    def open_glossary(self) -> QDialog | None:
        if self.glossary is None:
            return None
        dialog = GlossaryDialog(self.services, self.glossary, self._author, self)
        dialog.find_requested.connect(lambda eid: self.find_entry(eid))
        dialog.changed.connect(self._glossary_changed)
        dialog.show()
        self._dialog = dialog
        return dialog

    def cancel_edit(self) -> None:
        line = self.selected_line()
        if line is not None:
            self.editor.setPlainText(line.text)
        self.table.setFocus()

    def apply_speaker(self) -> None:
        pid = self.speaker_combo.currentData()
        self._write(lambda r, line, a: r.set_speaker(line.id, pid, a, reason=self._reason()))

    def nudge(self, which: str, delta_ns: int) -> None:
        if self._pending_bounds is None:
            return
        start, end = self._pending_bounds
        if which == "start":
            start += delta_ns
        else:
            end += delta_ns
        self._pending_bounds = (start, end)
        self._show_bounds()

    def snap_to_words(self) -> None:
        line = self.selected_line()
        words = raw_words(line) if line else []
        if line is None or not words:
            self._set_status("This line has no word timings to snap to.")
            return
        self._pending_bounds = (words[0]["start_offset_ns"], words[-1]["end_offset_ns"])
        self._show_bounds()

    def save_bounds(self) -> None:
        if self._pending_bounds is None:
            return
        start, end = self._pending_bounds
        self._write(lambda r, line, a: r.set_bounds(line.id, start, end, a, reason=self._reason()))

    def split_here(self) -> None:
        line = self.selected_line()
        if line is None:
            return
        words = raw_words(line)
        k = self._word_index
        if k is None or not 0 < k < len(words):
            self._set_status("Click the word that should start the second part, then Split.")
            return
        joined = "".join(w["text"] for w in words).strip()
        if " ".join(joined.split()) != line.text:
            self._set_status(
                "Split before editing the text (or revert the text edit), so each part "
                "keeps its own words.",
                error=True,
            )
            return
        left = "".join(w["text"] for w in words[:k])
        right = "".join(w["text"] for w in words[k:])
        at = words[k]["start_offset_ns"]
        result = self._write(
            lambda r, ln, a: r.split(ln.id, at, left, right, a, reason=self._reason())
        )
        if result:
            first = result["after"]["children"][0]["id"]
            self.select_line(first)

    def toggle_reviewed(self, *, advance: bool) -> None:
        line = self.selected_line()
        if line is None:
            return
        row = self.table.currentIndex().row()
        result = self._write(lambda r, ln, a: r.mark_reviewed(ln.id, not ln.reviewed, a))
        if result and advance:
            current = self.model.row_of(line.id)
            nxt = (current + 1) if current is not None else row
            if nxt < len(self.model.rows):
                self.select_line(self.model.rows[nxt].id)

    def toggle_unclear(self) -> None:
        line = self.selected_line()
        if line is None:
            return
        if line.unclear is not None:
            self._write(lambda r, ln, a: r.mark_unclear(ln.id, None, a))
            return
        note = ui_ask_text(self.services, self, "Unclear", "What is unclear? (optional)")
        if note is None:
            return
        self._write(lambda r, ln, a: r.mark_unclear(ln.id, note.strip(), a, reason=self._reason()))

    def exclude(self, category: str | None) -> None:
        self._write(lambda r, ln, a: r.exclude(ln.id, category, a, reason=self._reason()))

    def revert_selected(self) -> None:
        item = self.history_list.currentItem()
        if item is None:
            self._set_status("Select a change in the history first.")
            return
        event_id = item.data(Qt.ItemDataRole.UserRole)
        self._revert(event_id)

    def revert_last(self) -> None:
        line = self.selected_line()
        if line is None or self.review is None:
            return
        live = [h for h in self.review.history(line.id) if h.reverted_by is None]
        live = [h for h in live if h.event["kind"] != "unsplit"]
        if not live:
            self._set_status("Nothing to undo on this line.")
            return
        self._revert(live[-1].event["id"])

    def _revert(self, event_id: str) -> None:
        assert self.review is not None
        event = next((e for e in self.review.state.applied if e["id"] == event_id), None)
        select = None
        if event is not None and event["kind"] == "split":
            select = event["target"]["line_id"]
        self._write(lambda r, ln, a: r.revert(event_id, a, reason=self._reason()), select=select)

    # -- playback ------------------------------------------------------------------------

    def _ensure_output(self) -> bool:
        if self.player is None:
            return False
        if self._output is None and self._output_error is None:
            try:
                self._output = self.services.audio_output()
            except PlaybackUnavailable as e:
                self._output_error = str(e)
        self.player.output = self._output
        if self._output is None:
            self._set_status(f"Playback unavailable: {self._output_error}", error=True)
            return False
        return True

    def play(self, *, mixed: bool = False) -> None:
        line = self.selected_line()
        if line is None or not self._ensure_output():
            return
        start, end = self._pending_bounds or (line.start_offset_ns, line.end_offset_ns)
        self._play_span(start, end, None if mixed else line.track_id)

    def _play_span(
        self, start: int, end: int, track_id: str | None, pad: int | None = None
    ) -> None:
        assert self.player is not None
        try:
            kw = {} if pad is None else {"pad_ns": pad}
            self.player.play(start, end, track_id=track_id, **kw)
        except PlaybackUnavailable as e:
            self._set_status(f"Playback unavailable: {e}", error=True)
            return
        self.timer.start()

    def stop(self) -> None:
        if self.player is not None:
            self.player.stop()
        self.timer.stop()
        self.position_label.setText("")

    def _word_clicked(self, href: str) -> None:
        line = self.selected_line()
        if line is None:
            return
        words = raw_words(line)
        i = int(href)
        if not 0 <= i < len(words):
            return
        self._word_index = i
        self._render_words(line)
        if self._ensure_output():
            w = words[i]
            self._play_span(w["start_offset_ns"], w["end_offset_ns"], line.track_id, WORD_PAD_NS)

    def _tick(self) -> None:
        pos = self.player.position_ns() if self.player else None
        if pos is None:
            self.timer.stop()
            self.position_label.setText("")
            return
        self.position_label.setText(f"▶ {self.model.time_label(pos)}")

    # -- export & misc -----------------------------------------------------------------------

    def export(self) -> None:
        if self.review is None:
            return
        try:
            out = export_effective(
                self.review, self.services.clock, self.chronicle.name if self.chronicle else ""
            )
        except (OSError, ValueError) as e:
            self._set_status(f"Export failed: {e}", error=True)
            return
        self._set_status(
            f"Exported revision {self.review.revision} to {out / 'effective.md'} "
            "(the original transcript.md is unchanged)."
        )

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #b00020;" if error else "")
