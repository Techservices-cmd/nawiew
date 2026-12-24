"""Quick actions of the launcher menu: right click on the Nawiew icon.

The desktop file runs "nawiew-gui --historia" or "nawiew-gui --tryb max". A second
nawiew-gui hands its command line to the one already running, so the action reaches
the open window instead of starting another. Pure logic: no GTK needed.
"""

import argparse

MODES = ("auto", "max", "custom")
LABELS = {"auto": "Auto", "max": "Max", "custom": "Custom"}
HISTORY_FLAG = "--historia"
MODE_PREFIX = "--tryb="


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--historia", action="store_true",
                        help="otwórz historię temperatur i obrotów")
    parser.add_argument("--tryb", choices=MODES, metavar="TRYB",
                        help="przełącz tryb wentylatorów: auto, max albo custom")


def to_argv(args: argparse.Namespace) -> list[str]:
    """The options as the running instance gets them: one word each."""
    out = []
    if args.historia:
        out.append(HISTORY_FLAG)
    if args.tryb:
        out.append(MODE_PREFIX + args.tryb)
    return out


def from_argv(argv: list[str]) -> tuple[str | None, bool]:
    """What a forwarded command line asks for: (mode or None, open the history?)."""
    mode, history = None, False
    for arg in argv:
        if arg == HISTORY_FLAG:
            history = True
        elif arg.startswith(MODE_PREFIX) and arg[len(MODE_PREFIX):] in MODES:
            mode = arg[len(MODE_PREFIX):]
    return mode, history
