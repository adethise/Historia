"""Before a classification: who agreed, who plays whom, which model, what it may cost.

Nothing is sent from here. Saving records the agreements and the roles; starting hands
the options to the Discourse tab, which launches the worker.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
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

from historia.gui.services import AppServices
from historia.review.base import BaseError
from historia.review.glossary import Glossary
from historia.review.session import ReviewError, ReviewSession
from historia.skills import table, text_consent
from historia.skills.anthropic_provider import (
    EFFORTS,
    MODELS,
    PRICES_DATE,
    AnthropicProvider,
    cost_usd,
)
from historia.skills.classify.run import ClassifyError, Prepared, estimate, prepare
from historia.skills.classify.windows import WindowParams
from historia.storage.chronicle import Chronicle

ROLE_LABELS = (("unknown", "not set"), ("gm", "Game master"), ("player", "Player"))
PROVIDER = AnthropicProvider.name
EXPLANATION = (
    "Classification sends the <b>transcript text</b> of the people ticked below to "
    "<b>Anthropic</b> (a cloud service), with the character names and the campaign's "
    "spellings. It never sends audio, Discord names or IDs. Names spoken in the session "
    "are part of the text. Agreeing to be recorded is not agreeing to this: ask everyone. "
    "Lines of anyone not ticked are withheld. Text already sent cannot be recalled."
)


@dataclass(frozen=True)
class Choice:
    model: str
    effort: str
    pilot: tuple[int, ...]


def pilot_windows(count: int) -> tuple[int, ...]:
    """Three windows: near the start, in the middle, near the end."""
    if count <= 3:
        return tuple(range(1, count + 1))
    return tuple(sorted({1 + count // 6, 1 + count // 2, count - count // 6}))


class ClassifyDialog(QDialog):
    def __init__(
        self,
        services: AppServices,
        chronicle: Chronicle,
        review: ReviewSession,
        author: str,
        glossary: Glossary | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.services = services
        self.chronicle = chronicle
        self.review = review
        self.author = author
        self.glossary = glossary
        self.choice: Choice | None = None
        self.prepared: Prepared | None = None
        self.setWindowTitle("Classify the discourse")
        self.resize(820, 520)
        v = QVBoxLayout(self)
        text = QLabel(EXPLANATION)
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(text)

        self.people = review.participants()
        answers = text_consent.current(review.vault, PROVIDER)
        roles = table.load_roles(chronicle)
        self.table = QTableWidget(len(self.people), 4)
        self.table.setHorizontalHeaderLabels(
            ["Person", "Agrees to send their text", "Role", "Characters (comma between)"]
        )
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for col in (0, 1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.agree: list[QCheckBox] = []
        self.role: list[QComboBox] = []
        self.characters: list[QLineEdit] = []
        for row, p in enumerate(self.people):
            name = QTableWidgetItem(p.get("display_name") or p["id"])
            name.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(row, 0, name)
            box = QCheckBox("agrees")
            box.setChecked(answers.get(p["id"], False))
            box.toggled.connect(self._changed)
            self.agree.append(box)
            self.table.setCellWidget(row, 1, box)
            known = roles.get(p.get("discord_user_id", ""), table.Role())
            combo = QComboBox()
            for key, label in ROLE_LABELS:
                combo.addItem(label, key)
            combo.setCurrentIndex(max(0, combo.findData(known.role)))
            combo.currentIndexChanged.connect(self._changed)
            self.role.append(combo)
            self.table.setCellWidget(row, 2, combo)
            edit = QLineEdit(", ".join(known.characters))
            edit.textEdited.connect(self._changed)
            self.characters.append(edit)
            self.table.setCellWidget(row, 3, edit)
        v.addWidget(self.table, 1)

        row_layout = QHBoxLayout()
        row_layout.addWidget(QLabel("Model"))
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(MODELS)
        prefs = services.settings.load()
        self.model.setCurrentText(prefs.llm_model)
        self.model.currentTextChanged.connect(self._changed)
        row_layout.addWidget(self.model)
        row_layout.addWidget(QLabel("Effort"))
        self.effort = QComboBox()
        self.effort.addItems(EFFORTS)
        self.effort.setCurrentText(prefs.llm_effort)
        row_layout.addWidget(self.effort)
        self.pilot = QCheckBox("Try three excerpts first (a pilot: its labels never count)")
        self.pilot.toggled.connect(self._changed)
        row_layout.addWidget(self.pilot)
        row_layout.addStretch()
        v.addLayout(row_layout)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        row_layout = QHBoxLayout()
        row_layout.addStretch()
        self.save_button = QPushButton("Save and estimate")
        self.save_button.clicked.connect(self.save)
        self.start_button = QPushButton("Start classification")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        for b in (self.save_button, self.start_button, cancel):
            row_layout.addWidget(b)
        v.addLayout(row_layout)
        if not services.get_api_key():
            self._say(
                "No Anthropic API key is stored yet: use the Models menu. Agreements and "
                "roles can be saved now.",
                error=True,
            )

    def _changed(self, *_args: object) -> None:
        self.prepared = None
        self.start_button.setEnabled(False)

    def _say(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #b00020;" if error else "")

    def save(self) -> bool:
        """Record agreements and roles, then show what a run would send and cost."""
        self._changed()
        answers = {p["id"]: b.isChecked() for p, b in zip(self.people, self.agree, strict=True)}
        roles = {
            p["discord_user_id"]: table.Role(c.currentData(), tuple(e.text().split(",")))
            for p, c, e in zip(self.people, self.role, self.characters, strict=True)
            if p.get("discord_user_id")
        }
        vault, clock = self.review.vault, self.services.clock
        try:
            text_consent.record(vault, clock, PROVIDER, answers, self.author)
            table.save_roles(self.chronicle, clock, roles, self.author)
            self.review.ensure_base(self.author)  # labels need lines that cannot move
            self.prepared = prepare(
                self.chronicle,
                vault,
                clock,
                PROVIDER,
                WindowParams(),
                glossary=self.glossary,
                author=self.author,
            )
        except (
            text_consent.TextConsentError,
            table.TableError,
            ClassifyError,
            BaseError,
            ReviewError,
            OSError,
        ) as e:
            self._say(f"{e}", error=True)
            return False
        prefs = self.services.settings.load()
        prefs.llm_model = self.model.currentText().strip()
        prefs.llm_effort = self.effort.currentText()
        self.services.settings.save(prefs)
        windows = self._windows()
        usage = estimate(self.prepared, windows)
        price = cost_usd(prefs.llm_model, usage)
        cost = "unknown (no price recorded for this model)" if price is None else f"${price:.2f}"
        sent = len(self.prepared.lines) - len(self.prepared.withheld)
        notes = [
            f"{sent} line(s) can be sent, {len(self.prepared.withheld)} withheld; "
            f"{len(windows) or len(self.prepared.windows)} of {len(self.prepared.windows)} "
            f"window(s). Rough cost: {cost} (prices of {PRICES_DATE}). Nothing was sent yet."
        ]
        if not any(s.role == "gm" for s in self.prepared.seats):
            notes.append(
                "Nobody sending text is marked as game master: descriptions and proposals "
                "will be harder to tell apart."
            )
        has_key = bool(self.services.get_api_key())
        if not has_key:
            notes.append("No Anthropic API key is stored: use the Models menu.")
        self._say("\n".join(notes), error=not has_key)
        self.start_button.setEnabled(has_key)
        return True

    def _windows(self) -> tuple[int, ...]:
        if self.prepared is None or not self.pilot.isChecked():
            return ()
        return pilot_windows(len(self.prepared.windows))

    def start(self) -> None:
        if self.prepared is None:
            return
        self.choice = Choice(
            self.model.currentText().strip(), self.effort.currentText(), self._windows()
        )
        self.accept()
