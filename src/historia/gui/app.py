"""Start the PySide6 window."""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from types import TracebackType

from PySide6.QtWidgets import QApplication, QMessageBox

from historia.gui.main_window import MainWindow
from historia.gui.services import AppServices
from historia.logs import setup_logging
from historia.redaction import redact

log = logging.getLogger("historia.gui")
MAX_DIALOGS = 3  # never bury the window under a cascade of error boxes


class ErrorReporter:
    """Make unexpected errors visible when there is no console (pythonw, Explorer).

    Errors on the UI thread are logged and shown in a dialog; errors on other threads
    are logged (the recording engine already contains its own failures). Recording
    keeps running either way: the engine does not live on the UI thread.
    """

    def __init__(self, log_path: object = None) -> None:
        self.log_path = log_path
        self.shown = 0

    def __call__(
        self, kind: type[BaseException], value: BaseException, tb: TracebackType | None
    ) -> None:
        if issubclass(kind, KeyboardInterrupt):
            return
        log.error("unexpected error", exc_info=(kind, value, tb))
        if threading.current_thread() is not threading.main_thread():
            return
        if QApplication.instance() is None or self.shown >= MAX_DIALOGS:
            return
        self.shown += 1
        detail = redact("".join(traceback.format_exception_only(kind, value)).strip())
        where = f"\n\nDetails were written to:\n{self.log_path}" if self.log_path else ""
        QMessageBox.critical(
            None,
            "Historia: unexpected error",
            f"Something went wrong:\n\n{detail}\n\nIf a recording is running it continues; "
            f"stop it normally before quitting.{where}",
        )

    def thread_hook(self, args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not None and args.exc_value is not None:
            self(args.exc_type, args.exc_value, args.exc_traceback)


def run_gui(argv: list[str] | None = None, services: AppServices | None = None) -> int:
    log_path = setup_logging(console=sys.stderr is not None)  # pythonw has no console
    reporter = ErrorReporter(log_path)
    sys.excepthook = reporter
    threading.excepthook = reporter.thread_hook
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Historia")
    window = MainWindow(services)
    window.show()
    return int(app.exec())
