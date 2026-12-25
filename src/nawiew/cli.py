"""nawiew: command line control of the fans."""

import argparse
import json
import sys
import time

from . import __version__, diagnostics, games, protocol, state
from .args import PolishArgumentParser, PolishHelpFormatter
from .args import polish as _polish
from .client import Client, DaemonError
from .gui import chart, gamemode

MODE_LABELS = {"auto": "Auto", "max": "Max", "custom": "Custom"}
ENGINE_LABELS = {"hardware": "sprzętowy", "software": "programowy"}
DETECT_LABELS = {"all": "gry, programy z Twojej listy i każde duże obciążenie",
                 "games": "gry i programy z Twojej listy", "off": "wyłączony"}
REASON_LABELS = {"game": "gra", "app": "z Twojej listy", "load": "duże obciążenie"}
COOLING_LABELS = {"coolboost": "CoolBoost", "max": "Max", "auto": "Auto"}
# What `--dla` takes: "default" drops the game's own setting.
APP_COOLING_CHOICES = (*state.GAME_APP_COOLING, "default")
POWER_LABELS = {
    "held": "profil Wydajność na czas trybu gry",
    "already": "profil Wydajność, włączony już wcześniej",
    "unavailable": "bez zmian, brak power-profiles-daemon albo profilu Wydajność",
    "failed": "bez zmian, power-profiles-daemon nie przełączył profilu",
    "off": "bez zmian",
}
OLD_GAME_SERVICE = ("Usługa nie zna jeszcze trybu gry, bo działa jej starsza wersja. "
                    "Uruchom ją ponownie: sudo systemctl restart nawiew")
OLD_APP_COOLING_SERVICE = ("Usługa nie zna jeszcze chłodzenia dla wybranych gier, bo działa "
                           "jej starsza wersja. Uruchom ją ponownie: "
                           "sudo systemctl restart nawiew")


def _num(value, unit: str, digits: int = 0) -> str:
    if value is None:
        return "brak odczytu"
    if digits:
        return f"{value:.{digits}f}{unit}"
    return f"{round(value):,}".replace(",", " ") + unit


def format_status(st: dict) -> str:
    lines = []
    lines.append(f"Sterownik:    {st.get('backend_label') or 'nie znaleziono'}")
    mode = MODE_LABELS.get(st["mode"], st["mode"])
    if st["mode"] == "custom":
        mode += f" (CPU {st['custom']['cpu']}%, GPU {st['custom']['gpu']}%)"
    if st["mode"] == "auto":
        engine = st.get("coolboost_active_engine")
        mode += (f", CoolBoost włączony ({ENGINE_LABELS[engine]})" if engine
                 else ", CoolBoost wyłączony")
    lines.append(f"Tryb:         {mode}")
    for key, name in (("cpu", "CPU"), ("gpu", "GPU")):
        fan = st[key]
        extra = f", moc {fan['duty']}%" if fan.get("duty") is not None and \
            fan.get("mode") == "custom" else ""
        lines.append(f"{name}:          {_num(fan['temp'], '°C', 0):>11}   "
                     f"{_num(fan['rpm'], ' obr./min')}{extra}")
    if st.get("sys_temp") is not None:
        lines.append(f"Obudowa:      {_num(st['sys_temp'], '°C'):>11}")
    game = st.get("game") or {}
    if game.get("active"):
        effect = game.get("effect")
        text = game["name"] + (f", wentylatory {COOLING_LABELS[effect]}" if effect else "")
        if game.get("power") == "held":
            text += ", profil Wydajność"
        if game.get("cooldown") is not None:
            text += f", jeszcze {game['cooldown']} s po zakończeniu"
        lines.append(f"Tryb gry:     {text}")
    guard = "AKTYWNY, wentylatory na maksimum" if st["failsafe_active"] else "czuwa"
    lines.append(f"Bezpiecznik:  {st['failsafe_temp']}°C, {guard}")
    if st.get("error"):
        lines.append(f"Uwaga:        {st['error']}")
    return "\n".join(lines)


def format_game(st: dict) -> str:
    game = st["game"]
    cooling = COOLING_LABELS[st["game_cooling"]]
    lines = [f"Tryb gry:     {DETECT_LABELS[st['game_detect']]}"]
    if game.get("active"):
        what = f"{game['name']} ({REASON_LABELS.get(game['reason'], game['reason'])})"
        if game.get("cooldown") is not None:
            lines.append(f"Teraz:        {what} już nie działa, tryb gry jeszcze "
                         f"{game['cooldown']} s, bo laptop stygnie")
        else:
            elapsed = (st.get("time") or time.time()) - (game.get("since") or time.time())
            lines.append(f"Teraz:        {what}, {chart.since(max(elapsed, 0))}")
        own = " (ustawienie dla tej gry)" if game.get("own_cooling") else ""
        if game.get("effect"):
            lines.append(f"Wentylatory:  {COOLING_LABELS[game['effect']]} na czas trybu gry{own}")
        elif st["mode"] != "auto":
            lines.append(f"Wentylatory:  bez zmian, bo wybrany jest tryb "
                         f"{MODE_LABELS.get(st['mode'], st['mode'])}. "
                         "Tryb gry zmienia obroty tylko w trybie Auto.")
        elif game.get("own_cooling") == "auto":
            lines.append(f"Wentylatory:  bez zmian, jak w trybie Auto{own}")
        else:
            lines.append("Wentylatory:  CoolBoost, włączony na stałe")
    else:
        if st["game_detect"] != "off":
            lines.append("Teraz:        nic nie wykryto")
        lines.append(f"Wentylatory:  {cooling} na czas trybu gry (w trybie Auto)")
    if game.get("active"):
        lines.append(f"Zasilanie:    {POWER_LABELS.get(game.get('power'), 'bez zmian')}")
    elif "game_power" in st:
        lines.append("Zasilanie:    " + ("profil Wydajność na czas trybu gry" if st["game_power"]
                                         else "bez zmian (wyłączone)"))
    if "game_app_cooling" in st:
        chosen = st["game_app_cooling"]
        lines.append("Wybrane gry:  " + (
            ", ".join(f"{name} {COOLING_LABELS[kind]}" for name, kind in chosen.items())
            if chosen else "jak wszystkie, osobno: nawiew gra --dla NAZWA max"))
    apps = st.get("game_apps") or []
    lines.append("Twoja lista:  " + (", ".join(apps) if apps else
                                     "pusta, dodaj program: nawiew gra --dodaj NAZWA"))
    return "\n".join(lines)


def format_sessions(reply: dict, now: float) -> str:
    keep = reply.get("keep", 10)
    minutes = round(reply.get("min_seconds", 120) / 60)
    rule = (f"Lista pamięta {keep} ostatnich sesji trybu gry dłuższych niż {minutes} min. "
            "Wyczyszczenie: nawiew gra --wyczysc-sesje")
    lines = []
    current = reply.get("current")
    if current:
        lines.append(f"Teraz: {gamemode.session_title(current)}. "
                     f"{gamemode.session_detail(current, now, current=True)}")
    for record in reply.get("sessions") or []:
        lines.append(f"{gamemode.session_title(record)}. {gamemode.session_detail(record, now)}")
    if not lines:
        return f"Brak zapisanych sesji. {rule}"
    return "\n".join(["Sesje trybu gry, najnowsze na górze:", "", *lines, "", rule])


def _sessions_reply(client: Client, cmd: str) -> dict:
    reply = client.request({"cmd": cmd})
    if not reply.get("ok"):
        error = reply.get("error") or "Nieznany błąd"
        raise DaemonError(gamemode.OLD_SESSIONS_SERVICE if "nieznane polecenie" in error
                          else error)
    return reply


def _game_settings(args, client: Client, parser) -> dict:
    """The set_settings request for `nawiew gra`, or just {"cmd": "status"}."""
    req: dict = {"cmd": "set_settings"}
    if args.detect is not None:
        req["game_detect"] = args.detect
    if args.cooling is not None:
        req["game_cooling"] = args.cooling
    if args.power is not None:
        req["game_power"] = args.power == "on"
    for name, kind in args.app_cooling or ():
        if kind not in APP_COOLING_CHOICES:
            parser.error(f"--dla {name} {kind}: chłodzenie to {', '.join(APP_COOLING_CHOICES)}")
    st = None
    if args.add or args.remove or args.app_cooling:
        for name in [*(args.add or ()), *(n for n, _k in args.app_cooling or ())]:
            if state.clean_app(name) is None:
                parser.error(f"„{name}”: nazwa programu to 1-{state.MAX_APP_NAME} znaków, "
                             "bez ukośników")
        st = client.call({"cmd": "status"})
        if "game_apps" not in st:
            raise DaemonError(OLD_GAME_SERVICE)
    if args.app_cooling:
        if "game_app_cooling" not in st:
            raise DaemonError(OLD_APP_COOLING_SERVICE)
        chosen = dict(st["game_app_cooling"])
        for name, kind in args.app_cooling:
            if kind == "default" and state.own_cooling(
                    state.Settings(game_app_cooling=chosen), name) is None:
                print(f"nawiew: „{name.strip()}” nie ma osobnego chłodzenia", file=sys.stderr)
            chosen = state.with_app_cooling(chosen, name, None if kind == "default" else kind)
        req["game_app_cooling"] = chosen
    if args.add or args.remove:
        apps = list(st["game_apps"])
        for name in args.add or ():
            if games.match_key(name) not in {games.match_key(a) for a in apps}:
                apps.append(name.strip())
        for name in args.remove or ():
            kept = [a for a in apps if games.match_key(a) != games.match_key(name)]
            if len(kept) == len(apps):
                print(f"nawiew: „{name.strip()}” nie ma na liście", file=sys.stderr)
            apps = kept
        req["game_apps"] = apps
    return req if len(req) > 1 else {"cmd": "status"}


HISTORY_ROWS = (("cpu_temp", "CPU °C"), ("gpu_temp", "GPU °C"),
                ("cpu_rpm", "CPU obr./min"), ("gpu_rpm", "GPU obr./min"))
OLD_SERVICE = ("Usługa nie zbiera jeszcze historii, bo działa jej starsza wersja. "
               "Uruchom ją ponownie: sudo systemctl restart nawiew")
OLD_DAY_SERVICE = ("Usługa nie zbiera jeszcze historii z całej doby, bo działa jej starsza "
                   "wersja. Uruchom ją ponownie: sudo systemctl restart nawiew")


def _plain(value) -> str:
    return "brak" if value is None else f"{round(value):,}".replace(",", " ")


def _when(seconds: float) -> str:
    """Whole minutes past the first minute, rounded down like `chart.since`.

    Rounding to the nearest minute printed "dane od 1 min" next to "2 min temu".
    """
    return chart.ago(seconds // 60 * 60 if seconds >= 60 else seconds)


def format_history(snap: dict) -> str:
    if not any(snap[field] for field, _name in HISTORY_ROWS):
        return "Usługa dopiero zaczęła zbierać dane. Pierwsze punkty pojawią się za kilka sekund."
    step, slots = snap["step"], snap["slots"]
    peak = bool(snap.get("peak"))           # the day: highest values of each minute
    detail = "najwyższe wartości z każdej minuty" if peak else f"średnie z {step:g} s"
    intro = f"{chart.window_name(slots, step)}, {detail}."
    if snap.get("age", 0) < slots * step:
        intro += f" Usługa zbiera dane {chart.since(snap['age'])}."
    # A mean of minute peaks would only look like an average: the day leaves it out.
    head = f"{'':14}{'teraz':>7}{'najwyżej':>10}  {'kiedy':<16}"
    lines = [intro, "", head.rstrip() if peak else head + f"{'średnio':>8}"]
    for field, name in HISTORY_ROWS:
        values = snap[field]
        found = chart.stats(values)
        if found is None:
            lines.append(f"{name:14}{'brak odczytu':>12}")
            continue
        latest, high, mean = found
        last = max(i for i, v in enumerate(values) if v == high)
        when = _when(min((len(values) - 1 - last) * step, snap.get("age", 0)))
        row = f"{name:14}{_plain(latest):>7}{_plain(high):>10}  {when:<16}"
        lines.append(row.rstrip() if peak else row + f"{_plain(mean):>8}")
    notes = [text for text in (chart.failsafe_summary(snap.get("failsafe") or [], step),
                               chart.game_summary(snap.get("game") or [], step)) if text]
    if notes:
        lines += ["", " ".join(notes)]

    group, covers = chart.spark_group(slots, step)
    temp = chart.axis([snap["cpu_temp"], snap["gpu_temp"]], (10, 20, 50), 20)
    rpm = chart.axis([snap["cpu_rpm"], snap["gpu_rpm"]], (500, 1000, 2000, 5000), 1000,
                     floor=0)
    lines += ["", f"Przebieg, jeden znak to najwyższa wartość z {covers}:"]
    width = 0
    for field, name in HISTORY_ROWS:
        lo, hi, _lines = temp if field.endswith("temp") else rpm
        spark = chart.sparkline(snap[field], lo, hi, slots, group)
        width = len(spark)
        lines.append(f"{name:14}{spark}  skala {_plain(lo)}-{_plain(hi)}")
    games = snap.get("game") or []
    if chart.episodes(games):
        lines.append(f"{'Tryb gry':14}{chart.lane(games, slots, group)}")
    start = chart.time_marks(slots, step)[0][0]
    lines.append(f"{'':14}{start:<{max(len(start) + 1, width - 5)}}teraz")
    return "\n".join(lines)


def percent(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"„{text}” to nie jest liczba całkowita") from None
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError("moc musi mieścić się w zakresie 0-100")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = _polish(PolishArgumentParser(
        prog="nawiew", add_help=False, formatter_class=PolishHelpFormatter,
        description="Sterowanie wentylatorami Acer Nitro 5 AN515-45.",
        epilog="Przykłady:\n  nawiew max\n  nawiew custom 60 70\n  nawiew coolboost on\n"
               "  nawiew gra --dodaj blender"))
    p.add_argument("--socket", default=protocol.DEFAULT_SOCKET, help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", help="wynik w formacie JSON")
    p.add_argument("--version", action="version", version=f"nawiew {__version__}",
                   help="pokaż wersję i zakończ")
    sub = p.add_subparsers(dest="command", metavar="POLECENIE")
    sub_kw = {"add_help": False, "formatter_class": PolishHelpFormatter}
    _polish(sub.add_parser("status", **sub_kw, help="pokaż temperatury, obroty i tryb (domyślne)"))
    _polish(sub.add_parser("auto", **sub_kw, help="tryb Auto: obrotami steruje firmware"))
    _polish(sub.add_parser("max", **sub_kw, help="tryb Max: oba wentylatory na 100%%"))
    c = _polish(sub.add_parser("custom", **sub_kw, help="tryb Custom: stała moc w procentach"))
    c.add_argument("cpu", type=percent, help="moc wentylatora CPU, 0-100")
    c.add_argument("gpu", type=percent, nargs="?", help="moc wentylatora GPU, 0-100 "
                   "(domyślnie taka jak CPU)")
    b = _polish(sub.add_parser("coolboost", **sub_kw, help="CoolBoost w trybie Auto"))
    b.add_argument("state", choices=("on", "off"))
    s = _polish(sub.add_parser("ustawienia", aliases=["settings"], **sub_kw,
                              help="próg bezpiecznika i silnik CoolBoost"))
    s.add_argument("--bezpiecznik", "--failsafe", dest="failsafe", type=int,
                   metavar="°C", help="próg bezpiecznika, 80-95")
    s.add_argument("--silnik", "--engine", dest="engine",
                   choices=("auto", "hardware", "software"),
                   help="silnik CoolBoost: auto, hardware albo software")
    _polish(sub.add_parser("watch", **sub_kw, help="podgląd na żywo (Ctrl+C kończy)"))
    g = _polish(sub.add_parser("gra", aliases=["game"], **sub_kw,
                              help="tryb gry: mocniejsze chłodzenie, gdy działa gra "
                                   "albo wymagający program"))
    g.add_argument("--wykrywanie", "--detect", dest="detect", choices=state.GAME_DETECT,
                   help="all: gry, programy z listy i duże obciążenie (domyślnie), "
                        "games: gry i programy z listy, off: wyłączony")
    g.add_argument("--chlodzenie", "--cooling", dest="cooling", choices=state.GAME_COOLING,
                   help="co tryb gry robi z wentylatorami w trybie Auto: "
                        "coolboost (domyślnie) albo max")
    g.add_argument("--dla", "--for", dest="app_cooling", action="append", nargs=2,
                   metavar=("NAZWA", "CHŁODZENIE"),
                   help="chłodzenie dla jednej gry albo programu, pod nazwą z trybu gry: "
                        "coolboost, max, auto (bez mocniejszego chłodzenia) albo default "
                        "(jak dla wszystkich); można powtórzyć")
    g.add_argument("--profil", "--power", dest="power", choices=("on", "off"),
                   help="on (domyślnie): profil zasilania Wydajność na czas trybu gry, "
                        "off: profil bez zmian")
    g.add_argument("--dodaj", "--add", dest="add", action="append", metavar="NAZWA",
                   help="dodaj program do listy wymagających, np. blender (można powtórzyć)")
    g.add_argument("--usun", "--remove", dest="remove", action="append", metavar="NAZWA",
                   help="usuń program z listy (można powtórzyć)")
    g.add_argument("--sesje", "--sessions", dest="sessions", action="store_true",
                   help="ostatnie sesje trybu gry: kiedy, jak długo i jak gorąco")
    g.add_argument("--wyczysc-sesje", "--clear-sessions", dest="clear_sessions",
                   action="store_true", help="zapomnij zapisane sesje trybu gry")
    h = _polish(sub.add_parser("historia", aliases=["history"], **sub_kw,
                              help="temperatury i obroty z ostatnich 30 minut "
                                   "albo 24 godzin"))
    h.add_argument("--doba", "--day", dest="day", action="store_true",
                   help="ostatnie 24 godziny, najwyższe wartości z każdej minuty")
    h.add_argument("--csv", action="store_true",
                   help="dane w formacie CSV (średniki, przecinek dziesiętny)")
    _polish(sub.add_parser("diagnostyka", aliases=["diagnostics"], **sub_kw,
                           help="raport do zgłoszenia błędu: wersja, sprzęt, sterowniki, "
                                "stan i dziennik usługi"))
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    client = Client(args.socket)
    cmd = args.command or "status"

    def show(st: dict) -> None:
        print(json.dumps(st, ensure_ascii=False, indent=2) if args.json else format_status(st))

    try:
        if cmd == "status":
            show(client.call({"cmd": "status"}))
        elif cmd in ("auto", "max"):
            show(client.call({"cmd": "set_mode", "mode": cmd}))
        elif cmd == "custom":
            gpu = args.gpu if args.gpu is not None else args.cpu
            client.call({"cmd": "set_custom", "cpu": args.cpu, "gpu": gpu})
            show(client.call({"cmd": "set_mode", "mode": "custom"}))
        elif cmd == "coolboost":
            st = client.call({"cmd": "set_coolboost", "on": args.state == "on"})
            show(st)
            if args.state == "on" and st["mode"] != "auto" and not args.json:
                print("CoolBoost zadziała po przełączeniu na tryb Auto (nawiew auto).")
        elif cmd in ("ustawienia", "settings"):
            req: dict = {"cmd": "set_settings"}
            if args.failsafe is not None:
                req["failsafe_temp"] = args.failsafe
            if args.engine is not None:
                req["coolboost_engine"] = args.engine
            if len(req) == 1:
                parser.error("podaj --bezpiecznik albo --silnik")
            show(client.call(req))
        elif cmd in ("gra", "game") and (args.sessions or args.clear_sessions):
            if args.sessions and args.clear_sessions or any(
                    v is not None for v in (args.detect, args.cooling, args.power, args.add,
                                            args.remove, args.app_cooling)):
                parser.error("--sesje i --wyczysc-sesje nie łączą się z innymi opcjami")
            reply = _sessions_reply(client, "clear_sessions" if args.clear_sessions
                                    else "sessions")
            if args.json:
                print(json.dumps({k: reply.get(k) for k in ("sessions", "current")},
                                 ensure_ascii=False, indent=2))
            elif args.clear_sessions:
                print("Zapisane sesje trybu gry są wyczyszczone.")
            else:
                print(format_sessions(reply, time.time()))
        elif cmd in ("gra", "game"):
            req = _game_settings(args, client, parser)
            try:
                st = client.call(req)
            except DaemonError as exc:
                raise DaemonError(OLD_GAME_SERVICE if "nieznane pola" in str(exc)
                                  else str(exc)) from None
            if "game" not in st:
                raise DaemonError(OLD_GAME_SERVICE)
            if args.json:
                print(json.dumps(st, ensure_ascii=False, indent=2))
            else:
                print(format_game(st))
                try:
                    last = (_sessions_reply(client, "sessions").get("sessions") or [None])[0]
                except DaemonError:
                    last = None           # an older service: the rest is still right
                if last:
                    print(f"Ostatnia:     {gamemode.session_title(last)}. "
                          f"{gamemode.session_detail(last, time.time())} "
                          "Wszystkie: nawiew gra --sesje")
        elif cmd in ("historia", "history"):
            # Without the field an older service still answers the half hour.
            reply = client.request({"cmd": "history", "range": "day"} if args.day
                                   else {"cmd": "history"})
            if not reply.get("ok"):
                error = reply.get("error") or "Nieznany błąd"
                if "nieznane polecenie" in error:
                    error = OLD_SERVICE
                elif "nieznane pola" in error:
                    error = OLD_DAY_SERVICE
                raise DaemonError(error)
            snap = reply["history"]
            if args.json:
                print(json.dumps(snap, ensure_ascii=False, indent=2))
            elif args.csv:
                stamp = "%Y-%m-%d %H:%M" if snap.get("peak") else "%H:%M:%S"
                print(chart.to_csv(snap, time.time(),
                                   lambda t: time.strftime(stamp, time.localtime(t))),
                      end="")
            else:
                print(format_history(snap))
        elif cmd in ("diagnostyka", "diagnostics"):
            try:
                status = client.call({"cmd": "status"})
            except DaemonError:
                status = None              # the report says so; the rest still helps
            data = diagnostics.collect(status)
            lines = diagnostics.journal()
            if args.json:
                print(json.dumps({**data, "journal": lines}, ensure_ascii=False, indent=2))
            else:
                print(diagnostics.render(data, lines, with_journal=True), end="")
        elif cmd == "watch":
            for st in client.subscribe():
                if args.json:
                    print(json.dumps(st, ensure_ascii=False), flush=True)
                else:
                    print("\033[H\033[J" + format_status(st), flush=True)
    except DaemonError as exc:
        print(f"nawiew: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
