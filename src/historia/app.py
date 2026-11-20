"""Composition root.

``historia`` with no arguments opens the PySide6 window; with a subcommand it runs
the headless CLI (``historia.cli``), which the window also uses for transcription.
"""

import sys


def _startup_failure_box(error: BaseException) -> None:
    """Without a console (Explorer, pythonw) a failure before Qt starts would be silent."""
    if sys.platform != "win32" or sys.stderr is not None:
        return
    import ctypes

    from historia.redaction import redact

    text = redact(
        f"Historia could not start:\n\n{type(error).__name__}: {error}\n\n"
        "Run Historia.cmd again; if it keeps failing, run scripts\\install.ps1."
    )
    ctypes.windll.user32.MessageBoxW(None, text, "Historia", 0x10)  # MB_ICONERROR


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        try:
            from historia.gui.app import run_gui
        except Exception as e:
            _startup_failure_box(e)
            raise
        return run_gui()
    from historia.cli import main as cli_main

    return cli_main(args)


if __name__ == "__main__":
    sys.exit(main())
