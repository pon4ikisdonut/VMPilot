"""Stretch the GTK 3 SPICE viewport, including its absolute input coordinates."""

import ctypes as C
from dataclasses import dataclass

from .widgets import Gtk
from gi.repository import GObject


@dataclass(frozen=True)
class Viewport:
    left: int
    top: int
    width: int
    height: int
    view_w: int
    view_h: int

    @classmethod
    def fit(cls, width, height, guest_w, guest_h):
        if min(width, height, guest_w, guest_h) <= 0:
            return None
        scale = min(width / guest_w, height / guest_h)
        w = max(1, round(guest_w * scale))
        h = max(1, round(guest_h * scale))
        if w == width and h == height:
            return None
        return cls((width - w) // 2, (height - h) // 2, w, h, width, height)

    def pointer(self, x, y):
        return self.left + x * self.width / self.view_w, self.top + y * self.height / self.view_h


# PyGObject's draw signal requires an optional pycairo bridge. Use the native
# GTK/Cairo ABI directly so existing installations need no additional packages.
def _bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


_ptr = C.c_void_p
_draw_type = C.CFUNCTYPE(C.c_int, _ptr, _ptr, _ptr)
_gtk = C.CDLL("libgtk-3.so.0")
_cairo = C.CDLL("libcairo.so.2")
_connect = _bind(
    C.CDLL("libgobject-2.0.so.0"),
    "g_signal_connect_data",
    C.c_ulong,
    _ptr,
    C.c_char_p,
    _draw_type,
    _ptr,
    _ptr,
    C.c_int,
)
_scale = _bind(_cairo, "cairo_scale", None, _ptr, C.c_double, C.c_double)
_translate = _bind(_cairo, "cairo_translate", None, _ptr, C.c_double, C.c_double)
_save = _bind(_cairo, "cairo_save", None, _ptr)
_restore = _bind(_cairo, "cairo_restore", None, _ptr)
_source_window = _bind(_gtk, "gdk_cairo_set_source_window", None, _ptr, _ptr, C.c_double, C.c_double)
_paint = _bind(_cairo, "cairo_paint", None, _ptr)
_propagate = _bind(_gtk, "gtk_container_propagate_draw", None, _ptr, _ptr, _ptr)


class Stretch:
    def __init__(self, screen, channel, gtk_session, enabled):
        self.screen = screen
        self.channel = channel
        self.gtk_session = gtk_session
        self.enabled = enabled
        self.native = None
        self.stack = screen.get_child()
        if not isinstance(self.stack, Gtk.Stack):
            return
        # The callback must live until its handler is disconnected.
        self.draw = _draw_type(self._draw)
        self.handler = _connect(hash(self.stack), b"draw", self.draw, None, None, 0)
        self.signals = [
            GObject.Object.connect(channel, "display-invalidate", self._invalidate),
            GObject.Object.connect_after(channel, "gl-draw", self._gl_frame),
        ]
        screen.connect("size-allocate", self._sync_window)
        screen.connect("notify::ready", self._sync_window)
        screen.connect("destroy", self._destroy)
        for name in ("motion-notify-event", "button-press-event", "button-release-event", "scroll-event"):
            screen.connect(name, self._pointer)

    def _destroy(self, *_):
        for handler in self.signals:
            if self.channel.handler_is_connected(handler):
                self.channel.handler_disconnect(handler)
        if self.stack.handler_is_connected(self.handler):
            self.stack.handler_disconnect(self.handler)
        self.draw = self.native = self.screen = self.stack = self.channel = self.gtk_session = None

    def dimensions(self):
        width, height = self.channel.props.width, self.channel.props.height
        if width and height:
            return width, height
        monitors = self.channel.props.monitors
        if monitors:
            return monitors[0].width, monitors[0].height
        return 0, 0

    def viewport(self):
        if not self.enabled or not isinstance(self.stack, Gtk.Stack):
            return None
        return Viewport.fit(
            self.stack.get_allocated_width(), self.stack.get_allocated_height(), *self.dimensions()
        )

    def _gl_frame(self, *_):
        self._sync_window()
        if self.native:
            self.stack.queue_draw()

    def _sync_window(self, *_):
        # On X11, SPICE draws its DMA-BUF directly to a native EGL window.
        # Redirect only while scaling, and composite the resulting pixmap.
        if not isinstance(self.stack, Gtk.Stack):
            return
        child = self.stack.get_visible_child()
        window = child.get_window() if isinstance(child, Gtk.DrawingArea) else None
        if (
            not window
            or not window.has_native()
            or "X11" not in window.__gtype__.name
            or not self.viewport()
            or self.channel.props.width
            or not window.get_display().supports_composite()
        ):
            window = None
        if self.native is window:
            return
        if self.native and not self.native.is_destroyed():
            self.native.set_composited(False)
        self.native = window
        if window:
            window.set_composited(True)
        self.stack.queue_draw()

    def _draw(self, widget, cr, _data):
        rect = self.viewport()
        child = self.stack.get_visible_child()
        if not rect or not isinstance(child, (Gtk.DrawingArea, Gtk.GLArea)):
            return 0
        _save(cr)
        try:
            _scale(cr, rect.view_w / rect.width, rect.view_h / rect.height)
            _translate(cr, -rect.left, -rect.top)
            if self.native:
                _source_window(cr, hash(self.native), 0, 0)
                _paint(cr)
            else:
                _propagate(widget, hash(child), cr)
        finally:
            _restore(cr)
        return 1

    def _invalidate(self, channel, x, y, width, height):
        # SPICE queues the letterboxed damage. Also invalidate its stretched
        # destination, including neighbouring pixels used for interpolation.
        rect = self.viewport()
        if rect and channel.props.width and channel.props.height:
            sx = rect.view_w / channel.props.width
            sy = rect.view_h / channel.props.height
            self.screen.queue_draw_area(
                int(x * sx) - 2, int(y * sy) - 2, int(width * sx) + 5, int(height * sy) + 5
            )

    def _pointer(self, _, event):
        rect = self.viewport()
        if rect and not self.gtk_session.props.pointer_grabbed:
            event.x, event.y = rect.pointer(event.x, event.y)
        return False

    def set_enabled(self, enabled):
        self.enabled = enabled
        self._sync_window()
        self.screen.queue_draw()
