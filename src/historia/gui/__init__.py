"""PySide6 operator window (ADR 0006). Thin views over the recording engine.

The GUI never writes evidence and never blocks the engine: the session runs on its
own thread (``recording/runner.py``), Discord calls run on a worker pool, and status
reaches the window through queued Qt signals.
"""
