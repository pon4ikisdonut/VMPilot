"""Local QEMU supervisor. Only the current user can open the control sockets."""

import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


def runtime(vm):
    root = Path(os.getenv("XDG_RUNTIME_DIR", "/tmp")) / f"vmpilot-{os.getuid()}"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise PermissionError(str(root))
    directory = root / vm.uid
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def qmp(vm, cmd, **args):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(str(runtime(vm) / "qmp"))
        with sock.makefile("rb") as f:
            if "QMP" not in json.loads(f.readline()):
                raise RuntimeError("QMP handshake failed")
            for method, params in [("qmp_capabilities", {}), (cmd, args)]:
                sock.sendall(json.dumps({"execute": method, "arguments": params}).encode() + b"\n")
                while True:
                    line = f.readline()
                    if not line and method == "quit":
                        return
                    msg = json.loads(line)
                    if "error" in msg:
                        raise RuntimeError(msg["error"]["desc"])
                    if "return" in msg:
                        result = msg["return"]
                        break
            return result


def power_off(vm, timeout=6):
    """Power cut requested by the user. Wait for QEMU to release its monitor."""
    try:
        qmp(vm, "quit")
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
        # QEMU can close the socket before delivering the quit reply.
        pass
    deadline = time.monotonic() + timeout
    while status(vm) != "off":
        if time.monotonic() >= deadline:
            raise TimeoutError(f"QEMU: {vm.name} — quit timeout")
        time.sleep(0.1)
    return "off", None


def status(vm):
    try:
        return qmp(vm, "query-status")["status"]
    except (FileNotFoundError, ConnectionRefusedError):
        return "off"
    except (OSError, RuntimeError, ValueError):
        return "unknown"


CONSOLE_STATES = {"running", "paused", "io-error"}
LOW_SPACE = 1024**3


@dataclass(frozen=True)
class Storage:
    path: Path
    free: int | None
    reason: str = ""


def storage(vm, state):
    """Inspect the failing backend, without guessing ENOSPC from free space alone."""
    path, reason = vm.disk, ""
    if state == "io-error":
        try:
            blocks = qmp(vm, "query-block")
            failed = [b for b in blocks if b.get("io-status") in ("nospace", "failed")]
            if failed:
                block = next((b for b in failed if b["io-status"] == "nospace"), failed[0])
                reason = block["io-status"]
                filename = block.get("inserted", {}).get("file")
                if filename and filename.startswith("/"):
                    path = Path(filename)
        except (OSError, RuntimeError, ValueError):
            # Keep the console available even if this second QMP call fails.
            pass
    try:
        free = shutil.disk_usage(path.parent).free
    except OSError:
        free = None
    return Storage(path, free, reason)


def probe(vm):
    state = status(vm)
    return state, storage(vm, state) if state in CONSOLE_STATES else None


def ovmf():
    for folder, code, var in [
        ("/usr/share/edk2/x64", "OVMF_CODE.4m.fd", "OVMF_VARS.4m.fd"),
        ("/usr/share/edk2-ovmf/x64", "OVMF_CODE.4m.fd", "OVMF_VARS.4m.fd"),
        ("/usr/share/OVMF", "OVMF_CODE_4M.fd", "OVMF_VARS_4M.fd"),
        ("/usr/share/OVMF", "OVMF_CODE.fd", "OVMF_VARS.fd"),
        ("/usr/share/edk2/ovmf", "OVMF_CODE.fd", "OVMF_VARS.fd"),
        ("/usr/share/edk2/x64", "OVMF_CODE.fd", "OVMF_VARS.fd"),
    ]:
        a, b = Path(folder) / code, Path(folder) / var
        if a.is_file() and b.is_file():
            return a, b
    raise FileNotFoundError("OVMF firmware (edk2-ovmf)")


def esc(path):
    return str(path).replace(",", ",,")


def render_node():
    return next(
        (p for p in sorted(Path("/dev/dri").glob("renderD*")) if os.access(p, os.R_OK | os.W_OK)), None
    )


def command(vm):
    vm.validate()
    rt = runtime(vm)
    if not vm.disk.is_file():
        raise FileNotFoundError(str(vm.disk))
    if vm.iso and not Path(vm.iso).is_file():
        raise FileNotFoundError(vm.iso)
    if vm.share and not Path(vm.share).is_dir():
        raise FileNotFoundError(vm.share)
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise PermissionError("/dev/kvm")
    spice = f"unix=on,addr={esc(rt / 'spice')},disable-ticketing=on,playback-compression=off"
    if vm.gpu == "virtio-vga-gl":
        node = render_node()
        if not node:
            raise PermissionError("/dev/dri/renderD* (VirGL)")
        spice += f",gl=on,rendernode={node}"
    if not vm.clipboard:
        spice += ",disable-copy-paste=on,disable-agent-file-xfer=on"
    args = [
        "qemu-system-x86_64",
        "-name",
        esc(vm.name),
        "-uuid",
        str(uuid.UUID(vm.uid)),
        "-machine",
        "q35,accel=kvm",
        "-cpu",
        "host",
        "-smp",
        f"cores={vm.cores},sockets=1,threads=1",
        "-m",
        str(vm.ram),
        "-nodefaults",
        "-display",
        "none",
        "-device",
        vm.gpu,
        "-spice",
        spice,
        "-qmp",
        f"unix:{esc(rt / 'qmp')},server=on,wait=off",
        "-pidfile",
        str(rt / "pid"),
        "-boot",
        "menu=on" + (",once=d" if vm.boot_cd and vm.iso else ""),
        "-rtc",
        "base=localtime" if vm.profile.startswith("Windows") else "base=utc",
        "-drive",
        f"file={esc(vm.disk)},if=none,id=os,format=qcow2,discard=unmap,detect-zeroes=unmap",
        "-device",
        "virtio-blk-pci,drive=os" if vm.disk_bus == "virtio" else "ide-hd,drive=os,bus=ide.0",
        "-drive",
        "if=none,id=cd,media=cdrom,readonly=on" + (f",file={esc(vm.iso)},format=raw" if vm.iso else ""),
        "-device",
        "ide-cd,drive=cd,bus=ide.1,id=cdrom",
        "-device",
        "qemu-xhci,id=xhci",
        "-device",
        "usb-tablet",
        "-device",
        "virtio-serial-pci",
        "-chardev",
        "spicevmc,id=agent,name=vdagent",
        "-device",
        "virtserialport,chardev=agent,name=com.redhat.spice.0",
    ]
    if vm.uefi:
        code, template = ovmf()
        nvram = vm.folder / "nvram.fd"
        if not nvram.exists():
            shutil.copyfile(template, nvram)
        args += [
            "-drive",
            f"file={esc(code)},if=pflash,unit=0,format=raw,readonly=on",
            "-drive",
            f"file={esc(nvram)},if=pflash,unit=1,format=raw",
        ]
    if vm.net != "none":
        mac = "52:54:00:" + ":".join(vm.uid[i : i + 2] for i in (0, 2, 4))
        net = "user" if vm.net == "user" else "bridge,br=" + vm.bridge
        args += ["-netdev", net + ",id=net0", "-device", f"{vm.nic},netdev=net0,mac={mac}"]
    if vm.sound:
        args += [
            "-audiodev",
            "spice,id=snd",
            "-device",
            "ich9-intel-hda",
            "-device",
            "hda-duplex,audiodev=snd",
        ]
    if vm.usb:
        for i in range(3):
            args += [
                "-chardev",
                f"spicevmc,id=usb{i},name=usbredir",
                "-device",
                f"usb-redir,chardev=usb{i},id=redirect{i}",
            ]
    if vm.share:
        args += [
            "-chardev",
            "spiceport,id=dav,name=org.spice-space.webdav.0",
            "-device",
            "virtserialport,chardev=dav,name=org.spice-space.webdav.0",
        ]
    if vm.tpm:
        args += [
            "-chardev",
            f"socket,id=chrtpm,path={esc(rt / 'tpm')}",
            "-tpmdev",
            "emulator,id=tpm0,chardev=chrtpm",
            "-device",
            "tpm-tis,tpmdev=tpm0",
        ]
    return args


def start(vm):
    if status(vm) != "off":
        raise RuntimeError("QEMU is already active")
    rt = runtime(vm)
    args = command(vm)
    tpm = proc = None
    for filename in ("qmp", "spice", "tpm"):
        (rt / filename).unlink(missing_ok=True)
    log = vm.folder / "qemu.log"
    try:
        with log.open("wb") as out:

            def launch(argv, cwd=None):
                return subprocess.Popen(
                    argv, stdin=subprocess.DEVNULL, stdout=out, cwd=cwd, stderr=out, start_new_session=True
                )

            if vm.tpm:
                state = vm.folder / "tpm"
                state.mkdir(mode=0o700, exist_ok=True)
                tpm = launch(
                    [
                        "swtpm",
                        "socket",
                        "--tpm2",
                        "--tpmstate",
                        "dir=.",
                        "--ctrl",
                        f"type=unixio,path={rt / 'tpm'}",
                        "--terminate",
                    ],
                    cwd=state,
                )
                for _ in range(100):
                    if (rt / "tpm").exists() or tpm.poll() is not None:
                        break
                    time.sleep(0.02)
                if not (rt / "tpm").exists():
                    raise RuntimeError(log.read_text() or "swtpm timeout")
            proc = launch(args)
            for _ in range(200):
                if proc.poll() is not None:
                    raise RuntimeError(log.read_text(errors="replace")[-3000:] or "QEMU exited")
                if (rt / "spice").exists() and status(vm) in CONSOLE_STATES:
                    return proc, tpm
                time.sleep(0.05)
            raise TimeoutError(str(log))
    except Exception:
        for child in (proc, tpm):
            if child and child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
        raise


def media(vm, path):
    if path:
        qmp(vm, "blockdev-change-medium", id="cdrom", filename=path, format="raw")
    else:
        qmp(vm, "eject", id="cdrom")
