"""Export and delete a session's files, always after a preview of every file."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.gui.services import AppServices, ui_ask_folder, ui_ask_text
from historia.review import manage as M
from historia.review.glossary import Glossary
from historia.storage.chronicle import Chronicle

ACTIONS = [
    ("export", "Export to a .zip"),
    ("derived", "Delete derived files (rebuildable)"),
    ("run", "Delete an extra STT run"),
    ("skill_run", "Delete a classification run"),
    ("participant", "Delete one participant's data"),
    ("session", "Delete the whole session"),
]
PART_LABELS = {
    "effective": "corrected transcript",
    "raw": "original transcript",
    "review": "review records",
    "labels": "classification",
    "audio": "audio (voices)",
    "stt": "raw STT output",
}


class ManageDialog(QDialog):
    def __init__(
        self,
        services: AppServices,
        chronicle: Chronicle,
        session_id: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.services = services
        self.chronicle = chronicle
        self.vault = chronicle.open_session_vault(session_id)
        self.manifest = self.vault.read_manifest()
        self.plan: M.Plan | None = None
        self.setWindowTitle(f"Manage — {self.manifest.get('title') or session_id}")
        self.resize(900, 560)
        v = QVBoxLayout(self)
        row = QHBoxLayout()
        self.action = QComboBox()
        for key, label in ACTIONS:
            self.action.addItem(label, key)
        self.action.currentIndexChanged.connect(self._action_changed)
        row.addWidget(self.action)
        self.choice = QComboBox()
        row.addWidget(self.choice, 1)
        v.addLayout(row)
        parts = QHBoxLayout()
        self.parts: dict[str, QCheckBox] = {}
        for key in M.EXPORT_PARTS:
            box = QCheckBox(PART_LABELS[key])
            box.setChecked(key in ("effective", "raw", "review"))
            self.parts[key] = box
            parts.addWidget(box)
        v.addLayout(parts)
        row = QHBoxLayout()
        row.addWidget(QLabel("Reason (logged)"))
        self.reason = QLineEdit()
        row.addWidget(self.reason, 1)
        self.preview_button = QPushButton("Preview")
        self.preview_button.clicked.connect(self.preview)
        row.addWidget(self.preview_button)
        v.addLayout(row)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["File", "Size", "Kind", "Action", "Detail"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.table, 1)
        self.notes = QLabel("")
        self.notes.setWordWrap(True)
        v.addWidget(self.notes)
        row = QHBoxLayout()
        self.resume_button = QPushButton("Resume unfinished deletion")
        self.resume_button.clicked.connect(self.resume)
        self.resume_button.setVisible(M.pending_participant_deletion(self.vault) is not None)
        row.addWidget(self.resume_button)
        row.addStretch()
        self.execute_button = QPushButton("Run")
        self.execute_button.setEnabled(False)
        self.execute_button.clicked.connect(self.execute)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(self.execute_button)
        row.addWidget(close)
        v.addLayout(row)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        self._action_changed()

    def _action_changed(self) -> None:
        key = self.action.currentData()
        self.choice.clear()
        if key == "run":
            for r in self.manifest.get("stt_runs", []):
                if r.get("status") != "deleted":
                    purpose = r.get("purpose", "transcript")
                    self.choice.addItem(f"{r['id'][:8]} · {purpose} · {r.get('status')}", r["id"])
        elif key == "skill_run":
            for skill, run_id in M.skill_runs(self.vault):
                self.choice.addItem(f"{run_id[:8]} · {skill}", (skill, run_id))
        elif key == "participant":
            tracked = {t["participant_id"] for t in self.manifest.get("tracks", [])}
            for p in self.manifest.get("participants", []):
                if p["id"] in tracked:
                    self.choice.addItem(p.get("display_name") or p["id"], p["id"])
        self.choice.setVisible(key in ("run", "skill_run", "participant"))
        for box in self.parts.values():
            box.setVisible(key == "export")
        self.plan = None
        self.execute_button.setEnabled(False)
        self.table.setRowCount(0)
        self.notes.setText("")

    def preview(self) -> M.Plan | None:
        key = self.action.currentData()
        try:
            if key == "export":
                parts = {k for k, b in self.parts.items() if b.isChecked()}
                plan = M.plan_export(self.vault, parts)
            elif key == "derived":
                plan = M.plan_delete_derived(self.vault)
            elif key == "run":
                plan = M.plan_delete_run(self.vault, self.choice.currentData())
            elif key == "skill_run":
                plan = M.plan_delete_skill_run(self.vault, *(self.choice.currentData() or ("", "")))
            elif key == "participant":
                plan = M.plan_delete_participant(self.vault, self.choice.currentData())
            else:
                plan = M.plan_delete_session(self.vault)
        except (M.ManageError, OSError) as e:
            self.status.setText(f"Cannot preview: {e}")
            return None
        self.plan = plan
        self.table.setRowCount(len(plan.items))
        for row, item in enumerate(plan.items):
            for col, text in enumerate(
                (item.path, f"{item.size / 1024:.1f} KB", item.category, item.action, item.detail)
            ):
                self.table.setItem(row, col, QTableWidgetItem(text))
        notes = [plan.summary(), *plan.notes]
        if plan.blocked:
            notes.insert(0, f"Not allowed: {plan.blocked}")
        self.notes.setText("\n".join(notes))
        self.execute_button.setEnabled(plan.blocked is None and bool(plan.items))
        self.execute_button.setText("Export" if key == "export" else "Delete")
        return plan

    def _author(self) -> str:
        return self.services.settings.load().reviewer_name or "operator"

    def execute(self) -> bool:
        plan = self.plan
        if plan is None:
            return False
        try:
            if plan.operation == "export":
                folder = ui_ask_folder(self.services, self, "Save the export in…")
                if not folder:
                    return False
                title = "".join(
                    c
                    for c in (self.manifest.get("title") or "session")
                    if c.isalnum() or c in " -_"
                ).strip()
                dest = Path(folder) / f"{title or 'session'}-{date.today()}.zip"
                glossary = Glossary(
                    self.chronicle, self.services.clock, self.services.glossary_mirror_root
                )
                M.execute_export(
                    plan,
                    self.vault,
                    dest,
                    glossary.path if "review" in plan.target["parts"] else None,
                )
                self.status.setText(f"Exported {len(plan.items)} file(s) to {dest}.")
                return True
            needs_title = any(i.category in ("evidence", "review") for i in plan.items)
            typed = None
            if needs_title:
                typed = ui_ask_text(
                    self.services,
                    self,
                    "Confirm deletion",
                    f"This cannot be undone. Type the session title "
                    f"({self.manifest.get('title')}) to confirm:",
                )
                if typed is None:
                    return False
            if plan.target["kind"] == "participant":
                counts = M.execute_delete_participant(
                    plan,
                    self.chronicle,
                    self.services.clock,
                    self._author(),
                    reason=self.reason.text().strip(),
                    confirm_title=typed,
                )
                self.status.setText(f"Deleted: {counts}.")
            else:
                M.execute_delete(
                    plan,
                    self.chronicle,
                    self.services.clock,
                    self._author(),
                    reason=self.reason.text().strip(),
                    confirm_title=typed,
                )
                self.status.setText(f"Deleted {len(plan.items)} file(s).")
        except (M.ManageError, OSError) as e:
            self.status.setText(f"Nothing done: {e}")
            return False
        self.plan = None
        self.execute_button.setEnabled(False)
        return True

    def resume(self) -> None:
        pending = M.pending_participant_deletion(self.vault)
        if pending is None:
            return
        typed = ui_ask_text(
            self.services,
            self,
            "Resume deletion",
            "Type the session title to finish the interrupted deletion:",
        )
        if typed is None:
            return
        plan = M.Plan(
            "resume",
            self.vault.id,
            {"kind": "participant", "participant_id": pending["participant_id"]},
            [],
        )
        try:
            M.execute_delete_participant(
                plan,
                self.chronicle,
                self.services.clock,
                self._author(),
                confirm_title=typed,
                resume=True,
            )
        except (M.ManageError, OSError) as e:
            self.status.setText(f"Not resumed: {e}")
            return
        self.resume_button.setVisible(False)
        self.status.setText("The interrupted deletion is finished.")
