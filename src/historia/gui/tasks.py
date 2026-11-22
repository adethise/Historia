"""Run blocking calls (Discord, recovery, stop/finalize) off the UI thread."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal, Slot


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(object)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as e:  # noqa: BLE001 - delivered to the UI
            self.signals.failed.emit(e)
        else:
            self.signals.done.emit(result)


_alive: set[_Task] = set()


def run_async(
    fn: Callable[[], Any],
    on_done: Callable[[Any], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
    owner: QObject | None = None,
) -> None:
    """Run ``fn`` on the global pool; callbacks run on the UI thread.

    If ``owner`` has been destroyed by the time ``fn`` finishes (the window closed),
    the callbacks are skipped.
    """
    task = _Task(fn)
    task.setAutoDelete(False)
    _alive.add(task)

    def finish(callback: Callable[[Any], None] | None, value: Any) -> None:
        # Release on the next event-loop turn: dropping the last reference here would
        # delete the signal object while it is still emitting.
        QTimer.singleShot(0, lambda: _alive.discard(task))
        if owner is not None and not shiboken6.isValid(owner):
            return
        if callback:
            callback(value)

    task.signals.done.connect(lambda r: finish(on_done, r))
    task.signals.failed.connect(lambda e: finish(on_error, e))
    QThreadPool.globalInstance().start(task)
