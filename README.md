# VMPilot

[Русская инструкция](README.ru.md) · [MIT](LICENSE)

VMPilot is a desktop manager for local x86-64 QEMU/KVM virtual machines on Linux. Pick a directory, attach an installer ISO and boot into an embedded SPICE console. Each machine gets its own tab. The interface starts in Russian. Use **Язык → English** to switch instantly.

![VMPilot home with three example VM profiles](docs/home-en.png)

## Run on Artix or Arch Linux

Enable hardware virtualization in the host firmware. Your user needs read/write access to `/dev/kvm`. Launch VMPilot as your regular user.

```sh
sudo pacman -S --needed git python python-gobject gtk3 librsvg adwaita-icon-theme qemu-desktop qemu-img spice-gtk edk2-ovmf swtpm virglrenderer mesa
git clone https://github.com/pon4ikisdonut/VMPilot.git
cd VMPilot
./run.sh
```

Run `./install.sh` to add a launcher to the desktop menu and `~/.local/bin/vmpilot`. Rerun it after updating the checkout. The installer copies code and assets into `$XDG_DATA_HOME/vmpilot` (default `~/.local/share/vmpilot`). No system services are required.

Other Linux distributions need Python 3.10+, PyGObject, GTK 3, the SpiceClientGtk 3.0 and SpiceClientGLib 2.0 typelibs, Adwaita icons, the GdkPixbuf SVG loader (librsvg2-common on Ubuntu), QEMU with SPICE, USB redirection and user networking, and qemu-img. OVMF supplies UEFI. Software TPM 2.0 uses swtpm. VirGL requires QEMU's virtio-vga-gl, virglrenderer and a working host graphics driver.

## First boot

1. Choose **Create a new VM**, enter a name and choose a parent directory. VMPilot creates a separate subdirectory. The sparse QCOW2 disk grows as the guest writes to it. Leave room for snapshots.
2. Select the guest profile before customizing hardware. Attach an ISO, check the boot preference and review RAM, CPU cores and graphics. Windows profiles use SATA and Intel E1000e. Windows 11 also selects UEFI and TPM. Secure Boot keys are not provisioned automatically.
3. Press **Ctrl+B** to start. After installation, eject the ISO from the Virtual Machine menu. **Ctrl+Alt** releases captured input. **F11** toggles full screen. **Ctrl+Alt+Insert** sends Ctrl+Alt+Del.
4. Install spice-vdagent in compatible guests for clipboard and automatic resize. Folder sharing uses spice-webdavd and defaults to read-only. USB redirection requires host device permissions. NAT works without a bridge. Bridged networking needs an existing interface and qemu-bridge-helper permissions.

### Stretch and type clipboard text

**Display → Stretch to fill window** fills both axes by default. Turn it off to keep the original aspect ratio. VMPilot remembers your choice.

Focus a field inside the guest, release the pointer with **Ctrl+Alt**, then press **Ctrl+V** in VMPilot. The toolbar paste button also types the clipboard using the virtual keyboard. This works without a guest agent. A captured pointer leaves the shortcut to the guest. The library search field keeps normal paste behavior.

- Use a US English guest layout, or enable **Virtual Machine → Type using Russian guest layout** when the guest uses Russian. The setting maps keys without changing the guest's layout.
- With the Linux profile and US layout, non-ASCII text uses Ctrl+Shift+U in applications that support Unicode input. In installers and text consoles, stick to characters on the active guest layout.
- Press **Esc** to cancel. Switching tabs or leaving the window stops typing. Text containing line breaks or tabs requires confirmation because Enter may submit a command. VMPilot never appends Enter.

### Linux 3D

Select **Hardware → VirtIO GPU · VirGL 3D**. The host needs an accessible DRM render node and DRI3 under X11. The guest needs the virtio_gpu kernel driver and Mesa. Run `glxinfo -B` inside a graphical guest and look for `virgl` in the renderer. Use VirtIO GPU 2D if GL initialization fails. Windows 3D acceleration and GPU passthrough are outside this release.

## Power controls

The power button requests an orderly ACPI shutdown. If the VM is still running after 10 seconds, check for a prompt in the guest. Some installers and unresponsive guests ignore ACPI.

The red square **Force power off** cuts power to the selected VM after confirmation, even while paused. Unsaved data may be lost. VMPilot never forces a shutdown on a timer.

## Storage and lifecycle

- Open a trusted `machine.vmpilot` to register an existing directory. Import converts a trusted QCOW2, VMDK, VDI, raw, VHD or VHDX image into an independent QCOW2 copy. Match the source firmware and storage controller. A VMX file is not imported. Never open untrusted images, configuration files or machine directories.
- Closing a tab detaches the console. QEMU can stay running after the app exits. Reopen the machine to reconnect during the same host login. Shut guests down before logging out, moving files or powering down the host.
- **Ctrl+P** pauses in RAM. **Ctrl+M** manages powered-off disk snapshots with UEFI and TPM state. Restoring discards newer guest changes. Full clones copy the current disk and firmware state, including any TPM secrets, and receive new UUIDs and MAC addresses. Keep independent backups.
- The catalogue is in `~/.config/vmpilot/library.json` unless XDG_CONFIG_HOME overrides it. Removing a machine from the library keeps its files. QEMU logs go to `qemu.log` in the VM directory. QMP and SPICE use private local Unix sockets.

## Development

This early release supports one system disk, one optical drive and one network adapter per VM. It has no live memory snapshots or persistent suspend. The desktop uses Python and GTK. QEMU/KVM executes guests, and spice-gtk handles display and input.

```sh
python3 -m unittest discover -s tests -v
VMPILOT_KVM_TEST=1 VMPILOT_UI_TEST=1 xvfb-run -a python3 -m unittest discover -s tests -v
```

The first command needs qemu-img and qemu-io. The second also needs Xvfb, xauth and KVM. It creates disposable machines. The Windows test checks emulated devices without installing Windows.
