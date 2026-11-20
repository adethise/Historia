"""Composition root.

``historia`` with no arguments opens the PySide6 window; with a subcommand it runs
the headless CLI (``historia.cli``), which the window also uses for transcription.
"""

import sys


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        from historia.gui.app import run_gui

        return run_gui()
    from historia.cli import main as cli_main

    return cli_main(args)


if __name__ == "__main__":
    sys.exit(main())
