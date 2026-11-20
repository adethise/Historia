"""Start the PySide6 window."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from historia.gui.main_window import MainWindow
from historia.gui.services import AppServices
from historia.logs import setup_logging


def run_gui(argv: list[str] | None = None, services: AppServices | None = None) -> int:
    setup_logging(console=sys.stderr is not None)  # pythonw has no console
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Historia")
    window = MainWindow(services)
    window.show()
    return int(app.exec())
