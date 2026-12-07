"""Portable VM directories and a small per-user catalogue."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG = Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config")) / "vmpilot" / "library.json"
DEFAULT_ROOT = Path.home() / "Virtual Machines"
MANIFEST = "machine.vmpilot"
DISK = "disk.qcow2"
PROFILES = ["Linux", "Windows 11", "Windows 10", "Windows 7", "Other x86_64"]


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        try:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def image(*args):
    p = subprocess.run(["qemu-img", *args], capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or "qemu-img failed")
    return p.stdout


def info(path):
    return json.loads(image("info", "--output=json", path))


@dataclass
class VM:
    folder: Path
    name: str
    profile: str = "Linux"
    ram: int = 4096
    cores: int = 2
    size: int = 40
    iso: str = ""
    uefi: bool = True
    tpm: bool = False
    disk_bus: str = "virtio"
    gpu: str = "virtio-vga"
    net: str = "user"
    bridge: str = "br0"
    nic: str = "virtio-net-pci"
    sound: bool = True
    usb: bool = True
    clipboard: bool = True
    share: str = ""
    share_ro: bool = True
    boot_cd: bool = False
    notes: str = ""
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def path(self):
        return self.folder / MANIFEST

    @property
    def disk(self):
        return self.folder / DISK

    def validate(self):
        if not self.name.strip() or self.name in (".", "..") or "/" in self.name or "\0" in self.name:
            raise ValueError("Invalid VM name")
        if uuid.UUID(self.uid).hex != self.uid:
            raise ValueError("Invalid UUID")
        for key, options in dict(
            profile=PROFILES,
            disk_bus=["virtio", "sata"],
            gpu=["virtio-vga", "VGA", "qxl-vga", "virtio-vga-gl"],
            net=["user", "bridge", "none"],
            nic=["virtio-net-pci", "e1000e", "rtl8139"],
        ).items():
            if getattr(self, key) not in options:
                raise ValueError(key)
        if self.net == "bridge" and not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", self.bridge):
            raise ValueError("Invalid bridge")
        if not (128 <= self.ram <= 1048576 and 1 <= self.cores <= 256 and 1 <= self.size <= 65536):
            raise ValueError("Invalid CPU, memory or disk size")
        if self.tpm and not self.uefi:
            raise ValueError("TPM requires UEFI in this profile")

    def save(self):
        self.validate()
        data = asdict(self)
        del data["folder"]
        write_json(self.path, data)

    @classmethod
    def load(cls, path):
        if path.name != MANIFEST:
            raise ValueError(f"Select {MANIFEST}")
        data = json.loads(path.read_text())
        vm = cls(folder=path.parent, **data)
        vm.validate()
        for item in (
            vm.disk,
            vm.folder / "qemu.log",
            vm.folder / "nvram.fd",
            vm.folder / "tpm",
            vm.folder / "snapshots",
        ):
            if item.is_symlink():
                raise ValueError(f"Unexpected symbolic link: {item}")
        return vm

    def create(self, source=None, clone=None):
        self.validate()
        self.folder.mkdir(parents=True, exist_ok=False, mode=0o700)
        try:
            if source:
                meta = info(source)
                if meta["format"] not in ("qcow2", "raw", "vmdk", "vdi", "vpc", "vhdx"):
                    raise ValueError(meta["format"])
                self.size = max(1, (meta["virtual-size"] + 2**30 - 1) // 2**30)
                image("convert", "-f", meta["format"], "-O", "qcow2", source, self.disk)
            else:
                image("create", "-f", "qcow2", self.disk, f"{self.size}G")
            if clone:
                copy_state(clone.folder, self.folder)
            self.save()
        except Exception:
            shutil.rmtree(self.folder)
            raise

    def snapshots(self):
        return info(self.disk).get("snapshots", [])

    def snapshot(self, op, tag):
        if not re.fullmatch(r"[\w .-]{1,80}", tag) or tag in (".", "..") or tag.isdecimal():
            raise ValueError("Use a non-numeric name with letters, digits, spaces, dots, _ or -")
        state = self.folder / "snapshots" / tag
        if op == "create":
            state.mkdir(mode=0o700, parents=True, exist_ok=False)
            try:
                copy_state(self.folder, state)
                write_json(state / "state.json", {"uefi": self.uefi, "tpm": self.tpm})
                image("snapshot", "-c", tag, self.disk)
            except Exception:
                shutil.rmtree(state)
                raise
        elif op == "restore":
            saved = json.loads((state / "state.json").read_text())
            if saved != {"uefi": self.uefi, "tpm": self.tpm}:
                raise ValueError("UEFI / TPM settings differ from snapshot")
            image("snapshot", "-a", tag, self.disk)
            copy_state(state, self.folder, replace=True)
        elif op == "delete":
            image("snapshot", "-d", tag, self.disk)
            if state.is_dir():
                shutil.rmtree(state)
        else:
            raise ValueError(op)


def copy_state(src, dst, replace=False):
    for name in ("nvram.fd", "tpm"):
        old, new = src / name, dst / name
        if replace and new.exists():
            shutil.rmtree(new) if new.is_dir() else new.unlink()
        if old.is_dir():
            shutil.copytree(old, new)
        elif old.is_file():
            shutil.copyfile(old, new)


class Library:
    def __init__(self, path=CONFIG):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {}
        self.paths = [Path(p) for p in self.data.get("paths", [])]
        self.root = Path(self.data.get("root", DEFAULT_ROOT))
        self.vms = {}
        self.errors = []
        for p in self.paths:
            try:
                vm = VM.load(p)
                self.vms[vm.uid] = vm
            except Exception as e:
                self.errors.append(f"{p}: {e}")

    def save(self):
        self.data.update(paths=list(map(str, self.paths)), root=str(self.root))
        write_json(self.path, self.data)

    def add(self, vm):
        if vm.uid in self.vms and self.vms[vm.uid].path != vm.path:
            raise ValueError("Duplicate machine UUID")
        self.vms[vm.uid] = vm
        if vm.path not in self.paths:
            self.paths.append(vm.path)
        self.root = vm.folder.parent
        self.save()

    def remove(self, vm):
        self.paths.remove(vm.path)
        del self.vms[vm.uid]
        self.save()
