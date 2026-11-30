"""Discourse tab: look at the labels that deserve it, correct them, move on (ADR 0014).

Thin view over ``skills.classify.labels.LabelReview``, for the session the Review tab
has open (same lock). Nothing here needs approval before later phases can run: labels
nobody looked at are simply marked as the model's.

Keyboard (in the list): Space play/stop this speaker, Shift+Space all speakers, A accept
the exchange and go to the next, Ctrl+Z undo the last change.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QProcess, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.gui.classify_dialog import ClassifyDialog
from historia.gui.review_model import clock, fold_text
from historia.gui.review_page import ReviewPage
from historia.gui.services import AppServices, ui_confirm, ui_notify
from historia.playback.port import PlaybackUnavailable
from historia.redaction import redact
from historia.review.fold import EffectiveLine
from historia.review.session import ReviewError, ReviewSession
from historia.skills.classify.attention import RISKY
from historia.skills.classify.labels import ExchangeView, LabelReview, LineLabel, export_labels
from historia.skills.classify.run import RESUMABLE
from historia.skills.classify.schema import DIMENSIONS, TOPICS, LabelSet
from historia.storage.chronicle import Chronicle

FILTERS = (
    "Needs a look",
    "All",
    "Events",
    "Jokes and sarcasm",
    "Corrected",
    "Not labelled",
    "Check sample",
)
EDITED = ("fiction", "mode", "act", "sincerity", "confidence")
MIXED = "(several)"
LINE_ROLE = Qt.ItemDataRole.UserRole
EXCHANGE_ROLE = Qt.ItemDataRole.UserRole + 1
ABOUT_ROLE = Qt.ItemDataRole.UserRole + 2
PROGRESS_RE = re.compile(r"progress: ([\d.]+)% \| (.*)")
EVENT_COLOR, JOKE_COLOR, RISK_COLOR = "#188038", "#8e24aa", "#c05800"


def describe(s: LabelSet) -> str:
    """One label set in a few words."""
    parts = [s.mode.replace("_", " "), s.act.replace("_", " ")]
    if s.fiction != "none":
        parts.append(s.fiction)
    if s.sincerity != "sincere":
        parts.append(s.sincerity)
    if s.topic != ("fiction",):
        parts.append("+".join(t.replace("_", " ") for t in s.topic))
    if s.garbled:
        parts.append("misheard")
    if s.confidence == "low":
        parts.append("unsure")
    return " · ".join(parts)


def marks(x: LineLabel) -> str:
    out = []
    if x.rank is not None:
        out.append("⚑")
    if x.origin == "accepted":
        out.append("✓")
    if x.origin == "corrected":
        out.append("✎")
    if x.stale:
        out.append("≠")
    return " ".join(out)


MARK_HELP = (
    "⚑ deserves a look   ✓ accepted by a person   ✎ corrected by a person   "
    "≠ the text changed since it was labelled"
)


class DiscoursePage(QWidget):
    def __init__(
        self, services: AppServices, review_page: ReviewPage, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.services = services
        self.review_page = review_page
        self.chronicle: Chronicle | None = None
        self.labels: LabelReview | None = None
        self.process: QProcess | None = None
        self._partial, self._error = "", ""
        self._filling = False
        self._dialog: ClassifyDialog | None = None
        #: Set by the main window: True while connected to a voice channel.
        self.recording_active: Callable[[], bool] = lambda: False
        self._items: dict[str, QTreeWidgetItem] = {}  # line id -> its row
        self._current: dict[str, LineLabel] = {}

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Session"))
        self.session_combo = QComboBox()
        self.session_combo.setMinimumWidth(220)
        self.session_combo.activated.connect(
            lambda _: self.open_session(self.session_combo.currentData())
        )
        top.addWidget(self.session_combo)
        top.addWidget(QLabel("Labels from"))
        self.run_combo = QComboBox()
        self.run_combo.setMinimumWidth(240)
        self.run_combo.activated.connect(lambda _: self._run_chosen())
        top.addWidget(self.run_combo)
        top.addStretch()
        self.classify_button = QPushButton("Classify…")
        font = self.classify_button.font()
        font.setBold(True)
        self.classify_button.setFont(font)
        self.classify_button.clicked.connect(self.open_classify)
        self.retry_button = QPushButton("Retry missing parts")
        self.retry_button.setToolTip("Ask the model again only for the parts that failed")
        self.retry_button.clicked.connect(self.retry)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setVisible(False)
        self.stop_button.clicked.connect(self.stop_classification)
        self.export_button = QPushButton("Export labels")
        self.export_button.clicked.connect(self.export)
        for b in (self.classify_button, self.retry_button, self.stop_button, self.export_button):
            top.addWidget(b)
        root.addLayout(top)

        row = QHBoxLayout()
        row.addWidget(QLabel("Show"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(FILTERS)
        self.filter_combo.currentTextChanged.connect(lambda _: self.fill())
        row.addWidget(self.filter_combo)
        self.search = QLineEdit()
        self.search.setPlaceholderText("search text (accents and case ignored)")
        self.search.textChanged.connect(lambda _: self.fill())
        row.addWidget(self.search, 1)
        self.check_button = QPushButton("Check sample")
        self.check_button.setToolTip("24 lines to judge once per classification")
        self.check_button.clicked.connect(self.open_check_sample)
        row.addWidget(self.check_button)
        self.count_label = QLabel("")
        row.addWidget(self.count_label)
        root.addLayout(row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["Time", "Speaker", "Text", "Labels", ""])
        self.tree.setToolTip(MARK_HELP)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col in (0, 1, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(3, 220)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.tree.installEventFilter(self)
        splitter.addWidget(self.tree)
        splitter.addWidget(self._build_detail())
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([860, 340])
        root.addWidget(splitter, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self._show_selection()

    def _build_detail(self) -> QWidget:
        panel = QWidget()
        v = QVBoxLayout(panel)
        self.exchange_label = QLabel("")
        self.exchange_label.setWordWrap(True)
        self.exchange_label.setTextFormat(Qt.TextFormat.PlainText)
        self.exchange_label.setStyleSheet("font-style: italic;")
        self.exchange_label.setToolTip(
            "The model's description, for orientation only. It is not evidence."
        )
        v.addWidget(self.exchange_label)
        self.header_label = QLabel("")
        self.header_label.setWordWrap(True)
        v.addWidget(self.header_label)
        self.text_label = QLabel("")
        self.text_label.setWordWrap(True)
        self.text_label.setTextFormat(Qt.TextFormat.RichText)
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.text_label)
        self.why_label = QLabel("")
        self.why_label.setWordWrap(True)
        self.why_label.setTextFormat(Qt.TextFormat.PlainText)
        self.why_label.setStyleSheet(f"color: {RISK_COLOR};")
        v.addWidget(self.why_label)
        self.because_label = QLabel("")
        self.because_label.setWordWrap(True)
        self.because_label.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self.because_label)

        row = QHBoxLayout()
        self.part_caption = QLabel("Part of the line")
        row.addWidget(self.part_caption)
        self.part_combo = QComboBox()
        self.part_combo.currentIndexChanged.connect(lambda _: self._part_changed())
        row.addWidget(self.part_combo, 1)
        v.addLayout(row)
        self.combos: dict[str, QComboBox] = {}
        captions = {
            "fiction": "Status in the fiction",
            "mode": "Voice",
            "act": "What it does",
            "sincerity": "Tone",
            "confidence": "Certainty",
        }
        for name in EDITED:
            row = QHBoxLayout()
            row.addWidget(QLabel(captions[name]))
            combo = QComboBox()
            for value in DIMENSIONS[name]:
                combo.addItem(value.replace("_", " "), value)
            combo.activated.connect(lambda _i, n=name: self._combo_changed(n))
            row.addWidget(combo, 1)
            self.combos[name] = combo
            v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Topic"))
        self.topics: dict[str, QCheckBox] = {}
        for value in TOPICS:
            box = QCheckBox(value.replace("_", " "))
            box.clicked.connect(lambda _c: self._topics_changed())
            self.topics[value] = box
            row.addWidget(box)
        row.addStretch()
        v.addLayout(row)
        self.garbled_box = QCheckBox("the text looks misheard")
        self.garbled_box.clicked.connect(
            lambda c: self._write(lambda ids, by, part: self._set(ids, by, part, "garbled", c))
        )
        v.addWidget(self.garbled_box)
        self.model_label = QLabel("")
        self.model_label.setWordWrap(True)
        v.addWidget(self.model_label)

        grid = QGridLayout()
        self.play_button = QPushButton("Play (Space)")
        self.play_button.clicked.connect(lambda: self.play())
        self.accept_button = QPushButton("Accept exchange (A)")
        self.accept_button.clicked.connect(self.accept_exchange)
        self.accept_lines_button = QPushButton("Accept selected lines")
        self.accept_lines_button.clicked.connect(self.accept_selected)
        self.undo_button = QPushButton("Undo (Ctrl+Z)")
        self.undo_button.clicked.connect(self.undo)
        grid.addWidget(self.accept_button, 0, 0)
        grid.addWidget(self.accept_lines_button, 0, 1)
        grid.addWidget(self.play_button, 1, 0)
        grid.addWidget(self.undo_button, 1, 1)
        v.addLayout(grid)
        v.addWidget(QLabel("History of this line's labels"))
        self.history = QListWidget()
        self.history.setMaximumHeight(120)
        v.addWidget(self.history)
        v.addStretch()
        return panel

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if (
            watched is self.tree
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
        ):
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            actions: dict[tuple[Any, Any], Callable[[], Any]] = {
                (Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier): self.toggle_play,
                (Qt.Key.Key_Space, Qt.KeyboardModifier.ShiftModifier): lambda: self.play(
                    mixed=True
                ),
                (Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier): self.accept_exchange,
                (Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier): self.undo,
            }
            action = actions.get((Qt.Key(event.key()), mods))
            if action is not None:
                action()
                return True
        return super().eventFilter(watched, event)

    # -- sessions and runs ----------------------------------------------------------------

    @property
    def review(self) -> ReviewSession | None:
        return self.review_page.review

    @property
    def busy(self) -> bool:
        return self.process is not None

    def set_chronicle(self, chronicle: Chronicle) -> None:
        self.chronicle = chronicle
        self.refresh()

    def open_session(self, session_id: str | None) -> None:
        if self.busy:
            self._say("Wait for the classification to finish first.", error=True)
            self._fill_sessions()
            return
        self.review_page.open_session(session_id)
        self.refresh()

    def refresh(self) -> None:
        """Follow the Review tab: its session, its corrections."""
        self._fill_sessions()
        review = self.review
        if review is None:
            self.labels = None
        elif self.labels is None or self.labels.review is not review:
            self.labels = LabelReview(review, self.services.clock)
        else:
            self.labels.reload_runs()
        self._fill_runs()
        self.fill()

    def _fill_sessions(self) -> None:
        source = self.review_page.session_combo
        self.session_combo.clear()
        for i in range(source.count()):
            self.session_combo.addItem(source.itemText(i), source.itemData(i))
        if self.review is not None:
            index = self.session_combo.findData(self.review.vault.id)
            self.session_combo.setCurrentIndex(max(0, index))

    def _fill_runs(self) -> None:
        self.run_combo.clear()
        labels = self.labels
        self.run_combo.setEnabled(labels is not None)
        writable = labels is not None and labels.review.writable
        self.classify_button.setEnabled(writable and not self.busy)
        self.retry_button.setVisible(False)
        if labels is None:
            return
        self.run_combo.addItem("Newest complete classification", None)
        usable = {m["id"] for m in labels.usable_runs()}
        for m in reversed(labels.runs):
            done = sum(1 for w in m["windows"] if w["status"] == "done")
            if m["purpose"] == "labels" and m["id"] not in usable:
                continue
            kind = "pilot, preview only" if m["purpose"] == "pilot" else m["status"]
            self.run_combo.addItem(
                f"#{m['number']} {m['model']} ({kind}, {done}/{len(m['windows'])} parts)", m["id"]
            )
        shown = labels.previewing or labels.state.chosen_run
        self.run_combo.setCurrentIndex(max(0, self.run_combo.findData(shown)))
        latest = labels.runs[-1] if labels.runs else None
        self.retry_button.setVisible(latest is not None and latest["status"] in RESUMABLE)
        self.retry_button.setEnabled(writable and not self.busy)

    def _run_chosen(self) -> None:
        if self.labels is None:
            return
        run_id = self.run_combo.currentData()
        meta = next((m for m in self.labels.runs if m["id"] == run_id), None)
        if meta is not None and meta["purpose"] == "pilot":
            self.labels.preview(run_id)
            self._say("Preview of a pilot: its labels never take effect and cannot be edited.")
        else:
            self.labels.preview(None)
            author = self._author()
            if author is not None:
                try:
                    self.labels.use_run(run_id, author)
                except ReviewError as e:
                    self._say(f"Not changed: {e}", error=True)
        self._fill_runs()
        self.fill()

    # -- the list -------------------------------------------------------------------------

    def _wanted(self, x: LineLabel, line: EffectiveLine, sample: set[str]) -> bool:
        needle = fold_text(self.search.text().strip())
        if needle and needle not in fold_text(line.text):
            return False
        which = self.filter_combo.currentText()
        if which == "Needs a look":
            return x.rank is not None
        if which == "Events":
            return x.asserts_event
        if which == "Jokes and sarcasm":
            return any(s.sincerity in ("joke", "sarcasm") for s in x.sets)
        if which == "Corrected":
            return x.origin == "corrected"
        if which == "Not labelled":
            return x.status != "labelled"
        if which == "Check sample":
            return line.id in sample
        return True

    def fill(self) -> None:
        self.tree.blockSignals(True)
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        self._items = {}
        labels = self.labels
        if labels is None:
            self._current = {}
            self.count_label.setText("")
        else:
            self._fill_tree(labels)
        self.tree.setUpdatesEnabled(True)
        self.tree.blockSignals(False)
        if self.tree.topLevelItemCount():
            self._go_to(self._first_to_judge(self.tree.topLevelItem(0)))
        self._show_selection()
        self._update_counts()

    def _fill_tree(self, labels: LabelReview) -> None:
        lines = {x.id: x for x in labels.lines()}
        self._current = {i: labels.label(x) for i, x in lines.items()}
        sample = set(labels.check_sample())
        urgent = self.filter_combo.currentText() == "Needs a look"
        groups = []
        for order, view in enumerate(labels.exchanges()):
            hits = [i for i in view.line_ids if self._wanted(self._current[i], lines[i], sample)]
            if not hits:
                continue
            ranks = [self._current[i].rank for i in hits]
            best = min((r for r in ranks if r is not None), default=9)
            # To judge a flagged line one needs its exchange around it.
            shown = list(view.line_ids) if urgent else hits
            groups.append(((best if urgent else 0, order), view, shown, set(hits)))
        groups.sort(key=lambda g: g[0])
        rec = labels.review.manifest.get("recording_started_offset_ns") or 0
        bold = QFont()
        bold.setBold(True)
        for _key, view, shown, hits in groups:
            top = self._exchange_item(view, lines, rec)
            for i in shown:
                item = QTreeWidgetItem(top)
                item.setData(0, LINE_ROLE, i)
                line = lines[i]
                item.setText(0, clock(line.start_offset_ns - rec))
                item.setText(1, labels.review.participant_name(line.participant_id))
                item.setText(2, line.text)
                item.setToolTip(2, line.text)
                if urgent and i in hits:
                    item.setFont(2, bold)
                self._items[i] = item
                self._render(i)
            self.tree.addTopLevelItem(top)
            top.setFirstColumnSpanned(False)
            top.setExpanded(len(groups) <= 400)

    def _exchange_item(
        self, view: ExchangeView, lines: dict[str, EffectiveLine], rec: int
    ) -> QTreeWidgetItem:
        top = QTreeWidgetItem()
        top.setData(0, EXCHANGE_ROLE, list(view.line_ids))
        top.setText(0, clock(lines[view.line_ids[0]].start_offset_ns - rec))
        top.setText(1, f"{len(view.line_ids)} line(s)")
        top.setText(2, view.what)
        top.setText(3, "" if view.outcome == "none" else view.outcome)
        about = f"Exchange: {view.what}"
        if view.outcome != "none":
            about += f" ({view.outcome})"
        if view.doubt:
            about += f"\nDoubt: {view.doubt}"
        top.setData(0, ABOUT_ROLE, about)
        top.setToolTip(
            2, f"{about}\n(The model's description, for orientation only: not evidence.)"
        )
        italic = QFont()
        italic.setItalic(True)
        top.setFont(2, italic)
        return top

    def _render(self, line_id: str) -> None:
        """Write one row from the label in effect (no refiltering: rows never jump)."""
        item = self._items.get(line_id)
        x = self._current.get(line_id)
        if item is None or x is None:
            return
        if x.status == "labelled":
            text = "  |  ".join(describe(s) for s in x.sets)
        else:
            text = {"withheld": "(not sent: no agreement)", "unlabelled": "(no label)"}[x.status]
        item.setText(3, text)
        item.setText(4, marks(x))
        item.setToolTip(4, "\n".join(r.text for r in x.reasons) or MARK_HELP)
        color = None
        if x.rank == RISKY:
            color = RISK_COLOR
        elif x.asserts_event:
            color = EVENT_COLOR
        elif any(s.sincerity in ("joke", "sarcasm") for s in x.sets):
            color = JOKE_COLOR
        item.setForeground(3, QBrush(QColor(color)) if color else QBrush())

    def _update_counts(self) -> None:
        if self.labels is None or self.labels.run is None:
            self.count_label.setText("Not classified yet" if self.labels else "")
            self.check_button.setEnabled(False)
            return
        ranks = [x.rank for x in self._current.values()]
        risky = sum(1 for r in ranks if r == RISKY)
        look = sum(1 for r in ranks if r is not None)
        text = f"{look} of {len(ranks)} lines deserve a look ({risky} risky)"
        result = self.labels.check_result()
        if result is not None:
            text += (
                f"; check: {result['judged']}/{result['total']} judged, "
                f"{result['dangerous']} wrong event(s)"
            )
        self.count_label.setText(text)
        self.check_button.setEnabled(self.labels.previewing is None)

    # -- selection ------------------------------------------------------------------------

    def selected_lines(self) -> list[str]:
        """Selected lines; a selected exchange stands for all its lines."""
        out: list[str] = []
        for item in self.tree.selectedItems():
            line_id = item.data(0, LINE_ROLE)
            out += [line_id] if line_id else list(item.data(0, EXCHANGE_ROLE) or [])
        return list(dict.fromkeys(out))

    def _first_to_judge(self, top: QTreeWidgetItem) -> QTreeWidgetItem:
        """The first row of an exchange that deserves a look, else its first row."""
        rows = [top.child(i) for i in range(top.childCount())]
        for row in rows:
            x = self._current.get(row.data(0, LINE_ROLE))
            if x is not None and x.rank is not None:
                return row
        return rows[0] if rows else top

    def _go_to(self, item: QTreeWidgetItem) -> None:
        """Make ``item`` the only selected row: edits apply to the whole selection."""
        flags = QItemSelectionModel.SelectionFlag
        self.tree.setCurrentItem(item, 0, flags.ClearAndSelect | flags.Rows)

    def select_line(self, line_id: str) -> None:
        item = self._items.get(line_id)
        if item is not None:
            self._go_to(item)
            self.tree.scrollToItem(item)

    def _selection_changed(self) -> None:
        self._show_selection()

    def _selected_label(self) -> tuple[EffectiveLine, LineLabel] | None:
        ids = self.selected_lines()
        if self.labels is None or len(ids) != 1 or ids[0] not in self._current:
            return None
        return self.labels.review.line(ids[0]), self._current[ids[0]]

    def _show_selection(self) -> None:
        self._filling = True
        try:
            self._fill_detail()
        finally:
            self._filling = False

    def _fill_detail(self) -> None:
        ids = self.selected_lines()
        single = self._selected_label()
        labels = self.labels
        top = self._current_exchange()
        self.exchange_label.setText((top.data(0, ABOUT_ROLE) if top is not None else "") or "")
        editable = (
            bool(ids)
            and labels is not None
            and labels.review.writable
            and labels.previewing is None
        )
        for w in (
            *self.combos.values(),
            *self.topics.values(),
            self.garbled_box,
            self.accept_button,
            self.accept_lines_button,
        ):
            w.setEnabled(editable)
        self.undo_button.setEnabled(labels is not None and labels.previewing is None)
        self.play_button.setEnabled(bool(ids))
        self.part_combo.clear()
        self.history.clear()
        for w in (self.text_label, self.why_label, self.because_label, self.model_label):
            w.setText("")
        if single is None:
            self.header_label.setText(
                f"{len(ids)} lines selected: a change applies to all of them." if ids else ""
            )
            self.part_caption.setVisible(False)
            self.part_combo.setVisible(False)
            self._fill_combos([s for i in ids for s in self._current[i].sets])
            return
        line, x = single
        assert labels is not None
        rec = labels.review.manifest.get("recording_started_offset_ns") or 0
        origin = {"model": "model", "accepted": "accepted", "corrected": "corrected"}
        self.header_label.setText(
            f"{clock(line.start_offset_ns - rec)}  "
            f"{labels.review.participant_name(line.participant_id)}  "
            f"({origin.get(x.origin or '', x.status)})"
        )
        several = len(x.sets) > 1
        self.part_caption.setVisible(several)
        self.part_combo.setVisible(several)
        for i, s in enumerate(x.sets):
            self.part_combo.addItem(f"{i + 1}: {s.quote or 'rest of the line'}", i)
        self._fill_part(line, x)
        self.why_label.setText("\n".join(f"⚑ {r.text}" for r in x.reasons))
        if x.origin in ("accepted", "corrected") and x.model is not None:
            said = "  |  ".join(describe(s) for s in x.model.sets)
            self.model_label.setText(f"The model says: {said}")
        for e in labels.history(line.id):
            after = e["after"]
            what = (
                "  |  ".join(describe(LabelSet.from_dict(s)) for s in after["sets"])
                if after
                else "back to the model's labels"
            )
            why = f" ({e['reason']})" if e.get("reason") else ""
            self.history.addItem(f"{e['utc'][:16]} {e['author']}: {e['kind']} → {what}{why}")

    def _part_changed(self) -> None:
        if self._filling:
            return
        single = self._selected_label()
        if single is not None:
            self._filling = True
            try:
                self._fill_part(*single)
            finally:
                self._filling = False

    def _part(self) -> int | None:
        return self.part_combo.currentData() if self.part_combo.count() > 1 else None

    def _fill_part(self, line: EffectiveLine, x: LineLabel) -> None:
        part = self._part()
        sets = list(x.sets) if part is None else [x.sets[part]]
        span = sets[0].span if len(sets) == 1 and not x.stale else None
        text = html.escape(line.text)
        if span is not None and len(x.sets) > 1:
            a, b = span
            text = (
                f"{html.escape(line.text[:a])}<u><b>{html.escape(line.text[a:b])}</b></u>"
                f"{html.escape(line.text[b:])}"
            )
        self.text_label.setText(text)
        notes = [f"Other reading: {html.escape(s.note)}" for s in sets if s.note]
        cited = dict.fromkeys(i for s in sets for i in s.because)
        assert self.labels is not None
        for i in cited:
            other = self.labels.review.state.lines.get(i)
            if other is not None:
                who = self.labels.review.participant_name(other.participant_id)
                notes.append(f"Because {html.escape(who)}: “{html.escape(other.text)}”")
        self.because_label.setText("<br>".join(notes))
        self._fill_combos(sets)

    def _fill_combos(self, sets: list[LabelSet]) -> None:
        for name, combo in self.combos.items():
            stray = combo.findText(MIXED)
            if stray >= 0:
                combo.removeItem(stray)
            values = {getattr(s, name) for s in sets}
            if len(values) == 1:
                combo.setCurrentIndex(combo.findData(values.pop()))
            elif values:
                combo.addItem(MIXED, None)
                combo.setCurrentIndex(combo.count() - 1)
            else:
                combo.setCurrentIndex(-1)
        topics = {s.topic for s in sets}
        common = topics.pop() if len(topics) == 1 else ()
        for value, box in self.topics.items():
            box.setChecked(value in common)
        self.garbled_box.setChecked(bool(sets) and all(s.garbled for s in sets))

    # -- writing --------------------------------------------------------------------------

    def _author(self) -> str | None:
        author = self.review_page.reviewer_edit.text().strip()
        if not author:
            self._say("Enter your name in the Review tab first (Reviewer).", error=True)
            return None
        return author

    def _set(self, ids: list[str], by: str, part: int | None, name: str, value: Any) -> Any:
        assert self.labels is not None
        return self.labels.set_dimension(ids, name, value, by, part=part)

    def _combo_changed(self, name: str) -> None:
        value = self.combos[name].currentData()
        if not self._filling and value is not None:
            self._write(lambda ids, by, part: self._set(ids, by, part, name, value))

    def _topics_changed(self) -> None:
        if self._filling:
            return
        value = [t for t, box in self.topics.items() if box.isChecked()]
        self._write(lambda ids, by, part: self._set(ids, by, part, "topic", value))

    def _write(self, action: Callable[[list[str], str, int | None], Any]) -> bool:
        """Run one label write on the selected lines; on refusal say why."""
        ids = self.selected_lines()
        author = self._author()
        if self.labels is None or not ids or author is None:
            self._show_selection()
            return False
        if self.labels.review is not self.review:
            self.refresh()
            return False
        part = self._part() if len(ids) == 1 else None
        try:
            changed = action(ids, author, part)
        except ReviewError as e:
            self._say(f"Not saved: {e}", error=True)
            self._show_selection()
            return False
        self._after_write(ids)
        self._say("Saved." if changed else "No change.")
        return bool(changed)

    def _after_write(self, ids: list[str]) -> None:
        assert self.labels is not None
        lines = {x.id: x for x in self.labels.lines()}
        for i in ids:
            if i in lines:
                self._current[i] = self.labels.label(lines[i])
                self._render(i)
        self._update_counts()
        self._show_selection()

    def _current_exchange(self) -> QTreeWidgetItem | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        return item.parent() or item

    def accept_exchange(self) -> None:
        """Accept every line of the current exchange, then go to the next one."""
        top = self._current_exchange()
        author = self._author()
        if top is None or self.labels is None or author is None:
            return
        ids = list(top.data(0, EXCHANGE_ROLE) or [])
        try:
            changed = self.labels.accept(ids, author)
        except ReviewError as e:
            self._say(f"Not saved: {e}", error=True)
            return
        self._after_write(ids)
        self._say(f"Accepted {len(ids)} line(s)." if changed else "Nothing left to accept here.")
        index = self.tree.indexOfTopLevelItem(top) + 1
        following = self.tree.topLevelItem(index)
        if following is not None:
            self._go_to(self._first_to_judge(following))
            self.tree.scrollToItem(following, QAbstractItemView.ScrollHint.PositionAtTop)

    def accept_selected(self) -> None:
        labels = self.labels
        if labels is not None:
            self._write(lambda ids, by, _part: labels.accept(ids, by))

    def undo(self) -> None:
        author = self._author()
        if self.labels is None or author is None or self.labels.previewing is not None:
            return
        try:
            ids = self.labels.undo_last(author)
        except ReviewError as e:
            self._say(f"Not undone: {e}", error=True)
            return
        if ids is None:
            self._say("Nothing to undo.")
            return
        if not ids:  # a choice of run was undone
            self._fill_runs()
            self.fill()
        else:
            self._after_write(ids)
            self.select_line(ids[0])
        self._say("Undone.")

    def open_check_sample(self) -> None:
        author = self._author()
        if self.labels is None or author is None:
            return
        try:
            ids = self.labels.create_check_sample(author)
        except ReviewError as e:
            self._say(f"{e}", error=True)
            return
        self.filter_combo.setCurrentText("Check sample")
        self.fill()
        self._say(
            f"{len(ids)} lines to judge. Accept a line if its labels are right, correct it if "
            "they are not. Use “All” to read around a line."
        )

    def export(self) -> None:
        if self.labels is None:
            return
        try:
            path = export_labels(self.labels, self.services.clock)
        except (OSError, ReviewError) as e:
            self._say(f"Export failed: {e}", error=True)
            return
        self._say(f"Wrote {path}")

    # -- playback ---------------------------------------------------------------------------

    def toggle_play(self) -> None:
        player = self.review_page.player
        if player is not None and player.current is not None:
            self.review_page.stop()
        else:
            self.play()

    def play(self, *, mixed: bool = False) -> None:
        ids = self.selected_lines()
        page = self.review_page
        if self.labels is None or not ids or not page._ensure_output() or page.player is None:
            if ids:
                self._say(page.status.text(), error=True)
            return
        lines = [self.labels.review.line(i) for i in ids]
        start = min(x.start_offset_ns for x in lines)
        end = max(x.end_offset_ns for x in lines)
        one = lines[0].track_id if len(lines) == 1 and not mixed else None
        try:
            page.player.play(start, end, track_id=one)
        except PlaybackUnavailable as e:
            self._say(f"Playback unavailable: {e}", error=True)
            return
        self.timer.start()

    def _tick(self) -> None:
        player = self.review_page.player
        if player is None or player.position_ns() is None:
            self.timer.stop()

    # -- classification -----------------------------------------------------------------------

    def open_classify(self) -> ClassifyDialog | None:
        author = self._author()
        review = self.review
        if self.chronicle is None or review is None or author is None or self.busy:
            return None
        dialog = ClassifyDialog(
            self.services,
            self.chronicle,
            review,
            author,
            self.review_page.glossary,
            self,
            recording_active=self.recording_active,
        )
        self._dialog = dialog

        def finished(_result: int) -> None:
            if dialog.choice is not None:
                c = dialog.choice
                extra = list(c.args)
                for w in c.pilot:
                    extra += ["--pilot", str(w)]
                self._start(author, extra)
            else:
                self.refresh()

        dialog.finished.connect(finished)
        dialog.open()
        return dialog

    def retry(self) -> None:
        author = self._author()
        if self.labels is None or not self.labels.runs or author is None or self.busy:
            return
        run = self.labels.runs[-1]
        if run["status"] not in RESUMABLE or not ui_confirm(
            self.services,
            self,
            "Retry missing parts",
            f"Run the local model again for the parts of run #{run['number']} that have no "
            "result? The model saved in Classify… must be the one this run used "
            f"({run['model']}).",
        ):
            return
        self._start(author, ["--resume", run["id"], *self.saved_model_args()])

    def saved_model_args(self) -> list[str]:
        """The local model chosen last in Classify… (ADR 0016)."""
        prefs = self.services.settings.load()
        if prefs.llm_model_file:
            return ["--model-file", prefs.llm_model_file, "--server-exe", prefs.llm_server_exe]
        return ["--server-url", prefs.llm_server_url] if prefs.llm_server_url else []

    def _start(self, author: str, extra: list[str]) -> None:
        review = self.review
        if self.chronicle is None or review is None:
            return
        cmd = [
            *self.services.worker_command(),
            "classify",
            "--chronicle",
            str(self.chronicle.root),
            "--session",
            review.vault.id,
            "--by",
            author,
            *extra,
        ]
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(
            lambda: self._output(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace"))
        )
        proc.finished.connect(lambda code, _status: self._finished(code))
        proc.errorOccurred.connect(self._process_error)
        self.process = proc
        self._partial, self._error, self._last = "", "", ""
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.stop_button.setVisible(True)
        self.classify_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.session_combo.setEnabled(False)
        self._say("Classification started. You can keep working in other tabs.")
        proc.start(cmd[0], cmd[1:])

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart and self.process is not None:
            self._error = "the classification worker could not be started"
            self._finished(-1)

    def _output(self, chunk: str) -> None:
        self._partial += redact(chunk).replace("\r\n", "\n")
        *lines, self._partial = self._partial.split("\n")
        for line in lines:
            m = PROGRESS_RE.match(line)
            if m:
                self.progress.setValue(int(float(m.group(1)) * 10))
                self._say(f"Classifying: {m.group(2)}")
            elif line.startswith("ERROR:"):
                self._error = line.removeprefix("ERROR:").strip()
            elif line.startswith("WARNING:"):
                self._error = line.removeprefix("WARNING:").strip()
            elif line and not line.startswith("labels:"):
                self._last = line

    def _finished(self, code: int) -> None:
        if self._partial:
            self._output("\n")
        self.process = None
        self.progress.setVisible(False)
        self.stop_button.setVisible(False)
        self.session_combo.setEnabled(True)
        self.refresh()
        if code == 0:
            self._say(f"Classification finished: {self._last}")
        else:
            reason = self._error or "the worker stopped"
            self._say(
                f"Classification did not finish: {reason}. The transcript and the labels in "
                "effect are unchanged.",
                error=True,
            )
            if self._error:
                ui_notify(self.services, self, "Classification", reason)

    def stop_classification(self) -> None:
        """Stop the worker. Finished parts are kept and can be completed later."""
        if self.process is not None:
            self.process.kill()
            self.process.waitForFinished(5000)

    def _say(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #b00020;" if error else "")
