"""基线交接协议、只读输入和独立审核门禁的合成验证。不启动 QEMU。"""

import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
LIVE = runpy.run_path(str(ROOT / "lib/kvm_live.py"))
K = runpy.run_path(str(ROOT / "lib/kvm_process.py"))
P = runpy.run_path(str(ROOT / "lib/native_probe.py"))


class LiveTests(unittest.TestCase):
    def test_shutdown(self):
        replies = [{"return": {}}, {"return": {"enabled": True, "present": True}},
                   {"event": "SHUTDOWN", "data": {"guest": True, "reason": "guest-shutdown"}}]
        ok = b"KVM_LIVE OK baseline 7 " + b"a" * 64 + b"\n"

        def result(messages, report=ok, rc=0):
            return K["live_result"](subprocess.CompletedProcess([], rc, b"\n".join(json.dumps(m).encode()
                                                                                   for m in messages), report))

        self.assertEqual(result(replies), ok.decode().strip())
        for raw in (b"", ok + ok, b"::error::secret\n", ok.replace(b"baseline", b"core")):
            self.assertEqual(result(replies, raw), "KVM_LIVE ERROR serial")
        self.assertEqual(result(replies, rc=1), "KVM_LIVE ERROR qemu_1_other_other")
        self.assertEqual(result([], b"::error::secret: /dev/fdset/1: Permission denied\n", 1),
                         "KVM_LIVE ERROR qemu_1_return_denied")
        self.assertEqual(result([], b"::error::secret: vgabios-stdvga.bin: No such file\n", -9),
                         "KVM_LIVE ERROR qemu_-9_vga_missing")
        for bad in (replies[:2], replies + replies[2:], replies + [{"error": "secret"}],
                    replies[:2] + [{"event": "SHUTDOWN", "data": {"guest": False, "reason": "host-signal"}}]):
            self.assertEqual(result(bad), "KVM_LIVE ERROR shutdown")

    def test_devices(self):
        args = K["live_command"](7)
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertEqual(args[args.index("-accel") + 1], "kvm")
        self.assertIn("fd=7,set=1", args)
        self.assertFalse(set(args) & {"-netdev", "-net", "-fsdev", "-virtfs", "-daemonize", "-vnc", "-spice"})
        drives = [args[i + 1] for i, item in enumerate(args) if item == "-drive"]
        self.assertEqual(len(drives), 2)
        self.assertTrue(all("format=raw" in d and "readonly=on" in d for d in drives))
        self.assertEqual([args[i + 1] for i, item in enumerate(args) if item == "-blockdev"], [
            "driver=file,node-name=retfile,filename=/dev/fdset/1,read-only=off,auto-read-only=off",
            "driver=raw,node-name=out,file=retfile,read-only=off,auto-read-only=off"])
        self.assertIn("virtio-blk-pci,drive=out,serial=pilot-return", args)
        self.assertIn("systemd.run=/mnt/pilot/guest.sh", K["CMDLINE"])
        self.assertIn("VGA,romfile=./tools/usr/share/seabios/vgabios-stdvga.bin", args)

    def test_output_limits_and_reaping(self):
        # 只运行本地合成字节生产器；超过任一上限时即使对方不退出也必须回收。
        with open(os.devnull, "rb") as stream:
            for fd, limit in ((1, 65536), (2, 4096)):
                cmd = ["/usr/bin/python3", "-IBS", "-c", f"import os;os.write({fd},b'x'*{limit})"]
                result = K["bounded_run"](cmd, stream, stream.fileno())
                self.assertEqual(result.returncode, 0)
                self.assertEqual(len(result.stdout + result.stderr), limit)
                cmd[-1] += f";import signal;os.write({fd},b'y');signal.pause()"
                with self.assertRaises(ValueError):
                    K["bounded_run"](cmd, stream, stream.fileno())

    def test_audit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(LIVE["audit"].__globals__, SIZE=32), \
                patch("resource.setrlimit"), patch.dict(LIVE["BUILD"], verify_archive=lambda *a: None):
            work = Path(tmp)
            raw = work / "return.raw"
            raw.write_bytes(b"abc" + bytes(29))
            raw.chmod(0o600)
            digest = hashlib.sha256(b"abc").hexdigest()
            for size, sha in ((0, digest), (32, digest), (2, digest), (3, "b" * 64)):
                with self.assertRaises(ValueError):
                    LIVE["audit"](work, size, sha)
                (work / "candidate.tar.gz").unlink(missing_ok=True)
            LIVE["audit"](work, 3, digest)
            self.assertEqual((work / "candidate.tar.gz").read_bytes(), b"abc")

    def test_gate(self):
        with patch.dict(os.environ, GITHUB_SHA="a" * 40), patch("subprocess.run", side_effect=AssertionError):
            for stage, sha in (("baseline", ""), ("baseline", "A" * 64), ("api", "a" * 64), ("core", "a" * 64)):
                with patch.dict(os.environ, KVM_STAGE=stage, KVM_JOB_SHA=sha), self.assertRaises(ValueError):
                    P["approved_source"](kvm=True, process=True)
