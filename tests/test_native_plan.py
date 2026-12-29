"""仅检查草案和普通用户的匿名快照；不下载、解包、执行缓存内容或运行探针。"""

import hashlib
import importlib.util
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("native_plan", ROOT / "lib/native_plan.py")
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)


class PlanTests(unittest.TestCase):
    def setUp(self):
        for name in ("getuid", "geteuid", "getgid", "getegid"):
            self.enterContext(patch.object(P.os, name, return_value=1000))

    def test_separate_identity(self):
        base, core = P.draft("baseline"), P.draft("core")
        docker = runpy.run_path(str(ROOT / "lib/seed_oci.py"))["recipe"]("debian-13")
        self.assertEqual(len({docker, P.digest(base), P.digest(core)}), 3)
        self.assertEqual(core["baseline_draft_sha256"], P.digest(base))
        self.assertEqual(len(core["unverified_bundles"]), 2)
        for record in (base, core):
            self.assertFalse(record["executable"])
            self.assertIsNone(record["runtime_sha256"])
            self.assertNotIn("archive_sha256", record)
            self.assertNotIn("assembly", record)
            self.assertFalse(record["unverified_bundles"].keys() & record["cache_sha256"].keys())
        self.assertEqual(P.digest(base), P.digest(P.draft("baseline")))
        self.assertNotEqual(P.digest(base), P.digest(dict(base, cache_sha256={})))
        with self.assertRaises(ValueError):
            P.draft("ubuntu-24.04")

    def test_no_launch(self):
        with patch("subprocess.Popen", side_effect=AssertionError), patch("socket.socket", side_effect=AssertionError), \
                patch("builtins.print") as output:
            P.main(["plan"])
            self.assertIn("未授权执行", output.call_args.args[0])
            for argv in ([], ["build"], ["audit", "--run"], ["plan", "core"], ["--publish"]):
                with self.assertRaises(SystemExit):
                    P.main(argv)

    def test_identity(self):
        for uid, euid in ((1000, 0), (0, 0)):
            with self.subTest(uid=uid, euid=euid), patch.object(P.os, "getuid", return_value=uid), \
                    patch.object(P.os, "geteuid", return_value=euid), patch.object(P.os, "memfd_create", create=True) as create, \
                    patch.object(P.runpy, "run_path") as load:
                for mode in ("plan", "audit"):
                    with self.assertRaises(ValueError):
                        P.main([mode])
                with self.assertRaises(ValueError), P.snapshot(Path("/"), {"base": "0" * 64}):
                    self.fail()
                create.assert_not_called()
                load.assert_not_called()

    def test_check_sources_before_loading(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(P, "ROOT", Path(tmp)), \
                patch.object(P.runpy, "run_path") as load:
            for name in P.SYSTEM + P.CORE:
                path = P.ROOT / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
            item = P.ROOT / "assets/apps/provision.py"
            item.rename(item.with_suffix(".other"))
            item.symlink_to("provision.other")
            with self.assertRaises(ValueError):
                P.draft("core")
            load.assert_not_called()


@unittest.skipUnless(hasattr(os, "memfd_create") and os.getuid() and os.getgid(), "需要支持 memfd 的普通用户环境")
class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        (self.root / "system").mkdir(mode=0o700)
        self.leaf = self.root / "system/test.deb"
        self.leaf.write_bytes(b"fixture")
        self.leaf.chmod(0o600)
        self.inventory = {"system/test.deb": hashlib.sha256(b"fixture").hexdigest()}

    def reject(self, inventory):
        with self.assertRaises((ValueError, OSError)), P.snapshot(self.root, inventory):
            self.fail("异常输入不应进入交接作用域")

    def test_sealed_and_closed(self):
        (self.root / "base.wsl").write_bytes(b"base")
        (self.root / "base.wsl").chmod(0o600)
        self.inventory["base.wsl"] = hashlib.sha256(b"base").hexdigest()
        with self.assertRaisesRegex(RuntimeError, "模拟中断"):
            with P.snapshot(self.root, self.inventory) as (fd, index):
                self.assertFalse(os.get_inheritable(fd))
                self.assertEqual(index, {"base.wsl": (0, 4), "system/test.deb": (4, 7)})
                self.leaf.write_bytes(b"changed")
                self.assertEqual(os.pread(fd, 11, 0), b"basefixture")
                for action in (lambda: os.pwrite(fd, b"x", 0), lambda: os.ftruncate(fd, 0),
                               lambda: os.fchmod(fd, 0o700)):
                    with self.assertRaises(OSError):
                        action()
                raise RuntimeError("模拟中断")
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_unsafe_cache(self):
        for path in ("../other", "/abs", "apps/../test", "system/secret.bundle", "other/x"):
            self.reject({path: "0" * 64})
        self.reject({"system/test.deb": "0" * 64})
        with patch.object(P, "MAX_BYTES", 6):
            self.reject(self.inventory)
        os.link(self.leaf, self.root / "copy")
        self.reject(self.inventory)
        self.leaf.unlink()
        self.leaf.symlink_to("../copy")
        self.reject(self.inventory)
        self.leaf.unlink()
        os.mkfifo(self.leaf)
        self.reject(self.inventory)
        self.leaf.unlink()
        self.leaf.parent.rename(self.root / "replaced")
        self.leaf.parent.symlink_to("replaced")
        self.reject(self.inventory)

    def test_noble_tools(self):
        (self.root / "tools").mkdir(mode=0o700)
        path = self.root / "tools/tool.tar.gz"
        path.write_bytes(b"locked")
        path.chmod(0o600)
        with P.snapshot(self.root, {"tools/tool.tar.gz": hashlib.sha256(b"locked").hexdigest()}) as (fd, index):
            self.assertEqual(index, {"tools/tool.tar.gz": (0, 6)})
            self.assertEqual(os.pread(fd, 6, 0), b"locked")
        self.reject({"tools/a.bundle": "0" * 64})
        self.reject({"tools/sub/x": "0" * 64})

    def test_independent_bundles_share_seal(self):
        source = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pins = {}
        for key, rev in runpy.run_path(str(ROOT / "lib/native_inputs.py"))["bundles"]().items():
            path = source / Path(key).name
            path.write_bytes(rev.encode())
            path.chmod(0o600)
            pins[key] = hashlib.sha256(rev.encode()).hexdigest()

        def snapshot(folder=source):
            return P.snapshot(self.root, self.inventory, bundle_source=folder, bundle_pins=pins)

        with self.assertRaises(ValueError), snapshot(None):
            self.fail()
        with self.assertRaises(ValueError), P.snapshot(self.root, self.inventory, bundle_source=source):
            self.fail()
        with patch.object(P, "BUNDLE_LIMIT", 39), self.assertRaises(ValueError), snapshot():
            self.fail()
        with patch.object(P, "MAX_BYTES", 86), self.assertRaises(ValueError), snapshot():
            self.fail()
        with patch.object(P, "CACHE", source), self.assertRaises(ValueError), snapshot():
            self.fail()
        with patch.object(P, "NOBLE_CACHE", source), self.assertRaises(ValueError), snapshot():
            self.fail()
        with patch.object(P, "CACHE", source), self.assertRaises(ValueError), snapshot(Path("/" + str(source))):
            self.fail()
        with snapshot() as (fd, offsets):
            self.assertEqual(offsets.keys(), self.inventory.keys() | pins.keys())
            self.assertEqual(os.fstat(fd).st_size, 87)
            for name, digest in pins.items():
                (source / Path(name).name).write_bytes(b"changed")
                start, size = offsets[name]
                self.assertEqual(hashlib.sha256(os.pread(fd, size, start)).hexdigest(), digest)
                with self.assertRaises(OSError):
                    os.pwrite(fd, b"x", start)
        with self.assertRaises(ValueError), snapshot():
            self.fail()

    def test_no_unsafe_fallback(self):
        with patch.object(P.fcntl, "fcntl", return_value=0):
            self.reject(self.inventory)
        with patch.object(P.os, "memfd_create", side_effect=OSError):
            self.reject(self.inventory)
        self.root.chmod(0o777)
        self.reject(self.inventory)
