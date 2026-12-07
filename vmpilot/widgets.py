from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("SpiceClientGtk", "3.0")
gi.require_version("SpiceClientGLib", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gtk, Pango

ASSETS = Path(__file__).resolve().parent.parent / "assets"
language = "ru"


def tr(en, ru):
    return ru if language == "ru" else en


def style(w, *names):
    for name in names:
        w.get_style_context().add_class(name)
    return w


def box(vertical=False, gap=0, margin=0):
    return Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
        spacing=gap,
        margin=margin,
    )


def add(parent, item, grow=False, padding=0):
    parent.pack_start(item, grow, True, padding)
    return item


def text(s, cls="", wrap=False):
    w = Gtk.Label(label=s, xalign=0, wrap=wrap)
    if cls:
        style(w, cls)
    return w


def icon(name, size=18):
    return (
        Gtk.Image.new_from_icon_name(name + "-symbolic", Gtk.IconSize.BUTTON)
        if not size
        else Gtk.Image(icon_name=name + "-symbolic", pixel_size=size)
    )


def art(name, width):
    return Gtk.Image.new_from_pixbuf(
        GdkPixbuf.Pixbuf.new_from_file_at_scale(str(ASSETS / (name + ".svg")), width, -1, True)
    )


def button(label, fn, symbol=None, cls="", tip=None):
    w = Gtk.Button()
    if symbol:
        w.set_image(icon(symbol))
        w.set_always_show_image(True)
    if label:
        w.set_label(label)
    if cls:
        style(w, cls)
    if tip:
        w.set_tooltip_text(tip)
    w.connect("clicked", lambda *_: fn())
    return w


def short(s, length=30):
    w = text(s)
    w.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
    w.set_max_width_chars(length)
    w.set_tooltip_text(s)
    return w


def popup(parent, title, body="", question=False, *, confirm=None):
    d = Gtk.MessageDialog(
        transient_for=parent,
        modal=True,
        destroy_with_parent=True,
        message_type=Gtk.MessageType.QUESTION if question else Gtk.MessageType.ERROR,
        buttons=Gtk.ButtonsType.NONE,
        text=title,
    )
    if body:
        d.format_secondary_text(str(body)[:1800])
    if question:
        d.add_button(tr("Cancel", "Отмена"), Gtk.ResponseType.CANCEL)
    label = confirm or (tr("Continue", "Продолжить") if question else "OK")
    accept = d.add_button(label, Gtk.ResponseType.OK)
    if confirm:
        style(accept, "destructive-action")
        d.set_default_response(Gtk.ResponseType.CANCEL)
    ok = d.run() == Gtk.ResponseType.OK
    d.destroy()
    return ok


def choose(parent, title, directory=False, patterns=(), initial=""):
    mode = Gtk.FileChooserAction.SELECT_FOLDER if directory else Gtk.FileChooserAction.OPEN
    d = Gtk.FileChooserDialog(title=title, transient_for=parent, action=mode, modal=True)
    d.add_button(tr("Cancel", "Отмена"), Gtk.ResponseType.CANCEL)
    d.add_button(tr("Select", "Выбрать"), Gtk.ResponseType.OK)
    if initial and Path(initial).is_dir():
        d.set_current_folder(str(initial))
    if patterns:
        f = Gtk.FileFilter()
        f.set_name(", ".join(patterns))
        for pattern in patterns:
            f.add_pattern(pattern)
            f.add_pattern(pattern.upper())
        d.add_filter(f)
        f = Gtk.FileFilter()
        f.set_name(tr("All files", "Все файлы"))
        f.add_pattern("*")
        d.add_filter(f)
    path = d.get_filename() if d.run() == Gtk.ResponseType.OK else None
    d.destroy()
    return path


def dialog(parent, title, ok=None):
    d = Gtk.Dialog(title=title, transient_for=parent, modal=True, destroy_with_parent=True)
    d.add_button(tr("Cancel", "Отмена") if ok else tr("Close", "Закрыть"), Gtk.ResponseType.CANCEL)
    if ok:
        style(d.add_button(ok, Gtk.ResponseType.OK), "suggested-action")
        d.set_default_response(Gtk.ResponseType.OK)
    d.get_content_area().set_border_width(16)
    d.get_content_area().set_spacing(12)
    return d


def supports_gl():
    """SPICE GL needs DMA-BUF import. An X server without DRI3 cannot do it."""
    from .engine import render_node

    if not render_node():
        return False
    display = Gdk.Display.get_default()
    if not display:
        return False
    if "X11" not in display.__gtype__.name:
        return True
    import ctypes as c

    try:
        x = c.CDLL("libX11.so.6")
        x.XOpenDisplay.restype = c.c_void_p
        handle = x.XOpenDisplay(None)
        if not handle:
            return False
        try:
            data = [c.c_int() for _ in range(3)]
            return bool(x.XQueryExtension(c.c_void_p(handle), b"DRI3", *map(c.byref, data)))
        finally:
            x.XCloseDisplay(c.c_void_p(handle))
    except OSError:
        return False
