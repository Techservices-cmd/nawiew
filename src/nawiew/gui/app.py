"""nawiew-gui: the desktop application."""

import asyncio
import atexit
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import __version__, diagnostics, protocol, state  # noqa: E402
from ..args import new_parser  # noqa: E402
from ..controller import FAILSAFE_HYSTERESIS  # noqa: E402
from . import autostart, gamemode, launch  # noqa: E402
from .alerts import failsafe_notice, stall_notice  # noqa: E402
from .connection import DaemonConnection  # noqa: E402
from .window import ENGINE_NAMES, NawiewWindow  # noqa: E402

APP_ID = "io.github.nawiew.Nawiew"
LAUNCH_WAIT_SECONDS = 10   # how long a quick action waits for the service
PROJECT_URL = "https://github.com/Techservices-cmd/nawiew"
ISSUE_URL = f"{PROJECT_URL}/issues/new/choose"
HERE = Path(__file__).resolve().parent


def start_demo_service() -> str:
    """Run a simulated nawiewd in a background thread and return its socket."""
    from .. import state
    from ..controller import Controller
    from ..daemon import Daemon
    from ..games import GameWatch
    from ..hardware import MockBackend

    tmpdir = tempfile.mkdtemp(prefix="nawiew-demo-")
    atexit.register(shutil.rmtree, tmpdir, True)
    sock = os.path.join(tmpdir, "nawiew.sock")
    controller = Controller(MockBackend(), state.Settings(), None)

    def run() -> None:
        # Game mode only reads /proc; no power profile, the simulator changes nothing real.
        daemon = Daemon(controller, sock, lambda *_: True, games=GameWatch())
        asyncio.run(daemon.run())

    threading.Thread(target=run, name="demo-service", daemon=True).start()
    for _ in range(200):
        if os.path.exists(sock):
            break
        time.sleep(0.01)
    return sock


class NawiewApp(Adw.Application):
    def __init__(self, socket_path: str, background: bool = False, demo: bool = False):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.conn = DaemonConnection(socket_path)
        self.window: NawiewWindow | None = None
        self.demo = demo
        self._start_hidden = background
        self._launch: tuple[str | None, bool] | None = None
        self._launch_handler = 0
        self._launch_timer = 0

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_path(str(HERE / "style.css"))
        Gtk.StyleContext.add_provider_for_display(
            display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        icons = HERE.parent.parent.parent / "data" / "icons"   # source tree only
        if icons.is_dir():
            Gtk.IconTheme.get_for_display(display).add_search_path(str(icons))
        Gtk.Window.set_default_icon_name(APP_ID)

        for name, callback, accels in (
            ("preferences", self._show_preferences, ["<Control>comma"]),
            ("shortcuts", self._show_shortcuts, ["<Control>question"]),
            ("about", self._show_about, []),
            ("quit", lambda *_: self.quit(), ["<Control>q"]),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)
        self.set_accels_for_action("win.mode::auto", ["<Control>1"])
        self.set_accels_for_action("win.mode::max", ["<Control>2"])
        self.set_accels_for_action("win.mode::custom", ["<Control>3"])
        self.set_accels_for_action("win.coolboost", ["<Control>b"])
        self.set_accels_for_action("win.history", ["<Control>h"])
        self.set_accels_for_action("window.close", ["<Control>w"])
        self.conn.start()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        """Every launch lands here, also one started while Nawiew already runs."""
        if autostart.BACKGROUND_FLAG in command_line.get_arguments()[1:]:
            if self.window is not None:
                return 0          # autostart found Nawiew running: leave its window be
            self._start_hidden = True
        self.activate()
        mode, history = launch.from_argv(command_line.get_arguments()[1:])
        if mode or history:
            self._queue_launch(mode, history)
        return 0

    # ----- quick actions from the launcher menu ---------------------------

    def _queue_launch(self, mode: str | None, history: bool) -> None:
        """Switch the mode or open the history once the window shows the service state.

        Right after start the connection is not up yet: a mode switch would fail and
        the history would flash its "no connection" page. A newer action replaces one
        still waiting."""
        self._stop_waiting()
        self._launch = (mode, history)
        if self.conn.connected and self.window.status is not None:
            self._run_launch()
            return
        self._launch_handler = self.conn.connect("status", self._on_launch_status)
        self._launch_timer = GLib.timeout_add_seconds(LAUNCH_WAIT_SECONDS, self._launch_timeout)

    def _stop_waiting(self) -> None:
        if self._launch_handler:
            self.conn.disconnect(self._launch_handler)
            self._launch_handler = 0
        if self._launch_timer:
            GLib.source_remove(self._launch_timer)
            self._launch_timer = 0

    def _on_launch_status(self, *_args) -> None:
        self._stop_waiting()
        GLib.idle_add(self._run_launch)        # after the window has shown this status

    def _run_launch(self) -> bool:
        if self._launch is None or self.window is None:
            return GLib.SOURCE_REMOVE
        (mode, history), self._launch = self._launch, None
        if mode:
            self.window.activate_action("win.mode", GLib.Variant.new_string(mode))
        if history:
            self.window.activate_action("win.history", None)
        return GLib.SOURCE_REMOVE

    def _launch_timeout(self) -> bool:
        self._launch_timer = 0
        self._stop_waiting()
        if self._launch is None or self.window is None:
            return GLib.SOURCE_REMOVE
        (mode, history), self._launch = self._launch, None
        if mode:
            self.window._toast(f"Brak połączenia z usługą nawiew, tryb {launch.LABELS[mode]} "
                               "nie został włączony.")
        if history:
            self.window.activate_action("win.history", None)   # says why it is empty, retries
        return GLib.SOURCE_REMOVE

    def do_activate(self) -> None:
        first = self.window is None
        if first:
            self.window = NawiewWindow(self, self.conn)
        if first and self._start_hidden:
            # Started at login: the hidden window watches the failsafe until the user
            # opens Nawiew or clicks a notification. It keeps the application running.
            self._start_hidden = False
            return
        self.window.present()

    def keep_in_background(self) -> bool:
        """Should closing the window only hide it? Yes while background mode is on."""
        return not self.demo and autostart.is_enabled()

    def do_shutdown(self) -> None:
        self._stop_waiting()
        self.withdraw_notification("failsafe")
        self.withdraw_notification("fan-stall")
        self.conn.close()
        Adw.Application.do_shutdown(self)

    def notify_failsafe(self, change: str, status: dict) -> None:
        """Tell the user about a tripped failsafe when the window is in the background.

        A focused window already shows it in the mode hint, so only a hidden or
        unfocused one gets a desktop notification. Clicking it brings the window back.
        """
        if change == "ended":
            self.withdraw_notification("failsafe")
            return
        if self.window is not None and self.window.is_active():
            return
        title, body = failsafe_notice(status)
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_priority(Gio.NotificationPriority.HIGH)
        self.send_notification("failsafe", notification)

    def notify_stall(self, change: str, status: dict) -> None:
        """Tell the user about a stalled fan, like notify_failsafe; the banner says it in the window."""
        if change == "ended":
            self.withdraw_notification("fan-stall")
            return
        if self.window is not None and self.window.is_active():
            return
        title, body = stall_notice(status)
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_priority(Gio.NotificationPriority.HIGH)
        self.send_notification("fan-stall", notification)

    # ----- dialogs --------------------------------------------------------

    def _show_preferences(self, *_):
        st = self.window.status if self.window else None
        dialog = Adw.PreferencesDialog(title="Ustawienia")
        page = Adw.PreferencesPage()
        dialog.add(page)

        safety = Adw.PreferencesGroup(
            title="Bezpiecznik",
            description="Działa w każdym trybie, także w Custom.")
        failsafe = Adw.SpinRow.new_with_range(80, 95, 1)
        failsafe.set_title("Próg temperatury (°C)")
        failsafe.set_subtitle("Powyżej tej wartości oba wentylatory przechodzą na maksimum. "
                              f"Wracają do zwykłej pracy {FAILSAFE_HYSTERESIS}°C niżej.")
        failsafe.set_value(st["failsafe_temp"] if st else 90)
        safety.add(failsafe)
        page.add(safety)

        boost = Adw.PreferencesGroup(title="CoolBoost")
        engine = Adw.ComboRow(title="Sposób działania")
        engine.set_model(Gtk.StringList.new(
            ["Automatycznie", "Sprzętowy (firmware)", "Programowy (Nawiew)"]))
        hw = bool(st and st.get("hw_coolboost_available"))
        engine.set_subtitle(
            "Sprzętowy jest dostępny w tym sterowniku." if hw else
            "Sprzętowy wymaga modułu acer_nitro_fan (install.sh --dkms). Bez niego działa programowy.")
        current = st.get("coolboost_engine", "auto") if st else "auto"
        engine.set_selected(ENGINE_NAMES.index(current) if current in ENGINE_NAMES else 0)
        boost.add(engine)
        page.add(boost)

        def send(req: dict) -> None:
            def done(reply: dict) -> None:
                if not reply.get("ok") and self.window:
                    self.window._toast(reply.get("error", "Nie udało się zapisać ustawień."))
            self.conn.request(req, done)

        failsafe.connect("notify::value", lambda row, _p: send(
            {"cmd": "set_settings", "failsafe_temp": int(row.get_value())}))
        engine.connect("notify::selected", lambda row, _p: send(
            {"cmd": "set_settings", "coolboost_engine": ENGINE_NAMES[row.get_selected()]}))

        page.add(self._game_preferences(dialog, st, send))

        alerts = Adw.PreferencesGroup(title="Powiadomienia")
        background = Adw.SwitchRow(title="Działanie w tle", active=autostart.is_enabled())
        if autostart.available() and not self.demo:
            background.set_subtitle(
                "Po zalogowaniu Nawiew startuje bez okna, a zamknięte okno działa dalej. "
                "Dzięki temu powiadomienia o bezpieczniku i zatrzymanym wentylatorze "
                "przychodzą zawsze. "
                "Całkiem zamyka go „Zakończ” w menu.")
        else:
            background.set_subtitle("Dostępne w Nawiew zainstalowanym z paczki.")
            background.set_sensitive(False)
        background.connect("notify::active", self._on_background_toggled)
        alerts.add(background)
        page.add(alerts)
        dialog.present(self.window)

    def _game_preferences(self, dialog: Adw.PreferencesDialog, st: dict | None,
                          send) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="Tryb gry", description=gamemode.GROUP_TEXT)
        if not gamemode.supported(st):
            group.set_description(gamemode.OLD_SERVICE if st else
                                  "Dostępny po połączeniu z usługą.")
            return group

        # The choice is shown as the subtitle: on the right it would be cut short.
        detect = Adw.ComboRow(title="Włączaj tryb gry", use_subtitle=True,
                              model=Gtk.StringList.new(
                                  [label for _value, label in gamemode.DETECT_CHOICES]))
        names = [value for value, _label in gamemode.DETECT_CHOICES]
        detect.set_selected(names.index(st["game_detect"]))
        detect.connect("notify::selected", lambda row, _p: send(
            {"cmd": "set_settings", "game_detect": names[row.get_selected()]}))
        group.add(detect)

        cooling = Adw.ComboRow(title="Wentylatory w trybie gry, gdy wybrany jest Auto",
                               use_subtitle=True, model=Gtk.StringList.new(
                                   [label for _value, label in gamemode.COOLING_CHOICES]))
        kinds = [value for value, _label in gamemode.COOLING_CHOICES]
        cooling.set_selected(kinds.index(st["game_cooling"]))
        cooling.connect("notify::selected", lambda row, _p: send(
            {"cmd": "set_settings", "game_cooling": kinds[row.get_selected()]}))
        group.add(cooling)
        if gamemode.app_cooling_supported(st):
            group.add(self._app_cooling_row(dialog, st, lambda: kinds[cooling.get_selected()],
                                            cooling))

        if "game_power" in st:
            power = Adw.SwitchRow(
                title="Profil zasilania Wydajność", active=st["game_power"],
                subtitle="Na czas trybu gry, jeśli działa power-profiles-daemon. "
                         "Po grze profil wraca sam. Gdy Wydajność jest już włączona, "
                         "nic się nie zmienia.")
            power.connect("notify::active", lambda row, _p: send(
                {"cmd": "set_settings", "game_power": row.get_active()}))
            group.add(power)

        apps_row = Adw.ExpanderRow(title="Twoje wymagające programy")
        entry = Adw.EntryRow(title="Dodaj program, na przykład blender",
                             show_apply_button=True)
        apps_row.add_row(entry)
        rows: list[Adw.ActionRow] = []
        apps = list(st["game_apps"])

        def show(new_apps: list[str]) -> None:
            nonlocal apps
            apps = list(new_apps)
            apps_row.set_subtitle(GLib.markup_escape_text(gamemode.apps_subtitle(apps)))
            for row in rows:
                apps_row.remove(row)
            rows.clear()
            for name in apps:
                row = Adw.ActionRow(title=name, use_markup=False)
                remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="Usuń z listy", css_classes=["flat"])
                remove.update_property([Gtk.AccessibleProperty.LABEL], [f"Usuń {name}"])
                remove.connect("clicked", lambda _b, n=name: change(gamemode.remove_app(apps, n)))
                row.add_suffix(remove)
                apps_row.add_row(row)
                rows.append(row)

        def change(new_apps: list[str]) -> None:
            def done(reply: dict) -> None:
                if reply.get("ok"):
                    show(reply["status"].get("game_apps", new_apps))
                else:
                    dialog.add_toast(Adw.Toast(title=GLib.markup_escape_text(
                        reply.get("error", "Nie udało się zapisać listy.")), timeout=6))
            self.conn.request({"cmd": "set_settings", "game_apps": new_apps}, done)

        def add(_entry) -> None:
            new_apps, error = gamemode.add_app(apps, entry.get_text())
            if error:
                entry.add_css_class("error")
                dialog.add_toast(Adw.Toast(title=GLib.markup_escape_text(error), timeout=6))
                return
            entry.remove_css_class("error")
            entry.set_text("")
            change(new_apps)

        entry.connect("apply", add)
        entry.connect("changed", lambda e: e.remove_css_class("error"))
        show(apps)
        group.add(apps_row)
        return group

    def _app_cooling_row(self, dialog: Adw.PreferencesDialog, st: dict, general,
                         general_row: Adw.ComboRow) -> Adw.ExpanderRow:
        """Cooling for chosen games: a choice per game, an entry and a few hints."""
        expander = Adw.ExpanderRow(title=gamemode.APP_COOLING_TITLE)
        entry = Adw.EntryRow(title="Dodaj grę, na przykład Cyberpunk2077",
                             show_apply_button=True)
        expander.add_row(entry)
        kinds = [value for value, _label in gamemode.APP_COOLING_CHOICES]
        labels = [label for _value, label in gamemode.APP_COOLING_CHOICES]
        rows: dict[str, Adw.ComboRow] = {}
        hints: list[Adw.ActionRow] = []
        chosen = dict(st["game_app_cooling"])
        recent: list[dict] = []
        quiet = False                 # set while the rows follow the service

        def subtitle() -> None:
            expander.set_subtitle(GLib.markup_escape_text(
                gamemode.app_cooling_subtitle(chosen, general())))

        def show(new: dict[str, str]) -> None:
            nonlocal chosen, quiet
            chosen = dict(new)
            subtitle()
            if list(rows) == list(chosen):
                # Same games: keep the rows, so the focus stays where it was.
                quiet = True
                for name, combo in rows.items():
                    combo.set_selected(kinds.index(chosen[name]))
                quiet = False
            else:
                for combo in rows.values():
                    expander.remove(combo)
                rows.clear()
                for name, kind in chosen.items():
                    combo = Adw.ComboRow(title=name, use_markup=False, use_subtitle=True,
                                         model=Gtk.StringList.new(labels),
                                         selected=kinds.index(kind))
                    combo.connect("notify::selected", lambda row, _p, n=name: quiet or change(
                        state.with_app_cooling(chosen, n, kinds[row.get_selected()])))
                    remove = Gtk.Button(icon_name="user-trash-symbolic",
                                        valign=Gtk.Align.CENTER, css_classes=["flat"],
                                        tooltip_text="Usuń osobne chłodzenie")
                    remove.update_property([Gtk.AccessibleProperty.LABEL],
                                           [f"Usuń osobne chłodzenie dla {name}"])
                    remove.connect("clicked", lambda _b, n=name: change(
                        state.with_app_cooling(chosen, n, None)))
                    combo.add_suffix(remove)
                    expander.add_row(combo)
                    rows[name] = combo
            show_hints()

        def show_hints() -> None:
            for hint in hints:
                expander.remove(hint)
            hints.clear()
            for name, why in gamemode.app_cooling_hints(st, recent, chosen, time.time()):
                hint = Adw.ActionRow(title=name, subtitle=why, use_markup=False)
                add = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER,
                                 css_classes=["flat"], tooltip_text="Ustaw osobne chłodzenie")
                add.update_property([Gtk.AccessibleProperty.LABEL],
                                    [f"Ustaw osobne chłodzenie dla {name}"])
                add.connect("clicked", lambda _b, n=name: add_game(n))
                hint.add_suffix(add)
                hint.set_activatable_widget(add)
                expander.add_row(hint)
                hints.append(hint)

        def change(new: dict[str, str]) -> None:
            nonlocal chosen
            # The next click builds on this one, even before the service answers.
            before, chosen = chosen, dict(new)

            def done(reply: dict) -> None:
                if reply.get("ok"):
                    show(reply["status"].get("game_app_cooling", new))
                else:
                    show(before)
                    dialog.add_toast(Adw.Toast(title=GLib.markup_escape_text(
                        reply.get("error", "Nie udało się zapisać chłodzenia dla gier.")),
                        timeout=6))
            self.conn.request({"cmd": "set_settings", "game_app_cooling": new}, done)

        def add_game(text: str) -> bool:
            new, error = gamemode.add_app_cooling(chosen, text, general())
            if error:
                dialog.add_toast(Adw.Toast(title=GLib.markup_escape_text(error), timeout=6))
                return False
            change(new)
            return True

        def on_apply(_entry) -> None:
            if add_game(entry.get_text()):
                entry.remove_css_class("error")
                entry.set_text("")
            else:
                entry.add_css_class("error")

        def got_sessions(reply: dict) -> None:
            if reply.get("ok"):
                recent[:] = reply.get("sessions") or []
                show_hints()

        entry.connect("apply", on_apply)
        entry.connect("changed", lambda e: e.remove_css_class("error"))
        general_row.connect("notify::selected", lambda *_: subtitle())
        show(chosen)
        self.conn.request({"cmd": "sessions"}, got_sessions)
        return expander

    def _on_background_toggled(self, row, _pspec) -> None:
        on = row.get_active()
        if on == autostart.is_enabled():
            return
        try:
            autostart.enable() if on else autostart.disable()
        except OSError as err:
            if self.window:
                self.window._toast(f"Nie udało się zapisać {autostart.autostart_file()}: "
                                   f"{err.strerror or err}")
            row.set_active(not on)

    def _show_shortcuts(self, *_):
        dialog = Adw.ShortcutsDialog()
        section = Adw.ShortcutsSection(title="Nawiew")
        for title, accel in (("Tryb Auto", "<Control>1"), ("Tryb Max", "<Control>2"),
                             ("Tryb Custom", "<Control>3"),
                             ("Włącz lub wyłącz CoolBoost", "<Control>b"),
                             ("Historia temperatur", "<Control>h"),
                             ("Ustawienia", "<Control>comma"),
                             ("Skróty klawiszowe", "<Control>question"),
                             ("Zamknij okno", "<Control>w"), ("Zakończ", "<Control>q")):
            section.add(Adw.ShortcutsItem.new(title, accel))
        dialog.add(section)
        charts = Adw.ShortcutsSection(title="Wykresy historii")
        for title, accel in (("Poprzedni albo następny krok (5 s)", "Left Right"),
                             ("O minutę wstecz albo naprzód", "<Shift>Left <Shift>Right"),
                             ("Początek albo koniec", "Home End"),
                             ("Schowaj kursor", "Escape")):
            charts.add(Adw.ShortcutsItem.new(title, accel))
        dialog.add(charts)
        dialog.present(self.window)

    def _show_about(self, *_):
        toolkit = (f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}."
                   f"{Gtk.get_micro_version()}, libadwaita {Adw.get_major_version()}."
                   f"{Adw.get_minor_version()}.{Adw.get_micro_version()}")
        status = self.window.status if self.window and self.conn.connected else None
        about = Adw.AboutDialog(
            website=PROJECT_URL,
            issue_url=ISSUE_URL,
            debug_info=diagnostics.report(status, toolkit),
            debug_info_filename="nawiew-diagnostyka.txt",
            application_name="Nawiew",
            application_icon=APP_ID,
            version=__version__,
            developer_name="Projekt Nawiew",
            comments=("Sterowanie wentylatorami laptopa Acer Nitro 5 AN515-45 w Linuksie: "
                      "tryby Auto, Max i Custom oraz CoolBoost.\n\n"
                      "Nieoficjalne narzędzie, niezwiązane z firmą Acer. Usługa działa także "
                      "po zamknięciu okna i pamięta ustawienia po restarcie."),
            license_type=Gtk.License.GPL_2_0,
        )
        about.present(self.window)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else [sys.argv[0], *argv]
    parser = new_parser("nawiew-gui", "Okno do sterowania wentylatorami.")
    parser.add_argument("--socket", default=protocol.DEFAULT_SOCKET, metavar="ŚCIEŻKA",
                        help=f"gniazdo usługi (domyślnie {protocol.DEFAULT_SOCKET})")
    parser.add_argument("--demo", action="store_true",
                        help="symulator zamiast prawdziwego sprzętu (podgląd bez instalacji)")
    parser.add_argument(autostart.BACKGROUND_FLAG, dest="background", action="store_true",
                        help="start bez okna, tylko z powiadomieniami (używa go autostart)")
    launch.add_options(parser)
    parser.add_argument("--version", action="version", version=f"nawiew-gui {__version__}",
                        help="pokaż wersję i zakończ")
    args, rest = parser.parse_known_args(argv[1:])
    logging.basicConfig(level=logging.WARNING)
    GLib.set_application_name("Nawiew")
    socket_path = start_demo_service() if args.demo else args.socket
    app = NawiewApp(socket_path, demo=args.demo)
    flag = [autostart.BACKGROUND_FLAG] if args.background else []
    return app.run([argv[0], *flag, *launch.to_argv(args), *rest])


if __name__ == "__main__":
    sys.exit(main())
