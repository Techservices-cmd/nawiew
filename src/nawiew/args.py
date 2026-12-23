"""argparse in Polish: section titles, the usage prefix and error messages."""

import argparse
import sys

ARGPARSE_PL = {
    "invalid choice": "nieprawidłowy wybór",
    "choose from": "dostępne",
    "the following arguments are required": "brakuje argumentów",
    "unrecognized arguments": "nieznane argumenty",
    "expected one argument": "oczekiwano jednej wartości",
    "invalid int value": "to nie jest liczba całkowita",
    "invalid float value": "to nie jest liczba",
}


class PolishHelpFormatter(argparse.RawDescriptionHelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        # Subparsers pass prefix="" on purpose; only replace the default.
        return super().add_usage(usage, actions, groups,
                                 "Użycie: " if prefix is None else prefix)


class PolishArgumentParser(argparse.ArgumentParser):
    def error(self, message: str):
        for en, pl in ARGPARSE_PL.items():
            message = message.replace(en, pl)
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: błąd: {message}\n")


def polish(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Polish section titles and a Polish -h (create the parser with add_help=False)."""
    parser._positionals.title = "polecenia"
    parser._optionals.title = "opcje"
    parser.add_argument("-h", "--help", action="help", help="pokaż tę pomoc i zakończ")
    return parser


def new_parser(prog: str, description: str | None = None,
               epilog: str | None = None) -> PolishArgumentParser:
    return polish(PolishArgumentParser(prog=prog, add_help=False, description=description,
                                       epilog=epilog, formatter_class=PolishHelpFormatter))
