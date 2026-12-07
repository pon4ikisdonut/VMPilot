import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vmpilot import engine
from vmpilot.model import VM, Library, image, info


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vm = VM(self.root / "VM, 1", "Test, 1", size=1, ram=512, uefi=False)
        self.vm.create()

    def test_failed_device_is_not_assumed_to_be_out_of_space(self):
        blocks = [
            {"device": "os", "io-status": "ok"},
            {"device": "cd", "io-status": "failed", "inserted": {"file": str(self.root / "dvd.iso")}},
        ]
        with patch.object(engine, "qmp", return_value=blocks):
            report = engine.storage(self.vm, "io-error")
        self.assertEqual(report.path, self.root / "dvd.iso")
        self.assertEqual(report.reason, "failed")

    def test_io_error_survives_lost_block_query(self):
        with patch.object(engine, "qmp", side_effect=[{"status": "io-error"}, TimeoutError()]):
            state, disk = engine.probe(self.vm)
        self.assertIn(state, engine.CONSOLE_STATES)
        self.assertEqual(disk.path, self.vm.disk)
        self.assertEqual(disk.reason, "")

    def test_catalogue(self):
        path = self.root / "library.json"
        lib = Library(path)
        lib.add(self.vm)
        self.assertEqual(Library(path).vms[self.vm.uid], self.vm)
        lib.remove(self.vm)
        self.assertTrue(self.vm.disk.exists())
        self.assertEqual(Library(path).vms, {})

    def test_duplicate_creation_is_non_destructive(self):
        with self.assertRaises(FileExistsError):
            self.vm.create()
        self.assertEqual(info(self.vm.disk)["format"], "qcow2")

    def test_snapshot_and_clone(self):
        vm = self.vm
        var = vm.folder / "nvram.fd"
        var.write_bytes(b"before")
        vm.snapshot("create", "Точка 1")
        var.write_bytes(b"after")
        subprocess.run(
            ["qemu-io", "-f", "qcow2", "-c", "write -P 0xff 0 512", vm.disk], check=True, capture_output=True
        )
        self.assertEqual(vm.snapshots()[0]["name"], "Точка 1")
        vm.snapshot("restore", "Точка 1")
        self.assertEqual(var.read_bytes(), b"before")
        subprocess.run(
            ["qemu-io", "-f", "qcow2", "-c", "read -P 0 0 512", vm.disk], check=True, capture_output=True
        )
        vm.snapshot("delete", "Точка 1")
        self.assertFalse(vm.snapshots())
        clone = VM(self.root / "clone", "clone")
        clone.create(vm.disk, vm)
        self.assertNotEqual(vm.uid, clone.uid)
        self.assertNotIn("backing-filename", info(clone.disk))
        self.assertEqual((clone.folder / "nvram.fd").read_bytes(), b"before")

    def test_import(self):
        src = self.root / "original.vmdk"
        image("create", "-f", "vmdk", src, "2G")
        before = src.read_bytes()
        vm = VM(self.root / "copy", "copy")
        vm.create(src)
        self.assertEqual(vm.size, 2)
        self.assertEqual(src.read_bytes(), before)
        self.assertEqual(info(vm.disk)["format"], "qcow2")

    def test_reject_paths(self):
        with self.assertRaises(ValueError):
            self.vm.snapshot("create", "../bad")
        self.vm.name = "../bad"
        with self.assertRaises(ValueError):
            self.vm.save()


@unittest.skipUnless(os.getenv("VMPILOT_KVM_TEST") == "1", "opt-in KVM integration")
class KVM(unittest.TestCase):
    def boot(self, **opts):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        vm = VM(path / "VM, 2", "Test, VM", size=1, ram=512, **opts)
        vm.create()
        qemu, tpm = engine.start(vm)
        try:
            self.assertTrue(engine.qmp(vm, "query-kvm")["enabled"])
            self.assertTrue(engine.qmp(vm, "query-spice")["enabled"])
            self.assertEqual(engine.status(vm), "running")
            engine.qmp(vm, "stop")
            self.assertEqual(engine.status(vm), "paused")
            engine.qmp(vm, "cont")
            iso = path / "media.iso"
            iso.write_bytes(bytes(65536))
            engine.media(vm, str(iso))
            engine.media(vm, "")
            if vm.tpm:
                self.assertTrue(engine.qmp(vm, "query-tpm"))
        finally:
            engine.qmp(vm, "quit")
            qemu.wait(timeout=6)
            if tpm:
                tpm.wait(timeout=6)
        self.assertEqual(engine.status(vm), "off")

    def test_linux(self):
        self.boot(uefi=False)

    @unittest.skipUnless(engine.render_node(), "needs GPU")
    def test_virgl(self):
        self.boot(gpu="virtio-vga-gl")

    @unittest.skipUnless(shutil.which("swtpm"), "needs swtpm")
    def test_windows_hardware(self):
        self.boot(profile="Windows 11", uefi=True, tpm=True, gpu="VGA", disk_bus="sata", nic="e1000e")
