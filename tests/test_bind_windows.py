"""在临时目录模拟 Windows 挂载与 root 身份，不启动 WSL 或 Windows 文件。"""

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
LOADER = SourceFileLoader("bind_windows", str(PROJECT / "assets/base/debian13-agent-bind-windows"))
helper = module_from_spec(spec_from_loader(LOADER.name, LOADER))
LOADER.exec_module(helper)


def as_root(info):
    return SimpleNamespace(st_uid=0, st_gid=0, st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino)


class BindingTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="agent-bind.")))
        self.etc = self.base / "etc"
        self.etc.mkdir()
        self.link = self.etc / helper.ROOT.name
        self.marker = self.etc / helper.MARKER.name
        self.marker.write_bytes(b"debian13-agent-v1\n")
        self.marker.chmod(0o644)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        for relative in helper.TARGETS:
            (self.bin / Path(relative).name).symlink_to(self.link / relative)
        self.enterContext(patch.multiple(helper, ROOT=self.link, MARKER=self.marker, BIN=self.bin))
        self.enterContext(patch.object(helper, "os", wraps=os, O_NOFOLLOW=os.O_NOFOLLOW, O_NONBLOCK=os.O_NONBLOCK))
        helper.os.getuid.return_value = helper.os.geteuid.return_value = 0
        helper.os.fstat.side_effect = lambda fd: as_root(os.fstat(fd))
        lstat = Path.lstat
        self.enterContext(patch.object(Path, "lstat", lambda path: as_root(lstat(path))))
        self.enterContext(patch.dict(os.environ, PATH=str(self.base)))
        self.raw = r"D:\My Windows"
        self.mount = self.base / "custom mount" / "d" / "My Windows"
        self.files(self.mount)
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.run.return_value.stdout = f"{self.mount}\n".encode()

    def files(self, mount):
        for relative in helper.TARGETS:
            entry = mount / relative
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text("not a program")
            entry.chmod(0o755)

    def test_bind_idempotent_and_rebind_without_old_mount(self):
        helper.bind([self.raw])
        self.run.assert_called_once_with(["/usr/bin/wslpath", "-u", self.raw], cwd="/",
                                         stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                         capture_output=True, check=True, timeout=10)
        self.assertEqual(self.link.readlink(), self.mount)
        old = self.link.lstat()
        helper.bind([self.raw])
        self.assertTrue(os.path.samestat(old, self.link.lstat()))
        target = self.base / "other" / "Windows"
        self.mount.rename(self.base / "unmounted")
        self.files(target)
        self.run.return_value.stdout = f"{target}\n".encode()
        with self.assertRaisesRegex(ValueError, "--rebind"):
            helper.bind([r"E:\Windows"])
        self.assertEqual(self.link.readlink(), self.mount)
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            helper.bind(["--rebind", r"E:\Windows"])
        self.assertTrue(os.path.samestat(old, self.link.lstat()))
        self.assertEqual(set(self.etc.iterdir()), {self.marker, self.link, helper.receipt(old)})
        helper.bind(["--rebind", r"E:\Windows"])
        self.assertEqual(self.link.readlink(), target)
        self.assertEqual(set(self.etc.iterdir()), {self.marker, self.link, helper.receipt(self.link.lstat())})

    def test_invalid_or_missing_targets_preserve_binding(self):
        helper.bind([self.raw])
        old = self.link.lstat()
        for relative in helper.TARGETS:
            entry = self.mount / relative
            entry.unlink()
            with self.assertRaisesRegex(ValueError, entry.name):
                helper.bind(["--rebind", self.raw])
            self.files(self.mount)
        for invalid in (b"", b"relative\n", b"/first\n/second\n", b"/no-such-mount\n"):
            self.run.return_value.stdout = invalid
            with self.assertRaises(ValueError):
                helper.bind(["--rebind", self.raw])
        self.run.side_effect = subprocess.TimeoutExpired("wslpath", 10)
        with self.assertRaisesRegex(ValueError, "转换失败"):
            helper.bind(["--rebind", self.raw])
        self.assertTrue(os.path.samestat(old, self.link.lstat()))

    def test_missing_entries_stop_first_bind_before_conversion(self):
        for relative in helper.TARGETS:
            entry = self.bin / Path(relative).name
            with self.subTest(entry=entry):
                entry.unlink()
                with self.assertRaisesRegex(ValueError, "入口缺失") as error:
                    helper.bind([self.raw])
                self.assertIn(str(entry), str(error.exception))
                self.assertFalse(os.path.lexists(entry))
                self.assertEqual(list(self.etc.iterdir()), [self.marker])
                entry.symlink_to(self.link / relative)
        self.run.assert_not_called()

    def test_changed_entry_blocks_repeat_and_rebind(self):
        helper.bind([self.raw])
        old = self.link.lstat()
        self.run.reset_mock()
        target = self.base / "new"
        self.files(target)
        entry = self.bin / "cmd.exe"
        for args in ([self.raw], ["--rebind", r"E:\Windows"]):
            self.run.return_value.stdout = f"{self.mount if len(args) == 1 else target}\n".encode()
            for fault in ("普通文件", "改指", "相对路径", "st_uid", "st_gid"):
                with self.subTest(args=args, fault=fault):
                    entry.unlink()
                    if fault == "普通文件":
                        entry.write_text("other")
                    elif fault == "改指":
                        entry.symlink_to(self.mount / "System32/cmd.exe")
                    elif fault == "相对路径":
                        entry.symlink_to(os.path.relpath(self.link / "System32/cmd.exe", self.bin))
                    else:
                        entry.symlink_to(self.link / "System32/cmd.exe")
                    info = entry.lstat()
                    if fault in ("st_uid", "st_gid"):
                        setattr(info, fault, 1000)
                    lstat = Path.lstat
                    with (patch.object(Path, "lstat", lambda path: info if path == entry else lstat(path)),
                          self.assertRaisesRegex(ValueError, "cmd.exe")):
                        helper.bind(args)
                    self.assertTrue(os.path.samestat(info, entry.lstat()))
                    self.assertTrue(os.path.samestat(old, self.link.lstat()))
                    self.assertEqual(set(self.etc.iterdir()), {self.marker, self.link, helper.receipt(old)})
        self.run.assert_not_called()

    def test_unmanaged_objects_never_replaced(self):
        self.link.symlink_to(self.mount)
        for args in ([self.raw], ["--rebind", self.raw]):
            with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
                helper.bind(args)
        self.assertEqual(self.link.readlink(), self.mount)
        self.link.unlink()
        self.link.write_text("other")
        with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            helper.bind(["--rebind", self.raw])
        self.assertEqual(self.link.read_text(), "other")

    def test_root_marker_and_argument_contract(self):
        for args in ([], ["--rebind"], ["--bad", self.raw], ["relative"], [r"D:\..\Windows"]):
            with self.assertRaises(ValueError):
                helper.bind(args)
        helper.os.geteuid.return_value = 1000
        with self.assertRaisesRegex(ValueError, "root"):
            helper.bind([self.raw])
        helper.os.geteuid.return_value = 0
        self.marker.write_text("other")
        with self.assertRaisesRegex(ValueError, "标记"):
            helper.bind([self.raw])
        self.run.assert_not_called()
        self.assertFalse(os.path.lexists(self.link))
