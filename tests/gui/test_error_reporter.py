"""Without a console, unexpected errors must still reach the operator and the log.

Guards: a silent failure while launched from Explorer (pythonw), and a token leaking
into an error dialog.
"""

import logging
import threading

from PySide6.QtWidgets import QMessageBox

from historia.gui.app import MAX_DIALOGS, ErrorReporter

FAKE_TOKEN = "M" + "a" * 25 + "." + "b" * 6 + "." + "c" * 30


def _raise(message: str):
    try:
        raise RuntimeError(message)
    except RuntimeError as e:
        return type(e), e, e.__traceback__


def test_ui_thread_error_is_logged_and_shown_redacted(qtbot, monkeypatch, caplog) -> None:
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: shown.append(a))
    reporter = ErrorReporter("C:/logs/historia.log")
    with caplog.at_level(logging.ERROR, logger="historia.gui"):
        reporter(*_raise(f"boom {FAKE_TOKEN}"))
    assert len(shown) == 1
    title, text = shown[0][1], shown[0][2]
    assert title == "Historia: unexpected error"
    assert "boom" in text and FAKE_TOKEN not in text and "historia.log" in text
    assert "unexpected error" in caplog.text


def test_dialogs_are_capped(qtbot, monkeypatch) -> None:
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: shown.append(a))
    reporter = ErrorReporter()
    for i in range(MAX_DIALOGS + 3):
        reporter(*_raise(f"error {i}"))
    assert len(shown) == MAX_DIALOGS


def test_background_thread_errors_are_logged_without_a_dialog(qtbot, monkeypatch, caplog) -> None:
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: shown.append(a))
    reporter = ErrorReporter()
    old = threading.excepthook
    threading.excepthook = reporter.thread_hook
    try:
        with caplog.at_level(logging.ERROR, logger="historia.gui"):
            t = threading.Thread(target=lambda: (_ for _ in ()).throw(ValueError("worker")))
            t.start()
            t.join()
    finally:
        threading.excepthook = old
    assert shown == []
    assert "worker" in caplog.text
