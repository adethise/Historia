"""Table model over a review's effective lines (no writes happen here)."""

from __future__ import annotations

import unicodedata
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QBrush, QColor

from historia.review.fold import EffectiveLine
from historia.review.matching import tokens
from historia.review.session import ReviewSession

COLUMNS = ("Time", "Speaker", "Text", "Marks")
FILTERS = (
    "All",
    "Names to check",
    "Corrected",
    "Unclear",
    "Excluded",
    "Bleed",
    "Alt readings",
    "Audit sample",
    "Verification sample",
)
Index = QModelIndex | QPersistentModelIndex


def fold_text(text: str) -> str:
    """Case- and accent-insensitive form, for searching only (never displayed)."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def clock(ns: int) -> str:
    total = max(0, ns) // 100_000_000  # tenths
    s, tenth = divmod(total, 10)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}.{tenth}"


# What each mark in the Marks column means, in the order ``marks`` writes them.
# The legend button shows this table; a test keeps it in step with ``marks``.
MARK_LEGEND: tuple[tuple[str, str], ...] = (
    ("◆", "Possible name not checked yet: use Check names"),
    ("⚑", "Flagged: the same words on another speaker's microphone at the same time"),
    ("≈", "The glossary comparison run heard something else"),
    ("◎", "In the audit sample"),
    ("◇", "In the verification sample: listen, fix, then press R (or U if you can't tell)"),
    ("✎", "Corrected"),
    ("✓", "Marked reviewed"),
    ("?", "Marked unclear"),
    ("⊘", "Excluded (shown in grey)"),
    ("⇄", "Overlaps another speaker's line"),
)


def marks(
    line: EffectiveLine,
    flagged: bool = False,
    audit: bool = False,
    alt: bool = False,
    names: bool = False,
    verify: bool = False,
) -> str:
    out = []
    if names:
        out.append("◆")
    if flagged:
        out.append("⚑")
    if alt:
        out.append("≈")
    if audit:
        out.append("◎")
    if verify:
        out.append("◇")
    if line.corrected:
        out.append("✎")
    if line.reviewed:
        out.append("✓")
    if line.unclear is not None:
        out.append("?")
    if line.excluded is not None:
        out.append("⊘")
    if line.base.get("overlaps_with"):
        out.append("⇄")
    return " ".join(out)


class LinesModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.review: ReviewSession | None = None
        self.rows: list[EffectiveLine] = []
        self.filter = "All"
        self.speaker: str | None = None
        self.search = ""
        self.show_raw = False
        self.line_flags: dict[str, list] = {}  # line id -> review.flags.Flag
        self.audit: set[str] = set()  # line ids in the audit sample
        self.verify: set[str] = set()  # line ids in the verification sample
        self.alts: dict[str, Any] = {}  # line id -> AltReading from a comparison run
        self.name_spellings: set[str] = set()  # folded spellings still to check
        self.names: dict[str, list[str]] = {}  # line id -> its spellings still to check
        self._names: dict[str, str] = {}
        self._rec_offset = 0

    # -- configuration --------------------------------------------------------------

    def set_review(self, review: ReviewSession | None) -> None:
        self.review = review
        if review is not None:
            self._names = {
                p["id"]: p.get("display_name") or p["id"]
                for p in review.manifest.get("participants", [])
            }
            self._rec_offset = review.manifest.get("recording_started_offset_ns") or 0
        self.refresh()

    def refresh(self) -> None:
        self.beginResetModel()
        self._find_names()
        self.rows = self._filtered() if self.review is not None else []
        self.endResetModel()

    def _find_names(self) -> None:
        """Which lines still contain a spelling from an unchecked name card."""
        self.names = {}
        if self.review is None or not self.name_spellings:
            return
        for line in self.review.lines(include_excluded=False):
            found = [t.text for t in tokens(line.text) if t.folded in self.name_spellings]
            if found:
                self.names[line.id] = found

    def _filtered(self) -> list[EffectiveLine]:
        assert self.review is not None
        needle = fold_text(self.search.strip())
        out = []
        for line in self.review.lines():
            if self.filter == "Excluded":
                if line.excluded is None:
                    continue
            elif line.excluded is not None:
                continue
            if self.filter == "Names to check" and line.id not in self.names:
                continue
            if self.filter == "Bleed" and line.id not in self.line_flags:
                continue
            if self.filter == "Alt readings" and line.id not in self.alts:
                continue
            if self.filter == "Audit sample" and line.id not in self.audit:
                continue
            if self.filter == "Verification sample" and line.id not in self.verify:
                continue
            if self.filter == "Corrected" and not line.corrected:
                continue
            if self.filter == "Unclear" and line.unclear is None:
                continue
            if self.speaker and line.participant_id != self.speaker:
                continue
            if (
                needle
                and needle not in fold_text(line.text)
                and needle not in fold_text(line.raw_text)
            ):
                continue
            out.append(line)
        return out

    def row_of(self, line_id: str) -> int | None:
        for i, line in enumerate(self.rows):
            if line.id == line_id:
                return i
        return None

    def time_label(self, ns: int) -> str:
        return clock(ns - self._rec_offset)

    def name(self, participant_id: str) -> str:
        return self._names.get(participant_id, participant_id)

    # -- Qt model API ------------------------------------------------------------------

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(  # noqa: N802
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section]
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        line = self.rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return self.time_label(line.start_offset_ns)
            if col == 1:
                return self.name(line.participant_id)
            if col == 2:
                return line.raw_text if self.show_raw else line.text
            return marks(
                line,
                line.id in self.line_flags,
                line.id in self.audit,
                line.id in self.alts,
                line.id in self.names,
                line.id in self.verify,
            )
        if role == Qt.ItemDataRole.ToolTipRole and col == 2 and line.text != line.raw_text:
            return f"Heard as: {line.raw_text}"
        if role == Qt.ItemDataRole.ToolTipRole and col == 3 and line.id in self.names:
            return "Possible names to check: " + ", ".join(self.names[line.id])
        if role == Qt.ItemDataRole.ForegroundRole and line.excluded is not None:
            return QBrush(QColor("gray"))
        if role == Qt.ItemDataRole.UserRole:
            return line.id
        return None
