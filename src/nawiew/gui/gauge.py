"""Temperature dial and the fan rotor glyph, drawn with GtkSnapshot (no Cairo)."""

import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

TEMP_MIN = 30.0
TEMP_MAX = 100.0
SWEEP_DEG = 270.0
START_DEG = 135.0          # the dial opens at the bottom

# (upper bound degC, light theme, dark theme)
HEAT = (
    (60.0, "#1f7ea1", "#5bb6d4"),
    (80.0, "#a96d04", "#e5a93a"),
    (999.0, "#c02b1a", "#f0604c"),
)
TRACK = {False: "#dcdfe4", True: "#3b3e44"}


def rgba(spec: str, alpha: float = 1.0) -> Gdk.RGBA:
    color = Gdk.RGBA()
    color.parse(spec)
    color.alpha = alpha
    return color


def heat_color(temp: float, dark: bool) -> str:
    for limit, light, dark_spec in HEAT:
        if temp < limit:
            return dark_spec if dark else light
    return HEAT[-1][2] if dark else HEAT[-1][1]


def heat_word(temp: float) -> str:
    if temp < 60:
        return "chłodno"
    if temp < 80:
        return "ciepło"
    return "gorąco"


def _is_dark() -> bool:
    return Adw.StyleManager.get_default().get_dark()


def _point(cx: float, cy: float, r: float, deg: float) -> tuple[float, float]:
    a = math.radians(deg)
    return cx + r * math.cos(a), cy + r * math.sin(a)


def arc_path(cx: float, cy: float, r: float, start_deg: float, sweep_deg: float) -> Gsk.Path:
    builder = Gsk.PathBuilder.new()
    x0, y0 = _point(cx, cy, r, start_deg)
    builder.move_to(x0, y0)
    # Split into two halves so no single SVG arc is ambiguous.
    half = sweep_deg / 2
    for i in (1, 2):
        x, y = _point(cx, cy, r, start_deg + half * i)
        builder.svg_arc_to(r, r, 0, half > 180, True, x, y)
    return builder.to_path()


def _snapshot_layout(snapshot: Gtk.Snapshot, layout: Pango.Layout, x: float, y: float,
                     color: Gdk.RGBA) -> None:
    snapshot.save()
    snapshot.translate(Graphene.Point().init(x, y))
    snapshot.append_layout(layout, color)
    snapshot.restore()


class Gauge(Gtk.Widget):
    """A 270 degree dial showing one temperature in large type."""

    WIDTH = 188
    HEIGHT = 176

    def __init__(self, name: str):
        super().__init__(accessible_role=Gtk.AccessibleRole.METER)
        self.name = name
        self.temp: float | None = None
        self._shown: float | None = None      # value currently on screen
        self._anim: Adw.TimedAnimation | None = None
        self.update_property(
            [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.VALUE_MIN,
             Gtk.AccessibleProperty.VALUE_MAX],
            [f"Temperatura {name}", TEMP_MIN, TEMP_MAX])
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    MIN_WIDTH = 128

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, orientation, for_size):
        # Constant height; the width may shrink and the dial scales down with it.
        if orientation == Gtk.Orientation.HORIZONTAL:
            return self.MIN_WIDTH, self.WIDTH, -1, -1
        return self.HEIGHT, self.HEIGHT, -1, -1

    def set_temperature(self, temp: float | None) -> None:
        if temp == self.temp:
            return
        old = self._shown
        self.temp = temp
        if temp is None:
            self.update_property([Gtk.AccessibleProperty.VALUE_TEXT],
                                 [f"{self.name}: brak odczytu temperatury"])
            self._shown = None
            self.queue_draw()
            return
        self.update_property(
            [Gtk.AccessibleProperty.VALUE_NOW, Gtk.AccessibleProperty.VALUE_TEXT],
            [min(max(temp, TEMP_MIN), TEMP_MAX),
             f"{round(temp)} stopni Celsjusza, {heat_word(temp)}"])
        if old is None:
            self._shown = temp
            self.queue_draw()
            return
        # Start from the value on screen, so a new reading never jumps.
        if self._anim is not None:
            self._anim.pause()
        target = Adw.CallbackAnimationTarget.new(self._on_anim)
        self._anim = Adw.TimedAnimation.new(self, old, temp, 600, target)
        self._anim.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self._anim.play()

    def _on_anim(self, value: float) -> None:
        self._shown = value
        self.queue_draw()

    def _layout(self, text: str, px: float, weight: Pango.Weight,
                tracking_em: float = 0.0) -> Pango.Layout:
        layout = self.create_pango_layout(text)
        desc = self.get_pango_context().get_font_description().copy()
        desc.set_absolute_size(px * Pango.SCALE)
        desc.set_weight(weight)
        layout.set_font_description(desc)
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_font_features_new("tnum"))
        if tracking_em:
            attrs.insert(Pango.attr_letter_spacing_new(int(tracking_em * px * Pango.SCALE)))
        layout.set_attributes(attrs)
        return layout

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        width, height = self.get_width(), self.get_height()
        dark = _is_dark()
        fg = self.get_color()
        dim = Gdk.RGBA()
        dim.red, dim.green, dim.blue, dim.alpha = fg.red, fg.green, fg.blue, fg.alpha * 0.72

        size = min(width, height / 0.94)
        line = max(8.0, size * 0.075)
        radius = size / 2 - line / 2 - 2
        top = (height - size * 0.94) / 2          # centre the dial when it shrinks
        cx, cy = width / 2, top + radius + line / 2 + 2

        stroke = Gsk.Stroke.new(line)
        stroke.set_line_cap(Gsk.LineCap.ROUND)
        snapshot.append_stroke(arc_path(cx, cy, radius, START_DEG, SWEEP_DEG), stroke,
                               rgba(TRACK[dark]))

        value = self._shown
        if value is None:
            missing = self._layout("brak odczytu", size * 0.085, Pango.Weight.NORMAL)
            mw, mh = missing.get_pixel_size()
            _snapshot_layout(snapshot, missing, cx - mw / 2, cy - mh / 2, dim)
            return

        frac = (min(max(value, TEMP_MIN), TEMP_MAX) - TEMP_MIN) / (TEMP_MAX - TEMP_MIN)
        snapshot.append_stroke(
            arc_path(cx, cy, radius, START_DEG, max(frac, 0.005) * SWEEP_DEG), stroke,
            rgba(heat_color(value, dark)))

        # Large number with a smaller unit, centred as one block.
        big = self._layout(f"{round(value)}", size * 0.30, Pango.Weight.BOLD, -0.03)
        unit = self._layout("°C", size * 0.105, Pango.Weight.MEDIUM)
        bw, bh = big.get_pixel_size()
        uw, _ = unit.get_pixel_size()
        x = cx - (bw + uw + 2) / 2
        y = cy - bh / 2 - size * 0.02
        _snapshot_layout(snapshot, big, x, y, fg)
        baseline = y + big.get_baseline() / Pango.SCALE
        _snapshot_layout(snapshot, unit, x + bw + 2,
                         baseline - unit.get_baseline() / Pango.SCALE, fg)

        small = self._layout(heat_word(value), size * 0.075, Pango.Weight.NORMAL)
        sw, _ = small.get_pixel_size()
        _snapshot_layout(snapshot, small, cx - sw / 2, y + bh + size * 0.01, dim)


class Rotor(Gtk.Widget):
    """Three-blade fan glyph that turns in step with the real fan speed."""

    SIZE = 18

    def __init__(self):
        super().__init__(accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.set_valign(Gtk.Align.CENTER)
        self.rpm = 0
        self.angle = 0.0
        self._last_frame: int | None = None
        self._tick_id = 0
        Gtk.Settings.get_default().connect("notify::gtk-enable-animations",
                                           lambda *_: self._update_ticking())
        self.connect("map", lambda *_: self._update_ticking())
        self.connect("unmap", lambda *_: self._update_ticking())

    def do_measure(self, orientation, for_size):
        return self.SIZE, self.SIZE, -1, -1

    def set_rpm(self, rpm: int | None) -> None:
        self.rpm = rpm or 0
        self._update_ticking()

    def _update_ticking(self) -> None:
        animations = Gtk.Settings.get_default().get_property("gtk-enable-animations")
        want = self.get_mapped() and self.rpm > 0 and animations
        if want and not self._tick_id:
            self._last_frame = None
            self._tick_id = self.add_tick_callback(self._on_tick)
        elif not want and self._tick_id:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = 0

    def _on_tick(self, widget, clock) -> bool:
        now = clock.get_frame_time()
        if self._last_frame is not None:
            dt = (now - self._last_frame) / 1_000_000
            # 2000 RPM turns the glyph 90 degrees per second: readable, never a blur.
            self.angle = (self.angle + self.rpm * 0.045 * dt) % 360.0
            self.queue_draw()
        self._last_frame = now
        return GLib.SOURCE_CONTINUE

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        fg = self.get_color()
        color = Gdk.RGBA()
        color.red, color.green, color.blue, color.alpha = fg.red, fg.green, fg.blue, fg.alpha * 0.8
        w, h = self.get_width(), self.get_height()
        r = min(w, h) / 2
        builder = Gsk.PathBuilder.new()
        for i in range(3):
            a = math.radians(i * 120.0)
            ca, sa = math.cos(a), math.sin(a)

            def rot(x: float, y: float) -> tuple[float, float]:
                return x * ca - y * sa, x * sa + y * ca

            builder.move_to(0, 0)
            builder.cubic_to(*rot(r * 0.15, -r * 0.55), *rot(r * 0.75, -r * 0.95),
                             *rot(r * 0.95, -r * 0.35))
            builder.cubic_to(*rot(r * 0.6, -r * 0.2), *rot(r * 0.3, -r * 0.1), 0, 0)
            builder.close()
        builder.add_circle(Graphene.Point().init(0, 0), r * 0.2)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(w / 2, h / 2))
        snapshot.rotate(self.angle)
        snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING, color)
        snapshot.restore()
