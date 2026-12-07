import os
import shutil
import uuid
from dataclasses import replace
from pathlib import Path

from .engine import ovmf
from .model import PROFILES, VM
from .widgets import Gtk, add, button, choose, dialog, popup, supports_gl, text, tr


def edit(parent, root, original=None, source=None, clone=False, readonly=False):
    new = not original or clone
    title = (
        tr("Clone virtual machine", "Клонировать виртуальную машину")
        if clone
        else tr("Import disk", "Импорт диска")
        if source
        else tr("New virtual machine", "Новая виртуальная машина")
        if new
        else tr("Virtual machine settings", "Параметры виртуальной машины")
    )
    ok = tr("Create", "Создать") if new else tr("Save", "Сохранить")
    d = dialog(parent, title, None if readonly else ok)
    if readonly:
        add(
            d.get_content_area(),
            text(
                tr(
                    "Read only. Shut down the VM before changing hardware.",
                    "Только просмотр. Чтобы изменить оборудование, заверши работу ВМ.",
                ),
                "muted",
            ),
        )
    d.set_default_size(705, 492)
    tabs = add(d.get_content_area(), Gtk.Notebook(), True)
    values, fields = {}, {}
    vm = original or VM(root, Path(source).stem if source else "")
    if clone:
        vm = replace(vm, name=vm.name + tr(" copy", " — копия"), uid=uuid.uuid4().hex)

    def page(name):
        nonlocal grid
        grid = Gtk.Grid(column_spacing=18, row_spacing=13, margin=20)
        tabs.append_page(grid, Gtk.Label(label=name))

    def row(key, label, w, get, browse=None):
        i = len(values)
        grid.attach(text(label), 0, i, 1, 1)
        w.set_hexpand(True)
        grid.attach(w, 1, i, 1 if browse else 2, 1)
        if browse:

            def pick():
                path = choose(
                    d,
                    label,
                    browse == "dir",
                    ("*.iso",) if browse == "iso" else (),
                    w.get_text() or (root if key == "folder" else ""),
                )
                if path:
                    w.set_text(path)

            grid.attach(button("", pick, "folder-open", tip=label), 2, i, 1, 1)
        values[key], fields[key] = get, w
        return w

    def entry(key, label, browse=None, value=None):
        w = Gtk.Entry(text=getattr(vm, key, "") if value is None else value)
        return row(key, label, w, lambda: w.get_text().strip(), browse)

    def combo(key, label, options):
        w = Gtk.ComboBoxText()
        for k, name in options.items():
            w.append(k, name)
        w.set_active_id(getattr(vm, key))
        return row(key, label, w, w.get_active_id)

    def spin(key, label, lower, upper, step):
        w = Gtk.SpinButton.new_with_range(lower, upper, step)
        w.set_value(getattr(vm, key))
        return row(key, label, w, w.get_value_as_int)

    def check(key, label, name):
        w = Gtk.CheckButton(label=name, active=getattr(vm, key))
        return row(key, label, w, w.get_active)

    def note(s):
        w = text(s, "muted", True)
        w.set_max_width_chars(68)
        grid.attach(w, 0, len(values) + 1, 3, 1)
        return w

    grid = None
    page(tr("General", "Основные"))
    name = entry("name", tr("Name", "Название"))
    profile = combo("profile", tr("Guest OS", "Гостевая ОС"), {p: p for p in PROFILES})
    if new:
        folder = entry("folder", tr("Parent folder", "Папка для ВМ"), "dir", "")
        folder.set_placeholder_text(tr("Choose where to store this VM", "Выбери, где хранить эту ВМ"))
        folder.set_tooltip_text(str(root))
    entry("iso", tr("CD/DVD image", "Образ CD/DVD"), "iso")
    check("boot_cd", tr("Boot", "Загрузка"), tr("Try ISO first on power on", "Сначала загружаться с ISO"))
    entry("notes", tr("Description", "Описание"))
    hint = note("")
    if new:

        def location(*_):
            p = Path(folder.get_text()).expanduser()
            if folder.get_text() and p.is_dir():
                free = shutil.disk_usage(p).free / 2**30
                hint.set_text(
                    f"{p / name.get_text()}\n"
                    + tr(
                        f"{free:.1f} GiB free. Disks grow as used.",
                        f"Свободно {free:.1f} ГиБ. Диск растёт по мере заполнения.",
                    )
                )
            else:
                hint.set_text(
                    tr(
                        "Select a parent directory. A separate folder will be created for this VM.",
                        "Выбери каталог. VMPilot создаст в нём отдельную папку для этой ВМ.",
                    )
                )

        folder.connect("changed", location)
        name.connect("changed", location)
        location()
    else:
        hint.set_text(str(vm.folder))
    page(tr("Hardware", "Оборудование"))
    spin("ram", tr("Memory, MiB", "Память, МиБ"), 128, 1048576, 256)
    spin("cores", tr("CPU cores", "Ядра процессора"), 1, 256, 1)
    if new and not source and not clone:
        spin("size", tr("Disk, GiB", "Диск, ГиБ"), 1, 65536, 8)
    combo(
        "disk_bus",
        tr("Disk controller", "Контроллер диска"),
        {"virtio": "VirtIO Block", "sata": "SATA / AHCI"},
    )
    combo(
        "gpu",
        tr("Graphics", "Видеокарта"),
        {
            "virtio-vga-gl": "VirtIO GPU · VirGL 3D (Linux)",
            "virtio-vga": "VirtIO GPU · 2D",
            "VGA": "Standard VGA",
            "qxl-vga": "QXL · SPICE",
        },
    )
    check("uefi", tr("Firmware", "Прошивка"), "UEFI (OVMF)")
    check("tpm", tr("Security", "Безопасность"), "TPM 2.0 (swtpm)")
    host_ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 2**20
    note(
        tr(
            f"Host: {os.cpu_count()} threads, {host_ram} MiB. VirGL requires a Linux guest with Mesa. Windows needs drivers for VirtIO.",
            f"Хост: {os.cpu_count()} потоков, {host_ram} МиБ. Для VirGL нужна гостевая Linux с Mesa. В Windows для VirtIO нужны драйверы.",
        )
    )
    page(tr("Network", "Сеть"))
    net = combo(
        "net",
        tr("Connection", "Подключение"),
        {
            "user": "NAT (SLIRP)",
            "bridge": tr("Bridge", "Сетевой мост"),
            "none": tr("Disconnected", "Отключено"),
        },
    )
    bridge = entry("bridge", tr("Bridge interface", "Интерфейс моста"))
    net.connect("changed", lambda w: bridge.set_sensitive(w.get_active_id() == "bridge"))
    net.emit("changed")
    combo(
        "nic",
        tr("Adapter", "Адаптер"),
        {"virtio-net-pci": "VirtIO Net", "e1000e": "Intel E1000e", "rtl8139": "Realtek RTL8139"},
    )
    note(
        tr(
            "NAT works without administrator rights. Bridged networking requires an existing bridge and permission to use qemu-bridge-helper.",
            "NAT работает без прав администратора. Для сетевого моста нужен существующий интерфейс и доступ к qemu-bridge-helper.",
        )
    )
    page(tr("Integration", "Интеграция"))
    check("sound", tr("Audio", "Звук"), "Intel HD Audio · SPICE")
    check("usb", "USB", tr("Enable USB redirection", "Разрешить перенаправление USB"))
    check(
        "clipboard",
        tr("Clipboard", "Буфер обмена"),
        tr("Share clipboard and allow file transfers", "Общий буфер и передача файлов"),
    )
    entry("share", tr("Shared folder", "Общая папка"), "dir")
    check("share_ro", "WebDAV", tr("Read only", "Только чтение"))
    note(
        tr(
            "Clipboard and automatic resolution require spice-vdagent in the guest. Install spice-webdavd for folder sharing. Leave the path empty to disable.",
            "Для буфера обмена и автоподбора разрешения установи в гостевой ОС spice-vdagent. Для общей папки нужен spice-webdavd. Пустой путь отключает доступ.",
        )
    )

    def preset(w):
        win = w.get_active_id().startswith("Windows")
        eleven = w.get_active_id() == "Windows 11"
        fields["disk_bus"].set_active_id("sata" if win else "virtio")
        fields["nic"].set_active_id("e1000e" if win else "virtio-net-pci")
        fields["gpu"].set_active_id("VGA" if win else ("virtio-vga-gl" if supports_gl() else "virtio-vga"))
        fields["tpm"].set_active(eleven)
        fields["uefi"].set_active(w.get_active_id() != "Windows 7")
        if "size" in fields:
            fields["size"].set_value(80 if win else 40)

    if not original:
        profile.connect("changed", preset)
        preset(profile)
    if readonly:
        for grid in tabs.get_children():
            grid.set_sensitive(False)
        d.show_all()
        d.run()
        d.destroy()
        return
    d.show_all()
    name.grab_focus()
    while d.run() == Gtk.ResponseType.OK:
        try:
            data = {k: fn() for k, fn in values.items()}
            if new:
                path = data.pop("folder")
                if not path or not Path(path).expanduser().is_dir():
                    tabs.set_current_page(0)
                    raise ValueError(
                        tr("Choose an existing parent folder.", "Выбери существующую папку для ВМ.")
                    )
                data["folder"] = Path(path).expanduser().resolve() / data["name"]
            result = replace(vm, **data)
            result.validate()
            if new and result.folder.exists():
                raise FileExistsError(str(result.folder))
            if result.iso and not Path(result.iso).is_file():
                raise FileNotFoundError(result.iso)
            if result.share and not Path(result.share).is_dir():
                raise FileNotFoundError(result.share)
            if result.gpu == "virtio-vga-gl" and not supports_gl():
                raise ValueError(
                    tr(
                        "VirGL needs a render node and DRI3 on X11. Choose VirtIO GPU 2D.",
                        "VirGL требует доступ к GPU и DRI3 на X11. Выбери VirtIO GPU 2D.",
                    )
                )
            if result.uefi:
                ovmf()
            if result.tpm and not shutil.which("swtpm"):
                raise ValueError(
                    tr(
                        "Install swtpm for TPM 2.0, or disable TPM on the Hardware tab.",
                        "Установи swtpm для TPM 2.0 или отключи TPM на вкладке «Оборудование».",
                    )
                )
            if result.ram >= host_ram or result.cores > (os.cpu_count() or 1):
                raise ValueError(
                    tr(
                        "Requested resources exceed host capacity.",
                        "Запрошено больше ресурсов, чем есть на хосте.",
                    )
                )
            d.destroy()
            return result
        except Exception as e:
            popup(d, tr("Check the settings", "Проверь параметры"), e)
    d.destroy()
