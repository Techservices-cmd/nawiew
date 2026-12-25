"""History dialog: the last half hour of temperatures and fan speeds, drawn with GtkSnapshot."""

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import chart, gamemode  # noqa: E402
from .gauge import rgba  # noqa: E402

# Categorical slots 1 and 2 of the validated chart palette, light and dark steps.
SERIES = (
    ("cpu", "CPU", {False: "#257de0", True: "#338ced"}),
    ("gpu", "GPU", {False: "#f47230", True: "#e76624"}),
)
SURFACE = {False: "#ffffff", True: "#1d1d20"}      # var(--view-bg-color) behind the plot
GRID = {False: "#e7e7e7", True: "#303034"}
AXIS = {False: "#c2c2c2", True: "#4a4a50"}
# Failsafe periods: the reserved "critical" status red, faint enough to keep the lines on top.
BAND = {False: ("#e01b24", 0.12), True: ("#ff5f5f", 0.20)}
FAILSAFE_ON = "bezpiecznik włączony"
GAME_ON = "tryb gry"
LANE_WIDTH = 4                  # game mode periods: a bar in the margin above the plot
REFRESH_SECONDS = 5
DAY_REFRESH_SECONDS = 30        # the day moves on by a minute at a time
RANGES = (("recent", "30 minut"), ("day", "24 godziny"))
OLD_DAY_SERVICE = ("Usługa nie zbiera jeszcze historii z całej doby",
                   "Działa starsza wersja usługi. Uruchom ją ponownie: "
                   "sudo systemctl restart nawiew")


def _with_alpha(color: Gdk.RGBA, alpha: float) -> Gdk.RGBA:
    out = color.copy()
    out.alpha = color.alpha * alpha
    return out


def _circle(snapshot: Gtk.Snapshot, x: float, y: float, r: float, color: Gdk.RGBA) -> None:
    builder = Gsk.PathBuilder.new()
    builder.add_circle(Graphene.Point().init(x, y), r)
    snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING, color)


def band_color(dark: bool) -> Gdk.RGBA:
    color, alpha = BAND[dark]
    return _with_alpha(rgba(color), alpha)


def fmt_value(kind: str, value: float | None) -> str:
    if value is None:
        return "brak"
    return f"{round(value)}°C" if kind == "temp" else f"{chart.thousands(value)} obr./min"


class HistoryChart(Gtk.Widget):
    """Two lines (CPU, GPU) over the last half hour or day, one y axis, optional reference line.

    The pointer or the keyboard picks a step: arrows move by one step, Shift with an
    arrow by a minute (by an hour in the day), Home and End jump to the ends and Escape
    hides the crosshair.
    """

    __gtype_name__ = "NawiewHistoryChart"
    __gsignals__ = {"hover": (GObject.SignalFlags.RUN_FIRST, None, (int,))}

    LEFT = {"temp": 54, "rpm": 54}      # same left edge: both time axes line up
    RIGHT, TOP, BOTTOM = 44, 12, 30

    def __init__(self, kind: str, height: int):
        super().__init__(css_classes=["history-chart"], accessible_role=Gtk.AccessibleRole.IMG,
                         focusable=True, focus_on_click=True)
        self.kind = kind
        self.height = height
        self.data: dict[str, list] = {"cpu": [], "gpu": []}
        self.slots = 360
        self.step = 5
        self.peak = False                 # the day: highest value of each minute
        self.reference: tuple[float, str] | None = None
        self.flags: list = []
        self.games: list = []
        self.hover: int | None = None
        self.pointer_x: float | None = None   # x of a pointer that owns the crosshair
        self._pointer_at: tuple[int, int] | None = None  # last pointer spot in the window
        self.by_keyboard = False          # True while a key press emits "hover"
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: self.pointer_x is None and self.emit("hover", -1))
        self.add_controller(focus)

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 240, 600, -1, -1
        return self.height, self.height, -1, -1

    def set_data(self, data: dict[str, list], slots: int, step: float,
                 reference: tuple[float, str] | None = None, flags: list | None = None,
                 games: list | None = None, peak: bool = False) -> None:
        self.data, self.slots, self.step, self.reference = data, slots, step, reference
        self.peak = peak
        self.flags = flags or []
        self.games = games or []
        n = self._n()
        if self.hover is not None and self.hover >= n:     # fewer points after a restart
            self.hover = n - 1 if n else None
        self.queue_draw()

    def set_hover(self, index: int | None) -> None:
        if index != self.hover:
            self.hover = index
            self.queue_draw()

    def _n(self) -> int:
        return max(len(v) for v in self.data.values())

    def _box(self) -> chart.Box:
        left = self.LEFT[self.kind]
        return (left, self.TOP, max(1, self.get_width() - left - self.RIGHT),
                max(1, self.get_height() - self.TOP - self.BOTTOM))

    def _range(self) -> tuple[float, float, list[float]]:
        series = list(self.data.values())
        if self.kind == "temp":
            # 5 degrees above the failsafe line leave room for its label
            include = (self.reference[0] + 5,) if self.reference else ()
            return chart.axis(series, (10, 20, 50), 20, include=include)
        return chart.axis(series, (500, 1000, 2000, 5000), 1000, floor=0)

    def _time_marks(self, box: chart.Box) -> list[tuple[str, float, str]]:
        """(text, x, align) for the time axis; shorter words, then fewer, when narrow."""
        left, _top, width, _height = box
        marks = chart.time_marks(self.slots, self.step)
        xs = [left + width * (self.slots - 1 - ago / self.step) / max(1, self.slots - 1)
              for _long, _short, ago in marks]
        aligns = ["left"] + ["center"] * (len(marks) - 2) + ["right"]
        full = [list(zip([m[k] for m in marks], xs, aligns)) for k in (0, 1)]
        variants = full + [[marks[0], marks[-1]] for marks in full]
        for marks in variants:
            spans = []
            for text, x, align in marks:
                w = self._layout(text).get_pixel_size()[0]
                start = {"left": x, "center": x - w / 2, "right": x - w}[align]
                spans.append((start, start + w))
            if chart.spans_fit(spans, 12):
                return marks
        return variants[-1]

    def index_under_pointer(self) -> int | None:
        if self.pointer_x is None:
            return None
        return chart.index_at(self.pointer_x, self._n(), self.slots, self._box())

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        ok, point = self.compute_point(self.get_root(), Graphene.Point().init(x, y))
        at = (round(point.x), round(point.y)) if ok else None
        if self.pointer_x is None and at is not None and at == self._pointer_at:
            # GTK repeats the last pointer position after every relayout. The pointer
            # has not moved, so the crosshair stays where the keyboard put it.
            return
        self._pointer_at = at
        self.pointer_x = x
        index = self.index_under_pointer()
        self.emit("hover", -1 if index is None else index)

    def _on_leave(self, *_args) -> None:
        self.pointer_x = None
        self._pointer_at = None
        self.emit("hover", -1)

    def _on_key(self, _ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        n = self._n()
        if not n:
            return False
        if keyval == Gdk.KEY_Escape:
            if self.hover is None:
                return False              # let the dialog close
            target = -1
        elif keyval in (Gdk.KEY_Home, Gdk.KEY_KP_Home):
            target = 0
        elif keyval in (Gdk.KEY_End, Gdk.KEY_KP_End):
            target = n - 1
        elif keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left, Gdk.KEY_Right, Gdk.KEY_KP_Right):
            size = chart.jump(self.slots, self.step) if state & Gdk.ModifierType.SHIFT_MASK else 1
            sign = -1 if keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left) else 1
            target = chart.nudge(self.hover, n, sign * size)
        else:
            return False
        self.by_keyboard = True
        try:
            self.emit("hover", target)
        finally:
            self.by_keyboard = False
        return True

    def _layout(self, text: str, scale: float = 0.85) -> Pango.Layout:
        layout = self.create_pango_layout(text)
        desc = self.get_pango_context().get_font_description().copy()
        desc.set_size(int(desc.get_size() * scale))
        layout.set_font_description(desc)
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_font_features_new("tnum"))
        layout.set_attributes(attrs)
        return layout

    def _text(self, snapshot, text: str, x: float, y: float, color: Gdk.RGBA,
              align: str = "left", valign: str = "middle",
              knockout: Gdk.RGBA | None = None) -> tuple[float, float]:
        layout = self._layout(text)
        w, h = (v / Pango.SCALE for v in layout.get_size())
        x = {"left": x, "right": x - w, "center": x - w / 2}[align]
        x = min(max(0.0, x), self.get_width() - w)
        y = {"middle": y - h / 2, "top": y, "bottom": y - h}[valign]
        if knockout is not None:          # keeps the text legible over gridlines and data
            snapshot.append_color(knockout, Graphene.Rect().init(x - 4, y, w + 8, h))
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.append_layout(layout, color)
        snapshot.restore()
        return w, h

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        style = Adw.StyleManager.get_default()
        dark, strong = style.get_dark(), style.get_high_contrast()
        ink = self.get_color()
        ink2 = _with_alpha(ink, 0.72 if strong else 0.62)
        grid = rgba(AXIS[dark] if strong else GRID[dark])
        axis = rgba(AXIS[dark])
        surface = rgba(SURFACE[dark])
        box = left, top, width, height = self._box()
        lo, hi, tick_values = self._range()
        n = self._n()

        for value in tick_values:
            y = round(top + height * (1 - (value - lo) / (hi - lo)))
            color = axis if value == lo else grid
            snapshot.append_color(color, Graphene.Rect().init(left, y - 0.5, width, 1))
            label = f"{round(value)}" if self.kind == "temp" else chart.thousands(value)
            self._text(snapshot, label, left - 8, y, ink2, align="right")

        for text, x, align in self._time_marks(box):
            self._text(snapshot, text, x, top + height + 6, ink2, align=align, valign="top")

        if self.reference is not None and lo <= self.reference[0] <= hi:
            value, label = self.reference
            y = top + height * (1 - (value - lo) / (hi - lo))
            builder = Gsk.PathBuilder.new()
            builder.move_to(left, y)
            builder.line_to(left + width, y)
            stroke = Gsk.Stroke.new(1.5)
            stroke.set_dash([6, 4])
            snapshot.append_stroke(builder.to_path(), stroke, ink2)
            label_h = self._layout(label).get_pixel_size()[1]
            if y - label_h - 3 >= 0:
                self._text(snapshot, label, left + 8, y - 3, ink2, valign="bottom",
                           knockout=surface)
            else:
                self._text(snapshot, label, left + 8, y + 3, ink2, valign="top",
                           knockout=surface)

        # Failsafe periods over the grid and the reference label, under the lines.
        half = width / max(1, self.slots - 1) / 2
        for first, last in chart.episodes(self.flags[:n]):
            x0 = max(left, chart.x_of(first, n, self.slots, box) - half)
            x1 = min(left + width, chart.x_of(last, n, self.slots, box) + half)
            snapshot.append_color(band_color(dark), Graphene.Rect().init(x0, top, x1 - x0, height))

        # Game mode periods: a bar with round ends in the margin above the plot, so it
        # never hides a line or a failsafe band. A single step still gets a dot.
        lane_y = top - LANE_WIDTH / 2 - 5
        cap = LANE_WIDTH / 2
        for first, last in chart.episodes(self.games[:n]):
            x0 = max(left + cap, chart.x_of(first, n, self.slots, box) - half + cap)
            x1 = min(left + width - cap, chart.x_of(last, n, self.slots, box) + half - cap)
            if x1 - x0 < 1:
                _circle(snapshot, (x0 + x1) / 2, lane_y, cap, ink2)
                continue
            builder = Gsk.PathBuilder.new()
            builder.move_to(x0, lane_y)
            builder.line_to(x1, lane_y)
            lane = Gsk.Stroke.new(LANE_WIDTH)
            lane.set_line_cap(Gsk.LineCap.ROUND)
            snapshot.append_stroke(builder.to_path(), lane, ink2)

        ends: list[tuple[float, float, str]] = []
        for key, name, colors in SERIES:
            values = self.data.get(key) or []
            color = rgba(colors[dark])
            stroke = Gsk.Stroke.new(2)
            stroke.set_line_cap(Gsk.LineCap.ROUND)
            stroke.set_line_join(Gsk.LineJoin.ROUND)
            for run in chart.polylines(values, self.slots, lo, hi, box):
                if len(run) == 1:
                    _circle(snapshot, *run[0], 2.5, color)
                    continue
                builder = Gsk.PathBuilder.new()
                builder.move_to(*run[0])
                for x, y in run[1:]:
                    builder.line_to(x, y)
                snapshot.append_stroke(builder.to_path(), stroke, color)
            end = chart.point(values, len(values) - 1, self.slots, lo, hi, box)
            if end is not None:
                ends.append((*end, name))
                _circle(snapshot, *end, 6, surface)
                _circle(snapshot, *end, 4, color)

        label_h = self._layout("CPU").get_pixel_size()[1]
        if chart.labels_fit([y for _x, y, _name in ends], label_h):
            for x, y, name in ends:
                self._text(snapshot, name, x + 9, y, ink)

        if self.hover is not None and n:
            x = chart.x_of(self.hover, n, self.slots, box)
            snapshot.append_color(axis, Graphene.Rect().init(round(x) - 0.5, top, 1, height))
            for key, _name, colors in SERIES:
                p = chart.point(self.data.get(key) or [], self.hover, self.slots, lo, hi, box)
                if p is not None:
                    _circle(snapshot, *p, 6, surface)
                    _circle(snapshot, *p, 4, rgba(colors[dark]))


class LineKey(Gtk.Widget):
    """A short stroke in the series colour: the legend mirrors the line mark."""

    __gtype_name__ = "NawiewLineKey"

    def __init__(self, colors: dict[bool, str]):
        super().__init__(valign=Gtk.Align.CENTER)
        self.colors = colors

    def do_measure(self, orientation, for_size):
        size = 16 if orientation == Gtk.Orientation.HORIZONTAL else 4
        return size, size, -1, -1

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        color = rgba(self.colors[Adw.StyleManager.get_default().get_dark()])
        builder = Gsk.PathBuilder.new()
        builder.move_to(1.5, 2)
        builder.line_to(14.5, 2)
        stroke = Gsk.Stroke.new(3)
        stroke.set_line_cap(Gsk.LineCap.ROUND)
        snapshot.append_stroke(builder.to_path(), stroke, color)


class LaneKey(Gtk.Widget):
    """A short bar like the game mode periods above the plot."""

    __gtype_name__ = "NawiewLaneKey"

    def __init__(self):
        super().__init__(valign=Gtk.Align.CENTER)

    def do_measure(self, orientation, for_size):
        size = 16 if orientation == Gtk.Orientation.HORIZONTAL else LANE_WIDTH
        return size, size, -1, -1

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        strong = Adw.StyleManager.get_default().get_high_contrast()
        builder = Gsk.PathBuilder.new()
        builder.move_to(LANE_WIDTH / 2, LANE_WIDTH / 2)
        builder.line_to(16 - LANE_WIDTH / 2, LANE_WIDTH / 2)
        stroke = Gsk.Stroke.new(LANE_WIDTH)
        stroke.set_line_cap(Gsk.LineCap.ROUND)
        snapshot.append_stroke(builder.to_path(), stroke,
                               _with_alpha(self.get_color(), 0.72 if strong else 0.62))


class BandKey(Gtk.Widget):
    """A swatch in the colour of the failsafe periods."""

    __gtype_name__ = "NawiewBandKey"

    def __init__(self):
        super().__init__(valign=Gtk.Align.CENTER)

    def do_measure(self, orientation, for_size):
        return 14, 14, -1, -1

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        snapshot.append_color(rgba(SURFACE[dark]), Graphene.Rect().init(0, 0, 14, 14))
        snapshot.append_color(band_color(dark), Graphene.Rect().init(0, 0, 14, 14))


class Section(Gtk.Box):
    """Heading, legend with the value under the pointer, the chart and a summary."""

    def __init__(self, title: str, kind: str, height: int):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.kind = kind
        heading = Gtk.Label(label=title, xalign=0, hexpand=True, css_classes=["heading"])
        # Wrapping keeps a long "5 min temu, bezpiecznik włączony" from widening a narrow window,
        # which would move the lines under a resting pointer and make the crosshair jump.
        self.when = Gtk.Label(xalign=1, wrap=True, justify=Gtk.Justification.RIGHT,
                              css_classes=["dim-label", "numeric"])
        top_row = Gtk.Box(spacing=12)
        top_row.append(heading)
        top_row.append(self.when)
        legend = Adw.WrapBox(child_spacing=18, line_spacing=4)
        self.values: dict[str, Gtk.Label] = {}
        self.names = {key: name for key, name, _colors in SERIES}
        for key, name, colors in SERIES:
            item = Gtk.Box(spacing=6)
            item.append(LineKey(colors))
            label = Gtk.Label(css_classes=["numeric"])
            item.append(label)
            legend.append(item)
            self.values[key] = label
        self.band_key = Gtk.Box(spacing=6, visible=False)
        self.band_key.append(BandKey())
        self.band_key.append(Gtk.Label(label=FAILSAFE_ON))
        legend.append(self.band_key)
        self.game_key = Gtk.Box(spacing=6, visible=False)
        self.game_key.append(LaneKey())
        self.game_key.append(Gtk.Label(label=GAME_ON))
        legend.append(self.game_key)
        self.chart = HistoryChart(kind, height)
        self.summary = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label", "caption"])
        for w in (top_row, legend, self.chart, self.summary):
            self.append(w)
        self.chart.update_property([Gtk.AccessibleProperty.LABEL], [title])

    def show_point(self, index: int | None) -> None:
        data, step = self.chart.data, self.chart.step
        n = max(len(v) for v in data.values())
        if n == 0:
            return
        i = n - 1 if index is None else min(index, n - 1)
        for key, label in self.values.items():
            values = data.get(key) or []
            value = values[i] if i < len(values) else None
            label.set_label(f"{self.names[key]} {fmt_value(self.kind, value)}")
        marks = [chart.ago((n - 1 - i) * step)]
        for flags, name in ((self.chart.flags, FAILSAFE_ON), (self.chart.games, GAME_ON)):
            if i < len(flags) and flags[i] is True:
                marks.append(name)
        self.when.set_label(", ".join(marks))

    def readout(self) -> str:
        """What the legend shows now, for a screen reader: "20 min temu: CPU 80°C, GPU 70°C"."""
        return f"{self.when.get_label()}: " + ", ".join(l.get_label() for l in self.values.values())

    def update_summary(self) -> None:
        highs, means = [], []
        for key, name, _colors in SERIES:
            result = chart.stats(self.chart.data.get(key) or [])
            if result is None:
                continue
            _latest, high, mean = result
            highs.append(f"{name} {fmt_value(self.kind, high)}")
            means.append(f"{name} {fmt_value(self.kind, mean)}")
        # A mean of minute peaks would only look like an average: the day leaves it out.
        text = ""
        if highs:
            text = f"Najwyżej: {', '.join(highs)}."
            if not self.chart.peak:
                text += f" Średnio: {', '.join(means)}."
        flags, games, step = self.chart.flags, self.chart.games, self.chart.step
        self.band_key.set_visible(bool(chart.episodes(flags)))
        self.game_key.set_visible(bool(chart.episodes(games)))
        # The failsafe goes with the temperatures, game mode with the fans it speeds up.
        note = (chart.failsafe_summary(flags, step) if self.kind == "temp"
                else chart.game_summary(games, step))
        if note:
            text = f"{text} {note}".strip()
        self.summary.set_label(text)
        self.chart.update_property([Gtk.AccessibleProperty.DESCRIPTION], [text])


class HistoryDialog(Adw.Dialog):
    def __init__(self, connection):
        super().__init__(title="Historia", content_width=680, content_height=660)
        self.conn = connection
        self.snapshot: dict | None = None
        self.fetched_at = 0.0
        self.range = "recent"
        self._asked: dict[str, float] = {}    # range: when it was last asked for
        self._timer = 0

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.copy_button = Gtk.Button(icon_name="edit-copy-symbolic",
                                      tooltip_text="Skopiuj dane jako CSV", sensitive=False)
        self.copy_button.connect("clicked", self._copy)
        header.pack_start(self.copy_button)
        self.ranges = Adw.ToggleGroup(css_classes=["round"])
        for name, label in RANGES:
            self.ranges.add(Adw.Toggle(name=name, label=label))
        self.ranges.set_active_name(self.range)
        self.ranges.update_property([Gtk.AccessibleProperty.LABEL], ["Zakres historii"])
        self.ranges.connect("notify::active-name", self._on_range)
        header.set_title_widget(self.ranges)
        view.add_top_bar(header)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                       margin_top=12, margin_bottom=24, margin_start=18, margin_end=18)
        self.intro = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        self.temp = Section("Temperatura", "temp", 210)
        self.rpm = Section("Obroty wentylatorów", "rpm", 170)
        for section in (self.temp, self.rpm):
            section.chart.connect("hover", self._on_hover)
        charts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28)
        charts.append(self.temp)
        charts.append(self.rpm)

        self.message = Adw.StatusPage(icon_name="document-open-recent-symbolic")
        self.stack = Gtk.Stack(vhomogeneous=False)
        self.stack.add_named(charts, "charts")
        self.stack.add_named(self.message, "message")
        page.append(self.intro)
        page.append(self.stack)
        page.append(self._sessions_group())

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True, child=page)
        self.toasts = Adw.ToastOverlay(child=scroller)
        view.set_content(self.toasts)
        self.set_child(view)

        self._show_message("Wczytywanie historii", "")
        self.connect("closed", self._on_closed)
        self._refresh()
        self._timer = GLib.timeout_add_seconds(REFRESH_SECONDS, self._refresh)

    def _sessions_group(self) -> Adw.PreferencesGroup:
        """The last game mode sessions; hidden until there is one, as most people do not play."""
        self.sessions_group = Adw.PreferencesGroup(title=gamemode.SESSIONS_TITLE, visible=False)
        self.clear_button = Gtk.Button(label="Wyczyść", valign=Gtk.Align.CENTER,
                                       css_classes=["flat"])
        self.clear_button.connect("clicked", self._ask_clear)
        self.sessions_group.set_header_suffix(self.clear_button)
        self.session_rows: list[Adw.ActionRow] = []
        self._sessions_key = None
        self._current_row: Adw.ActionRow | None = None
        return self.sessions_group

    def _on_sessions(self, reply: dict) -> None:
        if not reply.get("ok") or "sessions" not in reply:
            self.sessions_group.set_visible(False)      # an older service, or no service
            return
        now = time.time()
        current, records = reply.get("current"), reply.get("sessions") or []
        key = (repr(records), current and (current["name"], current["start"]))
        if key != self._sessions_key:
            self._sessions_key = key
            for row in self.session_rows:
                self.sessions_group.remove(row)
            self.session_rows, self._current_row = [], None
            items = ([(current, True)] if current else []) + [(r, False) for r in records]
            for record, live in items:
                row = Adw.ActionRow(title=gamemode.session_title(record), use_markup=False)
                self.sessions_group.add(row)
                self.session_rows.append(row)
                if live:
                    self._current_row = row
                else:
                    row.set_subtitle(gamemode.session_detail(record, now))
        if current and self._current_row is not None:
            self._current_row.set_subtitle(gamemode.session_detail(current, now, current=True))
        keep, minutes = reply.get("keep", 10), round(reply.get("min_seconds", 120) / 60)
        self.sessions_group.set_description(
            f"Ostatnie {keep} sesji dłuższych niż {minutes} min, najnowsze na górze.")
        self.clear_button.set_sensitive(bool(records))
        self.sessions_group.set_visible(bool(current or records))

    def _ask_clear(self, _button) -> None:
        dialog = Adw.AlertDialog(
            heading="Wyczyścić sesje trybu gry?",
            body="Usługa zapomni nazwy programów, czasy i temperatury zapisanych sesji. "
                 "Trwająca gra trafi na listę po zakończeniu.")
        dialog.add_response("cancel", "Anuluj")
        dialog.add_response("clear", "Wyczyść")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_clear_response)
        dialog.present(self)

    def _on_clear_response(self, _dialog, response: str) -> None:
        if response != "clear":
            return

        def done(reply: dict) -> None:
            if reply.get("ok"):
                self.toasts.add_toast(Adw.Toast(title="Sesje trybu gry są wyczyszczone.",
                                                timeout=3))
                self._on_sessions(reply)
            else:
                self.toasts.add_toast(Adw.Toast(
                    title=reply.get("error") or "Usługa nie wyczyściła sesji.", timeout=5))

        self.conn.request({"cmd": "clear_sessions"}, done)

    def _on_closed(self, _dialog) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _refresh(self) -> bool:
        rng, now = self.range, time.monotonic()
        every = DAY_REFRESH_SECONDS if rng == "day" else 0
        if now - self._asked.get(rng, -every) >= every:
            self._asked[rng] = now
            # Without the field an older service still answers the half hour.
            request = {"cmd": "history", "range": "day"} if rng == "day" else {"cmd": "history"}
            self.conn.request(request, lambda reply: self._on_reply(reply, rng))
        self.conn.request({"cmd": "sessions"}, self._on_sessions)
        return GLib.SOURCE_CONTINUE

    def _on_range(self, *_args) -> None:
        name = self.ranges.get_active_name()
        if name not in dict(RANGES) or name == self.range:
            return
        self.range = name
        self._asked.pop(name, None)
        for section in (self.temp, self.rpm):
            section.chart.set_hover(None)
        self._refresh()

    def _show_message(self, title: str, text: str) -> None:
        self.message.set_title(title)
        self.message.set_description(text)
        self.intro.set_visible(False)
        self.stack.set_visible_child_name("message")
        self.copy_button.set_sensitive(False)

    def _on_reply(self, reply: dict, rng: str = "recent") -> None:
        if rng != self.range:
            return                        # asked for before the switch
        if not reply.get("ok"):
            error = reply.get("error", "")
            if "nieznane pola" in error:
                self._show_message(*OLD_DAY_SERVICE)
            elif "nieznane polecenie" in error:
                self._show_message(
                    "Usługa nie zbiera jeszcze historii",
                    "Działa starsza wersja usługi. Uruchom ją ponownie: "
                    "sudo systemctl restart nawiew")
            else:
                self._show_message("Brak historii", error or "Brak połączenia z usługą nawiew.")
            return
        snap = reply["history"]
        if not any(snap[f] for f in ("cpu_temp", "gpu_temp", "cpu_rpm", "gpu_rpm")):
            self._show_message("Usługa dopiero zaczęła zbierać dane",
                               "Pierwsze punkty pojawią się za kilka sekund.")
            return
        self.snapshot, self.fetched_at = snap, time.time()
        failsafe = (reply.get("status") or {}).get("failsafe_temp")
        reference = (failsafe, f"Bezpiecznik {failsafe}°C") if failsafe else None
        flags = snap.get("failsafe")           # absent from a 1.0.3 service
        games = snap.get("game")               # absent from a 1.0.6 service
        peak = bool(snap.get("peak"))
        self.temp.chart.set_data({"cpu": snap["cpu_temp"], "gpu": snap["gpu_temp"]},
                                 snap["slots"], snap["step"], reference, flags, games, peak)
        self.rpm.chart.set_data({"cpu": snap["cpu_rpm"], "gpu": snap["gpu_rpm"]},
                                snap["slots"], snap["step"], flags=flags, games=games, peak=peak)
        detail = ("najwyższe wartości z każdej minuty" if peak
                  else f"średnie z {snap['step']:g} sekund")
        intro = f"{chart.window_name(snap['slots'], snap['step'])}, {detail}."
        if snap["age"] < snap["slots"] * snap["step"]:
            intro += f" Usługa zbiera dane {chart.since(snap['age'])}."
        self.intro.set_label(intro)
        self.intro.set_visible(True)
        self.stack.set_visible_child_name("charts")
        self.copy_button.set_sensitive(True)
        # New points move the lines left: keep the crosshair under a resting pointer.
        pointed = [s.chart for s in (self.temp, self.rpm) if s.chart.pointer_x is not None]
        if pointed:
            index = pointed[0].index_under_pointer()
            for section in (self.temp, self.rpm):
                section.chart.set_hover(index)
        for section in (self.temp, self.rpm):
            section.update_summary()
            section.show_point(section.chart.hover)

    def _on_hover(self, source: HistoryChart, index: int) -> None:
        index = None if index < 0 else index
        for section in (self.temp, self.rpm):
            section.chart.set_hover(index)
            section.show_point(index)
        if source.by_keyboard:
            # The last input wins: a resting pointer takes over again only when it moves.
            for section in (self.temp, self.rpm):
                section.chart.pointer_x = None
            if index is not None:
                section = self.temp if source is self.temp.chart else self.rpm
                source.announce(section.readout(), Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _copy(self, _button) -> None:
        if self.snapshot is None:
            return
        stamp = "%Y-%m-%d %H:%M" if self.snapshot.get("peak") else "%H:%M:%S"
        text = chart.to_csv(self.snapshot, self.fetched_at,
                            lambda t: time.strftime(stamp, time.localtime(t)))
        self.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(text))
        rows = len(self.snapshot["cpu_temp"])
        word = chart.plural(rows, "wiersz", "wiersze", "wierszy")
        self.toasts.add_toast(Adw.Toast(title=f"Skopiowano {rows} {word} danych.", timeout=3))
