"""Main window."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..controller import FAILSAFE_HYSTERESIS  # noqa: E402
from . import gamemode  # noqa: E402
from .alerts import failsafe_change, stall_change  # noqa: E402
from .connection import DaemonConnection  # noqa: E402
from .gauge import Gauge, Rotor  # noqa: E402
from .history_view import HistoryDialog  # noqa: E402

MODE_HINTS = {
    "auto": "Obroty dobiera firmware laptopa, tak jak po wyjęciu z pudełka.",
    "max": "Oba wentylatory pracują na 100%. Najlepsze chłodzenie i największy hałas.",
    "custom": "Stała moc każdego wentylatora, ustawiona przez Ciebie.",
}
ENGINE_NAMES = ["auto", "hardware", "software"]
SLIDER_SEND_DELAY_MS = 150


def fmt_rpm(rpm: int | None) -> str:
    if rpm is None:
        return "obroty: brak odczytu"
    return f"{rpm:,}".replace(",", "\u202f") + " obr./min"


class FanColumn(Gtk.Box):
    """Dial, name and fan speed for one chip."""

    def __init__(self, short: str, long: str):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        title = Gtk.Label(label=short, css_classes=["chip-name"])
        subtitle = Gtk.Label(label=long, css_classes=["dim-label", "caption"])
        self.gauge = Gauge(short)
        self.gauge.update_property([Gtk.AccessibleProperty.DESCRIPTION], [long])
        self.rotor = Rotor()
        self.rpm = Gtk.Label(css_classes=["rpm", "numeric"])
        self.extra = Gtk.Label(css_classes=["dim-label", "caption"], visible=False)
        rpm_row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        rpm_row.append(self.rotor)
        rpm_row.append(self.rpm)
        for w in (title, subtitle, self.gauge, rpm_row, self.extra):
            self.append(w)

    def update(self, fan: dict, extra: str | None) -> None:
        self.gauge.set_temperature(fan.get("temp"))
        self.rotor.set_rpm(fan.get("rpm"))
        self.rpm.set_label(fmt_rpm(fan.get("rpm")))
        self.extra.set_visible(bool(extra))
        if extra:
            self.extra.set_label(extra)


class NawiewWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, connection: DaemonConnection):
        super().__init__(application=app, title="Nawiew")
        # Custom, the tallest mode, needs about 668 px at this width; Auto 589, Max 535.
        self.set_default_size(720, 680)
        self.set_size_request(360, 480)
        self.conn = connection
        self.status: dict | None = None
        self._updating = False
        self._pending_mode: str | None = None
        self._pending_custom = False
        self._pending_boost: bool | None = None
        self._slider_source = 0
        self._history: HistoryDialog | None = None

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("Ustawienia", "app.preferences")
        menu.append("Skróty klawiszowe", "app.shortcuts")
        menu.append("O aplikacji Nawiew", "app.about")
        menu.append("Zakończ", "app.quit")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Menu główne", primary=True))
        header.pack_end(Gtk.Button(icon_name="document-open-recent-symbolic",
                                   tooltip_text="Historia temperatur (Ctrl+H)",
                                   action_name="win.history"))
        view.add_top_bar(header)

        self.offline_banner = Adw.Banner(button_label="Połącz ponownie")
        self.offline_banner.connect("button-clicked", lambda *_: self.conn.reconnect_now())
        self.alert_banner = Adw.Banner()
        view.add_top_bar(self.offline_banner)
        view.add_top_bar(self.alert_banner)

        view.set_content(self._build_content())
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        # Narrow windows: dials shrink and move closer together.
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 540sp"))
        bp.add_setter(self.dials, "spacing", 12)
        self.add_breakpoint(bp)

        self._install_actions()
        # The connection outlives the window: drop our handlers when it goes.
        self._conn_handlers = [
            self.conn.connect("status", self._on_status),
            self.conn.connect("state-changed", self._on_state_changed),
        ]
        self.connect("destroy", self._on_destroy)
        self.connect("close-request", self._on_close_request)
        self._set_sensitive(False)
        if self.conn.connected:
            self._on_state_changed(self.conn, True, "")

    # ----- layout ---------------------------------------------------------

    def _build_content(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                       margin_top=18, margin_bottom=24, margin_start=18, margin_end=18)

        self.dials = Gtk.Box(spacing=48, halign=Gtk.Align.FILL, homogeneous=True)
        self.cpu = FanColumn("CPU", "procesor")
        self.gpu = FanColumn("GPU", "karta graficzna")
        self.dials.append(self.cpu)
        self.dials.append(self.gpu)
        page.append(self.dials)

        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        heading = Gtk.Label(label="Tryb wentylatorów", xalign=0, css_classes=["heading"])
        self.modes = Adw.ToggleGroup(css_classes=["round"], homogeneous=True)
        for name, label, accel in (("auto", "Auto", "Ctrl+1"), ("max", "Max", "Ctrl+2"),
                                   ("custom", "Custom", "Ctrl+3")):
            self.modes.add(Adw.Toggle(name=name, label=label, tooltip=f"Tryb {label} ({accel})"))
        self.modes.update_property([Gtk.AccessibleProperty.LABEL], ["Tryb wentylatorów"])
        self.modes.connect("notify::active-name", self._on_mode_toggled)
        self.mode_hint = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        heading.set_mnemonic_widget(self.modes)
        controls.append(heading)
        controls.append(self.modes)
        controls.append(self.mode_hint)

        # Game mode: shown only while a game or a demanding program runs.
        self.game_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        game_box = Gtk.Box(spacing=10)
        game_box.append(Gtk.Image(icon_name="input-gaming-symbolic", valign=Gtk.Align.START,
                                  margin_top=1))
        game_box.append(self.game_label)
        self.game_revealer = Gtk.Revealer(child=game_box,
                                          transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        controls.append(self.game_revealer)

        # Auto: CoolBoost
        boost_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.boost_row = Adw.SwitchRow(
            title="CoolBoost",
            subtitle="Gdy temperatura rośnie, podnosi obroty z wyprzedzeniem.")
        self.boost_row.connect("notify::active", self._on_boost_toggled)
        boost_list.append(self.boost_row)
        self.boost_revealer = Gtk.Revealer(child=boost_list,
                                           transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)

        # Custom: two sliders
        custom_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                  css_classes=["boxed-list"])
        self.sliders = {}
        for fan, title in (("cpu", "Wentylator CPU"), ("gpu", "Wentylator GPU")):
            row = Adw.ActionRow(title=title, activatable=False)
            value = Gtk.Label(css_classes=["numeric", "slider-value"], width_chars=4, xalign=1)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
            scale.set_draw_value(False)
            scale.set_hexpand(True)
            scale.set_size_request(160, -1)
            scale.set_valign(Gtk.Align.CENTER)
            scale.update_property([Gtk.AccessibleProperty.LABEL], [f"Moc: {title}"])
            for mark in (0, 50, 100):
                scale.add_mark(mark, Gtk.PositionType.BOTTOM, None)
            scale.connect("value-changed", self._on_slider_changed, fan, value)
            row.add_suffix(scale)
            row.add_suffix(value)
            custom_list.append(row)
            self.sliders[fan] = (scale, value)
        custom_note = Gtk.Label(
            xalign=0, wrap=True, css_classes=["dim-label", "caption"],
            label="Powyżej progu bezpiecznika wentylatory i tak przejdą na maksimum.")
        custom_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        custom_box.append(custom_list)
        custom_box.append(custom_note)
        self.custom_revealer = Gtk.Revealer(child=custom_box,
                                            transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)

        controls.append(self.boost_revealer)
        controls.append(self.custom_revealer)
        page.append(controls)

        # Quiet facts at the bottom.
        self.facts = Gtk.Box(spacing=18, css_classes=["facts"])
        self.case_temp = Gtk.Label(css_classes=["dim-label", "caption", "numeric"])
        self.failsafe_info = Gtk.Label(css_classes=["dim-label", "caption"])
        self.driver_info = Gtk.Label(css_classes=["dim-label", "caption"], hexpand=True,
                                     xalign=1, ellipsize=3, wrap=False)
        for w in (self.case_temp, self.failsafe_info, self.driver_info):
            self.facts.append(w)
        page.append(self.facts)

        clamp = Adw.Clamp(maximum_size=760, tightening_threshold=560, child=page)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp,
                                      propagate_natural_height=True)
        return scroller

    # ----- actions --------------------------------------------------------

    def _install_actions(self) -> None:
        mode = Gio.SimpleAction.new("mode", GLib.VariantType.new("s"))
        mode.connect("activate", lambda _a, v: self.modes.set_active_name(v.get_string()))
        self.add_action(mode)
        boost = Gio.SimpleAction.new("coolboost", None)
        boost.connect("activate", self._toggle_boost_action)
        self.add_action(boost)
        history = Gio.SimpleAction.new("history", None)
        history.connect("activate", self._show_history)
        self.add_action(history)

    def _show_history(self, *_):
        if self._history is not None:
            return
        self._history = HistoryDialog(self.conn)
        self._history.connect("closed", lambda *_: setattr(self, "_history", None))
        self._history.present(self)

    def _toggle_boost_action(self, *_):
        if self.boost_row.get_sensitive() and self.modes.get_active_name() == "auto":
            self.boost_row.set_active(not self.boost_row.get_active())

    def _on_close_request(self, _window) -> bool:
        if self.get_application().keep_in_background():
            self.set_visible(False)       # keeps watching the failsafe, hidden
            return True
        return False

    def _on_destroy(self, _window) -> None:
        for handler in self._conn_handlers:
            self.conn.disconnect(handler)
        self._conn_handlers = []
        if self._slider_source:
            GLib.source_remove(self._slider_source)
            self._slider_source = 0

    # ----- user input -----------------------------------------------------

    def _on_mode_toggled(self, group, _pspec) -> None:
        name = group.get_active_name()
        self._show_mode(name)
        if self._updating or name is None:
            return
        self._pending_mode = name
        self.conn.request({"cmd": "set_mode", "mode": name}, self._after_mode)

    def _after_mode(self, reply: dict) -> None:
        self._pending_mode = None
        if not reply.get("ok"):
            self._toast(reply.get("error", "Nie udało się zmienić trybu."))
            if self.status:
                self._apply_status(self.status)

    def _on_boost_toggled(self, row, _pspec) -> None:
        if self._updating:
            return
        on = row.get_active()
        self._pending_boost = on

        def done(reply: dict) -> None:
            if self._pending_boost == on:
                self._pending_boost = None
            self._after_simple(reply, "Nie udało się przełączyć CoolBoost.")

        self.conn.request({"cmd": "set_coolboost", "on": on}, done)

    def _on_slider_changed(self, scale, fan: str, label: Gtk.Label) -> None:
        value = scale.get_value()
        snapped = min(100, max(0, round(value / 5) * 5))
        if abs(snapped - value) > 0.01:
            scale.set_value(snapped)      # re-enters this handler with the snapped value
            return
        label.set_label(f"{snapped}%")
        if self._updating:
            return
        self._pending_custom = True
        if self._slider_source:
            GLib.source_remove(self._slider_source)
        self._slider_source = GLib.timeout_add(SLIDER_SEND_DELAY_MS, self._send_custom)

    def _send_custom(self) -> bool:
        self._slider_source = 0
        cpu = round(self.sliders["cpu"][0].get_value())
        gpu = round(self.sliders["gpu"][0].get_value())

        def done(reply: dict) -> None:
            if not self._slider_source:
                self._pending_custom = False
            self._after_simple(reply, "Nie udało się ustawić mocy wentylatorów.")

        self.conn.request({"cmd": "set_custom", "cpu": cpu, "gpu": gpu}, done)
        return GLib.SOURCE_REMOVE

    def _after_simple(self, reply: dict, fallback: str) -> None:
        if not reply.get("ok"):
            self._toast(reply.get("error", fallback))
            if self.status:
                self._apply_status(self.status)

    def _toast(self, text: str) -> None:
        toast = Adw.Toast(title=GLib.markup_escape_text(text), timeout=6)
        self.toasts.add_toast(toast)

    # ----- service updates ------------------------------------------------

    def _on_state_changed(self, _conn, connected: bool, reason: str) -> None:
        if connected:
            self.offline_banner.set_revealed(False)
        else:
            self.offline_banner.set_title(
                f"{reason} Sprawdź: systemctl status nawiew" if reason else "Brak połączenia.")
            self.offline_banner.set_revealed(True)
            self.alert_banner.set_revealed(False)
        self._set_sensitive(connected)

    def _set_sensitive(self, on: bool) -> None:
        for w in (self.modes, self.boost_row, *[s for s, _ in self.sliders.values()]):
            w.set_sensitive(on)

    def _show_mode(self, name: str | None) -> None:
        st = self.status
        if st and st.get("failsafe_active"):
            self.mode_hint.set_label(
                f"Bezpiecznik: ponad {st['failsafe_temp']}°C, wentylatory na maksimum "
                f"do spadku poniżej {st['failsafe_temp'] - FAILSAFE_HYSTERESIS}°C.")
            self.mode_hint.add_css_class("failsafe-text")
            self.mode_hint.remove_css_class("dim-label")
        elif name == "auto" and st and st.get("coolboost_active_engine") == "software":
            self.mode_hint.set_label(
                "Auto z CoolBoost: obroty dobiera Nawiew, szybciej niż firmware.")
            self.mode_hint.remove_css_class("failsafe-text")
            self.mode_hint.add_css_class("dim-label")
        else:
            self.mode_hint.set_label(MODE_HINTS.get(name, ""))
            self.mode_hint.remove_css_class("failsafe-text")
            self.mode_hint.add_css_class("dim-label")
        self.boost_revealer.set_reveal_child(name == "auto")
        self.custom_revealer.set_reveal_child(name == "custom")

    def _on_status(self, _conn, status: dict) -> None:
        change = failsafe_change(self.status, status)
        stall = stall_change(self.status, status)
        self.status = status
        self._apply_status(status)
        if change:
            self.get_application().notify_failsafe(change, status)
        if stall:
            self.get_application().notify_stall(stall, status)

    def _apply_status(self, st: dict) -> None:
        self._updating = True
        try:
            if self._pending_mode is None and self.modes.get_active_name() != st["mode"]:
                self.modes.set_active_name(st["mode"])
            self._show_mode(self.modes.get_active_name())
            if self._pending_boost is None and self.boost_row.get_active() != st["coolboost"]:
                self.boost_row.set_active(st["coolboost"])
            if not self._pending_custom:
                for fan in ("cpu", "gpu"):
                    scale, label = self.sliders[fan]
                    if round(scale.get_value()) != st["custom"][fan]:
                        scale.set_value(st["custom"][fan])
                    label.set_label(f"{st['custom'][fan]}%")
        finally:
            self._updating = False

        engine = st.get("coolboost_active_engine")
        if engine == "hardware":
            boost_sub = "Działa w firmware laptopa. Gdy temperatura rośnie, obroty idą w górę wcześniej."
        elif engine == "software":
            boost_sub = ("Nawiew co sekundę dobiera obroty do temperatury i jej trendu: "
                         f"CPU {st['cpu'].get('target', '?')}%, GPU {st['gpu'].get('target', '?')}%.")
        else:
            boost_sub = "Gdy temperatura rośnie, podnosi obroty z wyprzedzeniem."
        note = gamemode.boost_note(st)
        if note:
            boost_sub = note + (f" Obroty: CPU {st['cpu'].get('target', '?')}%, "
                                f"GPU {st['gpu'].get('target', '?')}%."
                                if engine == "software" else "")
        self.boost_row.set_subtitle(boost_sub)

        game_text = gamemode.summary(st)
        if game_text:
            self.game_label.set_label(game_text)
        self.game_revealer.set_reveal_child(game_text is not None)

        def extra(fan: str) -> str | None:
            if st["failsafe_active"]:
                return "bezpiecznik: 100%"
            if st["mode"] == "custom":
                return f"ustawiona moc {st['custom'][fan]}%"
            if engine == "software" and st[fan].get("target") is not None:
                return f"CoolBoost: {st[fan]['target']}%"
            if st["mode"] == "max":
                return "moc 100%"
            return None

        self.cpu.update(st["cpu"], extra("cpu"))
        self.gpu.update(st["gpu"], extra("gpu"))

        case = st.get("sys_temp")
        self.case_temp.set_label(f"Obudowa {round(case)}°C" if case is not None else "")
        self.case_temp.set_visible(case is not None)
        self.failsafe_info.set_label(f"Bezpiecznik {st['failsafe_temp']}°C")
        self.driver_info.set_label(f"Sterownik: {st.get('backend_label') or 'brak'}")
        self.driver_info.set_tooltip_text(st.get("backend_label") or None)

        if st.get("error"):
            self.alert_banner.set_title(GLib.markup_escape_text(st["error"]))
            self.alert_banner.set_revealed(True)
        else:
            self.alert_banner.set_revealed(False)

        has_backend = st.get("backend") is not None
        self._set_sensitive(self.conn.connected and has_backend)
