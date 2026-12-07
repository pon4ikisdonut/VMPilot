"""Opt-in desktop integration test. Run in a disposable display via xvfb-run."""

import os
import tempfile
import time
import unittest
from pathlib import Path


@unittest.skipUnless(os.getenv("VMPILOT_UI_TEST") == "1", "opt-in GTK integration")
class UITest(unittest.TestCase):
    def test_desktop(self):
        from vmpilot import widgets
        from vmpilot.app import ASSETS, Gdk, Gio, GLib, Gtk, Library, Window, engine

        def wait(predicate, timeout=7):
            stop = time.monotonic() + timeout
            while time.monotonic() < stop:
                while Gtk.events_pending():
                    Gtk.main_iteration_do(False)
                if predicate():
                    return
                time.sleep(0.02)
            self.fail("Timeout waiting for GTK/QEMU")

        def walk(w):
            yield w
            if isinstance(w, Gtk.Container):
                for child in w.get_children():
                    yield from walk(child)

        with tempfile.TemporaryDirectory() as tmp:
            library = Library(Path(tmp) / "library.json")
            app = Gtk.Application(
                application_id="io.github.pon4ikisdonut.VMPilotTest", flags=Gio.ApplicationFlags.NON_UNIQUE
            )
            app.register()
            Gtk.Settings.get_default().set_property("gtk-theme-name", "Adwaita")
            css = Gtk.CssProvider()
            css.load_from_path(str(ASSETS / "theme.css"))
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            win = Window(app, library)
            problems = []
            win.error = lambda e: problems.append(str(e))

            def fill():
                editor = next(
                    d for d in Gtk.Window.list_toplevels() if isinstance(d, Gtk.Dialog) and d.get_visible()
                )
                entries = [w for w in walk(editor) if type(w) is Gtk.Entry]
                for w in entries:
                    if w.get_placeholder_text():
                        w.set_text(tmp)
                first = editor.get_content_area().get_children()[0].get_nth_page(0)
                first.get_child_at(1, 0).set_text("Test Linux")
                hardware = editor.get_content_area().get_children()[0].get_nth_page(1)
                for w in walk(hardware):
                    if isinstance(w, Gtk.SpinButton) and w.get_value_as_int() == 4096:
                        w.set_value(512)
                    if isinstance(w, Gtk.CheckButton) and w.get_label() == "UEFI (OVMF)":
                        w.set_active(False)
                    if isinstance(w, Gtk.ComboBoxText):
                        if w.get_active_id() == "virtio-vga-gl":
                            w.set_active_id("virtio-vga")
                editor.response(Gtk.ResponseType.OK)
                return False

            try:
                GLib.timeout_add(200, fill)
                win.create()
                wait(lambda: bool(library.vms))
                vm = win.current()
                self.assertEqual(vm.folder, Path(tmp) / "Test Linux")
                win.language("en")
                self.assertEqual(widgets.language, "en")
                self.assertEqual(win.current(), vm)
                if os.getenv("VMPILOT_KVM_TEST") == "1":

                    def ready():
                        s = win.sessions.get(vm.uid)
                        return s and s[1] and s[1].get_property("ready")

                    win.start()
                    wait(ready)
                    win.control("stop")
                    wait(lambda: win.states[vm.uid] == "paused")
                    win.start()
                    wait(lambda: win.states[vm.uid] == "running")
                    win.close_tab()
                    win.open_tab(vm)
                    wait(ready)
                    win.control("quit")
                    wait(lambda: win.states[vm.uid] == "off")
                self.assertFalse(problems, problems)
            finally:
                for vm in library.vms.values():
                    if engine.status(vm) != "off":
                        engine.qmp(vm, "quit")
                win.destroy()
