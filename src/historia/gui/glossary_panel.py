"""The campaign glossary: names, their misheard variants, and where they came from.

Every change is a new glossary event (ADR 0010); nothing here edits transcript
text. Export/import merge by union, so importing twice adds nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from historia.gui.services import (
    AppServices,
    ui_ask_folder,
    ui_ask_open_file,
    ui_ask_text,
    ui_confirm,
)
from historia.review.glossary import Entry, Glossary, GlossaryError


class GlossaryDialog(QDialog):
    find_requested = Signal(str)  # entry id: list its occurrences in the open session
    changed = Signal()  # the glossary was changed here: name cards may differ

    def __init__(
        self,
        services: AppServices,
        glossary: Glossary,
        author: Callable[[], str | None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.services = services
        self.glossary = glossary
        self.author = author
        self.setWindowTitle(f"Glossary — {glossary.chronicle.name}")
        self.resize(820, 520)
        v = QVBoxLayout(self)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        row = QHBoxLayout()
        self.entries = QListWidget()
        self.entries.currentRowChanged.connect(lambda _r: self._show_entry())
        row.addWidget(self.entries, 1)
        right = QVBoxLayout()
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        right.addWidget(self.detail)
        right.addWidget(QLabel("Misheard spellings (★ = also an ordinary word: never pre-ticked):"))
        self.variants = QListWidget()
        right.addWidget(self.variants, 1)
        buttons = QHBoxLayout()
        self.ambiguous_button = QPushButton("Toggle ★ ordinary word")
        self.ambiguous_button.clicked.connect(self.toggle_ambiguous)
        self.remove_button = QPushButton("Remove spelling")
        self.remove_button.clicked.connect(self.remove_variant)
        buttons.addWidget(self.ambiguous_button)
        buttons.addWidget(self.remove_button)
        right.addLayout(buttons)
        row.addLayout(right, 2)
        v.addLayout(row, 1)
        actions = QHBoxLayout()
        for label, slot in (
            ("Rename…", self.rename),
            ("Retire / restore", self.toggle_retired),
            ("Remove…", self.remove_entry),
            ("Find in this session", self.find),
            ("Export…", self.export),
            ("Import…", self.import_file),
        ):
            b = QPushButton(label)
            b.clicked.connect(slot)
            actions.addWidget(b)
        actions.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        v.addLayout(actions)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        self.refresh()

    # -- view ----------------------------------------------------------------------------

    def refresh(self) -> None:
        g = self.glossary
        keep = self.current().id if self.current() else None
        all_entries = sorted(g.entries.values(), key=lambda e: (e.retired, e.canonical.casefold()))
        self.entries.blockSignals(True)
        self.entries.clear()
        for e in all_entries:
            label = f"{e.canonical}  ({len(e.variants)} spelling(s))"
            if e.retired:
                label += "  [retired]"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, e.id)
            self.entries.addItem(item)
        self.entries.blockSignals(False)
        rows = [
            self.entries.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.entries.count())
        ]
        self.entries.setCurrentRow(rows.index(keep) if keep in rows else (0 if rows else -1))
        self.info.setText(
            f"{len(g.active_entries())} name(s), glossary revision {g.revision}. Stored in the "
            f"Chronicle and mirrored in {g.mirror_path.parent}, so restoring an older backup "
            "does not lose it." + (f" Problems: {'; '.join(g.problems)}" if g.problems else "")
        )
        self._show_entry()

    def current(self) -> Entry | None:
        item = self.entries.currentItem()
        return self.glossary.entries.get(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _show_entry(self) -> None:
        e = self.current()
        self.variants.clear()
        if e is None:
            self.detail.setText("The glossary is empty. It fills as you correct names.")
            return
        origin = e.origin.get("type", "manual")
        self.detail.setText(
            f"<b>{e.canonical}</b> · added from: {origin}" + (" · retired" if e.retired else "")
        )
        for _key, var in sorted(e.variants.items()):
            star = "★ " if var.ambiguous else ""
            source = var.origin.get("type", "manual")
            item = QListWidgetItem(f"{star}{var.spelling}   (from {source})")
            item.setData(Qt.ItemDataRole.UserRole, var.spelling)
            self.variants.addItem(item)

    # -- actions --------------------------------------------------------------------------

    def _do(self, fn: Callable[[str], object]) -> None:
        author = self.author()
        if not author:
            return
        try:
            fn(author)
        except GlossaryError as err:
            self.status.setText(f"Not changed: {err}")
            return
        self.status.setText("Saved.")
        self.refresh()
        self.changed.emit()

    def _selected_variant(self) -> str | None:
        item = self.variants.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def toggle_ambiguous(self) -> None:
        e, spelling = self.current(), self._selected_variant()
        if e is None or spelling is None:
            return
        from historia.review.matching import fold

        now = e.variants[fold(spelling)].ambiguous
        self._do(lambda a: self.glossary.mark_variant(e.id, spelling, not now, a))

    def remove_variant(self) -> None:
        e, spelling = self.current(), self._selected_variant()
        if e is None or spelling is None:
            return
        self._do(lambda a: self.glossary.remove_variant(e.id, spelling, a))

    def rename(self) -> None:
        e = self.current()
        if e is None:
            return
        name = ui_ask_text(self.services, self, "Rename", f"New spelling for {e.canonical}:")
        if name and name.strip():
            self._do(lambda a: self.glossary.rename(e.id, name, a))

    def toggle_retired(self) -> None:
        e = self.current()
        if e is None:
            return
        if e.retired:
            self._do(lambda a: self.glossary.restore(e.id, a))
        else:
            self._do(lambda a: self.glossary.retire(e.id, a))

    def remove_entry(self) -> None:
        e = self.current()
        if e is None:
            return
        if not ui_confirm(
            self.services,
            self,
            "Remove from the glossary",
            f"Remove “{e.canonical}” and its {len(e.variants)} misheard spelling(s) from the "
            "glossary, for good? It will no longer be listed or suggested, and cannot be "
            "restored (Retire keeps it, inactive). Its spellings may be offered again as "
            "names to check. Corrections already made in transcripts stay; undo them "
            "from each line's history if needed.",
        ):
            return
        name = e.canonical
        self._do(lambda a: self.glossary.remove_entry(e.id, a))
        if e.id not in self.glossary.entries:
            self.status.setText(f"“{name}” removed from the glossary.")

    def find(self) -> None:
        e = self.current()
        if e is not None:
            self.find_requested.emit(e.id)

    def export(self) -> None:
        folder = ui_ask_folder(self.services, self, "Export the glossary to…")
        if not folder:
            return
        name = "".join(c for c in self.glossary.chronicle.name if c.isalnum() or c in " -_")
        path = Path(folder) / f"glossary-{name.strip() or 'chronicle'}-{date.today()}.jsonl"
        count = self.glossary.export_to(path)
        self.status.setText(f"Exported {count} glossary event(s) to {path}.")

    def import_file(self) -> None:
        path = ui_ask_open_file(self.services, self, "Import a glossary")
        if not path:
            return
        new = self.glossary.import_preview(Path(path))
        if not new:
            self.status.setText("Nothing new in that file.")
            return
        names = sorted({e.get("canonical") or e.get("spelling") or "" for e in new} - {""})
        if not ui_confirm(
            self.services,
            self,
            "Import glossary",
            f"Add {len(new)} glossary change(s)? Names: {', '.join(names[:12])}"
            + ("…" if len(names) > 12 else ""),
        ):
            return
        try:
            count = self.glossary.import_from(Path(path))
        except GlossaryError as err:
            self.status.setText(f"Not imported: {err}")
            return
        self.status.setText(f"Imported {count} glossary change(s).")
        self.refresh()
        self.changed.emit()
