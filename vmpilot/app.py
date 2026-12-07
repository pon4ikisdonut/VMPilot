from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from time import monotonic

import gi

gi.require_version("SpiceClientGtk", "3.0")
gi.require_version("SpiceClientGLib", "2.0")
from gi.repository import Gio, GLib, GObject
from gi.repository import SpiceClientGLib as Protocol
from gi.repository import SpiceClientGtk as Spice

from . import engine, keyboard, widgets
from .display import Stretch
from .editor import edit
from .model import VM, Library
from .widgets import (
    ASSETS,
    Gdk,
    Gtk,
    add,
    art,
    box,
    button,
    choose,
    dialog,
    icon,
    popup,
    short,
    style,
    text,
    tr,
)


def state_label(state):
    return {
        "running": tr("Running", "Работает"),
        "off": tr("Powered off", "Выключена"),
        "paused": tr("Paused", "На паузе"),
        "io-error": tr("Paused · disk I/O error", "На паузе · ошибка диска"),
        "busy": tr("Working…", "Выполняется…"),
        "unknown": tr("Reconnecting…", "Переподключение…"),
    }.get(state, state)


def clear(container):
    for w in container.get_children():
        w.destroy()


def scroll(child):
    s = Gtk.ScrolledWindow()
    s.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    s.add(child)
    return s


class Window(Gtk.ApplicationWindow):
    def __init__(self, app, library):
        super().__init__(application=app, title="VMPilot")
        self.lib = library
        widgets.language = self.lib.data.get("language", "ru")
        self.set_default_size(1150, 745)
        self.set_size_request(860, 565)
        self.set_icon_from_file(str(ASSETS / "vmpilot.svg"))
        self.pool = ThreadPoolExecutor(max_workers=5)
        self.pages, self.sessions, self.states, self.children = {}, {}, {}, {}
        self.busy, self.polling = set(), set()
        self.stretch = self.lib.data.get("stretch", True)
        self.storage = {}
        self.revisions = {}
        self.shutdown_requests = {}
        self.jobs = 0
        self.gl_ok = widgets.supports_gl()
        self.full = False
        self.typing = None
        self.paste_key_down = False
        self.closed = False
        self.accels = Gtk.AccelGroup()
        self.add_accel_group(self.accels)
        self.connect("delete-event", self.closing)
        self.connect("destroy", self.cleanup)
        self.connect("key-press-event", self.keys)
        self.connect("key-release-event", self.release_key)
        self.connect("focus-out-event", self.focus_lost)
        self.build()
        self.poll()
        self.timer = GLib.timeout_add(1400, self.poll)
        if self.lib.errors:
            GLib.idle_add(self.error, "\n".join(self.lib.errors))

    def error(self, e):
        popup(self, tr("VMPilot encountered an error", "Ошибка VMPilot"), e)
        return False

    def work(self, fn, done, uid=None, quiet=False):
        if not quiet:
            self.jobs += 1
            if uid:
                self.busy.add(uid)
                self.revisions[uid] = self.revisions.get(uid, 0) + 1
            self.update()
        future = self.pool.submit(fn)

        def finish():
            if self.closed:
                return False
            if not quiet:
                self.jobs -= 1
                self.busy.discard(uid)
            try:
                done(future.result())
            except Exception as e:
                self.error(e)
            self.update()
            return False

        future.add_done_callback(lambda _: GLib.idle_add(finish))

    def closing(self, *_):
        if self.jobs:
            popup(
                self,
                tr(
                    "Wait for disk or control operations to finish.",
                    "Дождись окончания операций с дисками и виртуальными машинами.",
                ),
            )
            return True
        if any(s != "off" for s in self.states.values()):
            return not popup(
                self,
                tr("Leave virtual machines running?", "Оставить виртуальные машины запущенными?"),
                tr(
                    "Closing VMPilot disconnects the consoles. Reopen a VM to reconnect.",
                    "При выходе консоли отключатся. Чтобы вернуться, открой ВМ снова.",
                ),
                True,
            )
        return False

    def cleanup(self, *_):
        self.cancel_typing()
        self.closed = True
        GLib.source_remove(self.timer)
        for uid in list(self.sessions):
            self.disconnect_vm(uid)
        self.pool.shutdown(wait=False, cancel_futures=True)

    def build(self):
        root = self.root = box(True)
        self.add(root)
        self.actions = {}
        self.controls = {}
        self.menu = add(root, Gtk.MenuBar())
        self.bar = add(root, style(box(gap=2), "bar"))
        self.power_notice = add(root, style(box(gap=12), "power-notice"))
        add(self.power_notice, icon("system-shutdown", 20))
        self.power_text = add(self.power_notice, text("", wrap=True), True)
        self.power_text.set_max_width_chars(65)
        self.power_force = add(
            self.power_notice,
            button(
                tr("Force power off…", "Выключить принудительно…"),
                self.force_off,
                "media-playback-stop",
                "stop",
            ),
        )
        self.power_force.set_valign(Gtk.Align.CENTER)
        add(
            self.power_notice,
            button("", self.dismiss_shutdown, "window-close", "tool", tr("Hide message", "Скрыть сообщение")),
        )
        self.notice = add(root, style(box(gap=12), "disk-notice"))
        add(self.notice, icon("dialog-warning", 22))
        details = add(self.notice, box(True, gap=3), True)
        self.notice_text = add(details, text("", wrap=True))
        self.notice_text.set_max_width_chars(70)
        self.notice_path = add(details, short("", 65))
        self.retry = add(
            self.notice, button(tr("Retry I/O", "Повторить ввод-вывод"), self.start, "media-playback-start")
        )
        self.retry.set_valign(Gtk.Align.CENTER)
        self.pane = add(root, Gtk.Paned(), True)
        self.side = style(box(True), "library")
        self.pane.pack1(self.side, False, False)
        self.pane.set_position(251)
        add(self.side, style(text(tr("Library", "Библиотека")), "library-title"))
        self.search = add(
            self.side,
            Gtk.SearchEntry(margin=10, placeholder_text=tr("Search machines", "Поиск виртуальных машин")),
        )
        self.search.connect("search-changed", lambda *_: self.library())
        group = add(self.side, box(gap=7, margin=8))
        add(group, icon("computer", 17))
        add(group, text(tr("My Computer", "Мой компьютер")), True)
        self.count = add(group, text("", "muted"))
        self.list = Gtk.ListBox(margin=5)
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.connect("row-activated", lambda _, row: self.open_tab(row.vm))
        add(self.side, scroll(self.list), True)
        add(self.side, button(tr("New virtual machine", "Создать ВМ"), self.create, "list-add", "flat"))
        self.tabs = Gtk.Notebook(scrollable=True)
        self.pane.pack2(self.tabs, True, False)
        self.home = box(True)
        self.tabs.append_page(scroll(self.home), self.tab_label(tr("Home", "Главная")))
        self.tabs.connect("switch-page", lambda *_: self.cancel_typing())
        self.tabs.connect("switch-page", lambda *_: GLib.idle_add(self.update))
        self.foot = add(root, style(box(gap=12), "foot"))
        self.message = add(self.foot, text(""), True)
        self.summary = add(self.foot, text(""))
        self.make_menus()
        self.library()
        self.home_page()
        self.show_all()
        self.update()

    def make_menus(self):
        def group(name):
            top = Gtk.MenuItem(label=name)
            self.menu.append(top)
            self.sub = Gtk.Menu()
            top.set_submenu(self.sub)

        def action(key, label, fn, accel="", symbol="", cls=""):
            item = Gtk.MenuItem(label=label)
            self.sub.append(item)
            item.connect("activate", lambda *_: fn())
            self.actions[key] = fn
            self.controls[key] = [item]
            if accel:
                code, mods = Gtk.accelerator_parse(accel)
                item.add_accelerator("activate", self.accels, code, mods, Gtk.AccelFlags.VISIBLE)
                label += "  " + Gtk.accelerator_get_label(code, mods)
            if symbol:
                w = add(self.bar, button("", fn, symbol, "tool", label))
                if cls:
                    style(w, cls)
                self.controls[key].append(w)

        def sep():
            add(self.bar, Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin=5))

        group(tr("File", "Файл"))
        action(
            "new",
            tr("New virtual machine…", "Создать виртуальную машину…"),
            self.create,
            "<Primary>n",
            "document-new",
        )
        action("open", tr("Open…", "Открыть…"), self.open_file, "<Primary>o", "folder-open")
        action("import", tr("Import virtual disk…", "Импортировать диск…"), self.import_disk)
        action("close", tr("Close tab", "Закрыть вкладку"), self.close_tab, "<Primary>w")
        action("quit", tr("Quit", "Выход"), self.close, "<Primary>q")
        sep()
        group(tr("View", "Вид"))
        action(
            "library",
            tr("Toggle library", "Показать или скрыть библиотеку"),
            self.toggle_side,
            "<Primary>l",
            "view-list",
        )
        action("home", tr("Home", "Главная"), lambda: self.tabs.set_current_page(0), "<Alt>Home")
        sep()
        group(tr("Virtual Machine", "Виртуальная машина"))
        action(
            "start",
            tr("Power on / resume", "Запустить / продолжить"),
            self.start,
            "<Primary>b",
            "media-playback-start",
            "play",
        )
        action(
            "pause",
            tr("Pause", "Приостановить"),
            lambda: self.control("stop"),
            "<Primary>p",
            "media-playback-pause",
            "pause",
        )
        action(
            "shutdown",
            tr("Shut down guest (ACPI)", "Завершить работу гостевой ОС (ACPI)"),
            self.shutdown_guest,
            "",
            "system-shutdown",
        )
        action(
            "force",
            tr("Force power off…", "Выключить принудительно…"),
            self.force_off,
            "",
            "media-playback-stop",
            "stop",
        )
        action(
            "reset",
            tr("Reset", "Перезагрузить принудительно"),
            lambda: self.control("system_reset", True),
            "",
            "view-refresh",
        )
        sep()
        action(
            "paste",
            tr("Type clipboard text    Ctrl+V", "Напечатать текст из буфера    Ctrl+V"),
            self.paste,
            "",
            "edit-paste",
        )
        self.russian = Gtk.CheckMenuItem(
            label=tr("Type using Russian guest layout", "Печатать в русской раскладке гостя")
        )
        self.russian.connect("toggled", self.set_layout)
        self.sub.append(self.russian)
        action("cad", "Ctrl + Alt + Del", self.cad, "<Primary><Alt>Insert", "input-keyboard")
        action("media", tr("Change CD/DVD…", "Сменить CD/DVD…"), self.change_iso, "", "media-optical")
        action("eject", tr("Eject CD/DVD", "Извлечь CD/DVD"), lambda: self.change_iso(True))
        action("usb", tr("USB devices…", "Устройства USB…"), self.usb)
        sep()
        action(
            "snap", tr("Snapshot manager…", "Менеджер снимков…"), self.snapshots, "<Primary>m", "camera-photo"
        )
        action(
            "clone", tr("Clone…", "Клонировать…"), lambda: self.create(clone=self.current()), "", "edit-copy"
        )
        action("edit", tr("Settings…", "Параметры…"), self.settings, "<Primary>d", "preferences-system")
        action("folder", tr("Show in file manager", "Открыть папку ВМ"), self.folder)
        action("remove", tr("Remove from library", "Убрать из библиотеки"), self.remove)
        sep()
        group(tr("Display", "Экран"))
        action(
            "fullscreen",
            tr("Full screen", "Полноэкранный режим"),
            self.fullscreen_mode,
            "F11",
            "view-fullscreen",
        )
        stretch = Gtk.CheckMenuItem(label=tr("Stretch to fill window", "Растянуть изображение на всё окно"))
        stretch.set_active(self.stretch)
        stretch.connect("toggled", self.toggle_stretch)
        self.sub.append(stretch)
        action("reconnect", tr("Reconnect console", "Переподключить консоль"), self.reconnect)
        group(tr("Language", "Язык"))
        for code, label in [("ru", "Русский"), ("en", "English")]:
            action(code, ("✓  " if widgets.language == code else "") + label, lambda c=code: self.language(c))
        group(tr("Help", "Справка"))
        action("about", tr("About VMPilot", "О VMPilot"), self.about)

    def language(self, code):
        if self.jobs or code == widgets.language:
            return
        if self.full:
            self.fullscreen_mode()
        self.lib.data["language"] = widgets.language = code
        self.lib.save()
        selected = self.current()
        opened = list(self.pages)
        for uid in list(self.sessions):
            self.disconnect_vm(uid)
        self.pages.clear()
        self.root.destroy()
        self.remove_accel_group(self.accels)
        self.accels = Gtk.AccelGroup()
        self.add_accel_group(self.accels)
        self.build()
        for uid in opened:
            self.open_tab(self.lib.vms[uid])
        if selected:
            self.open_tab(selected)
        else:
            self.tabs.set_current_page(0)

    def tab_label(self, name, vm=None):
        row = box(gap=8)
        add(row, icon("video-display" if vm else "go-home", 16))
        add(row, text(name if len(name) <= 24 else name[:21] + "…"))
        if vm:
            add(row, button("", lambda: self.close_tab(vm), "window-close", "tabclose"))
        row.show_all()
        return row

    def current(self):
        page = self.tabs.get_nth_page(self.tabs.get_current_page())
        return self.lib.vms.get(getattr(page, "uid", None))

    def open_tab(self, vm):
        if vm.uid not in self.pages:
            page = box(True)
            page.uid = vm.uid
            self.pages[vm.uid] = page
            self.tabs.append_page(page, self.tab_label(vm.name, vm))
            self.tabs.set_tab_reorderable(page, False)
            self.render(vm)
        self.tabs.set_current_page(self.tabs.page_num(self.pages[vm.uid]))
        self.update()

    def close_tab(self, vm=None):
        vm = vm or self.current()
        if vm and vm.uid in self.pages:
            if self.full:
                self.fullscreen_mode()
            self.disconnect_vm(vm.uid)
            self.pages.pop(vm.uid).destroy()
            self.update()

    def library(self):
        clear(self.list)
        self.count.set_text(str(len(self.lib.vms)))
        self.rows = {}
        needle = self.search.get_text().casefold()
        for vm in sorted(self.lib.vms.values(), key=lambda v: v.name.casefold()):
            if needle not in (vm.name + " " + vm.profile).casefold():
                continue
            row = Gtk.ListBoxRow()
            row.vm = vm
            content = box(gap=10)
            row.add(content)
            state = self.states.get(vm.uid, "off")
            add(content, style(icon("video-display", 19), "good" if state == "running" else "muted"))
            add(content, short(vm.name, 19), True)
            if state == "io-error":
                add(content, style(icon("dialog-warning", 16), "disk-warning"))
            elif state in ("paused", "running"):
                add(
                    content,
                    style(icon("media-playback-" + ("start" if state == "running" else "pause"), 13), "good"),
                )
            row.set_tooltip_text(f"{vm.profile} · {state_label(state)}\n{vm.folder}")
            self.list.add(row)
            self.rows[vm.uid] = row
            row.connect("button-press-event", self.context_menu)
        self.list.show_all()

    def context_menu(self, row, event):
        if event.button != 3:
            return False
        self.open_tab(row.vm)
        menu = Gtk.Menu()
        for key in ["start", "pause", "shutdown", "force", "edit", "clone", "snap", "folder", "remove"]:
            item = Gtk.MenuItem(label=self.controls[key][0].get_label())
            item.set_sensitive(self.controls[key][0].get_sensitive())
            item.connect("activate", lambda _, k=key: self.actions[k]())
            menu.append(item)
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def home_page(self):
        clear(self.home)
        body = add(self.home, box(True, 22, 32))
        hero = add(body, style(box(gap=10), "hero"))
        info = add(hero, box(True, 8), True)
        info.set_valign(Gtk.Align.CENTER)
        add(info, art("vmpilot", 44)).set_halign(Gtk.Align.START)
        add(info, text("VMPilot", "title"))
        add(
            info,
            text(
                tr("Virtual machines on this computer", "Виртуальные машины на этом компьютере"),
                "muted",
                True,
            ),
        )
        add(hero, art("workstation", 246))
        tiles = add(body, box(gap=12))
        tiles.set_homogeneous(True)
        for label, sym, fn in [
            (tr("Create a new VM", "Создать ВМ"), "list-add", self.create),
            (tr("Open a VM", "Открыть ВМ"), "folder-open", self.open_file),
            (tr("Import a disk", "Импорт диска"), "drive-harddisk", self.import_disk),
        ]:
            b = add(tiles, style(Gtk.Button(), "tile"), True)
            contents = box(True, 10)
            b.add(contents)
            add(contents, icon(sym, 30))
            add(contents, Gtk.Label(label=label))
            b.connect("clicked", lambda _, f=fn: f())
        add(body, text(tr("VIRTUAL MACHINES", "ВИРТУАЛЬНЫЕ МАШИНЫ"), "section"))
        if self.lib.vms:
            vbox = add(body, box(True, 4))
            for vm in self.lib.vms.values():
                item = add(vbox, style(Gtk.Button(), "flat"))
                line = box(gap=12)
                item.add(line)
                add(line, style(icon("video-display", 19), "accent"))
                add(line, short(vm.name), True)
                add(line, text(vm.profile, "muted"))
                add(line, text(state_label(self.states.get(vm.uid, "off")), "muted"))
                item.connect("clicked", lambda _, v=vm: self.open_tab(v))
        else:
            empty = add(body, style(box(gap=14), "panel"))
            add(empty, style(icon("computer", 26), "muted"))
            add(
                empty,
                text(
                    tr(
                        "The library is empty. Create a machine or open a machine.vmpilot file.",
                        "Библиотека пуста. Создай виртуальную машину или открой файл machine.vmpilot.",
                    ),
                    "muted",
                    True,
                ),
                True,
            )
        self.home.show_all()

    def render(self, vm):
        page = self.pages[vm.uid]
        self.disconnect_vm(vm.uid)
        clear(page)
        self.tabs.set_tab_label(page, self.tab_label(vm.name, vm))
        if self.states.get(vm.uid) in engine.CONSOLE_STATES:
            if vm.gpu == "virtio-vga-gl" and not self.gl_ok:
                add(
                    page,
                    text(
                        tr(
                            "This display cannot show a VirGL console.",
                            "Этот экран не поддерживает консоль VirGL.",
                        )
                    ),
                )
                page.show_all()
                return
            session = Protocol.Session.new()
            session.set_property("unix-path", str(engine.runtime(vm) / "spice"))
            session.set_property("enable-audio", vm.sound)
            session.set_property("enable-usbredir", vm.usb)
            if vm.share:
                session.set_property("shared-dir", vm.share)
                session.set_property("share-dir-ro", vm.share_ro)
            gtk_session = Spice.GtkSession.get(session)
            gtk_session.set_property("auto-clipboard", vm.clipboard)
            self.sessions[vm.uid] = (session, None, gtk_session)
            waiting = add(page, Gtk.Label(label=tr("Connecting to SPICE…", "Подключение к SPICE…")), True)
            page.show_all()

            def channel_new(sender, channel):
                if not isinstance(channel, Protocol.DisplayChannel):
                    return
                if self.sessions.get(vm.uid, (None,))[0] is not sender:
                    return
                screen = Spice.Display.new(sender, channel.get_property("channel-id"))
                screen.set_property("scaling", True)
                screen.set_property("only-downscale", False)
                screen.set_property("resize-guest", True)
                screen.stretch = Stretch(screen, channel, gtk_session, self.stretch)
                screen.set_grab_keys(Spice.GrabSequence.new_from_string("Control_L+Alt_L"))
                self.sessions[vm.uid] = (sender, screen, gtk_session)
                waiting.destroy()
                add(page, screen, True)
                page.show_all()

            GObject.Object.connect(session, "channel-new", channel_new)
            if not session.connect():
                self.error(tr("SPICE connection failed.", "Не удалось подключиться к SPICE."))
            return
        body = box(True, 19, 28)
        add(page, scroll(body), True)
        title = add(body, box(gap=13))
        add(title, style(icon("video-display", 35), "accent"))
        add(title, style(short(vm.name), "title"), True)
        add(title, text(state_label(self.states.get(vm.uid, "off")), "muted"))
        add(body, Gtk.Separator())
        split = add(body, box(gap=22))
        left = add(split, box(True, 12))
        add(
            left,
            button(
                tr("Power on this machine", "Включить виртуальную машину"),
                self.start,
                "media-playback-start",
                "suggested-action",
            ),
        )
        add(
            left,
            button(
                tr("Edit virtual machine settings", "Изменить параметры ВМ"),
                self.settings,
                "preferences-system",
                "link",
            ),
        )
        add(left, text(tr("DEVICES", "УСТРОЙСТВА"), "section"))
        grid = add(left, Gtk.Grid(column_spacing=13, row_spacing=13))
        devices = [
            ("computer", tr("Memory", "Память"), f"{vm.ram} MiB"),
            ("preferences-system", tr("Processors", "Процессоры"), f"{vm.cores} vCPU"),
            ("drive-harddisk", tr("Hard disk", "Жёсткий диск"), f"{vm.size} GiB · {vm.disk_bus.upper()}"),
            ("media-optical", "CD/DVD", Path(vm.iso).name if vm.iso else "—"),
            (
                "network-wired",
                tr("Network", "Сеть"),
                {"user": "NAT", "bridge": vm.bridge, "none": "—"}[vm.net],
            ),
            ("video-display", tr("Display", "Экран"), "VirGL 3D" if vm.gpu.endswith("-gl") else vm.gpu),
            ("audio-volume-high", tr("Sound", "Звук"), "HD Audio" if vm.sound else "—"),
            (
                "system-run",
                tr("Firmware", "Прошивка"),
                ("UEFI" if vm.uefi else "BIOS") + (" + TPM" if vm.tpm else ""),
            ),
        ]
        for i, (symbol, label, value) in enumerate(devices):
            grid.attach(style(icon(symbol, 17), "muted"), 0, i, 1, 1)
            grid.attach(text(label), 1, i, 1, 1)
            grid.attach(style(short(value, 19), "muted"), 2, i, 1, 1)
        right = add(split, box(True, 14), True)
        screen = add(right, style(box(True, 12), "monitor"))
        screen.set_size_request(250, 185)
        screen.set_valign(Gtk.Align.START)
        mark = add(screen, art("vmpilot", 54), True)
        mark.set_valign(Gtk.Align.END)
        add(screen, Gtk.Label(label=vm.profile, yalign=0), True)
        add(right, text(tr("DETAILS", "СВЕДЕНИЯ"), "section"))
        add(right, text(vm.profile, "heading"))
        add(right, style(short(str(vm.path), 40), "muted"))
        if vm.notes:
            add(right, text(vm.notes, "muted", True))
        add(right, button(tr("Manage snapshots", "Управление снимками"), self.snapshots, "camera-photo"))
        page.show_all()

    def disconnect_vm(self, uid):
        if self.typing == uid:
            self.cancel_typing()
        if uid in self.sessions:
            session, screen, _ = self.sessions.pop(uid)
            if screen:
                if self.get_focus() is screen:
                    self.set_focus(None)
                if screen.get_realized():
                    screen.keyboard_ungrab()
                    screen.mouse_ungrab()
                screen.destroy()
            session.disconnect()

    def update_notice(self, vm):
        uid = vm.uid if vm else None
        state = self.states.get(uid)
        disk = self.storage.get(uid)
        failed = state == "io-error"
        low = disk and disk.free is not None and disk.free < engine.LOW_SPACE
        if not failed and not (low and state in engine.CONSOLE_STATES):
            self.notice.hide()
            return
        if failed and disk and disk.reason == "nospace":
            msg = tr(
                "VM paused because the host ran out of space.",
                "ВМ на паузе из-за нехватки места на диске хоста.",
            )
            if low:
                msg += tr(" Free space before retrying.", " Освободи место перед повтором.")
        elif failed:
            msg = tr(
                "VM paused after a disk I/O error. Check the storage device before retrying.",
                "ВМ на паузе из-за ошибки ввода-вывода. Проверь доступность диска перед повтором.",
            )
        else:
            msg = tr(
                "Low host disk space. The VM may pause if the disk fills up.",
                "На диске хоста мало места. Если оно закончится, ВМ встанет на паузу.",
            )
        if disk and disk.free is not None:
            free = disk.free / 2**20
            if free >= 1024:
                msg += tr(f" Now free: {free / 1024:.1f} GiB.", f" Сейчас свободно: {free / 1024:.1f} ГиБ.")
            else:
                msg += tr(f" Now free: {free:.1f} MiB.", f" Сейчас свободно: {free:.1f} МиБ.")
        self.notice_text.set_text(msg)
        path = str(disk.path if disk else vm.disk)
        self.notice_path.set_text(path)
        self.notice_path.set_tooltip_text(path)
        if not self.notice.get_visible():
            self.notice.show_all()
        self.retry.set_visible(failed)
        self.retry.set_sensitive(uid not in self.busy)

    def dismiss_shutdown(self):
        vm = self.current()
        if vm:
            self.shutdown_requests.pop(vm.uid, None)
            self.update()

    def update_power_notice(self, uid, state):
        requested = self.shutdown_requests.get(uid)
        if requested is None or self.states.get(uid) != "running":
            self.power_notice.hide()
            return
        if monotonic() - requested < 10:
            msg = tr(
                "Shutdown requested. Waiting for the guest OS…",
                "Запрос на выключение отправлен. Ждём завершения работы гостевой ОС…",
            )
        else:
            msg = tr(
                "The VM is still running. Check the guest for a prompt or force power off if it is stuck.",
                "ВМ всё ещё работает. Проверь, ждёт ли гостевая ОС подтверждения. Если она зависла, можно выключить ВМ принудительно.",
            )
        self.power_text.set_text(msg)
        self.power_force.set_sensitive(state == "running")
        self.power_notice.show()

    def update(self):
        if self.closed:
            return False
        vm = self.current()
        uid = vm.uid if vm else None
        state = "busy" if uid in self.busy else self.states.get(uid, "unknown")
        self.update_notice(vm)
        self.update_power_notice(uid, state)
        self.russian.set_sensitive(bool(vm))
        self.russian.set_active(bool(vm and self.lib.data.get("ru_layout", {}).get(uid, False)))
        on, off = state in engine.CONSOLE_STATES, state == "off"
        healthy = state in ("running", "paused")
        available = dict(
            start=off or state in ("paused", "io-error"),
            pause=state == "running",
            reset=healthy,
            shutdown=state == "running" and uid not in self.shutdown_requests,
            force=vm is not None and state not in ("off", "busy", "unknown", "shutdown"),
            cad=healthy,
            paste=state == "running" and uid in self.sessions and self.typing is None,
            media=on or off,
            eject=(on or off) and bool(vm and vm.iso),
            usb=on and vm.usb,
            edit=off or on,
            snap=off,
            clone=off,
            remove=off,
            folder=bool(vm),
            close=bool(vm),
            fullscreen=on,
            reconnect=on,
            ru=not self.jobs,
            en=not self.jobs,
        )
        for key, enabled in available.items():
            for w in self.controls[key]:
                w.set_sensitive(enabled)
        if uid in self.rows:
            self.list.select_row(self.rows[uid])
        else:
            self.list.unselect_all()
        self.set_title(f"{vm.name} — VMPilot" if vm else "VMPilot")
        msg = tr("Ready", "Готово")
        if vm:
            msg = state_label(state)
            if on:
                msg += tr(
                    "   ·   Ctrl+Alt releases input   ·   F11 full screen",
                    "   ·   Ctrl+Alt освобождает ввод   ·   F11 полный экран",
                )
        if self.jobs:
            msg = state_label("busy")
        if self.typing is not None:
            msg = tr(
                "Typing clipboard text…   ·   Esc to cancel", "Печатаю текст из буфера…   ·   Esc для отмены"
            )
        self.message.set_text(msg)
        count = sum(s == "running" for s in self.states.values())
        self.summary.set_text("QEMU / KVM     ·     " + tr(f"{count} running", f"Работает ВМ: {count}"))
        return False

    def poll(self):
        for uid, vm in list(self.lib.vms.items()):
            if uid in self.busy or uid in self.polling:
                continue
            if self.states.get(uid) == "off" and not (engine.runtime(vm) / "qmp").exists():
                continue
            self.polling.add(uid)

            def result(report, v=vm, revision=self.revisions.get(uid, 0)):
                self.polling.discard(v.uid)
                if (
                    v.uid not in self.busy
                    and self.lib.vms.get(v.uid) is v
                    and revision == self.revisions.get(v.uid, 0)
                ):
                    self.set_state(v, *report)

            self.work(lambda v=vm: engine.probe(v), result, quiet=True)
        for uid, processes in list(self.children.items()):
            if all(p is None or p.poll() is not None for p in processes):
                del self.children[uid]
        return True

    def set_state(self, vm, state, disk=None):
        if disk:
            self.storage[vm.uid] = disk
        else:
            self.storage.pop(vm.uid, None)
        if state not in ("running", "unknown"):
            self.shutdown_requests.pop(vm.uid, None)
        old = self.states.get(vm.uid)
        self.states[vm.uid] = state
        if old == state:
            return
        self.library()
        self.home_page()
        if (
            vm.uid in self.pages
            and state != "unknown"
            and (
                (state in engine.CONSOLE_STATES) != (vm.uid in self.sessions)
                or (state == "off" and old not in engine.CONSOLE_STATES)
            )
        ):
            if self.full and self.current() == vm:
                self.fullscreen_mode()
            self.render(vm)
        self.update()

    def register(self, vm):
        self.lib.add(vm)
        self.states[vm.uid], self.storage[vm.uid] = engine.probe(vm)
        self.library()
        self.home_page()
        if vm.uid in self.pages:
            self.render(vm)
        self.open_tab(vm)

    def create(self, source=None, clone=None):
        if clone and clone.uid in self.busy:
            return
        result = edit(self, self.lib.root, clone, source, bool(clone))
        if result:
            self.work(
                lambda: result.create(clone.disk if clone else source, clone),
                lambda _: self.register(result),
                clone.uid if clone else None,
            )

    def import_disk(self):
        path = choose(
            self,
            tr("Import a copy of a disk", "Импортировать копию диска"),
            patterns=("*.qcow2", "*.vdi", "*.vmdk", "*.raw", "*.img", "*.vhd", "*.vhdx"),
        )
        if path:
            self.create(source=Path(path))

    def open_file(self):
        path = choose(
            self,
            tr("Open virtual machine", "Открыть виртуальную машину"),
            patterns=("*.vmpilot",),
            initial=self.lib.root,
        )
        if path:
            try:
                vm = VM.load(Path(path))
                if vm.uid not in self.lib.vms and not popup(
                    self,
                    tr("Trust this VM directory?", "Доверяешь этой папке ВМ?"),
                    tr(
                        "Only open machines from trusted sources. Shared folder: ",
                        "Открывай ВМ только из доверенных источников. Общая папка: ",
                    )
                    + (vm.share or "—"),
                    True,
                ):
                    return
                self.register(vm)
            except Exception as e:
                self.error(e)

    def settings(self):
        vm = self.current()
        if vm and vm.uid not in self.busy and self.states.get(vm.uid) in engine.CONSOLE_STATES:
            edit(self, self.lib.root, vm, readonly=True)
        elif vm and vm.uid not in self.busy and self.states.get(vm.uid) == "off":
            result = edit(self, self.lib.root, vm)
            if result:
                try:
                    result.save()
                    self.register(result)
                except Exception as e:
                    self.error(e)

    def remove(self):
        vm = self.current()
        if popup(
            self,
            tr("Remove from library?", "Убрать из библиотеки?"),
            tr("Files will remain in ", "Файлы останутся в ") + str(vm.folder),
            True,
        ):
            self.close_tab(vm)
            self.lib.remove(vm)
            self.states.pop(vm.uid, None)
            self.storage.pop(vm.uid, None)
            self.revisions.pop(vm.uid, None)
            self.library()
            self.home_page()
            self.update()

    def folder(self):
        Gio.AppInfo.launch_default_for_uri(self.current().folder.as_uri(), None)

    def start(self):
        vm = self.current()
        if not vm or vm.uid in self.busy:
            return
        if self.states.get(vm.uid) in ("paused", "io-error"):
            self.control("cont")
        elif self.states.get(vm.uid) == "off":
            if vm.gpu == "virtio-vga-gl" and not self.gl_ok:
                self.error(
                    tr(
                        "VirGL is unavailable. Select VirtIO GPU 2D in Hardware.",
                        "VirGL недоступен. Выбери VirtIO GPU 2D на вкладке «Оборудование».",
                    )
                )
                return

            disk = engine.storage(vm, "off")
            if disk.free is not None and disk.free < engine.LOW_SPACE:
                mib = disk.free / 2**20
                if not popup(
                    self,
                    tr("Low disk space on host", "Мало места на диске хоста"),
                    tr(
                        f"Only {mib:.1f} MiB free. The VM may pause during writes.",
                        f"Свободно всего {mib:.1f} МиБ. При записи ВМ может встать на паузу.",
                    )
                    + f"\n{disk.path}",
                    True,
                ):
                    return

            def launch():
                children = engine.start(vm)
                return children, engine.probe(vm)

            def started(result):
                children, report = result
                self.children[vm.uid] = children
                self.set_state(vm, *report)

            self.work(launch, started, vm.uid)

    def shutdown_guest(self):
        vm = self.current()
        if not vm or vm.uid in self.busy or self.states.get(vm.uid) != "running":
            return
        self.cancel_typing()

        def request():
            engine.qmp(vm, "system_powerdown")
            return engine.probe(vm)

        def sent(report):
            if report[0] in ("running", "unknown"):
                self.shutdown_requests[vm.uid] = monotonic()
            self.set_state(vm, *report)

        self.work(request, sent, vm.uid)

    def force_off(self):
        vm = self.current()
        if not vm or vm.uid in self.busy or not self.controls["force"][0].get_sensitive():
            return
        self.cancel_typing()
        if not popup(
            self,
            tr(f"Force power off “{vm.name}”?", f"Принудительно выключить «{vm.name}»?"),
            tr(
                "This cuts power immediately. Unsaved data may be lost.",
                "Питание ВМ отключится сразу. Несохранённые данные могут быть потеряны.",
            ),
            True,
            confirm=tr("Force power off", "Выключить принудительно"),
        ):
            return
        # The guest may have finished shutting down while the dialog was open.
        if self.states.get(vm.uid) == "off" or vm.uid in self.busy:
            return
        self.work(lambda: engine.power_off(vm), lambda report: self.set_state(vm, *report), vm.uid)

    def control(self, cmd, force=False, **kwargs):
        vm = self.current()
        if force and not popup(
            self,
            tr("Force this operation?", "Выполнить принудительно?"),
            tr("Unsaved guest data may be lost.", "Несохранённые данные гостя могут быть потеряны."),
            True,
        ):
            return

        def execute():
            engine.qmp(vm, cmd, **kwargs)
            return engine.probe(vm)

        self.work(execute, lambda report: self.set_state(vm, *report), vm.uid)

    def cad(self):
        self.control("send-key", keys=[{"type": "qcode", "data": k} for k in ("ctrl", "alt", "delete")])

    def change_iso(self, eject=False):
        vm = self.current()
        path = "" if eject else choose(self, tr("Insert ISO", "Подключить ISO"), patterns=("*.iso",))
        if path is None:
            return
        online = self.states.get(vm.uid) != "off"

        def change():
            if online:
                engine.media(vm, path)
            vm.iso = path
            vm.save()

        def after(_):
            if not online and vm.uid in self.pages:
                self.render(vm)

        self.work(change, after, vm.uid)

    def usb(self):
        vm = self.current()
        if vm.uid not in self.sessions:
            return
        d = dialog(self, tr("USB devices", "Устройства USB"))
        widget = Spice.UsbDeviceWidget.new(self.sessions[vm.uid][0], None)
        add(d.get_content_area(), widget)
        d.show_all()
        d.run()
        d.destroy()

    def snapshots(self):
        vm = self.current()
        if not vm or self.states.get(vm.uid) != "off" or vm.uid in self.busy:
            return
        d = dialog(self, tr("Snapshot manager", "Менеджер снимков"))
        d.set_default_size(540, 350)
        body = d.get_content_area()
        add(body, text(vm.name, "heading"))
        add(
            body,
            text(
                tr(
                    "Offline snapshots include disk, UEFI variables and TPM state.",
                    "Снимки выключенной ВМ включают диск, переменные UEFI и состояние TPM.",
                ),
                "muted",
                True,
            ),
        )
        listing = Gtk.ListBox()
        add(body, scroll(listing), True)
        row = add(body, box(gap=8))
        name = add(row, Gtk.Entry(text=datetime.now().strftime("%Y-%m-%d %H-%M-%S")), True)

        def refresh():
            clear(listing)
            for snap in vm.snapshots():
                item = Gtk.ListBoxRow()
                item.tag = snap["name"]
                line = box(gap=12)
                add(line, short(item.tag), True)
                add(line, text(datetime.fromtimestamp(snap["date-sec"]).strftime("%d.%m.%Y  %H:%M"), "muted"))
                item.add(line)
                listing.add(item)
            listing.show_all()

        def apply(op):
            selected = listing.get_selected_row()
            if op != "create" and not selected:
                return
            tag = name.get_text().strip() if op == "create" else selected.tag
            if op != "create":
                question = (
                    tr(
                        "Discard changes and restore this snapshot?",
                        "Отменить изменения и восстановить снимок?",
                    )
                    if op == "restore"
                    else tr("Delete snapshot?", "Удалить снимок?")
                )
                if not popup(d, question, tag, True):
                    return
            try:
                vm.snapshot(op, tag)
                refresh()
            except Exception as e:
                popup(d, tr("Snapshot error", "Ошибка снимка"), e)

        add(row, button(tr("Create", "Создать"), lambda: apply("create"), "camera-photo"))
        row = add(body, box(gap=8))
        add(row, button(tr("Restore", "Восстановить"), lambda: apply("restore")))
        add(row, button(tr("Delete", "Удалить"), lambda: apply("delete")))
        try:
            refresh()
            d.show_all()
            d.run()
        except Exception as e:
            self.error(e)
        finally:
            d.destroy()

    def toggle_stretch(self, item):
        self.stretch = self.lib.data["stretch"] = item.get_active()
        for _, screen, _ in self.sessions.values():
            if screen:
                screen.stretch.set_enabled(self.stretch)
        try:
            self.lib.save()
        except OSError as e:
            self.error(e)

    def toggle_side(self):
        self.side.set_visible(not self.side.get_visible())

    def reconnect(self):
        self.render(self.current())

    def fullscreen_mode(self):
        self.full = not self.full
        if self.full:
            self.side_visible = self.side.get_visible()
            self.fullscreen()
        else:
            self.unfullscreen()
        for w in (self.bar, self.menu, self.foot):
            w.set_visible(not self.full)
        self.side.set_visible(not self.full and self.side_visible)
        self.tabs.set_show_tabs(not self.full)

    def set_layout(self, item):
        vm = self.current()
        if not vm:
            return
        layouts = self.lib.data.setdefault("ru_layout", {})
        if layouts.get(vm.uid, False) != item.get_active():
            layouts[vm.uid] = item.get_active()
            try:
                self.lib.save()
            except OSError as e:
                self.error(e)

    def cancel_typing(self):
        if self.typing is not None:
            self.typing = None
            GLib.idle_add(self.update)

    def focus_lost(self, *_):
        self.paste_key_down = False
        self.cancel_typing()
        return False

    @staticmethod
    def is_v(event):
        # Ctrl+V should also work with a Russian host keyboard (Cyrillic м).
        return Gdk.keyval_to_lower(event.keyval) in (Gdk.KEY_v, Gdk.KEY_Cyrillic_em)

    def release_key(self, _, event):
        if self.paste_key_down and self.is_v(event):
            self.paste_key_down = False
            return True
        return False

    def paste(self):
        vm = self.current()
        if not vm or self.typing is not None or self.states.get(vm.uid) != "running":
            return
        session, screen, _ = self.sessions.get(vm.uid, (None, None, None))
        if not screen or not screen.props.ready:
            return
        inputs = next((c for c in session.get_channels() if isinstance(c, Protocol.InputsChannel)), None)
        if inputs is None:
            return
        token = object()
        self.paste_token = token
        self.typing = vm.uid
        self.update()

        def active():
            return (
                not self.closed
                and self.paste_token is token
                and self.typing == vm.uid
                and self.current() is vm
                and self.states.get(vm.uid) == "running"
                and self.sessions.get(vm.uid, (None,))[0] is session
                and not isinstance(self.get_focus(), (Gtk.Entry, Gtk.TextView))
            )

        def received(_, value, _data):
            if not active() or not value:
                if self.paste_token is token:
                    self.cancel_typing()
                return
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            if "\n" in value or "\t" in value:
                # Enter can submit a command. Never send it without an explicit choice.
                self.cancel_typing()
                if not popup(
                    self,
                    tr("Type text with Enter or Tab?", "Напечатать текст с Enter или Tab?"),
                    tr(
                        "These keys may run commands or change the active field.",
                        "Эти клавиши могут выполнить команды или сменить активное поле.",
                    ),
                    True,
                ):
                    return
                self.typing = vm.uid
                self.update()
            russian = self.russian.get_active()
            caps = bool(inputs.props.key_modifiers & Protocol.InputsLock.CAPS_LOCK)
            try:
                strokes = iter(list(keyboard.plan(value, russian, vm.profile == "Linux", caps)))
            except ValueError as error:
                self.cancel_typing()
                self.error(
                    tr(
                        f"Cannot type {error} in the selected guest layout. Check the Virtual Machine menu.",
                        f"Символ {error} недоступен в выбранной раскладке гостя. Проверь меню «Виртуальная машина».",
                    )
                )
                return
            # Ctrl may already have reached the focused SPICE widget before V.
            inputs.key_release(keyboard.CTRL)
            inputs.key_release(0x11D)

            def tick():
                if self.paste_token is not token:
                    return False
                if not active():
                    self.cancel_typing()
                    return False
                chord = next(strokes, None)
                if chord is None:
                    self.cancel_typing()
                    return False
                keyboard.send_chord(inputs, chord)
                return True

            GLib.timeout_add(18, tick)

        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).request_text(received, None)

    def keys(self, _, event):
        if self.typing is not None and event.keyval == Gdk.KEY_Escape:
            self.cancel_typing()
            return True
        if (
            self.is_v(event)
            and event.state & Gtk.accelerator_get_default_mod_mask() == Gdk.ModifierType.CONTROL_MASK
        ):
            vm = self.current()
            if vm and self.states.get(vm.uid) == "running" and vm.uid in self.sessions:
                _, screen, gtk_session = self.sessions[vm.uid]
                if (
                    screen
                    and not gtk_session.props.pointer_grabbed
                    and not isinstance(self.get_focus(), (Gtk.Entry, Gtk.TextView))
                ):
                    if not self.paste_key_down:
                        self.paste_key_down = True
                        self.paste()
                    return True
        if event.keyval == Gdk.KEY_F11 and (self.full or self.controls["fullscreen"][0].get_sensitive()):
            self.fullscreen_mode()
            return True
        return False

    def about(self):
        d = Gtk.AboutDialog(
            transient_for=self,
            modal=True,
            program_name="VMPilot",
            version="0.1.0",
            comments=tr(
                "Local QEMU/KVM workstation for Linux", "Управление виртуальными машинами QEMU/KVM в Linux"
            ),
            website="https://github.com/pon4ikisdonut/VMPilot",
            license_type=Gtk.License.MIT_X11,
        )
        d.set_logo(art("vmpilot", 80).get_pixbuf())
        d.run()
        d.destroy()


def run():
    app = Gtk.Application(application_id="io.github.pon4ikisdonut.VMPilot")

    def activate(application):
        if application.get_windows():
            application.get_windows()[0].present()
            return
        Gtk.Settings.get_default().set_property("gtk-theme-name", "Adwaita")
        Gtk.Settings.get_default().set_property("gtk-icon-theme-name", "Adwaita")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        css.load_from_path(str(ASSETS / "theme.css"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        try:
            window = Window(application, Library())
            window.present()
        except Exception as e:
            popup(None, "VMPilot", e)
            raise

    app.connect("activate", activate)
    return app.run(None)
