"""合成层的独立信任、受限命令及物理写入范围，不访问原始缓存或候选。"""

import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
LAYER = runpy.run_path(str(ROOT / "lib/archive_runtime.py"))
SANDBOX = runpy.run_path(str(ROOT / "lib/archive_sandbox.py"))
BACKEND = LAYER["BACKEND"]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="runtime-test.")))
        self.layer = self.work / "layer"
        self.layer.mkdir()
        self.manifest = self.layer / LAYER["MANIFEST"]
        self.files = {}
        for name in LAYER["FILES"].values():
            (self.layer / name).write_bytes(b"fixture")
            self.files[name] = {"sha256": hashlib.sha256(b"fixture").hexdigest()}
        self.original = LAYER["metadata"](self.files)
        self.manifest.write_bytes(self.original)
        self.sha = hashlib.sha256(self.original).hexdigest()

    def test_external_digest_before_reading_artifacts(self):
        verify = LAYER["verify"]
        inspect = Mock(side_effect=lambda path, role: self.files[path.name])
        with patch.dict(verify.__globals__, inspect=inspect):
            for index, bad in enumerate(("", "0" * 64, "x" * 64)):
                with self.assertRaises(ValueError):
                    verify(self.layer, bad, self.work / str(index))
            self.manifest.write_bytes(self.original + b"\n")
            with self.assertRaises(ValueError):
                verify(self.layer, self.sha, self.work / "changed")
            inspect.assert_not_called()
            self.manifest.write_bytes(self.original)
            snapshot = verify(self.layer, self.sha, self.work / "ok")
            item = next(iter(self.files))
            (self.layer / item).write_bytes(b"changed")
            self.assertEqual((snapshot / item).read_bytes(), b"fixture")
            with self.assertRaises(ValueError):
                verify(self.layer, self.sha, self.work / "bad")

    def test_reject_wrong_metadata_even_with_matching_digest(self):
        for field in ("format", "recipe", "npm", "node", "native_sha256", "platform", "better_paseo", "magpie", "trees"):
            data = json.loads(self.original)
            data[field] = {}
            bad = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
            self.manifest.write_bytes(bad)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "配方"):
                LAYER["verify"](self.layer, hashlib.sha256(bad).hexdigest(), self.work / field)

    def test_reject_link_and_extra_files(self):
        (self.layer / "extra").touch()
        with self.assertRaises(ValueError):
            LAYER["verify"](self.layer, self.sha, self.work / "extra")
        (self.layer / "extra").unlink()
        original = self.manifest.rename(self.work / "external")
        self.manifest.symlink_to(original)
        with self.assertRaises(ValueError):
            LAYER["verify"](self.layer, self.sha, self.work / "link")

    def test_tree_and_native_integrity(self):
        tree = self.work / "tree"
        tree.mkdir()
        (tree / "index").write_bytes(b"not a plugin")
        archive = self.work / "output.tar.gz"
        LAYER["pack"](tree, archive)
        for role in LAYER["FILES"]:
            with self.assertRaises(ValueError):
                LAYER["inspect"](archive, role)
        with self.assertRaisesRegex(ValueError, "ABI"):
            LAYER["check_native"](next(iter(LAYER["NATIVE"])), b"not a native binary")
        (tree / "external").symlink_to(self.manifest)
        with self.assertRaisesRegex(ValueError, "越界"):
            LAYER["pack"](tree, self.work / "bad.tar.gz")

    def test_no_execution_fallback(self):
        run = SANDBOX["runner"](self.layer)
        node = self.layer / "node"
        node.touch()
        with patch("subprocess.run", side_effect=OSError("denied")) as proc:
            with self.assertRaises(ValueError):
                run(self.layer, {}, "/bin/sh")
            with self.assertRaises(ValueError):
                run(self.layer, {}, node, scope=self.work)
            proc.assert_not_called()
            with self.assertRaisesRegex(OSError, "denied"):
                run(self.layer, {}, node, "--version")
            self.assertEqual(proc.call_count, 1)
            self.assertIn("archive_sandbox.py", str(proc.call_args.args[0][2]))

    def test_required_native_files_are_bound(self):
        npm = runpy.run_path(str(ROOT / "lib/archive_npm.py"))
        for name, leaves in npm["NATIVE"].items():
            for leaf in (*leaves, "node-pty/prebuilds/linux-x64/pty.node", "sherpa-onnx-linux-x64/sherpa-onnx.node"):
                self.assertIn(f"{name}/node_modules/{leaf}", LAYER["NATIVE"])

    @unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64" and os.geteuid() != 0,
                         "需要普通账号 Linux x86-64")
    def test_kernel_boundary(self):
        # 内核限制不可撤销，必须在专用子进程中测试。只动合成输入，不读取真实用户文件。
        probe = """
import ctypes, errno, os, runpy, socket, sys
from pathlib import Path
if ctypes.CDLL(None).syscall(444, 0, 0, 1) < 6:
    sys.exit(77)
module = runpy.run_path(sys.argv[1])
scope, outside = map(Path, sys.argv[2:])
module['restrict'](scope, Path('/usr/bin/true'))
libc = ctypes.CDLL(None, use_errno=True)
for number in (463, 466):
    if libc.syscall(number, -1, 0, 0, 0, 0, 0) != -1 or ctypes.get_errno() != errno.EPERM:
        raise RuntimeError('新版扩展属性系统调用未禁用')
(scope / 'allowed').write_bytes(b'ok')
for action in (outside.read_bytes, lambda: outside.write_bytes(b'bad'), lambda: outside.chmod(0o777),
               lambda: os.utime(outside), lambda: os.setxattr(outside, 'user.test', b'bad'), socket.socket):
    try:
        action()
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES):
            raise
    else:
        raise RuntimeError('隔离未生效')
"""
        outside = self.work / "outside"
        outside.write_bytes(b"safe")
        result = subprocess.run([sys.executable, "-IB", "-c", probe, ROOT / "lib/archive_sandbox.py",
                                 self.layer, outside], capture_output=True, text=True, timeout=10)
        if result.returncode == 77:
            self.skipTest("需要 Landlock ABI 6")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(outside.read_bytes(), b"safe")
        self.assertEqual((self.layer / "allowed").read_bytes(), b"ok")

    def test_runtime_arguments_are_profile_specific(self):
        check = BACKEND["check_invocation"]
        args = SimpleNamespace(distro="debian-13", seed=self.work / "debian13-agent.tar.gz",
                               cache=self.work / "cache", output=self.work / "new")
        args.cache.mkdir()
        with patch.dict(check.__globals__, require_user=Mock(), output_paths=lambda *_: (args.cache, args.output)):
            for p in ("core", "agent", "full"):
                image = runpy.run_path(str(ROOT / "image.py"), init_globals={"PROFILE": p})
                args.profile = p
                for path, digest in ((None, None), (self.layer, None), (None, self.sha), (self.layer, self.sha)):
                    args.runtime, args.runtime_sha256 = path, digest
                    if (p == "full" and path and digest) or (p != "full" and not path and not digest):
                        check(args, image)
                    else:
                        with self.assertRaises(ValueError):
                            check(args, image)
