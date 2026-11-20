"""Composition root.

``historia`` with a subcommand runs the headless CLI (``historia.cli``). The PySide6
window (increment 11) will become the default when no subcommand is given.
"""

import sys

from historia.cli import main as cli_main


def main(argv: list[str] | None = None) -> int:
    return cli_main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
