"""合成层的独立信任、受限命令及物理写入范围，不访问原始缓存或候选。"""

import errno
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

    def test_landlock_cli_is_explicit_and_build_only(self):
        def cli(*args):
            return subprocess.run([sys.executable, "-IB", ROOT / "image.py", *args],
                                  capture_output=True, text=True, timeout=15)

        flag = "--allow-no-landlock"
        build = ("build-runtime", "--cache", self.layer, "--output", self.work / "new")
        help_text = cli("build-runtime", "--help").stdout
        self.assertIn(flag, help_text)
        self.assertIn("Colab", help_text)
        for args in ((*build, flag[:-1]), (*build, flag + "=true"),
                     ("verify-runtime", "--runtime", self.layer, "--runtime-sha256", self.sha, flag),
                     ("archive", "--distro", "debian-13", "--profile", "core", "--seed", "seed",
                      "--seed-sha256", self.sha, "--cache", self.layer, "--output", "new", flag)):
            with self.subTest(args=args):
                result = cli(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(args[-1].split("=")[0], result.stderr)
        if os.getuid() != 0:
            for options in ((), (flag,)):
                result = cli(*build, *options)
                self.assertEqual(result.returncode, 1)
                self.assertIn("apps", result.stderr)
                self.assertEqual(result.stderr.count("警告："), len(options))
                self.assertFalse((self.work / "new").exists())

    def test_generate_forwards_only_explicit_opt_out(self):
        generate = LAYER["generate"]
        runner = Mock()
        build = Mock(side_effect=ValueError("合成缓存未命中"))
        args = SimpleNamespace(cache=self.layer, output=self.work / "new")
        for enabled in (False, True):
            args.allow_no_landlock = enabled
            with patch("runpy.run_path", side_effect=[{"build": build}, {"runner": runner}]), \
                    self.assertRaisesRegex(ValueError, "合成缓存未命中"):
                generate(args, {})
            self.assertIs(runner.call_args.kwargs["allow_no_landlock"], enabled)
            self.assertIs(build.call_args.args[2], runner.return_value)
            self.assertFalse(args.output.exists())

    def test_landlock_enosys_never_triggers_fallback(self):
        libc, sc = Mock(), Mock()
        libc.prctl.return_value = 0
        libc.syscall.return_value = -1
        sc.seccomp_init.return_value = 0
        with patch("platform.machine", return_value="x86_64"), patch.object(sys, "platform", "linux"), \
                patch("os.geteuid", return_value=1000), patch("ctypes.get_errno", return_value=errno.ENOSYS), \
                patch("ctypes.CDLL", side_effect=[libc, sc] * 3):
            restrict = SANDBOX["restrict"]
            with self.assertRaises(OSError) as raised:
                restrict(self.layer, self.manifest)
            self.assertEqual(raised.exception.errno, errno.ENOSYS)
            sc.seccomp_init.assert_not_called()
            with self.assertRaisesRegex(ValueError, "seccomp"):
                restrict(self.layer, self.manifest, allow_no_landlock=True)
            binary = self.layer / "node_modules/@esbuild/linux-x64/bin/esbuild"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"untrusted")
            with self.assertRaisesRegex(ValueError, "esbuild"):
                restrict(self.layer, self.manifest, allow_no_landlock=True)
            libc.syscall.assert_called_once_with(444, 0, 0, 1)

    @unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64" and os.geteuid() != 0,
                         "需要普通账号 Linux x86-64")
    def test_explicit_skip_keeps_seccomp_and_no_new_privs(self):
        (self.work / "outside").write_bytes(b"outside")
        node = self.layer / "node"
        node.write_text('#!/bin/sh\nexec "$@"\n')
        node.chmod(0o700)
        run = SANDBOX["runner"](self.layer, allow_no_landlock=True)
        run(self.layer, {}, node, sys.executable, "-IB", "-c", """
import ctypes, errno, os, socket, sys
from pathlib import Path
assert ctypes.CDLL(None).prctl(39, 0, 0, 0, 0) == 1
assert os.environ["npm_config_offline"] == os.environ["npm_config_ignore_scripts"] == "true"
assert Path(sys.argv[1]).read_bytes() == b"outside"
try:
    socket.socket()
except OSError as exc:
    assert exc.errno == errno.EPERM
else:
    raise RuntimeError("seccomp 未禁用 socket")
""", self.work / "outside")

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
