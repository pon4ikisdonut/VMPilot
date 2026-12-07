"""Opt-in desktop integration test. Run in a disposable display via xvfb-run."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace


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

                    # Trigger a real one-shot ENOSPC in QEMU without filling a host volume.
                    from vmpilot.model import image

                    vm.disk_bus = "sata"
                    vm.save()
                    # Write a sector, fill VGA mode 13h with cyan, then echo BIOS
                    # keyboard input to QEMU's debug port without any guest tools.
                    boot = bytes.fromhex(
                        "31 c0 8e c0 bb 00 7c b8 01 03 b9 02 00 b6 00 cd 13 "
                        "b8 13 00 cd 10 b8 00 a0 8e c0 31 ff b9 00 fa b0 03 fc f3 aa "
                        "31 c0 cd 16 e6 e9 eb f8"
                    )
                    raw = Path(tmp) / "blank.img"
                    raw.write_bytes(boot.ljust(510, bytes(1)) + bytes.fromhex("55 aa"))
                    with raw.open("ab") as file:
                        file.truncate(2**24)
                    image("convert", "-O", "qcow2", raw, vm.disk)
                    rules = Path(tmp) / "fault"
                    rules.write_text(
                        '[inject-error]\nevent = "write_aio"\nerrno = "28"\nonce = "on"\nimmediately = "on"\n'
                    )
                    typed = Path(tmp) / "typed"
                    args = engine.command(vm) + ["-debugcon", f"file:{typed}"]
                    drive = next(i for i, arg in enumerate(args) if "id=os," in arg)
                    args[drive] = (
                        args[drive].replace("file=", f"file=blkdebug:{rules}:", 1) + ",werror=enospc"
                    )
                    with patch.object(engine, "command", return_value=args):
                        win.start()
                        wait(lambda: win.states[vm.uid] == "io-error")
                    wait(ready)
                    self.assertEqual(win.storage[vm.uid].reason, "nospace")
                    self.assertTrue(win.notice.get_visible())
                    self.assertTrue(win.retry.get_sensitive())
                    for key in ("start", "edit", "force", "reconnect"):
                        self.assertTrue(win.controls[key][0].get_sensitive(), key)
                    self.assertFalse(win.controls["snap"][0].get_sensitive())
                    self.assertFalse(win.controls["remove"][0].get_sensitive())
                    with patch("vmpilot.app.edit") as editor:
                        win.settings()
                        editor.assert_called_once_with(win, library.root, vm, readonly=True)
                    win.close_tab()
                    win.open_tab(vm)
                    wait(ready)
                    session = win.sessions[vm.uid][0]
                    self.assertEqual(engine.status(vm), "io-error")
                    win.retry.clicked()
                    wait(lambda: win.states[vm.uid] == "running")
                    self.assertIs(win.sessions[vm.uid][0], session)
                    self.assertFalse(win.notice.get_visible())
                    screen = win.sessions[vm.uid][1]
                    wait(lambda: screen.stretch.dimensions() == (640, 400))
                    rect = screen.stretch.viewport()
                    self.assertIsNotNone(rect)
                    self.assertEqual(rect.pointer(0, 0), (rect.left, rect.top))
                    screen.stretch.set_enabled(False)
                    self.assertIsNone(screen.stretch.viewport())
                    screen.stretch.set_enabled(True)
                    win.present()
                    screen.grab_focus()
                    wait(lambda: win.is_active() and screen.is_focus() and screen.props.ready)
                    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
                    clipboard.set_text("Testing 123_! + /", -1)
                    event = SimpleNamespace(keyval=Gdk.KEY_v, state=Gdk.ModifierType.CONTROL_MASK)
                    self.assertTrue(win.keys(win, event))
                    self.assertTrue(win.release_key(win, event))
                    wait(lambda: win.typing is None and typed.read_bytes() == b"Testing 123_! + /")
                    win.search.grab_focus()
                    self.assertFalse(win.keys(win, event))
                    screen.grab_focus()
                    win.paste()
                    win.tabs.set_current_page(0)
                    self.assertIsNone(win.typing)
                    win.open_tab(vm)
                    win.control("stop")
                    wait(lambda: win.states[vm.uid] == "paused")
                    win.start()
                    wait(lambda: win.states[vm.uid] == "running")
                    win.close_tab()
                    win.open_tab(vm)
                    wait(ready)
                    # This BIOS-only guest has no ACPI shutdown handler.
                    proc = win.children[vm.uid][0]
                    win.controls["shutdown"][1].clicked()
                    wait(lambda: win.power_notice.get_visible() and not win.jobs)
                    self.assertEqual(engine.status(vm), "running")
                    self.assertFalse(win.controls["shutdown"][1].get_sensitive())
                    self.assertTrue(win.controls["force"][1].get_sensitive())
                    win.shutdown_requests[vm.uid] -= 11
                    win.update()
                    self.assertIn("still running", win.power_text.get_text())
                    win.tabs.set_current_page(0)
                    wait(lambda: not win.power_notice.get_visible())
                    win.open_tab(vm)
                    self.assertTrue(win.power_notice.get_visible())

                    def respond(response):
                        for dialog in Gtk.Window.list_toplevels():
                            if isinstance(dialog, Gtk.MessageDialog) and dialog.get_visible():
                                dialog.response(response)
                                return False
                        return True

                    GLib.timeout_add(50, respond, Gtk.ResponseType.CANCEL)
                    win.power_force.clicked()
                    self.assertEqual(engine.status(vm), "running")
                    self.assertFalse(win.jobs)
                    GLib.timeout_add(50, respond, Gtk.ResponseType.OK)
                    win.controls["force"][1].clicked()
                    wait(lambda: win.states[vm.uid] == "off" and proc.poll() is not None)
                    self.assertEqual(proc.returncode, 0)
                    self.assertFalse(win.power_notice.get_visible())
                    self.assertFalse(win.controls["force"][1].get_sensitive())
                    self.assertTrue(win.controls["start"][1].get_sensitive())
                    self.assertTrue(win.controls["edit"][1].get_sensitive())
                self.assertFalse(problems, problems)
            finally:
                for vm in library.vms.values():
                    if engine.status(vm) != "off":
                        engine.qmp(vm, "quit")
                win.destroy()
